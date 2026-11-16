import type { Liquidity, OrderSide, OrderType } from './types';

export interface BrokerQuote {
  symbol: string;
  bid: number;
  ask: number;
  /** Time of the quote, epoch ms. */
  t: number;
}

export interface BrokerOrder {
  orderId: string;
  symbol: string;
  side: OrderSide;
  type: OrderType;
  /** Required for a limit order, ignored for a market order. */
  limitPrice: number | null;
  qty: number;
  /** The symbol's price tick. */
  tickSize: number;
  /** When the order was placed, epoch ms. Set by place(). */
  createdAt: number;
  /** The order expires at the first event whose time is at or after this. Null never expires. */
  expiresAt: number | null;
  /** True once the order has passed its arrival check at the venue. Only an arrived order can fill. Set by the broker. */
  arrived: boolean;
}

export interface BrokerConfig {
  /** Fee rate on a resting limit fill, for example 0.0002. */
  makerFee: number;
  /** Fee rate on a market fill, for example 0.0005. */
  takerFee: number;
  /** A market order fills this many basis points beyond the far touch. */
  marketSlippageBps: number;
  /** Keep this small in production (about 500 ms): a market order fills at the stored quote. */
  quoteStaleMs: number;
  /** Time an order needs to reach the venue, keep it at or above the 100 ms snapshot interval of the feed. */
  ackLatencyMs: number;
  /** A quote stamped later than now + maxFutureSkewMs is dropped. */
  maxFutureSkewMs: number;
}

export const BROKER_REJECT_REASONS = [
  'invalid_order',
  'duplicate_order',
  'no_fresh_quote',
  'would_cross',
] as const;
export type BrokerRejectReason = (typeof BROKER_REJECT_REASONS)[number];

export type BrokerEvent =
  | { kind: 'accepted'; orderId: string; t: number }
  | {
      kind: 'fill';
      orderId: string;
      symbol: string;
      side: OrderSide;
      price: number;
      qty: number;
      fee: number;
      liquidity: Liquidity;
      t: number;
      bid: number;
      ask: number;
    }
  | { kind: 'rejected'; orderId: string; t: number; reason: BrokerRejectReason }
  | { kind: 'expired'; orderId: string; t: number }
  | { kind: 'cancelled'; orderId: string; t: number };

export type NewBrokerOrder = Omit<BrokerOrder, 'createdAt' | 'arrived'>;

export interface BrokerRestore {
  /** Orders that were resting when the engine stopped, in placement order. */
  orders: readonly BrokerOrder[];
  /** The engine's clock at restore, epoch ms. */
  now: number;
}

export class PaperBroker {
  private readonly config: BrokerConfig;
  private restingOrders: BrokerOrder[];
  private readonly quotes: Map<string, BrokerQuote>;
  private readonly droppedRestoreOrderIds: string[];

