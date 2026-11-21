/**
 * Records of the leveraged follower: a separate process that repeats the entries and exits of the
 * four DYNAMIC paper books on one Binance USDT-M futures account, with leverage, a size taken from
 * the account's own balance and a real stop order on the venue.
 *
 * The paper engine stays the source of truth for WHEN to enter and leave and never sees the venue.
 * The follower is the only process that holds a key of its venue. It runs against the DEMO venue
 * for the trial and against the LIVE venue only after the owner's go. Every row carries its venue,
 * so trial rows and real rows never mix. Every time is epoch milliseconds, every price in quote
 * units, every amount of money in USDT.
 *
 * Owner decisions of 2026-11-21 that the constants below encode: the four dynamic books, at most
 * five coins held at once, the first entry on a coin takes it.
 */
import type { OrderSide, PositionSide, TraderBook } from '../types';

/** The two venues. The same two words as `Venue` in src/lib/execution/binance-venue-core.ts. */
export const LIVE_VENUES = ['demo', 'live'] as const;
export type LiveVenue = (typeof LIVE_VENUES)[number];

/** The paper books the follower repeats. Each has a protective stop, which the leverage rule needs. */
/**
 * Engine version 8 (owner 2026-11-21: "A third book with BOTH changes", "From the first paper bar"):
 * t80x, t80d with a trailing stop and one entry per signal episode, is followed in place of t80d. The
 * follower's venue stop stays at the entry stop as a backstop: when the paper book's trailed stop
 * fires, the follower leaves at market on its next pass, because the paper position has closed.
 */
export const LIVE_BOOKS: readonly TraderBook[] = ['t80x', 'pc90d', 'mt90d', 'stfd'];

/** Coins held on the venue at once. An entry on one more coin is skipped. */
export const LIVE_MAX_COINS = 5;

/** A paper entry older than this is never followed. A config can lower it, never raise it. */
export const LIVE_MAX_ENTRY_LAG_MS = 30_000;

/** Entry orders in one UTC day. A guard against a runaway loop, not a loss limit. A config can lower it, never raise it. */
export const LIVE_MAX_ENTRIES_PER_DAY = 40;

/** Caller label of the follower on audit rows. Reserved: no interface caller may use it. */
export const LIVE_CALLER = 'live';

/**
 * planned: the row claimed its coin and nothing was sent.
 * entering: the leverage is being set or the entry order is on its way.
 * open: the entry filled and the stop is not yet confirmed on the venue.
 * protected: the stop is confirmed on the venue.
 * closing: an exit is on its way or the venue's stop fired, and the coin is not yet clean.
 * closed: the venue is flat on the coin with no order left. The result may still be read.
 * ended: the trade never held anything (skipped, stale, refused).
 */
export const LIVE_PHASES = ['planned', 'entering', 'open', 'protected', 'closing', 'closed', 'ended'] as const;
export type LivePhase = (typeof LIVE_PHASES)[number];

/** Phases in which the row holds its coin. */
export const LIVE_ACTIVE_PHASES: readonly LivePhase[] = ['planned', 'entering', 'open', 'protected', 'closing'];

/** Why a trade ended without ever holding a position. */
export const LIVE_END_REASONS = [
  'disabled',
  'stale',
  'not_followed',
  'no_stop',
  'closed_before_entry',
  'coin_held',
  'over_coin_limit',
  'over_daily_cap',
  'venue_not_flat',
  'no_filter',
  'not_trading',
  'no_bracket',
  'no_quote',
  'bad_input',
  'through_stop',
  'stop_too_wide',
  'no_balance',
  'over_bracket',
  'below_min_qty',
  'below_min_notional',
  'halted',
  'leverage_refused',
  'entry_refused',
  'entry_not_placed',
  'entry_no_fill',
] as const;
export type LiveEndReason = (typeof LIVE_END_REASONS)[number];

