/**
 * Independent coverage check for the Bybit USDT linear perpetual liquidation
 * stream recorder (`bybit-liquidation-recorder.ts`).
 *
 * Purpose:
 * Derives hour-by-hour frame/liquidation counts, receipt lag percentiles,
 * gap spans, unexplained connection silences, subscription completeness, and
 * folder byte size directly from the stored files under `--dir`.
 *
 * Inputs (`--dir`, typically `<out>/bybit-liquidation`):
 * - `YYYY-MM-DD/bybit-liquidation-HH.jsonl.gz` and `.partN.jsonl.gz` (published data)
 * - `gaps.jsonl` (recorded gap spans)
 * - `universe.jsonl` (`start` lines, list snapshots and per-batch `subscribed` confirmations)
 * - `heartbeat.json` (`coveredUntil`, how far the recorder says the files account for)
 * - `YYYY-MM-DD/bybit-canary-HH.jsonl.gz` and `.partN` (one `{t, conn}` row for every frame of the canary
 *   topic, see the recorder), the proof of life of each connection
 * - Files containing `.tmp`, `.crashed-`, or `.failed-` are treated as unpublished, those of the canary
 *   stream too.
 *
 * Unexplained silence:
 * A pong (`"op":"ping"`, `"op":"pong"` or `"ret_msg":"pong"`) is stored and counted as a row but is no
 * frame here: it shows that the socket answers, not that Bybit still pushes data. The frames of a
 * connection are its other data rows and its canary rows.
 * A connection is expected from its first `subscribed` line of a run until that
 * run is followed by another `start` line or all its symbols leave the list.
 * Within that time clipped to `[from, to]`, every pair of frame timestamps
 * (plus the end points) wider apart than `maxSilenceMs` has the union of the
 * eligible gap spans subtracted, and any remaining piece longer than
 * `maxSilenceMs` is reported. The same test then runs over the whole window with
 * the frames and gaps of all connections together, and reports with `conn` null
 * what no single connection reported, so time before the first recording cannot
 * pass unnoticed. Gap lines for single
 * symbols (`subscribe-failed`, `symbol-removed`) and for another stream
 * explain no silence (the canary stream is the exception: a loss of its rows explains the silence
 * they would have ended).
 *
 * Result:
 * OK needs frames, no unexplained silence, no unpublished file and no
 * unreadable line placed in the window, every symbol listed for longer than
 * `maxSilenceMs` subscribed in the latest run, none refused for longer than
 * that in the window, and a heartbeat whose
 * `coveredUntil` reaches the end of the window. A recorded gap is explained, not
 * absent: read the gap totals too.
 *
 * Known limit:
 * Cannot detect a single topic that stopped pushing while the canary topic and the WebSocket kept
 * flowing. A connection without canary rows (Bybit refused the canary) shows up as silent here whenever
 * it carries no liquidation for longer than the silence limit, because its pongs no longer count.
 *
 * Usage:
 * npx tsx scripts/research/stream-check.ts --dir <DIR> [--from <ISO-Z>] [--to <ISO-Z>] [--max-silence-ms <N>] [--json]
 */
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';

import {
  CANARY_STREAM,
  DATA_STREAM,
  STALE_AFTER_MS,
  TOPIC_PREFIX,
  type RecorderGap,
  type UniverseLine,
} from './bybit-liquidation-recorder';

const HOUR_MS = 3_600_000;
const CLOSE_GRACE_MS = 120_000;
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const ISO_UTC_Z_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?Z$/;

export interface HourRow {
  hour: string;
  files: number;
  frames: number;
  dataFrames: number;
  liquidations: number;
  symbols: number;
  unpublished: string[];
}

export interface GapLine {
  reason: string;
  conn: number | null;
  from: number;
  to: number;
  ms: number;
  symbolCount: number | null;
}

export interface Silence {
  /** Null: the silence of all connections together. */
  conn: number | null;
  from: number;
  to: number;
  ms: number;
}

