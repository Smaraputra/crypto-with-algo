/**
 * Long-lived Hyperliquid public trades stream recorder.
 *
 * Purpose:
 * Records every WebSocket frame from Hyperliquid's public `trades` stream
 * unchanged with our receipt timestamp, along with `metaAndAssetCtxs`
 * snapshots, universe transitions, and every gap span in which data may be
 * missing. Records only: no strategy, scoring, or execution reads this data
 * without a separate lock.
 *
 * The stream and the calls:
 * - Public WebSocket: `wss://api.hyperliquid.xyz/ws`
 * - Subscribe / unsubscribe per coin:
 *   `{"method":"subscribe","subscription":{"type":"trades","coin":"<coin>"}}`
 * - Client keepalive `{"method":"ping"}` every 20 s; stale reconnect after 50 s
 * - Instrument lists via `POST https://api.hyperliquid.xyz/info` with
 *   `{"type":"metaAndAssetCtxs"}` (main venue) and
 *   `{"type":"metaAndAssetCtxs","dex":"<dex>"}` (each configured dex).
 *   Main coins are chosen once (`--coins`, else latest `selection` line in
 *   `universe.jsonl`, else top open interest in USD), followed by every live coin
 *   of each dex sorted.
 *
 * Privacy rule:
 * Trade frames hold wallet addresses (`users`). Frames are stored unchanged in
 * the gzip data files and appear nowhere else: not in logs, errors, heartbeat,
 * gaps, or universe files. Any logged server error text is redacted by
 * replacing `/0x[0-9a-fA-F]{8,}/g` with `0x[redacted]` and then cut to 200 chars.
 *
 * Time semantics:
 * `t` in every output row, gap line, universe line, and heartbeat is OUR local
 * clock in ms at receipt or event time. `time` inside trade entries is the
 * venue's clock. Receipt lag (`recv - time`) is computed only for trades with
 * `time` at or after the current connection's open time (earlier entries are the
 * subscribe backlog).
 *
 * Rows, gaps, and coverage rule:
 * - Data stream (`hl-trades-HH.jsonl.gz`): `{"t": <receipt ms>, "raw": "<frame>"}`
 * - Instrument stream (`hl-instruments-HH.jsonl.gz`): `{ t, request, status, body }`
 * - Gaps (`gaps.jsonl`): each line is a span `[from, to]` in ms where data for
 *   `symbols` (or every symbol when `symbols` is null) may be missing.
 * - Universe (`universe.jsonl`): `start` lines, one-time `selection` line,
 *   `universe` snapshots (`symbols`, `added`, `removed`), and batched
 *   `subscribed` confirmations.
 * - `heartbeat.json`: rewritten at start, on first completion, every minute, and
 *   at stop. `coveredUntil` is how far the files account for.
 *
 * Coverage rule:
 * A coin was covered at time X when all of these hold:
 *   0. X <= `coveredUntil` in `heartbeat.json`.
 *   1. Let r be the latest `start` line with `t <= X`. A `subscribed` line names
 *      the coin with `r <= t <= X`. Let s be the latest such `t`.
 *   2. No `universe` line that lists it in `removed` has `s < t <= X`.
 *   3. No gap line containing X (`from <= X <= to`) names it or has `symbols`
 *      null, ignoring gap lines whose `stream` is `hl-instruments`.
 *   4. No `subscribe-refused` row naming it has `s < to <= X`.
 *   5. No `.tmp` file of the data stream exists for the hour of X.
 *
 * A coin the venue refuses:
 * Subscribing an unknown coin closes the whole socket without a message, and the
 * acknowledgements of coins sent just before it can be lost too. After a loss
 * with unanswered coins, those coins are asked one by one. A coin refused while
 * asked alone, on a socket that had answered for another, is left out for ten
 * minutes, then asked alone again, and each further refusal doubles the wait up
 * to six hours. Two losses in a row without any answer start the same search.
 *
 * Backlog and duplicates:
 * On each subscribe, Hyperliquid sends up to about 30 earlier trades per coin,
 * so the data files hold repeats (a reader deduplicates them by `coin` and
 * `tid`) and a short gap may be partly filled, which the coverage rule does not
 * claim.
 *
 * Canary:
 * A pong (sent every 20 s) says only that the socket answers. While BTC or ETH is subscribed and
 * acknowledged on the connection, `coveredUntil` never passes the last sign of life of those coins (their
 * acknowledgement, then each of their trades), and CANARY_STALE_AFTER_MS (120 s) without one closes the
 * connection and records a `stale` gap for every coin from that time, whatever pongs arrived. A gap that
 * starts at a loss starts at the last canary trade when that is earlier than the last frame. The report
 * takes no pong as a frame and fails on a spell of the window without a trade of a canary coin that no
 * gap of every coin explains. The heartbeat field `canary` says whether a canary coin is acknowledged.
 *
 * Known limits:
 * - With neither BTC nor ETH in the list (`--coins` without them), or while both are refused, there is no
 *   canary and a feed that stopped while pings are answered is judged by any frame again, which a pong feeds.
 * - A single coin that stops while the canary coins keep trading is not noticed.
 *
 * One writer per folder and a stuck disk:
 * The folder is claimed (`writer.json`, see `HourlyGzipSink.claimFolder`) before anything in it is
 * touched, and a second recorder on it exits with an error instead of renaming the first one's open
 * files. Ten heartbeats in a row that cannot be written stop the recorder with exit code 1, so a
 * container that can write nothing does not stay "Up". At start the previous run's list stands in for the
 * first of the two lists that remove a coin, so one short first answer unsubscribes nothing.
 *
 * Usage:
 * npx tsx scripts/research/hyperliquid-trades-recorder.ts --out <dir> [--top 30] [--dexes xyz] [--coins A,B] [--refresh-hours 1] [--min-free-gb 60]
 */
import fs from 'node:fs';
import path from 'node:path';

import { ReconnectingConnection, type LostInfo } from '@/lib/tape-recorder/connection';
import { tapeSocketFactory, type TapeWebSocketConstructor } from '@/lib/tape-recorder/socket';
import type { TapeSocketFactory } from '@/lib/tape-recorder/types';

import {
  beginRetry,
  countWaitingOnce,
  endRetry,
  FATAL_DEADLINE_MS,
  HourlyGzipSink,
  type SinkConfig,
  type SinkDeps,
  type SinkGap,
  type SinkGapReason,
  type SinkLogFn,
} from './stream-sink';

export const HL_INFO_URL = 'https://api.hyperliquid.xyz/info';
export const HL_WS_URL = 'wss://api.hyperliquid.xyz/ws';
export const RECORDER_DIR = 'hyperliquid-trades';
export const DATA_STREAM = 'hl-trades';
export const INSTRUMENT_STREAM = 'hl-instruments';
export const PING_EVERY_MS = 20_000;
export const PING_MESSAGE = '{"method":"ping"}';
export const STALE_AFTER_MS = 50_000;
export const TICK_MS = 250;
export const HEARTBEAT_EVERY_MS = 60_000;
export const ACK_TIMEOUT_MS = 10_000;
export const DEFAULT_TOP = 30;
export const DEFAULT_DEXES = ['xyz'];
export const DEFAULT_REFRESH_HOURS = 1;
export const REFRESH_RETRY_MS = 5 * 60_000;
export const START_RETRY_MS = 30_000;
/** First time a refused coin is left out. Each further refusal doubles it, up to the maximum. */
export const QUARANTINE_MS = 10 * 60_000;
export const QUARANTINE_MAX_MS = 6 * 3_600_000;
/** Losses in a row without one acknowledgement after which the unanswered coins are asked one by one. */
export const SILENT_LOSSES_BEFORE_SERIAL = 2;
export const MAX_SUBSCRIPTIONS = 900;
export const MIN_KEPT_SHARE = 0.5;
export const CLOCK_STEP_MS = 1_000;
export const DEFAULT_MIN_FREE_GB = 60;
/**
 * Coins that trade all the time. While one of them is subscribed, a spell without any of their trades
 * is a feed that stopped, however often the socket answers a ping (a pong is no proof of life).
 */
export const CANARY_COINS: readonly string[] = ['BTC', 'ETH'];
/** No trade of any canary coin for this long closes the connection and records the span from the last one. */
export const CANARY_STALE_AFTER_MS = 120_000;
/** Heartbeats that failed to reach the disk in a row after which the recorder asks to be stopped. */
export const HEARTBEAT_STUCK_AFTER = 10;

const REQUEST_TIMEOUT_MS = 20_000;
const ALREADY_SUBSCRIBED_PREFIX = 'Already subscribed:';
const DEX_PATTERN = /^[a-z0-9]{1,12}$/;
const COIN_PATTERN = /^[A-Za-z0-9:@._-]{1,32}$/;

export type FetchFn = (
  url: string,
  init: { method: string; headers: Record<string, string>; body: string; signal?: AbortSignal }
) => Promise<{ status: number; text(): Promise<string> }>;

