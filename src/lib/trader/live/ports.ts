/**
 * What the leveraged follower needs from the venue and from its store, as interfaces.
 *
 * The follower's logic is written against these, so a test can hand it a fake venue that holds
 * positions and stops and a fake store that holds rows. In the service the venue port is built from
 * `VenueReads` and `VenueWrites` (src/lib/execution/binance-venue-*.ts), whose methods have these
 * shapes, and the store port from the functions of `trade-store.ts`, `order-store.ts` and
 * `state-store.ts`.
 *
 * Facts of the venue the logic relies on, probed on the demo venue on 2026-11-21:
 *  - a stop (conditional order) is NOT a regular open order. It is in the open algo list while it
 *    rests (`algoStatus: NEW`).
 *  - a stop does NOT go away when its position closes. It must be cancelled.
 *  - a triggered stop reads `FINISHED` and names the order it created in `actualOrderId`. The fill
 *    is in the trade list under that order id.
 *  - a cancel of a stop that is gone answers -2011, whether it was cancelled or triggered.
 *  - right after a confirmed cancel the stop can still read `NEW` for a moment.
 *  - the answer of a market order has no average price. The order query has.
 *  - an unknown order and an unknown algo order both answer "not found" (the read gives null).
 */
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { TraderBook, TraderPositionRecord } from '../types';
import type { LiveBracket } from './plan';
import type {
  LiveCloseCause,
  LiveEndReason,
  LiveFinding,
  LiveFlattenResult,
  LiveHaltReason,
  LiveOrderRecord,
  LivePhase,
  LiveState,
  LiveTradeRecord,
  LiveTradeResult,
  LiveTradeStop,
  LiveVenue,
} from './types';

/** A regular order as the venue reports it. */
export interface PortOrder {
  orderId: number;
  clientOrderId: string;
  symbol: string;
  /** The venue's word: NEW, PARTIALLY_FILLED, FILLED, CANCELED, EXPIRED, REJECTED and so on. */
  status: string;
  side: string;
  origQty: number;
  executedQty: number;
  /** 0 when the venue sent none. */
  avgPrice: number;
  reduceOnly: boolean;
  updateTime: number;
}

/** A conditional (algo) order as the venue reports it. */
export interface PortAlgoOrder {
  algoId: number;
  clientAlgoId: string;
  symbol: string;
  side: string;
  type: string;
  /** NEW while it rests, FINISHED once it triggered, CANCELED after a cancel. Empty when the venue sent none. */
  algoStatus: string;
  triggerPrice: number;
  quantity: number;
  reduceOnly: boolean;
  closePosition: boolean;
  workingType: string;
  /** The order the trigger created, or null. */
  actualOrderId: number | null;
}

/** One fill. */
export interface PortTrade {
  id: number;
  orderId: number;
  symbol: string;
  side: string;
  price: number;
  qty: number;
  realizedPnl: number;
  commission: number;
  commissionAsset: string;
  time: number;
}

export interface PortPosition {
  symbol: string;
  /** Signed: above 0 long, below 0 short. */
  positionAmt: number;
  entryPrice: number;
  /** 0 when the venue gives none. */
  liquidationPrice: number;
}

/** What an error of a venue call says about the request. The same three words as `venueOutcome`. */
export type PortOutcome = 'not_sent' | 'refused' | 'unknown';

/** The order calls of the venue. */
export interface OrderVenuePort {
  readonly venue: LiveVenue;
  bookTicker(symbol: string): Promise<{ bid: number; ask: number; time: number }>;
  /** The order with this client id, or null when the venue does not know it. */
  orderByClientId(symbol: string, clientOrderId: string): Promise<PortOrder | null>;
  /** The algo order with this client id, or null when the venue does not know it. */
  algoOrderByClientId(clientAlgoId: string): Promise<PortAlgoOrder | null>;
  /** The fills of one order (`orderId`), or every fill of the coin in a time range. */
  userTrades(q: { symbol: string; orderId?: number; startTime?: number; endTime?: number }): Promise<PortTrade[]>;
  marketOrder(args: {
    symbol: string;
    side: 'BUY' | 'SELL';
    quantity: number;
    reduceOnly: boolean;
    clientOrderId: string;
  }): Promise<PortOrder>;
  stopMarketOrder(args: {
    symbol: string;
    side: 'BUY' | 'SELL';
    triggerPrice: number;
    quantity: number;
    clientAlgoId: string;
  }): Promise<{ algoId: number; clientAlgoId: string }>;
  cancelAlgoOrder(args: { symbol: string; algoId: number }): Promise<void>;
  /** What a thrown error says about the request that threw it. */
  outcomeOf(err: unknown): PortOutcome;
  /** The venue's code of a thrown error, or null. */
  codeOf(err: unknown): number | null;
}

