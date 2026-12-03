/**
 * Long-lived Bybit V5 USDT linear perpetual liquidation stream recorder.
 *
 * Purpose:
 * Records every WebSocket frame from Bybit's `allLiquidation` stream unchanged
 * with our receipt timestamp, along with instrument list snapshots, universe
 * transitions, and every gap span in which data may be missing. Records only:
 * no strategy, scoring, or execution reads this data without a separate lock.
 *
 * The stream and the calls:
 * - Public linear WebSocket: `wss://stream.bybit.com/v5/public/linear`
 * - Subscribe / unsubscribe batches of 10 topics:
 *   `{"op":"subscribe","req_id":"s0-1","args":["allLiquidation.BTCUSDT"]}`
 * - Pushed every 500 ms per symbol; client heartbeat `{"op":"ping"}` every 20 s
 * - Instrument universe via REST `GET /v5/market/instruments-info?category=linear&status=Trading&limit=1000`
 *   (paginated sequentially through `bybit-universe.ts`), sharded at 150 symbols per socket.
 *
 * Time semantics:
 * `t` in every output row, gap line, universe line, and heartbeat is OUR local
 * clock in ms at receipt or event time. `T` (liquidation update time) and `ts`
 * (push time) inside raw Bybit payloads are Bybit's clock. The measured lag
 * (`t - T`) includes Bybit's 500 ms batching window plus any clock offset
 * between our host and Bybit.
 *
 * Rows, gaps, and coverage rule:
 * - Data stream (`bybit-liquidation-HH.jsonl.gz`): `{"t": <receipt ms>, "conn": <shard>, "raw": "<frame>"}`
 * - Canary stream (`bybit-canary-HH.jsonl.gz`): `{"t": <receipt ms>, "conn": <shard>}` for every frame of the
 *   canary topic (see CANARY below). Those frames are not in the data stream.
 * - Instrument stream (`bybit-instruments-HH.jsonl.gz`): one `PageRecord` per REST page fetched
 * - Parts ledger (`parts.jsonl`): one line per published part file of the data and canary streams (stream, hour,
 *   file name, rows, sha256 of the decompressed content), so `stream-check.ts` can tell a lost part of an hour
 *   from a whole hour (see PARTS LEDGER in `stream-sink.ts`).
 * - Gaps (`gaps.jsonl`): each line is a span `[from, to]` in ms where data for `symbols`
 *   (or every symbol when `symbols` is null) may be missing.
 * - Universe (`universe.jsonl`): one `start` line per process, `universe` snapshots
 *   (`symbols`, `added`, `removed`, `rejected`) and per-batch `subscribed` confirmations.
 * - `heartbeat.json`: rewritten at start, when every connection is first complete,
 *   every minute and at stop. `coveredUntil` is how far the files account for.
 *
 * A symbol was covered at time X when all of these hold:
 *   0. X is not later than `coveredUntil` in `heartbeat.json`. A gap line is only
 *      written when its span ends, so nothing after that time is accounted for.
 *      Without a readable heartbeat, or with a null value, nothing is covered.
 *      `coveredUntil` never passes the last canary frame of a shard whose canary
 *      is acknowledged, so a feed that stopped while pings are answered stops it.
 *   1. Let r be the latest `start` line with `t <= X`. A `subscribed` line names
 *      the symbol with `r <= t <= X`. Let s be the latest such `t`. A line of an
 *      earlier run does not count: the symbol may have left the list since.
 *   2. No `subscribe-failed` gap that names it has `s < to <= X`.
 *   3. No `universe` line that lists it in `removed` has `s < t <= X`.
 *   4. No gap line with `from <= X <= to` has `symbols` null or naming it,
 *      ignoring gap lines whose `stream` is `bybit-instruments`.
 *   5. No `.tmp` file of the data stream exists for the hour of X. An hour still
 *      being written is not published yet, and after a crash the next start
 *      reports it as `crashed-file`.
 * If a gap line cannot be written, `coveredUntil` stays at the start of that span
 * while the line is tried again every minute. A universe line is not tried again,
 * because that file is read in order: its span is held until the process restarts.
 *
 * What changes a subscription:
 * - A subscribe request unanswered for 10 s closes its connection, and its symbols
 *   are then asked one by one. One that stays unanswered while others on the
 *   connection are acknowledged is recorded as `subscribe-failed` and asked again
 *   every five minutes, so one bad symbol cannot keep a connection in a loop.
 * - An answer to a request that was given up on (`subscribe-unanswered`) is taken when it comes
 *   late and succeeds: the symbol is subscribed from then on and its failed span ends.
 * - A symbol leaves the list only when two refreshes in a row lack it (the second
 *   follows within five minutes), so one short answer unsubscribes nothing. At start the
 *   previous run's list stands in for the first of the two.
 * - A wall clock that steps by more than a second writes a `clock-step` gap over
 *   the step and the 50 s before it.
 *
 * CANARY:
 * Liquidations are rare, so a quiet shard is normal and a pong (sent every 20 s) says only that the socket
 * answers. Every connection therefore also subscribes `kline.1.BTCUSDT`, which Bybit pushes all the time
 * (its documentation says every 1 to 60 s, not checked against the venue by this code). Its frames go to
 * the canary stream. For a shard with an acknowledged canary, `coveredUntil` never passes the last canary
 * frame, and CANARY_STALE_AFTER_MS (60 s) without one closes the connection and records a `stale` gap from
 * that frame, whatever pongs arrived. A gap that starts at a loss starts at the last canary frame when
 * that is earlier than the last frame. `stream-check.ts` takes no pong as a frame and takes the canary
 * rows as the frames of their connection.
 *
 * KNOWN LIMITS:
 * - A canary that Bybit refuses or leaves unanswered for 10 s is logged (`canary-rejected`,
 *   `canary-unanswered`) and asked for again, under a new request id, after CANARY_RETRY_MS. Until one is
 *   acknowledged, coverage of that shard stays at the moment the canary was first asked for: pongs never
 *   move it. The heartbeat counts only the shards with an acknowledged canary in `canaryShards`. When a
 *   later request is acknowledged after more than CANARY_STALE_AFTER_MS, the stretch since the first request
 *   is recorded as a `stale` gap. Only the newest request's answer is taken.
 * - A single topic that stops while the canary keeps flowing (a server that drops one subscription) is not
 *   noticed.
 * - An unsubscribe (a symbol that left the list) is acknowledged like a subscribe: unanswered or refused for
 *   10 s it is sent once more, then the connection is replaced, so Bybit cannot go on pushing a topic the
 *   recorder no longer lists. Frames of a symbol that is no longer on the shard are not stored.
 *
 * One writer per folder and a stuck disk:
 * The folder is claimed (`writer.json`, see `HourlyGzipSink.claimFolder`) before anything in it is
 * touched, and a second recorder on it exits with an error instead of renaming the first one's open
 * files. If the claim is taken over by another writer anyway, the next heartbeat, ledger line or new hour
 * file notices (the claim carries a random token), all writing stops and the recorder exits with code 1.
 * Ten heartbeats in a row that cannot be written stop the recorder with exit code 1 too, so a container that
 * can write nothing does not stay "Up".
 *
 * Usage:
 * npx tsx scripts/research/bybit-liquidation-recorder.ts --out <dir> [--refresh-hours 1] [--min-free-gb 60]
 */
import fs from 'node:fs';
import path from 'node:path';

