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
  /**
   * An order not yet arrived is judged on the first quote at or after its arrival time. When that
   * quote comes more than this long after the arrival time, the venue judged the order on prices the
   * engine never saw, so it is rejected as arrival_gap.
   */
  maxArrivalGapMs: number;
}

export const BROKER_REJECT_REASONS = [
  'invalid_order',
  'duplicate_order',
  'no_fresh_quote',
  'would_cross',
  'arrival_gap',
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

/** A resting order with the broker's own bookkeeping, never handed out. */
interface RestingOrder extends BrokerOrder {
  /** Time of the quote that marked the arrival. Only a later quote can fill the order. Null before arrival. */
  arrivedQuoteT: number | null;
  /** The cancel asked for this order takes effect at this time, until then it can still fill. Null: no cancel asked. */
  cancelAt: number | null;
  /** Set by holdArrival: a tick quote does not judge this order's arrival. Always false once it has arrived. */
  holdArrival: boolean;
}

export interface BrokerRestore {
  /** Orders that were resting when the engine stopped, in placement order. */
  orders: readonly BrokerOrder[];
  /** The engine's clock at restore, epoch ms. */
  now: number;
}

export class PaperBroker {
  private readonly config: BrokerConfig;
  private restingOrders: RestingOrder[];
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
    if (!Number.isFinite(config.maxArrivalGapMs) || config.maxArrivalGapMs <= 0) {
      throw new RangeError(`maxArrivalGapMs ${config.maxArrivalGapMs} must be a finite number > 0`);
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
          // An order can only have arrived once its latency window has passed. A stored flag that
          // says otherwise is not believed.
          const arrived = order.arrived === true && order.createdAt + this.config.ackLatencyMs <= restore.now;
          this.restingOrders.push({
            ...order,
            arrived,
            // A restored order can only fill on a quote after the restore: a replayed tape stamped
            // at or before it is not a new price.
            arrivedQuoteT: arrived ? restore.now : null,
            cancelAt: null,
            holdArrival: false,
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
      arrivedQuoteT: null,
      cancelAt: null,
      holdArrival: false,
    });
    return [{ kind: 'accepted', orderId: order.orderId, t }];
  }

  /** The age beyond which a stored quote is too old to price an order (the config's quoteStaleMs). */
  get quoteStaleMs(): number {
    return this.config.quoteStaleMs;
  }

  /**
   * Asks for a resting order to be cancelled at time t. The cancel needs ackLatencyMs to reach the
   * venue: until t + ackLatencyMs the order can still fill or expire, and its 'cancelled' event comes
   * from the first onQuote or onTime at or after that time. True when the order was resting and its
   * cancel is now pending (a second ask keeps the first time). False for an order that is not
   * resting (filled, expired, rejected, cancelled or never placed) or a time that is not finite.
   * A cancel asked with a time before the order was placed counts from the placement: an order
   * stamped at its send can be cancelled by a caller that still holds the tick's earlier clock.
   */
  cancel(orderId: string, t: number): boolean {
    if (!Number.isFinite(t)) {
      return false;
    }
    const order = this.restingOrders.find((o) => o.orderId === orderId);
    if (!order) {
      return false;
    }
    if (order.cancelAt === null) {
      order.cancelAt = Math.max(t, order.createdAt) + this.config.ackLatencyMs;
    }
    return true;
  }

  /**
   * Replaces the stored quote of a symbol with a newer one, so an order about to be placed at sentAt
   * is priced on the market as it is then and not as it was when the tick started. It judges nothing:
   * no arrival, no fill, no expiry and no cancel comes from it, so a quote read in the middle of a
   * tick can never act on a resting order (onQuote, once per tick, stays the only judge of fills).
   * True when the quote was stored. False for a quote that is not valid, is later than sentAt, or is
   * not newer than the stored one.
   */
  reprice(quote: BrokerQuote, sentAt: number): boolean {
    if (
      !Number.isFinite(sentAt) ||
      !quote ||
      typeof quote.symbol !== 'string' ||
      quote.symbol.length === 0 ||
      !Number.isFinite(quote.bid) ||
      !Number.isFinite(quote.ask) ||
      !Number.isFinite(quote.t) ||
      quote.bid <= 0 ||
      quote.ask <= quote.bid ||
      quote.t > sentAt
    ) {
      return false;
    }
    const stored = this.quotes.get(quote.symbol);
    if (stored && quote.t <= stored.t) {
      return false;
    }
    this.quotes.set(quote.symbol, { symbol: quote.symbol, bid: quote.bid, ask: quote.ask, t: quote.t });
    return true;
  }

  /** The resting orders that have not arrived yet, in placement order, each with the time it reaches the venue. */
  pendingArrivals(): Array<{ orderId: string; symbol: string; liveAt: number }> {
    return this.restingOrders
      .filter((o) => !o.arrived)
      .map((o) => ({ orderId: o.orderId, symbol: o.symbol, liveAt: o.createdAt + this.config.ackLatencyMs }));
  }

  /**
   * Holds (or releases) the arrival judgement of a resting order that has not arrived: while held,
   * onQuote neither rejects the order as would_cross nor marks it arrived. The caller holds an order
   * whose arrival quote is known to be on its way (arrive judges it when it comes), because the quote
   * onQuote holds is older than the arrival. The bound on the wait stays: a quote more than
   * maxArrivalGapMs after the arrival time still rejects it as arrival_gap. Expiry and cancel are not
   * affected. True when the order is resting and has not arrived (the flag is then set to `hold`),
   * false, with nothing changed, for any other order.
   */
  holdArrival(orderId: string, hold: boolean): boolean {
    const o = this.restingOrders.find((x) => x.orderId === orderId);
    if (!o || o.arrived) {
      return false;
    }
    o.holdArrival = hold;
    return true;
  }

  /** 'pending': resting and not arrived. 'arrived': resting and arrived. 'gone': not resting. */
  arrivalState(orderId: string): 'pending' | 'arrived' | 'gone' {
    const o = this.restingOrders.find((x) => x.orderId === orderId);
    if (!o) return 'gone';
    return o.arrived ? 'arrived' : 'pending';
  }

  /**
   * Judges the ARRIVAL of one resting order on a quote the feed really received at or after the
   * order's arrival time, and nothing else: it can mark the order arrived or reject it, it never
   * fills, never expires or cancels an order, and never replaces the stored quote. `quote.t` is the
   * receipt time, `now` the engine's clock.
   *
   * No event and no change when the order is not resting, has arrived already, the quote is not
   * valid, is earlier than the arrival time or later than now, or the order had already ended by its
   * expiry or pending cancel at that time (onQuote and onTime end it). Otherwise, as onQuote judges:
   * a marketable quote rejects it as would_cross, a quote more than maxArrivalGapMs after the arrival
   * time as arrival_gap, and any other quote marks it arrived, so that only a LATER quote can fill it.
   */
  arrive(orderId: string, quote: { bid: number; ask: number; t: number }, now: number): BrokerEvent[] {
    if (
      !Number.isFinite(now) ||
      !quote ||
      !Number.isFinite(quote.bid) ||
      !Number.isFinite(quote.ask) ||
      !Number.isFinite(quote.t) ||
      quote.bid <= 0 ||
      quote.ask <= quote.bid ||
      quote.t > now
    ) {
      return [];
    }
    const o = this.restingOrders.find((x) => x.orderId === orderId);
    if (!o || o.arrived) {
      return [];
    }
    const liveAt = o.createdAt + this.config.ackLatencyMs;
    if (quote.t < liveAt) {
      return [];
    }
    if (this.endAt(o, quote.t) !== null) {
      return [];
    }
    const eps = o.tickSize * 1e-6;
    const limitPrice = o.limitPrice!;
    const marketable =
      (o.side === 'buy' && limitPrice >= quote.ask - eps) || (o.side === 'sell' && limitPrice <= quote.bid + eps);
    if (marketable || quote.t - liveAt > this.config.maxArrivalGapMs) {
      this.restingOrders = this.restingOrders.filter((x) => x !== o);
      return [{ kind: 'rejected', orderId: o.orderId, t: quote.t, reason: marketable ? 'would_cross' : 'arrival_gap' }];
    }
    o.arrived = true;
    o.arrivedQuoteT = quote.t;
    o.holdArrival = false;
    return [];
  }

  /** The end of a resting order at time t by its expiry or its pending cancel, whichever came first, or null. */
  private endAt(o: RestingOrder, t: number): BrokerEvent | null {
    const expired = o.expiresAt !== null && o.expiresAt <= t;
    const cancelled = o.cancelAt !== null && o.cancelAt <= t;
    if (expired && (!cancelled || o.expiresAt! <= o.cancelAt!)) {
      return { kind: 'expired', orderId: o.orderId, t };
    }
    if (cancelled) {
      return { kind: 'cancelled', orderId: o.orderId, t };
    }
    return null;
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

    // 2. Expire or cancel: every resting order (ANY symbol) whose expiry or pending cancel is at or
    // before quote.t. A cancel that has reached the venue beats a fill on this quote.
    const expiries: BrokerEvent[] = [];
    const remainingAfterExpiry: RestingOrder[] = [];

    for (const o of this.restingOrders) {
      const end = this.endAt(o, quote.t);
      if (end !== null) {
        expiries.push(end);
      } else {
        remainingAfterExpiry.push(o);
      }
    }

    // 3. Process resting orders: latency rejection or fill
    // before arrival every doubt is resolved against the fill, so a move that may
    // have happened while the order was on its way, or while the stream was silent,
    // or while the engine was down, rejects the order instead of filling it.
    const processedEvents: BrokerEvent[] = [];
    const nextResting: RestingOrder[] = [];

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

      if (!o.arrived && o.holdArrival) {
        // Held: the quote of the arrival is on its way (arrive judges it), and this quote is older
        // than the arrival. It neither rejects nor arrives the order, only the bound on the wait applies.
        if (quote.t >= liveAt && now >= liveAt && quote.t - liveAt > this.config.maxArrivalGapMs) {
          processedEvents.push({
            kind: 'rejected',
            orderId: o.orderId,
            t: quote.t,
            reason: 'arrival_gap',
          });
          continue;
        }
        nextResting.push(o);
        continue;
      }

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
          // The venue judged the order at liveAt. A quote much later than that says nothing about
          // the prices it met, so the doubt goes against the order.
          if (quote.t - liveAt > this.config.maxArrivalGapMs) {
            processedEvents.push({
              kind: 'rejected',
              orderId: o.orderId,
              t: quote.t,
              reason: 'arrival_gap',
            });
            continue;
          }
          nextResting.push({ ...o, arrived: true, arrivedQuoteT: quote.t });
          continue;
        }
        nextResting.push(o);
        continue;
      }

      // Only a quote later than the one that marked the arrival can fill: two quotes with one
      // timestamp are one moment, and a replayed tape is no new price.
      if (o.createdAt >= quote.t || (o.arrivedQuoteT !== null && quote.t <= o.arrivedQuoteT)) {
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

  /** Expires orders, and ends pending cancels, by time alone (for symbols with no fresh quote). */
  onTime(t: number): BrokerEvent[] {
    if (!Number.isFinite(t)) {
      return [];
    }

    const expiries: BrokerEvent[] = [];
    const remaining: RestingOrder[] = [];

    for (const o of this.restingOrders) {
      const end = this.endAt(o, t);
      if (end !== null) {
        expiries.push(end);
      } else {
        remaining.push(o);
      }
    }

    this.restingOrders = remaining;
    return expiries;
  }

  /** Copies of the resting orders, in placement order, also those whose cancel is pending. */
  resting(): BrokerOrder[] {
    return this.restingOrders.map((o) => ({
      orderId: o.orderId,
      symbol: o.symbol,
      side: o.side,
      type: o.type,
      limitPrice: o.limitPrice,
      qty: o.qty,
      tickSize: o.tickSize,
      createdAt: o.createdAt,
      expiresAt: o.expiresAt,
      arrived: o.arrived,
    }));
  }

  /** True while a cancel asked for this resting order has not taken effect. */
  cancelPending(orderId: string): boolean {
    const o = this.restingOrders.find((x) => x.orderId === orderId);
    return o !== undefined && o.cancelAt !== null;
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
