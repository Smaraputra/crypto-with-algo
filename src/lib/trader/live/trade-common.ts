/**
 * What the steps of one trade share: their dependencies, how they read the venue's snapshot, how
 * they build an order row, and the two moves every step may make (begin to close, end unopened).
 *
 * A step never talks to the venue or the database except through `TradeDeps`, and it never keeps
 * state of its own: everything it decides comes from the trade row, its order rows and the
 * snapshot of the venue taken at the start of the tick. The one exception is `flatSeenAt`, the
 * follower's memory of when each trade's coin was first read flat, which a step reads and writes.
 */
import type { OrderSide } from '../types';
import type { OrderConfig, OrderDeps } from './orders';
import type { TradeStorePort, TradeVenuePort, VenueSnapshot } from './ports';
import type {
  LiveCloseCause,
  LiveEndReason,
  LiveHaltReason,
  LiveOrderKind,
  LiveOrderRecord,
  LivePhase,
  LiveTradeRecord,
} from './types';

export interface TradeConfig extends OrderConfig {
  /** A paper entry older than this is not followed. */
  maxEntryLagMs: number;
  /**
   * A trade that just opened is not called "position gone" on a flat read younger than this: the
   * venue's position read can lag the fill for a moment.
   */
  flatSettleMs: number;
  /**
   * A flat coin of an open or protected trade is called "position gone" (position_mismatch) only
   * after the coin has read flat for at least this long: the venue can show the position flat a
   * few seconds before it reports the stop that closed it as finished (about 2 s on 2026-11-27,
   * AVAXUSDT). It must stay below `LiveConfig.settleMs`, or the reconcile's missing_position halts
   * before the step decides. Both windows run from the end of the first read to the start of the
   * deciding read on the same passes, so the step decides first unless its venue reads fail or it
   * returns early, in which case the reconcile halts (the safe direction).
   */
  mismatchConfirmMs: number;
  /** A held coin without a working stop for this long is closed. */
  maxNakedMs: number;
  /** An order whose outcome stays unknown this long halts the follower. */
  unresolvedHaltMs: number;
  /** How long after the venue was read flat the result is first read (fills settle). */
  resultDelayMs: number;
  /** How long a finished trade waits for its funding payments before the result is written without them. */
  fundingWaitMs: number;
  /**
   * A trade that was held across the start of an hour (funding settles on the hour) is not given
   * its result before this long after that hour: the payment may not be in the income list yet.
   */
  fundingSettleMs: number;
  /** After this long without a readable result the follower stops trying. */
  resultGiveUpMs: number;
  /** Exit orders one trade may send before the follower halts. */
  maxExitOrders: number;
}

export const TRADE_CONFIG_DEFAULTS: TradeConfig = {
  claimStaleMs: 60_000,
  retryBackoffMs: 30_000,
  maxSendDelayMs: 5_000,
  flatSettleMs: 3_000,
  mismatchConfirmMs: 4_000,
  maxEntryLagMs: 30_000,
  maxNakedMs: 15_000,
  unresolvedHaltMs: 120_000,
  resultDelayMs: 5_000,
  fundingWaitMs: 300_000,
  fundingSettleMs: 90_000,
  resultGiveUpMs: 600_000,
  maxExitOrders: 3,
};

/** The largest sequence number of a stop or an exit client id (one digit). */
export const MAX_ORDER_SEQ = 9;

/**
 * The sequence number in a stop or an exit client id ('ls3-...' and 'lx3-...' give 3), read from
 * the id itself and never from the place of a row in a list. NaN for any other id.
 */
export function orderSeqOf(clientId: string): number {
  return typeof clientId === 'string' && /^l[sx][0-9]-/.test(clientId) ? Number(clientId.charAt(2)) : Number.NaN;
}

export interface TradeDeps {
  venue: TradeVenuePort;
  store: TradeStorePort;
  /** The instance id of this follower. */
  owner: string;
  now: () => number;
  config: TradeConfig;
  log: (event: string, data?: Record<string, unknown>) => void;
  /** The venue's quantity step of a coin, or undefined when unknown. */
  stepOf: (symbol: string) => number | undefined;
  /**
   * When each open or protected trade's coin was first read flat, by trade id. Owned by the
   * follower's memory and lost on a restart, which only restarts the wait.
   */
  flatSeenAt: Map<string, number>;
  /**
   * Asked right before an ENTRY order is sent: false when the follower is halted, in a dry run or
   * flattening NOW (not as it was when the pass began). An entry that is not allowed is given up.
   * Absent: every entry is allowed (the steps on their own, in tests).
   */
  entryAllowed?: () => Promise<boolean>;
}

/** The dependencies of the order functions, taken from the trade dependencies. */
export function orderDepsOf(deps: TradeDeps): OrderDeps {
  return {
    venue: deps.venue,
    store: deps.store,
    owner: deps.owner,
    now: deps.now,
    config: {
      claimStaleMs: deps.config.claimStaleMs,
      retryBackoffMs: deps.config.retryBackoffMs,
      maxSendDelayMs: deps.config.maxSendDelayMs,
    },
    log: deps.log,
  };
}

/**
 * The signed quantity the snapshot shows on a coin: 0 when it shows none. NaN when it cannot be
 * read as one position (more than one row for the coin, or a quantity that is not a finite number).
 * A caller must treat NaN as "not known", never as flat.
 */
export function positionQty(snapshot: VenueSnapshot, symbol: string): number {
  const rows = snapshot.positions.filter((p) => p.symbol === symbol);
  if (rows.length === 0) {
    return 0;
  }
  if (rows.length > 1) {
    return Number.NaN;
  }
  const qty = rows[0].positionAmt;
  return typeof qty === 'number' && Number.isFinite(qty) ? qty : Number.NaN;
}