export type InstrumentRequest = { type: 'metaAndAssetCtxs' } | { type: 'metaAndAssetCtxs'; dex: string };

export interface InstrumentRecord {
  t: number;
  request: InstrumentRequest;
  status: number;
  body: string;
}

export interface MetaAssetEntry {
  name: string;
  delisted: boolean;
  oiUsd: number;
}

export type FetchInstrumentsResult =
  | {
      ok: true;
      mainEntries: MetaAssetEntry[];
      dexEntriesByDex: Record<string, MetaAssetEntry[]>;
      records: InstrumentRecord[];
    }
  | { ok: false; error: string; records: InstrumentRecord[] };

export type RecorderGapReason =
  | 'process-start'
  | 'disconnect'
  | 'connect-failed'
  | 'stale'
  | 'subscribe-timeout'
  | 'subscribe-refused'
  | 'symbol-removed'
  | 'clock-step'
  | SinkGapReason;

export interface RecorderGap {
  t: number;
  reason: RecorderGapReason;
  conn: 0 | null;
  symbols: string[] | null;
  from: number;
  to: number;
  stream?: string;
  file?: string;
}

export type UniverseLine =
  | { t: number; event: 'start'; carriedFrom: number | null }
  | { t: number; event: 'selection'; coins: string[] }
  | { t: number; event: 'universe'; symbols: string[]; added: string[]; removed: string[] }
  | { t: number; event: 'subscribed'; symbols: string[] };

export interface HyperliquidHeartbeat {
  t: number;
  rev: string | null;
  startedAt: number;
  coveredUntil: number | null;
  universeAt: number | null;
  symbols: string[];
  connected: boolean;
  live: boolean;
  /** A canary coin is acknowledged: the silence of the feed is judged by its trades, not by any frame. */
  canary: boolean;
  subscribed: number;
  quarantined: string[];
  framesLastMinute: number;
  tradesLastMinute: number;
  lagMsP50: number | null;
  lagMsP99: number | null;
  lagMsMax: number | null;
  rowsRefused: number;
  /** Lines of gaps.jsonl and universe.jsonl refused (below half the disk floor, or a full write queue), each line counted once. A refused heartbeat is no line: see `heartbeatsRefused`. */
  linesRefused: number;
  /** Heartbeat writes refused behind a full write queue, each counted when it is refused. */
  heartbeatsRefused: number;
  /** Gap lines that are not on disk yet and are tried again every minute, each counted once. */
  linesWaiting: number;
  diskFloor: boolean;
  freeGb: number | null;
  stopped: boolean;
}

export interface RecorderDeps {
  /** The recorder's own folder (`<out>/hyperliquid-trades`). */
  dir: string;
  socketFactory: TapeSocketFactory;
  fetchFn: FetchFn;
  log: SinkLogFn;
  now?: () => number;
  /** Milliseconds that never step, to notice that the wall clock did. Defaults to `now`, which sees no step. */
  monotonic?: () => number;
  random?: () => number;
  top?: number;
  dexes?: readonly string[];
  coins?: readonly string[] | null;
  refreshEveryMs?: number;
  minFreeBytes?: number;
  statfs?: SinkDeps['statfs'];
  /** Who this process is, for the claim on the folder. Defaults to the host name and pid. Tests set it. */
  identity?: SinkDeps['identity'];
  /** Overrides of the sink's settings. Tests set them. */
  sinkConfig?: Partial<SinkConfig>;
  /** Called once when the recorder cannot do its job and should be stopped with a failing exit code. */
  onFatal?: (reason: string) => void;
  /** Whether the canary coins judge the feed. On unless false; only tests of other behaviour turn it off. */
  canary?: boolean;
  rev?: string | null;
}

export interface ParsedArgs {
  out: string;
  top: number;
  dexes: string[];
  coins: string[] | null;
  refreshHours: number;
  minFreeGb: number;
}

type Timer = ReturnType<typeof setTimeout>;
type Interval = ReturnType<typeof setInterval>;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function compareAsc(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function sortUnique(items: readonly string[]): string[] {
  return Array.from(new Set(items)).sort(compareAsc);
}

function dedupeInOrder(items: readonly string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of items) {
    if (!seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

function sameList(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** Redacts hex addresses and truncates logged server error strings to 200 characters. */
export function sanitizeServerError(raw: unknown): string {
  const text = typeof raw === 'string' ? raw : (JSON.stringify(raw) ?? String(raw));
  return text.replace(/0x[0-9a-fA-F]{8,}/g, '0x[redacted]').slice(0, 200);
}

function sanitizeLogFields(fields: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(fields)) {
    if ((key === 'error' || key === 'message' || key === 'detail') && value !== undefined) {
      out[key] = sanitizeServerError(value);
    } else {
      out[key] = value;
    }
  }
  return out;
}

function nearestRankPercentile(sorted: readonly number[], percentile: number): number {
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil((percentile / 100) * sorted.length) - 1));
  return sorted[index];
}

// --- Instrument list pure helpers ------------------------------------------

/** Parse one `metaAndAssetCtxs` JSON response body into normalized entries, or null if malformed. */
export function parseMetaAndCtxs(body: string): MetaAssetEntry[] | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    return null;
  }

  if (!Array.isArray(parsed) || parsed.length !== 2) return null;
  const [meta, ctxs] = parsed;
  if (!isPlainObject(meta) || !Array.isArray(meta.universe) || !Array.isArray(ctxs)) return null;
  if (meta.universe.length === 0 || meta.universe.length !== ctxs.length) return null;

  const seenNames = new Set<string>();
  const out: MetaAssetEntry[] = [];

  for (let i = 0; i < meta.universe.length; i++) {
    const u = meta.universe[i];
    const c = ctxs[i];
    if (!isPlainObject(u) || !isPlainObject(c)) return null;
    if (typeof u.name !== 'string' || u.name.trim() === '') return null;
    if (seenNames.has(u.name)) return null;
    seenNames.add(u.name);

    if (u.isDelisted !== undefined && typeof u.isDelisted !== 'boolean') return null;
    if (typeof c.openInterest !== 'string' || typeof c.markPx !== 'string') return null;

    const rawOi = Number(c.openInterest) * Number(c.markPx);
    const oiUsd = Number.isFinite(rawOi) ? rawOi : 0;

    out.push({
      name: u.name,
      delisted: u.isDelisted === true,
      oiUsd,
    });
  }

  return out;
}

/** Return the first `n` live (non-delisted) coin names ordered by `oiUsd` descending, ties by name. */
export function selectTop(entries: readonly MetaAssetEntry[], n: number): string[] {
  if (n <= 0) return [];
  const live = entries.filter((e) => !e.delisted);
  live.sort((a, b) => {
    if (b.oiUsd !== a.oiUsd) return b.oiUsd - a.oiUsd;
    return compareAsc(a.name, b.name);
  });
  return live.slice(0, n).map((e) => e.name);
}

/** Fetch `metaAndAssetCtxs` for the main venue and each dex, recording every response received. */
export async function fetchInstruments(
  fetchFn: FetchFn,
  dexes: readonly string[],
  now: () => number
): Promise<FetchInstrumentsResult> {
  const records: InstrumentRecord[] = [];

  const postInfo = async (
    request: InstrumentRequest
  ): Promise<{ ok: true; entries: MetaAssetEntry[] } | { ok: false; error: string }> => {
    let status: number;
    let body: string;
    try {
      const response = await fetchFn(HL_INFO_URL, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(request),
      });
      status = response.status;
      body = await response.text();
    } catch (err) {
      return { ok: false, error: `network: ${sanitizeServerError(errorMessage(err))}` };
    }

    records.push({ t: now(), request, status, body });
    if (status !== 200) {
      return { ok: false, error: `http ${status}` };
    }

    const entries = parseMetaAndCtxs(body);
    if (entries === null) {
      return { ok: false, error: 'invalid metaAndAssetCtxs' };
    }
    return { ok: true, entries };
  };

  const mainRes = await postInfo({ type: 'metaAndAssetCtxs' });
  if (!mainRes.ok) {
    return { ok: false, error: mainRes.error, records };
  }

  const dexEntriesByDex: Record<string, MetaAssetEntry[]> = {};
  for (const dex of dexes) {
    const dexRes = await postInfo({ type: 'metaAndAssetCtxs', dex });
    if (!dexRes.ok) {
      return { ok: false, error: `${dex}: ${dexRes.error}`, records };
    }
    dexEntriesByDex[dex] = dexRes.entries;
  }

  return {
    ok: true,
    mainEntries: mainRes.entries,
    dexEntriesByDex,
    records,
  };
}

