import type { OHLCV } from '@/types/market';
import type {
  TraderOrderRecord,
  TraderPositionRecord,
  TraderScoreRecord,
} from '@/lib/trader/types';
import type { TraderDemoOrderRecord } from '@/lib/trader/demo/types';
import { LIVE_BOOKS, LIVE_VENUES, type LiveOrderRecord, type LiveTradeRecord, type LiveVenue } from '@/lib/trader/live/types';
import { liveTradeFigures } from '@/lib/trader/live/figures';
import {
  EMPTY_SIGNAL_TOUCHES,
  SIGNAL_MODES,
  type SignalClose,
  type SignalConfig,
  type SignalEntryKind,
  type SignalManaged,
  type SignalMode,
  type SignalPostKind,
  type SignalPostStatus,
  type SignalReasons,
  type SignalRule,
  type SignalSide,
  type TraderSignalPostRecord,
  type TraderSignalRecord,
  POSTING_RULES,
  signalRuleOf,
} from './types';
import { computeSignalLevels } from './levels';
import { classifyLateness, fillGapBps, grossMovePct, signalSide } from './plan';
import { applyTouches } from './touches';
import { summariseSignals } from './record';
import {
  formatCloseMessage,
  formatDemoEntryMessage,
  formatFollowerCloseMessage,
  formatFollowerEntryMessage,
  formatFollowerSkipMessage,
  formatLegendMessage,
  formatSignalMessage,
  formatTouchMessage,
} from './format';
import { isTelegramRefusal } from './telegram';
import { REENTRY_REASON_SUFFIX } from '@/lib/trader/rules';

export const SIGNAL_BAR_INTERVAL = '4h';
export const SIGNAL_BAR_MS = 14_400_000;
export const TRACK_PAGE = 99;
export const MAX_TRACK_PAGES_PER_TICK = 5;
export const RESENT_LINE = 'Resent: the first send timed out, this may be a duplicate.';
export const CREDENTIALS_RETRY_MS = 300_000;
/** A signal's 4h bars are asked for again this long after a try that gave no levels. */
export const LEVELS_RETRY_EVERY_MS = 20_000;
/** A position without its entry order is left for a later pass while it is younger than this. */
export const ENTRY_ORDER_WAIT_MS = 60_000;
/** After any failed bar read no bar is read at all for this long, whatever the signal. */
export const BARS_BACKOFF_MS = 15_000;

/** The last line of a signal message that waited longer than `lateAfterMs` between its creation and its send. */
export function delayedLine(minutes: number): string {
  return `Delayed: this message waited ${minutes} min before it was sent.`;
}

const INSTANCE_ID_PATTERN = /^[A-Za-z0-9-]{8,64}$/;
/** The legend of the posting rules (POSTING_RULES, since 2026-11-24 five of the eleven), built from the rules. A channel that got an older legend gets this one too. */
export const LEGEND_KEY = 'legend:v12';
/** Keys of the legends before it. */
export const OLDER_LEGEND_KEYS: readonly string[] = ['legend:v1', 'legend:v2', 'legend:v3', 'legend:v4', 'legend:v5', 'legend:v6', 'legend:v7', 'legend:v8', 'legend:v9', 'legend:v10', 'legend:v11'];
export { REENTRY_REASON_SUFFIX };

/** End reasons of a follower trade that says nothing in the channel: the follower never meant to follow it. */
const SILENT_FOLLOWER_END_REASONS: readonly string[] = ['stale', 'closed_before_entry', 'disabled'];

/** The engine closes a position a moment before it writes the exit order. A managed close waits this long after the exit for that row. */
export const EXIT_ORDER_WAIT_MS = 60_000;

/** How a managed book's entry order filled. No order found: unknown. */
export function entryKindOf(order: TraderOrderRecord | null): SignalEntryKind {
  if (order === null) {
    return 'unknown';
  }
  if (order.type === 'limit') {
    return 'limit';
  }
  if (order.replacesOrderId !== null && order.replacesOrderId !== undefined) {
    return 'fallback';
  }
  if (typeof order.reason === 'string' && order.reason.endsWith(REENTRY_REASON_SUFFIX)) {
    return 'reentry';
  }
  return 'market';
}

/** How a managed book's exit order filled: a limit at the touch, or any other order as a market one. No order: null. */
export function exitKindOf(order: TraderOrderRecord | null): 'limit' | 'market' | null {
  if (order === null) {
    return null;
  }
  return order.type === 'limit' ? 'limit' : 'market';
}

function errorText(err: unknown): string {
  return (err instanceof Error ? err.message : String(err)).slice(0, 300);
}

/** The average price of a demo row that filled, or null. */
function filledAvg(row: TraderDemoOrderRecord | null): number | null {
  if (
    row !== null &&
    (row.status === 'filled' || row.status === 'partial') &&
    typeof row.avgPrice === 'number' &&
    Number.isFinite(row.avgPrice) &&
    row.avgPrice > 0
  ) {
    return row.avgPrice;
  }
  return null;
}

/** The exit of a position that is closed with a usable time and price, or null. */
function closedExit(position: TraderPositionRecord | null): { exitT: number; exitPrice: number } | null {
  if (
    position !== null &&
    position.status === 'closed' &&
    typeof position.exitT === 'number' &&
    Number.isFinite(position.exitT) &&
    typeof position.exitPrice === 'number' &&
    Number.isFinite(position.exitPrice) &&
    position.exitPrice > 0
  ) {
    return { exitT: position.exitT, exitPrice: position.exitPrice };
  }
  return null;
}

/** What the notifier needs from Telegram. TelegramClient satisfies it. */
export interface SignalSender {
  sendMessage(args: { text: string; replyToMessageId?: number; silent?: boolean }): Promise<{ messageId: number }>;
  pinMessage(messageId: number, options?: { silent?: boolean }): Promise<void>;
}

