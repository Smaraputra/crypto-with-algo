/** Plain records of the trader engine. Every time is epoch milliseconds, every price is in quote units, every quantity in base units. */

export const TRADER_BOOKS = ['p1a', 'control', 'manual'] as const;
export type TraderBook = (typeof TRADER_BOOKS)[number];

export const ORDER_SIDES = ['buy', 'sell'] as const;
export type OrderSide = (typeof ORDER_SIDES)[number];
export const ORDER_TYPES = ['limit', 'market'] as const;
export type OrderType = (typeof ORDER_TYPES)[number];
export const ORDER_ROLES = ['entry', 'exit'] as const;
export type OrderRole = (typeof ORDER_ROLES)[number];
export const ORDER_STATUSES = ['resting', 'filled', 'cancelled', 'expired', 'rejected'] as const;
export type OrderStatus = (typeof ORDER_STATUSES)[number];
export const LIQUIDITY_KINDS = ['maker', 'taker'] as const;
export type Liquidity = (typeof LIQUIDITY_KINDS)[number];
export const POSITION_SIDES = ['long', 'short'] as const;
export type PositionSide = (typeof POSITION_SIDES)[number];
export const POSITION_STATUSES = ['open', 'closed'] as const;
export type PositionStatus = (typeof POSITION_STATUSES)[number];

export interface TraderOrderRecord {
  orderId: string;
  book: TraderBook;
  engineVersion: number;
  ruleId: string;
  symbol: string;
  side: OrderSide;
  type: OrderType;
  role: OrderRole;
  /** Null for a market order. */
  limitPrice: number | null;
  qty: number;
  status: OrderStatus;
  /** The position this order opens or closes. Null until an entry fills. */
  positionId: string | null;
  /** Open time of the bar whose close produced the signal. Null for an order no bar produced. */
  signalBarT: number | null;
  /** The order this one replaces (a market order sent after a limit expired). */
  replacesOrderId: string | null;
  /** Why the engine placed it, in words, for the explain query. */
  reason: string;
  createdAt: number;
  expiresAt: number | null;
  /** When it left 'resting'. Null while resting. */
  closedAt: number | null;
  closeReason: string | null;
}

export interface TraderFillRecord {
  fillId: string;
  orderId: string;
  book: TraderBook;
  engineVersion: number;
  symbol: string;
  side: OrderSide;
  price: number;
  qty: number;
  /** Fee in quote units, positive is paid. */
  fee: number;
  liquidity: Liquidity;
  t: number;
  /** Top of book when the fill was decided. */
  bid: number;
  ask: number;
}

export interface TraderExitPlan {
  /** Close at or after this time. Null when the rule sets no time stop. */
  timeStopAt: number | null;
  /** Protective stop price. Null when the rule sets none. */
  stopPrice: number | null;
}

export interface TraderPositionRecord {
  positionId: string;
  book: TraderBook;
  engineVersion: number;
  ruleId: string;
  symbol: string;
  side: PositionSide;
  qty: number;
  entryPrice: number;
  entryT: number;
  exitPlan: TraderExitPlan;
  status: PositionStatus;
  exitPrice: number | null;
  exitT: number | null;
  exitReason: string | null;
  /** Fees paid so far, entry and exit, in quote units. */
  fees: number;
  /** Funding paid so far in quote units, positive is paid. */
  funding: number;
  /** Net of fees and funding. Null while open. */
  realisedPnl: number | null;
}

export interface TraderAuditRecord {
  t: number;
  /** For example 'engine_start', 'evaluate', 'order_placed', 'risk_block', 'api_call', 'pause', 'resume', 'flatten'. */
  kind: string;
  /** Who caused it: 'engine' or a caller label from the interface. */
  caller: string;
  engineVersion: number;
  book: TraderBook | null;
  symbol: string | null;
  detail: Record<string, unknown>;
}

export const TRADER_STATE_KEY = 'engine';

export interface TraderEngineState {
  key: typeof TRADER_STATE_KEY;
  /** No new entries while true. Exits continue. */
  paused: boolean;
  /** No order of any kind while true. */
  killed: boolean;
  /** Caller label of the last pause, resume or kill change. */
  changedBy: string | null;
  changedAt: number | null;
  evaluateNowRequestedAt: number | null;
  flattenRequestedAt: number | null;
  heartbeatAt: number | null;
  engineVersion: number | null;
}

export const DEFAULT_ENGINE_STATE: TraderEngineState = {
  key: TRADER_STATE_KEY,
  paused: false,
  killed: false,
  changedBy: null,
  changedAt: null,
  evaluateNowRequestedAt: null,
  flattenRequestedAt: null,
  heartbeatAt: null,
  engineVersion: null,
};