/** Read the last readable `start` or `selection` event from universe.jsonl. */
function readLastUniverseEvent(dir: string): {
  lastStart: { t: number; carriedFrom: number | null } | null;
  lastSelection: string[] | null;
} {
  let lines: string[];
  try {
    lines = fs.readFileSync(path.join(dir, 'universe.jsonl'), 'utf8').split('\n');
  } catch {
    return { lastStart: null, lastSelection: null };
  }

  let lastStart: { t: number; carriedFrom: number | null } | null = null;
  let lastSelection: string[] | null = null;

  for (let i = lines.length - 1; i >= 0; i--) {
    if (lastStart !== null && lastSelection !== null) break;
    try {
      const line: unknown = JSON.parse(lines[i]);
      if (!isPlainObject(line) || typeof line.t !== 'number') continue;
      if (lastStart === null && line.event === 'start') {
        lastStart = { t: line.t, carriedFrom: typeof line.carriedFrom === 'number' ? line.carriedFrom : null };
      } else if (lastSelection === null && line.event === 'selection' && Array.isArray(line.coins)) {
        const coins = line.coins.filter((c): c is string => typeof c === 'string' && c.trim() !== '');
        lastSelection = coins;
      }
    } catch {
      // An empty or torn line.
    }
  }

  return { lastStart, lastSelection };
}

// --- Recorder --------------------------------------------------------------

export class HyperliquidTradesRecorder {
  private readonly now: () => number;
  private readonly monotonic: () => number;
  private readonly top: number;
  private readonly dexes: string[];
  private readonly explicitCoins: string[] | null;
  private readonly refreshEveryMs: number;
  private readonly rev: string | null;
  private readonly sink: HourlyGzipSink;
  private readonly safeLog: SinkLogFn;

  private conn: ReconnectingConnection | null = null;
  private connOpenedAt: number | null = null;
  private symbols: string[] = [];
  private symbolSet = new Set<string>();
  private chosenMain: string[] | null = null;
  private lastMainCoins: string[] = [];
  private prevDexCoins = new Map<string, string[]>();

  private subscribed = new Set<string>();
  /** Pending subscribe coins mapped to send timestamp, in send order. */
  private pending = new Map<string, number>();
  private pendingSubscribed: string[] = [];
  private pendingSubscribedT: number | null = null;

  /** Coins currently held out of subscriptions until `until`. */
  private quarantinedUntil = new Map<string, number>();
  /** Refused coins mapped to the end timestamp of the last `subscribe-refused` row written. */
  private refused = new Map<string, number>();
  /** How often a coin was refused since it was last acknowledged. */
  private convictions = new Map<string, number>();
  /** Coins that may be the refused one, in the order they will be asked, each alone. */
  private suspects = new Set<string>();
  /** The coin sent on its own and not yet answered. */
  private aloneCoin: string | null = null;
  /** A coin lost alone on a socket that had answered for nothing: asked again as soon as one answers. */
  private unproven: string | null = null;
  /** Last sign of life of each acknowledged canary coin on this connection: its acknowledgement, then its trades. */
  private canaryLastAt = new Map<string, number>();
  private acksOnConnection = 0;
  private lastAckAt: number | null = null;
  private silentLosses = 0;

  private openGap: { reason: RecorderGapReason; from: number } | null = null;
  private pendingLostReason: RecorderGapReason | null = null;
  private everComplete = false;

  private startedAt: number;
  private universeAt: number | null = null;
  private carriedFrom: number | null = null;
  private lastCoveredUntil: number | null = null;
  /** False until the previous heartbeat has been read. Until then no heartbeat may be written. */
  private resumeLoaded = false;
  /** The previous process's list, kept in the heartbeat until this process has a list of its own. */
  private carriedSymbols: string[] = [];
  /** The start of the earliest span whose universe line could not be written. Held until a restart. */
  private universeLostFrom: number | null = null;
  /** Gap lines that could not be written. They are tried again every minute. */
  private lostGaps: object[] = [];
  /** Gap lines being tried again, still unaccounted for until their write is over. */
  private retryingGaps: object[] = [];
  /** Writes in flight per row of `retryingGaps`: a row leaves the list only when its last write is over. */
  private retryingGapWrites = new Map<object, number>();
  /** Symbols the last list dropped, kept until the next list drops them too. */
  private pendingRemovals = new Set<string>();
  private lastTick: { wall: number; mono: number } | null = null;
  private heartbeatFailures = 0;
  private lineLostLogged = 0;
  private fatalRaised = false;
  private recovery: Promise<string[]> | null = null;

  private framesLastMinute = 0;
  private tradesLastMinute = 0;
  private lagsLastMinute: number[] = [];

  private tickTimer: Interval | null = null;
  private heartbeatTimer: Interval | null = null;
  private refreshTimer: Timer | null = null;
  private startRetryTimer: Timer | null = null;
  private startRetryResolve: (() => void) | null = null;
  private refreshInFlight = false;
  private refreshPending = false;

  private startPromise: Promise<void> | null = null;
  private stopPromise: Promise<void> | null = null;
  private stopping = false;
  private stopped = false;
  private finalCoveredUntil: number | null = null;

  constructor(private readonly deps: RecorderDeps) {
    this.now = deps.now ?? (() => Date.now());
    this.monotonic = deps.monotonic ?? this.now;
    this.top = deps.top ?? DEFAULT_TOP;
    this.dexes = deps.dexes ? [...deps.dexes] : [...DEFAULT_DEXES];
    this.explicitCoins = deps.coins === undefined || deps.coins === null ? null : [...deps.coins];
    this.refreshEveryMs = deps.refreshEveryMs ?? DEFAULT_REFRESH_HOURS * 3_600_000;
    this.rev = deps.rev ?? null;
    this.startedAt = this.now();
    this.safeLog = (event, fields) => deps.log(event, sanitizeLogFields(fields));

    this.sink = new HourlyGzipSink({
      dir: deps.dir,
      now: this.now,
      log: this.safeLog,
      onGap: (gap) => this.handleSinkGap(gap),
      onLineError: (fileName, row) => this.handleLineError(fileName, row),
      config: { ...(deps.minFreeBytes !== undefined ? { minFreeBytes: deps.minFreeBytes } : {}), ...deps.sinkConfig },
      ...(deps.statfs !== undefined ? { statfs: deps.statfs } : {}),
      ...(deps.identity !== undefined ? { identity: deps.identity } : {}),
      // Another writer took the folder: the sink has stopped writing, so ask to be stopped.
      onFatal: (reason) => {
        if (this.fatalRaised) return;
        this.fatalRaised = true;
        this.deps.onFatal?.(reason);
      },
    });
  }

  /** Recovers leftovers, checks disk, reads prior heartbeat, starts timers, and acquires the initial universe. */
  start(): Promise<void> {
    if (!this.startPromise) {
      this.startPromise = this.doStart();
    }
    return this.startPromise;
  }

  /** Gracefully stops connection, flushes confirmations, closes open gaps and refused spans, writes final heartbeat, and publishes files. */
  stop(signal: string): Promise<void> {
    if (!this.stopPromise) {
      this.stopPromise = this.doStop(signal);
    }
    return this.stopPromise;
  }

  /** Returns the current heartbeat view without resetting the minute counters. */
  snapshot(): HyperliquidHeartbeat {
    const coveredUntil = this.stopped ? this.finalCoveredUntil : this.computeCoveredUntil();
    return this.buildHeartbeat(this.stopped, coveredUntil);
  }

  // --- Lifecycle -----------------------------------------------------------