  constructor(config: BrokerConfig, restore?: BrokerRestore) {
    if (!Number.isFinite(config.makerFee) || config.makerFee < 0) {
      throw new RangeError(`makerFee ${config.makerFee} must be a finite number >= 0`);
    }
    if (!Number.isFinite(config.takerFee) || config.takerFee < 0) {
      throw new RangeError(`takerFee ${config.takerFee} must be a finite number >= 0`);
    }
    if (!Number.isFinite(config.marketSlippageBps) || config.marketSlippageBps < 0) {
      throw new RangeError(`marketSlippageBps ${config.marketSlippageBps} must be a finite number >= 0`);
    }
    if (!Number.isFinite(config.quoteStaleMs) || config.quoteStaleMs <= 0) {
      throw new RangeError(`quoteStaleMs ${config.quoteStaleMs} must be a finite number > 0`);
    }
    if (!Number.isFinite(config.ackLatencyMs) || config.ackLatencyMs <= 0) {
      throw new RangeError(`ackLatencyMs ${config.ackLatencyMs} must be a finite number > 0`);
    }
    if (!Number.isFinite(config.maxFutureSkewMs) || config.maxFutureSkewMs < 0) {
      throw new RangeError(`maxFutureSkewMs ${config.maxFutureSkewMs} must be a finite number >= 0`);
    }
    if (config.maxFutureSkewMs > config.ackLatencyMs) {
      throw new RangeError(
        `maxFutureSkewMs ${config.maxFutureSkewMs} must be <= ackLatencyMs ${config.ackLatencyMs}`,
      );
    }

    if (restore !== undefined && !Number.isFinite(restore.now)) {
      throw new RangeError(`restore.now ${restore.now} must be a finite number`);
    }

    this.config = { ...config };
    this.restingOrders = [];
    this.quotes = new Map();
    this.droppedRestoreOrderIds = [];

    if (restore) {
      const seenIds = new Set<string>();
      for (const order of restore.orders) {
        if (order == null || typeof order !== 'object') {
          this.droppedRestoreOrderIds.push(String(order));
          continue;
        }
        const canRest =
          typeof order.orderId === 'string' &&
          order.orderId.length > 0 &&
          typeof order.symbol === 'string' &&
          order.symbol.length > 0 &&
          this.isValidRestingLimit(order) &&
          typeof order.createdAt === 'number' &&
          Number.isFinite(order.createdAt) &&
          order.createdAt <= restore.now;

        if (canRest && !seenIds.has(order.orderId)) {
          seenIds.add(order.orderId);
          this.restingOrders.push({
            ...order,
            // An order can only have arrived once its latency window has passed. A stored flag that
            // says otherwise is not believed.
            arrived: order.arrived === true && order.createdAt + this.config.ackLatencyMs <= restore.now,
          });
        } else {
          this.droppedRestoreOrderIds.push(String(order.orderId));
        }
      }
    }
  }

  private isValidRestingLimit(order: {
    side: unknown;
    type: unknown;
    limitPrice: unknown;
    qty: unknown;
    tickSize: unknown;
    expiresAt: unknown;
  }): boolean {
    if (order.side !== 'buy' && order.side !== 'sell') {
      return false;
    }
    if (order.type !== 'limit') {
      return false;
    }
    if (
      typeof order.limitPrice !== 'number' ||
      !Number.isFinite(order.limitPrice) ||
      order.limitPrice <= 0
    ) {
      return false;
    }
    if (typeof order.qty !== 'number' || !Number.isFinite(order.qty) || order.qty <= 0) {
      return false;
    }
    if (typeof order.tickSize !== 'number' || !Number.isFinite(order.tickSize) || order.tickSize <= 0) {
      return false;
    }
    if (order.tickSize / order.limitPrice < 1e-12) {
      return false;
    }
    if (
      Math.abs(order.limitPrice / order.tickSize - Math.round(order.limitPrice / order.tickSize)) > 1e-6
    ) {
      return false;
    }
    if (order.expiresAt !== null && (typeof order.expiresAt !== 'number' || !Number.isFinite(order.expiresAt))) {
      return false;
    }
    return true;
  }