import { ReconnectingConnection, type LostInfo } from '@/lib/tape-recorder/connection';
import { tapeSocketFactory, type TapeWebSocketConstructor } from '@/lib/tape-recorder/socket';
import type { TapeSocketFactory } from '@/lib/tape-recorder/types';

import { acceptUniverse, fetchUniverse, planShards, type FetchFn } from './bybit-universe';
import {
  beginRetry,
  countWaitingOnce,
  endRetry,
  FATAL_DEADLINE_MS,
  HourlyGzipSink,
  SINK_GAP_REASONS,
  type SinkConfig,
  type SinkDeps,
  type SinkGap,
  type SinkLogFn,
} from './stream-sink';

export const BYBIT_LINEAR_WS = 'wss://stream.bybit.com/v5/public/linear';
export const TOPIC_PREFIX = 'allLiquidation.';
export const RECORDER_DIR = 'bybit-liquidation';
export const DATA_STREAM = 'bybit-liquidation';
export const INSTRUMENT_STREAM = 'bybit-instruments';
export const SUBSCRIBE_BATCH = 10;
export const ACK_TIMEOUT_MS = 10_000;
export const PING_EVERY_MS = 20_000;
export const PING_MESSAGE = '{"op":"ping"}';
export const STALE_AFTER_MS = 50_000;
export const TICK_MS = 250;
export const HEARTBEAT_EVERY_MS = 60_000;
/** A new listing is recorded only from the refresh that first returns it. */
export const DEFAULT_REFRESH_HOURS = 1;
export const REFRESH_RETRY_MS = 5 * 60_000;
/** A wall clock that moved this much more or less than the monotonic one since the last tick has stepped. */
export const CLOCK_STEP_MS = 1_000;
export const START_RETRY_MS = 30_000;
export const DEFAULT_MIN_FREE_GB = 60;
/** Heartbeats that failed to reach the disk in a row after which the recorder asks to be stopped. */
export const HEARTBEAT_STUCK_AFTER = 10;
/** A refused symbol is asked for again after this long, because what it misses cannot be rebuilt. */
export const FAILED_RETRY_MS = 5 * 60_000;
/**
 * Every shard also subscribes one steady topic, the canary, which Bybit pushes all the time. Liquidations
 * are rare, so a shard can be quiet for minutes with nothing wrong, but a canary that stops while pings
 * are still answered means the feed is gone. Its frames go to their own small stream, not the data stream.
 */
export const CANARY_TOPIC = 'kline.1.BTCUSDT';
export const CANARY_STREAM = 'bybit-canary';
/**
 * No canary frame for this long closes the connection and records the span from the last canary frame.
 * Bybit's documentation gives a push every 1 to 60 s for kline topics (not checked against the venue by
 * this code), and BTCUSDT trades all the time, so a minute without a push is not a quiet market.
 */
export const CANARY_STALE_AFTER_MS = 60_000;
/**
 * The silence the recorder can let through: it judges the canary only on a tick, so a silence of up to
 * CANARY_STALE_AFTER_MS plus one tick may be unanswered by a gap. A reader of the files must not call that
 * silent (stream-check.ts default).
 */
export const CANARY_JUDGED_LIMIT_MS = CANARY_STALE_AFTER_MS + TICK_MS;
/** A canary request that Bybit refused or left unanswered is sent again (with a new request id) after this long. */
export const CANARY_RETRY_MS = 30_000;

/** Every reason a line of gaps.jsonl can carry (`stream-check.ts` accepts no other as the explanation of a silence). */
export const RECORDER_GAP_REASONS = [
  'process-start',
  'disconnect',
  'connect-failed',
  'stale',
  'subscribe-timeout',
  'subscribe-failed',
  /** Symbols that left the list: whatever they pushed after the connection's last frame is not held. */
  'symbol-removed',
  /** The host clock stepped: stamps and silence timers around the step cannot be trusted. */
  'clock-step',
  ...SINK_GAP_REASONS,
] as const;
export type RecorderGapReason = (typeof RECORDER_GAP_REASONS)[number];

/** One line of gaps.jsonl. A span of ms in which data of `symbols` (null: every symbol) may be missing. */
export interface RecorderGap {
  t: number;
  reason: RecorderGapReason;
  conn: number | null;
  symbols: string[] | null;
  from: number;
  to: number;
  stream?: string;
  file?: string;
}

export type UniverseLine =
  | { t: number; event: 'start'; carriedFrom: number | null }
  | { t: number; event: 'universe'; symbols: string[]; added: string[]; removed: string[]; rejected: string[] }
  | { t: number; event: 'subscribed'; conn: number; symbols: string[] };

export interface BybitHeartbeat {
  t: number;
  rev: string | null;
  startedAt: number;
  coveredUntil: number | null;
  universeAt: number | null;
  symbols: string[];
  shards: number;
  shardsConnected: number;
  shardsLive: number;
  /** Shards whose canary is acknowledged: their silence is judged by the canary, not by any frame. */
  canaryShards: number;
  subscribed: number;
  failed: string[];
  framesLastMinute: number;
  liquidationsLastMinute: number;
  lagMsP50: number | null;
  lagMsP99: number | null;
  lagMsMax: number | null;
  rowsRefused: number;
  /** Lines of gaps.jsonl, universe.jsonl and parts.jsonl refused (below half the disk floor, or a full write queue), each line counted once. A refused heartbeat is no line: see `heartbeatsRefused`. */
  linesRefused: number;
  /** Heartbeat writes refused behind a full write queue, each counted when it is refused. */
  heartbeatsRefused: number;
  /** Gap lines that are not on disk yet and are tried again every minute, each counted once. They are the lines that cap `coveredUntil`. */
  linesWaiting: number;
  /** `parts.jsonl` lines that are not on disk yet and are tried again every minute, each counted once. They never cap `coveredUntil`. */
  partsWaiting: number;
  diskFloor: boolean;
  freeGb: number | null;
  stopped: boolean;
}

export interface RecorderDeps {
  /** The recorder's own folder (`<out>/bybit-liquidation`). */
  dir: string;
  socketFactory: TapeSocketFactory;
  fetchFn: FetchFn;
  log: SinkLogFn;
  now?: () => number;
  /** Milliseconds that never step, to notice that the wall clock did. Defaults to `now`, which sees no step. */
  monotonic?: () => number;
  random?: () => number;
  refreshEveryMs?: number;
  minFreeBytes?: number;
  statfs?: SinkDeps['statfs'];
  /** Who this process is, for the claim on the folder. Defaults to the host name and pid. Tests set it. */
  identity?: SinkDeps['identity'];
  /** Overrides of the sink's settings. Tests set them. */
  sinkConfig?: Partial<SinkConfig>;
  /** Called once when the recorder cannot do its job and should be stopped with a failing exit code. */
  onFatal?: (reason: string) => void;
  /** Whether each shard subscribes the canary topic. On unless false; only tests of other behaviour turn it off. */
  canary?: boolean;
  rev?: string | null;
}

interface PendingSubscribe {
  reqId: string;
  symbols: string[];
  sentAt: number;
}

interface PendingUnsubscribe {
  reqId: string;
  symbols: string[];
  sentAt: number;
  /** 0 for the first request, 1 for the one repeat. */
  tries: number;
}