/** Why a held trade was closed. */
export const LIVE_CLOSE_CAUSES = [
  'paper_exit',
  'stop_fired',
  'stop_through',
  'stop_refused',
  'no_stop_timeout',
  'liq_inside_stop',
  'liquidated',
  'flatten',
] as const;
export type LiveCloseCause = (typeof LIVE_CLOSE_CAUSES)[number];

/** What the follower read and decided when it sized the trade. Written once. */
export interface LiveTradePlan {
  /** The venue's touch on the entry side, read just before the entry. */
  touch: number;
  /** The stop price sent to the venue: the paper stop on the venue's tick. */
  stopPrice: number;
  stopDistance: number;
  buffer: number;
  required: number;
  mmr: number;
  bracketMaxLeverage: number;
  bracketNotionalCap: number;
  leverage: number;
  availableBalance: number;
  marginInUse: number;
  sizingBalance: number;
  baseMargin: number;
  recoveryNotional: number;
  margin: number;
  capped: boolean;
  notional: number;
  qty: number;
}

/** The paper position the trade repeats, as it was when the follower first saw it. Written once. */
export interface LiveTradePaper {
  entryPrice: number;
  entryT: number;
  qty: number;
  /** The paper position's protective stop. */
  stopPrice: number;
  /** Open time of the signal bar, from the paper entry order. Null when that order was not found. */
  signalBarT: number | null;
  /** The engine's entry reason (it states the reading and its cutoff), or null when not found. */
  reason: string | null;
}

/** The venue's stop order of a held trade. */
export interface LiveTradeStop {
  /** The client algo id of the stop now expected on the venue. */
  clientAlgoId: string;
  /** The venue's id, once known. */
  algoId: number | null;
  triggerPrice: number;
  qty: number;
  /** How many stops this trade has placed before this one (0 for the first). */
  seq: number;
  /** When the venue was seen to hold it. Null until then. */
  confirmedAt: number | null;
}

/** What the venue paid and charged for a finished trade. Written once. */
export interface LiveTradeResult {
  /** Sum of the venue's realised price result over the trade's fills. */
  pnl: number;
  /** Sum of the commissions, positive is paid. */
  commission: number;
  /** Sum of the funding payments, positive is received. */
  funding: number;
  /** pnl - commission + funding. */
  net: number;
  /** Fills counted. */
  fills: number;
  /** Fills on the coin in the trade's window that belong to none of its known orders. */
  unmatchedFills: number;
  /** True when the funding read was given up and funding is 0 for that reason. */
  fundingMissing: boolean;
  readAt: number;
}

/** One row per paper position the follower saw in one of its books, per venue. */
export interface LiveTradeRecord {
  venue: LiveVenue;
  /** The paper position id. Unique per venue. */
  tradeId: string;
  book: TraderBook;
  ruleId: string;
  engineVersion: number;
  symbol: string;
  side: PositionSide;
  paper: LiveTradePaper;
  /** True while the row holds its coin. At most one active row per venue and coin (a unique index). */
  active: boolean;
  phase: LivePhase;
  endReason: LiveEndReason | null;
  /** Null for a trade that ended before it was sized. */
  plan: LiveTradePlan | null;
  /** The loss this trade tries to win back. At most one trade per loss (a unique index). */
  recovery: { fromTradeId: string; loss: number } | null;
  /** The leverage the venue confirmed for the coin, and when. */
  leverageConfirmed: number | null;
  leverageConfirmedAt: number | null;
  /** What the entry order filled. Null until it did. */
  entry: { qty: number; avgPrice: number; t: number } | null;
  stop: LiveTradeStop | null;
  /** The venue's own liquidation price read after the fill. */
  venueLiqPrice: number | null;
  closeCause: LiveCloseCause | null;
  /** When the follower decided to close, or saw the venue's stop fire. */
  closeStartedAt: number | null;
  /** When the venue was read flat on the coin with no order left. */
  flatAt: number | null;
  /** Order of finishing among the venue's trades, from a counter in the state row. */
  closeSeq: number | null;
  result: LiveTradeResult | null;
  createdAt: number;
  updatedAt: number;
}

export const LIVE_ORDER_KINDS = ['entry', 'stop', 'exit', 'flatten'] as const;
export type LiveOrderKind = (typeof LIVE_ORDER_KINDS)[number];

