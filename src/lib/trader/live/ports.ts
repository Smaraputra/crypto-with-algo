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
import type { LiveOrderRecord, LiveVenue } from './types';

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
  /** The fills of one order. */
  userTrades(q: { symbol: string; orderId: number }): Promise<PortTrade[]>;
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
  /** The right to RESOLVE an open row. It never changes `sentAt` or `attempts`. */
  takeLiveOrder(q: { venue: LiveVenue; clientId: string; owner: string; now: number; claimStaleMs: number }): Promise<LiveOrderRecord | null>;
  /** Writes an outcome on an open row this owner holds. False when no row matched. */
  recordLiveOrderResult(q: { venue: LiveVenue; clientId: string; owner: string; now: number; patch: PortOrderPatch }): Promise<boolean>;
}
