import { intervalToMs } from '@/lib/intervals';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import {
  type BookView,
  markOf,
  type MarkQuote,
  riskStateOf,
  rollDay,
  utcDayKey,
  viewBook,
} from './engine-account';
import {
  executeEntry,
  executeExit,
  executeLiquidation,
  type ExecDeps,
  type ExecStore,
} from './execution';
import { settleBrokerEvents, type FollowUp, type PendingEntry, type PendingExit } from './engine-orders';
import type { EnterIntent } from './intents';
import { placeLimitEntry, placeLimitExit } from './execution-limit';
import { infoExits, stopExits, targetExits, type InfoDetail } from './rules-managed';
import { assertTrailPlan, initialTrail, trailStops, type TrailPlan, type TrailWatch } from './trail';
import type { StopUnitsResult } from './stop-units';
import { accrueFunding, type FundingRow, type FundingStore } from './funding';
import { liquidationPrice, validateMarginConfig, type MarginConfig } from './margin';
import type { BrokerEvent, PaperBroker } from './paper-broker';
import type { PerpScoreOutcome } from './perp-score';
import { buildOperatorFlatten, dailyLossStopHit, type RiskCaps, type RiskOrder, type RiskState } from './risk';
import {
  PROTECTIVE_STOP_REASON,
  TAKE_PROFIT_REASON,
  TRAILING_STOP_REASON,
  REENTRY_REASON_SUFFIX,
  TIME_STOP_REASON,
  controlEntries,
  controlExits,
  type EntryDecision,
  type RuleOpenPosition,
  type RuleScore,
} from './rules';
import {
  MAX_MANAGED_REST_MS,
  TAIL_READING_KINDS,
  tailEntries,
  type BookRuleConfig,
  type ManagedPlan,
  type TailDetail,
  type TailRuleConfig,
  type TailRuleReading,
} from './rules-tail';
import { readingOf } from './reading-kinds';
import type { ArrivalAnswer } from './arrival-tape';
import { directionExits, flipEntries, type DirectionDetail, type FlipRuleConfig, type FlipRuleReading } from './rules-flip';
import { trendOfComponents } from './trend-readings';
import { READING_KINDS, TRADER_BOOKS } from './types';
import type {
  OrderStatus,
  PositionStatus,
  ReadingKind,
  TraderAccountRecord,
  TraderBook,
  TraderEngineState,
  TraderExitPlan,
  TraderOrderRecord,
  TraderPositionRecord,
  TraderReadingRecord,
  TraderScoreRecord,
  TraderStatePatch,
} from './types';

/** A stored reading and a newly computed one for the same bar may differ by this much before it is reported. */
export const READING_TOLERANCE = 1e-6;

/** Another engine holds the lease. Thrown by start() before anything is written. */
export class EngineLeaseHeldError extends Error {}
/** This engine no longer holds the lease. Thrown by tick(), and by start() when its first heartbeat is refused. */
export class EngineLeaseLostError extends Error {}

export interface EngineBookConfig {
  book: TraderBook;
  /** Paper balance of the book at its first start, in USDT. */
  startBalance: number;
  caps: RiskCaps;
  margin: MarginConfig;
  /** The rule trading this book: a threshold rule or a tail rule. Null for a book no rule trades. */
  rule: BookRuleConfig | null;
}

export interface EngineConfig {
  engineVersion: number;
  symbols: readonly string[];
  books: readonly EngineBookConfig[];
  /** The bar length the rules run on, for example '4h'. */
  interval: string;
  /** Wait this long after a bar close before scoring it. */
  evaluateDelayMs: number;
  /** A quote older than this is no mark. */
  maxMarkAgeMs: number;
  fundingEveryMs: number;
  heartbeatEveryMs: number;
  leaseStaleMs: number;
  /** Closed positions stay in the funding pass this long after their exit. */
  lateFundingWindowMs: number;
  /** False: no reading is appended to the readings history (its index could not be built). Default true. */
  appendReadings?: boolean;
  /** The day fields of an account are written at most this often, except on a new day. */
  accountPersistEveryMs: number;
  /** Stop asking for the production score of a bar this long after its close. */
  spotScoreWindowMs: number;
}

export interface EngineStore extends ExecStore, FundingStore {
  /** Engine version 8: a trailing book stores its moved stop and its trail on the open position. */
  updateOpenPosition(positionId: string, patch: { funding?: number; exitPlan?: TraderExitPlan }): Promise<boolean>;
  getEngineState(): Promise<TraderEngineState>;
  patchEngineState(patch: TraderStatePatch): Promise<TraderEngineState>;
  acquireEngineLease(args: { owner: string; now: number; staleMs: number }): Promise<boolean>;
  renewEngineLease(args: { owner: string; now: number; engineVersion: number }): Promise<boolean>;
  releaseEngineLease(args: { owner: string; heartbeatAt: number | null }): Promise<boolean>;
  listPositions(q: { book: TraderBook; status: PositionStatus; limit?: number }): Promise<TraderPositionRecord[]>;
  /** The distinct books holding an open position, as stored (also books this image does not know). */
  listOpenPositionBooks(): Promise<string[]>;
  listClosedPositions(q: { book: TraderBook; fromMs: number; toMs: number }): Promise<TraderPositionRecord[]>;
  listOrders(q: { status: OrderStatus; limit?: number }): Promise<TraderOrderRecord[]>;
  initAccount(rec: TraderAccountRecord): Promise<TraderAccountRecord>;
  patchAccountDay(
    book: TraderBook,
    patch: { dayKey: string; equityAtDayStart: number; dayLowEquity: number; updatedAt: number }
  ): Promise<boolean>;
  sumRealised(book: TraderBook): Promise<{ realisedPnl: number; closed: number }>;
  insertScore(rec: TraderScoreRecord): Promise<boolean>;
  getScore(key: { symbol: string; interval: string; barT: number; engineVersion: number }): Promise<TraderScoreRecord | null>;
  setScoreSpot(key: { symbol: string; interval: string; barT: number; engineVersion: number }, spotScore: number): Promise<boolean>;
  /** Writes one reading. False when a reading of that bar exists (it is never overwritten). */
  insertReading(rec: TraderReadingRecord): Promise<boolean>;
  getReading(key: {
    symbol: string;
    interval: string;
    kind: ReadingKind;
    scorerVersion: number;
    barT: number;
  }): Promise<TraderReadingRecord | null>;
  /** Every stored reading with fromBarT <= barT <= toBarT, oldest first, with no row cap. */
  listReadingWindow(q: {
    symbol: string;
    interval: string;
    kind: ReadingKind;
    scorerVersion: number;
    fromBarT: number;
    toBarT: number;
  }): Promise<Array<{ barT: number; value: number }>>;
}

export interface EngineDeps {
  store: EngineStore;
  broker: PaperBroker;
  /** The latest top of the perpetual's book for a symbol, stamped with the engine's own receipt time, or null. */
  quote: (symbol: string) => MarkQuote | null;
  scoreBars: (args: { symbols: readonly string[]; barT: number; now: number }) => Promise<PerpScoreOutcome[]>;
  spotScores: (args: { symbols: readonly string[]; barT: number }) => Promise<Map<string, number>>;
  /**
   * The protective stop distance of every coin for a closed bar (engine version 3). Required when a
   * book's managed plan has a stop. Fetched in the background scoring pass, never inside a tick.
   */
  stopUnits?: (args: { symbols: readonly string[]; barT: number; now: number }) => Promise<StopUnitsResult>;
  fetchFunding: (symbol: string, startTime: number, endTime: number) => Promise<FundingRow[]>;
  /** The futures venue's filters by symbol. */
  filters: () => ReadonlyMap<string, ParsedVenueFilter>;
  newId: () => string;
  instanceId: string;
  sleep: (ms: number) => Promise<void>;
  log: (event: string, data: Record<string, unknown>) => void;
  /**
   * The send clock (engine version 7): the time at the moment an order goes out, which in a tick that
   * runs for seconds is later than the `now` the tick started with. An order is stamped and priced
   * with it. Absent: every order carries the tick's `now`, as before version 7 (the tests' clock).
   */
  clock?: () => number;
  /**
   * The feed's own receipts (engine version 7): the first quote the venue sent for a symbol at or
   * after liveAt, handled no later than upTo. A limit order's arrival is judged on it. Absent, or
   * with no receipt to give: the arrival is judged on the next tick's quote, as before version 7.
   */
  arrivals?: { arrivalQuote(symbol: string, liveAt: number, upTo: number): ArrivalAnswer };
}

export interface TickReport {
  now: number;
  killed: boolean;
  paused: boolean;
  /** Books with an equity number this tick. */
  marked: TraderBook[];
  /** Books with at least one open position that had no usable mark. */
  unmarked: TraderBook[];
  liquidations: number;
  exits: number;
  flattened: number;
  entries: number;
  /** Open time of the bar whose scoring was started in this tick, or null. */
  scoringStarted: number | null;
  /** Open time of the bar whose entries were placed in this tick, or null. */
  evaluated: number | null;
  fundingStarted: boolean;
}

interface WaitingSpotBar {
  barT: number;
  symbols: string[];
  until: number;
  lastQueriedAt: number;
  setSymbols: Set<string>;
}

/** Wait this long between two scoring attempts, so a failing venue is not asked every tick. */
const SCORING_RETRY_MS = 30_000;

/** Ten minutes, far above the normal duration of a funding pass. */
const FUNDING_STUCK_AFTER_MS = 600_000;

/** The stray-book read at the end of a flatten gives up after this long, far below the 180 s lease. */
const STRAY_CHECK_TIMEOUT_MS = 5_000;

/**
 * A send clock reading more than this far after the tick's time is a wrong clock and is ignored. A
 * tick that decides a closed bar runs 2 to 3 seconds, so a reading 15 seconds ahead is not a slow tick.
 */
export const SEND_CLOCK_MAX_AHEAD_MS = 15_000;

export class TraderEngine {
  private readonly config: EngineConfig;
  private readonly deps: EngineDeps;
  /** Engine version 9: the rule ids of the books whose managed plan has a take-profit. Undefined when none has. */
  private readonly targetRuleIds: ReadonlySet<string> | undefined;
  private started = false;
  private leaseHeld = false;
  private leaseLost = false;
  private attemptedHeartbeatAt: number | null = null;
  private startPromise: Promise<void> | null = null;
  private readonly accounts = new Map<TraderBook, TraderAccountRecord>();
  private readonly lastQuoteT = new Map<string, number>();
  private readonly lastAccountPersistAt = new Map<TraderBook, number>();
  private readonly lastUnmarkedLog = new Map<TraderBook, number>();
  private readonly lastExitSkipLog = new Map<string, number>();
  private lastHeartbeatAt: number | null = null;
  private lastFundingStartedAt: number | null = null;
  private lastFundingStuckLogAt = -Infinity;
  private fundingInFlight = false;
  private fundingPromise: Promise<void> | null = null;
  private inFlightScoringBarT: number | null = null;
  private scoringPromise: Promise<void> | null = null;
  private pendingScoringResult: { barT: number; outcomes: PerpScoreOutcome[]; units: StopUnitsResult | null } | null = null;
  /**
   * Entries of managed books waiting for the position of their coin to close: the coin signalled again
   * while that position's exit rested (owner decision 2026-11-18). By position id.
   */
  private readonly reentries = new Map<
    string,
    { book: TraderBook; intent: EnterIntent; stopPct: number | null; deadline: number; replacesOrderId: string }
  >();
  private waitingSpotBars: WaitingSpotBar[] = [];
  /** Books whose in-memory day fields differ from the stored row. */
  private readonly accountDirty = new Set<TraderBook>();
  private lastScoringStartedAt: number | null = null;
  /**
   * The quotes this engine works with, one per symbol, never stamped later than the tick that read
   * them. Every step of a tick reads this snapshot, so a quote that arrives while a tick awaits the
   * store cannot be newer than the tick's own clock.
   */
  private readonly quotes = new Map<string, MarkQuote>();
  /** Unarrived orders whose missing receipt (history lost, a late-handled frame) was already logged, by order id. */
  private readonly arrivalMissLogged = new Set<string>();
  /**
   * Orders that had no receipt to judge them at some pass and were never judged by `arrive`, with the
   * last miss. One that is no longer pending at a later pass was decided by the tick rule, or ended.
   */
  private readonly arrivalMisses = new Map<string, { symbol: string; liveAt: number; why: string }>();
  /** The last bar whose entries this process finished, also when the state write failed. */
  private evaluatedBarInMemory: number | null = null;
  /** A lastEvaluatedBarT that still has to reach the store. */
  private pendingEvaluatedWrite: number | null = null;
  /** Entry limit orders resting on the broker, by order id. Never restored: a restart cancels them. */
  private readonly pendingEntries = new Map<string, PendingEntry>();
  /** Exit limit orders resting on the broker, by order id. Never restored: a restart cancels them. */
  private readonly pendingExits = new Map<string, PendingExit>();
  /** What the broker's events left to do in step 6b: market fallbacks and closes after a cancel. */
  private followUps: FollowUp[] = [];
  private lastPendingMismatchLog = -Infinity;

  /** The resting entry orders of a book, as the risk state counts them. */
  private pendingOf(book: TraderBook): Array<{ symbol: string; notional: number }> {
    const out: Array<{ symbol: string; notional: number }> = [];
    for (const p of this.pendingEntries.values()) {
      if (p.book === book) out.push({ symbol: p.symbol, notional: p.notional });
    }
    return out;
  }

  /** The resting exit order of a position, or null. */
  private pendingExitOf(positionId: string): PendingExit | null {
    for (const x of this.pendingExits.values()) {
      if (x.positionId === positionId) return x;
    }
    return null;
  }

  /**
   * True while an exit of the position is on its way: a resting exit order, or a market close that
   * step 6b still has to send. No other exit is decided for it.
   */
  private exitPendingFor(positionId: string): boolean {
    return (
      this.pendingExitOf(positionId) !== null ||
      this.followUps.some((f) => f.kind !== 'entry_fallback' && f.pending.positionId === positionId)
    );
  }

  /** The last send time handed out and the tick it belongs to (sendClock). */
  private lastSend: { tick: number; t: number } | null = null;

  /** The tick whose far-ahead clock reading was logged already (once per tick). */
  private sendClockAheadLoggedTick: number | null = null;

  /**
   * The send clock at this moment, never earlier than the tick's own clock and never earlier than a
   * send time already handed out in this tick: a clock that steps back between two sends would
   * otherwise stamp the second order before the quote the first one stored, and the broker would
   * refuse it. The memory ends with the tick, so one wrong reading of the clock cannot hold later
   * ticks in the future. A reading more than SEND_CLOCK_MAX_AHEAD_MS after the tick's time is a wrong
   * clock, not a slow tick: it is ignored (and logged once a tick). Without a clock: the tick's.
   */
  private sendClock(now: number): number {
    const clock = this.deps.clock;
    if (clock === undefined) return now;
    let t = now;
    if (this.lastSend !== null && this.lastSend.tick === now && this.lastSend.t > t) t = this.lastSend.t;
    try {
      const c = clock();
      if (Number.isFinite(c)) {
        if (c > now + SEND_CLOCK_MAX_AHEAD_MS) {
          if (this.sendClockAheadLoggedTick !== now) {
            this.sendClockAheadLoggedTick = now;
            this.log('warn', { event: 'send_clock_ahead', now, reading: c });
          }
        } else if (c > t) {
          t = c;
        }
      }
    } catch {
      // A clock that throws is no clock: the tick's time stands.
    }
    this.lastSend = { tick: now, t };
    return t;
  }