/**
 * pending: the row is claimed and the order is not yet known to have reached the venue.
 * unknown: a send was attempted and its outcome was not learned. Resolved by a query.
 * working: a stop the venue holds.
 * filled: the venue filled the whole quantity (for a stop: it triggered and its order filled).
 * partial: the venue filled part of it and the rest is gone. Final.
 * rejected: the venue refused it or filled nothing. Final.
 * cancelled: a stop the follower cancelled, or one the venue ended without a fill. Final.
 */
export const LIVE_ORDER_STATUSES = ['pending', 'unknown', 'working', 'filled', 'partial', 'rejected', 'cancelled'] as const;
export type LiveOrderStatus = (typeof LIVE_ORDER_STATUSES)[number];
export const LIVE_ORDER_FINAL_STATUSES: readonly LiveOrderStatus[] = ['filled', 'partial', 'rejected', 'cancelled'];

/** One row per order the follower may send. The row is the claim to send: it exists before the send. */
export interface LiveOrderRecord {
  venue: LiveVenue;
  /** The client order id (or client algo id for a stop) sent to the venue. Unique per venue. */
  clientId: string;
  /** The trade it belongs to, or the flatten request's id for a flatten order. */
  tradeId: string;
  kind: LiveOrderKind;
  symbol: string;
  side: OrderSide;
  /** Quantity asked of the venue, on the venue's step. */
  qty: number;
  reduceOnly: boolean;
  /** The trigger of a stop. Null for a market order. */
  triggerPrice: number | null;
  status: LiveOrderStatus;
  /** A fixed word for a rejection ('venue_refused', 'not_placed', 'no_fill', 'gave_up'). Null otherwise. */
  reason: string | null;
  /** The venue's error code of a refusal. */
  venueCode: number | null;
  /** The venue's order id (a market order) or algo id (a stop). */
  venueOrderId: number | null;
  /** The order a triggered stop created. */
  triggeredOrderId: number | null;
  venueStatus: string | null;
  executedQty: number | null;
  avgPrice: number | null;
  /** The venue's own best bid and ask read just before the send. */
  venueBid: number | null;
  venueAsk: number | null;
  /** How many sends were attempted. */
  attempts: number;
  /** The follower instance that may send this row, and when it took or renewed that claim. */
  claimedBy: string | null;
  claimedAt: number | null;
  /** When the last send was attempted. A row may be on the venue exactly when this is set. */
  sentAt: number | null;
  /** The venue's update time of the order. */
  venueT: number | null;
  createdAt: number;
  updatedAt: number;
}

/** Fixed words of a halt. A halt blocks only sends that add exposure: stops, exits and results go on. */
export const LIVE_HALT_REASONS = [
  'operator',
  'flatten',
  'preflight_failed',
  'unresolved_order',
  'exit_failed',
  'exit_partial',
  'position_mismatch',
  'open_order_on_venue',
  'orphan_position',
  'order_id_conflict',
  'stop_refused',
  'liq_inside_stop',
  'liquidated',
  'rate_banned',
  'other_venue_active',
  'margin_mode',
] as const;
export type LiveHaltReason = (typeof LIVE_HALT_REASONS)[number];

/** What a reconcile found wrong, one row per finding. */
export const LIVE_FINDING_KINDS = [
  'unknown_position',
  'missing_position',
  'wrong_side',
  'qty_above_entry',
  'unexpected_order',
  'unexpected_algo',
  'stop_missing',
  'stop_mismatch',
] as const;
export type LiveFindingKind = (typeof LIVE_FINDING_KINDS)[number];
export interface LiveFinding {
  kind: LiveFindingKind;
  symbol: string;
  detail: string;
}

export const LIVE_FLATTEN_RESULTS = ['done', 'disabled', 'gave_up'] as const;
export type LiveFlattenResult = (typeof LIVE_FLATTEN_RESULTS)[number];