  private async doStart(): Promise<void> {
    if (this.stopping) return;
    this.startedAt = this.now();

    // Before anything in the folder is touched: a second recorder must not rename this one's open files.
    // Part of the recovery promise, so a stop that arrives meanwhile waits for both.
    this.recovery = this.sink.claimFolder().then(() => this.sink.recoverStale());
    const recovered = await this.recovery;
    if (recovered.length > 0) {
      this.safeLog('recovered-tmp-files', { files: recovered });
    }
    if (this.stopping) return;

    await this.sink.checkDisk();
    if (this.stopping) return;

    const previous = await this.sink.readHeartbeat<HyperliquidHeartbeat>();
    if (this.stopping) return;
    this.resumeLoaded = true;

    const universeHistory = readLastUniverseEvent(this.deps.dir);
    if (previous !== null) {
      const known = [previous.coveredUntil, previous.startedAt, previous.t];
      this.carriedFrom = known.find((v): v is number => typeof v === 'number' && Number.isFinite(v)) ?? null;
    } else {
      const line = universeHistory.lastStart;
      this.carriedFrom = line === null ? null : (line.carriedFrom ?? line.t);
      if (line !== null) this.safeLog('heartbeat-unreadable', { from: this.carriedFrom });
    }
    this.lastCoveredUntil = this.carriedFrom;

    const prevSymbols =
      previous && Array.isArray(previous.symbols)
        ? previous.symbols.filter((s): s is string => typeof s === 'string')
        : [];
    const prevUniverseAt =
      previous && typeof previous.universeAt === 'number' && Number.isFinite(previous.universeAt)
        ? previous.universeAt
        : null;
    this.carriedSymbols = prevSymbols;
    this.universeAt = prevUniverseAt;
    this.chosenMain = this.explicitCoins === null ? universeHistory.lastSelection : null;
    for (const dex of this.dexes) {
      this.prevDexCoins.set(
        dex,
        prevSymbols.filter((s) => s.startsWith(`${dex}:`))
      );
    }

    const startLine: UniverseLine = { t: this.now(), event: 'start', carriedFrom: this.carriedFrom };
    this.sink.appendLine('universe.jsonl', startLine);
    this.queueHeartbeat(this.buildHeartbeat(false, this.carriedFrom));

    this.tickTimer = setInterval(() => this.tick(), TICK_MS);
    this.heartbeatTimer = setInterval(() => this.emitHeartbeat(), HEARTBEAT_EVERY_MS);

    while (!this.stopping) {
      const result = await fetchInstruments(this.deps.fetchFn, this.dexes, this.now);
      if (this.stopping) return;

      for (const rec of result.records) {
        this.sink.write(INSTRUMENT_STREAM, rec.t, rec);
      }

      if (result.ok) {
        const plan = this.planUniverse(result.mainEntries, result.dexEntriesByDex, true);
        if (plan.accepted) {
          if (plan.newSelection !== null) {
            this.chosenMain = plan.newSelection;
            this.sink.appendLine('universe.jsonl', {
              t: this.now(),
              event: 'selection',
              coins: plan.newSelection,
            });
          }
          this.universeAt = this.now();
          this.pendingRemovals = new Set(plan.held);
          if (plan.held.length > 0) this.safeLog('universe-removal-held', { symbols: plan.held });
          this.lastMainCoins = plan.mainCoins;
          this.updatePrevDexCoins(plan.dexLiveByDex, plan.symbols);
          this.applyUniverse(plan.symbols, true);
          if (!this.refreshInFlight && !this.refreshTimer) {
            this.scheduleRefresh(plan.held.length > 0 ? this.confirmDelayMs() : this.refreshEveryMs);
          }
          return;
        }
        this.safeLog('universe-rejected', { reason: plan.reason });
      } else {
        this.safeLog('universe-failed', { error: result.error });
      }

      if (prevSymbols.length > 0) {
        const prevDexSet = new Set(Array.from(this.prevDexCoins.values()).flat());
        this.lastMainCoins = prevSymbols.filter((s) => !prevDexSet.has(s));
        this.applyUniverse(prevSymbols, true);
        if (!this.refreshInFlight && !this.refreshTimer) {
          this.scheduleRefresh(REFRESH_RETRY_MS);
        }
        return;
      }

      await this.waitStartRetry(START_RETRY_MS);
    }
  }

  private async doStop(signal: string): Promise<void> {
    this.stopping = true;
    this.safeLog('stopping', { signal });

    if (this.tickTimer) clearInterval(this.tickTimer);
    this.tickTimer = null;
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    this.heartbeatTimer = null;
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = null;
    if (this.startRetryTimer) clearTimeout(this.startRetryTimer);
    this.startRetryTimer = null;
    if (this.startRetryResolve) {
      const resolve = this.startRetryResolve;
      this.startRetryResolve = null;
      resolve();
    }

    this.flushSubscribed();
    this.finalCoveredUntil = this.computeCoveredUntil();
    const now = this.now();

    this.conn?.stop();
    this.conn = null;
    this.subscribed.clear();
    this.pending.clear();

    if (this.openGap) {
      this.writeGap({
        t: now,
        reason: this.openGap.reason,
        conn: 0,
        symbols: [...this.symbols],
        from: this.openGap.from,
        to: now,
      });
      this.openGap = null;
    }

    for (const [coin, lastEnd] of this.refused) {
      this.writeGap({
        t: now,
        reason: 'subscribe-refused',
        conn: 0,
        symbols: [coin],
        from: lastEnd,
        to: now,
      });
    }
    this.refused.clear();
    this.quarantinedUntil.clear();
    this.suspects.clear();

    this.stopped = true;
    await this.recovery?.catch((err) => this.safeLog('recover-error', { error: errorMessage(err) }));
    await this.sink.closeAll();
    // The final heartbeat goes first: a backlog of retried lines that fills the queue must not drop it. Its
    // coverage is limited again when its turn comes, so lines that are lost meanwhile still limit it.
    if (this.resumeLoaded) this.queueHeartbeat(this.buildHeartbeat(true, this.finalCoveredUntil));
    this.retryLostGaps();
    await this.sink.drain();
    this.safeLog('stopped', { accepted: this.sink.accepted, rowsRefused: this.sink.refused });
  }

  private waitStartRetry(ms: number): Promise<void> {
    if (this.stopping) return Promise.resolve();
    return new Promise<void>((resolve) => {
      this.startRetryResolve = resolve;
      this.startRetryTimer = setTimeout(() => {
        this.startRetryTimer = null;
        this.startRetryResolve = null;
        resolve();
      }, ms);
    });
  }

