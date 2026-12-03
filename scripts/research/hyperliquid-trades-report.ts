/**
 * Size, trade-deduplication, and coverage report for the Hyperliquid public
 * trades stream recorder (`hyperliquid-trades-recorder.ts`).
 *
 * Purpose:
 * Streams published hourly gzip files under `--dir` (`.../hyperliquid-trades`)
 * one line at a time to measure unique trades, repeats, pre-window backlog,
 * compressed/raw byte rates, per-coin byte shares, suggested cuts for a
 * 1.00 GB/day budget, receipt lag percentiles, gap coverage, unexplained
 * silences, and subscription/heartbeat health.
 *
 * Silences:
 * A pong (`{"channel":"pong"}`) is stored and counted as a row but is no frame here: the general
 * silence test takes every other row. A second test takes only the frames with a trade of a canary coin
 * (BTC, ETH), and any spell of the window longer than max(120 s, `--max-silence-ms`) without one that no
 * gap naming every coin explains is a canary silence and fails the result. It runs only when a canary
 * coin is listed.
 *
 * Privacy rule:
 * Trade frames hold wallet addresses (`users`) and transaction hashes (`hash`).
 * No address, `users` value, `hash`, or raw frame text may appear in any
 * output, error, or JSON returned by this tool.
 *
 * Usage:
 * npx tsx scripts/research/hyperliquid-trades-report.ts --dir <DIR> [--from <ISO-Z>] [--to <ISO-Z>] [--max-silence-ms <N>] [--json]
 */
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import zlib from 'node:zlib';

import {
  CANARY_COINS,
  CANARY_STALE_AFTER_MS,
  DATA_STREAM,
  INSTRUMENT_STREAM,
  STALE_AFTER_MS,
  type HyperliquidHeartbeat,
  type RecorderGap,
  type UniverseLine,
} from './hyperliquid-trades-recorder';
import { unexplainedSilences } from './stream-check';

const HOUR_MS = 3_600_000;
const CLOSE_GRACE_MS = 120_000;
const BACKLOG_MAX_AGE_MS = 60_000;
const DAILY_BUDGET_GB = 1.0;
const CUT_TARGET_GB = 0.9;
const GB_BYTES = 1e9;
const TOP_COINS_LIMIT = 25;
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const ISO_UTC_Z_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?Z$/;

/** Reasons describing individual coins, never an outage of all coins. */
const SYMBOL_REASONS = new Set(['subscribe-refused', 'symbol-removed']);

export interface HourRow {
  hour: string;
  files: number;
  rows: number;
  trades: number;
  compressedBytes: number;
  unpublished: string[];
}

export interface CoinReport {
  coin: string;
  trades: number;
  frameBytes: number;
  share: number;
  estimatedGbPerDay: number | null;
  dex: boolean;
  listed: boolean;
}

export interface SuggestedCutEntry {
  coin: string;
  estimatedGbPerDay: number;
}

export interface GapSummary {
  count: number;
  ms: number;
}

export interface RefusedCoin {
  coin: string;
  ms: number;
}

export interface ReportResult {
  dir: string;
  window: { from: number; to: number; hours: number };
  hours: HourRow[];
  totals: {
    rows: number;
    trades: number;
    repeats: number;
    beforeWindow: number;
    badRows: number;
    compressedBytes: number;
    rawBytes: number;
  };
  gbPerDay: number | null;
  gbPerDayAllFiles: number | null;
  fullHours: number;
  coins: CoinReport[];
  suggestedCut: SuggestedCutEntry[];
  selection: string[] | null;
  lagMs: { count: number; p50: number; p90: number; p99: number; max: number } | null;
  gaps: Record<string, GapSummary>;
  gapUnionMs: number;
  unexplained: { from: number; to: number; ms: number }[];
  /** Spells without any trade of a canary coin (BTC, ETH) that no gap naming every coin explains. */
  canarySilences: { from: number; to: number; ms: number }[];
  neverSubscribed: string[];
  refused: RefusedCoin[];
  coveredUntil: number | null;
  problems: string[];
  bytes: { total: number; byDay: Record<string, number> };
  ok: boolean;
}

export interface ParsedArgs {
  dir: string;
  from: number;
  to: number;
  maxSilenceMs: number;
  json: boolean;
}

export interface ReportMainDeps {
  now?: () => number;
  stdout?: (text: string) => void;
  stderr?: (text: string) => void;
}