/** The fields a result may set on an order row. */
export interface PortOrderPatch {
  status?: LiveOrderRecord['status'];
  reason?: string | null;
  venueCode?: number | null;
  venueOrderId?: number | null;
  triggeredOrderId?: number | null;
  venueStatus?: string | null;
  executedQty?: number | null;
  avgPrice?: number | null;
  venueBid?: number | null;
  venueAsk?: number | null;
  venueT?: number | null;
}

/** The order rows of the store. */
export interface OrderStorePort {
  getLiveOrder(venue: LiveVenue, clientId: string): Promise<LiveOrderRecord | null>;
  /** The right to SEND a row, once. Null when the row was sent already or another pass holds it. */
  claimLiveSend(q: { venue: LiveVenue; clientId: string; owner: string; now: number; claimStaleMs: number }): Promise<LiveOrderRecord | null>;
  /**
   * Gives back the right to send, for a send that NEVER LEFT THIS PROCESS (the venue client refused
   * it before any request was made). Only the owner, only a pending row it claimed and that holds
   * no venue order id: the row is unsent again and the same client id can be sent later. False when
   * no row matched.
   */
  releaseLiveSend(q: { venue: LiveVenue; clientId: string; owner: string; now: number; venueCode: number | null }): Promise<boolean>;
  /** The right to RESOLVE an open row. It never changes `sentAt` or `attempts`. */
  takeLiveOrder(q: { venue: LiveVenue; clientId: string; owner: string; now: number; claimStaleMs: number }): Promise<LiveOrderRecord | null>;
  /** Writes an outcome on an open row this owner holds. False when no row matched. */
  recordLiveOrderResult(q: { venue: LiveVenue; clientId: string; owner: string; now: number; patch: PortOrderPatch }): Promise<boolean>;
}

/** What the venue holds, read once at the start of a tick and handed to every step of that tick. */
export interface VenueSnapshot {
  /** When the reads started. Steps compare venue row times against this, so it stays the read's
   * start even when the read is slow. */
  t: number;
  /** When the reads finished, on the same clock as `t`. First-seen times are stamped with this, so
   * a slow first read cannot shorten a wait that runs from it. */
  readT: number;
  /** Positions that are not flat. */
  positions: readonly PortPosition[];
  /** Regular orders resting on the venue. */
  openOrders: ReadonlyArray<{ symbol: string; clientOrderId: string }>;
  /** Conditional orders resting on the venue. */
  algoOrders: readonly PortAlgoOrder[];
}

/** The venue calls the steps of one trade need beside the order calls. */
export interface TradeVenuePort extends OrderVenuePort {
  /** Puts a coin on isolated margin. 'unchanged' when it already was. */
  setIsolatedMargin(symbol: string): Promise<'set' | 'unchanged'>;
  /** Sets the leverage of a coin and resolves with what the venue says it set. */
  setLeverage(symbol: string, leverage: number): Promise<{ leverage: number; maxNotionalValue: number | null }>;
  /** The margin type and leverage the venue holds for a coin, or null when it reports none. */
  symbolConfig(symbol: string): Promise<{ symbol: string; marginType: string; leverage: number; maxNotionalValue: number | null } | null>;
  /** Forced orders (liquidations) of a coin since a time. */
  forceOrders(q: { symbol: string; startTime: number }): Promise<Array<{ orderId: number; time: number; autoCloseType: string; executedQty: number }>>;
  /** Funding payments of a coin in a time range, signed: above 0 was received. */
  fundingIncome(q: { symbol: string; startTime: number; endTime: number }): Promise<Array<{ income: number; time: number }>>;
}

/** The fields a transition may set on a trade row. */
export interface PortTradePatch {
  phase?: LivePhase;
  endReason?: LiveEndReason | null;
  leverageConfirmed?: number | null;
  leverageConfirmedAt?: number | null;
  entry?: { qty: number; avgPrice: number; t: number } | null;
  stop?: LiveTradeStop | null;
  venueLiqPrice?: number | null;
  closeCause?: LiveCloseCause | null;
  closeStartedAt?: number | null;
  flatAt?: number | null;
  closeSeq?: number | null;
}