  private scheduleRefresh(delayMs: number): void {
    if (this.stopping) return;
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = null;
      void this.doRefresh();
    }, delayMs);
  }

  private triggerImmediateRefresh(): void {
    if (this.stopping) return;
    if (this.refreshTimer) {
      clearTimeout(this.refreshTimer);
      this.refreshTimer = null;
    }
    if (this.refreshInFlight) {
      this.refreshPending = true;
      return;
    }
    void this.doRefresh();
  }

  private async doRefresh(): Promise<void> {
    if (this.stopping || this.refreshInFlight) return;
    this.refreshInFlight = true;
    let scheduled = false;
    try {
      const result = await fetchInstruments(this.deps.fetchFn, this.dexes, this.now);
      if (this.stopping) return;

      for (const rec of result.records) {
        this.sink.write(INSTRUMENT_STREAM, rec.t, rec);
      }

      if (!result.ok) {
        this.safeLog('universe-failed', { error: result.error });
        this.scheduleRefresh(REFRESH_RETRY_MS);
        scheduled = true;
        return;
      }

      const plan = this.planUniverse(result.mainEntries, result.dexEntriesByDex, false);
      if (!plan.accepted) {
        this.safeLog('universe-rejected', { reason: plan.reason });
        this.scheduleRefresh(REFRESH_RETRY_MS);
        scheduled = true;
        return;
      }

      if (plan.newSelection !== null) {
        this.chosenMain = plan.newSelection;
        this.sink.appendLine('universe.jsonl', {
          t: this.now(),
          event: 'selection',
          coins: plan.newSelection,
        });
      }

      this.universeAt = this.now();
      this.pendingRemovals = new Set(plan.held);
      if (plan.held.length > 0) this.safeLog('universe-removal-held', { symbols: plan.held });
      this.lastMainCoins = plan.mainCoins;
      this.updatePrevDexCoins(plan.dexLiveByDex, plan.symbols);
      this.applyUniverse(plan.symbols, false);
      this.scheduleRefresh(plan.held.length > 0 ? this.confirmDelayMs() : this.refreshEveryMs);
      scheduled = true;
    } catch (err) {
      this.safeLog('universe-failed', { error: errorMessage(err) });
      if (!this.stopping) {
        this.scheduleRefresh(REFRESH_RETRY_MS);
        scheduled = true;
      }
    } finally {
      this.refreshInFlight = false;
      if (this.refreshPending && !this.stopping) {
        this.refreshPending = false;
        void this.doRefresh();
      } else if (!scheduled && !this.stopping && !this.refreshTimer) {
        this.scheduleRefresh(REFRESH_RETRY_MS);
      }
    }
  }

  private confirmDelayMs(): number {
    return Math.min(REFRESH_RETRY_MS, this.refreshEveryMs);
  }

  // --- Universe Planning and Application -----------------------------------

  private planUniverse(
    mainEntries: readonly MetaAssetEntry[],
    dexEntriesByDex: Readonly<Record<string, readonly MetaAssetEntry[]>>,
    isInitial: boolean
  ):
    | {
        accepted: true;
        symbols: string[];
        mainCoins: string[];
        dexLiveByDex: Record<string, string[]>;
        held: string[];
        newSelection: string[] | null;
      }
    | { accepted: false; reason: string } {
    const dexLiveByDex: Record<string, string[]> = {};
    for (const dex of this.dexes) {
      const entries = dexEntriesByDex[dex] ?? [];
      const live = entries.filter((e) => !e.delisted).map((e) => e.name);
      if (live.length === 0) {
        return { accepted: false, reason: `dex ${dex} has no live coin` };
      }
      const prev = this.prevDexCoins.get(dex) ?? [];
      if (prev.length > 0 && live.length < prev.length * MIN_KEPT_SHARE) {
        return { accepted: false, reason: `dex ${dex} shrank from ${prev.length} to ${live.length}` };
      }
      dexLiveByDex[dex] = live;
    }

    const mainLiveSet = new Set(mainEntries.filter((e) => !e.delisted).map((e) => e.name));
    let mainCoins: string[];
    let newSelection: string[] | null = null;
    if (this.explicitCoins !== null) {
      mainCoins = this.explicitCoins.filter((c) => mainLiveSet.has(c));
    } else if (this.chosenMain !== null) {
      mainCoins = this.chosenMain.filter((c) => mainLiveSet.has(c));
    } else {
      newSelection = selectTop(mainEntries, this.top);
      mainCoins = newSelection;
    }

    const mainSet = new Set(mainCoins);
    const dexCoins = sortUnique(
      Object.values(dexLiveByDex)
        .flat()
        .filter((c) => !mainSet.has(c))
    );
    const rawList = [...mainCoins, ...dexCoins];

    if (rawList.length === 0) {
      return { accepted: false, reason: 'empty list' };
    }
    if (rawList.length > MAX_SUBSCRIPTIONS) {
      return { accepted: false, reason: `list length ${rawList.length} exceeds ${MAX_SUBSCRIPTIONS}` };
    }

    const listed = new Set(rawList);
    // At start the previous run's list stands in for the current one: one short answer unsubscribes nothing.
    const before = isInitial ? this.carriedSymbols : this.symbols;
    // Quarantined coins were already refused by the WS twice; if the refresh omits them, they leave at once.
    const held = before.filter((s) => !listed.has(s) && !this.pendingRemovals.has(s) && !this.refused.has(s));
    if (held.length === 0) {
      return {
        accepted: true,
        symbols: rawList,
        mainCoins,
        dexLiveByDex,
        held: [],
        newSelection,
      };
    }

    const allKnownDexCoins = new Set<string>();
    for (const prevDex of this.prevDexCoins.values()) {
      for (const coin of prevDex) allKnownDexCoins.add(coin);
    }
    for (const liveDex of Object.values(dexLiveByDex)) {
      for (const coin of liveDex) allKnownDexCoins.add(coin);
    }

    const heldMain: string[] = [];
    const heldDex: string[] = [];
    for (const coin of held) {
      if (allKnownDexCoins.has(coin) && !this.lastMainCoins.includes(coin)) {
        heldDex.push(coin);
      } else {
        heldMain.push(coin);
      }
    }

    const heldMainSet = new Set(heldMain);
    let mainWithHeld: string[];
    const orderSource = this.explicitCoins ?? this.chosenMain;
    if (orderSource !== null) {
      mainWithHeld = orderSource.filter((c) => mainLiveSet.has(c) || heldMainSet.has(c));
      for (const coin of heldMain) {
        if (!mainWithHeld.includes(coin)) mainWithHeld.push(coin);
      }
    } else {
      mainWithHeld = dedupeInOrder([...mainCoins, ...heldMain]);
    }

    const mainWithHeldSet = new Set(mainWithHeld);
    const dexWithHeld = sortUnique([...dexCoins, ...heldDex].filter((c) => !mainWithHeldSet.has(c)));
    const combined = [...mainWithHeld, ...dexWithHeld];

    if (combined.length > MAX_SUBSCRIPTIONS) {
      return { accepted: false, reason: `list length ${combined.length} exceeds ${MAX_SUBSCRIPTIONS}` };
    }

    return {
      accepted: true,
      symbols: combined,
      mainCoins: mainWithHeld,
      dexLiveByDex,
      held,
      newSelection,
    };
  }

  private updatePrevDexCoins(dexLiveByDex: Readonly<Record<string, readonly string[]>>, finalSymbols: readonly string[]): void {
    const finalSet = new Set(finalSymbols);
    for (const dex of this.dexes) {
      const prev = this.prevDexCoins.get(dex) ?? [];
      const live = dexLiveByDex[dex] ?? [];
      const combined = dedupeInOrder([...live, ...prev]).filter((c) => finalSet.has(c));
      this.prevDexCoins.set(dex, combined);
    }
  }

  private applyUniverse(nextSymbols: string[], isInitial: boolean): void {
    const now = this.now();
    this.flushSubscribed();

    const prevSet = new Set(this.symbols);
    const nextSet = new Set(nextSymbols);
    const added = nextSymbols.filter((s) => !prevSet.has(s));
    const removed = this.symbols.filter((s) => !nextSet.has(s));

    if (isInitial || !sameList(this.symbols, nextSymbols)) {
      const line: UniverseLine = {
        t: now,
        event: 'universe',
        symbols: [...nextSymbols],
        added,
        removed,
      };
      this.sink.appendLine('universe.jsonl', line);
    }

    this.symbols = [...nextSymbols];
    this.symbolSet = nextSet;

    if (this.conn === null) {
      this.startConnection();
      return;
    }

    if (removed.length > 0) {
      // Pongs are frames too: what the connection may have lost starts at the last canary trade when that is
      // earlier, as in handleLost. Taken before the loop below drops the removed coins from the canary.
      const canaryAt = this.canaryAt();
      const normalRemoved: string[] = [];
      const unsubCoins: string[] = [];

      for (const coin of removed) {
        const refusedSince = this.refused.get(coin);
        const wasQuarantined = this.quarantinedUntil.has(coin);
        if (refusedSince !== undefined) {
          this.writeGap({
            t: now,
            reason: 'subscribe-refused',
            conn: 0,
            symbols: [coin],
            from: refusedSince,
            to: now,
          });
          this.refused.delete(coin);
          this.quarantinedUntil.delete(coin);
        } else {
          normalRemoved.push(coin);
        }
        if (!wasQuarantined) {
          unsubCoins.push(coin);
        }
        this.subscribed.delete(coin);
        this.pending.delete(coin);
        this.suspects.delete(coin);
        this.convictions.delete(coin);
        if (this.aloneCoin === coin) this.aloneCoin = null;
      }

      if (normalRemoved.length > 0) {
        const lastFrame = this.conn.connected ? this.conn.lastFrame : null;
        const from =
          this.openGap?.from ?? (lastFrame === null ? null : canaryAt === null ? lastFrame : Math.min(lastFrame, canaryAt));
        if (from !== null) {
          this.writeGap({
            t: now,
            reason: 'symbol-removed',
            conn: 0,
            symbols: normalRemoved,
            from,
            to: now,
          });
        }
      }

      if (this.conn.connected) {
        for (const coin of unsubCoins) {
          this.sendUnsubscribe(coin);
        }
      }
    }

    if (this.conn.connected) {
      // While suspects are being asked one by one, a new coin joins their queue.
      const serial = this.suspects.size > 0;
      for (const coin of added) {
        if (this.isQuarantined(coin, now)) continue;
        if (serial) this.suspects.add(coin);
        else this.sendSubscribe(coin, now);
      }
      this.sendNextSuspect(now);
      this.maybeComplete(now);
    }
  }

  private startConnection(): void {
    const conn = new ReconnectingConnection({
      name: 'hl-0',
      url: HL_WS_URL,
      socketFactory: this.deps.socketFactory,
      now: this.now,
      random: this.deps.random,
      log: this.safeLog,
      config: {
        keepaliveEveryMs: PING_EVERY_MS,
        keepaliveMessage: PING_MESSAGE,
        staleAfterMs: STALE_AFTER_MS,
      },
      onOpen: () => this.handleOpen(),
      onFrame: (data, recv) => this.handleFrame(data, recv),
      onLost: (info) => this.handleLost(info),
      onGapClosed: () => undefined,
    });
    this.conn = conn;
    conn.start();
  }

  // --- Connection Handlers -------------------------------------------------

  private handleOpen(): void {
    if (this.stopping) return;
    const now = this.now();
    this.connOpenedAt = now;
    this.subscribed.clear();
    this.pending.clear();
    this.aloneCoin = null;
    this.acksOnConnection = 0;
    this.lastAckAt = null;
    this.canaryLastAt.clear();

    for (const [coin, until] of [...this.quarantinedUntil.entries()]) {
      if (now >= until) {
        this.quarantinedUntil.delete(coin);
        // It was refused before, so it is asked alone, after the others.
        this.suspects.add(coin);
      }
    }

    for (const coin of this.symbols) {
      if (!this.quarantinedUntil.has(coin) && !this.suspects.has(coin)) {
        this.sendSubscribe(coin, now);
      }
    }
    this.sendNextSuspect(now);
  }

  private handleFrame(data: string, recv: number): void {
    if (this.stopping) return;
    this.framesLastMinute++;
    this.sink.write(DATA_STREAM, recv, { t: recv, raw: data });

    let parsed: unknown;
    try {
      parsed = JSON.parse(data);
    } catch {
      return;
    }
    if (!isPlainObject(parsed)) return;

    try {
      if (parsed.channel === 'trades' && Array.isArray(parsed.data)) {
        this.tradesLastMinute += parsed.data.length;
        for (const entry of parsed.data) {
          if (isPlainObject(entry) && typeof entry.coin === 'string' && this.canaryLastAt.has(entry.coin)) {
            this.canaryLastAt.set(entry.coin, recv);
          }
          if (isPlainObject(entry) && typeof entry.time === 'number' && Number.isFinite(entry.time)) {
            if (this.connOpenedAt !== null && entry.time >= this.connOpenedAt) {
              this.lagsLastMinute.push(recv - entry.time);
            }
          }
        }
        return;
      }

      if (
        parsed.channel === 'subscriptionResponse' &&
        isPlainObject(parsed.data) &&
        parsed.data.method === 'subscribe' &&
        isPlainObject(parsed.data.subscription) &&
        parsed.data.subscription.type === 'trades' &&
        typeof parsed.data.subscription.coin === 'string'
      ) {
        this.confirmCoin(parsed.data.subscription.coin, recv);
        return;
      }

      if (parsed.channel === 'error') {
        if (typeof parsed.data === 'string' && parsed.data.startsWith(ALREADY_SUBSCRIBED_PREFIX)) {
          const rest = parsed.data.slice(ALREADY_SUBSCRIBED_PREFIX.length).trim();
          try {
            const sub: unknown = JSON.parse(rest);
            if (
              isPlainObject(sub) &&
              typeof sub.coin === 'string' &&
              (sub.type === undefined || sub.type === 'trades')
            ) {
              this.confirmCoin(sub.coin, recv);
              return;
            }
          } catch {
            // Unparseable error payload falls through to redacted error log.
          }
        }
        this.safeLog('server-error', { error: sanitizeServerError(parsed.data) });
      }
    } catch (err) {
      this.safeLog('frame-handle-error', { error: errorMessage(err) });
    }
  }

  private confirmCoin(coin: string, recv: number): void {
    if (!this.pending.has(coin)) return;
    this.pending.delete(coin);
    this.acksOnConnection++;
    this.lastAckAt = recv;
    this.silentLosses = 0;
    this.suspects.delete(coin);
    this.convictions.delete(coin);
    if (this.aloneCoin === coin) this.aloneCoin = null;
    if (!this.symbolSet.has(coin)) return;

    this.subscribed.add(coin);
    if (CANARY_COINS.includes(coin)) this.canaryLastAt.set(coin, recv);
    this.pendingSubscribed.push(coin);
    this.pendingSubscribedT = this.pendingSubscribedT === null ? recv : Math.max(this.pendingSubscribedT, recv);

    const refusedSince = this.refused.get(coin);
    if (refusedSince !== undefined) {
      this.flushSubscribed();
      this.writeGap({
        t: recv,
        reason: 'subscribe-refused',
        conn: 0,
        symbols: [coin],
        from: refusedSince,
        to: recv,
      });
      this.refused.delete(coin);
      this.quarantinedUntil.delete(coin);
    }

    this.sendNextSuspect(recv);
    this.maybeComplete(recv);
  }

  private flushSubscribed(): void {
    if (this.pendingSubscribed.length === 0) return;
    const symbols = this.pendingSubscribed.splice(0);
    const t = this.pendingSubscribedT ?? this.now();
    this.pendingSubscribedT = null;
    this.sink.appendLine('universe.jsonl', {
      t,
      event: 'subscribed',
      symbols,
    });
  }

  private handleLost(info: LostInfo): void {
    if (this.stopping) return;
    this.flushSubscribed();

    const reason: RecorderGapReason = this.pendingLostReason ?? info.reason;
    this.pendingLostReason = null;

    // A connection that had any coin confirmed had coverage to lose, complete or not.
    const hadCoverage = this.everComplete || this.subscribed.size > 0;
    if (hadCoverage && this.openGap === null) {
      // Pongs are frames too: what the connection may have lost starts at the last canary trade when that is earlier.
      const canaryAt = this.canaryAt();
      this.openGap = { reason, from: canaryAt === null ? info.lastFrameAt : Math.min(info.lastFrameAt, canaryAt) };
    }
    this.canaryLastAt.clear();

    const culprit = reason === 'disconnect' || reason === 'subscribe-timeout' ? this.blame() : null;

    this.subscribed.clear();
    this.pending.clear();
    this.aloneCoin = null;

    if (culprit !== null) this.quarantine(culprit, info.at, info.lastFrameAt);
  }

  /**
   * Decides what a loss with unanswered coins shows. The venue closes the whole socket on a coin it
   * does not know, and the acknowledgements of coins sent just before it can be lost with it, so a
   * burst names nobody: its unanswered coins become suspects and are asked one by one. A coin is the
   * culprit only when it was asked alone on a socket that had already answered for another.
   */
  private blame(): string | null {
    if (this.pending.size === 0) return null;
    const alone = this.pending.size === 1 && this.aloneCoin !== null && this.pending.has(this.aloneCoin) ? this.aloneCoin : null;
    if (alone !== null) {
      if (this.acksOnConnection > 0) return alone;
      // Nothing shows the socket worked. Ask another first, then this one again.
      this.suspects.delete(alone);
      this.suspects.add(alone);
      this.unproven = alone;
      return null;
    }
    // A socket that answered for nothing is usually just a bad connection: only a repeat counts.
    if (this.acksOnConnection === 0 && ++this.silentLosses < SILENT_LOSSES_BEFORE_SERIAL) return null;
    for (const coin of this.pending.keys()) this.suspects.add(coin);
    return null;
  }

  private quarantine(coin: string, now: number, lastFrameAt: number): void {
    const times = (this.convictions.get(coin) ?? 0) + 1;
    this.convictions.set(coin, times);
    const until = now + Math.min(QUARANTINE_MS * 2 ** (times - 1), QUARANTINE_MAX_MS);
    const from = this.refused.get(coin) ?? this.openGap?.from ?? lastFrameAt;
    this.quarantinedUntil.set(coin, until);
    this.refused.set(coin, now);
    // The culprit is known, so the others go back to being asked together.
    this.suspects.clear();
    this.unproven = null;
    this.safeLog('coin-quarantined', { coin, until, times });
    this.writeGap({ t: now, reason: 'subscribe-refused', conn: 0, symbols: [coin], from, to: now });
    this.triggerImmediateRefresh();
  }

  // --- Subscribe / Unsubscribe Helpers -------------------------------------

  private isQuarantined(coin: string, now: number): boolean {
    const until = this.quarantinedUntil.get(coin);
    if (until === undefined) return false;
    if (now >= until) {
      this.quarantinedUntil.delete(coin);
      return false;
    }
    return true;
  }

  private sendSubscribe(coin: string, now: number): void {
    if (!this.conn) return;
    this.pending.set(coin, now);
    this.conn.send(
      JSON.stringify({
        method: 'subscribe',
        subscription: { type: 'trades', coin },
      })
    );
  }

  /** Asks the next suspect once nothing else is waiting, so that a loss then names it. */
  private sendNextSuspect(now: number): void {
    if (!this.conn?.connected || this.pending.size > 0) return;
    const proven = this.acksOnConnection > 0 && this.unproven !== null && this.suspects.has(this.unproven);
    for (const coin of proven ? [this.unproven as string, ...this.suspects] : this.suspects) {
      if (!this.symbolSet.has(coin) || this.quarantinedUntil.has(coin) || this.subscribed.has(coin)) continue;
      this.aloneCoin = coin;
      this.sendSubscribe(coin, now);
      return;
    }
  }

  private sendUnsubscribe(coin: string): void {
    if (!this.conn) return;
    this.conn.send(
      JSON.stringify({
        method: 'unsubscribe',
        subscription: { type: 'trades', coin },
      })
    );
  }

  /** The time of the last sign of life of any acknowledged canary coin, or null while there is none. */
  private canaryAt(): number | null {
    if (this.deps.canary === false) return null;
    let latest: number | null = null;
    for (const [coin, at] of this.canaryLastAt) {
      if (!this.subscribed.has(coin)) continue;
      if (latest === null || at > latest) latest = at;
    }
    return latest;
  }

  private isComplete(): boolean {
    if (this.symbols.length === 0 || !this.conn || !this.conn.connected) return false;
    if (this.pending.size > 0) return false;
    return this.symbols.every((s) => this.subscribed.has(s) || this.quarantinedUntil.has(s));
  }

  private maybeComplete(now: number): void {
    if (!this.isComplete()) return;
    this.flushSubscribed();

    if (this.openGap) {
      this.writeGap({
        t: now,
        reason: this.openGap.reason,
        conn: 0,
        symbols: [...this.symbols],
        from: this.openGap.from,
        to: now,
      });
      this.openGap = null;
    }

    if (!this.everComplete) {
      this.everComplete = true;
      if (this.carriedFrom !== null) {
        this.writeGap({
          t: now,
          reason: 'process-start',
          conn: null,
          symbols: null,
          from: this.carriedFrom,
          to: now,
        });
      }
      this.lastCoveredUntil = this.computeCoveredUntil();
      this.queueHeartbeat(this.buildHeartbeat(false, this.lastCoveredUntil));
    }
  }

  // --- Tick, Heartbeat, and Gaps -------------------------------------------

  private tick(): void {
    if (this.stopping) return;
    const now = this.now();
    this.flushSubscribed();
    this.noteClockStep(now);

    this.lastCoveredUntil = this.computeCoveredUntil();
    this.sink.tick(now);

    if (!this.conn || !this.conn.connected || this.symbols.length === 0) return;

    const canaryAt = this.canaryAt();
    if (canaryAt !== null && now - canaryAt > CANARY_STALE_AFTER_MS) {
      // The socket answers pings but the feed is silent: the span is open from the last canary trade.
      this.safeLog('canary-silent', { lastCanaryAt: canaryAt });
      this.pendingLostReason = 'stale';
      this.conn.forceReconnect('stale');
      this.pendingLostReason = null;
      return;
    }

    if (this.pending.size > 0) {
      // A long burst is answered one by one: the limit runs from the last answer, not from the send.
      const since = Math.max(Math.min(...this.pending.values()), this.lastAckAt ?? 0);
      if (now - since >= ACK_TIMEOUT_MS) {
        const firstPending = this.pending.keys().next().value as string | undefined;
        this.safeLog('subscribe-timeout', { firstPending, pendingCount: this.pending.size });
        this.pendingLostReason = 'subscribe-timeout';
        this.conn.forceReconnect('stale');
        this.pendingLostReason = null;
      }
      return;
    }

    for (const [coin, until] of [...this.quarantinedUntil.entries()]) {
      if (now < until) continue;
      this.quarantinedUntil.delete(coin);
      if (!this.subscribed.has(coin) && this.symbolSet.has(coin)) {
        // One at a time, so a second refusal is its own.
        this.suspects.add(coin);
        this.sendNextSuspect(now);
        return;
      }
    }
  }

  private noteClockStep(now: number): void {
    const mono = this.monotonic();
    const last = this.lastTick;
    this.lastTick = { wall: now, mono };
    if (last === null) return;
    const step = now - last.wall - (mono - last.mono);
    if (Math.abs(step) <= CLOCK_STEP_MS) return;
    this.safeLog('clock-step', { stepMs: Math.round(step) });
    this.writeGap({
      t: now,
      reason: 'clock-step',
      conn: null,
      symbols: null,
      from: Math.min(last.wall, now) - STALE_AFTER_MS,
      to: Math.max(last.wall, now),
    });
  }

  private computeCoveredUntil(): number | null {
    let result: number | null;
    if (!this.everComplete) {
      result = this.carriedFrom;
    } else if (this.openGap) {
      result = this.openGap.from;
    } else if (this.conn) {
      // Nothing past the last canary trade: pongs keep a silent feed's connection looking alive.
      const canaryAt = this.canaryAt();
      result = canaryAt === null ? this.conn.lastFrame : Math.min(this.conn.lastFrame, canaryAt);
    } else {
      result = this.lastCoveredUntil;
    }

    const limits = [this.openGap?.from ?? null, this.sink.unsettledSince(), this.unrecordedFrom];
    for (const limit of limits) {
      if (limit !== null) result = result === null ? limit : Math.min(result, limit);
    }
    return result;
  }

  private buildHeartbeat(stopped: boolean, coveredUntil: number | null, at?: number): HyperliquidHeartbeat {
    let lagMsP50: number | null = null;
    let lagMsP99: number | null = null;
    let lagMsMax: number | null = null;
    if (this.lagsLastMinute.length > 0) {
      const sorted = [...this.lagsLastMinute].sort((a, b) => a - b);
      lagMsP50 = nearestRankPercentile(sorted, 50);
      lagMsP99 = nearestRankPercentile(sorted, 99);
      lagMsMax = sorted[sorted.length - 1];
    }

    return {
      t: at ?? this.now(),
      rev: this.rev,
      startedAt: this.startedAt,
      coveredUntil,
      universeAt: this.universeAt,
      symbols: [...(this.symbols.length > 0 ? this.symbols : this.carriedSymbols)],
      connected: this.conn?.connected ?? false,
      live: this.isComplete(),
      canary: this.canaryAt() !== null,
      subscribed: this.subscribed.size,
      quarantined: Array.from(this.quarantinedUntil.keys()).sort(compareAsc),
      framesLastMinute: this.framesLastMinute,
      tradesLastMinute: this.tradesLastMinute,
      lagMsP50,
      lagMsP99,
      lagMsMax,
      rowsRefused: this.sink.refused,
      linesRefused: this.sink.linesRefused,
      heartbeatsRefused: this.sink.heartbeatsRefused,
      linesWaiting: countWaitingOnce(this.lostGaps, this.retryingGaps),
      diskFloor: this.sink.diskFloorActive,
      freeGb: this.sink.freeGb,
      stopped,
    };
  }

  private queueHeartbeat(beat: HyperliquidHeartbeat): void {
    this.sink.writeHeartbeat(
      () => {
        if (this.unrecordedFrom === null || beat.coveredUntil === null) return beat;
        return { ...beat, coveredUntil: Math.min(beat.coveredUntil, this.unrecordedFrom) };
      },
      (ok) => this.noteHeartbeat(ok)
    );
  }

  /**
   * A recorder that cannot write its heartbeat writes nothing at all (an unwritable folder, a read-only
   * remount), yet its container would stay "Up". After HEARTBEAT_STUCK_AFTER failures in a row it asks to
   * be stopped with a failing exit code, so Docker's restart count shows the fault.
   */
  private noteHeartbeat(ok: boolean): void {
    if (ok) {
      this.heartbeatFailures = 0;
      return;
    }
    if (++this.heartbeatFailures < HEARTBEAT_STUCK_AFTER || this.fatalRaised || this.stopping) return;
    this.fatalRaised = true;
    this.safeLog('heartbeat-stuck', { failures: this.heartbeatFailures });
    this.deps.onFatal?.('heartbeat-stuck');
  }

  private emitHeartbeat(): void {
    if (this.stopping) return;
    const now = this.now();
    this.flushSubscribed();
    // The refused-coin lines of this minute go first, at most one per refused coin (so at most MAX_SUBSCRIPTIONS
    // of them, far below the queue cap). The heartbeat is queued behind them, so one of them that then fails with
    // an I/O error is a lost line that the heartbeat sees when its turn comes and does not vouch past.
    for (const [coin, lastEnd] of this.refused) {
      this.writeGap({
        t: now,
        reason: 'subscribe-refused',
        conn: 0,
        symbols: [coin],
        from: lastEnd,
        to: now,
      });
      this.refused.set(coin, now);
    }
    // The heartbeat goes ahead of the retry, which is unbounded: a backlog of retried lines that fills the queue
    // must not drop it, because a recorder that cannot write its heartbeat asks to be stopped. Lines that are
    // tried again still limit what it vouches for, because its coverage is limited again at its turn.
    const beat = this.buildHeartbeat(false, this.computeCoveredUntil(), now);
    this.queueHeartbeat(beat);
    this.retryLostGaps();

    const { symbols, ...rest } = beat;
    this.safeLog('heartbeat', { ...rest, symbolCount: symbols.length });
    this.framesLastMinute = 0;
    this.tradesLastMinute = 0;
    this.lagsLastMinute = [];
  }

  private get unrecordedFrom(): number | null {
    // A loop, not Math.min(...rows): a gap file that stays unwritable for weeks piles up more rows than
    // a spread can take, and the error would end the process from inside a timer.
    let min = this.universeLostFrom;
    for (const rows of [this.lostGaps, this.retryingGaps]) {
      for (const row of rows) {
        const start = this.lineStart(row);
        if (min === null || start < min) min = start;
      }
    }
    return min;
  }

  private lineStart(row: object): number {
    const { from, t } = row as { from?: unknown; t?: unknown };
    return typeof from === 'number' ? from : typeof t === 'number' ? t : this.now();
  }

  private handleLineError(fileName: string, row: object): void {
    if (fileName === 'gaps.jsonl') {
      this.lostGaps.push(row);
    } else {
      const at = this.lineStart(row);
      this.universeLostFrom = this.universeLostFrom === null ? at : Math.min(this.universeLostFrom, at);
    }
    // A line that cannot be written is tried again every minute, and unrecordedFrom reads the whole backlog:
    // the log shows the first twenty and then every thousandth.
    if (++this.lineLostLogged <= 20 || this.lineLostLogged % 1_000 === 0) {
      this.safeLog('line-lost', { file: fileName, lost: this.lineLostLogged, unrecordedFrom: this.unrecordedFrom });
    }
  }

  private retryLostGaps(): void {
    const rows = this.lostGaps.splice(0);
    if (rows.length === 0) return;
    // Loops and a set, not a spread and `includes`: a gap file that stays unwritable for weeks piles up
    // hundreds of thousands of rows, more than a spread can take and too many for a linear search per row.
    beginRetry(this.retryingGaps, this.retryingGapWrites, rows);
    for (const row of rows) this.sink.appendLine('gaps.jsonl', row);
    // A drain that takes longer than a minute can overlap the next batch: a row leaves the list only when no write is left.
    void this.sink.drain().then(() => {
      this.retryingGaps = endRetry(this.retryingGaps, this.retryingGapWrites, rows);
    });
  }

  private handleSinkGap(gap: SinkGap): void {
    this.writeGap({
      t: this.now(),
      reason: gap.reason,
      conn: null,
      symbols: null,
      from: gap.from,
      to: gap.to,
      ...(gap.stream !== undefined ? { stream: gap.stream } : {}),
      ...(gap.file !== undefined ? { file: gap.file } : {}),
    });
  }

  private writeGap(gap: RecorderGap): void {
    this.flushSubscribed();
    const row: RecorderGap = {
      t: gap.t,
      reason: gap.reason,
      conn: gap.conn,
      symbols: gap.symbols,
      from: Math.min(gap.from, gap.to),
      to: Math.max(gap.from, gap.to),
      ...(gap.stream !== undefined ? { stream: gap.stream } : {}),
      ...(gap.file !== undefined ? { file: gap.file } : {}),
    };
    this.sink.appendLine('gaps.jsonl', row);
  }
}