interface RawGap {
  reason: string;
  conn: number | null;
  symbols: string[] | null;
  from: number;
  to: number;
  stream?: string;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isWholeNonNegative(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function compareAsc(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function histogramPercentile(
  values: readonly number[],
  counts: Map<number, number>,
  total: number,
  percentile: number
): number {
  const rank = Math.max(1, Math.ceil((percentile / 100) * total));
  let seen = 0;
  for (const value of values) {
    seen += counts.get(value) ?? 0;
    if (seen >= rank) return value;
  }
  return values[values.length - 1];
}

function badLinesInWindow(
  lines: readonly string[],
  timeOf: (line: string) => number | null,
  from: number,
  to: number
): number {
  let counted = 0;
  let pending = 0;
  let before = -Infinity;
  for (const line of lines) {
    const t = timeOf(line);
    if (t === null) {
      pending++;
      continue;
    }
    if (before <= to && t >= from) counted += pending;
    pending = 0;
    before = t;
  }
  if (before <= to) counted += pending;
  return counted;
}

function universeTime(line: string): number | null {
  try {
    const parsed: unknown = JSON.parse(line);
    if (!isPlainObject(parsed) || typeof parsed.t !== 'number' || !Number.isFinite(parsed.t)) return null;
    const known =
      parsed.event === 'start' ||
      parsed.event === 'selection' ||
      parsed.event === 'universe' ||
      (parsed.event === 'subscribed' && Array.isArray(parsed.symbols));
    return known ? parsed.t : null;
  } catch {
    return null;
  }
}

function parseRawGap(line: string): RawGap | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(line);
  } catch {
    return null;
  }
  if (!isPlainObject(parsed)) return null;
  const g = parsed as Partial<RecorderGap>;
  if (typeof g.reason !== 'string') return null;
  if (typeof g.from !== 'number' || !Number.isFinite(g.from)) return null;
  if (typeof g.to !== 'number' || !Number.isFinite(g.to)) return null;
  if (g.conn !== null && g.conn !== undefined && !isWholeNonNegative(g.conn)) return null;
  const conn = g.conn === null || g.conn === undefined ? null : g.conn;
  let symbols: string[] | null;
  if (g.symbols === null || g.symbols === undefined) {
    symbols = null;
  } else if (Array.isArray(g.symbols) && g.symbols.every((s): s is string => typeof s === 'string')) {
    symbols = g.symbols;
  } else {
    return null;
  }
  const stream = typeof g.stream === 'string' ? g.stream : undefined;
  return { reason: g.reason, conn, symbols, from: g.from, to: g.to, stream };
}

function mergeIntervals(
  gaps: readonly { from: number; to: number }[],
  start: number,
  end: number
): { from: number; to: number }[] {
  const clipped: { from: number; to: number }[] = [];
  for (const g of gaps) {
    const f = Math.max(start, g.from);
    const t = Math.min(end, g.to);
    if (t > f) clipped.push({ from: f, to: t });
  }
  clipped.sort((a, b) => a.from - b.from || a.to - b.to);

  const merged: { from: number; to: number }[] = [];
  for (const span of clipped) {
    const last = merged[merged.length - 1];
    if (last && span.from <= last.to) {
      last.to = Math.max(last.to, span.to);
    } else {
      merged.push({ from: span.from, to: span.to });
    }
  }
  return merged;
}

function spanMs(spans: readonly { from: number; to: number }[]): number {
  return spans.reduce((sum, span) => sum + span.to - span.from, 0);
}

function partSortOrder(fileName: string): number {
  const m = /\.part(\d+)\.jsonl\.gz$/.exec(fileName);
  return m ? Number(m[1]) : 1;
}

function isUnpublishedMarker(fileName: string): boolean {
  return fileName.includes('.tmp') || fileName.includes('.crashed-') || fileName.includes('.failed-');
}

function readNonEmptyLines(filePath: string): string[] {
  if (!fs.existsSync(filePath)) return [];
  const text = fs.readFileSync(filePath, 'utf8');
  return text.split('\n').filter((line) => line.trim() !== '');
}

function measureFolderBytes(rootDir: string): { total: number; byDay: Record<string, number> } {
  let total = 0;
  const byDay: Record<string, number> = {};

  function walk(currentDir: string): void {
    const entries = fs.readdirSync(currentDir, { withFileTypes: true });
    for (const entry of entries) {
      const fullPath = path.join(currentDir, entry.name);
      if (entry.isDirectory()) {
        walk(fullPath);
      } else if (entry.isFile()) {
        let size: number;
        try {
          size = fs.statSync(fullPath).size;
        } catch {
          continue;
        }
        total += size;
        const rel = path.relative(rootDir, fullPath);
        const topSeg = rel.split(path.sep)[0];
        if (DAY_RE.test(topSeg)) {
          byDay[topSeg] = (byDay[topSeg] ?? 0) + size;
        }
      }
    }
  }

  walk(rootDir);
  return { total, byDay };
}

/** Streams a `.jsonl.gz` file one line at a time without loading the decompressed body into memory. */
async function streamGzipLines(filePath: string, onLine: (line: string) => void): Promise<void> {
  await new Promise<void>((resolve, reject) => {
    let settled = false;
    const rs = fs.createReadStream(filePath);
    const gz = zlib.createGunzip();
    const rl = readline.createInterface({ input: gz, crlfDelay: Infinity });

    const fail = (err: unknown) => {
      if (settled) return;
      settled = true;
      rl.close();
      gz.destroy();
      rs.destroy();
      reject(err);
    };

    rs.on('error', fail);
    gz.on('error', fail);
    rl.on('error', fail);
    rl.on('line', (line) => {
      if (settled) return;
      try {
        onLine(line);
      } catch (err) {
        fail(err);
      }
    });
    rl.on('close', () => {
      if (settled) return;
      settled = true;
      resolve();
    });

    rs.pipe(gz);
  });
}

function parseIsoUtcZ(flag: string, raw: string | undefined): number {
  if (raw === undefined || raw.startsWith('--')) {
    throw new Error(`missing value for ${flag}`);
  }
  const m = ISO_UTC_Z_RE.exec(raw);
  if (!m) {
    throw new Error(`${flag} must be an ISO 8601 UTC time ending in Z, got "${raw}"`);
  }
  const ms = Date.parse(raw);
  if (!Number.isFinite(ms)) {
    throw new Error(`${flag} is not a valid timestamp: "${raw}"`);
  }
  const d = new Date(ms);
  if (
    d.getUTCFullYear() !== Number(m[1]) ||
    d.getUTCMonth() + 1 !== Number(m[2]) ||
    d.getUTCDate() !== Number(m[3]) ||
    d.getUTCHours() !== Number(m[4]) ||
    d.getUTCMinutes() !== Number(m[5]) ||
    d.getUTCSeconds() !== Number(m[6])
  ) {
    throw new Error(`${flag} is not a valid calendar date/time: "${raw}"`);
  }
  return ms;
}

function parseWholeMin(flag: string, raw: string | undefined, min: number): number {
  if (raw === undefined || raw.startsWith('--')) {
    throw new Error(`missing value for ${flag}`);
  }
  if (!/^\d+$/.test(raw)) {
    throw new Error(`${flag} must be a whole number, got "${raw}"`);
  }
  const value = Number(raw);
  if (!Number.isSafeInteger(value) || value < min) {
    throw new Error(`${flag} must be at least ${min}, got ${raw}`);
  }
  return value;
}

/** The coin a trades subscription acknowledgement names, or null for any other frame. */
function ackedCoin(raw: string): string | null {
  if (!raw.includes('"subscriptionResponse"')) return null;
  try {
    const frame: unknown = JSON.parse(raw);
    if (!isPlainObject(frame) || !isPlainObject(frame.data) || frame.data.method !== 'subscribe') return null;
    const sub = frame.data.subscription;
    return isPlainObject(sub) && sub.type === 'trades' && typeof sub.coin === 'string' ? sub.coin : null;
  } catch {
    return null;
  }
}

/** Parses CLI flags, defaulting the window to the last 24 closed hours ending at least 120s ago. */
export function parseArgs(argv: string[], now: number = Date.now()): ParsedArgs {
  let dir: string | undefined;
  let from: number | undefined;
  let to: number | undefined;
  let maxSilenceMs = STALE_AFTER_MS;
  let json = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) {
      throw new Error(`unexpected argument: ${arg}`);
    }
    const next = argv[i + 1];
    if (arg === '--dir') {
      if (next === undefined || next.startsWith('--') || next.trim() === '') {
        throw new Error('missing value for --dir');
      }
      dir = next;
      i++;
    } else if (arg === '--from') {
      from = parseIsoUtcZ(arg, next);
      i++;
    } else if (arg === '--to') {
      to = parseIsoUtcZ(arg, next);
      i++;
    } else if (arg === '--max-silence-ms') {
      maxSilenceMs = parseWholeMin(arg, next, 1000);
      i++;
    } else if (arg === '--json') {
      json = true;
    } else {
      throw new Error(`unknown flag: ${arg}`);
    }
  }

  if (!dir) {
    throw new Error('--dir is required');
  }

  const resolvedTo = to ?? Math.floor((now - CLOSE_GRACE_MS) / HOUR_MS) * HOUR_MS;
  const resolvedFrom = from ?? resolvedTo - 24 * HOUR_MS;

  if (resolvedFrom >= resolvedTo) {
    throw new Error(
      `--from (${new Date(resolvedFrom).toISOString()}) must be before --to (${new Date(resolvedTo).toISOString()})`
    );
  }

  return {
    dir,
    from: resolvedFrom,
    to: resolvedTo,
    maxSilenceMs,
    json,
  };
}