export interface NotifierStore {
  /** Positions of every book in SIGNAL_RULES entered at or after fromMs, open or closed. */
  listPaperPositions(q: { fromMs: number }): Promise<TraderPositionRecord[]>;
  getPaperPosition(positionId: string): Promise<TraderPositionRecord | null>;
  /** The entry or the exit order of a position, in the position's own book, or null. */
  findPaperOrder(q: {
    book: string;
    positionId: string;
    symbol: string;
    role: 'entry' | 'exit';
  }): Promise<TraderOrderRecord | null>;
  getScore(key: { symbol: string; interval: string; barT: number; engineVersion: number }): Promise<TraderScoreRecord | null>;
  /** The demo follower's row of a paper order, or null. */
  getDemoOrder(paperOrderId: string): Promise<TraderDemoOrderRecord | null>;
  /** The leveraged follower's trade of a paper position on one venue (its trade id is the paper position id), or null. */
  getLiveTrade(venue: LiveVenue, tradeId: string): Promise<LiveTradeRecord | null>;
  /** The follower's order rows of one trade, oldest first. */
  listLiveOrdersOfTrade(venue: LiveVenue, tradeId: string): Promise<LiveOrderRecord[]>;
  // The signal store, under the same names and signatures as in './store':
  insertSignal: typeof import('./store').insertSignal;
  getSignalsByPositionIds: typeof import('./store').getSignalsByPositionIds;
  listUnfinishedSignals: typeof import('./store').listUnfinishedSignals;
  listClosedSignals: typeof import('./store').listClosedSignals;
  setSignalLevels: typeof import('./store').setSignalLevels;
  setSignalReasons: typeof import('./store').setSignalReasons;
  recordSignalTouches: typeof import('./store').recordSignalTouches;
  setSignalDemoFill: typeof import('./store').setSignalDemoFill;
  closeSignal: typeof import('./store').closeSignal;
  finishSignal: typeof import('./store').finishSignal;
  insertSignalPost: typeof import('./store').insertSignalPost;
  getSignalPost: typeof import('./store').getSignalPost;
  listDueSignalPosts: typeof import('./store').listDueSignalPosts;
  claimSignalPost: typeof import('./store').claimSignalPost;
  recordSignalPostSent: typeof import('./store').recordSignalPostSent;
  recordSignalPostOutcome: typeof import('./store').recordSignalPostOutcome;
  releaseStaleSignalPosts: typeof import('./store').releaseStaleSignalPosts;
  skipSignalPost: typeof import('./store').skipSignalPost;
  getSignalState: typeof import('./store').getSignalState;
  signalHeartbeat: typeof import('./store').signalHeartbeat;
  ensureSignalSince: typeof import('./store').ensureSignalSince;
  setSignalLegendMessageId: typeof import('./store').setSignalLegendMessageId;
  recordSignalSendOk: typeof import('./store').recordSignalSendOk;
  recordSignalError: typeof import('./store').recordSignalError;
}

export interface NotifierDeps {
  store: NotifierStore;
  /** Perpetual klines, oldest first, the forming bar last when present (fetchPerpKlinesOhlcv). */
  fetchBars: (symbol: string, interval: string, limit: number, startTime?: number, endTime?: number) => Promise<OHLCV[]>;
  /** Null in a dry run. */
  sender: SignalSender | null;
  /** The reasons of one signal, built for what its rule reads. Never throws (buildSignalReasons, buildTrendReasons, buildPrice4Reasons). */
  reasons: (args: {
    focus: SignalRule['reasonFocus'];
    symbol: string;
    side: SignalSide;
    signalBarT: number;
    now: number;
    engineReason: string | null;
    stored: Pick<TraderScoreRecord, 'score' | 'components'> | null;
  }) => Promise<SignalReasons>;
  /** Matches /^[A-Za-z0-9-]{8,64}$/. */
  instanceId: string;
  log: (event: string, data?: Record<string, unknown>) => void;
}

/**
 * Turns each position of the paper trader's rule books into messages: one signal, then replies.
 * Every message names its rule. Only the mirrored book's signals look at the demo venue, and each
 * close carries the record of its own rule.
 *
 * One pass (`tick`) does four things. The heartbeat. On the poll cadence: new positions become
 * signal rows, and every unfinished signal is brought forward (levels, reasons, the signal post,
 * the demo fill, the touches, the close). Then at most ONE message is sent.
 *
 * What the order of the writes guarantees: a post is inserted BEFORE the field that marks its
 * cause as handled, and its key says what it reports. So a pass that dies half way is repeated by
 * the next one without losing a reply and without creating a second one.
 */
export class SignalNotifier {
  readonly #config: SignalConfig;
  readonly #deps: NotifierDeps;
  #mode: SignalMode;
  #sinceT: number | null = null;
  #lastHeartbeatAt: number | null = null;
  #lastPollAt: number | null = null;
  #lastSendAt: number | null = null;
  /** No bar is read before this time (set by a failed read). */
  #barsRetryAt = 0;
  readonly #lastTrackAt = new Map<string, number>();
  readonly #lastLevelsTryAt = new Map<string, number>();
  /** True once this channel is known to have the current legend (or to need none). */
  #legendDone = false;
  /** Signals whose signal post is known to exist. */
  readonly #posted = new Set<string>();
  readonly #skippedPositions = new Set<string>();
  /** Keys of follower replies that are known to exist. */
  readonly #followerPosted = new Set<string>();
  /** Signals whose own close post is known to exist. */
  readonly #closePosted = new Set<string>();
  /** Follower trades whose close reply was given up on, logged once. */
  readonly #followerGaveUp = new Set<string>();