interface CanaryState {
  /** The newest request. Answers to older ids are ignored. */
  reqId: string;
  sentAt: number;
  /** When this connection first asked for the canary. */
  firstSentAt: number;
  ackedAt: number | null;
  lastAt: number | null;
  /** True while the newest request waits for its answer. */
  open: boolean;
  /** When the newest request was refused or given up on, for the next try. */
  settledAt: number | null;
}

interface ShardState {
  index: number;
  symbols: string[];
  conn: ReconnectingConnection | null;
  everLive: boolean;
  subscribed: Set<string>;
  pending: Map<string, PendingSubscribe>;
  failed: Map<string, number>;
  openGap: { reason: RecorderGapReason; from: number } | null;
  pendingLostReason: RecorderGapReason | null;
  /** Symbols of a request that went unanswered. Each is asked alone until one is acknowledged. */
  suspects: Set<string>;
  /** Requests given up on (their symbol is recorded as failed), kept in case Bybit answers late. Cleared on a loss. */
  givenUp: Map<string, PendingSubscribe>;
  /** The canary subscription of this connection, or null when none is asked for. Refused or unanswered, it is asked for again. */
  canary: CanaryState | null;
  /** True once Bybit has answered any request of this connection (a pong is not an answer). */
  answered: boolean;
  /** Unsubscribe requests waiting for their answer. */
  unsubs: Map<string, PendingUnsubscribe>;
}

type Timer = ReturnType<typeof setTimeout>;
type Interval = ReturnType<typeof setInterval>;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function sameList(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function chunkArray<T>(items: readonly T[], size: number): T[][] {
  const out: T[][] = [];
  for (let i = 0; i < items.length; i += size) {
    out.push(items.slice(i, i + size));
  }
  return out;
}

/** The last readable `start` line of universe.jsonl, or null. */
function lastStartLine(dir: string): { t: number; carriedFrom: number | null } | null {
  let lines: string[];
  try {
    lines = fs.readFileSync(path.join(dir, 'universe.jsonl'), 'utf8').split('\n');
  } catch {
    return null;
  }
  for (let i = lines.length - 1; i >= 0; i--) {
    try {
      const line: unknown = JSON.parse(lines[i]);
      if (isPlainObject(line) && line.event === 'start' && typeof line.t === 'number') {
        return { t: line.t, carriedFrom: typeof line.carriedFrom === 'number' ? line.carriedFrom : null };
      }
    } catch {
      // An empty or torn line.
    }
  }
  return null;
}

function nearestRankPercentile(sorted: readonly number[], percentile: number): number {
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil((percentile / 100) * sorted.length) - 1));
  return sorted[index];
}

export class BybitLiquidationRecorder {
  private readonly now: () => number;
  private readonly monotonic: () => number;
  private readonly refreshEveryMs: number;
  private readonly rev: string | null;
  private readonly sink: HourlyGzipSink;

  private readonly shards: ShardState[] = [];
  private symbols: string[] = [];
  private startedAt: number;
  private universeAt: number | null = null;
  private carriedFrom: number | null = null;
  private lastCoveredUntil: number | null = null;
  private everAllComplete = false;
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
  /**
   * `parts.jsonl` lines that were not written. A part line does not depend on the order of the file and says
   * nothing about what the feed recorded, so it is tried again every minute and never limits the coverage.
   */
  private lostParts: object[] = [];
  private retryingParts: object[] = [];
  private retryingPartWrites = new Map<object, number>();
  /** Part lines already reported as unledgered, so a line refused again every minute is logged once. */
  private unledgeredLogged = new WeakSet<object>();
  /** Symbols the last list dropped, kept until the next list drops them too. */
  private pendingRemovals = new Set<string>();
  private lastTick: { wall: number; mono: number } | null = null;
  private heartbeatFailures = 0;
  private fatalRaised = false;
  private recovery: Promise<string[]> | null = null;

  private reqSeq = 0;
  private canarySeq = 0;
  private framesLastMinute = 0;
  private liquidationsLastMinute = 0;
  private strayFrames = 0;
  private lineLostLogged = 0;
  private lagsLastMinute: number[] = [];

  private tickTimer: Interval | null = null;
  private heartbeatTimer: Interval | null = null;
  private refreshTimer: Timer | null = null;
  private startRetryTimer: Timer | null = null;
  private startRetryResolve: (() => void) | null = null;
  private refreshInFlight = false;

  private startPromise: Promise<void> | null = null;
  private stopPromise: Promise<void> | null = null;
  private stopping = false;
  private stopped = false;
  private finalCoveredUntil: number | null = null;

  constructor(private readonly deps: RecorderDeps) {
    this.now = deps.now ?? (() => Date.now());
    this.monotonic = deps.monotonic ?? this.now;
    this.refreshEveryMs = deps.refreshEveryMs ?? DEFAULT_REFRESH_HOURS * 3_600_000;
    this.rev = deps.rev ?? null;
    this.startedAt = this.now();

    this.sink = new HourlyGzipSink({
      dir: deps.dir,
      now: this.now,
      log: deps.log,
      onGap: (gap) => this.handleSinkGap(gap),
      onLineError: (fileName, row) => this.handleLineError(fileName, row),
      // The parts ledger lets the checker tell a lost part file of an hour from a whole hour.
      config: { partsLedger: true, ...(deps.minFreeBytes !== undefined ? { minFreeBytes: deps.minFreeBytes } : {}), ...deps.sinkConfig },
      ...(deps.statfs !== undefined ? { statfs: deps.statfs } : {}),
      ...(deps.identity !== undefined ? { identity: deps.identity } : {}),
      // Another writer took the folder: this one has stopped writing and asks to be stopped.
      onFatal: (reason) => this.raiseFatal(reason),
    });
  }

  /** Recovers leftovers, checks disk, reads prior heartbeat, starts timers, and acquires the initial universe. */
  start(): Promise<void> {
    if (!this.startPromise) {
      this.startPromise = this.doStart();
    }
    return this.startPromise;
  }

  /** Gracefully stops connections, closes open gaps and failed-symbol spans, writes final heartbeat, and publishes files. */
  stop(signal: string): Promise<void> {
    if (!this.stopPromise) {
      this.stopPromise = this.doStop(signal);
    }
    return this.stopPromise;
  }

  /** Returns the current heartbeat view without resetting the minute counters. */
  snapshot(): BybitHeartbeat {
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
      this.deps.log('recovered-tmp-files', { files: recovered });
    }
    if (this.stopping) return;

    await this.sink.checkDisk();
    if (this.stopping) return;

    const previous = await this.sink.readHeartbeat<BybitHeartbeat>();
    if (this.stopping) return;
    this.resumeLoaded = true;

