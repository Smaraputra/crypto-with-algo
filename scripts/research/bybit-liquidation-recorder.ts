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
 * - Instrument stream (`bybit-instruments-HH.jsonl.gz`): one `PageRecord` per REST page fetched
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
 * - A symbol leaves the list only when two refreshes in a row lack it (the second
 *   follows within five minutes), so one short answer unsubscribes nothing.
 * - A wall clock that steps by more than a second writes a `clock-step` gap over
 *   the step and the 50 s before it.
 *
 * KNOWN LIMIT:
 * If Bybit stopped pushing a topic while still answering pings, nothing here
 * would notice, because pong frames keep the socket alive and `lastFrame` fresh.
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
import { HourlyGzipSink, type SinkDeps, type SinkGap, type SinkGapReason, type SinkLogFn } from './stream-sink';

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
/** A refused symbol is asked for again after this long, because what it misses cannot be rebuilt. */
export const FAILED_RETRY_MS = 5 * 60_000;

export type RecorderGapReason =
  | 'process-start'
  | 'disconnect'
  | 'connect-failed'
  | 'stale'
  | 'subscribe-timeout'
  | 'subscribe-failed'
  /** Symbols that left the list: whatever they pushed after the connection's last frame is not held. */
  | 'symbol-removed'
  /** The host clock stepped: stamps and silence timers around the step cannot be trusted. */
  | 'clock-step'
  | SinkGapReason;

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
  subscribed: number;
  failed: string[];
  framesLastMinute: number;
  liquidationsLastMinute: number;
  lagMsP50: number | null;
  lagMsP99: number | null;
  lagMsMax: number | null;
  rowsRefused: number;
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
  rev?: string | null;
}

interface PendingSubscribe {
  reqId: string;
  symbols: string[];
  sentAt: number;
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
  /** Symbols the last list dropped, kept until the next list drops them too. */
  private pendingRemovals = new Set<string>();
  private lastTick: { wall: number; mono: number } | null = null;
  private recovery: Promise<string[]> | null = null;

  private reqSeq = 0;
  private framesLastMinute = 0;
  private liquidationsLastMinute = 0;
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
      ...(deps.minFreeBytes !== undefined ? { config: { minFreeBytes: deps.minFreeBytes } } : {}),
      ...(deps.statfs !== undefined ? { statfs: deps.statfs } : {}),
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

