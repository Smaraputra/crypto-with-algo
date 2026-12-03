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
 * Frames and evidence:
 * Every row is read as a stream (a gzip stream parsed line by line, never a whole hour in memory), so the
 * memory of a check does not depend on the size of an hour. A row must parse, so must the frame inside it.
 * An unparsable frame, an invalid liquidation entry, a row dated outside the hour of its file and a part
 * file whose content is byte for byte the content of another part of the same hour are bad rows or problems
 * and are never evidence of health. A pong, a subscription reply or any other control reply (`isControlReply`)
 * is stored and counted as a row but is no frame here: it shows that the socket answers, not that Bybit still
 * pushes data. The frames of a connection are its liquidation frames (a topic of the stream with at least one
 * valid entry) and its canary rows. Every UTC hour of the window that is not entirely inside a recorded
 * gap needs a published data file with at least one such liquidation frame: canaries alone never stand in
 * for it.
 *
 * Unexplained silence:
 * A connection is expected from its first `subscribed` line of a run until that
 * run is followed by another `start` line or all its symbols leave the list.
 * Within that time clipped to `[from, to]`, every pair of frame timestamps
 * (plus the end points) wider apart than `maxSilenceMs` has the union of the
 * eligible gap spans subtracted, and any remaining piece longer than
 * `maxSilenceMs` is reported. The same test then runs over the whole window with
 * the frames and gaps of all connections together, and reports with `conn` null
 * what no single connection reported, so time before the first recording cannot
 * pass unnoticed. A gap line explains a silence only when it is valid (a known reason, a `conn` that is null
 * or a connection number, `symbols` null or a list of strings) and it names every symbol the connection
 * carried at that time (a gap of one symbol of a shard explains nothing of the shard). Gap lines for single
 * symbols (`subscribe-failed`, `symbol-removed`) and for another stream explain no silence (the canary
 * stream is the exception: a loss of its rows explains the silence they would have ended). The default
 * `maxSilenceMs` is the recorder's own canary limit plus its tick (`CANARY_JUDGED_LIMIT_MS`), so a feed the
 * recorder accepts is never called silent here.
 *
 * Parts ledger:
 * With `parts.jsonl` (one line per published part: stream, hour, file name, rows and the sha256 of the
 * decompressed content), every entry whose hour lies in the window must find a published part of that stream
 * and hour with that content and row count, matched by content and not by name (a part that was lost and
 * whose name was taken again by a later run still shows as lost). A restart inside an hour makes a second
 * part, and without the ledger the loss of either part would leave the other looking like a whole hour. A
 * part with no row is never called a duplicate of another empty part. The ledger is read twice, before and after
 * the folder scan: a published part of the window that is in neither read is named as an UNLEDGERED PART (a
 * note with the part and its hour, and a count in the Totals line, never a problem: a crash between the publish
 * and the ledger line leaves one). A later loss of such a part cannot be detected.
 *
 * Result:
 * OK needs frames, a liquidation frame in every hour that no gap covers, no unexplained silence, no
 * unpublished file and no unreadable line placed in the window, a universe record with at least one line,
 * every symbol listed for longer than `maxSilenceMs` subscribed in the latest run after it was last listed,
 * none refused for longer than that in the window, and a heartbeat whose
 * `coveredUntil` reaches the end of the window. A `.tmp` name that is the same file as a published name (a
 * link that succeeded and an unlink that did not) counts as published. A recorded gap is explained, not
 * absent: read the gap totals too.
 *
 * Known limit:
 * Cannot detect a single topic that stopped pushing while the canary topic and the WebSocket kept
 * flowing. A connection without an acknowledged canary shows up as silent here whenever it carries no
 * liquidation for longer than the silence limit, because its pongs do not count. Two parts of one hour are
 * called duplicates only when their content is identical, not when they merely overlap.
 *
 * Window:
 * The default window is the last 24 full hours. A recorder that started later than that has nothing before its
 * first recording, so the check reads NOT OK until it has run for the whole window: the output then says
 * "window starts before the first recording at <iso>", and `--from <ISO-Z>` starts the window later.
 *
 * Usage:
 * npx tsx scripts/research/stream-check.ts --dir <DIR> [--from <ISO-Z>] [--to <ISO-Z>] [--max-silence-ms <N>] [--json]
 * npx tsx scripts/research/stream-check.ts --help
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import type { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { StringDecoder } from 'node:string_decoder';
import zlib from 'node:zlib';

import {
  CANARY_JUDGED_LIMIT_MS,
  CANARY_STREAM,
  DATA_STREAM,
  RECORDER_GAP_REASONS,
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
  /** Rows dated outside the hour of the file that holds them. */
  misfiled: number;
  /** Parts of this hour whose content equals the content of an earlier part of the same stream. */
  duplicates: string[];
  firstFrame: number | null;
  lastFrame: number | null;
  /** The longest time between two rows of one file, in the order they were written. */
  longestPauseMs: number;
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
  /** The earliest time the universe record shows the recorder running, or null when it shows none. */
  firstRecordingAt: number | null;
  /**
   * Published parts of the window that are in no read of `parts.jsonl` (one before the folder scan, one after).
   * A note, not a problem: a crash between the publish and its ledger line leaves one. A later loss of such a
   * part cannot be detected, because nothing says it was ever there.
   */
  unledgeredParts: { file: string; hour: string }[];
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
  /** The frames that count as proof of life, as runs (see `FrameClusters`), not as one number per frame. */
  clusters: FrameClusters;
}

/** The gap reasons a recorder writes. A line with any other reason explains nothing. */
const KNOWN_GAP_REASONS: ReadonlySet<string> = new Set(RECORDER_GAP_REASONS);

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** A reply to the client keepalive. It proves the socket answers, not that the venue still pushes data. */
function isPong(frame: Record<string, unknown>): boolean {
  return frame.op === 'pong' || frame.op === 'ping' || frame.ret_msg === 'pong';
}

/** A pong or a reply to a subscribe or unsubscribe request: the socket answers, the feed is not shown to push. */
function isControlReply(frame: Record<string, unknown>): boolean {
  return isPong(frame) || frame.op === 'subscribe' || frame.op === 'unsubscribe' || (typeof frame.req_id === 'string' && typeof frame.success === 'boolean');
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

/**
 * Calls `onLine` for every line of a gzip stream as it is inflated, so the memory used does not depend on the
 * size of the file. Rejects when the stream is not valid gzip (the lines before that point were already given).
 */
export async function scanGzipLines(input: Readable, onLine: (line: string) => void, hash?: crypto.Hash): Promise<void> {
  const decoder = new StringDecoder('utf8');
  let rest = '';
  await pipeline(input, zlib.createGunzip(), async (source: AsyncIterable<Buffer>) => {
    for await (const chunk of source) {
      hash?.update(chunk);
      rest += decoder.write(chunk);
      let from = 0;
      for (let nl = rest.indexOf('\n', from); nl !== -1; nl = rest.indexOf('\n', from)) {
        onLine(rest.slice(from, nl));
        from = nl + 1;
      }
      rest = rest.slice(from);
    }
    rest += decoder.end();
    if (rest !== '') onLine(rest);
  });
}

/**
 * The frames of one stream as runs: points no further apart than `gapMs` form one run `[lo, hi]`, so the
 * silences wider than `gapMs` are exactly the spaces between runs, and the memory is one pair per silence
 * instead of one number per frame.
 */
export class FrameClusters {
  readonly runs: Array<{ lo: number; hi: number }> = [];

  constructor(private readonly gapMs: number) {}

  add(t: number): void {
    this.addRun(t, t);
  }

  addRun(lo: number, hi: number): void {
    const runs = this.runs;
    const last = runs[runs.length - 1];
    if (last === undefined || lo - last.hi > this.gapMs) {
      runs.push({ lo, hi });
      return;
    }
    if (lo >= last.lo) {
      // The usual case, frames in time order: it extends the last run.
      last.hi = Math.max(last.hi, hi);
      return;
    }
    // Out of order: merge every run this one touches (closer than the gap, or overlapping).
    let i = 0;
    while (i < runs.length && runs[i].hi + this.gapMs < lo) i++;
    let j = i;
    let mergedLo = lo;
    let mergedHi = hi;
    while (j < runs.length && runs[j].lo - this.gapMs <= hi) {
      mergedLo = Math.min(mergedLo, runs[j].lo);
      mergedHi = Math.max(mergedHi, runs[j].hi);
      j++;
    }
    runs.splice(i, j - i, { lo: mergedLo, hi: mergedHi });
  }

  merge(other: FrameClusters): void {
    for (const run of other.runs) this.addRun(run.lo, run.hi);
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
  // The recorder accepts a canary every CANARY_STALE_AFTER_MS and judges it only on a tick: the check must
  // not call that silent.
  let maxSilenceMs = CANARY_JUDGED_LIMIT_MS;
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

/** The pieces of `[a, b]` that no gap covers and that are longer than `maxSilenceMs`. */
function subtractGaps(
  a: number,
  b: number,
  merged: readonly { from: number; to: number }[],
  maxSilenceMs: number,
  out: { from: number; to: number; ms: number }[]
): void {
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

/**
 * The silences inside `[start, end]` of a stream given as runs of frames, with the gap spans taken off. The
 * points are `start`, the frames inside the window and `end`, and a silence is a pair of neighbours further
 * apart than `maxSilenceMs`: with runs, those are the two edges and the spaces between runs.
 */
export function silencesOfRuns(
  runs: readonly { lo: number; hi: number }[],
  gaps: readonly { from: number; to: number }[],
  start: number,
  end: number,
  maxSilenceMs: number
): { from: number; to: number; ms: number }[] {
  if (start >= end) return [];
  const merged = mergeIntervals(gaps, start, end);
  const out: { from: number; to: number; ms: number }[] = [];
  const inside = runs.filter((r) => r.hi >= start && r.lo <= end);
  const candidates: Array<[number, number]> = [];
  if (inside.length === 0) {
    candidates.push([start, end]);
  } else {
    // A run that began before the window has a frame within `maxSilenceMs` after `start`: no silence at that edge.
    if (inside[0].lo > start) candidates.push([start, inside[0].lo]);
    for (let i = 0; i < inside.length - 1; i++) candidates.push([inside[i].hi, inside[i + 1].lo]);
    if (inside[inside.length - 1].hi < end) candidates.push([inside[inside.length - 1].hi, end]);
  }
  for (const [a, b] of candidates) {
    if (b - a <= maxSilenceMs) continue;
    subtractGaps(a, b, merged, maxSilenceMs, out);
  }
  return out;
}

export function unexplainedSilences(
  frameTimes: readonly number[],
  gaps: readonly { from: number; to: number }[],
  start: number,
  end: number,
  maxSilenceMs: number
): { from: number; to: number; ms: number }[] {
  const clusters = new FrameClusters(maxSilenceMs);
  for (const t of frameTimes) clusters.add(t);
  return silencesOfRuns(clusters.runs, gaps, start, end, maxSilenceMs);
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

/**
 * A gap line, or null when it cannot be read at all (not JSON, no numbers for its span). `valid` is false
 * for a line whose reason is unknown, whose `conn` is missing or not null or a connection number, or whose
 * `symbols` is missing or not null or a list of strings: such a line explains nothing.
 */
function parseRawGap(line: string): (RawGap & { valid: boolean }) | null {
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
  const connOk = g.conn === null || isWholeNonNegative(g.conn);
  const symbolsOk = g.symbols === null || (Array.isArray(g.symbols) && g.symbols.every((s): s is string => typeof s === 'string'));
  const stream = typeof g.stream === 'string' ? g.stream : undefined;
  return {
    reason: g.reason,
    conn: connOk ? (g.conn as number | null) : null,
    symbols: symbolsOk ? (g.symbols as string[] | null) : null,
    from: g.from,
    to: g.to,
    stream,
    valid: KNOWN_GAP_REASONS.has(g.reason) && connOk && symbolsOk,
  };
}

interface PartEntry {
  t: number;
  stream: string;
  hour: number;
  file: string;
  rows: number | null;
  sha256: string | null;
}

/** A line of `parts.jsonl`, or null when it cannot be read as one. */
function parsePartEntry(line: string): PartEntry | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(line);
  } catch {
    return null;
  }
  if (!isPlainObject(parsed)) return null;
  const { t, stream, hour, file, rows, sha256 } = parsed;
  if (typeof t !== 'number' || !Number.isFinite(t)) return null;
  if (typeof stream !== 'string' || typeof file !== 'string') return null;
  if (typeof hour !== 'number' || !Number.isFinite(hour)) return null;
  if (rows !== null && !isWholeNonNegative(rows)) return null;
  if (sha256 !== null && (typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256))) return null;
  return { t, stream, hour, file, rows: rows as number | null, sha256: sha256 as string | null };
}

interface ScanContext {
  from: number;
  to: number;
  hourStart: number;
  gapMs: number;
}

interface DataScan {
  /** Non-empty lines of the whole file, whatever the window. */
  rows: number;
  frames: number;
  dataFrames: number;
  liquidations: number;
  bad: number;
  misfiled: number;
  firstFrame: number | null;
  lastFrame: number | null;
  longestPauseMs: number;
  symbols: Set<string>;
  lags: Map<number, number>;
  lagTotal: number;
  conns: Map<number, ConnAccumulator>;
  sha256: string;
}

interface CanaryScan {
  rows: number;
  bad: number;
  misfiled: number;
  conns: Map<number, FrameClusters>;
  sha256: string;
}

/** One published data file, read as a stream. Its result is merged only when the whole file was readable. */
export async function scanDataFile(input: Readable, ctx: ScanContext): Promise<DataScan> {
  const scan: DataScan = {
    rows: 0,
    frames: 0,
    dataFrames: 0,
    liquidations: 0,
    bad: 0,
    misfiled: 0,
    firstFrame: null,
    lastFrame: null,
    longestPauseMs: 0,
    symbols: new Set<string>(),
    lags: new Map<number, number>(),
    lagTotal: 0,
    conns: new Map<number, ConnAccumulator>(),
    sha256: '',
  };
  const hourEnd = ctx.hourStart + HOUR_MS;
  let previous: number | null = null;
  const hash = crypto.createHash('sha256');
  await scanGzipLines(
    input,
    (line) => {
      if (line.trim() === '') return;
      scan.rows++;
      let row: unknown;
      try {
        row = JSON.parse(line);
      } catch {
        scan.bad++;
        return;
      }
      if (!isPlainObject(row) || typeof row.t !== 'number' || !Number.isFinite(row.t)) {
        scan.bad++;
        return;
      }
      const t = row.t;
      if (t < ctx.hourStart || t >= hourEnd) {
        scan.misfiled++;
        scan.bad++;
        return;
      }
      if (previous !== null) scan.longestPauseMs = Math.max(scan.longestPauseMs, Math.abs(t - previous));
      previous = t;
      if (t < ctx.from || t >= ctx.to) return;
      if (!isWholeNonNegative(row.conn) || typeof row.raw !== 'string') {
        scan.bad++;
        return;
      }
      let frame: unknown;
      try {
        frame = JSON.parse(row.raw);
      } catch {
        // Not a frame: never health evidence.
        scan.bad++;
        return;
      }
      if (!isPlainObject(frame)) {
        scan.bad++;
        return;
      }
      scan.frames++;
      scan.firstFrame = scan.firstFrame === null ? t : Math.min(scan.firstFrame, t);
      scan.lastFrame = scan.lastFrame === null ? t : Math.max(scan.lastFrame, t);
      let acc = scan.conns.get(row.conn);
      if (!acc) {
        acc = { frames: 0, firstFrame: null, lastFrame: null, clusters: new FrameClusters(ctx.gapMs) };
        scan.conns.set(row.conn, acc);
      }
      acc.frames++;
      acc.firstFrame = acc.firstFrame === null ? t : Math.min(acc.firstFrame, t);
      acc.lastFrame = acc.lastFrame === null ? t : Math.max(acc.lastFrame, t);
      // A control reply shows that the socket answers, never that the feed is alive.
      if (isControlReply(frame)) return;
      if (typeof frame.topic !== 'string' || !frame.topic.startsWith(TOPIC_PREFIX)) return;
      if (!Array.isArray(frame.data)) {
        scan.bad++;
        return;
      }
      let valid = 0;
      for (const entry of frame.data) {
        if (isPlainObject(entry) && typeof entry.s === 'string' && typeof entry.T === 'number' && Number.isFinite(entry.T)) {
          valid++;
          scan.liquidations++;
          scan.symbols.add(entry.s);
          const lag = t - entry.T;
          scan.lags.set(lag, (scan.lags.get(lag) ?? 0) + 1);
          scan.lagTotal++;
        } else {
          scan.bad++;
        }
      }
      if (valid > 0) {
        scan.dataFrames++;
        acc.clusters.add(t);
      }
    },
    hash
  );
  scan.sha256 = hash.digest('hex');
  return scan;
}

/** One published canary file, read as a stream: one `{t, conn}` row for every frame of the canary topic. */
async function scanCanaryFile(input: Readable, ctx: ScanContext): Promise<CanaryScan> {
  const scan: CanaryScan = { rows: 0, bad: 0, misfiled: 0, conns: new Map<number, FrameClusters>(), sha256: '' };
  const hourEnd = ctx.hourStart + HOUR_MS;
  const hash = crypto.createHash('sha256');
  await scanGzipLines(
    input,
    (line) => {
      if (line.trim() === '') return;
      scan.rows++;
      let row: unknown;
      try {
        row = JSON.parse(line);
      } catch {
        scan.bad++;
        return;
      }
      if (!isPlainObject(row) || typeof row.t !== 'number' || !Number.isFinite(row.t) || !isWholeNonNegative(row.conn)) {
        scan.bad++;
        return;
      }
      if (row.t < ctx.hourStart || row.t >= hourEnd) {
        scan.misfiled++;
        scan.bad++;
        return;
      }
      if (row.t < ctx.from || row.t >= ctx.to) return;
      let clusters = scan.conns.get(row.conn);
      if (!clusters) {
        clusters = new FrameClusters(ctx.gapMs);
        scan.conns.set(row.conn, clusters);
      }
      clusters.add(row.t);
    },
    hash
  );
  scan.sha256 = hash.digest('hex');
  return scan;
}

/** True when a name with `.tmp` in it is one file with a published name of the same hour (a link that held, an unlink that did not). */
function isHardLinkOfPublished(dayDir: string, name: string, published: readonly string[]): boolean {
  if (!name.includes('.tmp')) return false;
  try {
    const own = fs.statSync(path.join(dayDir, name));
    if (own.nlink < 2) return false;
    return published.some((other) => {
      const st = fs.statSync(path.join(dayDir, other));
      return st.ino === own.ino && st.dev === own.dev;
    });
  } catch {
    return false;
  }
}

function coveredBy(gaps: readonly { from: number; to: number }[], start: number, end: number): boolean {
  const merged = mergeIntervals(gaps, start, end);
  return merged.length === 1 && merged[0].from <= start && merged[0].to >= end;
}

export async function buildReport(dir: string, from: number, to: number, maxSilenceMs: number): Promise<CheckReport> {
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
      misfiled: 0,
      duplicates: [],
      firstFrame: null,
      lastFrame: null,
      longestPauseMs: 0,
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
  /** Every readable published part: by stream, hour and content, for the check against the parts ledger. */
  const partsFound = new Map<string, { file: string; rows: number }>();
  const publishedNames = new Set<string>();

  // The ledger is read BEFORE the hour folders: a ledger line always follows its publish, so every part it lists
  // is on disk already when the folders are read. Read after the scan, a part published during the scan would
  // be listed and yet not found.
  const ledgerLines = readNonEmptyLines(path.join(dir, 'parts.jsonl'));

  const getConn = (connId: number): ConnAccumulator => {
    let acc = connMap.get(connId);
    if (!acc) {
      acc = { frames: 0, firstFrame: null, lastFrame: null, clusters: new FrameClusters(maxSilenceMs) };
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
    const markers: string[] = [];

    for (const name of entries.sort()) {
      if (isUnpublishedMarker(name) && (name.startsWith(unpublishedPrefix) || name.startsWith(canaryUnpublishedPrefix))) {
        markers.push(name);
        continue;
      }
      if (!isUnpublishedMarker(name) && publishedRe.test(name)) {
        publishedFiles.push(name);
      } else if (!isUnpublishedMarker(name) && canaryRe.test(name)) {
        canaryFiles.push(name);
      }
    }
    for (const name of markers) {
      // A temporary name that is the same file as a published one is published data with a leftover name.
      if (!isHardLinkOfPublished(dayDir, name, [...publishedFiles, ...canaryFiles])) bucket.row.unpublished.push(`${day}/${name}`);
    }

    const ctx: ScanContext = { from, to, hourStart: h, gapMs: maxSilenceMs };

    // The canary rows: one per frame of the canary topic, which Bybit pushes all the time. They are the
    // proof of life of a connection, because pongs are not (see `isControlReply`).
    canaryFiles.sort((a, b) => partSortOrder(a) - partSortOrder(b) || a.localeCompare(b));
    const canarySeen = new Map<string, string>();
    for (const name of canaryFiles) {
      let scan: CanaryScan;
      try {
        scan = await scanCanaryFile(fs.createReadStream(path.join(dayDir, name)), ctx);
      } catch {
        badRows++;
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }
      publishedNames.add(`${day}/${name}`);
      partsFound.set(`${CANARY_STREAM}|${h}|${scan.sha256}`, { file: `${day}/${name}`, rows: scan.rows });
      // A part with no row has the content of every other empty part: it is no copy of anything.
      const twin = scan.rows > 0 ? canarySeen.get(scan.sha256) : undefined;
      if (twin !== undefined) {
        bucket.row.duplicates.push(`${day}/${name}`);
        continue;
      }
      if (scan.rows > 0) canarySeen.set(scan.sha256, name);
      badRows += scan.bad;
      bucket.row.misfiled += scan.misfiled;
      for (const [connId, clusters] of scan.conns) getConn(connId).clusters.merge(clusters);
    }

    publishedFiles.sort((a, b) => partSortOrder(a) - partSortOrder(b) || a.localeCompare(b));
    const dataSeen = new Map<string, string>();

    for (const name of publishedFiles) {
      let scan: DataScan;
      try {
        scan = await scanDataFile(fs.createReadStream(path.join(dayDir, name)), ctx);
      } catch {
        badRows++;
        bucket.row.unpublished.push(`${day}/${name}`);
        continue;
      }
      publishedNames.add(`${day}/${name}`);
      partsFound.set(`${DATA_STREAM}|${h}|${scan.sha256}`, { file: `${day}/${name}`, rows: scan.rows });
      // A part with no row has the content of every other empty part: it is no copy of anything.
      const twin = scan.rows > 0 ? dataSeen.get(scan.sha256) : undefined;
      if (twin !== undefined) {
        // The same bytes again under another part name: counting them would count every liquidation twice.
        bucket.row.duplicates.push(`${day}/${name}`);
        continue;
      }
      if (scan.rows > 0) dataSeen.set(scan.sha256, name);

      bucket.row.files++;
      badRows += scan.bad;
      bucket.row.misfiled += scan.misfiled;
      bucket.row.frames += scan.frames;
      bucket.row.dataFrames += scan.dataFrames;
      bucket.row.liquidations += scan.liquidations;
      bucket.row.longestPauseMs = Math.max(bucket.row.longestPauseMs, scan.longestPauseMs);
      if (scan.firstFrame !== null) bucket.row.firstFrame = Math.min(bucket.row.firstFrame ?? scan.firstFrame, scan.firstFrame);
      if (scan.lastFrame !== null) bucket.row.lastFrame = Math.max(bucket.row.lastFrame ?? scan.lastFrame, scan.lastFrame);
      totalFrames += scan.frames;
      totalLiquidations += scan.liquidations;
      for (const sym of scan.symbols) {
        bucket.symbols.add(sym);
        totalSymbols.add(sym);
      }
      for (const [lag, count] of scan.lags) lagCounts.set(lag, (lagCounts.get(lag) ?? 0) + count);
      lagTotal += scan.lagTotal;
      for (const [connId, part] of scan.conns) {
        const acc = getConn(connId);
        acc.frames += part.frames;
        if (part.firstFrame !== null) acc.firstFrame = acc.firstFrame === null ? part.firstFrame : Math.min(acc.firstFrame, part.firstFrame);
        if (part.lastFrame !== null) acc.lastFrame = acc.lastFrame === null ? part.lastFrame : Math.max(acc.lastFrame, part.lastFrame);
        acc.clusters.merge(part.clusters);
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
  const rawGaps: RawGap[] = [];
  const gaps: GapLine[] = [];
  const gapMsByReason: Record<string, number> = {};
  const latestFailedTo = new Map<string, number>();
  const refusedSpans = new Map<string, { from: number; to: number }[]>();

  const gapLines = readNonEmptyLines(path.join(dir, 'gaps.jsonl'));
  // A line that cannot be read, or that claims a reason, a connection or symbols this check does not know, is
  // a bad row: it explains nothing and fails the check when it lies in the window.
  badRows += badLinesInWindow(
    gapLines,
    (line) => {
      const g = parseRawGap(line);
      return g !== null && g.valid ? g.to : null;
    },
    from,
    to
  );
  for (const line of gapLines) {
    const g = parseRawGap(line);
    if (!g || !g.valid) continue;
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
  /** Per connection, the symbols it carried after each change, for judging which gap lines speak for it. */
  const membership = new Map<number, Array<{ t: number; symbols: Set<string> }>>();
  const noteMembers = (conn: number, at: number) => {
    const list = membership.get(conn) ?? [];
    membership.set(conn, list);
    list.push({ t: at, symbols: new Set(members.get(conn) ?? []) });
  };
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
  if (fs.existsSync(universePath) && !universeLines.some((line) => universeTime(line) !== null)) {
    problems.push('universe record has no readable line');
  }
  badRows += badLinesInWindow(universeLines, universeTime, from, to);
  for (const line of universeLines) {
    if (universeTime(line) === null) continue;
    const u = JSON.parse(line) as Partial<UniverseLine> & { t: number };
    // A line at or after the window end still changes who carried what, which decides whether a gap that runs
    // past the end explains anything (the recorder closes an outage naming the symbols it has by then). It
    // changes nothing that is judged inside the window: what was acknowledged, listed or expected stays as it
    // was at the window end.
    const late = u.t >= to;
    const strings = (list: unknown) => (Array.isArray(list) ? list.filter((s): s is string => typeof s === 'string') : []);

    if (u.event === 'start') {
      // A new process: nothing of an earlier run is subscribed or expected any more.
      if (!late) for (const conn of [...expectedSince.keys()]) stopExpecting(conn, u.t);
      members.clear();
      for (const conn of membership.keys()) noteMembers(conn, u.t);
      // A run that started moments before the end has had no time to subscribe: its symbols are
      // still judged on what the run before it recorded.
      if (!late && u.t <= to - maxSilenceMs) {
        latestSubscribedBySymbol.clear();
        listedSince.clear();
      }
    } else if (u.event === 'universe') {
      if (!late) {
        lastUniverseSymbols = strings(u.symbols);
        for (const sym of lastUniverseSymbols) if (!listedSince.has(sym)) listedSince.set(sym, u.t);
        for (const sym of strings(u.removed)) {
          listedSince.delete(sym);
          // A symbol that left and came back needs a new acknowledgement: the old one is not evidence.
          latestSubscribedBySymbol.delete(sym);
        }
      }
      for (const [conn, set] of members) {
        for (const sym of strings(u.removed)) set.delete(sym);
        noteMembers(conn, u.t);
        if (!late && set.size === 0) stopExpecting(conn, u.t);
      }
    } else if (u.event === 'subscribed' && isWholeNonNegative(u.conn)) {
      const set = members.get(u.conn) ?? new Set<string>();
      members.set(u.conn, set);
      if (!late) {
        if (!expected.has(u.conn)) expected.set(u.conn, []);
        if (!expectedSince.has(u.conn)) expectedSince.set(u.conn, u.t);
      }
      for (const sym of strings(u.symbols)) {
        set.add(sym);
        if (!late) latestSubscribedBySymbol.set(sym, Math.max(u.t, latestSubscribedBySymbol.get(sym) ?? u.t));
      }
      noteMembers(u.conn, u.t);
    }
  }
  for (const conn of [...expectedSince.keys()]) stopExpecting(conn, to);
  let firstRecordingAt: number | null = null;
  for (const line of universeLines) {
    const at = universeTime(line);
    if (at !== null && (firstRecordingAt === null || at < firstRecordingAt)) firstRecordingAt = at;
  }

  /** The symbols a connection carried at `at`: the latest record at or before it, else the first one. */
  const membersAt = (conn: number, at: number): Set<string> => {
    const list = membership.get(conn) ?? [];
    let found: Set<string> | undefined;
    for (const entry of list) {
      if (entry.t <= at) found = entry.symbols;
      else break;
    }
    return found ?? list[0]?.symbols ?? new Set<string>();
  };
  /** A gap line speaks for a connection only if it names every symbol the connection carried when it ended. */
  const speaksForAll = (g: RawGap): boolean => {
    if (g.symbols === null) return true;
    const named = new Set(g.symbols);
    const carried = g.conn === null ? [...membership.keys()].flatMap((c) => [...membersAt(c, g.to)]) : [...membersAt(g.conn, g.to)];
    return carried.every((sym) => named.has(sym));
  };
  // A loss in the canary stream is the only thing that can hide the proof of life of a healthy connection.
  const explaining = rawGaps.filter(
    (g) => !SYMBOL_REASONS.has(g.reason) && (g.stream === undefined || g.stream === DATA_STREAM || g.stream === CANARY_STREAM) && speaksForAll(g)
  );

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
      for (const s of silencesOfRuns(acc?.clusters.runs ?? [], connGaps, start, end, maxSilenceMs)) {
        unexplained.push({ conn: connId, from: s.from, to: s.to, ms: s.ms });
      }
    }
  }

  // All connections together: what no single connection reports, such as the time before the first recording.
  const everyFrame = new FrameClusters(maxSilenceMs);
  for (const acc of connMap.values()) everyFrame.merge(acc.clusters);
  for (const s of silencesOfRuns(everyFrame.runs, [...explaining, ...unexplained], from, to, maxSilenceMs)) {
    unexplained.push({ conn: null, from: s.from, to: s.to, ms: s.ms });
  }

  // Every hour needs a liquidation frame of its own, unless a recorded gap covers the whole hour: the canary
  // proves the connection lives, not that the stream was written.
  const knownConns = [...new Set<number>([...connMap.keys(), ...expected.keys()])];
  for (const [hourStart, { row }] of hourMap) {
    const start = Math.max(hourStart, from);
    const end = Math.min(hourStart + HOUR_MS, to);
    if (end <= start || row.dataFrames > 0) continue;
    const covered =
      knownConns.length === 0
        ? coveredBy(explaining.filter((g) => g.conn === null), start, end)
        : knownConns.every((c) => coveredBy(explaining.filter((g) => g.conn === c || g.conn === null), start, end));
    if (!covered) problems.push(`no liquidation frame recorded in the hour of ${row.hour}`);
  }
  for (const { row } of hourMap.values()) {
    for (const name of row.duplicates) problems.push(`${name} repeats the content of another part of its hour`);
    if (row.misfiled > 0) problems.push(`${row.misfiled} row(s) filed in the wrong hour at ${row.hour}`);
  }

  // The parts ledger (read before the scan): every part the recorder says it published in this window must still be there.
  badRows += badLinesInWindow(ledgerLines, (line) => parsePartEntry(line)?.t ?? null, from, to);
  for (const line of ledgerLines) {
    const entry = parsePartEntry(line);
    if (entry === null || !hourMap.has(entry.hour)) continue;
    if (entry.stream !== DATA_STREAM && entry.stream !== CANARY_STREAM) continue;
    const hourIso = new Date(entry.hour).toISOString();
    if (entry.sha256 === null) {
      // The recorder could not read the part back when it listed it: only the name can be checked.
      if (!publishedNames.has(entry.file)) problems.push(`part ${entry.file} of ${hourIso} is missing (listed in parts.jsonl)`);
      continue;
    }
    const found = partsFound.get(`${entry.stream}|${entry.hour}|${entry.sha256}`);
    if (found === undefined) {
      const rows = entry.rows === null ? '' : `, ${entry.rows} rows`;
      problems.push(`part ${entry.file} of ${hourIso} is missing or changed (listed in parts.jsonl${rows})`);
    } else if (entry.rows !== null && found.rows !== entry.rows) {
      problems.push(`part ${found.file} has ${found.rows} rows, parts.jsonl lists ${entry.rows}`);
    }
  }

  // The ledger a second time, after the scan: a part that was ledgered while the folders were read is in this read
  // and not in the first. A part in neither was published and never ledgered (a crash between the two steps, or a
  // ledger line that was lost for good). It is a note and no problem, and a later loss of it cannot be detected.
  const ledgeredContent = new Set<string>();
  const ledgeredNames = new Set<string>();
  for (const line of [...ledgerLines, ...readNonEmptyLines(path.join(dir, 'parts.jsonl'))]) {
    const entry = parsePartEntry(line);
    if (entry === null) continue;
    if (entry.sha256 !== null) ledgeredContent.add(`${entry.stream}|${entry.hour}|${entry.sha256}`);
    ledgeredNames.add(entry.file);
  }
  const unledgeredParts: { file: string; hour: string }[] = [];
  for (const [key, found] of partsFound) {
    if (ledgeredContent.has(key) || ledgeredNames.has(found.file)) continue;
    unledgeredParts.push({ file: found.file, hour: new Date(Number(key.split('|')[1])).toISOString() });
  }
  unledgeredParts.sort((a, b) => a.file.localeCompare(b.file));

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
    hours.every((h) => h.unpublished.length === 0 && h.duplicates.length === 0 && h.misfiled === 0) &&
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
    firstRecordingAt,
    unledgeredParts,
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
  if (report.firstRecordingAt !== null && report.from < report.firstRecordingAt) {
    lines.push(`Note: window starts before the first recording at ${new Date(report.firstRecordingAt).toISOString()} (start later with --from)`);
  }

  lines.push('Hours:');
  for (const h of report.hours) {
    const extra = [h.misfiled > 0 ? `  misfiled=${h.misfiled}` : '', h.duplicates.length > 0 ? `  duplicates=${h.duplicates.length}` : ''].join('');
    lines.push(
      `  ${h.hour}  files=${h.files}  frames=${h.frames}  dataFrames=${h.dataFrames}  liquidations=${h.liquidations}  symbols=${h.symbols}  unpublished=${h.unpublished.length}${extra}`
    );
  }

  lines.push(
    `Totals: frames=${report.totals.frames} liquidations=${report.totals.liquidations} symbols=${report.totals.symbols} badRows=${report.totals.badRows} unledgeredParts=${report.unledgeredParts.length}`
  );
  for (const part of report.unledgeredParts) {
    lines.push(`Note: UNLEDGERED PART ${part.file} of ${part.hour} (published and in no read of parts.jsonl, not a problem; a later loss of it cannot be detected)`);
  }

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

export const USAGE = [
  'Usage: stream-check.ts --dir <DIR> [--from <ISO-Z>] [--to <ISO-Z>] [--max-silence-ms <N>] [--json]',
  '',
  '  --dir <DIR>             the recorder folder, for example <out>/bybit-liquidation',
  '  --from <ISO-Z>          start of the window (default: 24 hours before --to). A recorder that started less',
  '                          than 24 hours ago reads NOT OK for the time before its first recording: give the',
  '                          time of its first recording (or later) here.',
  '  --to <ISO-Z>            end of the window (default: the last full hour, 2 minutes after it)',
  `  --max-silence-ms <N>    longest silence of a connection that needs no gap (default ${CANARY_JUDGED_LIMIT_MS}, the recorder's canary limit plus its tick)`,
  '  --json                  print the report as JSON',
  '  --help                  print this text',
].join('\n');

export async function main(argv: string[] = process.argv.slice(2)): Promise<number> {
  if (argv.includes('--help') || argv.includes('-h')) {
    console.log(USAGE);
    return 0;
  }
  let args: ParsedArgs;
  let report: CheckReport;
  try {
    args = parseArgs(argv, Date.now());
    report = await buildReport(args.dir, args.from, args.to, args.maxSilenceMs);
  } catch (err) {
    console.error(err instanceof Error ? err.message : String(err));
    return 1;
  }

  console.log(args.json ? JSON.stringify(report, null, 2) : formatReport(report));
  return report.ok ? 0 : 2;
}

if (require.main === module) {
  void main().then((code) => process.exit(code));
}
