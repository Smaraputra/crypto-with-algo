/** Plain records of the trader engine. Every time is epoch milliseconds, every price is in quote units, every quantity in base units. */

export const TRADER_BOOKS = ['p1a', 'control', 'manual', 't80', 't80d', 'pc90', 'pc90d', 'mt90', 'mt90d', 'stf', 'stfd', 't80t', 't80e', 't80x', 'pc90p', 't80ep'] as const;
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
  /** The trail of a position whose book trails its stop: one unit as a price distance, and the best exit-side touch since the fill. Absent or null: no trail. */
  trail?: { unit: number; best: number } | null;
  /** Engine version 9: the take-profit price of a position whose book has a target. Absent or null: no target. */
  targetPrice?: number | null;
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
  /** Leverage the position was opened at. Its initial margin is qty * entryPrice / leverage. */
  leverage: number;
  /** Isolated-margin liquidation price fixed at entry. Null when the model gives none (a 1x long). */
  liquidationPrice: number | null;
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
  /** When the engine finished the last flatten request. A request is open while flattenRequestedAt is later than this. */
  flattenHandledAt: number | null;
  /** Open time of the last bar whose entries the engine finished placing. */
  lastEvaluatedBarT: number | null;
  heartbeatAt: number | null;
  engineVersion: number | null;
  /** Instance id of the one engine process that may trade. Written only by the store's lease functions. */
  leaseOwner: string | null;
  /** When that instance last took or renewed the lease. */
  leaseAt: number | null;
}

export const DEFAULT_ENGINE_STATE: TraderEngineState = {
  key: TRADER_STATE_KEY,
  paused: false,
  killed: false,
  changedBy: null,
  changedAt: null,
  evaluateNowRequestedAt: null,
  flattenRequestedAt: null,
  flattenHandledAt: null,
  lastEvaluatedBarT: null,
  heartbeatAt: null,
  engineVersion: null,
  leaseOwner: null,
  leaseAt: null,
};

/** What a caller may patch. The row key and the lease can never be patched. */
export type TraderStatePatch = Partial<Omit<TraderEngineState, 'key' | 'leaseOwner' | 'leaseAt' | 'heartbeatAt' | 'engineVersion'>>;

/** One row per book: what the paper account started with and the day fields of the daily loss stop. */
export interface TraderAccountRecord {
  book: TraderBook;
  /** Paper balance the book started with, in USDT. */
  startBalance: number;
  /** Leverage of new positions of this book. */
  leverage: number;
  /** UTC day (YYYY-MM-DD) the two day fields belong to. */
  dayKey: string;
  /** Equity at 00:00 UTC of dayKey, or at the first mark of that day. */
  equityAtDayStart: number;
  /** Lowest marked equity seen on dayKey. */
  dayLowEquity: number;
  updatedAt: number;
}

export const FUNDING_MARK_SOURCES = ['venue', 'feed_mid'] as const;
export type FundingMarkSource = (typeof FUNDING_MARK_SOURCES)[number];

/** One funding settlement charged to one position. Written once per (positionId, fundingTime). */
export interface TraderFundingRecord {
  positionId: string;
  book: TraderBook;
  symbol: string;
  /** Settlement time of the venue, epoch ms. */
  fundingTime: number;
  /** The settled funding rate as a fraction (0.0001 is 1 bp). */
  rate: number;
  /** Mark price the payment was computed at. */
  markPrice: number;
  /** 'venue': the mark price of the venue's settlement row. 'feed_mid': the engine's own mid, used when the venue row carried none. */
  markSource: FundingMarkSource;
  side: PositionSide;
  qty: number;
  /** In quote units. Positive is paid by the book, negative is received. */
  amount: number;
  recordedAt: number;
}

/**
 * The readings a history is kept of, each from the stored score row of a closed bar:
 * 'trend' and 'momentum' are v8 category scores, 'price4' is the fixed-weight composite of the four
 * price categories (trend, momentum, volume, volatility), 'supertrend' is the SuperTrend direction
 * of the scoring window (+1 up, -1 down).
 */
export const READING_KINDS = ['trend', 'price4', 'momentum', 'supertrend'] as const;
export type ReadingKind = (typeof READING_KINDS)[number];

export const READING_SOURCES = ['engine', 'seed'] as const;
export type ReadingSource = (typeof READING_SOURCES)[number];

/**
 * One category reading of one closed bar, kept as a history a rule can rank a new reading against.
 * Unique by (symbol, interval, kind, scorerVersion, barT). It carries no engine version on purpose:
 * an engine version starts new score rows, and a history must outlive that. Written once and never
 * updated. A reading that is not a finite number is not stored: it is a missing bar.
 */
export interface TraderReadingRecord {
  symbol: string;
  interval: string;
  /** Open time of the bar the reading belongs to. */
  barT: number;
  kind: ReadingKind;
  /** SCORER_CONFIG_VERSION of the code that computed it. Readings of another version are another history. */
  scorerVersion: number;
  value: number;
  /** 'engine': taken from the score row the engine stored for the bar. 'seed': computed by the seed script from perpetual klines. */
  source: ReadingSource;
  /** How many closed bars the scoring window held. */
  candles: number;
  createdAt: number;
}

/** One scored bar. The engine scores USDT-M perpetual bars, never spot bars. */
export interface TraderScoreRecord {
  symbol: string;
  interval: string;
  /** Open time of the scored bar. */
  barT: number;
  engineVersion: number;
  /** Market the candles came from. */
  source: 'perp';
  score: number;
  tier: string;
  components: Array<{ category: string; score: number; weight: number }>;
  /** What went in, for the explain query. */
  inputs: { candles: number; htfCandles: number; hasFutures: boolean; hasSentiment: boolean; hasHtf: boolean };
  /** SuperTrend direction (10, 3) of the scoring window: +1 up, -1 down. Null or absent on rows written before it was stored. */
  supertrendDir?: 1 | -1 | null;
  /** The production v8 score of the same bar (computed on SPOT candles) when a stored row exists. Comparison only, never an input of a decision. */
  spotScore: number | null;
  createdAt: number;
}