  /** Places an order at time t. */
  place(order: NewBrokerOrder, t: number): BrokerEvent[] {
    // 1. invalid_order checks
    const isPlacementTimeValid = Number.isFinite(t);
    const isExpiryValid =
      order.expiresAt === null || (Number.isFinite(order.expiresAt) && order.expiresAt > t);

    if (!isPlacementTimeValid || !isExpiryValid) {
      return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'invalid_order' }];
    }

    if (order.type === 'limit') {
      if (!this.isValidRestingLimit(order)) {
        return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'invalid_order' }];
      }
    } else if (order.type === 'market') {
      const isSideValid = order.side === 'buy' || order.side === 'sell';
      const isQtyValid = Number.isFinite(order.qty) && order.qty > 0;
      const isTickValid = Number.isFinite(order.tickSize) && order.tickSize > 0;
      if (!isSideValid || !isQtyValid || !isTickValid) {
        return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'invalid_order' }];
      }
    } else {
      return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'invalid_order' }];
    }

    // 2. duplicate_order check
    if (this.restingOrders.some((o) => o.orderId === order.orderId)) {
      return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'duplicate_order' }];
    }

    // 3. no_fresh_quote check
    const quote = this.quotes.get(order.symbol);
    if (!quote || t - quote.t > this.config.quoteStaleMs || quote.t > t) {
      return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'no_fresh_quote' }];
    }

    // 4. Market order fill
    if (order.type === 'market') {
      const price = this.slippedPrice(quote, order.side);
      const fee = this.config.takerFee * price * order.qty;
      if (!Number.isFinite(price) || price <= 0 || !Number.isFinite(fee)) {
        return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'invalid_order' }];
      }
      return [
        {
          kind: 'fill',
          orderId: order.orderId,
          symbol: order.symbol,
          side: order.side,
          price,
          qty: order.qty,
          fee,
          liquidity: 'taker',
          t,
          bid: quote.bid,
          ask: quote.ask,
        },
      ];
    }

    // 5. Limit order (always post-only)
    const eps = order.tickSize * 1e-6;
    const limitPrice = order.limitPrice!;
    if (order.side === 'buy' && limitPrice >= quote.ask - eps) {
      return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'would_cross' }];
    }
    if (order.side === 'sell' && limitPrice <= quote.bid + eps) {
      return [{ kind: 'rejected', orderId: order.orderId, t, reason: 'would_cross' }];
    }

    this.restingOrders.push({
      ...order,
      createdAt: t,
      arrived: false,
    });
    return [{ kind: 'accepted', orderId: order.orderId, t }];
  }

  /** Cancels a resting order. Returns [] when the id is not resting. */
  cancel(orderId: string, t: number): BrokerEvent[] {
    if (!Number.isFinite(t)) {
      return [];
    }
    const index = this.restingOrders.findIndex((o) => o.orderId === orderId);
    if (index === -1) {
      return [];
    }
    this.restingOrders.splice(index, 1);
    return [{ kind: 'cancelled', orderId, t }];
  }

  /** Feeds one top-of-book quote. now is the engine's own clock at receipt. */
  onQuote(quote: BrokerQuote, now: number): BrokerEvent[] {
    if (
      !Number.isFinite(now) ||
      !Number.isFinite(quote.bid) ||
      !Number.isFinite(quote.ask) ||
      !Number.isFinite(quote.t) ||
      quote.bid <= 0 ||
      quote.ask <= quote.bid ||
      quote.t > now + this.config.maxFutureSkewMs
    ) {
      return [];
    }

    const stored = this.quotes.get(quote.symbol);
    if (stored && quote.t < stored.t) {
      return [];
    }

    // 1. Store the quote
    this.quotes.set(quote.symbol, { ...quote });

    // 2. Expire: every resting order (ANY symbol) with expiresAt !== null && expiresAt <= quote.t
    const expiries: BrokerEvent[] = [];
    const remainingAfterExpiry: BrokerOrder[] = [];

    for (const o of this.restingOrders) {
      if (o.expiresAt !== null && o.expiresAt <= quote.t) {
        expiries.push({ kind: 'expired', orderId: o.orderId, t: quote.t });
      } else {
        remainingAfterExpiry.push(o);
      }
    }

    // 3. Process resting orders: latency rejection or fill
    // before arrival every doubt is resolved against the fill, so a move that may
    // have happened while the order was on its way, or while the stream was silent,
    // or while the engine was down, rejects the order instead of filling it.
    const processedEvents: BrokerEvent[] = [];
    const nextResting: BrokerOrder[] = [];

    for (const o of remainingAfterExpiry) {
      if (o.symbol !== quote.symbol) {
        nextResting.push(o);
        continue;
      }

      const liveAt = o.createdAt + this.config.ackLatencyMs;
      const eps = o.tickSize * 1e-6;
      const limitPrice = o.limitPrice!;
      const marketable =
        (o.side === 'buy' && limitPrice >= quote.ask - eps) ||
        (o.side === 'sell' && limitPrice <= quote.bid + eps);

      if (!o.arrived) {
        // Any accepted quote counts against an order that has not arrived, also one stamped at or
        // before the placement time: it is newer than the quote the order was placed on.
        if (marketable) {
          processedEvents.push({
            kind: 'rejected',
            orderId: o.orderId,
            t: quote.t,
            reason: 'would_cross',
          });
          continue;
        }
        if (quote.t >= liveAt && now >= liveAt) {
          nextResting.push({ ...o, arrived: true });
          continue;
        }
        nextResting.push(o);
        continue;
      }

      if (o.createdAt >= quote.t) {
        nextResting.push(o);
        continue;
      }

      // Order arrived: existing through-by-one-tick fill rule
      let isFilled = false;
      if (o.side === 'buy' && quote.ask <= limitPrice - o.tickSize + eps) {
        isFilled = true;
      } else if (o.side === 'sell' && quote.bid >= limitPrice + o.tickSize - eps) {
        isFilled = true;
      }

      if (isFilled) {
        const fee = this.config.makerFee * limitPrice * o.qty;
        processedEvents.push({
          kind: 'fill',
          orderId: o.orderId,
          symbol: o.symbol,
          side: o.side,
          price: limitPrice,
          qty: o.qty,
          fee,
          liquidity: 'maker',
          t: quote.t,
          bid: quote.bid,
          ask: quote.ask,
        });
        continue;
      }

      nextResting.push(o);
    }

    this.restingOrders = nextResting;

    // 4. Events returned in placement order, expiries first, then rejections and fills
    return [...expiries, ...processedEvents];
  }

  /** Expires orders by time alone (for symbols with no fresh quote). */
  onTime(t: number): BrokerEvent[] {
    if (!Number.isFinite(t)) {
      return [];
    }

    const expiries: BrokerEvent[] = [];
    const remaining: BrokerOrder[] = [];

    for (const o of this.restingOrders) {
      if (o.expiresAt !== null && o.expiresAt <= t) {
        expiries.push({ kind: 'expired', orderId: o.orderId, t });
      } else {
        remaining.push(o);
      }
    }

    this.restingOrders = remaining;
    return expiries;
  }

  /** Copies of the resting orders, in placement order. */
  resting(): BrokerOrder[] {
    return this.restingOrders.map((o) => ({ ...o }));
  }

  /** The last accepted quote of a symbol, or null. */
  lastQuote(symbol: string): BrokerQuote | null {
    const quote = this.quotes.get(symbol);
    return quote ? { ...quote } : null;
  }

  private slippedPrice(quote: BrokerQuote, side: OrderSide): number {
    return side === 'buy'
      ? quote.ask * (1 + this.config.marketSlippageBps / 10000)
      : quote.bid * (1 - this.config.marketSlippageBps / 10000);
  }

  /**
   * The price a market order of this side would fill at from the stored quote: the far touch moved
   * by the slippage. Null when the symbol has no stored quote or the price is not a positive finite
   * number. It does not test the quote's age: place() does.
   */
  marketFillPrice(symbol: string, side: OrderSide): number | null {
    const quote = this.quotes.get(symbol);
    if (!quote || (side !== 'buy' && side !== 'sell')) {
      return null;
    }
    const price = this.slippedPrice(quote, side);
    return Number.isFinite(price) && price > 0 ? price : null;
  }

  /** Ids of the restore orders the constructor refused, in the given order. */
  droppedOnRestore(): string[] {
    return [...this.droppedRestoreOrderIds];
  }
}