// --- CLI -------------------------------------------------------------------

function parseWholeNumber(flag: string, raw: string | undefined, min: number, max: number): number {
  if (raw === undefined || raw.startsWith('--')) {
    throw new Error(`missing value for ${flag}`);
  }
  if (!/^\d+$/.test(raw)) {
    throw new Error(`${flag} must be a whole number, got "${raw}"`);
  }
  const value = Number(raw);
  if (!Number.isSafeInteger(value) || value < min || value > max) {
    throw new Error(`${flag} must be ${min} to ${max}, got ${value}`);
  }
  return value;
}

function parseTokenList(flag: string, raw: string | undefined, pattern: RegExp): string[] {
  if (raw === undefined || raw.startsWith('--') || raw === '') {
    throw new Error(`missing value for ${flag}`);
  }
  const tokens = raw.split(',');
  if (tokens.length === 0) {
    throw new Error(`${flag} must not be empty`);
  }
  for (const token of tokens) {
    if (!pattern.test(token)) {
      throw new Error(`invalid item "${token}" for ${flag}`);
    }
  }
  if (new Set(tokens).size !== tokens.length) {
    throw new Error(`duplicate item in ${flag}`);
  }
  return tokens;
}

export function parseArgs(argv: string[]): ParsedArgs {
  let out: string | undefined;
  let top = DEFAULT_TOP;
  let dexes = [...DEFAULT_DEXES];
  let coins: string[] | null = null;
  let refreshHours = DEFAULT_REFRESH_HOURS;
  let minFreeGb = DEFAULT_MIN_FREE_GB;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) {
      throw new Error(`unexpected argument: ${arg}`);
    }
    const next = argv[i + 1];
    if (arg === '--out') {
      if (next === undefined || next.startsWith('--') || next.trim() === '') {
        throw new Error('missing value for --out');
      }
      out = next;
      i++;
    } else if (arg === '--top') {
      top = parseWholeNumber(arg, next, 1, 200);
      i++;
    } else if (arg === '--dexes') {
      dexes = parseTokenList(arg, next, DEX_PATTERN);
      i++;
    } else if (arg === '--coins') {
      coins = parseTokenList(arg, next, COIN_PATTERN);
      i++;
    } else if (arg === '--refresh-hours') {
      refreshHours = parseWholeNumber(arg, next, 1, 24);
      i++;
    } else if (arg === '--min-free-gb') {
      minFreeGb = parseWholeNumber(arg, next, 0, 1000);
      i++;
    } else {
      throw new Error(`unknown flag: ${arg}`);
    }
  }

  if (!out) {
    throw new Error('--out is required');
  }

  return { out, top, dexes, coins, refreshHours, minFreeGb };
}