    // Where the span this process has to account for begins. A previous run without a coverage time is
    // taken as uncovered from its start, and without a readable heartbeat its `start` line stands in.
    if (previous !== null) {
      const known = [previous.coveredUntil, previous.startedAt, previous.t];
      this.carriedFrom = known.find((v): v is number => typeof v === 'number' && Number.isFinite(v)) ?? null;
    } else {
      const line = lastStartLine(this.deps.dir);
      this.carriedFrom = line === null ? null : (line.carriedFrom ?? line.t);
      if (line !== null) this.deps.log('heartbeat-unreadable', { from: this.carriedFrom });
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
    const startLine: UniverseLine = { t: this.now(), event: 'start', carriedFrom: this.carriedFrom };
    this.sink.appendLine('universe.jsonl', startLine);
    this.queueHeartbeat(this.buildHeartbeat(false, this.carriedFrom));

    this.tickTimer = setInterval(() => this.tick(), TICK_MS);
    this.heartbeatTimer = setInterval(() => this.emitHeartbeat(), HEARTBEAT_EVERY_MS);

    while (!this.stopping) {
      const result = await fetchUniverse(this.deps.fetchFn, this.now);
      if (this.stopping) return;

      for (const page of result.pages) {
        this.sink.write(INSTRUMENT_STREAM, page.t, page);
      }

      if (result.ok) {
        const verdict = acceptUniverse(prevSymbols, result.symbols);
        if (verdict.accepted) {
          this.universeAt = this.now();
          // The same two-list rule as in a refresh: one short answer unsubscribes nothing, so a symbol of the
          // previous run that this list lacks is still subscribed and leaves only if the confirming list lacks it too.
          const listed = new Set(result.symbols);
          const missing = prevSymbols.filter((s) => !listed.has(s));
          this.pendingRemovals = new Set(missing);
          if (missing.length > 0) this.deps.log('universe-removal-held', { symbols: missing });
          const first = missing.length > 0 ? [...result.symbols, ...missing].sort() : result.symbols;
          this.applyUniverse(first, result.rejected, true);
          this.scheduleRefresh(missing.length > 0 ? this.confirmDelayMs() : this.refreshEveryMs);
          return;
        }
        this.deps.log('universe-rejected', { reason: verdict.reason });
        if (prevSymbols.length > 0) {
          this.applyUniverse(prevSymbols, [], true);
          this.scheduleRefresh(REFRESH_RETRY_MS);
          return;
        }
        this.deps.log('universe-failed', { error: verdict.reason });
      } else {
        this.deps.log('universe-failed', { error: result.error });
        if (prevSymbols.length > 0) {
          this.applyUniverse(prevSymbols, [], true);
          this.scheduleRefresh(REFRESH_RETRY_MS);
          return;
        }
      }

      await this.waitStartRetry(START_RETRY_MS);
    }
  }