  /**
   * The moment an order for this symbol goes out (engine version 7). It also prices the order at that
   * moment: the symbol's quote is read again and stored at the broker, without judging any resting
   * order (reprice). The send time is returned only when that quote was accepted and is no older, at
   * the send, than the broker's quoteStaleMs (it would refuse the order otherwise). When no newer
   * quote can be had (a quiet book), or the one the feed gives is too old for the broker (a stream
   * that fell silent inside the tick), the order goes out on the stored quote: at that quote's own
   * time when it is after the tick's clock, else at the tick's clock, which is what every order did
   * before version 7. In the first case the order is stamped at the stored quote's time, which can be
   * before the real send, and its deadlines (fallbacks, re-entries) are judged at that time, so never
   * later than version 6 judged them. Without a send clock it is the tick's `now` and nothing is read.
   */
  private sendAt(symbol: string, now: number): number {
    const sent = this.sendClock(now);
    if (sent <= now) return now;
    let raw: MarkQuote | null = null;
    try {
      raw = this.deps.quote(symbol);
    } catch {
      raw = null;
    }
    if (
      raw !== null &&
      this.deps.broker.reprice({ symbol, bid: raw.bid, ask: raw.ask, t: Math.min(raw.t, sent) }, sent) &&
      sent - Math.min(raw.t, sent) <= this.deps.broker.quoteStaleMs
    ) {
      return sent;
    }
    const stored = this.deps.broker.lastQuote(symbol);
    return stored !== null && stored.t > now && stored.t <= sent ? stored.t : now;
  }

  /**
   * Arrivals (engine version 7): each resting order that has not arrived is judged on the first quote
   * the venue sent for its coin at or after its arrival time, however long the tick that placed it
   * ran and however late that quote was handled.
   * The judgement can mark it arrived or reject it, it never fills (the tick's own quote, read after
   * this, is the only one that can). An order with no receipt to judge it on is left to that quote
   * (the tick rule of version 6), whatever the reason: a quiet book, a frame not handled yet, or a
   * feed that is behind ('behind': the newest frame of the coin was handled well after the venue made
   * it). Nothing is held back for a late receipt.
   *
   * arrival_from_tick, once, says: this order had no receipt to judge it, and it is no longer waiting.
   * Either it arrived by the tick rule (outcome 'arrived'), or it ended without a receipt judging it
   * (outcome 'ended': rejected by the tick rule, cancelled, expired or filled). It carries the last
   * reason there was no receipt (why). While the feed is behind (why 'behind') the quote the tick
   * holds can be a book from before the arrival, as in version 6, so the order may have arrived, or
   * been rejected, on a book the venue no longer showed. The line exists so such orders can be counted.
   */
  private async judgeArrivals(now: number, exec: ExecDeps): Promise<void> {
    const arrivals = this.deps.arrivals;
    if (arrivals === undefined) return;
    const pending = this.deps.broker.pendingArrivals();
    const live = new Set<string>();
    for (const p of pending) live.add(p.orderId);
    for (const [orderId, miss] of [...this.arrivalMisses]) {
      if (live.has(orderId)) continue;
      this.arrivalMisses.delete(orderId);
      this.log('info', {
        event: 'arrival_from_tick',
        orderId,
        symbol: miss.symbol,
        liveAt: miss.liveAt,
        why: miss.why,
        outcome: this.deps.broker.arrivalState(orderId) === 'arrived' ? 'arrived' : 'ended',
      });
    }
    if (pending.length === 0) {
      this.arrivalMissLogged.clear();
      return;
    }
    const events: BrokerEvent[] = [];
    for (const p of pending) {
      if (now < p.liveAt) continue;
      let answer: ArrivalAnswer;
      try {
        answer = arrivals.arrivalQuote(p.symbol, p.liveAt, now);
      } catch (err) {
        this.log('error', { event: 'arrival_read_failed', orderId: p.orderId, symbol: p.symbol, error: String(err) });
        continue;
      }
      if (!answer.ok) {
        this.arrivalMisses.set(p.orderId, { symbol: p.symbol, liveAt: p.liveAt, why: answer.why });
        // 'none_yet' is the ordinary case (a quiet book, a frame not handled yet), 'behind' a late feed
        // that only labels the later arrival_from_tick line. The others say the tape could not be used.
        if (answer.why !== 'none_yet' && answer.why !== 'behind' && !this.arrivalMissLogged.has(p.orderId)) {
          this.arrivalMissLogged.add(p.orderId);
          this.log('warn', { event: 'arrival_not_from_receipt', orderId: p.orderId, symbol: p.symbol, liveAt: p.liveAt, why: answer.why });
        }
        continue;
      }
      const judged = this.deps.broker.arrive(p.orderId, answer.quote, now);
      events.push(...judged);
      const outcome =
        judged.length > 0
          ? judged.map((e) => (e.kind === 'rejected' ? e.reason : e.kind)).join(',')
          : this.deps.broker.arrivalState(p.orderId) === 'arrived'
            ? 'arrived'
            : 'no_change';
      if (outcome !== 'no_change') this.arrivalMisses.delete(p.orderId);
      this.log('info', {
        event: 'order_arrival',
        orderId: p.orderId,
        symbol: p.symbol,
        liveAt: p.liveAt,
        receiptT: answer.quote.t,
        handledLateMs: answer.quote.handledLateMs,
        outcome,
      });
    }
    for (const id of this.arrivalMissLogged) {
      if (!live.has(id)) this.arrivalMissLogged.delete(id);
    }
    if (events.length > 0) {
      await this.settle(events, now, exec, (unmatched) =>
        this.log('error', { event: 'unexpected_broker_arrival_events', events: unmatched })
      );
    }
  }

  /** Asks the broker to cancel a resting exit, keeping the first cause asked. */
  private cancelExit(x: PendingExit, cause: NonNullable<PendingExit['cancelCause']>, now: number): void {
    if (x.cancelCause !== null) return;
    x.cancelCause = cause;
    this.deps.broker.cancel(x.orderId, this.sendClock(now));
    this.log('info', { event: 'pending_exit_cancel', orderId: x.orderId, book: x.book, positionId: x.positionId, cause });
  }

  /** Settles the broker's events, keeps their follow-ups and returns the fills it wrote. */
  private async settle(
    events: BrokerEvent[],
    now: number,
    exec: ExecDeps,
    logUnmatched: (unmatched: BrokerEvent[]) => void
  ): Promise<{ entries: number; exits: number }> {
    const bookOfPosition = new Map<string, TraderBook>();
    for (const x of this.pendingExits.values()) bookOfPosition.set(x.positionId, x.book);
    try {
      const res = await settleBrokerEvents(events, {
        now,
        caller: 'engine',
        deps: exec,
        pendingEntries: this.pendingEntries,
        pendingExits: this.pendingExits,
        openPosition: async (positionId) => {
          const book = bookOfPosition.get(positionId);
          if (book === undefined) return null;
          const open = await this.deps.store.listPositions({ book, status: 'open', limit: 1000 });
          return open.find((p) => p.positionId === positionId) ?? null;
        },
      });
      if (res.unmatched.length > 0) logUnmatched(res.unmatched);
      for (const e of res.errors) this.log('error', { event: 'settle_error', orderId: e.orderId, error: e.error });
      this.followUps.push(...res.followUps);
      return { entries: res.entriesFilled, exits: res.exitsFilled };
    } catch (err) {
      this.log('error', { event: 'settle_failed', error: String(err) });
      return { entries: 0, exits: 0 };
    }
  }

  /**
   * Logs, at most once a minute, when the engine's resting orders and the broker's differ. A broker
   * order the engine does not track (a store write that threw after the broker accepted it) is
   * cancelled, and its stored row, when one was written, is closed: nothing would write its fill.
   */
  private async checkPendingAgainstBroker(now: number): Promise<void> {
    const broker = this.deps.broker.resting().map((o) => o.orderId).sort();
    const engine = [...this.pendingEntries.keys(), ...this.pendingExits.keys()].sort();
    const same = broker.length === engine.length && broker.every((id, i) => id === engine[i]);
    if (same) return;
    for (const id of broker) {
      if (!this.pendingEntries.has(id) && !this.pendingExits.has(id) && !this.deps.broker.cancelPending(id)) {
        this.deps.broker.cancel(id, this.sendClock(now));
        this.log('error', { event: 'untracked_order_cancel', orderId: id });
        try {
          await this.deps.store.closeOrder(id, { status: 'cancelled', closedAt: now, closeReason: 'cancelled: not tracked by the engine' });
        } catch (err) {
          this.log('error', { event: 'untracked_order_close_failed', orderId: id, error: String(err) });
        }
      }
    }
    if (now - this.lastPendingMismatchLog >= 60_000) {
      this.lastPendingMismatchLog = now;
      this.log('error', { event: 'pending_mismatch', broker, engine });
    }
  }

  /** A log sink that throws must never break a tick or turn into an unhandled rejection. */
  private log(event: string, data: Record<string, unknown>): void {
    try {
      this.deps.log(event, data);
    } catch {
      // nothing can be done with a failing log sink
    }
  }

  /** The quote of a symbol as this tick sees it: the snapshot taken in step 2. */
  private quoteOf(symbol: string): MarkQuote | null {
    return this.quotes.get(symbol) ?? null;
  }

  /** Writes the in-memory day fields of a book. Clears the dirty mark only when the write succeeded. */
  private async persistAccount(book: TraderBook, now: number): Promise<void> {
    const account = this.accounts.get(book);
    if (!account) return;
    await this.deps.store.patchAccountDay(book, {
      dayKey: account.dayKey,
      equityAtDayStart: account.equityAtDayStart,
      dayLowEquity: account.dayLowEquity,
      updatedAt: now,
    });
    this.lastAccountPersistAt.set(book, now);
    this.accountDirty.delete(book);
  }

  constructor(config: EngineConfig, deps: EngineDeps) {
    if (!Number.isInteger(config.engineVersion) || config.engineVersion <= 0) {
      throw new RangeError('engineVersion must be a positive integer');
    }
    if (!Array.isArray(config.symbols) || config.symbols.length === 0 || new Set(config.symbols).size !== config.symbols.length) {
      throw new RangeError('symbols must be a non-empty array with no duplicates');
    }
    if (!Array.isArray(config.books) || config.books.length === 0 || new Set(config.books.map((b) => b.book)).size !== config.books.length) {
      throw new RangeError('books must be a non-empty array with no duplicate books');
    }

    const durations = [
      ['evaluateDelayMs', config.evaluateDelayMs],
      ['maxMarkAgeMs', config.maxMarkAgeMs],
      ['fundingEveryMs', config.fundingEveryMs],
      ['heartbeatEveryMs', config.heartbeatEveryMs],
      ['leaseStaleMs', config.leaseStaleMs],
      ['lateFundingWindowMs', config.lateFundingWindowMs],
      ['accountPersistEveryMs', config.accountPersistEveryMs],
      ['spotScoreWindowMs', config.spotScoreWindowMs],
    ] as const;

    let barMs: number;
    try {
      barMs = intervalToMs(config.interval);
    } catch {
      barMs = Number.NaN;
    }
    if (!Number.isFinite(barMs) || barMs <= 0) {
      throw new RangeError(`interval ${String(config.interval)} is not a known bar length`);
    }

    for (const [name, val] of durations) {
      if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) {
        throw new RangeError(`${name} must be a finite number > 0`);
      }
    }

    if (config.leaseStaleMs < 2 * config.heartbeatEveryMs) {
      throw new RangeError('leaseStaleMs must be >= 2 * heartbeatEveryMs');
    }

    if (typeof deps.instanceId !== 'string' || !/^[A-Za-z0-9-]{8,64}$/.test(deps.instanceId)) {
      throw new RangeError('instanceId must match /^[A-Za-z0-9-]{8,64}$/');
    }

    for (const b of config.books) {
      if (typeof b.startBalance !== 'number' || !Number.isFinite(b.startBalance) || b.startBalance <= 0) {
        throw new RangeError(`book ${b.book} startBalance must be finite and > 0`);
      }
      validateMarginConfig(b.margin);
      if (b.margin.leverage !== 1) {
        throw new RangeError(`book ${b.book} margin.leverage must be 1 (margin availability check not implemented)`);
      }
      if (b.rule) {
        if (b.rule.book !== b.book) {
          throw new RangeError(`book ${b.book} rule configured on different book ${b.rule.book}`);
        }
        if (b.rule.interval !== config.interval) {
          throw new RangeError(`book ${b.book} rule interval ${b.rule.interval} does not match config interval ${config.interval}`);
        }
        if (b.rule.kind === 'tail') {
          const r = b.rule;
          if (
            !(TAIL_READING_KINDS as readonly string[]).includes(r.reading) ||
            (r.gate !== undefined && !(TAIL_READING_KINDS as readonly string[]).includes(r.gate?.reading)) ||
            !Number.isInteger(r.lookbackBars) ||
            r.lookbackBars < 1 ||
            !Number.isInteger(r.minReadings) ||
            r.minReadings < 1 ||
            r.minReadings > r.lookbackBars ||
            !(r.lowerQ > 0 && r.lowerQ < r.upperQ && r.upperQ < 1)
          ) {
            throw new RangeError(`book ${b.book} tail rule window parameters are not valid`);
          }
        }
        if (b.rule.kind === 'flip') {
          const r = b.rule;
          if (
            !Number.isFinite(r.holdBars) ||
            r.holdBars <= 0 ||
            !Number.isFinite(r.maxEntryDelayMs) ||
            r.maxEntryDelayMs <= 0
          ) {
            throw new RangeError(`book ${b.book} flip rule holdBars and maxEntryDelayMs must be finite numbers > 0`);
          }
        }
        if (b.rule.kind === 'tail' || b.rule.kind === 'flip') {
          const r = b.rule;
          if (r.managed !== undefined) {
            const m = r.managed;
            const restMs = m?.restMs;
            if (typeof restMs !== 'number' || !Number.isFinite(restMs) || restMs <= 0 || restMs > MAX_MANAGED_REST_MS) {
              throw new RangeError(`book ${b.book} managed restMs must be a finite number > 0 and <= ${MAX_MANAGED_REST_MS}`);
            }
            if (m.stopUnits !== undefined && m.stopUnits !== 2) {
              throw new RangeError(`book ${b.book} managed stopUnits must be 2`);
            }
            if (m.stopUnits !== undefined && typeof deps.stopUnits !== 'function') {
              throw new RangeError(`book ${b.book} has a protective stop and the engine has no stopUnits dependency`);
            }
            if (r.kind === 'tail') {
              // A tail rule's information exit is the reading falling back.
              if (m.exit !== undefined && m.exit !== 'reading') {
                throw new RangeError(`book ${b.book} managed exit of a tail rule must be 'reading'`);
              }
              if (
                m.exitShift !== undefined &&
                !(Number.isFinite(m.exitShift) && m.exitShift > 0 && r.lowerQ + m.exitShift < r.upperQ - m.exitShift)
              ) {
                throw new RangeError(`book ${b.book} managed exitShift must be > 0 and keep the exit quantiles apart`);
              }
            } else {
              // A flip rule's information exit is the direction turning: it has no quantile to shift.
              if (m.exit !== undefined && m.exit !== 'direction') {
                throw new RangeError(`book ${b.book} managed exit of a flip rule must be 'direction'`);
              }
              if (m.exitShift !== undefined) {
                throw new RangeError(`book ${b.book} managed exitShift does not apply to a flip rule`);
              }
            }
            if (m.maxHoldBars !== undefined && !(Number.isInteger(m.maxHoldBars) && m.maxHoldBars >= 1)) {
              throw new RangeError(`book ${b.book} managed maxHoldBars must be a whole number >= 1`);
            }
            // Engine version 8: a trail moves the protective stop, so it needs one.
            if (m.trail !== undefined) {
              if (m.stopUnits === undefined) {
                throw new RangeError(`book ${b.book} managed trail needs a protective stop`);
              }
              try {
                assertTrailPlan(m.trail);
              } catch {
                throw new RangeError(`book ${b.book} managed trail must have activateUnits and distanceUnits above 0`);
              }
            }
            // Engine version 9: a target is the stop's mirror, so it needs a stop, sits at its distance
            // (2 units) and cannot be combined with a trail, which also acts at 2 units.
            if (m.target !== undefined) {
              if (m.stopUnits === undefined) {
                throw new RangeError(`book ${b.book} managed target needs a protective stop`);
              }
              if (m.target.units !== 2) {
                throw new RangeError(`book ${b.book} managed target units must be 2`);
              }
              if (m.trail !== undefined) {
                throw new RangeError(`book ${b.book} managed target and trail cannot be combined: both act at 2 units`);
              }
            }
          }
          // Engine version 8: one entry per signal episode, a tail rule only.
          if (r.kind === 'tail' && r.episode !== undefined) {
            const shift = r.episode?.rearmShift;
            if (!(typeof shift === 'number' && Number.isFinite(shift) && shift > 0 && r.lowerQ + shift < r.upperQ - shift)) {
              throw new RangeError(`book ${b.book} episode rearmShift must be > 0 and keep the re-arm lines apart`);
            }
            const maxBars = r.episode?.maxBars;
            if (!(Number.isInteger(maxBars) && (maxBars as number) >= 1 && (maxBars as number) <= r.lookbackBars)) {
              throw new RangeError(`book ${b.book} episode maxBars must be a whole number from 1 to lookbackBars`);
            }
          }
        }
      }
    }