/** The store calls the steps of one trade need beside the order rows. */
export interface TradeStorePort extends OrderStorePort {
  /** Inserts an order row. False when a row with that client id exists already. */
  insertLiveOrder(rec: LiveOrderRecord): Promise<boolean>;
  /** The order rows of a trade, oldest first. */
  listLiveOrdersOfTrade(venue: LiveVenue, tradeId: string): Promise<LiveOrderRecord[]>;
  /** Changes a trade only while its phase is one of `from`. Null when no row matched. */
  transitionLiveTrade(q: { venue: LiveVenue; tradeId: string; from: readonly LivePhase[]; patch: PortTradePatch; now: number }): Promise<LiveTradeRecord | null>;
  /** Writes the result once, on a closed row without one. */
  writeLiveTradeResult(q: { venue: LiveVenue; tradeId: string; result: LiveTradeResult; now: number }): Promise<boolean>;
  /** The next number of a finished trade: 1, 2, 3 and so on. */
  nextLiveCloseSeq(q: { venue: LiveVenue; now: number }): Promise<number>;
  /** Halts the follower. True when this call set the halt. */
  haltLive(q: { venue: LiveVenue; reason: LiveHaltReason; now: number }): Promise<boolean>;
}

/** The venue calls a whole pass of the follower needs beside those of one trade. */
export interface FollowerVenuePort extends TradeVenuePort {
  /**
   * Positions, regular open orders and open algo orders of the account, read together. `t` is the
   * time the reads began. It throws when any of the three reads fails: a pass never works on half
   * a picture.
   */
  readSnapshot(): Promise<VenueSnapshot>;
  /** USDT the account can still put up as margin, and the margin its positions and orders hold. */
  readBalance(): Promise<{ availableBalance: number; marginInUse: number }>;
  /** Cancels every regular open order of a coin (never a stop: a stop is an algo order). */
  cancelOpenOrders(symbol: string): Promise<void>;
}

/** The store calls a whole pass of the follower needs beside those of one trade. */
export interface FollowerStorePort extends TradeStorePort {
  getLiveState(venue: LiveVenue): Promise<LiveState>;
  /** Rows that hold their coin (planned, entering, open, protected, closing). */
  listActiveLiveTrades(venue: LiveVenue): Promise<LiveTradeRecord[]>;
  /**
   * Inserts a trade row. 'coin_taken': another active row holds the coin. 'recovery_taken':
   * another row already claims that loss. 'exists': the trade id is known. One reason is reported.
   */
  insertLiveTrade(rec: LiveTradeRecord): Promise<'inserted' | 'exists' | 'coin_taken' | 'recovery_taken'>;
  /** Those of the given trade ids that have a row. */
  existingLiveTradeIds(venue: LiveVenue, tradeIds: readonly string[]): Promise<string[]>;
  /** Rows with a closeSeq, the latest first, at most `limit`. */
  listFinishedLiveTrades(venue: LiveVenue, limit: number): Promise<LiveTradeRecord[]>;
  /** Closed rows whose result is null, oldest flat time first. */
  listLiveTradesWithoutResult(venue: LiveVenue): Promise<LiveTradeRecord[]>;
  /** Every loss (a trade id) some row claims. */
  listRecoveredTradeIds(venue: LiveVenue): Promise<string[]>;
  /** Entry rows sent with fromMs <= sentAt < toMs. */
  countLiveEntriesSent(q: { venue: LiveVenue; fromMs: number; toMs: number }): Promise<number>;
  recordLiveReconcile(q: { venue: LiveVenue; now: number; ok: boolean; findings: readonly LiveFinding[] }): Promise<void>;
  setLiveNaked(q: { venue: LiveVenue; symbols: readonly string[]; now: number }): Promise<void>;
  /** Marks the flatten request made at `requestedAt` as handled. False when it is no longer the pending one. */
  markLiveFlattenHandled(q: { venue: LiveVenue; requestedAt: number; result: LiveFlattenResult; now: number }): Promise<boolean>;
}

/** What the follower reads of the paper trader. It never writes there. */
export interface PaperPort {
  /** Paper positions of the given books whose entry time is at or after `sinceMs`, open or closed. */
  listPositionsEnteredSince(books: readonly TraderBook[], sinceMs: number): Promise<TraderPositionRecord[]>;
  getPosition(positionId: string): Promise<TraderPositionRecord | null>;
  /** The signal bar and the reason of the paper entry order, for the record. Nulls when not found. */
  entryDetail(position: TraderPositionRecord): Promise<{ signalBarT: number | null; reason: string | null }>;
}

/** What the service knows of each coin: the venue's filter and the account's first bracket. */
export interface MarketPort {
  filterOf(symbol: string): ParsedVenueFilter | undefined;
  bracketOf(symbol: string): LiveBracket | undefined;
}