    this.recovery = this.sink.recoverStale();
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
          this.applyUniverse(result.symbols, result.rejected, true);
          const listed = new Set(result.symbols);
          const shrank = prevSymbols.some((s) => !listed.has(s));
          this.scheduleRefresh(shrank ? this.confirmDelayMs() : this.refreshEveryMs);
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
    this.retryLostGaps();
    if (this.resumeLoaded) this.queueHeartbeat(this.buildHeartbeat(true, this.finalCoveredUntil));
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
          this.sendUnsubscribeBatches(shard, removedOnShard);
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
    const from = shard.openGap?.from ?? (shard.conn?.connected ? shard.conn.lastFrame : null);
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
    if (shard.symbols.length === 0) return;
    this.sendSubscribeBatches(shard, shard.symbols, this.now());
  }

  private handleFrame(shard: ShardState, data: string, recv: number): void {
    this.framesLastMinute++;
    this.sink.write(DATA_STREAM, recv, { t: recv, conn: shard.index, raw: data });

    let parsed: unknown;
    try {
      parsed = JSON.parse(data);
    } catch {
      return;
    }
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
      }
    } catch (err) {
      this.deps.log('frame-handle-error', { conn: shard.index, error: errorMessage(err) });
    }
  }

  private handleSubscribeAck(shard: ShardState, parsed: Record<string, unknown>, recv: number): void {
    const reqId = parsed.req_id as string;
    const pending = shard.pending.get(reqId);
    if (!pending) return;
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
      shard.openGap = { reason, from: info.lastFrameAt };
    }
    shard.subscribed.clear();
    shard.pending.clear();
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
    shard.pending.set(reqId, { reqId, symbols: [...symbols], sentAt: now });
    shard.conn.send(
      JSON.stringify({
        op: 'subscribe',
        req_id: reqId,
        args: symbols.map((s) => `${TOPIC_PREFIX}${s}`),
      })
    );
  }

  private sendUnsubscribeBatches(shard: ShardState, symbols: readonly string[]): void {
    if (!shard.conn) return;
    for (const batch of chunkArray(symbols, SUBSCRIBE_BATCH)) {
      const reqId = `u${shard.index}-${++this.reqSeq}`;
      shard.conn.send(
        JSON.stringify({
          op: 'unsubscribe',
          req_id: reqId,
          args: batch.map((s) => `${TOPIC_PREFIX}${s}`),
        })
      );
    }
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
      let reconnect: PendingSubscribe | null = null;
      let gaveUp = false;
      for (const req of [...shard.pending.values()]) {
        if (now - req.sentAt < ACK_TIMEOUT_MS) continue;
        const [first] = req.symbols;
        // Asked alone for the second time while the connection answers for others: the symbol is the fault.
        if (req.symbols.length === 1 && shard.suspects.has(first) && shard.subscribed.size > 0) {
          shard.pending.delete(req.reqId);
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
          if (shard.openGap) {
            value = shard.openGap.from;
          } else if (!shard.everLive) {
            value = this.lastCoveredUntil;
          } else {
            value = shard.conn ? shard.conn.lastFrame : this.lastCoveredUntil;
          }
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
    let subscribed = 0;
    const failedSet = new Set<string>();

    for (const shard of nonEmpty) {
      if (shard.conn?.connected) shardsConnected++;
      if (this.isShardComplete(shard)) shardsLive++;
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
      subscribed,
      failed: Array.from(failedSet).sort(),
      framesLastMinute: this.framesLastMinute,
      liquidationsLastMinute: this.liquidationsLastMinute,
      lagMsP50,
      lagMsP99,
      lagMsMax,
      rowsRefused: this.sink.refused,
      diskFloor: this.sink.diskFloorActive,
      freeGb: this.sink.freeGb,
      stopped,
    };
  }

  /** A line queued before this heartbeat may turn out to be lost, so the limit is applied again when it is written. */
  private queueHeartbeat(beat: BybitHeartbeat): void {
    this.sink.writeHeartbeat(() => {
      if (this.unrecordedFrom === null || beat.coveredUntil === null) return beat;
      return { ...beat, coveredUntil: Math.min(beat.coveredUntil, this.unrecordedFrom) };
    });
  }

  private emitHeartbeat(): void {
    // Queued before the heartbeat, so one that fails again limits it.
    this.retryLostGaps();
    const beat = this.buildHeartbeat(false, this.computeCoveredUntil());
    this.queueHeartbeat(beat);
    const { symbols, ...rest } = beat;
    this.deps.log('heartbeat', { ...rest, symbolCount: symbols.length });
    this.framesLastMinute = 0;
    this.liquidationsLastMinute = 0;
    this.lagsLastMinute = [];
  }

  /** The start of the earliest span that no line on disk accounts for. Never vouch past it. */
  private get unrecordedFrom(): number | null {
    const starts = [...this.lostGaps, ...this.retryingGaps].map((row) => this.lineStart(row));
    if (this.universeLostFrom !== null) starts.push(this.universeLostFrom);
    return starts.length > 0 ? Math.min(...starts) : null;
  }

  private lineStart(row: object): number {
    const { from, t } = row as { from?: unknown; t?: unknown };
    return typeof from === 'number' ? from : typeof t === 'number' ? t : this.now();
  }

  private handleLineError(fileName: string, row: object): void {
    // A gap line means the same wherever it lands. universe.jsonl is read in order, so a late line
    // there could claim a subscription that was already over.
    if (fileName === 'gaps.jsonl') {
      this.lostGaps.push(row);
    } else {
      const at = this.lineStart(row);
      this.universeLostFrom = this.universeLostFrom === null ? at : Math.min(this.universeLostFrom, at);
    }
    this.deps.log('line-lost', { file: fileName, unrecordedFrom: this.unrecordedFrom });
  }

  private retryLostGaps(): void {
    const rows = this.lostGaps.splice(0);
    if (rows.length === 0) return;
    this.retryingGaps.push(...rows);
    for (const row of rows) this.sink.appendLine('gaps.jsonl', row);
    // Registered before any later file task, so a heartbeat queued next already sees the outcome.
    void this.sink.drain().then(() => {
      this.retryingGaps = this.retryingGaps.filter((row) => !rows.includes(row));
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

export async function main(argv: string[] = process.argv.slice(2)): Promise<number> {
  const args = parseArgs(argv);
  const Ctor = (globalThis as { WebSocket?: TapeWebSocketConstructor }).WebSocket;
  if (!Ctor) {
    throw new Error('No global WebSocket: the recorder needs Node 22 or later');
  }
  if (typeof globalThis.fetch !== 'function') {
    throw new Error('No global fetch');
  }

  const now = () => Date.now();
  const log: SinkLogFn = (event, fields) => {
    console.log(JSON.stringify({ ts: new Date(now()).toISOString(), event, ...fields }));
  };

  const rev = process.env.RECORDER_REV?.trim() || null;

  const recorder = new BybitLiquidationRecorder({
    dir: path.join(path.resolve(args.out), RECORDER_DIR),
    socketFactory: tapeSocketFactory(Ctor),
    fetchFn: (url, init) => fetch(url, init),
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

    const finish = (code: number) => {
      if (settled) return;
      settled = true;
      process.off('SIGTERM', onSignal);
      process.off('SIGINT', onSignal);
      resolve(code);
    };

    const onSignal = (signal: NodeJS.Signals) => {
      if (signalled) {
        console.error(JSON.stringify({ ts: new Date(now()).toISOString(), event: 'forced-exit', signal }));
        process.exit(1);
      }
      signalled = true;
      recorder.stop(signal).then(
        () => finish(0),
        (err) => {
          console.error(
            JSON.stringify({ ts: new Date(now()).toISOString(), event: 'stop-error', error: errorMessage(err) })
          );
          finish(1);
        }
      );
    };

    process.on('SIGTERM', onSignal);
    process.on('SIGINT', onSignal);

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