/** The venue's liquidation price of a coin's position in the snapshot, or 0 when it gives none. */
export function positionLiqPrice(snapshot: VenueSnapshot, symbol: string): number {
  const rows = snapshot.positions.filter((p) => p.symbol === symbol);
  return rows.length === 1 ? rows[0].liquidationPrice : 0;
}

/** Half a quantity step: two quantities closer than this are the same quantity. */
export function qtyTolerance(deps: Pick<TradeDeps, 'stepOf'>, symbol: string): number {
  const step = deps.stepOf(symbol);
  const usable = typeof step === 'number' && Number.isFinite(step) && step > 0 ? step : 0;
  return usable / 2 + 1e-9;
}

/** True when the snapshot shows the coin flat: a readable position of (nearly) nothing. */
export function isFlat(deps: Pick<TradeDeps, 'stepOf'>, snapshot: VenueSnapshot, symbol: string): boolean {
  const qty = positionQty(snapshot, symbol);
  return Number.isFinite(qty) && Math.abs(qty) <= qtyTolerance(deps, symbol);
}

/** True when the snapshot shows the coin held: a readable position above the tolerance. */
export function isHeld(deps: Pick<TradeDeps, 'stepOf'>, snapshot: VenueSnapshot, symbol: string): boolean {
  const qty = positionQty(snapshot, symbol);
  return Number.isFinite(qty) && Math.abs(qty) > qtyTolerance(deps, symbol);
}

/** True when the snapshot shows any regular or conditional order on the coin. */
export function coinHasOrders(snapshot: VenueSnapshot, symbol: string): boolean {
  return (
    snapshot.openOrders.some((o) => o.symbol === symbol) || snapshot.algoOrders.some((o) => o.symbol === symbol)
  );
}

/** The rows of one kind, oldest first. */
export function ordersOfKind(rows: readonly LiveOrderRecord[], kind: LiveOrderKind): LiveOrderRecord[] {
  return rows.filter((r) => r.kind === kind).sort((a, b) => a.createdAt - b.createdAt);
}

/** True for a status that will never change again. */
export function isFinalOrder(row: LiveOrderRecord): boolean {
  return row.status === 'filled' || row.status === 'partial' || row.status === 'rejected' || row.status === 'cancelled';
}

/** A fresh pending order row of a trade. */
export function newOrderRow(args: {
  trade: Pick<LiveTradeRecord, 'venue' | 'tradeId' | 'symbol'>;
  kind: LiveOrderKind;
  clientId: string;
  side: OrderSide;
  qty: number;
  triggerPrice: number | null;
  now: number;
}): LiveOrderRecord {
  return {
    venue: args.trade.venue,
    clientId: args.clientId,
    tradeId: args.trade.tradeId,
    kind: args.kind,
    symbol: args.trade.symbol,
    side: args.side,
    qty: args.qty,
    reduceOnly: args.kind !== 'entry',
    triggerPrice: args.triggerPrice,
    status: 'pending',
    reason: null,
    venueCode: null,
    venueOrderId: null,
    triggeredOrderId: null,
    venueStatus: null,
    executedQty: null,
    avgPrice: null,
    venueBid: null,
    venueAsk: null,
    attempts: 0,
    claimedBy: null,
    claimedAt: null,
    sentAt: null,
    venueT: null,
    createdAt: args.now,
    updatedAt: args.now,
  };
}

/** Halts the follower and logs it. A halt blocks new entries only: every step of a held trade goes on. */
export async function haltFor(deps: TradeDeps, trade: LiveTradeRecord, reason: LiveHaltReason): Promise<void> {
  const set = await deps.store.haltLive({ venue: trade.venue, reason, now: deps.now() });
  deps.log('live_halt', { reason, tradeId: trade.tradeId, symbol: trade.symbol, first: set });
}

/**
 * Starts to close a held trade: phase closing, with the cause and the time. Returns the row as it
 * stands (the given row when another pass moved it on first). When `halt` is given the follower is
 * halted as well, before the phase changes, so a crash between the two leaves the halt in place.
 */
export async function beginClose(
  deps: TradeDeps,
  trade: LiveTradeRecord,
  cause: LiveCloseCause,
  halt?: LiveHaltReason
): Promise<LiveTradeRecord> {
  if (halt !== undefined) {
    await haltFor(deps, trade, halt);
  }
  const from: LivePhase[] = ['open', 'protected'];
  const moved = await deps.store.transitionLiveTrade({
    venue: trade.venue,
    tradeId: trade.tradeId,
    from,
    patch: { phase: 'closing', closeCause: cause, closeStartedAt: deps.now() },
    now: deps.now(),
  });
  if (moved) {
    deps.log('live_close_started', { tradeId: trade.tradeId, symbol: trade.symbol, cause });
  }
  return moved ?? trade;
}

/** Ends a trade that never held anything: phase ended with the reason. Returns the row as it stands. */
export async function endUnopened(
  deps: TradeDeps,
  trade: LiveTradeRecord,
  from: readonly LivePhase[],
  endReason: LiveEndReason
): Promise<LiveTradeRecord> {
  const moved = await deps.store.transitionLiveTrade({
    venue: trade.venue,
    tradeId: trade.tradeId,
    from,
    patch: { phase: 'ended', endReason },
    now: deps.now(),
  });
  if (moved) {
    deps.log('live_trade_ended', { tradeId: trade.tradeId, symbol: trade.symbol, endReason });
  }
  return moved ?? trade;
}