  constructor(config: SignalConfig, deps: NotifierDeps) {
    if (typeof deps?.instanceId !== 'string' || !INSTANCE_ID_PATTERN.test(deps.instanceId)) {
      throw new RangeError('instanceId must match /^[A-Za-z0-9-]{8,64}$/');
    }

    const configKeys: Array<keyof SignalConfig> = [
      'pollEveryMs',
      'lookbackMs',
      'lateAfterMs',
      'skipAfterMs',
      'levelBars',
      'levelsRetryForMs',
      'demoFillWaitMs',
      'followerEntryWaitMs',
      'followerResultWaitMs',
      'followerCloseHoldMs',
      'trackEveryMs',
      'sendGapMs',
      'unknownRetryMs',
      'claimStaleMs',
      'heartbeatEveryMs',
      'maxMessageChars',
    ];

    for (const key of configKeys) {
      const val = config[key];
      if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) {
        throw new RangeError(`config.${key} must be a finite number above 0`);
      }
    }

    this.#config = { ...config };
    this.#deps = deps;
    this.#mode = deps.sender === null ? 'dry_run' : 'live';
  }

  setMode(mode: SignalMode): void {
    if (!SIGNAL_MODES.includes(mode)) {
      throw new RangeError(`mode must be one of ${SIGNAL_MODES.join(', ')}`);
    }
    if (mode === 'live' && this.#deps.sender === null) {
      throw new RangeError('Cannot set mode to live with null sender');
    }
    this.#mode = mode;
  }

  getMode(): SignalMode {
    return this.#mode;
  }

  async tick(now: number): Promise<void> {
    if (typeof now !== 'number' || !Number.isFinite(now)) {
      throw new RangeError('now must be a finite number');
    }

    // The heartbeat. None with bad credentials, so the health line goes overdue.
    if (
      (this.#lastHeartbeatAt === null || now - this.#lastHeartbeatAt >= this.#config.heartbeatEveryMs) &&
      this.getMode() !== 'bad_credentials'
    ) {
      await this.#deps.store.signalHeartbeat({
        instanceId: this.#deps.instanceId,
        now,
        mode: this.getMode(),
      });
      this.#lastHeartbeatAt = now;
    }

    if (this.#sinceT === null) {
      this.#sinceT = await this.#deps.store.ensureSignalSince({ now });
    }

    if (this.#lastPollAt === null || now - this.#lastPollAt >= this.#config.pollEveryMs) {
      await this.#discover(now, this.#sinceT);
      await this.#follow(now);
      await this.#legend(now);
      // Set once the pass is through: one that a store error ended is repeated by the next tick.
      this.#lastPollAt = now;
    }

    await this.#send(now);
  }

  /** One bar read behind the shared backoff. Never throws. */
  async #readBars(
    now: number,
    what: { event: string; positionId: string },
    symbol: string,
    interval: string,
    limit: number,
    startTime?: number,
    endTime?: number
  ): Promise<OHLCV[] | 'backoff' | 'error'> {
    if (now < this.#barsRetryAt) {
      return 'backoff';
    }
    try {
      const bars = await this.#deps.fetchBars(symbol, interval, limit, startTime, endTime);
      return Array.isArray(bars) ? bars : [];
    } catch (err) {
      this.#barsRetryAt = now + BARS_BACKOFF_MS;
      this.#deps.log(what.event, { positionId: what.positionId, error: errorText(err) });
      return 'error';
    }
  }

  #newPost(
    now: number,
    q: {
      postKey: string;
      positionId: string | null;
      kind: SignalPostKind;
      text: string;
      replyToKey: string | null;
      status: SignalPostStatus;
    }
  ): TraderSignalPostRecord {
    return {
      ...q,
      notBefore: now,
      claimedBy: null,
      claimedAt: null,
      attempts: 0,
      messageId: null,
      sentAt: null,
      lastError: null,
      createdAt: now,
      updatedAt: now,
    };
  }

  /** The first status of a reply: there must be a signal message to reply to. */
  async #followUpStatus(positionId: string): Promise<SignalPostStatus> {
    if (this.getMode() === 'dry_run') {
      return 'dry';
    }
    const parent = await this.#deps.store.getSignalPost(`${positionId}:signal`);
    if (!parent || parent.status === 'dry' || parent.status === 'skipped_old' || parent.status === 'failed') {
      return 'skipped_old';
    }
    return 'pending';
  }

  /** New positions become signal rows. */
  async #discover(now: number, sinceT: number): Promise<void> {
    const positions = await this.#deps.store.listPaperPositions({
      fromMs: Math.max(sinceT, now - this.#config.lookbackMs),
    });
    positions.sort((a, b) => a.entryT - b.entryT);

    const existing = new Set<string>();
    for (let i = 0; i < positions.length; i += 1000) {
      const chunkIds = positions.slice(i, i + 1000).map((p) => p.positionId);
      const rows = await this.#deps.store.getSignalsByPositionIds(chunkIds);
      for (const row of rows) {
        existing.add(row.positionId);
      }
    }

    for (const position of positions) {
      if (existing.has(position.positionId) || position.entryT < sinceT) {
        continue;
      }

      const side = signalSide(position.side);
      if (side === null || !Number.isFinite(position.entryPrice) || position.entryPrice <= 0) {
        if (!this.#skippedPositions.has(position.positionId)) {
          if (this.#skippedPositions.size >= 1000) {
            this.#skippedPositions.clear();
          }
          this.#skippedPositions.add(position.positionId);
          this.#deps.log('signal_skip', { positionId: position.positionId });
        }
        continue;
      }

      const order = await this.#deps.store.findPaperOrder({
        book: position.book,
        positionId: position.positionId,
        symbol: position.symbol,
        role: 'entry',
      });
      if (order === null && now - position.entryT < ENTRY_ORDER_WAIT_MS) {
        // The engine writes a position a moment before its entry order: the next pass has both.
        continue;
      }
      // Without the order: the 4h bar that closed last before the entry.
      const signalBarT =
        order?.signalBarT ?? Math.floor(position.entryT / SIGNAL_BAR_MS) * SIGNAL_BAR_MS - SIGNAL_BAR_MS;
      const score = await this.#deps.store.getScore({
        symbol: position.symbol,
        interval: SIGNAL_BAR_INTERVAL,
        barT: signalBarT,
        engineVersion: position.engineVersion,
      });

      const rule = signalRuleOf(position);
      const managed: SignalManaged | null = rule.managed
        ? {
            stopPrice: position.exitPlan?.stopPrice ?? null,
            // Engine version 9: only a book with a take-profit carries the key.
            ...(typeof position.exitPlan?.targetPrice === 'number' ? { targetPrice: position.exitPlan.targetPrice } : {}),
            entryKind: entryKindOf(order),
          }
        : null;

      const rec: TraderSignalRecord = {
        positionId: position.positionId,
        book: position.book,
        ruleId: position.ruleId,
        engineVersion: position.engineVersion,
        symbol: position.symbol,
        side,
        signalBarT,
        entryT: position.entryT,
        entryPrice: position.entryPrice,
        score: score?.score ?? null,
        engineReason: order?.reason ?? null,
        timeStopAt: position.exitPlan?.timeStopAt ?? null,
        levels: null,
        managed,
        reasons: null,
        firstSeenAt: now,
        postable: classifyLateness(now - position.entryT, this.#config),
        trackedUntil: position.entryT,
        touches: { ...EMPTY_SIGNAL_TOUCHES, ambiguous: [] },
        closed: null,
        demo: { entryAvg: null, exitAvg: null },
        finished: false,
        createdAt: now,
        updatedAt: now,
      };
      await this.#deps.store.insertSignal(rec);
    }
  }

  /** Every unfinished signal is brought forward as far as it can go now. */
  async #follow(now: number): Promise<void> {
    const unfinished = await this.#deps.store.listUnfinishedSignals();
    unfinished.sort((a, b) => a.entryT - b.entryT);

    for (const stored of unfinished) {
      // A local copy that this pass updates with what it wrote. Nothing is read twice.
      const signal: TraderSignalRecord = {
        ...stored,
        touches: { ...stored.touches, ambiguous: [...stored.touches.ambiguous] },
        demo: { ...stored.demo },
        closed: stored.closed ? { ...stored.closed } : null,
      };
      const id = signal.positionId;
      const signalKey = `${id}:signal`;
      const rule = signalRuleOf(signal);

      let posted = this.#posted.has(id);
      if (!posted && (await this.#deps.store.getSignalPost(signalKey)) !== null) {
        posted = true;
        this.#posted.add(id);
      }

      if (!posted) {
        const ready = await this.#prepare(now, signal);
        if (!ready) {
          // Nothing of a signal is followed before its message exists: a reply needs a parent.
          continue;
        }
        const text = formatSignalMessage({
          signal,
          rule,
          lateMinutes: Math.round((signal.firstSeenAt - signal.entryT) / 60_000),
          maxChars: this.#config.maxMessageChars,
        });
        const status: SignalPostStatus =
          signal.postable === 'skipped_old' ? 'skipped_old' : this.getMode() === 'dry_run' ? 'dry' : 'pending';
        await this.#deps.store.insertSignalPost(
          this.#newPost(now, { postKey: signalKey, positionId: id, kind: 'signal', text, replyToKey: null, status })
        );
        this.#posted.add(id);
        this.#lastLevelsTryAt.delete(id);
      }

      // The demo venue's entry fill, for a rule the follower repeats there.
      if (rule.mirrored && signal.demo.entryAvg === null && now - signal.firstSeenAt <= this.#config.demoFillWaitMs) {
        const entryOrder = await this.#deps.store.findPaperOrder({
          book: signal.book,
          positionId: id,
          symbol: signal.symbol,
          role: 'entry',
        });
        const demoAvg = entryOrder === null ? null : filledAvg(await this.#deps.store.getDemoOrder(entryOrder.orderId));
        if (demoAvg !== null) {
          await this.#deps.store.insertSignalPost(
            this.#newPost(now, {
              postKey: `${id}:demo_entry`,
              positionId: id,
              kind: 'demo_entry',
              text: formatDemoEntryMessage({
                signal,
                rule,
                demoAvg,
                gapBps: fillGapBps(signal.side === 'long' ? 'buy' : 'sell', signal.entryPrice, demoAvg),
              }),
              replyToKey: signalKey,
              status: await this.#followUpStatus(id),
            })
          );
          await this.#deps.store.setSignalDemoFill({ positionId: id, which: 'entryAvg', price: demoAvg, now });
          signal.demo.entryAvg = demoAvg;
        }
      }

      // The leveraged follower's replies. They run while the paper position is still open too: the
      // follower can close first, when its venue stop fires.
      if (LIVE_BOOKS.includes(rule.book)) {
        await this.#followerReplies(now, signal, rule);
      }

      const position = await this.#deps.store.getPaperPosition(id);
      const exit = closedExit(position);
      // The close time of the last 1m bar that ends at or before the exit.
      const exitBoundary = exit === null ? null : Math.floor(exit.exitT / 60_000) * 60_000;

      // Touches. An open signal is read once per trackEveryMs, a closed one until its last bar.
      let frontier = false;
      // Once this signal's own close post exists nothing is tracked any more: a late bar must not
      // produce a touch reply after the CLOSED message, and the follower's close hold reads no bars.
      let closeExists = false;
      if (signal.closed !== null) {
        closeExists = this.#closePosted.has(id);
        if (!closeExists && (await this.#deps.store.getSignalPost(`${id}:close`)) !== null) {
          closeExists = true;
          this.#closePosted.add(id);
        }
      }
      if (signal.levels !== null && !closeExists) {
        const lastTrack = this.#lastTrackAt.get(id);
        const due =
          exitBoundary !== null
            ? signal.trackedUntil < exitBoundary
            : lastTrack === undefined || now - lastTrack >= this.#config.trackEveryMs;
        if (due) {
          frontier = await this.#track(now, signal, rule, exit);
        }
      }

      if (exit === null || exitBoundary === null) {
        continue;
      }

      // The close waits until every bar up to the exit was judged. When the bars cannot be had,
      // it goes out after skipAfterMs with what was tracked.
      const tracked =
        closeExists ||
        signal.levels === null ||
        signal.trackedUntil >= exitBoundary ||
        frontier ||
        now - exit.exitT > this.#config.skipAfterMs;
      if (!tracked) {
        continue;
      }

      // The demo follower sends its exit some seconds after the paper exit. A signal whose entry
      // it followed waits for that fill, for demoFillWaitMs after the exit at most. A rule that is
      // not repeated on the demo venue has no demo exit to look for.
      let demoExitAvg = signal.demo.exitAvg;
      if (rule.mirrored && demoExitAvg === null) {
        const exitOrder = await this.#deps.store.findPaperOrder({
          book: signal.book,
          positionId: id,
          symbol: signal.symbol,
          role: 'exit',
        });
        const demoRow = exitOrder === null ? null : await this.#deps.store.getDemoOrder(exitOrder.orderId);
        demoExitAvg = filledAvg(demoRow);
        if (
          demoExitAvg === null &&
          signal.closed === null &&
          signal.demo.entryAvg !== null &&
          demoRow?.status !== 'skipped' &&
          now - exit.exitT <= this.#config.demoFillWaitMs
        ) {
          continue;
        }
      }

      // The close is written once. A pass that finds it written uses it as stored.
      if (signal.closed === null) {
        // How the exit filled, for a rule whose message says so. Read from the exit order of the position's own book.
        const exitOrder = rule.managed
          ? await this.#deps.store.findPaperOrder({
              book: signal.book,
              positionId: id,
              symbol: signal.symbol,
              role: 'exit',
            })
          : null;
        if (rule.managed && exitOrder === null && now - exit.exitT < EXIT_ORDER_WAIT_MS) {
          continue;
        }
        const closedRec: SignalClose = {
          exitT: exit.exitT,
          exitPrice: exit.exitPrice,
          exitReason: position?.exitReason ?? null,
          // An unknown result is stored as null, never as 0: a 0 would read as a flat trade and enter the record's mean.
          realisedPnl:
            typeof position?.realisedPnl === 'number' && Number.isFinite(position.realisedPnl) ? position.realisedPnl : null,
          grossPct: grossMovePct(signal.side, signal.entryPrice, exit.exitPrice),
          exitKind: exitKindOf(exitOrder),
        };
        const written = await this.#deps.store.closeSignal({ positionId: id, closed: closedRec, now });
        if (!written) {
          continue;
        }
        signal.closed = closedRec;
      }
      if (demoExitAvg !== null && signal.demo.exitAvg === null) {
        const written = await this.#deps.store.setSignalDemoFill({ positionId: id, which: 'exitAvg', price: demoExitAvg, now });
        if (written) {
          signal.demo.exitAvg = demoExitAvg;
        }
      }

      // The close post is written once, and the record is not read again once it exists.
      const closeKey = `${id}:close`;
      let closePosted = this.#closePosted.has(id);
      if (!closePosted && (await this.#deps.store.getSignalPost(closeKey)) !== null) {
        closePosted = true;
        this.#closePosted.add(id);
      }
      if (!closePosted) {
        // The record of this signal's own rule: the closed signals of its book, as the tag is.
        const record = summariseSignals(await this.#deps.store.listClosedSignals({ book: rule.book }));
        await this.#deps.store.insertSignalPost(
          this.#newPost(now, {
            postKey: closeKey,
            positionId: id,
            kind: 'close',
            text: formatCloseMessage({ signal, rule, record }),
            replyToKey: signalKey,
            status: await this.#followUpStatus(id),
          })
        );
        this.#closePosted.add(id);
      }

      // The follower closes a few seconds after the paper exit and reads its result later still. The
      // signal stays unfinished (so its replies are followed) until the follower's close reply exists,
      // for followerCloseHoldMs after the exit at most.
      if (LIVE_BOOKS.includes(rule.book)) {
        const waitingVenue = await this.#followerCloseWaiting(id);
        if (waitingVenue !== null) {
          if (now - exit.exitT <= this.#config.followerCloseHoldMs) {
            continue;
          }
          const giveUpKey = `${id}:${waitingVenue}`;
          if (!this.#followerGaveUp.has(giveUpKey)) {
            this.#followerGaveUp.add(giveUpKey);
            this.#deps.log('follower_close_not_posted', { positionId: id, venue: waitingVenue });
          }
        }
      }
      await this.#deps.store.finishSignal({ positionId: id, now });
      this.#lastTrackAt.delete(id);
      this.#lastLevelsTryAt.delete(id);
      this.#posted.delete(id);
      this.#closePosted.delete(id);
      for (const venue of LIVE_VENUES) {
        this.#followerPosted.delete(`${id}:follower_entry:${venue}`);
        this.#followerPosted.delete(`${id}:follower_close:${venue}`);
        this.#followerGaveUp.delete(`${id}:${venue}`);
      }
    }
  }

  /** True when the post exists. Remembers a post it found or made. */
  async #followerPostExists(key: string): Promise<boolean> {
    if (this.#followerPosted.has(key)) {
      return true;
    }
    if ((await this.#deps.store.getSignalPost(key)) !== null) {
      this.#followerPosted.add(key);
      return true;
    }
    return false;
  }

  /**
   * The follower's two replies of one signal, per venue: what it took (leverage, margin, stop,
   * liquidation) or why it did not, and how its trade closed. Every number is taken from the
   * stored trade by liveTradeFigures. Each reply is inserted once, under a key that names the venue.
   */
  async #followerReplies(now: number, signal: TraderSignalRecord, rule: SignalRule): Promise<void> {
    const store = this.#deps.store;
    const id = signal.positionId;
    const signalKey = `${id}:signal`;
    for (const venue of LIVE_VENUES) {
      const entryKey = `${id}:follower_entry:${venue}`;
      const closeKey = `${id}:follower_close:${venue}`;
      if (this.#followerPosted.has(entryKey) && this.#followerPosted.has(closeKey)) {
        continue;
      }
      const trade = await store.getLiveTrade(venue, id);
      if (trade === null) {
        continue;
      }

      if (!this.#followerPosted.has(entryKey) && now - signal.firstSeenAt <= this.#config.followerEntryWaitMs) {
        // The entry reply waits until the stop was placed and the venue's liquidation price read: a
        // trade still in 'open' has an entry but neither, and the reply is written once.
        const filled =
          trade.entry !== null &&
          trade.leverageConfirmed !== null &&
          (trade.phase === 'protected' || trade.phase === 'closing' || trade.phase === 'closed');
        const notFollowed =
          trade.phase === 'ended' && trade.endReason !== null && !SILENT_FOLLOWER_END_REASONS.includes(trade.endReason);
        if ((filled || notFollowed) && !(await this.#followerPostExists(entryKey))) {
          const text = filled
            ? formatFollowerEntryMessage({ signal, rule, venue, figures: liveTradeFigures(trade) })
            : formatFollowerSkipMessage({ signal, rule, venue, endReason: trade.endReason as string });
          await store.insertSignalPost(
            this.#newPost(now, {
              postKey: entryKey,
              positionId: id,
              kind: 'follower_entry',
              text,
              replyToKey: signalKey,
              status: await this.#followUpStatus(id),
            })
          );
          this.#followerPosted.add(entryKey);
        }
      }

      if (
        !this.#followerPosted.has(closeKey) &&
        trade.closeSeq !== null &&
        (trade.result !== null || now - (trade.flatAt ?? trade.updatedAt) > this.#config.followerResultWaitMs) &&
        !(await this.#followerPostExists(closeKey))
      ) {
        const orders = await store.listLiveOrdersOfTrade(venue, id);
        await store.insertSignalPost(
          this.#newPost(now, {
            postKey: closeKey,
            positionId: id,
            kind: 'follower_close',
            text: formatFollowerCloseMessage({
              signal,
              rule,
              venue,
              trade,
              figures: liveTradeFigures(trade, orders),
            }),
            replyToKey: signalKey,
            status: await this.#followUpStatus(id),
          })
        );
        this.#followerPosted.add(closeKey);
      }
    }
  }

  /** The venue of a follower trade that held a position and has no close reply yet, or null. */
  async #followerCloseWaiting(positionId: string): Promise<LiveVenue | null> {
    for (const venue of LIVE_VENUES) {
      const trade = await this.#deps.store.getLiveTrade(venue, positionId);
      if (trade !== null && trade.entry !== null && !(await this.#followerPostExists(`${positionId}:follower_close:${venue}`))) {
        return venue;
      }
    }
    return null;
  }

  /**
   * Levels and reasons of a signal that has no message yet. True when the message can be written:
   * the reasons are stored, and the levels are stored or were tried for and the time for them is over.
   */
  async #prepare(now: number, signal: TraderSignalRecord): Promise<boolean> {
    const id = signal.positionId;

    if (signal.levels === null) {
      const lastTry = this.#lastLevelsTryAt.get(id);
      if (lastTry === undefined || now - lastTry >= LEVELS_RETRY_EVERY_MS) {
        const raw = await this.#readBars(
          now,
          { event: 'signal_levels_retry', positionId: id },
          signal.symbol,
          SIGNAL_BAR_INTERVAL,
          this.#config.levelBars + 2,
          undefined,
          signal.signalBarT + SIGNAL_BAR_MS - 1
        );
        if (raw !== 'backoff') {
          this.#lastLevelsTryAt.set(id, now);
        }
        if (Array.isArray(raw)) {
          // The bars up to the signal bar: the bar the entry happened in is not one of them.
          const closed = raw.filter((b) => b.timestamp <= signal.signalBarT);
          const levels =
            closed.length === 0
              ? null
              : computeSignalLevels({ symbol: signal.symbol, side: signal.side, entryPrice: signal.entryPrice, bars: closed });
          if (levels === null) {
            this.#deps.log('signal_levels_retry', { positionId: id, bars: closed.length });
          } else {
            const written = await this.#deps.store.setSignalLevels({ positionId: id, levels, now });
            if (!written) {
              // Somebody else wrote them: the next pass reads the stored ones.
              return false;
            }
            signal.levels = levels;
          }
        }
      }
    }

    if (signal.reasons === null) {
      const scoreRow = await this.#deps.store.getScore({
        symbol: signal.symbol,
        interval: SIGNAL_BAR_INTERVAL,
        barT: signal.signalBarT,
        engineVersion: signal.engineVersion,
      });
      const reasons = await this.#deps.reasons({
        focus: signalRuleOf(signal).reasonFocus,
        symbol: signal.symbol,
        side: signal.side,
        signalBarT: signal.signalBarT,
        now,
        engineReason: signal.engineReason,
        stored: scoreRow ? { score: scoreRow.score, components: scoreRow.components } : null,
      });
      const written = await this.#deps.store.setSignalReasons({ positionId: id, reasons, now });
      if (!written) {
        return false;
      }
      signal.reasons = reasons;
    }

    return (
      signal.levels !== null ||
      (now - signal.firstSeenAt > this.#config.levelsRetryForMs && this.#lastLevelsTryAt.has(id))
    );
  }

  /**
   * Judges closed 1m bars against the levels, from `trackedUntil` on. True when the pass ended at
   * the last bar that can be judged now, false when a read failed or the pages ran out first.
   * A bar that touches a level ends its step: the touch post is keyed by that bar's close time and
   * is inserted before the touch is stored, so a repeated pass finds it and adds no second one.
   */
  async #track(
    now: number,
    signal: TraderSignalRecord,
    rule: Pick<SignalRule, 'tag' | 'managed'>,
    exit: { exitT: number; exitPrice: number } | null
  ): Promise<boolean> {
    const id = signal.positionId;
    const levels = signal.levels;
    if (levels === null) {
      return true;
    }
    this.#lastTrackAt.set(id, now);

    for (let page = 0; page < MAX_TRACK_PAGES_PER_TICK; page++) {
      const raw = await this.#readBars(
        now,
        { event: 'signal_track_error', positionId: id },
        signal.symbol,
        '1m',
        TRACK_PAGE,
        signal.trackedUntil
      );
      if (!Array.isArray(raw)) {
        return false;
      }

      // Only bars that are closed now, and for a closed position only those that ended by its exit.
      const kept = raw.filter((b) => {
        const closeTime = b.timestamp + 60_000;
        return closeTime <= now && (exit === null || closeTime <= exit.exitT);
      });

      let r = applyTouches({ side: signal.side, levels, touches: signal.touches, bars: kept, fromMs: signal.trackedUntil });
      let cut = false;
      if (r.newlyTouched.length > 0 && r.trackedUntil !== null) {
        const touched = r.touches;
        const times = r.newlyTouched.map((k) => touched[`${k}T`]).filter((t): t is number => t !== null);
        const firstTouchT = Math.min(...times);
        if (firstTouchT < r.trackedUntil) {
          r = applyTouches({
            side: signal.side,
            levels,
            touches: signal.touches,
            bars: kept.filter((b) => b.timestamp + 60_000 <= firstTouchT),
            fromMs: signal.trackedUntil,
          });
          cut = true;
        }
      }

      const advanced = r.trackedUntil !== null && r.trackedUntil > signal.trackedUntil;
      if (advanced && r.trackedUntil !== null) {
        // A managed book has a real stop in place of SL1 and SL2: touching those makes no post (the
        // touch is still stored). The order inside one bar between a target and an overlay stop means
        // nothing for it either, so its message carries no ambiguity line.
        // A signal with a real take-profit (engine version 9) posts no overlay TP1 or TP2 touch either.
        const announced =
          typeof signal.managed?.targetPrice === 'number'
            ? []
            : rule.managed
              ? r.newlyTouched.filter((k) => k.startsWith('tp'))
              : r.newlyTouched;
        if (announced.length > 0) {
          await this.#deps.store.insertSignalPost(
            this.#newPost(now, {
              postKey: `${id}:touch:${r.trackedUntil}`,
              positionId: id,
              kind: 'touch',
              text: formatTouchMessage({
                signal,
                rule,
                newlyTouched: announced,
                touches: rule.managed ? { ...r.touches, ambiguous: [] } : r.touches,
                at: r.trackedUntil,
              }),
              replyToKey: `${id}:signal`,
              status: await this.#followUpStatus(id),
            })
          );
        }
        await this.#deps.store.recordSignalTouches({ positionId: id, touches: r.touches, trackedUntil: r.trackedUntil, now });
        signal.touches = r.touches;
        signal.trackedUntil = r.trackedUntil;
      }

      if (cut && advanced) {
        // The bars after the touch are judged in the next step, from the new trackedUntil.
        continue;
      }
      if (raw.length < TRACK_PAGE || kept.length < raw.length || !advanced) {
        return true;
      }
    }
    return false;
  }

  /**
   * The legend message, once, in live mode. A channel that already has a legend gets this one when
   * the one it has is an older legend (its post exists under an older key).
   */
  async #legend(now: number): Promise<void> {
    if (this.getMode() !== 'live' || this.#legendDone) {
      return;
    }
    const store = this.#deps.store;
    const state = await store.getSignalState();
    const existing = await store.getSignalPost(LEGEND_KEY);
    if (existing === null) {
      if (state.legendMessageId !== null) {
        let older = false;
        for (const key of OLDER_LEGEND_KEYS) {
          if ((await store.getSignalPost(key)) !== null) {
            older = true;
            break;
          }
        }
        if (!older) {
          // A legend is out and nothing says it is an older one.
          this.#legendDone = true;
          return;
        }
      }
      await store.insertSignalPost(
        this.#newPost(now, {
          postKey: LEGEND_KEY,
          positionId: null,
          kind: 'legend',
          text: formatLegendMessage(POSTING_RULES),
          replyToKey: null,
          status: 'pending',
        })
      );
    } else if (existing.status === 'sent' && existing.messageId !== null) {
      if (state.legendMessageId !== existing.messageId) {
        // Sent by a pass that died before it stored the id, or the stored id is an older legend's.
        await store.setSignalLegendMessageId({ messageId: existing.messageId, now });
      }
      this.#legendDone = true;
    }
  }

  /** At most one send. */
  async #send(now: number): Promise<void> {
    const sender = this.#deps.sender;
    if (this.getMode() !== 'live' || sender === null) {
      return;
    }
    if (this.#lastSendAt !== null && now - this.#lastSendAt < this.#config.sendGapMs) {
      return;
    }
    // Read right before the send: a mute set while this pass was busy counts.
    const state = await this.#deps.store.getSignalState();
    if (state.muted) {
      return;
    }

    const store = this.#deps.store;
    const owner = this.#deps.instanceId;
    await store.releaseStaleSignalPosts({
      now,
      claimStaleMs: this.#config.claimStaleMs,
      retryAfterMs: this.#config.unknownRetryMs,
    });

    const due = await store.listDueSignalPosts({ now, limit: 10 });
    for (const post of due) {
      // A legend under an older key is never sent: the channel gets the current legend only.
      if (post.kind === 'legend' && post.postKey !== LEGEND_KEY) {
        await store.skipSignalPost({ postKey: post.postKey, now });
        continue;
      }
      // A message that waited too long is not sent. The legend does not go stale: one held back
      // by a mute or by refused credentials still goes out, or the channel would never get it.
      if (post.kind !== 'legend' && now - post.createdAt > this.#config.skipAfterMs) {
        await store.skipSignalPost({ postKey: post.postKey, now });
        continue;
      }

      let replyToMessageId: number | undefined;
      if (post.replyToKey !== null) {
        const parent = await store.getSignalPost(post.replyToKey);
        if (parent && parent.status === 'sent' && parent.messageId !== null) {
          replyToMessageId = parent.messageId;
        } else if (parent && (parent.status === 'pending' || parent.status === 'sending' || parent.status === 'unknown')) {
          // It waits for its parent.
          continue;
        } else {
          await store.skipSignalPost({ postKey: post.postKey, now });
          continue;
        }
      }

      // The claim succeeds only on the row as it was listed (the same count of claims). A row
      // that another process took and gave back in between is left for a later pass, which then
      // sees its real status.
      const claimed = await store.claimSignalPost({ postKey: post.postKey, owner, now, expectedAttempts: post.attempts });
      if (!claimed) {
        continue;
      }

      // `attempts` counts claims. A post whose outcome is unknown after two claims had its second
      // chance, and a test message has none: an operator sent it and looks at the channel.
      if (post.status === 'unknown' && (post.attempts >= 2 || post.kind === 'test')) {
        await store.recordSignalPostOutcome({
          postKey: post.postKey,
          owner,
          now,
          status: 'failed',
          lastError: post.kind === 'test' ? 'a test message is never resent' : 'the outcome of two sends is not known',
        });
        continue;
      }

      const wasUnknown = post.status === 'unknown';
      const extra: string[] = [];
      if (claimed.kind === 'signal' && now - claimed.createdAt > this.#config.lateAfterMs) {
        extra.push(delayedLine(Math.round((now - claimed.createdAt) / 60_000)));
      }
      if (wasUnknown) {
        extra.push(RESENT_LINE);
      }
      let text = claimed.text;
      if (extra.length > 0) {
        const suffix = `\n\n${extra.join('\n')}`;
        const room = this.#config.maxMessageChars - suffix.length;
        text = (text.length > room ? text.slice(0, Math.max(0, room)) : text) + suffix;
      }

      this.#lastSendAt = now;
      // Only the send itself is inside the try: an error of the store after it must reject the
      // tick, and must never be read as a send of unknown outcome.
      let result: { messageId: number } | null = null;
      let sendError: unknown = null;
      try {
        result = await sender.sendMessage({ text, ...(replyToMessageId !== undefined ? { replyToMessageId } : {}) });
      } catch (err) {
        sendError = err ?? new Error('sendMessage rejected without a reason');
      }

      if (result !== null) {
        await store.recordSignalPostSent({ postKey: claimed.postKey, owner, messageId: result.messageId, now });
        await store.recordSignalSendOk({ now });
        this.#deps.log('signal_sent', { postKey: claimed.postKey, kind: claimed.kind });

        if (claimed.kind === 'legend') {
          try {
            await sender.pinMessage(result.messageId);
          } catch (err) {
            this.#deps.log('signal_pin_failed', { messageId: result.messageId, error: errorText(err) });
          }
          await store.setSignalLegendMessageId({ messageId: result.messageId, now });
        }
      } else if (isTelegramRefusal(sendError)) {
        const err = sendError;
        const waits = err.retryAfterSec !== null;
        const badCredentials = !waits && (err.status === 401 || err.status === 403 || err.status === 404);
        if (wasUnknown) {
          // The first send of this post may have arrived, so a later try could not be told from a
          // third message. A resend that Telegram refuses, for any reason, ends the post.
          await store.recordSignalPostOutcome({
            postKey: claimed.postKey,
            owner,
            now,
            status: 'failed',
            lastError: `the first send may have arrived, the resend was refused: ${err.message}`,
          });
        } else if (err.retryAfterSec !== null) {
          await store.recordSignalPostOutcome({
            postKey: claimed.postKey,
            owner,
            now,
            status: 'pending',
            notBefore: now + err.retryAfterSec * 1000 + 1000,
            lastError: err.message,
          });
        } else if (badCredentials) {
          await store.recordSignalPostOutcome({
            postKey: claimed.postKey,
            owner,
            now,
            status: 'pending',
            notBefore: now + CREDENTIALS_RETRY_MS,
            lastError: err.message,
          });
        } else {
          await store.recordSignalPostOutcome({ postKey: claimed.postKey, owner, now, status: 'failed', lastError: err.message });
        }
        if (!waits) {
          await store.recordSignalError({ error: err.message, now });
        }
        if (badCredentials) {
          this.setMode('bad_credentials');
          this.#deps.log('signal_bad_credentials', { status: err.status, error: errorText(err) });
        }
      } else {
        const message = errorText(sendError);
        // One send whose outcome is not known is tried once more, marked. A second one ends the post.
        const mayRetry = !wasUnknown && claimed.attempts < 2;
        await store.recordSignalPostOutcome({
          postKey: claimed.postKey,
          owner,
          now,
          status: mayRetry ? 'unknown' : 'failed',
          ...(mayRetry ? { notBefore: now + this.#config.unknownRetryMs } : {}),
          lastError: message,
        });
        this.#deps.log('signal_unknown', { postKey: claimed.postKey, attempts: claimed.attempts, error: message });
      }

      break;
    }
  }
}