/** The state row of one venue's follower. Its key is `live:<venue>`. */
export interface LiveState {
  key: string;
  venue: LiveVenue;
  /** While true no entry is sent. Only an operator clears it, from the CLI. */
  halted: boolean;
  haltReason: LiveHaltReason | null;
  haltedAt: number | null;
  /** Caller label and time of the last operator change. */
  changedBy: string | null;
  changedAt: number | null;
  heartbeatAt: number | null;
  instanceId: string | null;
  /** Whether the running follower has writes on. Null before its first heartbeat. */
  enabled: boolean | null;
  lastReconcileAt: number | null;
  lastReconcileOk: boolean | null;
  lastFindings: LiveFinding[];
  /** Coins that hold a position without a confirmed stop at the last look. Must be empty. */
  nakedSymbols: string[];
  /** The last closeSeq handed out. */
  closeSeqCounter: number;
  /** Server time minus local time at the last measurement. */
  clockOffsetMs: number | null;
  flattenRequestedAt: number | null;
  flattenRequestedBy: string | null;
  flattenHandledAt: number | null;
  flattenResult: LiveFlattenResult | null;
}

export function liveStateKey(venue: LiveVenue): string {
  return `live:${venue}`;
}

export function defaultLiveState(venue: LiveVenue): LiveState {
  return {
    key: liveStateKey(venue),
    venue,
    halted: false,
    haltReason: null,
    haltedAt: null,
    changedBy: null,
    changedAt: null,
    heartbeatAt: null,
    instanceId: null,
    enabled: null,
    lastReconcileAt: null,
    lastReconcileOk: null,
    lastFindings: [],
    nakedSymbols: [],
    closeSeqCounter: 0,
    clockOffsetMs: null,
    flattenRequestedAt: null,
    flattenRequestedBy: null,
    flattenHandledAt: null,
    flattenResult: null,
  };
}

/** True while a flatten request waits for the follower. */
export function isLiveFlattenPending(state: Pick<LiveState, 'flattenRequestedAt' | 'flattenHandledAt'>): boolean {
  if (typeof state.flattenRequestedAt !== 'number' || !Number.isFinite(state.flattenRequestedAt)) {
    return false;
  }
  return state.flattenHandledAt === null || state.flattenHandledAt < state.flattenRequestedAt;
}

/** Limits of the follower. A change of any of them is recorded in the changelog. */
export interface LiveConfig {
  /** Coins the follower may enter. An exit is never held back by this list. */
  allowedSymbols: readonly string[];
  /** A paper entry older than this is not followed. */
  maxEntryLagMs: number;
  maxCoins: number;
  /** Largest number of entry orders sent in one UTC day. */
  maxEntriesPerDay: number;
  /** Sends of one row before the follower gives up. */
  maxAttempts: number;
  /** A row that stays pending or unknown this long halts the follower. */
  unresolvedHaltMs: number;
  /** A held coin without a confirmed stop for this long is closed. */
  maxNakedMs: number;
  /** How far back paper positions are read on each pass. */
  lookbackMs: number;
  reconcileEveryMs: number;
  heartbeatEveryMs: number;
  /** Wait before a row of unknown outcome is asked about again or sent again. */
  retryBackoffMs: number;
  /** A finding must be seen twice this far apart before it halts. */
  settleMs: number;
  /** How long a finished trade waits for its funding payments before the result is written without them. */
  fundingWaitMs: number;
}

export const LIVE_CONFIG_DEFAULTS: Omit<LiveConfig, 'allowedSymbols'> = {
  maxEntryLagMs: LIVE_MAX_ENTRY_LAG_MS,
  maxCoins: LIVE_MAX_COINS,
  maxEntriesPerDay: LIVE_MAX_ENTRIES_PER_DAY,
  maxAttempts: 3,
  unresolvedHaltMs: 120_000,
  maxNakedMs: 15_000,
  lookbackMs: 48 * 3_600_000,
  reconcileEveryMs: 30_000,
  heartbeatEveryMs: 30_000,
  retryBackoffMs: 30_000,
  settleMs: 5_000,
  fundingWaitMs: 300_000,
};