/** Builds a full size, deduplication, and coverage report for `[from, to)` under `dir`. */
export async function buildReport(
  dir: string,
  from: number,
  to: number,
  maxSilenceMs: number = STALE_AFTER_MS
): Promise<ReportResult> {
  const dirStat = fs.statSync(dir);
  if (!dirStat.isDirectory()) {
    throw new Error(`not a directory: ${dir}`);
  }
  fs.readdirSync(dir);

  const hours: HourRow[] = [];
  const hourMap = new Map<number, { hourStart: number; row: HourRow; instrumentCompressedBytes: number }>();
  const firstHour = Math.floor(from / HOUR_MS) * HOUR_MS;
  for (let h = firstHour; h < to; h += HOUR_MS) {
    const row: HourRow = {
      hour: new Date(h).toISOString(),
      files: 0,
      rows: 0,
      trades: 0,
      compressedBytes: 0,
      unpublished: [],
    };
    hours.push(row);
    hourMap.set(h, { hourStart: h, row, instrumentCompressedBytes: 0 });
  }

  let totalRows = 0;
  let totalTrades = 0;
  let repeats = 0;
  let beforeWindow = 0;
  let badRows = 0;
  let totalCompressedBytes = 0;
  let rawBytes = 0;

  const seenByCoin = new Map<string, Set<number | string>>();
  const coinTrades = new Map<string, number>();
  const coinFrameBytes = new Map<string, number>();
  let totalTradeFrameBytes = 0;

  const lagCounts = new Map<number, number>();
  let lagTotal = 0;
  const rowTimes: number[] = [];
  /** Receipt times of frames that carry a trade of a canary coin. */
  const canaryTimes: number[] = [];
  /** Coins acknowledged whose next trades frame is the backlog the venue resends on subscribe. */
  const backlogDue = new Set<string>();

  for (let h = firstHour; h < to; h += HOUR_MS) {
    const iso = new Date(h).toISOString();
    const day = iso.slice(0, 10);
    const hh = iso.slice(11, 13);
    const dayDir = path.join(dir, day);
    const bucket = hourMap.get(h);
    if (!bucket || !fs.existsSync(dayDir)) continue;

    const entries = fs.readdirSync(dayDir);
    const publishedRe = new RegExp(`^${DATA_STREAM}-${hh}(?:\\.part\\d+)?\\.jsonl\\.gz$`);
    const unpublishedPrefix = `${DATA_STREAM}-${hh}.`;
    const instPublishedRe = new RegExp(`^${INSTRUMENT_STREAM}-${hh}(?:\\.part\\d+)?\\.jsonl\\.gz$`);
    const publishedFiles: string[] = [];

    for (const name of entries.sort()) {
      if (isUnpublishedMarker(name) && name.startsWith(unpublishedPrefix)) {
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }
      if (!isUnpublishedMarker(name) && publishedRe.test(name)) {
        publishedFiles.push(name);
        continue;
      }
      if (!isUnpublishedMarker(name) && instPublishedRe.test(name)) {
        try {
          bucket.instrumentCompressedBytes += fs.statSync(path.join(dayDir, name)).size;
        } catch {
          // Ignore file removed during scan.
        }
      }
    }

    publishedFiles.sort((a, b) => partSortOrder(a) - partSortOrder(b) || a.localeCompare(b));

    for (const name of publishedFiles) {
      const fullPath = path.join(dayDir, name);
      let fileSize = 0;
      let pendingUnplacedBad = 0;
      let lastT = -Infinity;

      try {
        fileSize = fs.statSync(fullPath).size;
        await streamGzipLines(fullPath, (line) => {
          if (line.trim() === '') return;

          let parsed: unknown;
          try {
            parsed = JSON.parse(line);
          } catch {
            pendingUnplacedBad++;
            return;
          }
          if (!isPlainObject(parsed) || typeof parsed.t !== 'number' || !Number.isFinite(parsed.t)) {
            pendingUnplacedBad++;
            return;
          }

          const t = parsed.t;
          if (pendingUnplacedBad > 0) {
            if (lastT <= to && t >= from) badRows += pendingUnplacedBad;
            pendingUnplacedBad = 0;
          }
          lastT = t;

          // Read before the window test: an acknowledgement just outside it still announces a backlog.
          const acked = typeof parsed.raw === 'string' ? ackedCoin(parsed.raw) : null;
          if (acked !== null) backlogDue.add(acked);

          if (t < from || t >= to) return;

          if (typeof parsed.raw !== 'string') {
            badRows++;
            return;
          }

          rawBytes += Buffer.byteLength(line, 'utf8');
          const rowHour = Math.floor(t / HOUR_MS) * HOUR_MS;
          const targetBucket = hourMap.get(rowHour) ?? bucket;
          targetBucket.row.rows++;
          totalRows++;

          let rawParsed: unknown;
          try {
            rawParsed = JSON.parse(parsed.raw);
          } catch {
            badRows++;
            return;
          }
          if (!isPlainObject(rawParsed)) {
            badRows++;
            return;
          }

          // A pong shows that the socket answers, not that the venue still pushes data: it ends no silence.
          if (rawParsed.channel !== 'pong' && (rowTimes.length === 0 || rowTimes[rowTimes.length - 1] !== t)) {
            rowTimes.push(t);
          }

          if (rawParsed.channel !== 'trades') return;
          if (
            Array.isArray(rawParsed.data) &&
            rawParsed.data.some((entry) => isPlainObject(entry) && typeof entry.coin === 'string' && CANARY_COINS.includes(entry.coin)) &&
            (canaryTimes.length === 0 || canaryTimes[canaryTimes.length - 1] !== t)
          ) {
            canaryTimes.push(t);
          }
          if (!Array.isArray(rawParsed.data)) {
            badRows++;
            return;
          }

          const firstEntry = rawParsed.data[0];
          const isBacklog = isPlainObject(firstEntry) && typeof firstEntry.coin === 'string' && backlogDue.delete(firstEntry.coin);
          if (isPlainObject(firstEntry) && typeof firstEntry.coin === 'string' && firstEntry.coin !== '') {
            const frameLen = Buffer.byteLength(parsed.raw, 'utf8');
            coinFrameBytes.set(firstEntry.coin, (coinFrameBytes.get(firstEntry.coin) ?? 0) + frameLen);
            totalTradeFrameBytes += frameLen;
          }

          for (const entry of rawParsed.data) {
            if (!isPlainObject(entry)) {
              badRows++;
              continue;
            }
            const coin = entry.coin;
            const tid = entry.tid;
            const time = entry.time;
            const validTid =
              (typeof tid === 'number' && Number.isFinite(tid)) || (typeof tid === 'string' && tid !== '');
            if (
              typeof coin !== 'string' ||
              coin === '' ||
              !validTid ||
              typeof time !== 'number' ||
              !Number.isFinite(time)
            ) {
              badRows++;
              continue;
            }

            let coinSeen = seenByCoin.get(coin);
            if (coinSeen?.has(tid)) {
              repeats++;
              continue;
            }
            if (!coinSeen) {
              coinSeen = new Set<number | string>();
              seenByCoin.set(coin, coinSeen);
            }
            coinSeen.add(tid);

            if (time < from) {
              beforeWindow++;
              continue;
            }

            totalTrades++;
            targetBucket.row.trades++;
            coinTrades.set(coin, (coinTrades.get(coin) ?? 0) + 1);

            // The age limit also catches a backlog whose acknowledgement is not in the files.
            if (!isBacklog && time >= t - BACKLOG_MAX_AGE_MS) {
              const lag = t - time;
              lagCounts.set(lag, (lagCounts.get(lag) ?? 0) + 1);
              lagTotal++;
            }
          }
        });
      } catch {
        badRows++;
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }

      if (pendingUnplacedBad > 0 && lastT <= to) {
        badRows += pendingUnplacedBad;
      }

      bucket.row.files++;
      bucket.row.compressedBytes += fileSize;
      totalCompressedBytes += fileSize;
    }
  }

  let lagMs: ReportResult['lagMs'] = null;
  if (lagTotal > 0) {
    const values = [...lagCounts.keys()].sort((a, b) => a - b);
    const at = (percentile: number) => histogramPercentile(values, lagCounts, lagTotal, percentile);
    lagMs = {
      count: lagTotal,
      p50: at(50),
      p90: at(90),
      p99: at(99),
      max: values[values.length - 1],
    };
  }

  const problems: string[] = [];
  let selection: string[] | null = null;
  let lastUniverseSymbols: string[] = [];
  // Every universe line with its time, in file order: a gap is judged against the list in force at its time.
  const universeHistory: Array<{ t: number; symbols: Set<string> }> = [];
  const latestSubscribedBySymbol = new Map<string, number>();
  const listedSince = new Map<string, number>();

  const universePath = path.join(dir, 'universe.jsonl');
  if (!fs.existsSync(universePath)) problems.push('no universe record');
  const universeLines = readNonEmptyLines(universePath);
  badRows += badLinesInWindow(universeLines, universeTime, from, to);

  for (const line of universeLines) {
    if (universeTime(line) === null) continue;
    const u = JSON.parse(line) as Partial<UniverseLine> & { t: number };
    const strings = (list: unknown) => (Array.isArray(list) ? list.filter((s): s is string => typeof s === 'string') : []);
    if (u.t >= to) {
      // After the window: not judged, but the list in force then is needed for an outage that runs past the
      // window end (the recorder wrote its gap with the list in force when the outage ended).
      if (u.event === 'universe') universeHistory.push({ t: u.t, symbols: new Set(strings(u.symbols)) });
      continue;
    }

    if (u.event === 'start') {
      if (u.t <= to - maxSilenceMs) {
        latestSubscribedBySymbol.clear();
        listedSince.clear();
      }
    } else if (u.event === 'selection') {
      selection = strings(u.coins);
    } else if (u.event === 'universe') {
      lastUniverseSymbols = strings(u.symbols);
      universeHistory.push({ t: u.t, symbols: new Set(lastUniverseSymbols) });
      for (const sym of lastUniverseSymbols) {
        if (!listedSince.has(sym)) listedSince.set(sym, u.t);
      }
      for (const sym of strings(u.removed)) listedSince.delete(sym);
    } else if (u.event === 'subscribed') {
      for (const sym of strings(u.symbols)) {
        latestSubscribedBySymbol.set(sym, Math.max(u.t, latestSubscribedBySymbol.get(sym) ?? u.t));
      }
    }
  }

  const uniqueUniverse = [...new Set(lastUniverseSymbols)];
  const uniqueUniverseSet = new Set(uniqueUniverse);
  const neverSubscribed = uniqueUniverse
    .filter((s) => !latestSubscribedBySymbol.has(s) && (listedSince.get(s) ?? from) <= to - maxSilenceMs)
    .sort(compareAsc);

  const gaps: Record<string, GapSummary> = {};
  const explaining: RawGap[] = [];
  const refusedSpans = new Map<string, { from: number; to: number }[]>();

  // The list in force at a time: the last universe line at or before it, the first line when none is.
  const universeAt = (t: number): Set<string> => {
    let found: Set<string> | null = null;
    let foundAt = -Infinity;
    for (const entry of universeHistory) {
      if (entry.t <= t && entry.t >= foundAt) {
        found = entry.symbols;
        foundAt = entry.t;
      }
    }
    if (found !== null) return found;
    let first: { t: number; symbols: Set<string> } | null = null;
    for (const entry of universeHistory) {
      if (first === null || entry.t < first.t) first = entry;
    }
    return first === null ? new Set() : first.symbols;
  };

  const gapLines = readNonEmptyLines(path.join(dir, 'gaps.jsonl'));
  badRows += badLinesInWindow(gapLines, (line) => parseRawGap(line)?.to ?? null, from, to);

  for (const line of gapLines) {
    const g = parseRawGap(line);
    if (!g) continue;

    if (g.to >= from && g.from <= to) {
      const cFrom = Math.max(g.from, from);
      const cTo = Math.min(g.to, to);
      const ms = Math.max(0, cTo - cFrom);
      const cur = gaps[g.reason] ?? { count: 0, ms: 0 };
      cur.count++;
      cur.ms += ms;
      gaps[g.reason] = cur;
    }

    if (!SYMBOL_REASONS.has(g.reason) && (g.stream === undefined || g.stream === DATA_STREAM)) {
      // The recorder writes an outage gap with the list in force when the outage ends. A coin that joined or
      // left during the outage is not required in it, and a coin that joined after it is not either: only the
      // coins in force at both its start and its end must be named.
      const coversAll =
        g.symbols === null ||
        (() => {
          const atStart = universeAt(g.from);
          const atEnd = universeAt(g.to);
          let required = 0;
          const symSet = new Set(g.symbols);
          for (const c of atStart) {
            if (!atEnd.has(c)) continue;
            required++;
            if (!symSet.has(c)) return false;
          }
          return required > 0;
        })();
      if (coversAll) explaining.push(g);
    }

    if (g.reason === 'subscribe-refused' && g.symbols) {
      for (const coin of g.symbols) {
        const spans = refusedSpans.get(coin) ?? [];
        spans.push({ from: g.from, to: g.to });
        refusedSpans.set(coin, spans);
      }
    }
  }

  const gapUnionMs = spanMs(mergeIntervals(explaining, from, to));
  const unexplained = unexplainedSilences(rowTimes, explaining, from, to, maxSilenceMs);
  // BTC and ETH trade all the time. A spell of the window without any of their trades means the feed (or
  // the subscription) was gone while the socket answered pings, unless a gap of every coin explains it.
  const canaryListed = CANARY_COINS.some((coin) => uniqueUniverseSet.has(coin));
  const canarySilences = canaryListed
    ? unexplainedSilences(canaryTimes, explaining, from, to, Math.max(CANARY_STALE_AFTER_MS, maxSilenceMs))
    : [];

  const refused: RefusedCoin[] = [...refusedSpans]
    .map(([coin, spans]) => ({ coin, ms: spanMs(mergeIntervals(spans, from, to)) }))
    .filter((entry) => entry.ms > maxSilenceMs)
    .sort((a, b) => compareAsc(a.coin, b.coin));

  let coveredUntil: number | null = null;
  try {
    const rawBeat: unknown = JSON.parse(fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8'));
    if (!isPlainObject(rawBeat)) throw new Error('not an object');
    const beat = rawBeat as Partial<HyperliquidHeartbeat>;
    coveredUntil = typeof beat.coveredUntil === 'number' && Number.isFinite(beat.coveredUntil) ? beat.coveredUntil : null;
    if (coveredUntil === null || coveredUntil < to) {
      const upTo = coveredUntil === null ? 'none' : new Date(coveredUntil).toISOString();
      problems.push(`coverage recorded only up to ${upTo}`);
    }
  } catch {
    problems.push('no readable heartbeat.json');
  }

  const allUnpublished = hours.flatMap((h) => h.unpublished);
  if (allUnpublished.length > 0) {
    problems.push(`unpublished files (${allUnpublished.length}): ${allUnpublished.join(', ')}`);
  }

  let fullHours = 0;
  let fullDataBytes = 0;
  let fullAllBytes = 0;
  for (const bucket of hourMap.values()) {
    if (bucket.hourStart >= from && bucket.hourStart + HOUR_MS <= to && bucket.row.files > 0) {
      fullHours++;
      fullDataBytes += bucket.row.compressedBytes;
      fullAllBytes += bucket.row.compressedBytes + bucket.instrumentCompressedBytes;
    }
  }

  const gbPerDay = fullHours === 0 ? null : ((fullDataBytes / fullHours) * 24) / GB_BYTES;
  const gbPerDayAllFiles = fullHours === 0 ? null : ((fullAllBytes / fullHours) * 24) / GB_BYTES;

  const allCoins = new Set<string>([...coinTrades.keys(), ...coinFrameBytes.keys(), ...uniqueUniverseSet]);
  const coins: CoinReport[] = [...allCoins].map((coin) => {
    const frameBytes = coinFrameBytes.get(coin) ?? 0;
    const share = totalTradeFrameBytes > 0 ? frameBytes / totalTradeFrameBytes : 0;
    const estimatedGbPerDay = gbPerDay === null ? null : share * gbPerDay;
    return {
      coin,
      trades: coinTrades.get(coin) ?? 0,
      frameBytes,
      share,
      estimatedGbPerDay,
      dex: coin.includes(':'),
      listed: uniqueUniverseSet.has(coin),
    };
  });
  coins.sort((a, b) => {
    const estDiff = (b.estimatedGbPerDay ?? -1) - (a.estimatedGbPerDay ?? -1);
    if (estDiff !== 0) return estDiff;
    if (b.share !== a.share) return b.share - a.share;
    if (b.trades !== a.trades) return b.trades - a.trades;
    return compareAsc(a.coin, b.coin);
  });

  const suggestedCut: SuggestedCutEntry[] = [];
  if (gbPerDay !== null && gbPerDay > DAILY_BUDGET_GB) {
    let remaining = gbPerDay;
    for (const c of coins) {
      if (c.dex || c.estimatedGbPerDay === null || c.estimatedGbPerDay <= 0) continue;
      suggestedCut.push({ coin: c.coin, estimatedGbPerDay: c.estimatedGbPerDay });
      remaining -= c.estimatedGbPerDay;
      if (remaining <= CUT_TARGET_GB + 1e-12) break;
    }
  }

  const bytes = measureFolderBytes(dir);

  const ok =
    totalTrades > 0 &&
    unexplained.length === 0 &&
    canarySilences.length === 0 &&
    badRows === 0 &&
    allUnpublished.length === 0 &&
    neverSubscribed.length === 0 &&
    refused.length === 0 &&
    problems.length === 0;

  return {
    dir,
    window: { from, to, hours: (to - from) / HOUR_MS },
    hours,
    totals: {
      rows: totalRows,
      trades: totalTrades,
      repeats,
      beforeWindow,
      badRows,
      compressedBytes: totalCompressedBytes,
      rawBytes,
    },
    gbPerDay,
    gbPerDayAllFiles,
    fullHours,
    coins,
    suggestedCut,
    selection,
    lagMs,
    gaps,
    gapUnionMs,
    unexplained,
    canarySilences,
    neverSubscribed,
    refused,
    coveredUntil,
    problems,
    bytes,
    ok,
  };
}

/** Formats a `ReportResult` as compact plain text without exposing any frame payload. */
export function formatReport(report: ReportResult): string {
  const lines: string[] = [];
  lines.push(`Dir: ${report.dir}`);
  lines.push(
    `Window: ${new Date(report.window.from).toISOString()} to ${new Date(report.window.to).toISOString()} (${report.window.hours}h)`
  );

  lines.push('Hours:');
  for (const h of report.hours) {
    lines.push(
      `  ${h.hour}  files=${h.files}  rows=${h.rows}  trades=${h.trades}  bytes=${h.compressedBytes}  unpublished=${h.unpublished.length}`
    );
  }

  lines.push(
    `Totals: rows=${report.totals.rows} trades=${report.totals.trades} repeats=${report.totals.repeats} beforeWindow=${report.totals.beforeWindow} badRows=${report.totals.badRows} compressedBytes=${report.totals.compressedBytes} rawBytes=${report.totals.rawBytes}`
  );

  if (report.gbPerDay !== null) {
    lines.push(`Size: ${report.gbPerDay.toFixed(3)} GB a day (from ${report.fullHours} full hours)`);
    const allStr = report.gbPerDayAllFiles !== null ? report.gbPerDayAllFiles.toFixed(3) : 'none';
    lines.push(`Size (all files): ${allStr} GB a day`);
    lines.push(`Budget ${DAILY_BUDGET_GB.toFixed(2)} GB a day: ${report.gbPerDay > DAILY_BUDGET_GB ? 'over' : 'within'}`);
  } else {
    lines.push(`Size: none (from ${report.fullHours} full hours)`);
    lines.push(`Budget ${DAILY_BUDGET_GB.toFixed(2)} GB a day: unknown`);
  }

  lines.push(`Top ${TOP_COINS_LIMIT} coins:`);
  if (report.coins.length === 0) {
    lines.push('  none');
  } else {
    for (const c of report.coins.slice(0, TOP_COINS_LIMIT)) {
      const est = c.estimatedGbPerDay !== null ? `${c.estimatedGbPerDay.toFixed(4)} GB/d` : 'n/a';
      lines.push(
        `  ${c.coin}  est=${est}  share=${(c.share * 100).toFixed(2)}%  trades=${c.trades}  dex=${c.dex ? 'yes' : 'no'}  listed=${c.listed ? 'yes' : 'no'}`
      );
    }
  }

  lines.push('Suggested cut:');
  if (report.suggestedCut.length === 0) {
    lines.push(
      report.gbPerDay !== null && report.gbPerDay > DAILY_BUDGET_GB ? '  none available (only dex coins)' : '  none needed'
    );
  } else {
    let remaining = report.gbPerDay ?? 0;
    for (const entry of report.suggestedCut) {
      remaining -= entry.estimatedGbPerDay;
      lines.push(`  drop ${entry.coin} (${entry.estimatedGbPerDay.toFixed(4)} GB/d)`);
    }
    lines.push(`  remaining estimate: ${Math.max(0, remaining).toFixed(4)} GB/d`);
  }

  if (report.lagMs) {
    const l = report.lagMs;
    lines.push(`Lag (ms): count=${l.count} p50=${l.p50} p90=${l.p90} p99=${l.p99} max=${l.max}`);
  } else {
    lines.push('Lag (ms): none');
  }

  lines.push('Gaps:');
  const reasons = Object.keys(report.gaps).sort(compareAsc);
  if (reasons.length === 0) {
    lines.push('  none');
  } else {
    for (const reason of reasons) {
      const g = report.gaps[reason];
      lines.push(`  ${reason}: ${(g.ms / 1000).toFixed(1)}s (${g.count})`);
    }
  }
  lines.push(
    `Time inside a recorded gap: ${(report.gapUnionMs / 1000).toFixed(1)}s of ${((report.window.to - report.window.from) / 1000).toFixed(1)}s`
  );

  lines.push('Unexplained silences:');
  if (report.unexplained.length === 0) {
    lines.push('  none');
  } else {
    for (const s of report.unexplained) {
      lines.push(`  ${new Date(s.from).toISOString()} to ${new Date(s.to).toISOString()} (${s.ms} ms)`);
    }
  }

  lines.push('Silences of the canary coins (BTC, ETH):');
  if (report.canarySilences.length === 0) {
    lines.push('  none');
  } else {
    for (const s of report.canarySilences) {
      lines.push(`  ${new Date(s.from).toISOString()} to ${new Date(s.to).toISOString()} (${s.ms} ms)`);
    }
  }

  lines.push(`Never subscribed: ${report.neverSubscribed.length > 0 ? report.neverSubscribed.join(', ') : 'none'}`);
  const refused = report.refused.map((entry) => `${entry.coin} ${(entry.ms / 1000).toFixed(1)}s`);
  lines.push(`Refused longer than the silence limit: ${refused.length > 0 ? refused.join(', ') : 'none'}`);
  lines.push(`Covered until: ${report.coveredUntil === null ? 'none' : new Date(report.coveredUntil).toISOString()}`);
  lines.push(`Problems: ${report.problems.length > 0 ? report.problems.join('; ') : 'none'}`);
  lines.push(`RESULT: ${report.ok ? 'OK' : 'NOT OK'}`);

  return lines.join('\n');
}

/** CLI entry point: returns 0 when OK, 2 when NOT OK, and 1 on bad args or unreadable folder. */
export async function main(
  argv: string[] = process.argv.slice(2),
  deps: ReportMainDeps = {}
): Promise<number> {
  const now = deps.now ?? (() => Date.now());
  const stdout = deps.stdout ?? ((text: string) => console.log(text));
  const stderr = deps.stderr ?? ((text: string) => console.error(text));

  let args: ParsedArgs;
  let report: ReportResult;
  try {
    args = parseArgs(argv, now());
    report = await buildReport(args.dir, args.from, args.to, args.maxSilenceMs);
  } catch (err) {
    stderr(err instanceof Error ? err.message : String(err));
    return 1;
  }

  stdout(args.json ? JSON.stringify(report, null, 2) : formatReport(report));
  return report.ok ? 0 : 2;
}

if (require.main === module) {
  main().then(
    (code) => process.exit(code),
    (err) => {
      console.error(err instanceof Error ? err.message : String(err));
      process.exit(1);
    }
  );
}