export interface CheckReport {
  dir: string;
  from: number;
  to: number;
  hours: HourRow[];
  totals: { frames: number; liquidations: number; symbols: number; badRows: number };
  lagMs: { count: number; min: number; p50: number; p90: number; p99: number; max: number } | null;
  gaps: GapLine[];
  gapMsByReason: Record<string, number>;
  connections: { conn: number; frames: number; firstFrame: number | null; lastFrame: number | null }[];
  unexplained: Silence[];
  neverSubscribed: string[];
  failedSymbols: string[];
  refused: { symbol: string; ms: number }[];
  coveredUntil: number | null;
  problems: string[];
  /** Time in the window inside any gap that explains a silence. */
  gapUnionMs: number;
  bytes: { total: number; byDay: Record<string, number> };
  ok: boolean;
}

interface ParsedArgs {
  dir: string;
  from: number;
  to: number;
  maxSilenceMs: number;
  json: boolean;
}

interface RawGap {
  reason: string;
  conn: number | null;
  symbols: string[] | null;
  from: number;
  to: number;
  stream?: string;
}

/** Reasons that describe single symbols, so they explain no silence of a connection. */
const SYMBOL_REASONS = new Set(['subscribe-failed', 'symbol-removed']);

interface ConnAccumulator {
  frames: number;
  firstFrame: number | null;
  lastFrame: number | null;
  frameTimes: number[];
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** A reply to the client keepalive. It proves the socket answers, not that the venue still pushes data. */
function isPong(frame: Record<string, unknown>): boolean {
  return frame.op === 'pong' || frame.op === 'ping' || frame.ret_msg === 'pong';
}

function isWholeNonNegative(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

/** Nearest-rank percentile of values given as counts, so a busy day does not need every lag in memory. */
function histogramPercentile(values: readonly number[], counts: Map<number, number>, total: number, percentile: number): number {
  const rank = Math.max(1, Math.ceil((percentile / 100) * total));
  let seen = 0;
  for (const value of values) {
    seen += counts.get(value) ?? 0;
    if (seen >= rank) return value;
  }
  return values[values.length - 1];
}

/** The lines of a decompressed file, one string at a time: a whole busy hour does not fit in one string. */
function* bufferLines(buffer: Buffer): Generator<string> {
  let start = 0;
  while (start < buffer.length) {
    const found = buffer.indexOf(0x0a, start);
    const end = found === -1 ? buffer.length : found;
    yield buffer.toString('utf8', start, end);
    start = end + 1;
  }
}

/**
 * Unreadable lines that may belong to the window. `timeOf` gives the time of a readable line and null
 * otherwise, and an unreadable line is placed between the readable lines around it, so a line torn by an
 * old crash does not fail every later window.
 */
function badLinesInWindow(lines: readonly string[], timeOf: (line: string) => number | null, from: number, to: number): number {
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

/** The `t` of a universe line this check understands, else null. */
function universeTime(line: string): number | null {
  try {
    const parsed: unknown = JSON.parse(line);
    if (!isPlainObject(parsed) || typeof parsed.t !== 'number' || !Number.isFinite(parsed.t)) return null;
    const known = parsed.event === 'start' || parsed.event === 'universe' || (parsed.event === 'subscribed' && isWholeNonNegative(parsed.conn));
    return known ? parsed.t : null;
  } catch {
    return null;
  }
}

function spanMs(spans: readonly { from: number; to: number }[]): number {
  return spans.reduce((sum, span) => sum + span.to - span.from, 0);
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
    throw new Error(`--from (${new Date(resolvedFrom).toISOString()}) must be before --to (${new Date(resolvedTo).toISOString()})`);
  }

  return {
    dir,
    from: resolvedFrom,
    to: resolvedTo,
    maxSilenceMs,
    json,
  };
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
    if (t > f) {
      clipped.push({ from: f, to: t });
    }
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

export function unexplainedSilences(
  frameTimes: readonly number[],
  gaps: readonly { from: number; to: number }[],
  start: number,
  end: number,
  maxSilenceMs: number
): { from: number; to: number; ms: number }[] {
  if (start >= end) return [];

  const interior: number[] = [];
  for (const t of frameTimes) {
    if (t >= start && t <= end) {
      interior.push(t);
    }
  }
  interior.sort((a, b) => a - b);

  const points: number[] = [start, ...interior, end];
  const merged = mergeIntervals(gaps, start, end);
  const out: { from: number; to: number; ms: number }[] = [];

  for (let i = 0; i < points.length - 1; i++) {
    const a = points[i];
    const b = points[i + 1];
    if (b - a <= maxSilenceMs) continue;

    let cursor = a;
    for (const g of merged) {
      if (g.to <= cursor) continue;
      if (g.from >= b) break;
      if (g.from > cursor) {
        const pieceEnd = Math.min(b, g.from);
        const ms = pieceEnd - cursor;
        if (ms > maxSilenceMs) {
          out.push({ from: cursor, to: pieceEnd, ms });
        }
      }
      cursor = Math.max(cursor, Math.min(b, g.to));
      if (cursor >= b) break;
    }

    if (cursor < b) {
      const ms = b - cursor;
      if (ms > maxSilenceMs) {
        out.push({ from: cursor, to: b, ms });
      }
    }
  }

  return out;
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
          // The recorder renamed it while we were looking.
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
  const conn = g.conn === null ? null : isWholeNonNegative(g.conn) ? g.conn : null;
  if (g.conn !== null && g.conn !== undefined && !isWholeNonNegative(g.conn)) return null;
  const symbols =
    g.symbols === null || g.symbols === undefined
      ? null
      : Array.isArray(g.symbols) && g.symbols.every((s): s is string => typeof s === 'string')
        ? g.symbols
        : null;
  const stream = typeof g.stream === 'string' ? g.stream : undefined;
  return { reason: g.reason, conn, symbols, from: g.from, to: g.to, stream };
}

export function buildReport(dir: string, from: number, to: number, maxSilenceMs: number): CheckReport {
  const dirStat = fs.statSync(dir);
  if (!dirStat.isDirectory()) {
    throw new Error(`not a directory: ${dir}`);
  }
  fs.readdirSync(dir);

  const hours: HourRow[] = [];
  const hourMap = new Map<number, { row: HourRow; symbols: Set<string> }>();
  const firstHour = Math.floor(from / HOUR_MS) * HOUR_MS;
  for (let h = firstHour; h < to; h += HOUR_MS) {
    const row: HourRow = {
      hour: new Date(h).toISOString(),
      files: 0,
      frames: 0,
      dataFrames: 0,
      liquidations: 0,
      symbols: 0,
      unpublished: [],
    };
    hours.push(row);
    hourMap.set(h, { row, symbols: new Set<string>() });
  }

  let totalFrames = 0;
  let totalLiquidations = 0;
  const totalSymbols = new Set<string>();
  let badRows = 0;
  const lagCounts = new Map<number, number>();
  let lagTotal = 0;
  const connMap = new Map<number, ConnAccumulator>();

  const getConn = (connId: number): ConnAccumulator => {
    let acc = connMap.get(connId);
    if (!acc) {
      acc = { frames: 0, firstFrame: null, lastFrame: null, frameTimes: [] };
      connMap.set(connId, acc);
    }
    return acc;
  };

  for (let h = firstHour; h < to; h += HOUR_MS) {
    const iso = new Date(h).toISOString();
    const day = iso.slice(0, 10);
    const hh = iso.slice(11, 13);
    const dayDir = path.join(dir, day);
    const bucket = hourMap.get(h);
    if (!bucket || !fs.existsSync(dayDir)) continue;

    const entries = fs.readdirSync(dayDir);
    const publishedRe = new RegExp(`^${DATA_STREAM}-${hh}(?:\\.part\\d+)?\\.jsonl\\.gz$`);
    const canaryRe = new RegExp(`^${CANARY_STREAM}-${hh}(?:\\.part\\d+)?\\.jsonl\\.gz$`);
    const unpublishedPrefix = `${DATA_STREAM}-${hh}.`;
    const canaryUnpublishedPrefix = `${CANARY_STREAM}-${hh}.`;
    const publishedFiles: string[] = [];
    const canaryFiles: string[] = [];

    for (const name of entries.sort()) {
      if (isUnpublishedMarker(name) && (name.startsWith(unpublishedPrefix) || name.startsWith(canaryUnpublishedPrefix))) {
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }
      if (!isUnpublishedMarker(name) && publishedRe.test(name)) {
        publishedFiles.push(name);
      } else if (!isUnpublishedMarker(name) && canaryRe.test(name)) {
        canaryFiles.push(name);
      }
    }

    // The canary rows: one per frame of the canary topic, which Bybit pushes all the time. They are the
    // proof of life of a connection, because pongs are not (see `isPong`).
    canaryFiles.sort((a, b) => partSortOrder(a) - partSortOrder(b) || a.localeCompare(b));
    for (const name of canaryFiles) {
      let content: Buffer;
      try {
        content = zlib.gunzipSync(fs.readFileSync(path.join(dayDir, name)));
      } catch {
        badRows++;
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }
      for (const line of bufferLines(content)) {
        if (line.trim() === '') continue;
        let row: unknown;
        try {
          row = JSON.parse(line);
        } catch {
          badRows++;
          continue;
        }
        if (!isPlainObject(row) || typeof row.t !== 'number' || !Number.isFinite(row.t) || !isWholeNonNegative(row.conn)) {
          badRows++;
          continue;
        }
        if (row.t < from || row.t >= to) continue;
        getConn(row.conn).frameTimes.push(row.t);
      }
    }

    publishedFiles.sort((a, b) => partSortOrder(a) - partSortOrder(b) || a.localeCompare(b));

    for (const name of publishedFiles) {
      const fullPath = path.join(dayDir, name);
      let content: Buffer;
      try {
        content = zlib.gunzipSync(fs.readFileSync(fullPath));
      } catch {
        badRows++;
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }

      bucket.row.files++;
      for (const line of bufferLines(content)) {
        if (line.trim() === '') continue;
        let parsed: unknown;
        try {
          parsed = JSON.parse(line);
        } catch {
          badRows++;
          continue;
        }
        if (!isPlainObject(parsed)) {
          badRows++;
          continue;
        }
        const t = parsed.t;
        if (typeof t !== 'number' || !Number.isFinite(t)) {
          badRows++;
          continue;
        }
        if (t < from || t >= to) {
          continue;
        }
        if (!isWholeNonNegative(parsed.conn) || typeof parsed.raw !== 'string') {
          badRows++;
          continue;
        }

        const connId = parsed.conn;
        const rowHour = Math.floor(t / HOUR_MS) * HOUR_MS;
        const targetBucket = hourMap.get(rowHour) ?? bucket;
        targetBucket.row.frames++;
        totalFrames++;

        let rawParsed: unknown = null;
        try {
          rawParsed = JSON.parse(parsed.raw);
        } catch {
          // Counted below as a frame like any other.
        }

        const connAcc = getConn(connId);
        connAcc.frames++;
        connAcc.firstFrame = connAcc.firstFrame === null ? t : Math.min(connAcc.firstFrame, t);
        connAcc.lastFrame = connAcc.lastFrame === null ? t : Math.max(connAcc.lastFrame, t);
        // A pong only shows that the socket answers: it neither ends a silence nor proves the feed is alive.
        if (!(isPlainObject(rawParsed) && isPong(rawParsed))) connAcc.frameTimes.push(t);

        if (!isPlainObject(rawParsed)) continue;

        if (
          typeof rawParsed.topic === 'string' &&
          rawParsed.topic.startsWith(TOPIC_PREFIX) &&
          Array.isArray(rawParsed.data)
        ) {
          targetBucket.row.dataFrames++;
          for (const entry of rawParsed.data) {
            targetBucket.row.liquidations++;
            totalLiquidations++;
            if (isPlainObject(entry)) {
              if (typeof entry.s === 'string') {
                targetBucket.symbols.add(entry.s);
                totalSymbols.add(entry.s);
              }
              if (typeof entry.T === 'number' && Number.isFinite(entry.T)) {
                const lag = t - entry.T;
                lagCounts.set(lag, (lagCounts.get(lag) ?? 0) + 1);
                lagTotal++;
              }
            }
          }
        }
      }
    }
  }

  for (const { row, symbols } of hourMap.values()) {
    row.symbols = symbols.size;
  }

  let lagMs: CheckReport['lagMs'] = null;
  if (lagTotal > 0) {
    const values = [...lagCounts.keys()].sort((a, b) => a - b);
    const at = (percentile: number) => histogramPercentile(values, lagCounts, lagTotal, percentile);
    lagMs = { count: lagTotal, min: values[0], p50: at(50), p90: at(90), p99: at(99), max: values[values.length - 1] };
  }

  const problems: string[] = [];
  const explaining: RawGap[] = [];
  const gaps: GapLine[] = [];
  const gapMsByReason: Record<string, number> = {};
  const latestFailedTo = new Map<string, number>();
  const refusedSpans = new Map<string, { from: number; to: number }[]>();

  const gapLines = readNonEmptyLines(path.join(dir, 'gaps.jsonl'));
  badRows += badLinesInWindow(gapLines, (line) => parseRawGap(line)?.to ?? null, from, to);
  for (const line of gapLines) {
    const g = parseRawGap(line);
    if (!g) continue;
    // A loss in the canary stream is the only thing that can hide the proof of life of a healthy connection.
    if (!SYMBOL_REASONS.has(g.reason) && (g.stream === undefined || g.stream === DATA_STREAM || g.stream === CANARY_STREAM)) explaining.push(g);

    if (g.to >= from && g.from <= to) {
      const cFrom = Math.max(g.from, from);
      const cTo = Math.min(g.to, to);
      const ms = Math.max(0, cTo - cFrom);
      gaps.push({
        reason: g.reason,
        conn: g.conn,
        from: cFrom,
        to: cTo,
        ms,
        symbolCount: g.symbols ? g.symbols.length : null,
      });
      gapMsByReason[g.reason] = (gapMsByReason[g.reason] ?? 0) + ms;
    }

    if (g.reason === 'subscribe-failed' && g.symbols) {
      for (const sym of g.symbols) {
        if (g.to < to) latestFailedTo.set(sym, Math.max(g.to, latestFailedTo.get(sym) ?? g.to));
        const spans = refusedSpans.get(sym) ?? [];
        spans.push({ from: g.from, to: g.to });
        refusedSpans.set(sym, spans);
      }
    }
  }

  // The universe record, in the order the recorder wrote it.
  const members = new Map<number, Set<string>>();
  const expectedSince = new Map<number, number>();
  const expected = new Map<number, { from: number; to: number }[]>();
  const latestSubscribedBySymbol = new Map<string, number>();
  let lastUniverseSymbols: string[] = [];
  const listedSince = new Map<string, number>();
  const stopExpecting = (conn: number, at: number) => {
    const since = expectedSince.get(conn);
    if (since === undefined) return;
    expectedSince.delete(conn);
    expected.get(conn)?.push({ from: since, to: at });
  };

  const universePath = path.join(dir, 'universe.jsonl');
  if (!fs.existsSync(universePath)) problems.push('no universe record');
  const universeLines = readNonEmptyLines(universePath);
  badRows += badLinesInWindow(universeLines, universeTime, from, to);
  for (const line of universeLines) {
    if (universeTime(line) === null) continue;
    const u = JSON.parse(line) as Partial<UniverseLine> & { t: number };
    if (u.t >= to) continue;
    const strings = (list: unknown) => (Array.isArray(list) ? list.filter((s): s is string => typeof s === 'string') : []);

    if (u.event === 'start') {
      // A new process: nothing of an earlier run is subscribed or expected any more.
      for (const conn of [...expectedSince.keys()]) stopExpecting(conn, u.t);
      members.clear();
      // A run that started moments before the end has had no time to subscribe: its symbols are
      // still judged on what the run before it recorded.
      if (u.t <= to - maxSilenceMs) {
        latestSubscribedBySymbol.clear();
        listedSince.clear();
      }
    } else if (u.event === 'universe') {
      lastUniverseSymbols = strings(u.symbols);
      for (const sym of lastUniverseSymbols) if (!listedSince.has(sym)) listedSince.set(sym, u.t);
      for (const sym of strings(u.removed)) listedSince.delete(sym);
      for (const [conn, set] of members) {
        for (const sym of strings(u.removed)) set.delete(sym);
        if (set.size === 0) stopExpecting(conn, u.t);
      }
    } else if (u.event === 'subscribed' && isWholeNonNegative(u.conn)) {
      const set = members.get(u.conn) ?? new Set<string>();
      members.set(u.conn, set);
      if (!expected.has(u.conn)) expected.set(u.conn, []);
      if (!expectedSince.has(u.conn)) expectedSince.set(u.conn, u.t);
      for (const sym of strings(u.symbols)) {
        set.add(sym);
        latestSubscribedBySymbol.set(sym, Math.max(u.t, latestSubscribedBySymbol.get(sym) ?? u.t));
      }
    }
  }
  for (const conn of [...expectedSince.keys()]) stopExpecting(conn, to);

  const connections: CheckReport['connections'] = [];
  const unexplained: Silence[] = [];

  for (const connId of [...new Set<number>([...connMap.keys(), ...expected.keys()])].sort((a, b) => a - b)) {
    const acc = connMap.get(connId);
    connections.push({
      conn: connId,
      frames: acc?.frames ?? 0,
      firstFrame: acc?.firstFrame ?? null,
      lastFrame: acc?.lastFrame ?? null,
    });
    const connGaps = explaining.filter((g) => g.conn === connId || g.conn === null);
    for (const span of expected.get(connId) ?? []) {
      const start = Math.max(from, span.from);
      const end = Math.min(to, span.to);
      for (const s of unexplainedSilences(acc?.frameTimes ?? [], connGaps, start, end, maxSilenceMs)) {
        unexplained.push({ conn: connId, from: s.from, to: s.to, ms: s.ms });
      }
    }
  }

  // All connections together: what no single connection reports, such as the time before the first recording.
  const everyFrame = [...connMap.values()].flatMap((acc) => acc.frameTimes);
  for (const s of unexplainedSilences(everyFrame, [...explaining, ...unexplained], from, to, maxSilenceMs)) {
    unexplained.push({ conn: null, from: s.from, to: s.to, ms: s.ms });
  }

  const uniqueUniverse = [...new Set(lastUniverseSymbols)];
  // A symbol listed moments before the end of the window has had no time to be acknowledged.
  const neverSubscribed = uniqueUniverse
    .filter((s) => !latestSubscribedBySymbol.has(s) && (listedSince.get(s) ?? from) <= to - maxSilenceMs)
    .sort();
  const failedSymbols = uniqueUniverse
    .filter((s) => {
      const subT = latestSubscribedBySymbol.get(s);
      if (subT === undefined) return false;
      const failTo = latestFailedTo.get(s);
      return failTo !== undefined && failTo > subT;
    })
    .sort();
  const refused = [...refusedSpans]
    .map(([symbol, spans]) => ({ symbol, ms: spanMs(mergeIntervals(spans, from, to)) }))
    .filter((entry) => entry.ms > maxSilenceMs)
    .sort((a, b) => a.symbol.localeCompare(b.symbol));

  let coveredUntil: number | null = null;
  try {
    const beat: unknown = JSON.parse(fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8'));
    if (!isPlainObject(beat)) throw new Error('not an object');
    coveredUntil = typeof beat.coveredUntil === 'number' && Number.isFinite(beat.coveredUntil) ? beat.coveredUntil : null;
    if (coveredUntil === null || coveredUntil < to) {
      const upTo = coveredUntil === null ? 'none' : new Date(coveredUntil).toISOString();
      problems.push(`coverage recorded only up to ${upTo}`);
    }
  } catch {
    problems.push('no readable heartbeat.json');
  }
  const gapUnionMs = spanMs(mergeIntervals(explaining, from, to));

  const bytes = measureFolderBytes(dir);

  const ok =
    totalFrames > 0 &&
    unexplained.length === 0 &&
    badRows === 0 &&
    hours.every((h) => h.unpublished.length === 0) &&
    neverSubscribed.length === 0 &&
    failedSymbols.length === 0 &&
    refused.length === 0 &&
    problems.length === 0;

  return {
    dir,
    from,
    to,
    hours,
    totals: {
      frames: totalFrames,
      liquidations: totalLiquidations,
      symbols: totalSymbols.size,
      badRows,
    },
    lagMs,
    gaps,
    gapMsByReason,
    connections,
    unexplained,
    neverSubscribed,
    failedSymbols,
    refused,
    coveredUntil,
    problems,
    gapUnionMs,
    bytes,
    ok,
  };
}

export function formatReport(report: CheckReport): string {
  const lines: string[] = [];
  lines.push(`Dir: ${report.dir}`);
  lines.push(`Window: ${new Date(report.from).toISOString()} to ${new Date(report.to).toISOString()}`);

  lines.push('Hours:');
  for (const h of report.hours) {
    lines.push(
      `  ${h.hour}  files=${h.files}  frames=${h.frames}  dataFrames=${h.dataFrames}  liquidations=${h.liquidations}  symbols=${h.symbols}  unpublished=${h.unpublished.length}`
    );
  }

  lines.push(
    `Totals: frames=${report.totals.frames} liquidations=${report.totals.liquidations} symbols=${report.totals.symbols} badRows=${report.totals.badRows}`
  );

  if (report.lagMs) {
    const l = report.lagMs;
    lines.push(`Lag (ms): count=${l.count} min=${l.min} p50=${l.p50} p90=${l.p90} p99=${l.p99} max=${l.max}`);
  } else {
    lines.push('Lag (ms): none');
  }

  const gapCounts: Record<string, number> = {};
  for (const g of report.gaps) {
    gapCounts[g.reason] = (gapCounts[g.reason] ?? 0) + 1;
  }
  lines.push('Gaps:');
  const reasons = Object.keys(report.gapMsByReason).sort();
  if (reasons.length === 0) {
    lines.push('  none');
  } else {
    for (const reason of reasons) {
      const sec = (report.gapMsByReason[reason] / 1000).toFixed(1);
      lines.push(`  ${reason}: ${sec}s (${gapCounts[reason] ?? 0})`);
    }
  }

  lines.push('Connections:');
  if (report.connections.length === 0) {
    lines.push('  none');
  } else {
    for (const c of report.connections) {
      const first = c.firstFrame !== null ? new Date(c.firstFrame).toISOString() : 'none';
      const last = c.lastFrame !== null ? new Date(c.lastFrame).toISOString() : 'none';
      lines.push(`  conn=${c.conn} frames=${c.frames} first=${first} last=${last}`);
    }
  }

  lines.push('Unexplained silences:');
  if (report.unexplained.length === 0) {
    lines.push('  none');
  } else {
    for (const s of report.unexplained) {
      lines.push(`  conn=${s.conn ?? 'all'} ${new Date(s.from).toISOString()} to ${new Date(s.to).toISOString()} (${s.ms} ms)`);
    }
  }

  lines.push(`Never subscribed: ${report.neverSubscribed.length > 0 ? report.neverSubscribed.join(', ') : 'none'}`);
  lines.push(`Failed symbols: ${report.failedSymbols.length > 0 ? report.failedSymbols.join(', ') : 'none'}`);
  const refused = report.refused.map((entry) => `${entry.symbol} ${(entry.ms / 1000).toFixed(1)}s`);
  lines.push(`Refused longer than the silence limit: ${refused.length > 0 ? refused.join(', ') : 'none'}`);
  lines.push(
    `Time inside a recorded gap: ${(report.gapUnionMs / 1000).toFixed(1)}s of ${((report.to - report.from) / 1000).toFixed(1)}s`
  );
  lines.push(`Covered until: ${report.coveredUntil === null ? 'none' : new Date(report.coveredUntil).toISOString()}`);
  lines.push(`Problems: ${report.problems.length > 0 ? report.problems.join('; ') : 'none'}`);

  const totalMb = (report.bytes.total / (1024 * 1024)).toFixed(2);
  const dayParts = Object.keys(report.bytes.byDay)
    .sort()
    .map((d) => `${d}=${(report.bytes.byDay[d] / (1024 * 1024)).toFixed(2)}MB`);
  lines.push(`Size: ${totalMb} MB (${dayParts.length > 0 ? dayParts.join(', ') : 'no daily folders'})`);

  lines.push(`RESULT: ${report.ok ? 'OK' : 'NOT OK'}`);
  return lines.join('\n');
}

export function main(argv: string[] = process.argv.slice(2)): number {
  let args: ParsedArgs;
  let report: CheckReport;
  try {
    args = parseArgs(argv, Date.now());
    report = buildReport(args.dir, args.from, args.to, args.maxSilenceMs);
  } catch (err) {
    console.error(err instanceof Error ? err.message : String(err));
    return 1;
  }

  console.log(args.json ? JSON.stringify(report, null, 2) : formatReport(report));
  return report.ok ? 0 : 2;
}

if (require.main === module) {
  process.exit(main());
}