  private async doStop(signal: string): Promise<void> {
    this.stopping = true;
    this.deps.log('stopping', { signal });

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

    this.finalCoveredUntil = this.computeCoveredUntil();
    const now = this.now();

    for (const shard of this.shards) {
      shard.conn?.stop();
      shard.conn = null;
      shard.subscribed.clear();
      shard.pending.clear();
    }

    for (const shard of this.shards) {
      if (shard.openGap) {
        this.writeGap({
          t: now,
          reason: shard.openGap.reason,
          conn: shard.index,
          symbols: [...shard.symbols],
          from: shard.openGap.from,
          to: now,
        });
        shard.openGap = null;
      }
    }

    for (const shard of this.shards) {
      for (const [sym, failedSince] of shard.failed) {
        this.writeGap({
          t: now,
          reason: 'subscribe-failed',
          conn: shard.index,
          symbols: [sym],
          from: failedSince,
          to: now,
        });
      }
      shard.failed.clear();
    }

    this.stopped = true;
    // A stop can arrive while the leftovers of a crash are still being reported.
    await this.recovery?.catch((err) => this.deps.log('recover-error', { error: errorMessage(err) }));
    // The files are published first: a failure there limits what the last heartbeat may vouch for.
    await this.sink.closeAll();
    // The final heartbeat goes first: a backlog of retried lines that fills the queue must not drop it. Its
    // coverage is limited again when its turn comes, so lines that are lost meanwhile still limit it.
    if (this.resumeLoaded) this.queueHeartbeat(this.buildHeartbeat(true, this.finalCoveredUntil));
    this.retryLostLines();
    await this.sink.drain();
    this.deps.log('stopped', { accepted: this.sink.accepted, rowsRefused: this.sink.refused });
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

  private async doRefresh(): Promise<void> {
    if (this.stopping || this.refreshInFlight) return;
    this.refreshInFlight = true;
    try {
      const result = await fetchUniverse(this.deps.fetchFn, this.now);
      if (this.stopping) return;

      for (const page of result.pages) {
        this.sink.write(INSTRUMENT_STREAM, page.t, page);
      }

      if (!result.ok) {
        this.deps.log('universe-failed', { error: result.error });
        this.scheduleRefresh(REFRESH_RETRY_MS);
        return;
      }

      const verdict = acceptUniverse(this.symbols, result.symbols);
      if (!verdict.accepted) {
        this.deps.log('universe-rejected', { reason: verdict.reason });
        this.scheduleRefresh(REFRESH_RETRY_MS);
        return;
      }

      this.universeAt = this.now();
      // One short answer must not unsubscribe anything: a symbol leaves when two lists in a row lack it.
      const listed = new Set(result.symbols);
      const held = this.symbols.filter((s) => !listed.has(s) && !this.pendingRemovals.has(s));
      this.pendingRemovals = new Set(held);
      if (held.length > 0) this.deps.log('universe-removal-held', { symbols: held });
      const next = held.length > 0 ? [...result.symbols, ...held].sort() : result.symbols;
      this.applyUniverse(next, result.rejected, false);
      this.scheduleRefresh(held.length > 0 ? this.confirmDelayMs() : this.refreshEveryMs);
    } catch (err) {
      this.deps.log('universe-failed', { error: errorMessage(err) });
      if (!this.stopping) {
        this.scheduleRefresh(REFRESH_RETRY_MS);
      }
    } finally {
      this.refreshInFlight = false;
    }
  }

  private confirmDelayMs(): number {
    return Math.min(REFRESH_RETRY_MS, this.refreshEveryMs);
  }

  // --- Sharding and Universe Application -----------------------------------

  private applyUniverse(nextSymbols: string[], rejected: string[], isInitial: boolean): void {
    const now = this.now();
    const existing = this.shards.map((s) => s.symbols);
    const plan = planShards(nextSymbols, existing);

    if (isInitial || !sameList(this.symbols, nextSymbols)) {
      const line: UniverseLine = {
        t: now,
        event: 'universe',
        symbols: [...nextSymbols],
        added: plan.added,
        removed: plan.removed,
        rejected: [...rejected],
      };
      this.sink.appendLine('universe.jsonl', line);
    }

    this.symbols = [...nextSymbols];

    for (let i = 0; i < plan.shards.length; i++) {
      const newSyms = plan.shards[i];
      if (i >= this.shards.length) {
        const shard: ShardState = {
          index: i,
          symbols: [...newSyms],
          conn: null,
          everLive: false,
          subscribed: new Set(),
          pending: new Map(),
          failed: new Map(),
          openGap: null,
          pendingLostReason: null,
          suspects: new Set(),
          givenUp: new Map(),
          canary: null,
          answered: false,
          unsubs: new Map(),
        };
        this.shards.push(shard);
        if (newSyms.length > 0) {
          this.startShardConnection(shard);
        }
        continue;
      }

      const shard = this.shards[i];
      const prevSet = new Set(shard.symbols);
      const nextSet = new Set(newSyms);
      const removedOnShard = shard.symbols.filter((s) => !nextSet.has(s));
      const addedOnShard = newSyms.filter((s) => !prevSet.has(s));
      const wasEmpty = shard.symbols.length === 0;
      shard.symbols = [...newSyms];

      if (newSyms.length === 0) {
        if (!wasEmpty) {
          if (shard.openGap) {
            // The whole connection leaves, so its open gap keeps its own reason.
            this.writeGap({
              t: now,
              reason: shard.openGap.reason,
              conn: shard.index,
              symbols: removedOnShard,
              from: shard.openGap.from,
              to: now,
            });
            shard.openGap = null;
          } else {
            this.writeRemovalGap(shard, removedOnShard, now);
          }
          shard.conn?.stop();
          shard.conn = null;
          shard.subscribed.clear();
          shard.pending.clear();
          shard.givenUp.clear();
          shard.unsubs.clear();
          shard.failed.clear();
          shard.everLive = false;
        }
        continue;
      }

      if (wasEmpty) {
        this.startShardConnection(shard);
        continue;
      }

      this.writeRemovalGap(shard, removedOnShard, now);

      for (const sym of removedOnShard) {
        shard.subscribed.delete(sym);
        shard.failed.delete(sym);
        shard.suspects.delete(sym);
      }

      if (shard.conn && shard.conn.connected) {
        if (removedOnShard.length > 0) {
          this.sendUnsubscribeBatches(shard, removedOnShard, now);
        }
        if (addedOnShard.length > 0) {
          this.sendSubscribeBatches(shard, addedOnShard, now);
        }
        if (!isInitial) {
          for (const sym of shard.failed.keys()) {
            if (!this.hasPendingSymbol(shard, sym)) {
              this.sendSubscribe(shard, [sym], now);
            }
          }
        }
        this.maybeCompleteShard(shard, now);
      }
    }
  }

  /**
   * Removed symbols get their own row: from the open gap's start (the row written when the connection is
   * complete again no longer names them), else from the last frame of the connection that carried them.
   */
  private writeRemovalGap(shard: ShardState, removed: string[], now: number): void {
    // Pongs are frames too: what the connection may have lost starts at the last canary frame when that is earlier.
    const canaryAt = this.canaryAt(shard);
    const lastFrame = shard.conn?.connected ? shard.conn.lastFrame : null;
    const from = shard.openGap?.from ?? (lastFrame === null ? null : canaryAt === null ? lastFrame : Math.min(lastFrame, canaryAt));
    if (removed.length === 0 || from === null) return;
    this.writeGap({ t: now, reason: 'symbol-removed', conn: shard.index, symbols: removed, from, to: now });
  }

  private startShardConnection(shard: ShardState): void {
    const conn = new ReconnectingConnection({
      name: `bybit-${shard.index}`,
      url: BYBIT_LINEAR_WS,
      socketFactory: this.deps.socketFactory,
      now: this.now,
      random: this.deps.random,
      log: this.deps.log,
      config: {
        keepaliveEveryMs: PING_EVERY_MS,
        keepaliveMessage: PING_MESSAGE,
        staleAfterMs: STALE_AFTER_MS,
      },
      onOpen: () => this.handleOpen(shard),
      onFrame: (data, recv) => this.handleFrame(shard, data, recv),
      onLost: (info) => this.handleLost(shard, info),
      onGapClosed: () => undefined,
    });
    shard.conn = conn;
    conn.start();
  }

  // --- Connection Handlers -------------------------------------------------

  private handleOpen(shard: ShardState): void {
    shard.subscribed.clear();
    shard.pending.clear();
    shard.givenUp.clear();
    shard.unsubs.clear();
    shard.canary = null;
    shard.answered = false;
    if (shard.symbols.length === 0) return;
    const now = this.now();
    this.sendSubscribeBatches(shard, shard.symbols, now);
    if (this.deps.canary !== false) this.sendCanarySubscribe(shard, now);
  }

  private sendCanarySubscribe(shard: ShardState, now: number): void {
    if (!shard.conn) return;
    const reqId = `k${shard.index}-${++this.canarySeq}`;
    // A new id retires the old one: only the newest request's answer is taken.
    shard.canary = {
      reqId,
      sentAt: now,
      firstSentAt: shard.canary?.firstSentAt ?? now,
      ackedAt: null,
      lastAt: null,
      open: true,
      settledAt: null,
    };
    shard.conn.send(JSON.stringify({ op: 'subscribe', req_id: reqId, args: [CANARY_TOPIC] }));
  }

  /** True while the canary of this connection is acknowledged. */
  private canaryAcked(shard: ShardState): boolean {
    return shard.canary !== null && shard.canary.ackedAt !== null;
  }

  /**
   * How far the canary lets coverage of this shard go, or null when no canary is asked for. An acknowledged
   * canary vouches up to its last frame. One that is not acknowledged (refused, unanswered, or answered late)
   * vouches for nothing past the moment it was first asked for, so pongs alone never move coverage.
   */
  private canaryAt(shard: ShardState): number | null {
    const canary = shard.canary;
    if (canary === null) return null;
    return canary.ackedAt !== null ? (canary.lastAt ?? canary.ackedAt) : canary.firstSentAt;
  }

  private handleFrame(shard: ShardState, data: string, recv: number): void {
    let parsed: unknown = null;
    try {
      parsed = JSON.parse(data);
    } catch {
      // Stored below like any other frame.
    }

    if (isPlainObject(parsed) && parsed.topic === CANARY_TOPIC && shard.canary?.ackedAt != null) {
      // Only a frame of an acknowledged canary: it proves the feed is alive and is not a liquidation.
      shard.canary.lastAt = recv;
      this.sink.write(CANARY_STREAM, recv, { t: recv, conn: shard.index });
      return;
    }

    if (isPlainObject(parsed) && typeof parsed.topic === 'string' && parsed.topic.startsWith(TOPIC_PREFIX)) {
      // A symbol that left this shard (its unsubscribe is on the way, or was refused) is not recorded as covered.
      if (!shard.symbols.includes(parsed.topic.slice(TOPIC_PREFIX.length))) {
        if (++this.strayFrames === 1 || this.strayFrames % 1_000 === 0) {
          this.deps.log('frame-of-removed-symbol', { conn: shard.index, topic: parsed.topic, strayFrames: this.strayFrames });
        }
        return;
      }
    }

    this.framesLastMinute++;
    this.sink.write(DATA_STREAM, recv, { t: recv, conn: shard.index, raw: data });
    if (!isPlainObject(parsed)) return;

    try {
      if (typeof parsed.topic === 'string' && parsed.topic.startsWith(TOPIC_PREFIX) && Array.isArray(parsed.data)) {
        this.liquidationsLastMinute += parsed.data.length;
        for (const entry of parsed.data) {
          if (isPlainObject(entry) && typeof entry.T === 'number' && Number.isFinite(entry.T)) {
            this.lagsLastMinute.push(recv - entry.T);
          }
        }
      }

      if (parsed.op === 'subscribe' && typeof parsed.req_id === 'string') {
        this.handleSubscribeAck(shard, parsed, recv);
      } else if (parsed.op === 'unsubscribe' && typeof parsed.req_id === 'string') {
        this.handleUnsubscribeAck(shard, parsed);
      }
    } catch (err) {
      this.deps.log('frame-handle-error', { conn: shard.index, error: errorMessage(err) });
    }
  }

  private handleSubscribeAck(shard: ShardState, parsed: Record<string, unknown>, recv: number): void {
    const reqId = parsed.req_id as string;
    if (shard.canary?.reqId === reqId) {
      shard.answered = true;
      this.handleCanaryAck(shard, parsed, recv);
      return;
    }
    let pending = shard.pending.get(reqId);
    if (!pending) {
      // A request given up on that Bybit answers after all: the topic is live, so take it like any answer.
      // Asking again retires the old id, so this is always the newest request for its symbol.
      const late = shard.givenUp.get(reqId);
      if (!late || parsed.success !== true) return;
      shard.givenUp.delete(reqId);
      pending = late;
    }
    shard.answered = true;
    shard.pending.delete(reqId);

    const retMsg = typeof parsed.ret_msg === 'string' ? parsed.ret_msg : '';
    // For several symbols "already subscribed" may refer to one of them only, so they are asked one by one.
    const ok = parsed.success === true || (pending.symbols.length === 1 && /already subscribed/i.test(retMsg));
    const shardSet = new Set(shard.symbols);
    const activeSymbols = pending.symbols.filter((s) => shardSet.has(s));

    if (ok) {
      if (activeSymbols.length > 0) {
        for (const sym of activeSymbols) {
          shard.subscribed.add(sym);
          shard.suspects.delete(sym);
          const failedSince = shard.failed.get(sym);
          if (failedSince !== undefined) {
            this.writeGap({
              t: recv,
              reason: 'subscribe-failed',
              conn: shard.index,
              symbols: [sym],
              from: failedSince,
              to: recv,
            });
            shard.failed.delete(sym);
          }
        }
        this.sink.appendLine('universe.jsonl', {
          t: recv,
          event: 'subscribed',
          conn: shard.index,
          symbols: activeSymbols,
        });
      }
    } else {
      this.deps.log('subscribe-rejected', {
        conn: shard.index,
        reqId,
        ret_msg: retMsg,
        symbols: pending.symbols,
      });
      if (pending.symbols.length > 1) {
        for (const sym of activeSymbols) {
          this.sendSubscribe(shard, [sym], recv);
        }
      } else if (activeSymbols.length === 1) {
        this.markFailed(shard, activeSymbols[0], recv, recv);
      }
    }

    this.maybeCompleteShard(shard, recv);
  }

  private handleCanaryAck(shard: ShardState, parsed: Record<string, unknown>, recv: number): void {
    const canary = shard.canary;
    if (canary === null || canary.ackedAt !== null) return;
    const retMsg = typeof parsed.ret_msg === 'string' ? parsed.ret_msg : '';
    canary.open = false;
    if (parsed.success === true || /already subscribed/i.test(retMsg)) {
      // Coverage was held at the first request while the canary was out: an unverified stretch longer than
      // the canary's own silence limit is recorded as lost instead of being vouched for now.
      if (recv - canary.firstSentAt > CANARY_STALE_AFTER_MS && shard.symbols.length > 0) {
        this.writeGap({ t: recv, reason: 'stale', conn: shard.index, symbols: [...shard.symbols], from: canary.firstSentAt, to: recv });
      }
      canary.ackedAt = recv;
      return;
    }
    // Refused: coverage stays where it is (a pong does not move it) and the request is made again later.
    this.deps.log('canary-rejected', { conn: shard.index, ret_msg: retMsg });
    canary.settledAt = recv;
  }

  private handleUnsubscribeAck(shard: ShardState, parsed: Record<string, unknown>): void {
    const reqId = parsed.req_id as string;
    const req = shard.unsubs.get(reqId);
    if (!req) return;
    shard.answered = true;
    shard.unsubs.delete(reqId);
    if (parsed.success === true) return;
    this.deps.log('unsubscribe-rejected', {
      conn: shard.index,
      reqId,
      ret_msg: typeof parsed.ret_msg === 'string' ? parsed.ret_msg : '',
      symbols: req.symbols,
    });
    if (this.retryUnsubscribe(shard, req, this.now())) this.replaceConnectionAfterUnsubscribe(shard);
  }

  /** Bybit keeps a topic this recorder dropped: a new connection subscribes the current list only. */
  private replaceConnectionAfterUnsubscribe(shard: ShardState): void {
    if (!shard.conn) return;
    shard.pendingLostReason = 'subscribe-timeout';
    shard.conn.forceReconnect('stale');
    shard.pendingLostReason = null;
  }

  /** An unsubscribe that was refused or not answered: asked once more, then the connection is replaced. */
  private retryUnsubscribe(shard: ShardState, req: PendingUnsubscribe, now: number): boolean {
    const left = req.symbols.filter((s) => !shard.symbols.includes(s));
    if (left.length === 0) return false;
    if (req.tries === 0) {
      this.sendUnsubscribe(shard, left, 1, now);
      return false;
    }
    this.deps.log('unsubscribe-failed', { conn: shard.index, symbols: left });
    return true;
  }

  /** Records a symbol as not subscribed from its last record (or `since`) to `at`. */
  private markFailed(shard: ShardState, sym: string, since: number, at: number): void {
    const from = shard.failed.get(sym) ?? shard.openGap?.from ?? since;
    shard.failed.set(sym, at);
    this.writeGap({ t: at, reason: 'subscribe-failed', conn: shard.index, symbols: [sym], from, to: at });
  }

  private handleLost(shard: ShardState, info: LostInfo): void {
    const reason: RecorderGapReason = shard.pendingLostReason ?? info.reason;
    shard.pendingLostReason = null;
    // A connection that had any symbol confirmed had coverage to lose, complete or not.
    const hadCoverage = shard.everLive || shard.subscribed.size > 0;
    if (hadCoverage && shard.openGap === null) {
      // Pongs are frames too: what the connection may have lost starts at the last canary frame when that is earlier.
      const canaryAt = this.canaryAt(shard);
      shard.openGap = { reason, from: canaryAt === null ? info.lastFrameAt : Math.min(info.lastFrameAt, canaryAt) };
    }
    shard.subscribed.clear();
    shard.pending.clear();
    shard.givenUp.clear();
    shard.unsubs.clear();
    shard.canary = null;
    shard.answered = false;
  }

  // --- Subscribe / Unsubscribe Helpers -------------------------------------

  private sendSubscribeBatches(shard: ShardState, symbols: readonly string[], now: number): void {
    for (const batch of chunkArray(symbols.filter((s) => !shard.suspects.has(s)), SUBSCRIBE_BATCH)) {
      this.sendSubscribe(shard, batch, now);
    }
    for (const sym of symbols) if (shard.suspects.has(sym)) this.sendSubscribe(shard, [sym], now);
  }

  private sendSubscribe(shard: ShardState, symbols: readonly string[], now: number): void {
    if (!shard.conn || symbols.length === 0) return;
    const reqId = `s${shard.index}-${++this.reqSeq}`;
    // The new id retires any earlier request given up on for these symbols: only the newest one is answered,
    // so a late success of an old id cannot undo what a newer request is waiting for.
    for (const [oldId, old] of shard.givenUp) {
      if (old.symbols.some((sym) => symbols.includes(sym))) shard.givenUp.delete(oldId);
    }
    shard.pending.set(reqId, { reqId, symbols: [...symbols], sentAt: now });
    shard.conn.send(
      JSON.stringify({
        op: 'subscribe',
        req_id: reqId,
        args: symbols.map((s) => `${TOPIC_PREFIX}${s}`),
      })
    );
  }

  private sendUnsubscribeBatches(shard: ShardState, symbols: readonly string[], now: number): void {
    for (const batch of chunkArray(symbols, SUBSCRIBE_BATCH)) this.sendUnsubscribe(shard, batch, 0, now);
  }

  private sendUnsubscribe(shard: ShardState, symbols: readonly string[], tries: number, now: number): void {
    if (!shard.conn || symbols.length === 0) return;
    const reqId = `u${shard.index}-${++this.reqSeq}`;
    shard.unsubs.set(reqId, { reqId, symbols: [...symbols], sentAt: now, tries });
    shard.conn.send(
      JSON.stringify({
        op: 'unsubscribe',
        req_id: reqId,
        args: symbols.map((s) => `${TOPIC_PREFIX}${s}`),
      })
    );
  }

  private hasPendingSymbol(shard: ShardState, symbol: string): boolean {
    for (const req of shard.pending.values()) {
      if (req.symbols.includes(symbol)) return true;
    }
    return false;
  }

  private isShardComplete(shard: ShardState): boolean {
    if (shard.symbols.length === 0 || !shard.conn || !shard.conn.connected) return false;
    if (shard.pending.size > 0) return false;
    return shard.symbols.every((s) => shard.subscribed.has(s) || shard.failed.has(s));
  }

  private maybeCompleteShard(shard: ShardState, now: number): void {
    if (!this.isShardComplete(shard)) return;
    shard.everLive = true;
    if (shard.openGap) {
      this.writeGap({
        t: now,
        reason: shard.openGap.reason,
        conn: shard.index,
        symbols: [...shard.symbols],
        from: shard.openGap.from,
        to: now,
      });
      shard.openGap = null;
    }
    if (!this.everAllComplete) {
      const nonEmpty = this.shards.filter((s) => s.symbols.length > 0);
      if (nonEmpty.length > 0 && nonEmpty.every((s) => this.isShardComplete(s))) {
        this.everAllComplete = true;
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
  }

  // --- Tick, Heartbeat, and Gaps -------------------------------------------

  private tick(): void {
    if (this.stopping) return;
    const now = this.now();
    this.noteClockStep(now);

    this.lastCoveredUntil = this.computeCoveredUntil();
    this.sink.tick(now);

    for (const shard of this.shards) {
      if (shard.symbols.length === 0 || !shard.conn || !shard.conn.connected) continue;
      const canary = shard.canary;
      if (canary !== null && canary.ackedAt === null) {
        if (canary.open && now - canary.sentAt >= ACK_TIMEOUT_MS) {
          // Coverage stays held at the first request: a pong never stands in for a canary.
          this.deps.log('canary-unanswered', { conn: shard.index });
          canary.open = false;
          canary.settledAt = now;
        } else if (!canary.open && canary.settledAt !== null && now - canary.settledAt >= CANARY_RETRY_MS) {
          this.sendCanarySubscribe(shard, now);
        }
      }
      const canaryAt = this.canaryAcked(shard) ? this.canaryAt(shard) : null;
      if (canaryAt !== null && now - canaryAt > CANARY_STALE_AFTER_MS) {
        // The socket answers pings but the feed is silent: the span is open from the last canary frame.
        this.deps.log('canary-silent', { conn: shard.index, lastCanaryAt: canaryAt });
        shard.pendingLostReason = 'stale';
        shard.conn.forceReconnect('stale');
        shard.pendingLostReason = null;
        continue;
      }
      let unsubscribeFailed = false;
      for (const req of [...shard.unsubs.values()]) {
        if (now - req.sentAt < ACK_TIMEOUT_MS) continue;
        shard.unsubs.delete(req.reqId);
        this.deps.log('unsubscribe-unanswered', { conn: shard.index, reqId: req.reqId, symbols: req.symbols });
        if (this.retryUnsubscribe(shard, req, now)) unsubscribeFailed = true;
      }
      if (unsubscribeFailed) {
        this.replaceConnectionAfterUnsubscribe(shard);
        continue;
      }
      let reconnect: PendingSubscribe | null = null;
      let gaveUp = false;
      for (const req of [...shard.pending.values()]) {
        if (now - req.sentAt < ACK_TIMEOUT_MS) continue;
        const [first] = req.symbols;
        // Asked alone for the second time while the connection answers for others: the symbol is the fault.
        if (req.symbols.length === 1 && shard.suspects.has(first) && (shard.subscribed.size > 0 || shard.answered)) {
          shard.pending.delete(req.reqId);
          shard.givenUp.set(req.reqId, req);
          this.deps.log('subscribe-unanswered', { conn: shard.index, symbol: first });
          this.markFailed(shard, first, req.sentAt, now);
          gaveUp = true;
          continue;
        }
        for (const sym of req.symbols) shard.suspects.add(sym);
        reconnect ??= req;
      }
      if (reconnect) {
        this.deps.log('subscribe-timeout', {
          conn: shard.index,
          reqId: reconnect.reqId,
          symbols: reconnect.symbols,
        });
        shard.pendingLostReason = 'subscribe-timeout';
        shard.conn.forceReconnect('stale');
        shard.pendingLostReason = null;
        continue;
      }
      for (const [sym, failedSince] of shard.failed) {
        if (now - failedSince >= FAILED_RETRY_MS && !this.hasPendingSymbol(shard, sym)) this.sendSubscribe(shard, [sym], now);
      }
      if (gaveUp) this.maybeCompleteShard(shard, now);
    }
  }

  /**
   * A stepped wall clock stamps frames in the wrong place and delays the silence timers, so the span
   * between the two readings, and a silence limit before it, is recorded as lost.
   */
  private noteClockStep(now: number): void {
    const mono = this.monotonic();
    const last = this.lastTick;
    this.lastTick = { wall: now, mono };
    if (last === null) return;
    const step = now - last.wall - (mono - last.mono);
    if (Math.abs(step) <= CLOCK_STEP_MS) return;
    this.deps.log('clock-step', { stepMs: Math.round(step) });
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
    if (!this.everAllComplete) {
      result = this.carriedFrom;
    } else {
      const nonEmpty = this.shards.filter((s) => s.symbols.length > 0);
      if (nonEmpty.length === 0) {
        result = this.lastCoveredUntil;
      } else {
        let min: number | null = null;
        for (const shard of nonEmpty) {
          let value: number | null;
          // Nothing past the last canary frame: pongs keep a silent feed's connection looking alive.
          const canaryAt = this.canaryAt(shard);
          if (shard.openGap) {
            value = shard.openGap.from;
          } else if (!shard.everLive) {
            // A shard that has not completed yet holds only the symbols it has acknowledged, and each has its
            // own `subscribed` line, so it bounds coverage only while it carries one. Holding the last value
            // instead froze every other shard until this one completed (a loss of an acknowledged symbol
            // opens a gap, which the first branch counts).
            value = shard.conn?.connected && shard.subscribed.size > 0 ? shard.conn.lastFrame : null;
          } else {
            value = shard.conn ? shard.conn.lastFrame : this.lastCoveredUntil;
          }
          if (value !== null && canaryAt !== null && !shard.openGap) value = Math.min(value, canaryAt);
          if (value !== null) {
            min = min === null ? value : Math.min(min, value);
          }
        }
        result = min;
      }
    }

    // Nothing past a span that no line accounts for yet: an open gap, rows the sink is losing, or a line that
    // could not be written. This also holds when nothing else is known yet, so that after a crash the next
    // start begins no later than that span.
    const limits = [
      ...this.shards.filter((s) => s.symbols.length > 0).map((s) => s.openGap?.from ?? null),
      this.sink.unsettledSince(),
      this.unrecordedFrom,
    ];
    for (const limit of limits) {
      if (limit !== null) result = result === null ? limit : Math.min(result, limit);
    }
    return result;
  }

  private buildHeartbeat(stopped: boolean, coveredUntil: number | null): BybitHeartbeat {
    const nonEmpty = this.shards.filter((s) => s.symbols.length > 0);
    let shardsConnected = 0;
    let shardsLive = 0;
    let canaryShards = 0;
    let subscribed = 0;
    const failedSet = new Set<string>();

    for (const shard of nonEmpty) {
      if (shard.conn?.connected) shardsConnected++;
      if (this.isShardComplete(shard)) shardsLive++;
      if (this.canaryAcked(shard)) canaryShards++;
      subscribed += shard.subscribed.size;
      for (const sym of shard.failed.keys()) {
        failedSet.add(sym);
      }
    }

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
      t: this.now(),
      rev: this.rev,
      startedAt: this.startedAt,
      coveredUntil,
      universeAt: this.universeAt,
      symbols: [...(this.symbols.length > 0 ? this.symbols : this.carriedSymbols)],
      shards: nonEmpty.length,
      shardsConnected,
      shardsLive,
      canaryShards,
      subscribed,
      failed: Array.from(failedSet).sort(),
      framesLastMinute: this.framesLastMinute,
      liquidationsLastMinute: this.liquidationsLastMinute,
      lagMsP50,
      lagMsP99,
      lagMsMax,
      rowsRefused: this.sink.refused,
      linesRefused: this.sink.linesRefused,
      heartbeatsRefused: this.sink.heartbeatsRefused,
      linesWaiting: countWaitingOnce(this.lostGaps, this.retryingGaps),
      partsWaiting: countWaitingOnce(this.lostParts, this.retryingParts),
      diskFloor: this.sink.diskFloorActive,
      freeGb: this.sink.freeGb,
      stopped,
    };
  }

  /** A line queued before this heartbeat may turn out to be lost, so the limit is applied again when it is written. */
  private queueHeartbeat(beat: BybitHeartbeat): void {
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
    if (++this.heartbeatFailures < HEARTBEAT_STUCK_AFTER || this.stopping) return;
    this.deps.log('heartbeat-stuck', { failures: this.heartbeatFailures });
    this.raiseFatal('heartbeat-stuck');
  }

  private raiseFatal(reason: string): void {
    if (this.fatalRaised) return;
    this.fatalRaised = true;
    this.deps.onFatal?.(reason);
  }

  private emitHeartbeat(): void {
    const beat = this.buildHeartbeat(false, this.computeCoveredUntil());
    // The heartbeat goes first: a backlog of retried lines that fills the queue must not drop it (a recorder that
    // cannot write its heartbeat asks to be stopped). Lines that are tried again still limit what it vouches for,
    // because its coverage is limited again when its turn in the queue comes (see queueHeartbeat).
    this.queueHeartbeat(beat);
    this.retryLostLines();
    const { symbols, ...rest } = beat;
    this.deps.log('heartbeat', { ...rest, symbolCount: symbols.length });
    this.framesLastMinute = 0;
    this.liquidationsLastMinute = 0;
    this.lagsLastMinute = [];
  }

  /** The start of the earliest span that no line on disk accounts for. Never vouch past it. */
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
    // A gap line means the same wherever it lands, and so does a parts.jsonl line (one line per part, in no
    // order that matters): both are tried again. universe.jsonl is read in order, so a late line there could
    // claim a subscription that was already over: it limits the coverage and is not retried.
    if (fileName === 'gaps.jsonl') {
      this.lostGaps.push(row);
    } else if (fileName === 'parts.jsonl') {
      this.lostParts.push(row);
      if (!this.unledgeredLogged.has(row)) {
        this.unledgeredLogged.add(row);
        // The part is on disk but not in the ledger: the checker cannot tell if it is later lost.
        this.deps.log('part-unledgered', { part: (row as { file?: unknown }).file ?? null });
      }
    } else {
      const at = this.lineStart(row);
      this.universeLostFrom = this.universeLostFrom === null ? at : Math.min(this.universeLostFrom, at);
    }
    // A line that cannot be written is tried again every minute: the log shows the first twenty and then every thousandth.
    if (++this.lineLostLogged <= 20 || this.lineLostLogged % 1_000 === 0) {
      this.deps.log('line-lost', { file: fileName, lost: this.lineLostLogged, unrecordedFrom: this.unrecordedFrom });
    }
  }

  /** Tries every line that waits again: gap lines and parts lines. */
  private retryLostLines(): void {
    this.retryLostGaps();
    this.retryLostParts();
  }

  private retryLostGaps(): void {
    const rows = this.lostGaps.splice(0);
    if (rows.length === 0) return;
    // Loops and a set, not a spread and `includes`: a gap file that stays unwritable for weeks piles up
    // hundreds of thousands of rows, more than a spread can take and too many for a linear search per row.
    beginRetry(this.retryingGaps, this.retryingGapWrites, rows);
    for (const row of rows) this.sink.appendLine('gaps.jsonl', row);
    // Registered before any later file task, so a heartbeat queued next already sees the outcome. A drain that
    // takes longer than a minute can overlap the next batch: a row leaves the list only when no write is left.
    void this.sink.drain().then(() => {
      this.retryingGaps = endRetry(this.retryingGaps, this.retryingGapWrites, rows);
    });
  }

  private retryLostParts(): void {
    const rows = this.lostParts.splice(0);
    if (rows.length === 0) return;
    beginRetry(this.retryingParts, this.retryingPartWrites, rows);
    for (const row of rows) this.sink.appendLine('parts.jsonl', row);
    void this.sink.drain().then(() => {
      this.retryingParts = endRetry(this.retryingParts, this.retryingPartWrites, rows);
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
    const row: RecorderGap = {
      t: gap.t,
      reason: gap.reason,
      conn: gap.conn,
      symbols: gap.symbols,
      // A clock that stepped back can put the end before the start: the span between them is what is lost.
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

export function parseArgs(argv: string[]): { out: string; refreshHours: number; minFreeGb: number } {
  let out: string | undefined;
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

  return { out, refreshHours, minFreeGb };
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
      console.log(JSON.stringify({ ts: new Date(now()).toISOString(), event, ...fields }));
    });
  const logError = overrides.logError ?? ((line: string) => console.error(line));
  const exit = overrides.exit ?? ((code: number) => process.exit(code));
  const signals = overrides.signals ?? process;
  const fatalDeadlineMs = overrides.fatalDeadlineMs ?? FATAL_DEADLINE_MS;

  const rev = process.env.RECORDER_REV?.trim() || null;

  // Set below, once the process can finish with a code.
  let onFatal: (reason: string) => void = () => undefined;
  const recorder = new BybitLiquidationRecorder({
    onFatal: (reason) => onFatal(reason),
    dir: path.join(path.resolve(args.out), RECORDER_DIR),
    socketFactory,
    fetchFn: overrides.fetchFn ?? ((url, init) => fetch(url, init)),
    log,
    now,
    monotonic: () => performance.now(),
    refreshEveryMs: args.refreshHours * 3_600_000,
    minFreeBytes: args.minFreeGb * 1024 ** 3,
    rev,
  });

  return new Promise<number>((resolve) => {
    let settled = false;
    let signalled = false;
    let deadline: ReturnType<typeof setTimeout> | null = null;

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
          logError(JSON.stringify({ ts: new Date(now()).toISOString(), event: 'stop-error', error: errorMessage(err) }));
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
      log('start-error', { error: errorMessage(err) });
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
      console.error(JSON.stringify({ event: 'fatal', error: errorMessage(err) }));
      process.exit(1);
    });
}
