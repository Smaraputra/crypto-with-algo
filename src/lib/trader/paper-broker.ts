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
  /** Time an order needs to reach the venue. A limit order cannot fill before createdAt + ackLatencyMs. */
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

export type NewBrokerOrder = Omit<BrokerOrder, 'createdAt'>;

export class PaperBroker {
  private readonly config: BrokerConfig;
  private restingOrders: BrokerOrder[];
  private readonly quotes: Map<string, BrokerQuote>;

  /** resting restores orders after a restart, kept in the given order. */
  constructor(config: BrokerConfig, resting?: readonly BrokerOrder[]) {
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
    if (!Number.isFinite(config.ackLatencyMs) || config.ackLatencyMs < 0) {
      throw new RangeError(`ackLatencyMs ${config.ackLatencyMs} must be a finite number >= 0`);
    }
    if (!Number.isFinite(config.maxFutureSkewMs) || config.maxFutureSkewMs < 0) {
      throw new RangeError(`maxFutureSkewMs ${config.maxFutureSkewMs} must be a finite number >= 0`);
    }

    this.config = { ...config };
    this.restingOrders = [];
    this.quotes = new Map();

    if (resting) {
      const seenIds = new Set<string>();
      for (const order of resting) {
        // Only a well-formed limit order can rest. A restored market order or a missing limit
        // price would otherwise reach the fill rule with a null price.
        const wellFormed =
          order.type === 'limit' &&
          (order.side === 'buy' || order.side === 'sell') &&
          typeof order.limitPrice === 'number' &&
          Number.isFinite(order.limitPrice) &&
          order.limitPrice > 0 &&
          Number.isFinite(order.qty) &&
          order.qty > 0 &&
          Number.isFinite(order.tickSize) &&
          order.tickSize > 0 &&
          Number.isFinite(order.createdAt) &&
          (order.expiresAt === null || Number.isFinite(order.expiresAt));
        if (wellFormed && !seenIds.has(order.orderId)) {
          seenIds.add(order.orderId);
          this.restingOrders.push({ ...order });
        }
      }
    }
  }

  /** Places an order at time t. */
  place(order: NewBrokerOrder, t: number): BrokerEvent[] {
    // 1. invalid_order checks
    const isSideValid = order.side === 'buy' || order.side === 'sell';
    const isTypeValid = order.type === 'limit' || order.type === 'market';
    const isQtyValid = Number.isFinite(order.qty) && order.qty > 0;
    const isTickValid = Number.isFinite(order.tickSize) && order.tickSize > 0;
    const isPlacementTimeValid = Number.isFinite(t);
    const isExpiryValid =
      order.expiresAt === null || (Number.isFinite(order.expiresAt) && order.expiresAt > t);

    let isLimitValid = true;
    if (order.type === 'limit') {
      if (order.limitPrice === null || !Number.isFinite(order.limitPrice) || order.limitPrice <= 0) {
        isLimitValid = false;
      } else if (order.tickSize / order.limitPrice < 1e-12) {
        isLimitValid = false;
      } else if (
        Math.abs(order.limitPrice / order.tickSize - Math.round(order.limitPrice / order.tickSize)) > 1e-6
      ) {
        isLimitValid = false;
      }
    }

    if (
      !isSideValid ||
      !isTypeValid ||
      !isQtyValid ||
      !isTickValid ||
      !isPlacementTimeValid ||
      !isExpiryValid ||
      !isLimitValid
    ) {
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
      const price =
        order.side === 'buy'
          ? quote.ask * (1 + this.config.marketSlippageBps / 10000)
          : quote.bid * (1 - this.config.marketSlippageBps / 10000);
      const fee = this.config.takerFee * price * order.qty;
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
    const processedEvents: BrokerEvent[] = [];
    const nextResting: BrokerOrder[] = [];

    for (const o of remainingAfterExpiry) {
      if (o.symbol === quote.symbol && o.createdAt < quote.t) {
        const liveAt = o.createdAt + this.config.ackLatencyMs;
        const eps = o.tickSize * 1e-6;
        const limitPrice = o.limitPrice!;

        if (quote.t < liveAt) {
          // In latency window (order on its way). If marketable, reject would_cross.
          const marketable =
            (o.side === 'buy' && limitPrice >= quote.ask - eps) ||
            (o.side === 'sell' && limitPrice <= quote.bid + eps);

          if (marketable) {
            processedEvents.push({
              kind: 'rejected',
              orderId: o.orderId,
              t: quote.t,
              reason: 'would_cross',
            });
            continue;
          }
          nextResting.push(o);
          continue;
        }

        // quote.t >= liveAt: through-by-one-tick fill rule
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
}
