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
 * - `universe.jsonl` (universe snapshots and per-batch `subscribed` confirmations)
 * - Files containing `.tmp`, `.crashed-`, or `.failed-` are treated as unpublished.
 *
 * Unexplained silence:
 * For each connection `conn` (active in `[from, to)` or subscribed before `to`),
 * its expected interval is `[max(from, firstSubscribedAt), to]`. Every consecutive
 * pair of frame timestamps in that interval (plus the interval endpoints) spaced
 * wider than `maxSilenceMs` has the union of eligible gap spans subtracted; any
 * remaining piece longer than `maxSilenceMs` is reported as an unexplained silence.
 *
 * Known limit:
 * Cannot detect a topic that silently stopped pushing while the WebSocket
 * connection kept answering client pings (pong frames still advance frame times).
 *
 * Usage:
 * npx tsx scripts/research/stream-check.ts --dir <DIR> [--from <ISO-Z>] [--to <ISO-Z>] [--max-silence-ms <N>] [--json]
 */
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';

import {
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
  conn: number;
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

interface ConnAccumulator {
  frames: number;
  firstFrame: number | null;
  lastFrame: number | null;
  frameTimes: number[];
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isWholeNonNegative(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function nearestRankPercentile(sorted: readonly number[], percentile: number): number {
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil((percentile / 100) * sorted.length) - 1));
  return sorted[index];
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
        const size = fs.statSync(fullPath).size;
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
  const lags: number[] = [];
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
    const unpublishedPrefix = `${DATA_STREAM}-${hh}.`;
    const publishedFiles: string[] = [];

    for (const name of entries.sort()) {
      if (isUnpublishedMarker(name) && name.startsWith(unpublishedPrefix)) {
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }
      if (!isUnpublishedMarker(name) && publishedRe.test(name)) {
        publishedFiles.push(name);
      }
    }

    publishedFiles.sort((a, b) => partSortOrder(a) - partSortOrder(b) || a.localeCompare(b));

    for (const name of publishedFiles) {
      const fullPath = path.join(dayDir, name);
      let text: string;
      try {
        text = zlib.gunzipSync(fs.readFileSync(fullPath)).toString('utf8');
      } catch {
        badRows++;
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }

      bucket.row.files++;
      const lines = text.split('\n');
      for (const line of lines) {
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

        const connAcc = getConn(connId);
        connAcc.frames++;
        connAcc.firstFrame = connAcc.firstFrame === null ? t : Math.min(connAcc.firstFrame, t);
        connAcc.lastFrame = connAcc.lastFrame === null ? t : Math.max(connAcc.lastFrame, t);
        connAcc.frameTimes.push(t);

        let rawParsed: unknown;
        try {
          rawParsed = JSON.parse(parsed.raw);
        } catch {
          continue;
        }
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
                lags.push(t - entry.T);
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
  if (lags.length > 0) {
    const sorted = [...lags].sort((a, b) => a - b);
    lagMs = {
      count: sorted.length,
      min: sorted[0],
      p50: nearestRankPercentile(sorted, 50),
      p90: nearestRankPercentile(sorted, 90),
      p99: nearestRankPercentile(sorted, 99),
      max: sorted[sorted.length - 1],
    };
  }

  const rawGaps: RawGap[] = [];
  const gaps: GapLine[] = [];
  const gapMsByReason: Record<string, number> = {};
  const latestFailedTo = new Map<string, number>();

  for (const line of readNonEmptyLines(path.join(dir, 'gaps.jsonl'))) {
    const g = parseRawGap(line);
    if (!g) continue;
    rawGaps.push(g);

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

    if (g.reason === 'subscribe-failed' && g.to < to && g.symbols) {
      for (const sym of g.symbols) {
        const prev = latestFailedTo.get(sym);
        if (prev === undefined || g.to > prev) {
          latestFailedTo.set(sym, g.to);
        }
      }
    }
  }

  const firstSubscribedByConn = new Map<number, number>();
  const subscribedBeforeToConns = new Set<number>();
  const latestSubscribedBySymbol = new Map<string, number>();
  let lastUniverseSymbols: string[] = [];

  for (const line of readNonEmptyLines(path.join(dir, 'universe.jsonl'))) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(line);
    } catch {
      continue;
    }
    if (!isPlainObject(parsed)) continue;
    const u = parsed as Partial<UniverseLine>;
    if (typeof u.t !== 'number' || !Number.isFinite(u.t)) continue;

    if (u.event === 'universe' && Array.isArray(u.symbols)) {
      if (u.t < to) {
        lastUniverseSymbols = u.symbols.filter((s): s is string => typeof s === 'string');
      }
    } else if (u.event === 'subscribed' && isWholeNonNegative(u.conn) && Array.isArray(u.symbols)) {
      const prevFirst = firstSubscribedByConn.get(u.conn);
      if (prevFirst === undefined || u.t < prevFirst) {
        firstSubscribedByConn.set(u.conn, u.t);
      }
      if (u.t < to) {
        subscribedBeforeToConns.add(u.conn);
        for (const sym of u.symbols) {
          if (typeof sym !== 'string') continue;
          const prevSub = latestSubscribedBySymbol.get(sym);
          if (prevSub === undefined || u.t > prevSub) {
            latestSubscribedBySymbol.set(sym, u.t);
          }
        }
      }
    }
  }

  const allConnIds = new Set<number>([...connMap.keys(), ...subscribedBeforeToConns]);
  const sortedConnIds = [...allConnIds].sort((a, b) => a - b);

  const connections: CheckReport['connections'] = [];
  const unexplained: Silence[] = [];

  for (const connId of sortedConnIds) {
    const acc = connMap.get(connId);
    connections.push({
      conn: connId,
      frames: acc?.frames ?? 0,
      firstFrame: acc?.firstFrame ?? null,
      lastFrame: acc?.lastFrame ?? null,
    });

    const firstSubT = firstSubscribedByConn.get(connId);
    const start = firstSubT !== undefined ? Math.max(from, firstSubT) : from;
    const end = to;
    if (start >= end) continue;

    const connGaps = rawGaps.filter((g) => {
      if (g.conn !== connId && g.conn !== null) return false;
      if (g.reason === 'subscribe-failed' || g.reason === 'late-row') return false;
      if (g.stream !== undefined && g.stream !== DATA_STREAM) return false;
      return true;
    });

    const silences = unexplainedSilences(acc?.frameTimes ?? [], connGaps, start, end, maxSilenceMs);
    for (const s of silences) {
      unexplained.push({ conn: connId, from: s.from, to: s.to, ms: s.ms });
    }
  }

  const uniqueUniverse = [...new Set(lastUniverseSymbols)];
  const neverSubscribed = uniqueUniverse.filter((s) => !latestSubscribedBySymbol.has(s)).sort();
  const failedSymbols = uniqueUniverse
    .filter((s) => {
      const subT = latestSubscribedBySymbol.get(s);
      if (subT === undefined) return false;
      const failTo = latestFailedTo.get(s);
      return failTo !== undefined && failTo > subT;
    })
    .sort();

  const bytes = measureFolderBytes(dir);

  const ok =
    totalFrames > 0 &&
    unexplained.length === 0 &&
    badRows === 0 &&
    hours.every((h) => h.unpublished.length === 0) &&
    neverSubscribed.length === 0 &&
    failedSymbols.length === 0;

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
      lines.push(`  conn=${s.conn} ${new Date(s.from).toISOString()} to ${new Date(s.to).toISOString()} (${s.ms} ms)`);
    }
  }

  lines.push(`Never subscribed: ${report.neverSubscribed.length > 0 ? report.neverSubscribed.join(', ') : 'none'}`);
  lines.push(`Failed symbols: ${report.failedSymbols.length > 0 ? report.failedSymbols.join(', ') : 'none'}`);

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
