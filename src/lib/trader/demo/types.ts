/**
 * Records of the demo leg: a follower that repeats the paper fills of ONE book as market orders on
 * the Binance USDT-M DEMO venue, so each intent has a paper fill and a venue fill to compare.
 *
 * The paper engine stays the source of truth and never sees the venue. The follower is a separate
 * process, the only one that holds the demo key. It can reach no venue other than the demo host
 * (see BinanceDemoClient). Every time is epoch milliseconds, every price in quote units.
 */
import type { OrderRole, OrderSide, TraderBook } from '../types';

/** The one paper book the demo leg follows. One venue account holds one net position per coin, so two books cannot share it. */
export const DEMO_BOOK: TraderBook = 'control';

/** Caller label of the follower on audit rows. Reserved: no interface caller may use it. */
export const DEMO_CALLER = 'demo';

/**
 * pending: the row is claimed and the order is not yet known to have reached the venue.
 * unknown: a send was attempted and its outcome was not learned (a timeout). Resolved by a query.
 * filled: the venue filled the whole quantity.
 * partial: the venue filled part of it and the rest is gone. Final.
 * rejected: the venue refused it or filled nothing. Final for an entry.
 * skipped: never sent, for the reason stored. Final.
 */
export const DEMO_ORDER_STATUSES = ['pending', 'unknown', 'filled', 'partial', 'rejected', 'skipped'] as const;
export type DemoOrderStatus = (typeof DEMO_ORDER_STATUSES)[number];

/** Statuses that will never change again. An exit row that was rejected is retried, so it is final only once the follower gives up. */
export const DEMO_FINAL_STATUSES: readonly DemoOrderStatus[] = ['filled', 'partial', 'rejected', 'skipped'];

export const DEMO_SKIP_REASONS = [
  'disabled',
  'stale',
  'unsupported_order',
  'symbol_not_allowed',
  'no_filter',
  'not_trading',
  'below_min_qty',
  'below_min_notional',
  'over_notional_cap',
  'over_position_cap',
  'over_daily_order_cap',
  'symbol_already_open',
  'no_demo_position',
  'no_paper_fill',
] as const;
export type DemoSkipReason = (typeof DEMO_SKIP_REASONS)[number];

/** One row per paper order of the followed book. Written once, then updated only by the follower. */
export interface TraderDemoOrderRecord {
  /** The paper order this row repeats. Unique. */
  paperOrderId: string;
  /** The paper position that order opened or closed. */
  paperPositionId: string;
  book: TraderBook;
  engineVersion: number;
  symbol: string;
  side: OrderSide;
  role: OrderRole;
  /** The client order id sent to the venue, derived from the paper order id. Unique. */
  clientOrderId: string;
  /** The paper fill this row is compared with. */
  paperQty: number;
  paperPrice: number;
  paperT: number;
  /** Quantity asked of the venue, on the venue's own step. Null when nothing was sent. */
  qty: number | null;
  reduceOnly: boolean;
  status: DemoOrderStatus;
  /** A skip reason, or a fixed word for a rejection ('venue_refused', 'no_fill', 'gave_up'). Null otherwise. */
  reason: string | null;
  /** The venue's error code of a refusal. */
  venueCode: number | null;
  venueOrderId: number | null;
  venueStatus: string | null;
  executedQty: number | null;
  avgPrice: number | null;
  /** Commission in USDT summed over the venue's trades of this order. Null until read. */
  commission: number | null;
  /** The venue's own best bid and ask read just before the send. */
  venueBid: number | null;
  venueAsk: number | null;
  /** How many sends were attempted. */
  attempts: number;
  /** The follower instance that may send this row, and when it took or renewed that claim. */
  claimedBy: string | null;
  claimedAt: number | null;
  /** When the last send was attempted. */
  sentAt: number | null;
  /** The venue's update time of the order. */
  venueT: number | null;
  /** True for an exit sent later than the entry lag allows. Late rows are left out of the gap statistics. */
  late: boolean;
  createdAt: number;
  updatedAt: number;
}

export const TRADER_DEMO_STATE_KEY = 'demo';

export interface DemoMismatch {
  symbol: string;
  /** Signed quantity the follower's own rows add up to. Positive is long. */
  expected: number;
  /** Signed quantity the venue reports. */
  actual: number;
}