    this.config = {
      ...config,
      symbols: [...config.symbols],
      books: config.books.map((b) => ({ ...b })),
    };
    this.deps = deps;
    const targetIds = new Set<string>();
    const seenRuleIds = new Set<string>();
    for (const b of this.config.books) {
      const r = b.rule;
      if (r !== undefined && r !== null) {
        if (seenRuleIds.has(r.ruleId)) throw new RangeError(`rule id ${r.ruleId} is used by more than one book`);
        seenRuleIds.add(r.ruleId);
      }
      if ((r?.kind === 'tail' || r?.kind === 'flip') && r.managed?.target !== undefined) targetIds.add(r.ruleId);
    }
    this.targetRuleIds = targetIds.size > 0 ? targetIds : undefined;
  }

  async start(now: number): Promise<void> {
    // Kept so idle() can wait for it: a stop that arrives while start is still writing must not give
    // the lease back underneath it.
    const run = this.runStart(now);
    this.startPromise = run;
    try {
      await run;
    } finally {
      if (this.startPromise === run) {
        this.startPromise = null;
      }
    }
  }

  private async runStart(now: number): Promise<void> {
    if (!Number.isFinite(now)) {
      throw new RangeError('now must be a finite number');
    }
    // The engine never restores a resting order: the store rows of an earlier process are cancelled
    // below, so a broker that already holds orders could fill what the store says is cancelled.
    if (this.deps.broker.resting().length > 0) {
      throw new RangeError('the broker must start empty: the engine never restores resting orders');
    }

    const acquired = await this.deps.store.acquireEngineLease({
      owner: this.deps.instanceId,
      now,
      staleMs: this.config.leaseStaleMs,
    });
    if (!acquired) {
      throw new EngineLeaseHeldError(`Engine lease is held by another instance`);
    }
    this.leaseHeld = true;

    // 1. initAccount for every book
    for (const b of this.config.books) {
      const account = await this.deps.store.initAccount({
        book: b.book,
        startBalance: b.startBalance,
        leverage: b.margin.leverage,
        dayKey: utcDayKey(now),
        equityAtDayStart: b.startBalance,
        dayLowEquity: b.startBalance,
        updatedAt: now,
      });
      this.accounts.set(b.book, account);
    }

    // 1b. A book that holds open positions and is not in this configuration is not marked, exited,
    // charged funding or flattened by this process (a rollback to an image that does not know it).
    // Recorded, never refused: the configured books trade on.
    try {
      const configured = new Set<string>(this.config.books.map((b) => b.book));
      const strays = (await this.deps.store.listOpenPositionBooks()).filter((b) => !configured.has(b));
      if (strays.length > 0) {
        this.log('error', { event: 'books_not_configured', books: strays });
        await this.deps.store.appendAudit({
          t: now,
          kind: 'books_not_configured',
          caller: 'engine',
          engineVersion: this.config.engineVersion,
          book: null,
          symbol: null,
          detail: { books: strays },
        });
      }
    } catch (err) {
      this.log('error', { event: 'books_not_configured_check_failed', error: String(err) });
    }

    // 2. Orders left in status resting belong to an earlier process and cannot be resting in this broker.
    // An order of a book this image does not know (after a rollback below the version that added the
    // book) is cancelled like any other, and its audit rows name the book in their detail: an audit row
    // cannot carry an unknown book, and a start that stopped there would cancel one order per restart
    // while no book traded.
    const knownBooks = new Set<string>(TRADER_BOOKS);
    const restingOrders = await this.deps.store.listOrders({ status: 'resting', limit: 1000 });
    for (const order of restingOrders) {
      const bookKnown = knownBooks.has(order.book);
      const auditBook = bookKnown ? order.book : null;
      const unknownBook = bookKnown ? {} : { book: String(order.book) };
      await this.deps.store.closeOrder(order.orderId, {
        status: 'cancelled',
        closedAt: now,
        closeReason: 'engine restart',
      });
      await this.deps.store.appendAudit({
        t: now,
        kind: 'order_cancelled',
        caller: 'engine',
        engineVersion: this.config.engineVersion,
        book: auditBook,
        symbol: order.symbol,
        detail: { orderId: order.orderId, reason: 'engine restart', ...unknownBook },
      });
      // What the cancel lost: an entry is lost, an exit is lost unless it was a time stop, which fires
      // again on its own.
      if (order.role === 'entry') {
        await this.deps.store.appendAudit({
          t: now,
          kind: 'entry_lost',
          caller: 'engine',
          engineVersion: this.config.engineVersion,
          book: auditBook,
          symbol: order.symbol,
          detail: { orderId: order.orderId, symbol: order.symbol, signalBarT: order.signalBarT, cause: 'engine restart', ...unknownBook },
        });
      } else if (order.reason !== TIME_STOP_REASON) {
        await this.deps.store.appendAudit({
          t: now,
          kind: 'exit_lost',
          caller: 'engine',
          engineVersion: this.config.engineVersion,
          book: auditBook,
          symbol: order.symbol,
          detail: { orderId: order.orderId, positionId: order.positionId, reason: order.reason, cause: 'engine restart', ...unknownBook },
        });
      }
    }

    // 3. renewEngineLease
    const renewed = await this.deps.store.renewEngineLease({
      owner: this.deps.instanceId,
      now,
      engineVersion: this.config.engineVersion,
    });
    if (!renewed) {
      throw new EngineLeaseLostError('Engine lease renewal failed on start');
    }
    this.lastHeartbeatAt = now;

    // Audit engine_start
    await this.deps.store.appendAudit({
      t: now,
      kind: 'engine_start',
      caller: 'engine',
      engineVersion: this.config.engineVersion,
      book: null,
      symbol: null,
      detail: {
        instanceId: this.deps.instanceId,
        engineVersion: this.config.engineVersion,
        symbols: this.config.symbols,
        books: this.config.books.map((b) => ({
          book: b.book,
          startBalance: b.startBalance,
          leverage: b.margin.leverage,
          ruleId: b.rule?.ruleId ?? null,
        })),
        interval: this.config.interval,
        // False when the readings index could not be built: no reading is appended and a tail
        // rule enters nothing for the life of this process.
        appendReadings: this.config.appendReadings !== false,
      },
    });

    this.started = true;
  }

  async tick(now: number): Promise<TickReport> {
    if (this.leaseLost) {
      throw new EngineLeaseLostError('Engine lease was lost');
    }
    if (!this.started) {
      throw new Error('tick called before start');
    }
    if (!Number.isFinite(now)) {
      throw new RangeError('now must be a finite number');
    }
    const barMs = intervalToMs(this.config.interval);

    // 1. State
    let state: TraderEngineState;
    try {
      state = await this.deps.store.getEngineState();
    } catch (err) {
      this.log('error', { event: 'getEngineState_failed', error: String(err) });
      return {
        now,
        killed: true,
        paused: true,
        marked: [],
        unmarked: [],
        liquidations: 0,
        exits: 0,
        flattened: 0,
        entries: 0,
        scoringStarted: null,
        evaluated: null,
        fundingStarted: false,
      };
    }

    if (state.leaseOwner !== this.deps.instanceId) {
      this.leaseLost = true;
      this.log('error', { event: 'lease_lost', reason: 'owner_changed', leaseOwner: state.leaseOwner });
      throw new EngineLeaseLostError(`Engine lease lost to ${state.leaseOwner}`);
    }

    // While this engine holds the lease it is the only writer of heartbeatAt. Another value means
    // another engine is alive (an image from before the lease writes its heartbeat without looking
    // at the lease), so this one stops rather than trade beside it.
    if (state.heartbeatAt !== this.lastHeartbeatAt) {
      if (this.attemptedHeartbeatAt !== null && state.heartbeatAt === this.attemptedHeartbeatAt) {
        this.lastHeartbeatAt = this.attemptedHeartbeatAt;
        this.attemptedHeartbeatAt = null;
        this.log('warn', { event: 'heartbeat_adopted', heartbeatAt: state.heartbeatAt });
      } else {
        this.leaseLost = true;
        this.log('error', {
          event: 'lease_lost',
          reason: 'foreign_heartbeat',
          heartbeatAt: state.heartbeatAt,
          expected: this.lastHeartbeatAt,
        });
        throw new EngineLeaseLostError(
          `Engine lease heartbeat mismatch: expected ${this.lastHeartbeatAt}, got ${state.heartbeatAt}`
        );
      }
    }

    // The heartbeat is renewed here, before the money steps, so a throw further down cannot skip it.
    if (this.lastHeartbeatAt === null || now - this.lastHeartbeatAt >= this.config.heartbeatEveryMs) {
      this.attemptedHeartbeatAt = now;
      const renewed = await this.deps.store.renewEngineLease({
        owner: this.deps.instanceId,
        now,
        engineVersion: this.config.engineVersion,
      });
      if (!renewed) {
        this.leaseLost = true;
        this.log('error', { event: 'lease_lost', reason: 'renewal_refused' });
        throw new EngineLeaseLostError('Engine lease renewal failed on heartbeat');
      }
      this.lastHeartbeatAt = now;
      this.attemptedHeartbeatAt = null;
    }

    const killed = state.killed !== false;
    const paused = state.paused !== false;

    const exec: ExecDeps = {
      store: this.deps.store,
      broker: this.deps.broker,
      newId: this.deps.newId,
      engineVersion: this.config.engineVersion,
      ...(this.targetRuleIds !== undefined ? { targetRuleIds: this.targetRuleIds } : {}),
    };
    // Fills of resting limit orders written in step 2, counted in the report with the market ones.
    let makerEntries = 0;
    let makerExits = 0;

    // 2a. Arrivals of the orders placed in earlier ticks, on the feed's own receipts (engine version 7).
    await this.judgeArrivals(now, exec);

    // 2. Quotes. Each symbol's quote is read ONCE per tick. The feed stamps a quote with its receipt
    // time and keeps running while this tick awaits the store, so a quote can carry a time a few
    // milliseconds past now. It is real data this tick already holds, so it is kept and stamped now.
    for (const symbol of this.config.symbols) {
      const raw = this.deps.quote(symbol);
      if (raw === null) continue;
      const quote: MarkQuote = { bid: raw.bid, ask: raw.ask, t: Math.min(raw.t, now) };
      const lastT = this.lastQuoteT.get(symbol);
      if (lastT !== undefined && quote.t <= lastT) continue;
      const events = this.deps.broker.onQuote({ symbol, bid: quote.bid, ask: quote.ask, t: quote.t }, now);
      const stored = this.deps.broker.lastQuote(symbol);
      if (stored !== null && stored.t === quote.t && stored.bid === quote.bid && stored.ask === quote.ask) {
        // Only a quote the broker accepted becomes the engine's quote.
        this.quotes.set(symbol, quote);
        this.lastQuoteT.set(symbol, quote.t);
      }
      // The events of resting limit orders are settled before the books are marked. An event of no
      // order this engine placed keeps the old log line.
      if (events.length > 0) {
        const filled = await this.settle(events, now, exec, (unmatched) =>
          this.log('error', { event: 'unexpected_broker_quote_events', symbol, events: unmatched })
        );
        makerEntries += filled.entries;
        makerExits += filled.exits;
      }
    }
    const timeEvents = this.deps.broker.onTime(now);
    if (timeEvents.length > 0) {
      const filled = await this.settle(timeEvents, now, exec, (unmatched) =>
        this.log('error', { event: 'unexpected_broker_time_events', events: unmatched })
      );
      makerEntries += filled.entries;
      makerExits += filled.exits;
    }
    await this.checkPendingAgainstBroker(now);

    // 3. Books
    const marked: TraderBook[] = [];
    const unmarked: TraderBook[] = [];
    const bookViews = new Map<TraderBook, BookView>();
    const bookOpenPositions = new Map<TraderBook, TraderPositionRecord[]>();
    /** Books whose open positions could not be read this tick. Nothing may be concluded about them. */
    const unreadBooks = new Set<TraderBook>();

    for (const bookConfig of this.config.books) {
      const book = bookConfig.book;
      try {
        const open = await this.deps.store.listPositions({ book, status: 'open', limit: 1000 });
        bookOpenPositions.set(book, open);
        const realised = (await this.deps.store.sumRealised(book)).realisedPnl;

        const quotesMap = new Map<string, MarkQuote | null>();
        for (const pos of open) {
          quotesMap.set(pos.symbol, this.quoteOf(pos.symbol));
        }

        const view = viewBook({
          startBalance: bookConfig.startBalance,
          realisedClosed: realised,
          open,
          quotes: quotesMap,
          now,
          maxMarkAgeMs: this.config.maxMarkAgeMs,
        });
        bookViews.set(book, view);

        if (view.ok) {
          marked.push(book);
          const currentAccount = this.accounts.get(book)!;
          const rolled = rollDay(currentAccount, view.account.equity, now);
          const dayChanged = rolled.dayKey !== currentAccount.dayKey;
          if (rolled !== currentAccount) {
            this.accounts.set(book, rolled);
            this.accountDirty.add(book);
          }
          // Written at once on a new day and when the day's low has reached the loss stop (a restart
          // must not forget that the stop tripped). Any other change waits for the write interval.
          const stopReached = dailyLossStopHit(
            { equity: view.account.equity, equityAtDayStart: rolled.equityAtDayStart, dayLowEquity: rolled.dayLowEquity },
            bookConfig.caps
          );
          if (this.accountDirty.has(book) && (dayChanged || stopReached)) {
            await this.persistAccount(book, now);
          }
        } else {
          unmarked.push(book);
          const lastLog = this.lastUnmarkedLog.get(book) ?? -Infinity;
          if (now - lastLog >= 60_000) {
            this.log('warn', { event: 'unmarked_book', book, missing: view.missing });
            this.lastUnmarkedLog.set(book, now);
          }
        }
      } catch (err) {
        if (!bookOpenPositions.has(book)) {
          unreadBooks.add(book);
        }
        this.log('error', { event: 'book_step_error', book, error: String(err) });
      }

      // A change that fell inside the write interval is written on a later tick, marked or not, so a
      // day low that was reached and left again still reaches the store.
      try {
        const lastPersist = this.lastAccountPersistAt.get(book) ?? -Infinity;
        if (this.accountDirty.has(book) && now - lastPersist >= this.config.accountPersistEveryMs) {
          await this.persistAccount(book, now);
        }
      } catch (err) {
        this.log('error', { event: 'account_persist_error', book, error: String(err) });
      }
    }

    // 3b. Resting entries of a book are cancelled when the book may not enter: a kill, a pause, a hit
    // daily loss stop, or open and resting notional above the gross exposure cap. A kill also cancels
    // resting exits (every rule exit is blocked while killed). The cancel lands after the broker's
    // latency and its event is settled in step 2 of a later tick.
    for (const bookConfig of this.config.books) {
      this.guardPending(bookConfig, bookViews.get(bookConfig.book), now, paused, killed);
    }

    // 4. Liquidations
    let liquidationsCount = 0;
    const liquidatedPositionIds = new Set<string>();

    for (const bookConfig of this.config.books) {
      const book = bookConfig.book;
      const view = bookViews.get(book);
      if (!view || !view.ok) continue;

      for (const posView of view.positions) {
        if (posView.liquidated) {
          const openList = bookOpenPositions.get(book) ?? [];
          const pos = openList.find((p) => p.positionId === posView.positionId);
          if (pos) {
            // Marked before the call: a liquidation that throws must not be time-stopped or
            // flattened at another price later in this tick.
            liquidatedPositionIds.add(pos.positionId);
            const restingExit = this.pendingExitOf(pos.positionId);
            if (restingExit !== null) this.cancelExit(restingExit, 'liquidation', now);
            try {
              const res = await executeLiquidation(
                { position: pos, margin: bookConfig.margin, now },
                exec
              );
              if (res.status === 'closed') {
                liquidationsCount++;
              }
            } catch (err) {
              this.log('error', { event: 'liquidation_error', positionId: pos.positionId, error: String(err) });
            }
          }
        }
      }
    }

    // 5. Flatten
    let flattenedCount = 0;
    const closedInFlattenIds = new Set<string>();
    const isFlattenOpen =
      state.flattenRequestedAt !== null &&
      (state.flattenHandledAt === null || state.flattenRequestedAt > state.flattenHandledAt);

    if (isFlattenOpen) {
      // A book that could not be read may still hold positions, so the request stays open.
      let anyRemainingOpen = unreadBooks.size > 0;

      // A resting entry would open a position after the flatten. It is cancelled, and the request
      // stays open until every cancel has landed.
      for (const p of this.pendingEntries.values()) {
        if (p.cancelCause === null) {
          p.cancelCause = 'flatten';
          this.deps.broker.cancel(p.orderId, this.sendClock(now));
          this.log('info', { event: 'pending_entry_cancel', orderId: p.orderId, book: p.book, symbol: p.symbol, cause: 'flatten' });
        }
      }
      if (this.pendingEntries.size > 0) {
        anyRemainingOpen = true;
      }
      // A planned re-entry would open a position after the flatten: it is dropped.
      for (const [positionId, r] of [...this.reentries]) {
        this.reentries.delete(positionId);
        try {
          await this.deps.store.appendAudit({
            t: now,
            kind: 'entry_lost',
            caller: 'engine',
            engineVersion: this.config.engineVersion,
            book: r.book,
            symbol: r.intent.symbol,
            detail: { orderId: null, symbol: r.intent.symbol, signalBarT: r.intent.signalBarT, cause: 'flatten' },
          });
        } catch (err) {
          this.log('error', { event: 'entry_lost_audit_failed', positionId, error: String(err) });
        }
      }

      for (const bookConfig of this.config.books) {
        const book = bookConfig.book;
        const view = bookViews.get(book);
        const account = this.accounts.get(book)!;
        const openList = bookOpenPositions.get(book) ?? [];
        const openSymbols = openList.map((p) => p.symbol);
        const riskState = riskStateOf({
          view: view ?? { ok: false, reason: 'no_mark', missing: [] },
          account,
          pendingEntries: this.pendingOf(book),
          openSymbols,
          paused,
          killed,
        });

        for (const position of openList) {
          if (liquidatedPositionIds.has(position.positionId)) continue;
          // Whatever the outcome, the rule exit step leaves this position alone for this tick.
          closedInFlattenIds.add(position.positionId);
          // A resting exit must be gone before the flatten's market order, or the position could be
          // closed twice. The request stays open and the flatten closes it once the cancel has landed.
          const restingExit = this.pendingExitOf(position.positionId);
          if (restingExit !== null) {
            this.cancelExit(restingExit, 'flatten', now);
            anyRemainingOpen = true;
            continue;
          }
          try {
            const riskOrder = buildOperatorFlatten({
              symbol: position.symbol,
              status: position.status,
              side: position.side,
              qty: position.qty,
              pendingExitQty: 0,
            });
            if (riskOrder !== null) {
              const res = await executeExit(
                {
                  position,
                  riskOrder,
                  riskState,
                  caps: bookConfig.caps,
                  filter: this.deps.filters().get(position.symbol),
                  ruleId: 'operator-flatten',
                  reason: 'operator flatten',
                  now,
                  sentAt: this.sendAt(position.symbol, now),
                  caller: state.changedBy ?? 'api',
                },
                exec
              );
              if (res.status === 'closed') {
                flattenedCount++;
              } else {
                anyRemainingOpen = true;
                // A flatten that cannot finish must be visible, at most once a minute per position.
                const lastLog = this.lastExitSkipLog.get(position.positionId) ?? -Infinity;
                if (now - lastLog >= 60_000) {
                  this.log('warn', {
                    event: 'flatten_not_closed',
                    positionId: position.positionId,
                    symbol: position.symbol,
                    status: res.status,
                    reason: 'reason' in res ? res.reason : undefined,
                    detail: 'detail' in res ? res.detail : undefined,
                  });
                  this.lastExitSkipLog.set(position.positionId, now);
                }
              }
            } else {
              // No flatten order could be built for a position that is listed as open.
              anyRemainingOpen = true;
              const lastLog = this.lastExitSkipLog.get(position.positionId) ?? -Infinity;
              if (now - lastLog >= 60_000) {
                this.log('error', { event: 'flatten_not_buildable', positionId: position.positionId });
                this.lastExitSkipLog.set(position.positionId, now);
              }
            }
          } catch (err) {
            anyRemainingOpen = true;
            this.log('error', { event: 'flatten_error', positionId: position.positionId, error: String(err) });
          }
        }
      }

      if (!anyRemainingOpen) {
        // This flatten covers the configured books only. A book outside this configuration (a rollback
        // to an image that does not know it) may still hold positions this process cannot close. The
        // request is NOT held open for them: `resume` clears `paused` but not a pending request, so a
        // held request would flatten every position the resumed engine opens. The audit row and a log
        // line say what was left instead. A failed or slow read is recorded the same way. The read is
        // bounded far below the lease (leaseStaleMs), so it cannot outlast the lease and let a newer
        // engine's completion be overwritten by this tick's stale write.
        let strayBooks: string[] | null = [];
        let strayTimer: ReturnType<typeof setTimeout> | undefined;
        try {
          const configured = new Set<string>(this.config.books.map((b) => b.book));
          const timeout = new Promise<never>((_, reject) => {
            strayTimer = setTimeout(
              () => reject(new Error(`listOpenPositionBooks timed out after ${STRAY_CHECK_TIMEOUT_MS} ms`)),
              STRAY_CHECK_TIMEOUT_MS
            );
          });
          strayBooks = (await Promise.race([this.deps.store.listOpenPositionBooks(), timeout])).filter(
            (b) => !configured.has(b)
          );
        } catch (err) {
          strayBooks = null;
          this.log('error', { event: 'flatten_strays_check_failed', error: String(err) });
        } finally {
          clearTimeout(strayTimer);
        }

        // Never earlier than the request itself: a request stamped after this tick's clock (the
        // operator's clock, or a write between two reads) would otherwise stay open forever.
        await this.deps.store.patchEngineState({
          flattenHandledAt: Math.max(now, state.flattenRequestedAt ?? now),
        });
        await this.deps.store.appendAudit({
          t: now,
          kind: 'flatten_done',
          caller: state.changedBy ?? 'api',
          engineVersion: this.config.engineVersion,
          book: null,
          symbol: null,
          detail: strayBooks === null ? { strayCheck: 'failed' } : strayBooks.length > 0 ? { strayBooks } : {},
        });
        // Logged after the completion is written, so a failed write never leaves a warning without its row.
        if (strayBooks !== null && strayBooks.length > 0) {
          this.log('warn', { event: 'flatten_done_with_strays', books: strayBooks });
        }
      }
    }

    // 6. Rule exits
    let exitsCount = 0;

    if (!killed) {
      for (const bookConfig of this.config.books) {
        if (!bookConfig.rule) continue;
        const openList = bookOpenPositions.get(bookConfig.book) ?? [];
        const stillOpen = openList.filter(
          (p) => !liquidatedPositionIds.has(p.positionId) && !closedInFlattenIds.has(p.positionId)
        );
        exitsCount += await this.exitBook({
          bookConfig,
          rule: bookConfig.rule,
          view: bookViews.get(bookConfig.book),
          stillOpen,
          now,
          paused,
          killed,
          exec,
        });
      }
    } else {
      // A kill blocks every rule exit, the protective stop too. A position held past its stop is named
      // in the log, at most once a minute per position.
      for (const bookConfig of this.config.books) {
        const rule = bookConfig.rule;
        if ((rule?.kind !== 'tail' && rule?.kind !== 'flip') || rule.managed?.stopUnits === undefined) continue;
        const open = (bookOpenPositions.get(bookConfig.book) ?? []).filter((p) => !liquidatedPositionIds.has(p.positionId));
        const hits = stopExits({
          open: open.map((p) => ({ positionId: p.positionId, symbol: p.symbol, side: p.side, stopPrice: p.exitPlan.stopPrice, exitPending: false })),
          quote: (symbol) => this.quoteOf(symbol),
          now,
          maxMarkAgeMs: this.config.maxMarkAgeMs,
        });
        for (const hit of hits) {
          const lastLog = this.lastExitSkipLog.get(hit.positionId) ?? -Infinity;
          if (now - lastLog >= 60_000) {
            this.log('error', { event: 'stop_held_by_kill', book: bookConfig.book, positionId: hit.positionId, stopPrice: hit.stopPrice, touch: hit.touch });
            this.lastExitSkipLog.set(hit.positionId, now);
          }
        }
        // Engine version 9: a target touched while killed is held too, logged at most once a minute.
        if (rule.managed?.target !== undefined) {
          const targetHits = targetExits({
            open: open.map((p) => ({ positionId: p.positionId, symbol: p.symbol, side: p.side, targetPrice: p.exitPlan.targetPrice, exitPending: false })),
            quote: (symbol) => this.quoteOf(symbol),
            now,
            maxMarkAgeMs: this.config.maxMarkAgeMs,
          });
          for (const hit of targetHits) {
            const key = `target:${hit.positionId}`;
            const lastLog = this.lastExitSkipLog.get(key) ?? -Infinity;
            if (now - lastLog >= 60_000) {
              this.log('error', { event: 'target_held_by_kill', book: bookConfig.book, positionId: hit.positionId, targetPrice: hit.targetPrice, touch: hit.touch });
              this.lastExitSkipLog.set(key, now);
            }
          }
        }
      }
    }

    // 6b. The market orders the broker's events left: fallbacks of limits that rested unfilled or were
    // rejected, and closes that waited for a cancel. Also while killed, to record what the kill lost.
    const followed = await this.runFollowUps(now, paused, killed, exec);
    // Re-entries whose earlier position has closed (also while killed, to record what the kill lost).
    const reentered = await this.runReentries(now, paused, killed, exec);

    // 7. Scoring. One pass at a time, whatever its bar, and never for a bar this process already
    // finished.
    let scoringStartedBarT: number | null = null;
    if (!killed) {
      const barT = Math.floor(now / barMs) * barMs - barMs;
      const anyRule = this.config.books.some((b) => b.rule !== null);
      const canStartScoring =
        now >= barT + barMs + this.config.evaluateDelayMs &&
        state.lastEvaluatedBarT !== barT &&
        this.evaluatedBarInMemory !== barT &&
        anyRule &&
        this.inFlightScoringBarT === null &&
        this.pendingScoringResult === null &&
        (this.lastScoringStartedAt === null || now - this.lastScoringStartedAt >= SCORING_RETRY_MS);

      if (canStartScoring) {
        this.lastScoringStartedAt = now;
        this.inFlightScoringBarT = barT;
        scoringStartedBarT = barT;
        // Started inside a promise chain, so a synchronous throw of the scorer is a rejection too.
        const needsUnits = this.config.books.some(
          (b) => (b.rule?.kind === 'tail' || b.rule?.kind === 'flip') && b.rule.managed?.stopUnits !== undefined
        );
        // The stop distances of the bar are asked beside the scores, not after them, so the other
        // books' entries wait for the longer of the two, never for their sum. A failure leaves every
        // coin without one: the managed books enter nothing on this bar.
        const unitsPromise: Promise<StopUnitsResult | null> =
          needsUnits && this.deps.stopUnits
            ? Promise.resolve()
                .then(() => this.deps.stopUnits!({ symbols: this.config.symbols, barT, now }))
                .catch((err) => {
                  this.log('error', { event: 'stopUnits_rejected', barT, error: String(err) });
                  return null;
                })
            : Promise.resolve(null);
        const p: Promise<void> = Promise.resolve()
          .then(() => Promise.all([this.deps.scoreBars({ symbols: this.config.symbols, barT, now }), unitsPromise]))
          .then(([outcomes, units]) => {
            this.pendingScoringResult = { barT, outcomes, units };
          })
          .catch((err) => {
            this.log('error', { event: 'scoreBars_rejected', barT, error: String(err) });
          })
          .finally(() => {
            // Only this pass's own marks are cleared.
            if (this.inFlightScoringBarT === barT) {
              this.inFlightScoringBarT = null;
            }
            if (this.scoringPromise === p) {
              this.scoringPromise = null;
            }
          });
        this.scoringPromise = p;
      }
    }

    // A lastEvaluatedBarT that could not be written earlier is tried again.
    if (this.pendingEvaluatedWrite !== null) {
      try {
        await this.deps.store.patchEngineState({ lastEvaluatedBarT: this.pendingEvaluatedWrite });
        this.pendingEvaluatedWrite = null;
      } catch (err) {
        this.log('error', { event: 'evaluated_write_failed', barT: this.pendingEvaluatedWrite, error: String(err) });
      }
    }

    // 8. Entries
    let evaluatedBarT: number | null = null;
    let entriesCount = 0;

    // A scoring pass in which every coin failed to fetch is a venue or network fault, not a reading.
    // While an entry would still be allowed, the bar is left unevaluated and step 7 tries again.
    if (this.pendingScoringResult !== null) {
      const pending = this.pendingScoringResult;
      const everyFetchFailed =
        pending.outcomes.length > 0 &&
        pending.outcomes.every((o) => o.status === 'skipped' && o.reason === 'fetch_error');
      const longestEntryDelay = Math.max(
        0,
        ...this.config.books.map((b) => (b.rule ? b.rule.maxEntryDelayMs : 0))
      );
      // A rate limit or ban answer (HTTP 429 or 418) is never retried: asking again is how a limit
      // becomes a ban, and this server shares its address with production jobs.
      const rateLimited = pending.outcomes.some(
        (o) => o.status === 'skipped' && /HTTP (418|429)\b/.test(o.detail)
      );
      if (rateLimited) {
        this.log('error', { event: 'scoring_rate_limited_no_retry', barT: pending.barT });
      }
      if (everyFetchFailed && !rateLimited && now - (pending.barT + barMs) <= longestEntryDelay) {
        this.pendingScoringResult = null;
        this.log('warn', { event: 'scoring_fetch_failed_will_retry', barT: pending.barT });
      }
    }

    if (this.pendingScoringResult !== null) {
      const { barT, outcomes, units } = this.pendingScoringResult;
      this.pendingScoringResult = null;

      // 8a. One score row per scored outcome. The score the rule reads is the STORED one: when a row
      // of this bar already exists (a restart, a second pass), its score is used, so a decision can
      // always be explained from the stored row. A score that is not a finite number is no score.
      const ruleScoreBySymbol = new Map<string, number | null>();
      // The trend reading of each coin's STORED score row: what the tail rules rank.
      const trendBySymbol = new Map<string, { value: number; candles: number }>();
      // Every reading of each coin's STORED score row, by kind, for the readings history (step 8c2).
      const readingsBySymbol = new Map<string, { candles: number; kept: Array<{ kind: ReadingKind; value: number }> }>();
      // The close of the signal bar, the reference price of a managed book's limit entry.
      const closeBySymbol = new Map<string, number>();
      for (const o of outcomes) {
        if (o.status === 'scored' && typeof o.close === 'number' && Number.isFinite(o.close) && o.close > 0) {
          closeBySymbol.set(o.symbol, o.close);
        }
      }
      const keepReadings = (
        symbol: string,
        row: {
          components: ReadonlyArray<{ category: string; score: number }>;
          inputs: { candles: number };
          supertrendDir?: number | null;
        }
      ): void => {
        // Never throws: it runs inside the block that decides a coin's rule score.
        const kept: Array<{ kind: ReadingKind; value: number }> = [];
        try {
          const value = trendOfComponents(row.components);
          if (value !== null && Number.isInteger(row.inputs.candles) && row.inputs.candles >= 1) {
            trendBySymbol.set(symbol, { value, candles: row.inputs.candles });
            kept.push({ kind: 'trend', value });
          }
        } catch {
          // no trend reading for this coin
        }
        // The other kinds, each on its own: one that cannot be read takes nothing from the others.
        for (const kind of READING_KINDS) {
          if (kind === 'trend') {
            continue;
          }
          try {
            const value = readingOf(kind, row);
            if (value !== null && Number.isInteger(row.inputs.candles) && row.inputs.candles >= 1) {
              kept.push({ kind, value });
            }
          } catch {
            // no reading of this kind for this coin
          }
        }
        if (kept.length > 0) {
          readingsBySymbol.set(symbol, { candles: row.inputs.candles, kept });
        }
      };
      for (const outcome of outcomes) {
        if (outcome.status !== 'scored' || !Number.isFinite(outcome.score)) {
          ruleScoreBySymbol.set(outcome.symbol, null);
          continue;
        }
        const key = {
          symbol: outcome.symbol,
          interval: this.config.interval,
          barT,
          engineVersion: this.config.engineVersion,
        };
        try {
          const inserted = await this.deps.store.insertScore({
            ...key,
            source: 'perp',
            score: outcome.score,
            tier: outcome.tier,
            components: outcome.components,
            inputs: outcome.inputs,
            supertrendDir: outcome.supertrendDir === 1 ? 1 : outcome.supertrendDir === -1 ? -1 : null,
            spotScore: null,
            createdAt: now,
          });
          if (inserted) {
            ruleScoreBySymbol.set(outcome.symbol, outcome.score);
            keepReadings(outcome.symbol, outcome);
          } else {
            const stored = await this.deps.store.getScore(key);
            ruleScoreBySymbol.set(outcome.symbol, stored ? stored.score : null);
            if (stored) {
              keepReadings(outcome.symbol, stored);
            }
          }
        } catch (err) {
          // No stored row, no decision from this coin.
          ruleScoreBySymbol.set(outcome.symbol, null);
          this.log('error', { event: 'insertScore_failed', symbol: outcome.symbol, barT, error: String(err) });
        }
      }

      // 8b & 8c: unless killed. One book's failure does not stop the others.
      // One read of a coin's reading window per bar, shared by every book that ranks that reading over
      // that window. A failed read is shared too: no book decides on that coin.
      const windowMemo = new Map<string, { ok: true; rows: Array<{ barT: number; value: number }> } | { ok: false }>();
      // The stored direction of the bar before, read once per coin for every flip book of the bar (a failed read too).
      const previousDirectionMemo = new Map<string, { ok: true; value: number | null } | { ok: false }>();
      if (!killed) {
        for (const bookConfig of this.config.books) {
          if (!bookConfig.rule) continue;
          const book = bookConfig.book;
          const rule = bookConfig.rule;

          try {
            const ruleScores: RuleScore[] = outcomes.map((o) => ({
              symbol: o.symbol,
              barT: o.barT,
              score: ruleScoreBySymbol.get(o.symbol) ?? null,
            }));

            // Re-read open positions after steps 4-6
            const openAfterSteps = await this.deps.store.listPositions({ book, status: 'open', limit: 1000 });
            const ruleOpenPositions: RuleOpenPosition[] = openAfterSteps.map((p) => ({
              positionId: p.positionId,
              symbol: p.symbol,
              side: p.side,
              timeStopAt: p.exitPlan.timeStopAt,
              exitPending: this.exitPendingFor(p.positionId),
            }));

            let decision: EntryDecision;
            // The protective stop distance of each entry of a managed book, by coin.
            let stopPctBySymbol: ReadonlyMap<string, number | null> = new Map();
            // What a tail rule's decision rested on, for the audit row. Null for a threshold rule.
            let tailAudit: Record<string, unknown> | null = null;
            // The same for a flip rule.
            let flipAudit: Record<string, unknown> | null = null;
            // The value the rule decided on, by coin, for the `scores` of the audit row: the composite
            // for a threshold rule, the trend reading for a tail rule. A tail rule keeps its own map
            // and never writes into ruleScoreBySymbol, which the spot scores of the bar are keyed on.
            let readingBySymbol: ReadonlyMap<string, number | null> = ruleScoreBySymbol;

            if (rule.kind === 'tail') {
              // The reading is the rule's own kind of the STORED score row (the trend for P1-A and
              // T80, the price composite for PC90), and it is ranked against the stored readings of
              // that kind of the bars before. A coin whose window cannot be read gets no
              // decision. Without the readings index (appendReadings false) the history is not
              // trusted, so every coin reads as a short history and nothing is entered.
              const historyTrusted = this.config.appendReadings !== false;
              const ruleKind: ReadingKind = rule.reading;
              const readingOfKind = (kind: ReadingKind, symbol: string): number | null =>
                kind === 'trend'
                  ? (trendBySymbol.get(symbol)?.value ?? null)
                  : (readingsBySymbol.get(symbol)?.kept.find((k) => k.kind === kind)?.value ?? null);
              const currentOf = (symbol: string): number | null => readingOfKind(ruleKind, symbol);
              // One read per coin, kind and window, shared by every book of the bar (a failed read too).
              const readWindow = async (symbol: string, kind: ReadingKind, fromBarT: number, logExtra: Record<string, unknown>) => {
                const memoKey = `${symbol}|${kind}|${fromBarT}`;
                let read = windowMemo.get(memoKey);
                if (read === undefined) {
                  try {
                    const rows = await this.deps.store.listReadingWindow({
                      symbol,
                      interval: this.config.interval,
                      kind,
                      scorerVersion: SCORER_CONFIG_VERSION,
                      fromBarT,
                      toBarT: barT - barMs,
                    });
                    read = { ok: true, rows };
                  } catch (err) {
                    read = { ok: false };
                    this.log('error', { event: 'listReadingWindow_failed', book, symbol, barT, ...logExtra, error: String(err) });
                  }
                  windowMemo.set(memoKey, read);
                }
                return read;
              };
              const gateKind: ReadingKind | null = rule.gate !== undefined ? rule.gate.reading : null;
              const tailReadings: TailRuleReading[] = [];
              const trendReadings = new Map<string, number | null>();
              // Coins whose window could not be read: they read as no_score, and the row says why.
              const windowReadFailed: string[] = [];
              // A gated rule: coins whose gate window could not be read. They read as gate_missing,
              // and their exits are not touched (the gate decides entries only).
              const gateWindowReadFailed: string[] = [];
              for (const o of outcomes) {
                let reading = currentOf(o.symbol);
                let history: Array<{ barT: number; value: number }> = [];
                const fromBarT = barT - rule.lookbackBars * barMs;
                // Engine version 8: an episode rule judges each earlier bar on its own window, so it
                // reads episode.maxBars bars more. Every other use filters the rows by its own window.
                const historyFromBarT = rule.episode !== undefined ? fromBarT - rule.episode.maxBars * barMs : fromBarT;
                if (historyTrusted && reading !== null) {
                  const read = await readWindow(o.symbol, rule.reading, historyFromBarT, {});
                  if (read.ok) {
                    history = read.rows;
                  } else {
                    reading = null;
                    windowReadFailed.push(o.symbol);
                  }
                }
                let gate: TailRuleReading['gate'];
                if (gateKind !== null) {
                  let gateValue = readingOfKind(gateKind, o.symbol);
                  // Null: the gate window was not read (the audit row then says windowRead false).
                  let gateHistory: Array<{ barT: number; value: number }> | null = null;
                  if (historyTrusted && reading !== null && gateValue !== null) {
                    const read = await readWindow(o.symbol, gateKind, fromBarT, { gate: gateKind });
                    if (read.ok) {
                      gateHistory = read.rows;
                    } else {
                      gateValue = null;
                      gateWindowReadFailed.push(o.symbol);
                    }
                  }
                  gate = { reading: gateValue, history: gateHistory };
                }
                trendReadings.set(o.symbol, reading);
                tailReadings.push({ symbol: o.symbol, barT: o.barT, reading, history, ...(gate !== undefined ? { gate } : {}) });
              }
              const managed = rule.managed;
              // A managed book's information exits of this bar come first, so a close and an entry can
              // come from one bar.
              let infoDetail: InfoDetail[] | null = null;
              if (managed?.exitShift !== undefined) {
                const info = infoExits({
                  params: {
                    lookbackBars: rule.lookbackBars,
                    minReadings: rule.minReadings,
                    upperQ: rule.upperQ,
                    lowerQ: rule.lowerQ,
                    exitShift: managed.exitShift,
                  },
                  barT,
                  barMs,
                  readings: tailReadings.map((r) => ({
                    symbol: r.symbol,
                    reading: currentOf(r.symbol),
                    history: r.history,
                    windowReadFailed: windowReadFailed.includes(r.symbol),
                  })),
                  open: openAfterSteps.map((p) => ({
                    positionId: p.positionId,
                    symbol: p.symbol,
                    side: p.side,
                    exitPending: this.exitPendingFor(p.positionId),
                  })),
                });
                infoDetail = info.detail;
                for (const x of info.exits) {
                  const position = openAfterSteps.find((p) => p.positionId === x.positionId);
                  if (position !== undefined) {
                    await this.placeManagedExit(bookConfig, rule, position, x.reason, 'info', now, paused, killed, exec);
                  }
                }
              }
              // A coin whose position's exit rests is decided as if the position were gone: when it
              // signals again, the exit goes to market and the new entry follows (owner decision
              // 2026-11-18).
              const restingByCoin = new Map<string, PendingExit>();
              if (managed !== undefined) {
                for (const p of openAfterSteps) {
                  const x = this.pendingExitOf(p.positionId);
                  if (x !== null && x.cancelCause === null) restingByCoin.set(p.symbol, x);
                }
              }
              const tailDecision = tailEntries({
                config: rule,
                barT,
                now,
                readings: tailReadings,
                open: ruleOpenPositions.filter((p) => !restingByCoin.has(p.symbol)),
                pendingEntrySymbols: this.pendingOf(book).map((p) => p.symbol),
              });
              decision = tailDecision;
              let unitAudit: Record<string, unknown> | null = null;
              if (managed !== undefined) {
                const managedDecision = this.manageIntents({
                  book,
                  bookConfig,
                  rule,
                  managed,
                  decision: tailDecision,
                  units,
                  closeBySymbol,
                  restingByCoin,
                  barT,
                  barMs,
                  now,
                });
                decision = managedDecision.decision;
                stopPctBySymbol = managedDecision.stopPctBySymbol;
                unitAudit = managedDecision.unitAudit;
                for (const planned of managedDecision.reentries) {
                  await this.deps.store.appendAudit({
                    t: now,
                    kind: 'reentry_planned',
                    caller: 'engine',
                    engineVersion: this.config.engineVersion,
                    book,
                    symbol: planned.symbol,
                    detail: planned,
                  });
                }
              }
              readingBySymbol = trendReadings;
              const coins: TailDetail[] = tailDecision.detail;
              tailAudit = {
                reading: rule.reading,
                scorerVersion: SCORER_CONFIG_VERSION,
                lookbackBars: rule.lookbackBars,
                minReadings: rule.minReadings,
                upperQ: rule.upperQ,
                lowerQ: rule.lowerQ,
                historyTrusted,
                windowReadFailed,
                ...(gateKind !== null ? { gate: gateKind, gateWindowReadFailed } : {}),
                coins,
                ...(infoDetail !== null ? { exits: infoDetail } : {}),
                ...(unitAudit !== null ? { stopUnits: unitAudit } : {}),
              };
            } else if (rule.kind === 'flip') {
              // The direction is the SuperTrend direction of the STORED score row, the direction before
              // it the stored supertrend reading of the bar before, and the trend the stored row's
              // trend. Without the readings index (appendReadings false) the stored direction is not
              // trusted: no previous direction is read and nothing is entered.
              const historyTrusted = this.config.appendReadings !== false;
              const directionOf = (symbol: string): number | null =>
                readingsBySymbol.get(symbol)?.kept.find((k) => k.kind === 'supertrend')?.value ?? null;
              const flipReadings: FlipRuleReading[] = [];
              const trendValues = new Map<string, number | null>();
              // Coins whose previous direction could not be read: they read as no_direction.
              const previousReadFailed: string[] = [];
              // A bar evaluated too late to be entered needs no direction before: its exits read only
              // the bar's own direction.
              const enterable = now >= barT + barMs && now - (barT + barMs) <= rule.maxEntryDelayMs;
              for (const o of outcomes) {
                const direction = directionOf(o.symbol);
                const trend = trendBySymbol.get(o.symbol)?.value ?? null;
                let previous: number | null = null;
                if (historyTrusted && enterable && direction !== null) {
                  let read = previousDirectionMemo.get(o.symbol);
                  if (read === undefined) {
                    try {
                      const row = await this.deps.store.getReading({
                        symbol: o.symbol,
                        interval: this.config.interval,
                        kind: 'supertrend',
                        scorerVersion: SCORER_CONFIG_VERSION,
                        barT: barT - barMs,
                      });
                      read = { ok: true, value: row ? row.value : null };
                    } catch (err) {
                      read = { ok: false };
                      this.log('error', { event: 'previousDirection_failed', book, symbol: o.symbol, barT, error: String(err) });
                    }
                    previousDirectionMemo.set(o.symbol, read);
                  }
                  if (read.ok) {
                    previous = read.value;
                  } else {
                    previousReadFailed.push(o.symbol);
                  }
                }
                trendValues.set(o.symbol, trend);
                flipReadings.push({ symbol: o.symbol, barT: o.barT, direction, previous, trend });
              }
              const managed = rule.managed;
              // A managed book's direction exits of this bar come first, so a close and an entry can
              // come from one bar. They need only the bar's own direction, never the one before.
              let exitDetail: DirectionDetail[] | null = null;
              if (managed?.exit === 'direction') {
                const turned = directionExits({
                  readings: outcomes.map((o) => ({ symbol: o.symbol, direction: directionOf(o.symbol) })),
                  open: openAfterSteps.map((p) => ({
                    positionId: p.positionId,
                    symbol: p.symbol,
                    side: p.side,
                    exitPending: this.exitPendingFor(p.positionId),
                  })),
                });
                exitDetail = turned.detail;
                for (const x of turned.exits) {
                  const position = openAfterSteps.find((p) => p.positionId === x.positionId);
                  if (position !== undefined) {
                    await this.placeManagedExit(bookConfig, rule, position, x.reason, 'info', now, paused, killed, exec);
                  }
                }
              }
              // As for a managed tail book: a coin whose exit rests is decided as if the position were gone.
              const restingByCoin = new Map<string, PendingExit>();
              if (managed !== undefined) {
                for (const p of openAfterSteps) {
                  const x = this.pendingExitOf(p.positionId);
                  if (x !== null && x.cancelCause === null) restingByCoin.set(p.symbol, x);
                }
              }
              const flipDecision = flipEntries({
                config: rule,
                barT,
                now,
                readings: flipReadings,
                open: ruleOpenPositions.filter((p) => !restingByCoin.has(p.symbol)),
                pendingEntrySymbols: this.pendingOf(book).map((p) => p.symbol),
              });
              decision = flipDecision;
              let unitAudit: Record<string, unknown> | null = null;
              if (managed !== undefined) {
                const managedDecision = this.manageIntents({
                  book,
                  bookConfig,
                  rule,
                  managed,
                  decision: flipDecision,
                  units,
                  closeBySymbol,
                  restingByCoin,
                  barT,
                  barMs,
                  now,
                });
                decision = managedDecision.decision;
                stopPctBySymbol = managedDecision.stopPctBySymbol;
                unitAudit = managedDecision.unitAudit;
                for (const planned of managedDecision.reentries) {
                  await this.deps.store.appendAudit({
                    t: now,
                    kind: 'reentry_planned',
                    caller: 'engine',
                    engineVersion: this.config.engineVersion,
                    book,
                    symbol: planned.symbol,
                    detail: planned,
                  });
                }
              }
              readingBySymbol = trendValues;
              flipAudit = {
                direction: 'supertrend',
                confirm: 'trend',
                scorerVersion: SCORER_CONFIG_VERSION,
                historyTrusted,
                previousReadFailed,
                coins: flipDecision.detail,
                ...(exitDetail !== null ? { exits: exitDetail } : {}),
                ...(unitAudit !== null ? { stopUnits: unitAudit } : {}),
              };
            } else {
              decision = controlEntries({
                config: rule,
                barT,
                now,
                scores: ruleScores,
                open: ruleOpenPositions,
                pendingEntrySymbols: this.pendingOf(book).map((p) => p.symbol),
              });
            }

            await this.deps.store.appendAudit({
              t: now,
              kind: 'evaluate',
              caller: 'engine',
              engineVersion: this.config.engineVersion,
              book,
              symbol: null,
              detail: {
                barT,
                ruleId: rule.ruleId,
                intents: decision.intents.length,
                skips: decision.skips,
                scores: outcomes.map((o) => ({
                  symbol: o.symbol,
                  score: readingBySymbol.get(o.symbol) ?? null,
                  status: o.status,
                  ...(o.status === 'skipped' ? { reason: o.reason } : {}),
                })),
                ...(tailAudit !== null ? { tail: tailAudit } : {}),
                ...(flipAudit !== null ? { flip: flipAudit } : {}),
              },
            });

            entriesCount += await this.placeEntries({
              bookConfig,
              rule,
              decision,
              openAfterSteps,
              closeBySymbol,
              stopPctBySymbol,
              now,
              paused,
              killed,
              exec,
            });
          } catch (err) {
            this.log('error', { event: 'book_entries_error', book, barT, error: String(err) });
          }
        }
      }

      // 8c2. The readings history: one reading of each kind per coin per bar (trend, price4, momentum,
      // supertrend), taken from the stored score row. It comes after the entries, so it delays no
      // order, and it is written for every bar that was scored, also when a kill arrived after the
      // scoring began. (A killed engine scores no bar, so a kill, like downtime, leaves a gap that the
      // seed script fills.) A reading is never overwritten: one that exists and differs is reported.
      // A failure here loses one reading and nothing else.
      for (const [symbol, row] of this.config.appendReadings === false ? [] : readingsBySymbol) {
        for (const reading of row.kept) {
          const readingKey = {
            symbol,
            interval: this.config.interval,
            kind: reading.kind,
            scorerVersion: SCORER_CONFIG_VERSION,
            barT,
          };
          try {
            const written = await this.deps.store.insertReading({
              ...readingKey,
              value: reading.value,
              source: 'engine',
              candles: row.candles,
              createdAt: now,
            });
            if (!written) {
              const existing = await this.deps.store.getReading(readingKey);
              if (existing && Math.abs(existing.value - reading.value) > READING_TOLERANCE) {
                this.log('error', {
                  event: 'reading_mismatch',
                  symbol,
                  barT,
                  kind: readingKey.kind,
                  stored: existing.value,
                  computed: reading.value,
                  storedSource: existing.source,
                });
                await this.deps.store.appendAudit({
                  t: now,
                  kind: 'reading_mismatch',
                  caller: 'engine',
                  engineVersion: this.config.engineVersion,
                  book: null,
                  symbol,
                  detail: {
                    barT,
                    kind: readingKey.kind,
                    scorerVersion: readingKey.scorerVersion,
                    stored: existing.value,
                    computed: reading.value,
                    storedSource: existing.source,
                  },
                });
              }
            }
          } catch (err) {
            this.log('error', { event: 'reading_step_failed', symbol, barT, kind: readingKey.kind, error: String(err) });
          }
        }
      }

      // 8d. The bar is finished for this process whatever happens to the state write. The stored
      // value never moves backwards (an old bar's late result must not undo a newer bar).
      this.evaluatedBarInMemory =
        this.evaluatedBarInMemory === null ? barT : Math.max(this.evaluatedBarInMemory, barT);
      evaluatedBarT = barT;
      if (state.lastEvaluatedBarT === null || barT > state.lastEvaluatedBarT) {
        try {
          await this.deps.store.patchEngineState({ lastEvaluatedBarT: barT });
        } catch (err) {
          this.pendingEvaluatedWrite = barT;
          this.log('error', { event: 'evaluated_write_failed', barT, error: String(err) });
        }
      }

      const scoredSymbols = outcomes
        .filter((o) => typeof ruleScoreBySymbol.get(o.symbol) === 'number')
        .map((o) => o.symbol);
      if (scoredSymbols.length > 0) {
        this.waitingSpotBars.push({
          barT,
          symbols: scoredSymbols,
          until: barT + barMs + this.config.spotScoreWindowMs,
          lastQueriedAt: now,
          setSymbols: new Set(),
        });
      }
    }

    // 9. Production scores
    const remainingWaitingBars: WaitingSpotBar[] = [];
    for (const item of this.waitingSpotBars) {
      if (now > item.until) {
        continue;
      }
      if (now - item.lastQueriedAt >= 60_000) {
        item.lastQueriedAt = now;
        try {
          const map = await this.deps.spotScores({ symbols: this.config.symbols, barT: item.barT });
          for (const [sym, score] of map) {
            if (item.symbols.includes(sym) && !item.setSymbols.has(sym)) {
              const ok = await this.deps.store.setScoreSpot(
                { symbol: sym, interval: this.config.interval, barT: item.barT, engineVersion: this.config.engineVersion },
                score
              );
              if (ok) {
                item.setSymbols.add(sym);
              }
            }
          }
        } catch (err) {
          this.log('error', { event: 'spotScores_error', barT: item.barT, error: String(err) });
        }
      }
      const allSet = item.symbols.every((s) => item.setSymbols.has(s));
      if (!allSet) {
        remainingWaitingBars.push(item);
      }
    }
    this.waitingSpotBars = remainingWaitingBars;

    // 10. Funding
    let fundingStarted = false;
    if (
      !this.fundingInFlight &&
      (this.lastFundingStartedAt === null || now - this.lastFundingStartedAt >= this.config.fundingEveryMs)
    ) {
      this.fundingInFlight = true;
      this.lastFundingStartedAt = now;
      fundingStarted = true;

      const allPositions: TraderPositionRecord[] = [];
      for (const b of this.config.books) {
        try {
          const open = await this.deps.store.listPositions({ book: b.book, status: 'open', limit: 1000 });
          const closed = await this.deps.store.listClosedPositions({
            book: b.book,
            fromMs: now - this.config.lateFundingWindowMs,
            toMs: now + 1,
          });
          allPositions.push(...open, ...closed);
        } catch (err) {
          this.log('error', { event: 'funding_list_positions_error', book: b.book, error: String(err) });
        }
      }

      const marks = new Map<string, number | null>();
      for (const sym of this.config.symbols) {
        marks.set(sym, markOf(this.quoteOf(sym), now, this.config.maxMarkAgeMs));
      }

      const p = accrueFunding(
        { positions: allPositions, marks, now },
        {
          store: this.deps.store,
          fetchFunding: this.deps.fetchFunding,
          sleep: this.deps.sleep,
          engineVersion: this.config.engineVersion,
        }
      )
        .then((res) => {
          this.log('info', {
            event: 'accrueFunding_settled',
            charged: res.charged,
            reconciled: res.reconciled,
            skippedNoMark: res.skippedNoMark,
            errorCount: res.errors.length,
          });
        })
        .catch((err) => {
          this.log('error', { event: 'accrueFunding_rejected', error: String(err) });
        })
        .finally(() => {
          this.fundingInFlight = false;
          this.fundingPromise = null;
        });
      this.fundingPromise = p;
    } else if (
      this.fundingInFlight &&
      this.lastFundingStartedAt !== null &&
      now - this.lastFundingStartedAt >= FUNDING_STUCK_AFTER_MS &&
      now - this.lastFundingStuckLogAt >= 60_000
    ) {
      this.lastFundingStuckLogAt = now;
      this.log('error', { event: 'accrueFunding_stuck', ageMs: now - this.lastFundingStartedAt });
    }

    return {
      now,
      killed,
      paused,
      marked,
      unmarked,
      liquidations: liquidationsCount,
      exits: exitsCount + makerExits + followed.exits,
      flattened: flattenedCount,
      entries: entriesCount + makerEntries + followed.entries + reentered,
      scoringStarted: scoringStartedBarT,
      evaluated: evaluatedBarT,
      fundingStarted,
    };
  }

  /**
   * Step 3b for one book: cancels its resting entries when it may not enter (kill, pause, a hit daily
   * loss stop, open plus resting notional above the gross exposure cap), and its resting exits on a
   * kill. An unmarked book keeps its entries: they can only fill on fresh quotes.
   */
  private guardPending(
    bookConfig: EngineBookConfig,
    view: BookView | undefined,
    now: number,
    paused: boolean,
    killed: boolean
  ): void {
    const book = bookConfig.book;
    const entries = [...this.pendingEntries.values()].filter((p) => p.book === book && p.cancelCause === null);
    if (entries.length > 0) {
      let cause: string | null = null;
      if (killed) {
        cause = 'kill';
      } else if (paused) {
        cause = 'pause';
      } else if (view !== undefined && view.ok) {
        const account = this.accounts.get(book)!;
        const resting = this.pendingOf(book).reduce((n, p) => n + p.notional, 0);
        if (
          dailyLossStopHit(
            { equity: view.account.equity, equityAtDayStart: account.equityAtDayStart, dayLowEquity: account.dayLowEquity },
            bookConfig.caps
          )
        ) {
          cause = 'daily loss stop';
        } else if (view.account.openNotional + resting > bookConfig.caps.maxGrossExposure * view.account.equity) {
          cause = 'exposure cap';
        }
      }
      if (cause !== null) {
        for (const p of entries) {
          p.cancelCause = cause;
          this.deps.broker.cancel(p.orderId, this.sendClock(now));
          this.log('info', { event: 'pending_entry_cancel', orderId: p.orderId, book, symbol: p.symbol, cause });
        }
      }
    }
    if (killed) {
      for (const x of [...this.pendingExits.values()]) {
        if (x.book === book) this.cancelExit(x, 'kill', now);
      }
    }
  }

  /** The book's open positions and a risk state built from them and the tick's quotes. */
  private async freshRiskState(
    bookConfig: EngineBookConfig,
    now: number,
    paused: boolean,
    killed: boolean
  ): Promise<{ riskState: RiskState; open: TraderPositionRecord[] }> {
    const book = bookConfig.book;
    const open = await this.deps.store.listPositions({ book, status: 'open', limit: 1000 });
    const realised = (await this.deps.store.sumRealised(book)).realisedPnl;
    const quotesMap = new Map<string, MarkQuote | null>();
    for (const pos of open) quotesMap.set(pos.symbol, this.quoteOf(pos.symbol));
    const view = viewBook({
      startBalance: bookConfig.startBalance,
      realisedClosed: realised,
      open,
      quotes: quotesMap,
      now,
      maxMarkAgeMs: this.config.maxMarkAgeMs,
    });
    const riskState = riskStateOf({
      view,
      account: this.accounts.get(book)!,
      pendingEntries: this.pendingOf(book),
      openSymbols: open.map((p) => p.symbol),
      paused,
      killed,
    });
    return { riskState, open };
  }

  /** Step 6b: the follow-ups the broker's events left, in order. Returns the entries and exits filled. */
  private async runFollowUps(
    now: number,
    paused: boolean,
    killed: boolean,
    exec: ExecDeps
  ): Promise<{ entries: number; exits: number }> {
    const work = this.followUps;
    this.followUps = [];
    let entries = 0;
    let exits = 0;
    for (const f of work) {
      try {
        if (f.kind === 'entry_fallback') {
          if (await this.entryFallback(f, now, paused, killed, exec)) entries++;
        } else if (await this.exitAfterLimit(f, now, killed, exec)) {
          exits++;
        }
      } catch (err) {
        this.log('error', { event: 'follow_up_error', kind: f.kind, orderId: f.pending.orderId, error: String(err) });
      }
    }
    return { entries, exits };
  }

  private async lostEntry(f: Extract<FollowUp, { kind: 'entry_fallback' }>, now: number, cause: string): Promise<void> {
    const p = f.pending;
    await this.deps.store.appendAudit({
      t: now,
      kind: 'entry_lost',
      caller: 'engine',
      engineVersion: this.config.engineVersion,
      book: p.book,
      symbol: p.symbol,
      detail: { orderId: f.replacesOrderId, symbol: p.symbol, signalBarT: p.intent.signalBarT, cause },
    });
  }

  /**
   * The market entry after a limit entry rested unfilled or was rejected: sized again from the current
   * equity, caps checked again, never at or after the fallback deadline. True when it filled.
   */
  private async entryFallback(
    f: Extract<FollowUp, { kind: 'entry_fallback' }>,
    now: number,
    paused: boolean,
    killed: boolean,
    exec: ExecDeps
  ): Promise<boolean> {
    const p = f.pending;
    if (now >= p.fallbackDeadline) {
      await this.lostEntry(f, now, 'fallback deadline passed');
      return false;
    }
    if (killed) {
      await this.lostEntry(f, now, 'kill');
      return false;
    }
    const bookConfig = this.config.books.find((b) => b.book === p.book);
    if (bookConfig === undefined) {
      await this.lostEntry(f, now, 'book not configured');
      return false;
    }
    const { riskState } = await this.freshRiskState(bookConfig, now, paused, killed);
    // The deadline counts at the moment the order would go out, not when the tick started.
    const sentAt = this.sendAt(p.symbol, now);
    if (sentAt >= p.fallbackDeadline) {
      await this.lostEntry(f, now, 'fallback deadline passed');
      return false;
    }
    const { result } = await executeEntry(
      {
        book: p.book,
        intent: { ...p.intent, orderType: 'market', reason: `${p.intent.reason}; ${f.why}` },
        riskState,
        caps: bookConfig.caps,
        sizeFraction: p.sizeFraction,
        margin: p.margin,
        filter: this.deps.filters().get(p.symbol),
        now,
        sentAt,
        caller: 'engine',
        replacesOrderId: f.replacesOrderId,
        stopPct: p.stopPct,
      },
      exec
    );
    if (result.status === 'filled') return true;
    await this.lostEntry(f, now, `market fallback ${result.status}: ${'reason' in result ? result.reason : result.detail}`);
    return false;
  }

  /**
   * The market close after a limit exit rested unfilled or was rejected (its trigger's reason), or after
   * a cancel asked by the protective stop (reason 'protective stop'). A flatten's cancel needs nothing
   * here: the open flatten request closes the position in step 5. True when it closed.
   */
  private async exitAfterLimit(
    f: Exclude<FollowUp, { kind: 'entry_fallback' }>,
    now: number,
    killed: boolean,
    exec: ExecDeps
  ): Promise<boolean> {
    const x = f.pending;
    if (f.kind === 'exit_after_cancel' && f.cause === 'flatten') return false;
    const isStop = f.kind === 'exit_after_cancel' && f.cause === 'stop';
    const isTarget = f.kind === 'exit_after_cancel' && f.cause === 'target';
    if (killed) {
      // Every rule exit is blocked while killed. A time stop fires again after the kill, an information
      // exit is lost, and a stop or a target is held past its level. A close for a new signal waits with its trigger.
      if (isStop) {
        this.log('error', { event: 'stop_blocked_by_kill', positionId: x.positionId, book: x.book });
      } else if (isTarget) {
        this.log('error', { event: 'target_blocked_by_kill', positionId: x.positionId, book: x.book });
      } else if (x.trigger === 'info') {
        await this.deps.store.appendAudit({
          t: now,
          kind: 'exit_lost',
          caller: 'engine',
          engineVersion: this.config.engineVersion,
          book: x.book,
          symbol: x.symbol,
          detail: { orderId: x.orderId, positionId: x.positionId, reason: x.reason, cause: 'kill' },
        });
      }
      return false;
    }
    const bookConfig = this.config.books.find((b) => b.book === x.book);
    if (bookConfig === undefined) return false;
    const { riskState, open } = await this.freshRiskState(bookConfig, now, false, killed);
    // Gone already: a fill inside the cancel latency, a liquidation, a flatten.
    const position = open.find((p) => p.positionId === x.positionId);
    if (position === undefined) return false;
    const riskOrder: RiskOrder = {
      role: 'exit',
      symbol: position.symbol,
      side: position.side === 'long' ? 'sell' : 'buy',
      qty: position.qty,
      position: { symbol: position.symbol, status: position.status, side: position.side, qty: position.qty, pendingExitQty: 0 },
    };
    const res = await executeExit(
      {
        position,
        riskOrder,
        riskState,
        caps: bookConfig.caps,
        filter: this.deps.filters().get(position.symbol),
        ruleId: x.ruleId,
        reason: isStop ? this.stopReasonOf(bookConfig, position) : isTarget ? TAKE_PROFIT_REASON : x.reason,
        now,
        sentAt: this.sendAt(position.symbol, now),
        caller: 'engine',
        replacesOrderId: f.kind === 'exit_after_cancel' ? x.orderId : f.replacesOrderId,
      },
      exec
    );
    if (res.status === 'closed') return true;
    // A close the venue refused for want of a fresh quote is tried again on the next tick.
    if (res.status === 'rejected') this.followUps.push(f);
    const lastLog = this.lastExitSkipLog.get(x.positionId) ?? -Infinity;
    if (now - lastLog >= 60_000) {
      this.log('warn', {
        event: 'exit_after_limit_not_closed',
        positionId: x.positionId,
        status: res.status,
        reason: 'reason' in res ? res.reason : undefined,
        detail: 'detail' in res ? res.detail : undefined,
      });
      this.lastExitSkipLog.set(x.positionId, now);
    }
    return false;
  }

  /**
   * A managed book's entry intents of one bar: the longer hold, a coin without a stop distance or with a
   * stop beyond its liquidation price skipped, and a coin whose position's exit rests turned into a
   * re-entry (its exit is cancelled for a market close, the entry follows at market).
   */
  private manageIntents(args: {
    book: TraderBook;
    bookConfig: EngineBookConfig;
    rule: TailRuleConfig | FlipRuleConfig;
    managed: ManagedPlan;
    decision: EntryDecision;
    units: StopUnitsResult | null;
    closeBySymbol: ReadonlyMap<string, number>;
    restingByCoin: ReadonlyMap<string, PendingExit>;
    barT: number;
    barMs: number;
    now: number;
  }): {
    decision: EntryDecision;
    stopPctBySymbol: Map<string, number | null>;
    unitAudit: Record<string, unknown> | null;
    reentries: Array<Record<string, unknown> & { symbol: string }>;
  } {
    const { book, bookConfig, rule, managed, decision, units, closeBySymbol, restingByCoin, barT, barMs, now } = args;
    const barClose = barT + barMs;
    const intents: EnterIntent[] = [];
    const skips = [...decision.skips];
    const stopPctBySymbol = new Map<string, number | null>();
    const reentries: Array<Record<string, unknown> & { symbol: string }> = [];
    for (const raw of decision.intents) {
      const intent =
        managed.maxHoldBars !== undefined ? { ...raw, timeStopAt: barClose + managed.maxHoldBars * barMs } : raw;
      let stopPct: number | null = null;
      if (managed.stopUnits !== undefined) {
        const unit = units?.units.get(intent.symbol) ?? null;
        if (unit === null) {
          skips.push({ symbol: intent.symbol, reason: 'no_stop_unit', score: intent.score });
          continue;
        }
        stopPct = unit.pct;
        const reference = closeBySymbol.get(intent.symbol);
        if (reference !== undefined) {
          const liq = liquidationPrice(intent.side, reference, bookConfig.margin);
          const stopAt = intent.side === 'long' ? reference * (1 - stopPct) : reference * (1 + stopPct);
          if (liq !== null && (intent.side === 'long' ? stopAt <= liq : stopAt >= liq)) {
            skips.push({ symbol: intent.symbol, reason: 'stop_beyond_liquidation', score: intent.score });
            continue;
          }
        }
      }
      const resting = restingByCoin.get(intent.symbol);
      if (resting !== undefined) {
        this.cancelExit(resting, 'signal', now);
        this.reentries.set(resting.positionId, {
          book,
          intent,
          stopPct,
          deadline: barClose + rule.maxEntryDelayMs,
          replacesOrderId: resting.orderId,
        });
        reentries.push({
          symbol: intent.symbol,
          positionId: resting.positionId,
          exitOrderId: resting.orderId,
          side: intent.side,
          signalBarT: intent.signalBarT,
        });
        continue;
      }
      intents.push(intent);
      stopPctBySymbol.set(intent.symbol, stopPct);
    }
    const unitAudit =
      managed.stopUnits !== undefined
        ? {
            units: Object.fromEntries([...(units?.units ?? new Map()).entries()].map(([s, u]) => [s, u === null ? null : u.pct])),
            missing: units === null ? 'no stop units for this bar' : units.missing,
          }
        : null;
    return { decision: { intents, skips }, stopPctBySymbol, unitAudit, reentries };
  }

  /**
   * A managed book's limit exit at the touch for one position (a time stop or an information exit),
   * recorded as pending. A refused placement is logged at most once a minute per position.
   */
  private async placeManagedExit(
    bookConfig: EngineBookConfig,
    rule: TailRuleConfig | FlipRuleConfig,
    position: TraderPositionRecord,
    reason: string,
    trigger: 'time' | 'info',
    now: number,
    paused: boolean,
    killed: boolean,
    exec: ExecDeps
  ): Promise<void> {
    const managed = rule.managed!;
    const { riskState } = await this.freshRiskState(bookConfig, now, paused, killed);
    const riskOrder: RiskOrder = {
      role: 'exit',
      symbol: position.symbol,
      side: position.side === 'long' ? 'sell' : 'buy',
      qty: position.qty,
      position: { symbol: position.symbol, status: position.status, side: position.side, qty: position.qty, pendingExitQty: 0 },
    };
    const sentAt = this.sendAt(position.symbol, now);
    const placed = await placeLimitExit(
      {
        position,
        riskOrder,
        riskState,
        caps: bookConfig.caps,
        filter: this.deps.filters().get(position.symbol),
        ruleId: rule.ruleId,
        reason,
        now,
        sentAt,
        caller: 'engine',
        restMs: managed.restMs,
      },
      exec
    );
    if (placed.status === 'resting') {
      this.pendingExits.set(placed.orderId, {
        orderId: placed.orderId,
        book: bookConfig.book,
        positionId: position.positionId,
        symbol: position.symbol,
        ruleId: rule.ruleId,
        reason,
        trigger,
        placedAt: sentAt,
        restMs: managed.restMs,
        cancelCause: null,
      });
      return;
    }
    // A time stop tries again on the next tick and goes to market once the rest has passed. An
    // information exit is decided once a bar: a refused one is lost until the next close, and says so.
    if (trigger === 'info') {
      await this.deps.store.appendAudit({
        t: now,
        kind: 'exit_lost',
        caller: 'engine',
        engineVersion: this.config.engineVersion,
        book: bookConfig.book,
        symbol: position.symbol,
        detail: { orderId: null, positionId: position.positionId, reason, cause: `limit exit ${placed.status}: ${placed.reason}` },
      });
    }
    const lastLog = this.lastExitSkipLog.get(position.positionId) ?? -Infinity;
    if (now - lastLog >= 60_000) {
      this.log('warn', { event: 'limit_exit_not_placed', positionId: position.positionId, trigger, status: placed.status, reason: placed.reason });
      this.lastExitSkipLog.set(position.positionId, now);
    }
  }

  /**
   * The re-entries of managed books whose earlier position of the coin has closed: a market entry, sized
   * again, never after the signal bar close plus maxEntryDelayMs. While the position is still closing
   * the re-entry waits. Returns the entries filled.
   */
  private async runReentries(now: number, paused: boolean, killed: boolean, exec: ExecDeps): Promise<number> {
    let filled = 0;
    for (const [positionId, r] of [...this.reentries]) {
      const lost = async (cause: string): Promise<void> => {
        this.reentries.delete(positionId);
        await this.deps.store.appendAudit({
          t: now,
          kind: 'entry_lost',
          caller: 'engine',
          engineVersion: this.config.engineVersion,
          book: r.book,
          symbol: r.intent.symbol,
          detail: { orderId: null, symbol: r.intent.symbol, signalBarT: r.intent.signalBarT, cause },
        });
      };
      try {
        if (killed) {
          await lost('kill');
          continue;
        }
        if (now > r.deadline) {
          await lost('re-entry deadline passed');
          continue;
        }
        const bookConfig = this.config.books.find((b) => b.book === r.book);
        if (bookConfig === undefined || bookConfig.rule === null) {
          await lost('book not configured');
          continue;
        }
        const { riskState, open } = await this.freshRiskState(bookConfig, now, paused, killed);
        if (open.some((p) => p.positionId === positionId)) continue;
        this.reentries.delete(positionId);
        // The deadline counts at the moment the order would go out, not when the tick started.
        const sentAt = this.sendAt(r.intent.symbol, now);
        if (sentAt > r.deadline) {
          await lost('re-entry deadline passed');
          continue;
        }
        const { result } = await executeEntry(
          {
            book: r.book,
            intent: { ...r.intent, orderType: 'market', reason: `${r.intent.reason}${REENTRY_REASON_SUFFIX}` },
            riskState,
            caps: bookConfig.caps,
            sizeFraction: bookConfig.rule.sizeFraction,
            margin: bookConfig.margin,
            filter: this.deps.filters().get(r.intent.symbol),
            now,
            sentAt,
            caller: 'engine',
            stopPct: r.stopPct,
          },
          exec
        );
        if (result.status === 'filled') {
          filled++;
        } else {
          await lost(`market re-entry ${result.status}: ${'reason' in result ? result.reason : result.detail}`);
        }
      } catch (err) {
        this.log('error', { event: 'reentry_error', positionId, error: String(err) });
      }
    }
    return filled;
  }

  /** The exit reason of a stop that fired: 'trailing stop' once the book's trail had moved it, else 'protective stop'. */
  private stopReasonOf(bookConfig: EngineBookConfig, position: TraderPositionRecord | undefined): string {
    const rule = bookConfig.rule;
    const trail = rule !== null && (rule.kind === 'tail' || rule.kind === 'flip') ? rule.managed?.trail : undefined;
    return trail !== undefined && trailIsActive(position, trail) ? TRAILING_STOP_REASON : PROTECTIVE_STOP_REASON;
  }

  /**
   * Engine version 8, a trailing book: moves the stop of each open position that a fresh quote lets
   * move, stores it on the position, and returns the positions as they stand afterwards. A stop is
   * only ever tightened (trailStops). The trail state of a position is created here on the first
   * pass after its fill, from its entry price and its entry stop. Nothing is written for a position
   * whose stop did not move, and a failed write leaves the stored stop in force.
   */
  private async trailBook(args: {
    book: TraderBook;
    positions: TraderPositionRecord[];
    plan: TrailPlan;
    stopUnits: number;
    now: number;
  }): Promise<TraderPositionRecord[]> {
    const { book, plan, stopUnits, now } = args;
    const out = [...args.positions];
    const watches: TrailWatch[] = [];
    const unstored = new Set<string>();
    for (const p of args.positions) {
      const stop = p.exitPlan.stopPrice;
      if (stop === null || !Number.isFinite(stop)) continue;
      let trail = p.exitPlan.trail ?? null;
      if (trail === null) {
        try {
          trail = initialTrail({ fillPrice: p.entryPrice, stopPrice: stop, stopUnits });
        } catch {
          continue;
        }
        unstored.add(p.positionId);
      }
      const x = this.pendingExitOf(p.positionId);
      watches.push({
        positionId: p.positionId,
        symbol: p.symbol,
        side: p.side,
        entryPrice: p.entryPrice,
        stopPrice: stop,
        trail,
        exitPending:
          (x !== null && x.cancelCause !== null) ||
          this.followUps.some((f) => f.kind !== 'entry_fallback' && f.pending.positionId === p.positionId),
      });
    }
    const moves = new Map(
      trailStops({
        open: watches,
        plan,
        quote: (symbol) => this.quoteOf(symbol),
        tickOf: (symbol) => this.deps.filters().get(symbol)?.tickSize,
        now,
        maxMarkAgeMs: this.config.maxMarkAgeMs,
      }).map((m) => [m.positionId, m] as const)
    );
    for (const w of watches) {
      const move = moves.get(w.positionId);
      const stopMoved = move !== undefined && move.stopMoved;
      if (!stopMoved && !unstored.has(w.positionId)) continue;
      const idx = out.findIndex((p) => p.positionId === w.positionId);
      const position = out[idx];
      const exitPlan: TraderExitPlan = {
        ...position.exitPlan,
        stopPrice: move !== undefined ? move.stopPrice : w.stopPrice,
        trail: { unit: w.trail.unit, best: move !== undefined ? move.best : w.trail.best },
      };
      try {
        const stored = await this.deps.store.updateOpenPosition(position.positionId, { exitPlan });
        if (!stored) continue;
        const wasActive = trailIsActive(position, plan);
        out[idx] = { ...position, exitPlan };
        if (stopMoved && !wasActive) {
          // Once per position: the moment its trail took over from the entry stop. A failed audit
          // write is its own log line: the stop has moved.
          try {
            await this.deps.store.appendAudit({
            t: now,
            kind: 'stop_trail_started',
            caller: 'engine',
            engineVersion: this.config.engineVersion,
            book,
            symbol: position.symbol,
            detail: { positionId: position.positionId, entryStop: w.stopPrice, stopPrice: exitPlan.stopPrice, best: exitPlan.trail!.best, unit: w.trail.unit },
            });
          } catch (err) {
            this.log('error', { event: 'trail_audit_error', book, positionId: position.positionId, error: String(err) });
          }
        }
      } catch (err) {
        const lastLog = this.lastExitSkipLog.get(`trail:${position.positionId}`) ?? -Infinity;
        if (now - lastLog >= 60_000) {
          this.log('error', { event: 'trail_store_error', book, positionId: position.positionId, error: String(err) });
          this.lastExitSkipLog.set(`trail:${position.positionId}`, now);
        }
      }
    }
    return out;
  }

  /** Step 6 for one rule book: the rule's exits of the positions still open after steps 4 and 5. Returns the number closed. */
  private async exitBook(args: {
    bookConfig: EngineBookConfig;
    rule: BookRuleConfig;
    view: BookView | undefined;
    stillOpen: TraderPositionRecord[];
    now: number;
    paused: boolean;
    killed: boolean;
    exec: ExecDeps;
  }): Promise<number> {
    const { bookConfig, rule, view, stillOpen, now, paused, killed, exec } = args;
    const book = bookConfig.book;
    const account = this.accounts.get(book)!;
    const managed = rule.kind === 'tail' || rule.kind === 'flip' ? rule.managed : undefined;
    let exits = 0;

    // The protective stop comes before the time stop. A resting exit of the position is cancelled
    // first, and its market stop follows in step 6b once the cancel has landed: never two exits for
    // one position. A position whose close is already on its way is left alone.
    const stopped = new Set<string>();
    if (managed?.stopUnits !== undefined && (rule.kind === 'tail' || rule.kind === 'flip')) {
      // Engine version 8: a trailing book moves its stops first, so the stop check below judges
      // each stop where it stands now.
      const watched =
        managed.trail !== undefined
          ? await this.trailBook({ book, positions: stillOpen, plan: managed.trail, stopUnits: managed.stopUnits, now })
          : stillOpen;
      const hits = stopExits({
        open: watched.map((p) => {
          const x = this.pendingExitOf(p.positionId);
          return {
            positionId: p.positionId,
            symbol: p.symbol,
            side: p.side,
            stopPrice: p.exitPlan.stopPrice,
            exitPending:
              (x !== null && x.cancelCause !== null) ||
              this.followUps.some((f) => f.kind !== 'entry_fallback' && f.pending.positionId === p.positionId),
          };
        }),
        quote: (symbol) => this.quoteOf(symbol),
        now,
        maxMarkAgeMs: this.config.maxMarkAgeMs,
      });
      for (const hit of hits) {
        stopped.add(hit.positionId);
        const resting = this.pendingExitOf(hit.positionId);
        if (resting !== null) {
          this.cancelExit(resting, 'stop', now);
          continue;
        }
        const position = stillOpen.find((p) => p.positionId === hit.positionId)!;
        try {
          const res = await executeExit(
            {
              position,
              riskOrder: {
                role: 'exit',
                symbol: position.symbol,
                side: position.side === 'long' ? 'sell' : 'buy',
                qty: position.qty,
                position: { symbol: position.symbol, status: position.status, side: position.side, qty: position.qty, pendingExitQty: 0 },
              },
              riskState: riskStateOf({
                view: view ?? { ok: false, reason: 'no_mark', missing: [] },
                account,
                pendingEntries: this.pendingOf(book),
                openSymbols: stillOpen.map((p) => p.symbol),
                paused,
                killed,
              }),
              caps: bookConfig.caps,
              filter: this.deps.filters().get(position.symbol),
              ruleId: rule.ruleId,
              reason: this.stopReasonOf(bookConfig, watched.find((w) => w.positionId === hit.positionId)),
              now,
              sentAt: this.sendAt(position.symbol, now),
              caller: 'engine',
            },
            exec
          );
          if (res.status === 'closed') {
            exits++;
          } else {
            const lastLog = this.lastExitSkipLog.get(position.positionId) ?? -Infinity;
            if (now - lastLog >= 60_000) {
              this.log('warn', { event: 'stop_exit_not_closed', positionId: position.positionId, status: res.status });
              this.lastExitSkipLog.set(position.positionId, now);
            }
          }
        } catch (err) {
          this.log('error', { event: 'stop_exit_error', positionId: position.positionId, error: String(err) });
        }
      }
    }

    // Engine version 9: the take-profit comes right after the stop. A position the stop fired on this
    // tick is not looked at (the stop wins a tie). A resting limit exit is cancelled first and its market
    // close follows in step 6b, as for a stop: never two exits for one position.
    if (managed?.target !== undefined) {
      const targetHits = targetExits({
        open: stillOpen
          .filter((p) => !stopped.has(p.positionId))
          .map((p) => {
            const x = this.pendingExitOf(p.positionId);
            return {
              positionId: p.positionId,
              symbol: p.symbol,
              side: p.side,
              targetPrice: p.exitPlan.targetPrice,
              exitPending:
                (x !== null && x.cancelCause !== null) ||
                this.followUps.some((f) => f.kind !== 'entry_fallback' && f.pending.positionId === p.positionId),
            };
          }),
        quote: (symbol) => this.quoteOf(symbol),
        now,
        maxMarkAgeMs: this.config.maxMarkAgeMs,
      });
      for (const hit of targetHits) {
        stopped.add(hit.positionId);
        const resting = this.pendingExitOf(hit.positionId);
        if (resting !== null) {
          this.cancelExit(resting, 'target', now);
          continue;
        }
        const position = stillOpen.find((p) => p.positionId === hit.positionId)!;
        try {
          const res = await executeExit(
            {
              position,
              riskOrder: {
                role: 'exit',
                symbol: position.symbol,
                side: position.side === 'long' ? 'sell' : 'buy',
                qty: position.qty,
                position: { symbol: position.symbol, status: position.status, side: position.side, qty: position.qty, pendingExitQty: 0 },
              },
              riskState: riskStateOf({
                view: view ?? { ok: false, reason: 'no_mark', missing: [] },
                account,
                pendingEntries: this.pendingOf(book),
                openSymbols: stillOpen.map((p) => p.symbol),
                paused,
                killed,
              }),
              caps: bookConfig.caps,
              filter: this.deps.filters().get(position.symbol),
              ruleId: rule.ruleId,
              reason: TAKE_PROFIT_REASON,
              now,
              sentAt: this.sendAt(position.symbol, now),
              caller: 'engine',
            },
            exec
          );
          if (res.status === 'closed') {
            exits++;
          } else {
            const lastLog = this.lastExitSkipLog.get(position.positionId) ?? -Infinity;
            if (now - lastLog >= 60_000) {
              this.log('warn', { event: 'target_exit_not_closed', positionId: position.positionId, status: res.status });
              this.lastExitSkipLog.set(position.positionId, now);
            }
          }
        } catch (err) {
          this.log('error', { event: 'target_exit_error', positionId: position.positionId, error: String(err) });
        }
      }
    }

    const ruleOpenList: RuleOpenPosition[] = stillOpen.filter((p) => !stopped.has(p.positionId)).map((p) => ({
      positionId: p.positionId,
      symbol: p.symbol,
      side: p.side,
      timeStopAt: p.exitPlan.timeStopAt,
      exitPending: this.exitPendingFor(p.positionId),
    }));

    const intents = controlExits({ config: rule, now, open: ruleOpenList });

    const riskState = riskStateOf({
      view: view ?? { ok: false, reason: 'no_mark', missing: [] },
      account,
      pendingEntries: this.pendingOf(book),
      openSymbols: stillOpen.map((p) => p.symbol),
      paused,
      killed,
    });

    for (const intent of intents) {
      const position = stillOpen.find((p) => p.positionId === intent.positionId);
      if (!position) continue;

      const riskOrder: RiskOrder = {
        role: 'exit',
        symbol: intent.symbol,
        side: position.side === 'long' ? 'sell' : 'buy',
        qty: position.qty,
        position: {
          symbol: position.symbol,
          status: position.status,
          side: position.side,
          qty: position.qty,
          pendingExitQty: 0,
        },
      };

      try {
        // A managed book exits a time stop by a post-only limit at the touch. Once the rest has run out
        // since the time stop (an order lost to a restart, no quote to place one), it goes to market.
        const timeStopAt = position.exitPlan.timeStopAt;
        if (managed !== undefined && timeStopAt !== null && now - timeStopAt < managed.restMs && (rule.kind === 'tail' || rule.kind === 'flip')) {
          await this.placeManagedExit(bookConfig, rule, position, intent.reason, 'time', now, paused, killed, exec);
          continue;
        }
        const res = await executeExit(
          {
            position,
            riskOrder,
            riskState,
            caps: bookConfig.caps,
            filter: this.deps.filters().get(intent.symbol),
            ruleId: intent.ruleId,
            reason: intent.reason,
            now,
            sentAt: this.sendAt(intent.symbol, now),
            caller: 'engine',
          },
          exec
        );
        if (res.status === 'closed') {
          exits++;
        } else if (res.status === 'rejected' || res.status === 'skipped') {
          const lastLog = this.lastExitSkipLog.get(position.positionId) ?? -Infinity;
          if (now - lastLog >= 60_000) {
            this.log('warn', {
              event: 'exit_rejected_or_skipped',
              positionId: position.positionId,
              status: res.status,
              reason: 'reason' in res ? res.reason : undefined,
              detail: 'detail' in res ? res.detail : undefined,
            });
            this.lastExitSkipLog.set(position.positionId, now);
          }
        }
      } catch (err) {
        this.log('error', { event: 'rule_exit_error', positionId: position.positionId, error: String(err) });
      }
    }
    return exits;
  }

  /** Step 8c for one rule book: places the decision's entries in order. Returns the number filled. */
  private async placeEntries(args: {
    bookConfig: EngineBookConfig;
    rule: BookRuleConfig;
    decision: EntryDecision;
    openAfterSteps: TraderPositionRecord[];
    /** The signal bar's close by coin: the reference price of a managed book's limit entry. */
    closeBySymbol: ReadonlyMap<string, number>;
    /** The protective stop distance of each entry of a managed book, by coin. */
    stopPctBySymbol: ReadonlyMap<string, number | null>;
    now: number;
    paused: boolean;
    killed: boolean;
    exec: ExecDeps;
  }): Promise<number> {
    const { bookConfig, rule, decision, openAfterSteps, closeBySymbol, stopPctBySymbol, now, paused, killed, exec } = args;
    const managed = rule.kind === 'tail' || rule.kind === 'flip' ? rule.managed : undefined;
    const book = bookConfig.book;
    let entries = 0;
    // Rebuild view for first riskState, from the tick's quote snapshot
    const realised = (await this.deps.store.sumRealised(book)).realisedPnl;
    const quotesMap = new Map<string, MarkQuote | null>();
    for (const pos of openAfterSteps) {
      quotesMap.set(pos.symbol, this.quoteOf(pos.symbol));
    }
    const rebuiltView = viewBook({
      startBalance: bookConfig.startBalance,
      realisedClosed: realised,
      open: openAfterSteps,
      quotes: quotesMap,
      now,
      maxMarkAgeMs: this.config.maxMarkAgeMs,
    });

    let currentRiskState = riskStateOf({
      view: rebuiltView,
      account: this.accounts.get(book)!,
      pendingEntries: this.pendingOf(book),
      openSymbols: openAfterSteps.map((p) => p.symbol),
      paused,
      killed,
    });

    for (const intent of decision.intents) {
      try {
        if (managed !== undefined) {
          // A post-only limit at the signal bar's close. It rests restMs, then a market order replaces it.
          const filter = this.deps.filters().get(intent.symbol);
          const sentAt = this.sendAt(intent.symbol, now);
          const { result, riskState: nextRiskState } = await placeLimitEntry(
            {
              book,
              intent,
              referencePrice: closeBySymbol.get(intent.symbol) ?? Number.NaN,
              riskState: currentRiskState,
              caps: bookConfig.caps,
              sizeFraction: rule.sizeFraction,
              margin: bookConfig.margin,
              filter,
              now,
              sentAt,
              caller: 'engine',
              restMs: managed.restMs,
            },
            exec
          );
          currentRiskState = nextRiskState;
          if (result.status === 'resting' && filter !== undefined) {
            this.pendingEntries.set(result.orderId, {
              orderId: result.orderId,
              book,
              symbol: intent.symbol,
              intent,
              notional: result.notional,
              margin: bookConfig.margin,
              tickSize: filter.tickSize,
              stopPct: stopPctBySymbol.get(intent.symbol) ?? null,
              sizeFraction: rule.sizeFraction,
              placedAt: sentAt,
              restMs: managed.restMs,
              fallbackDeadline:
                intent.signalBarT + intervalToMs(this.config.interval) + rule.maxEntryDelayMs + managed.restMs,
              cancelCause: null,
            });
          }
          continue;
        }
        const { result, riskState: nextRiskState } = await executeEntry(
          {
            book,
            intent,
            riskState: currentRiskState,
            caps: bookConfig.caps,
            sizeFraction: rule.sizeFraction,
            margin: bookConfig.margin,
            filter: this.deps.filters().get(intent.symbol),
            now,
            sentAt: this.sendAt(intent.symbol, now),
            caller: 'engine',
          },
          exec
        );
        currentRiskState = nextRiskState;
        if (result.status === 'filled') {
          entries++;
        }
      } catch (err) {
        // The position may have been written while the new risk state was lost, so the
        // book's remaining intents of this bar are not placed.
        const message = err instanceof Error ? err.message : String(err);
        this.log('error', { event: 'executeEntry_throw', book, symbol: intent.symbol, error: message });
        try {
          await this.deps.store.appendAudit({
            t: now,
            kind: 'entry_error',
            caller: 'engine',
            engineVersion: this.config.engineVersion,
            book,
            symbol: intent.symbol,
            detail: { message },
          });
        } catch (auditErr) {
          this.log('error', { event: 'entry_error_audit_failed', book, error: String(auditErr) });
        }
        break;
      }
    }
    return entries;
  }

  /**
   * Gives the lease back on a clean stop. Call it after the loop has stopped and idle() has settled.
   * False when this engine never took the lease or has lost it (nothing is written then).
   * After it, tick() throws 'tick called before start'.
   */
  async release(): Promise<boolean> {
    if (!this.leaseHeld || this.leaseLost) {
      return false;
    }
    this.leaseHeld = false;
    this.started = false;
    return this.deps.store.releaseEngineLease({
      owner: this.deps.instanceId,
      heartbeatAt: this.lastHeartbeatAt,
    });
  }

  /** Settles once a start in flight and the background scoring and funding passes have settled. Never rejects. */
  async idle(): Promise<void> {
    const promises: Array<Promise<unknown>> = [];
    if (this.startPromise) {
      promises.push(this.startPromise.catch(() => {}));
    }
    if (this.scoringPromise) {
      promises.push(this.scoringPromise.catch(() => {}));
    }
    if (this.fundingPromise) {
      promises.push(this.fundingPromise.catch(() => {}));
    }
    await Promise.all(promises);
  }
}

/** True once a position's stored best price is at least the plan's activation distance in its favour. */
export function trailIsActive(
  position: Pick<TraderPositionRecord, 'side' | 'entryPrice' | 'exitPlan'> | undefined,
  plan: TrailPlan
): boolean {
  const trail = position?.exitPlan.trail;
  if (position === undefined || trail === undefined || trail === null) return false;
  const favour = position.side === 'long' ? trail.best - position.entryPrice : position.entryPrice - trail.best;
  return favour >= plan.activateUnits * trail.unit - 1e-9 * trail.unit;
}