export { FATAL_DEADLINE_MS };

export interface SignalSource {
  on(event: 'SIGTERM' | 'SIGINT', listener: (signal: NodeJS.Signals) => void): unknown;
  off(event: 'SIGTERM' | 'SIGINT', listener: (signal: NodeJS.Signals) => void): unknown;
}

/** What `main` takes from the process. Tests replace them, the recorder never does. */
export interface MainOverrides {
  socketFactory?: TapeSocketFactory;
  fetchFn?: FetchFn;
  log?: SinkLogFn;
  statfs?: SinkDeps['statfs'];
  /** Called for a second signal, instead of `process.exit(1)`. */
  exit?: (code: number) => void;
  fatalDeadlineMs?: number;
  /** Receives the process signals (default: the process itself). */
  signals?: SignalSource;
  /** Where the error lines of the stop and the forced exit go (default: console.error). */
  logError?: (line: string) => void;
}

export async function main(argv: string[] = process.argv.slice(2), overrides: MainOverrides = {}): Promise<number> {
  const args = parseArgs(argv);
  let socketFactory = overrides.socketFactory;
  if (!socketFactory) {
    const Ctor = (globalThis as { WebSocket?: TapeWebSocketConstructor }).WebSocket;
    if (!Ctor) {
      throw new Error('No global WebSocket: the recorder needs Node 22 or later');
    }
    socketFactory = tapeSocketFactory(Ctor);
  }
  if (!overrides.fetchFn && typeof globalThis.fetch !== 'function') {
    throw new Error('No global fetch');
  }

  const now = () => Date.now();
  const log: SinkLogFn =
    overrides.log ??
    ((event, fields) => {
      console.log(JSON.stringify({ ts: new Date(now()).toISOString(), event, ...sanitizeLogFields(fields) }));
    });
  const logError = overrides.logError ?? ((line: string) => console.error(line));
  const exit = overrides.exit ?? ((code: number) => process.exit(code));
  const signals = overrides.signals ?? process;
  const fatalDeadlineMs = overrides.fatalDeadlineMs ?? FATAL_DEADLINE_MS;

  const rev = process.env.RECORDER_REV?.trim() || null;

  // Set below, once the process can finish with a code.
  let onFatal: (reason: string) => void = () => undefined;
  const recorder = new HyperliquidTradesRecorder({
    onFatal: (reason) => onFatal(reason),
    dir: path.join(path.resolve(args.out), RECORDER_DIR),
    socketFactory,
    fetchFn: overrides.fetchFn ?? ((url, init) => fetch(url, { ...init, signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) })),
    log,
    now,
    monotonic: () => performance.now(),
    top: args.top,
    dexes: args.dexes,
    coins: args.coins,
    refreshEveryMs: args.refreshHours * 3_600_000,
    minFreeBytes: args.minFreeGb * 1024 ** 3,
    ...(overrides.statfs !== undefined ? { statfs: overrides.statfs } : {}),
    rev,
  });

  return new Promise<number>((resolve) => {
    let settled = false;
    let signalled = false;
    let deadline: Timer | null = null;

    const finish = (code: number) => {
      if (settled) return;
      settled = true;
      if (deadline !== null) clearTimeout(deadline);
      signals.off('SIGTERM', onSignal);
      signals.off('SIGINT', onSignal);
      resolve(code);
    };

    const onSignal = (signal: NodeJS.Signals) => {
      if (signalled) {
        logError(JSON.stringify({ ts: new Date(now()).toISOString(), event: 'forced-exit', signal }));
        exit(1);
        return;
      }
      signalled = true;
      recorder.stop(signal).then(
        () => finish(0),
        (err) => {
          logError(
            JSON.stringify({
              ts: new Date(now()).toISOString(),
              event: 'stop-error',
              error: sanitizeServerError(errorMessage(err)),
            })
          );
          finish(1);
        }
      );
    };

    // The recorder cannot write anything: stop it cleanly and exit 1, so Docker's restart count shows it.
    // A stop that does not come back (a hung file operation) must not keep a recorder that writes nothing
    // alive: after the deadline the process exits 1 whatever the stop is doing.
    onFatal = (reason) => {
      if (signalled) return;
      signalled = true;
      deadline = setTimeout(() => {
        logError(JSON.stringify({ ts: new Date(now()).toISOString(), event: 'fatal-deadline', reason }));
        finish(1);
      }, fatalDeadlineMs);
      void recorder.stop(reason).then(
        () => finish(1),
        () => finish(1)
      );
    };

    signals.on('SIGTERM', onSignal);
    signals.on('SIGINT', onSignal);

    recorder.start().catch((err) => {
      log('start-error', { error: sanitizeServerError(errorMessage(err)) });
      void recorder.stop('start-error').then(
        () => finish(1),
        () => finish(1)
      );
    });
  });
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((err) => {
      console.error(JSON.stringify({ event: 'fatal', error: sanitizeServerError(errorMessage(err)) }));
      process.exit(1);
    });
}