/** How a flatten request ended. */
export const DEMO_FLATTEN_RESULTS = ['done', 'disabled', 'open_order_on_venue', 'gave_up'] as const;
export type DemoFlattenResult = (typeof DEMO_FLATTEN_RESULTS)[number];
/** `paperPositionId` of a row the follower sent to close a venue position on a flatten request. It mirrors no paper order. */
export const DEMO_FLATTEN_POSITION_ID = 'flatten';
/** `paperPositionId` of a bookkeeping row that brings the follower's rows back in line with a flat venue. No order stands behind it. */
export const DEMO_ADJUSTMENT_POSITION_ID = 'adjustment';
/** True while a flatten request waits for the follower. */
export function isFlattenPending(state: Pick<TraderDemoState, 'flattenRequestedAt' | 'flattenHandledAt'>): boolean {
  if (typeof state.flattenRequestedAt !== 'number' || !Number.isFinite(state.flattenRequestedAt)) {
    return false;
  }
  return state.flattenHandledAt === null || state.flattenHandledAt < state.flattenRequestedAt;
}

/** The single state row of the follower. */
export interface TraderDemoState {
  key: typeof TRADER_DEMO_STATE_KEY;
  /** While true the follower sends nothing. Only an operator clears it, from the CLI. */
  halted: boolean;
  /** A fixed word, for example 'position_mismatch', 'open_order_on_venue', 'unresolved_order', 'exit_failed', 'preflight_failed'. */
  haltReason: string | null;
  haltedAt: number | null;
  /** Caller label and time of the last operator change (an unhalt). */
  changedBy: string | null;
  changedAt: number | null;
  heartbeatAt: number | null;
  instanceId: string | null;
  /** Whether the running follower has writes on. Null before its first heartbeat. */
  enabled: boolean | null;
  lastReconcileAt: number | null;
  lastReconcileOk: boolean | null;
  lastMismatches: DemoMismatch[];
  /** Time of the operator's last flatten request, or null. */
  flattenRequestedAt: number | null;
  /** Caller label of that request. */
  flattenRequestedBy: string | null;
  /** Time the follower finished (or gave up on) that request. Null while it is pending. */
  flattenHandledAt: number | null;
  /** One of DEMO_FLATTEN_RESULTS once handled. */
  flattenResult: DemoFlattenResult | null;
}

export const DEFAULT_DEMO_STATE: TraderDemoState = {
  key: TRADER_DEMO_STATE_KEY,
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
  lastMismatches: [],
  flattenRequestedAt: null,
  flattenRequestedBy: null,
  flattenHandledAt: null,
  flattenResult: null,
};

/** Limits of the follower. A change of any of them is recorded in the changelog. */
export interface DemoConfig {
  /** Coins the follower may trade. Anything else is skipped. */
  allowedSymbols: readonly string[];
  /** An entry whose paper fill is older than this is skipped as stale. An exit older than this is sent and marked late. */
  maxEntryLagMs: number;
  /** Largest notional of one order in USDT, at the paper price. */
  maxOrderNotional: number;
  /** Largest number of coins held on the venue at once. */
  maxOpenPositions: number;
  /** Largest number of orders sent in one UTC day. */
  maxOrdersPerDay: number;
  /** Sends of one row before the follower gives up (an entry is rejected, a failed exit halts). */
  maxAttempts: number;
  /** A row that stays pending or unknown this long halts the follower. */
  unresolvedHaltMs: number;
  /** How far back paper orders are read on each pass. */
  lookbackMs: number;
  reconcileEveryMs: number;
  heartbeatEveryMs: number;
  /** Wait between two sends of the same exit after a refusal. */
  retryBackoffMs: number;
}

export const DEMO_CONFIG_DEFAULTS: Omit<DemoConfig, 'allowedSymbols'> = {
  maxEntryLagMs: 30_000,
  maxOrderNotional: 250,
  maxOpenPositions: 10,
  maxOrdersPerDay: 80,
  maxAttempts: 3,
  unresolvedHaltMs: 120_000,
  lookbackMs: 48 * 3_600_000,
  reconcileEveryMs: 60_000,
  heartbeatEveryMs: 30_000,
  retryBackoffMs: 30_000,
};
