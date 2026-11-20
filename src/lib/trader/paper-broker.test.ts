// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  type BrokerConfig,
  type BrokerEvent,
  type BrokerOrder,
  type BrokerQuote,
  type BrokerRestore,
  type NewBrokerOrder,
  PaperBroker,
} from './paper-broker';
import type { OrderSide, OrderType } from './types';

const defaultConfig: BrokerConfig = {
  makerFee: 0.0002,
  takerFee: 0.0005,
  marketSlippageBps: 2,
  quoteStaleMs: 5000,
  ackLatencyMs: 100,
  maxFutureSkewMs: 100,
  maxArrivalGapMs: 3000,
};

const defaultSymbol = 'BTCUSDT';
const defaultTick = 0.1;

function q(bid: number, ask: number, t: number, symbol = defaultSymbol): BrokerQuote {
  return { symbol, bid, ask, t };
}

// Test helper only, the engine must pass its own receipt clock.
function onQuote(broker: PaperBroker, quote: BrokerQuote, now: number = quote.t): BrokerEvent[] {
  return broker.onQuote(quote, now);
}

function makeOrder(overrides: Partial<NewBrokerOrder> = {}): NewBrokerOrder {
  return {
    orderId: 'o1',
    symbol: defaultSymbol,
    side: 'buy',
    type: 'limit',
    limitPrice: 100.0,
    qty: 1,
    tickSize: defaultTick,
    expiresAt: null,
    ...overrides,
  };
}

describe('PaperBroker', () => {
  it('validates config in constructor and throws RangeError naming the field', () => {
    const invalidConfigs: [string, Partial<BrokerConfig>][] = [
      ['makerFee', { makerFee: Number.NaN }],
      ['takerFee', { takerFee: -0.0001 }],
      ['marketSlippageBps', { marketSlippageBps: -50 }],
      ['quoteStaleMs', { quoteStaleMs: Number.NaN }],
      ['quoteStaleMs', { quoteStaleMs: 0 }],
      ['ackLatencyMs', { ackLatencyMs: -1 }],
      ['ackLatencyMs', { ackLatencyMs: 0 }],
      ['ackLatencyMs', { ackLatencyMs: Number.NaN }],
      ['maxFutureSkewMs', { maxFutureSkewMs: Number.NaN }],
      ['maxArrivalGapMs', { maxArrivalGapMs: Number.NaN }],
      ['maxArrivalGapMs', { maxArrivalGapMs: 0 }],
      ['maxArrivalGapMs', { maxArrivalGapMs: -1 }],
      ['maxFutureSkewMs', { maxFutureSkewMs: -1 }],
    ];

    for (const [field, patch] of invalidConfigs) {
      expect(() => new PaperBroker({ ...defaultConfig, ...patch })).toThrowError(RangeError);
      expect(() => new PaperBroker({ ...defaultConfig, ...patch })).toThrowError(
        new RegExp(field),
      );
    }

    // maxFutureSkewMs must be <= ackLatencyMs, RangeError naming both fields
    expect(() => new PaperBroker({ ...defaultConfig, ackLatencyMs: 100, maxFutureSkewMs: 101 })).toThrowError(
      RangeError,
    );
    expect(() => new PaperBroker({ ...defaultConfig, ackLatencyMs: 100, maxFutureSkewMs: 101 })).toThrowError(
      /maxFutureSkewMs.*ackLatencyMs|ackLatencyMs.*maxFutureSkewMs/,
    );

    // ackLatencyMs 0 is refused by its own check, also when the skew check could not fire
    expect(() => new PaperBroker({ ...defaultConfig, ackLatencyMs: 0, maxFutureSkewMs: 0 })).toThrowError(
      /ackLatencyMs 0 must be a finite number > 0/,
    );

    // maxFutureSkewMs equal to ackLatencyMs is valid
    expect(() => new PaperBroker({ ...defaultConfig, ackLatencyMs: 100, maxFutureSkewMs: 100 })).not.toThrow();
  });

  it('handles quote validity and drops invalid or older quotes', () => {
    const broker = new PaperBroker(defaultConfig);

    expect(onQuote(broker, q(100.0, 100.0, 1000))).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toBeNull();

    expect(onQuote(broker, q(100.1, 100.0, 1000))).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toBeNull();

    expect(onQuote(broker, q(0, 100.0, 1000))).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toBeNull();

    expect(onQuote(broker, q(-1, 100.0, 1000))).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toBeNull();

    expect(onQuote(broker, q(Number.NaN, 100.0, 1000))).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toBeNull();

    expect(onQuote(broker, q(100.0, Number.NaN, 1000))).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toBeNull();

    expect(broker.onQuote(q(100.0, 100.1, Number.NaN), 1000)).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toBeNull();

    expect(onQuote(broker, q(100.0, 100.1, 2000))).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 2000));

    // Older quote after a newer one is ignored and lastQuote keeps the newer
    expect(onQuote(broker, q(99.0, 99.5, 1000), 2000)).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 2000));
  });

  it('drops future quote beyond maxFutureSkewMs or when now is NaN', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0, expiresAt: 5000 }), 1000);

    // Initial check on a clean broker: future quote dropped and lastQuote stays null
    const cleanBroker = new PaperBroker(defaultConfig);
    expect(cleanBroker.onQuote(q(100.0, 100.1, 10_000_000), 1000)).toEqual([]);
    expect(cleanBroker.lastQuote(defaultSymbol)).toBeNull();

    // With resting order on broker: dropped quote leaves order resting
    expect(broker.onQuote(q(100.0, 100.1, 10_000_000), 1000)).toEqual([]);
    expect(broker.resting()).toHaveLength(1);

    // Later normal quote at t 2000 (now 2000) is accepted
    expect(broker.onQuote(q(100.0, 100.1, 2000), 2000)).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 2000));

    // A quote stamped now + 100 is accepted, now + 101 is dropped
    expect(broker.onQuote(q(100.0, 100.1, 2601), 2500)).toEqual([]);
    expect(broker.onQuote(q(100.0, 100.1, 2600), 2500)).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 2600));

    // A NaN now drops the quote
    expect(broker.onQuote(q(100.0, 100.1, 2700), Number.NaN)).toEqual([]);
  });

  it('handles NaN engine clock in onQuote and preserves lastQuote', () => {
    const broker = new PaperBroker(defaultConfig);
    expect(broker.onQuote(q(100.0, 100.1, 1000), 1000)).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 1000));

    // Feeding quote with NaN now returns [] and does not overwrite stored quote
    expect(broker.onQuote(q(105.0, 106.0, 1050), Number.NaN)).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 1000));
  });

  it('rejects with no_fresh_quote when appropriate and accepts within freshness window', () => {
    const broker = new PaperBroker(defaultConfig);

    // Placing with no quote
    expect(broker.place(makeOrder({ orderId: 'o1' }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'no_fresh_quote' },
    ]);

    onQuote(broker, q(100.0, 100.1, 10000));

    // Placing 5,001 ms after the quote
    expect(broker.place(makeOrder({ orderId: 'o2' }), 15001)).toEqual([
      { kind: 'rejected', orderId: 'o2', t: 15001, reason: 'no_fresh_quote' },
    ]);

    // Placing at a time before the quote time
    expect(broker.place(makeOrder({ orderId: 'o3' }), 9999)).toEqual([
      { kind: 'rejected', orderId: 'o3', t: 9999, reason: 'no_fresh_quote' },
    ]);

    // Placing exactly 5,000 ms after is accepted
    expect(broker.place(makeOrder({ orderId: 'o4' }), 15000)).toEqual([
      { kind: 'accepted', orderId: 'o4', t: 15000 },
    ]);
  });

  it('handles market order on aged quote boundary', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    // At t 1000 + 5000 (age equal to quoteStaleMs 5000), market buy fills
    const fillEvents = broker.place(
      makeOrder({ orderId: 'm1', type: 'market', side: 'buy', limitPrice: null }),
      6000,
    );
    expect(fillEvents).toHaveLength(1);
    expect(fillEvents[0].kind).toBe('fill');

    // At t 1000 + 5001, market buy is rejected no_fresh_quote
    const rejectedEvents = broker.place(
      makeOrder({ orderId: 'm2', type: 'market', side: 'buy', limitPrice: null }),
      6001,
    );
    expect(rejectedEvents).toEqual([
      { kind: 'rejected', orderId: 'm2', t: 6001, reason: 'no_fresh_quote' },
    ]);
  });

  it('rejects invalid_order for bad quantity, tickSize, limitPrice, or expiry', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    expect(broker.place(makeOrder({ qty: 0 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ qty: Number.NaN }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ qty: -1 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ tickSize: 0 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ tickSize: -0.1 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ tickSize: Number.NaN }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ type: 'limit', limitPrice: null }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ type: 'limit', limitPrice: 0 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ type: 'limit', limitPrice: Number.NaN }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    // expiresAt equal to placement time
    expect(broker.place(makeOrder({ expiresAt: 1000 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    // expiresAt before placement time
    expect(broker.place(makeOrder({ expiresAt: 999 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    // non-finite placement time t
    expect(broker.place(makeOrder(), Number.NaN)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: Number.NaN, reason: 'invalid_order' },
    ]);
  });

  it('rejects invalid_order for bad side, type, off tick grid, or sub-resolution tick', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    expect(broker.place(makeOrder({ side: 'BUY' as unknown as OrderSide }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    expect(broker.place(makeOrder({ type: 'stop' as unknown as OrderType }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    // off tick grid: limit 100.05 with tick 0.1
    expect(broker.place(makeOrder({ limitPrice: 100.05, tickSize: 0.1 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
    // tickSize / limitPrice < 1e-12: limit 100 with tick 1e-15
    expect(broker.place(makeOrder({ limitPrice: 100, tickSize: 1e-15 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'invalid_order' },
    ]);
  });

  it('executes market buy and sell orders with slippage and taker fee', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    // Market buy: fills at ask * (1 + 2 / 10000) = 100.1 * 1.0002
    const expectedBuyPrice = 100.1 * 1.0002;
    const buyQty = 2;
    const expectedBuyFee = 0.0005 * expectedBuyPrice * buyQty;
    const buyEvents = broker.place(
      makeOrder({ orderId: 'b1', type: 'market', side: 'buy', limitPrice: null, qty: buyQty }),
      1000,
    );

    expect(buyEvents).toHaveLength(1);
    expect(buyEvents[0].kind).toBe('fill');
    if (buyEvents[0].kind === 'fill') {
      expect(buyEvents[0].orderId).toBe('b1');
      expect(buyEvents[0].symbol).toBe(defaultSymbol);
      expect(buyEvents[0].side).toBe('buy');
      expect(buyEvents[0].price).toBeCloseTo(expectedBuyPrice, 9);
      expect(buyEvents[0].qty).toBe(buyQty);
      expect(buyEvents[0].fee).toBeCloseTo(expectedBuyFee, 9);
      expect(buyEvents[0].liquidity).toBe('taker');
      expect(buyEvents[0].t).toBe(1000);
      expect(buyEvents[0].bid).toBe(100.0);
      expect(buyEvents[0].ask).toBe(100.1);
    }
    expect(broker.resting()).toEqual([]);

    // Market sell: fills at bid * (1 - 2 / 10000) = 100.0 * 0.9998
    const expectedSellPrice = 100.0 * 0.9998;
    const sellQty = 3;
    const expectedSellFee = 0.0005 * expectedSellPrice * sellQty;
    const sellEvents = broker.place(
      makeOrder({ orderId: 's1', type: 'market', side: 'sell', limitPrice: null, qty: sellQty }),
      1000,
    );

    expect(sellEvents).toHaveLength(1);
    expect(sellEvents[0].kind).toBe('fill');
    if (sellEvents[0].kind === 'fill') {
      expect(sellEvents[0].orderId).toBe('s1');
      expect(sellEvents[0].symbol).toBe(defaultSymbol);
      expect(sellEvents[0].side).toBe('sell');
      expect(sellEvents[0].price).toBeCloseTo(expectedSellPrice, 9);
      expect(sellEvents[0].qty).toBe(sellQty);
      expect(sellEvents[0].fee).toBeCloseTo(expectedSellFee, 9);
      expect(sellEvents[0].liquidity).toBe('taker');
      expect(sellEvents[0].t).toBe(1000);
      expect(sellEvents[0].bid).toBe(100.0);
      expect(sellEvents[0].ask).toBe(100.1);
    }
    expect(broker.resting()).toEqual([]);
  });

  it('enforces post-only rule for limit orders (would_cross check)', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    // Buy limit at 100.1 (ask) and 100.2 (> ask) rejected would_cross
    expect(broker.place(makeOrder({ orderId: 'b1', side: 'buy', limitPrice: 100.1 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'b1', t: 1000, reason: 'would_cross' },
    ]);
    expect(broker.place(makeOrder({ orderId: 'b2', side: 'buy', limitPrice: 100.2 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'b2', t: 1000, reason: 'would_cross' },
    ]);

    // Buy limit at 100.0 (joining bid) accepted with arrived: false
    expect(broker.place(makeOrder({ orderId: 'b3', side: 'buy', limitPrice: 100.0 }), 1000)).toEqual([
      { kind: 'accepted', orderId: 'b3', t: 1000 },
    ]);
    expect(broker.resting()[0].arrived).toBe(false);

    // Sell limit at 100.0 (bid) rejected would_cross
    expect(broker.place(makeOrder({ orderId: 's1', side: 'sell', limitPrice: 100.0 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 's1', t: 1000, reason: 'would_cross' },
    ]);

    // Sell limit at 100.1 (joining ask) accepted with arrived: false
    expect(broker.place(makeOrder({ orderId: 's2', side: 'sell', limitPrice: 100.1 }), 1000)).toEqual([
      { kind: 'accepted', orderId: 's2', t: 1000 },
    ]);
    expect(broker.resting()[1].arrived).toBe(false);
  });

  it('enforces would-cross tolerance for floating point', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(0.7, 0.8, 1000));
    // 0.7 + 0.1 is 0.7999999999999999, which is >= 0.8 - eps
    const events = broker.place(
      makeOrder({ orderId: 'b1', side: 'buy', limitPrice: 0.7 + 0.1, tickSize: 0.1 }),
      1000,
    );
    expect(events).toEqual([
      { kind: 'rejected', orderId: 'b1', t: 1000, reason: 'would_cross' },
    ]);
  });

  it('fills buy limit only when opposite side moves through by at least one tick', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    expect(broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, qty: 2 }), 1000)).toEqual([
      { kind: 'accepted', orderId: 'o1', t: 1000 },
    ]);

    // Non-marketable quote at or after liveAt (1100) marks arrival
    expect(onQuote(broker, q(100.0, 100.1, 1100))).toEqual([]);
    expect(broker.resting()[0].arrived).toBe(true);

    // Touch: ask is 100.0 at t 2000 -> no fill
    expect(onQuote(broker, q(99.9, 100.0, 2000))).toEqual([]);
    expect(broker.resting()).toHaveLength(1);

    // Ask is one tick through: 99.9 at t 3000 -> fill at exactly 100.0
    const events = onQuote(broker, q(99.8, 99.9, 3000));
    expect(events).toEqual([
      {
        kind: 'fill',
        orderId: 'o1',
        symbol: defaultSymbol,
        side: 'buy',
        price: 100.0,
        qty: 2,
        fee: 0.0002 * 100.0 * 2,
        liquidity: 'maker',
        t: 3000,
        bid: 99.8,
        ask: 99.9,
      },
    ]);
    expect(broker.resting()).toEqual([]);
  });

  it('fills at exactly limitPrice when market moves more than one tick through', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, qty: 1 }), 1000);

    // Arrival quote at t 1100
    expect(onQuote(broker, q(100.0, 100.1, 1100))).toEqual([]);
    expect(broker.resting()[0].arrived).toBe(true);

    // First later quote is 99.7 / 99.8 (deeply through)
    const events = onQuote(broker, q(99.7, 99.8, 2000));
    expect(events).toEqual([
      {
        kind: 'fill',
        orderId: 'o1',
        symbol: defaultSymbol,
        side: 'buy',
        price: 100.0,
        qty: 1,
        fee: 0.0002 * 100.0 * 1,
        liquidity: 'maker',
        t: 2000,
        bid: 99.7,
        ask: 99.8,
      },
    ]);
  });

  it('fills sell limit only when bid moves through by at least one tick', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    broker.place(makeOrder({ orderId: 's1', side: 'sell', limitPrice: 100.1, qty: 1 }), 1000);

    // Arrival quote at t 1100
    expect(onQuote(broker, q(100.0, 100.1, 1100))).toEqual([]);
    expect(broker.resting()[0].arrived).toBe(true);

    // Touch: quote 100.1 / 100.2 does not fill
    expect(onQuote(broker, q(100.1, 100.2, 2000))).toEqual([]);
    expect(broker.resting()).toHaveLength(1);

    // One tick through: quote 100.2 / 100.3 fills at exactly 100.1
    expect(onQuote(broker, q(100.2, 100.3, 3000))).toEqual([
      {
        kind: 'fill',
        orderId: 's1',
        symbol: defaultSymbol,
        side: 'sell',
        price: 100.1,
        qty: 1,
        fee: 0.0002 * 100.1 * 1,
        liquidity: 'maker',
        t: 3000,
        bid: 100.2,
        ask: 100.3,
      },
    ]);
    expect(broker.resting()).toEqual([]);
  });

  it('handles floating point tolerance correctly', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(0.3, 0.4, 1000));
    broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 0.3, tickSize: 0.1 }), 1000);

    // Arrival quote at t 1100
    expect(onQuote(broker, q(0.3, 0.4, 1100))).toEqual([]);
    expect(broker.resting()[0].arrived).toBe(true);

    // quote 0.15 / 0.25 does not fill
    expect(onQuote(broker, q(0.15, 0.25, 2000))).toEqual([]);
    expect(broker.resting()).toHaveLength(1);

    // quote 0.1 / 0.2 fills at exactly 0.3 (0.3 - 0.1 is 0.19999999999999998)
    const events = onQuote(broker, q(0.1, 0.2, 3000));
    expect(events).toEqual([
      {
        kind: 'fill',
        orderId: 'o1',
        symbol: defaultSymbol,
        side: 'buy',
        price: 0.3,
        qty: 1,
        fee: 0.0002 * 0.3 * 1,
        liquidity: 'maker',
        t: 3000,
        bid: 0.1,
        ask: 0.2,
      },
    ]);
    expect(broker.resting()).toEqual([]);
  });

  it('does not fill order on quotes for another symbol', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000, 'BTCUSDT'));
    broker.place(makeOrder({ symbol: 'BTCUSDT', limitPrice: 100.0 }), 1000);

    const events = onQuote(broker, q(50.0, 51.0, 2000, 'ETHUSDT'));
    expect(events).toEqual([]);
    expect(broker.resting()).toHaveLength(1);
  });

  it('does not fill order on a quote with the same time as placement and rejects when marketable inside window', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 900));
    broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0 }), 1000);

    // A non-marketable quote stamped 1000 (same as placement) changes nothing and marks no arrival
    expect(onQuote(broker, q(100.0, 100.1, 1000))).toEqual([]);
    expect(broker.resting()).toHaveLength(1);
    expect(broker.resting()[0].arrived).toBe(false);

    // A marketable quote stamped at the placement time is newer than the quote the order was
    // placed on, so it counts against the order: rejected, never filled
    const events = onQuote(broker, q(99.8, 99.9, 1000));
    expect(events).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1000, reason: 'would_cross' },
    ]);
    expect(broker.resting()).toEqual([]);
  });

  it('rejects on a marketable quote stamped between the placement quote and the placement time', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 900));
    broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0 }), 1000);
    // Delivered late: stamped 950, engine clock 1050. Without the rule the order would later
    // arrive on a quiet quote and fill.
    expect(broker.onQuote(q(99.8, 99.9, 950), 1050)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 950, reason: 'would_cross' },
    ]);
    expect(onQuote(broker, q(100.0, 100.1, 1400))).toEqual([]);
    expect(onQuote(broker, q(99.8, 99.9, 1500))).toEqual([]);
  });

  it('needs the quote time, not only the engine clock, to be past the latency window', () => {
    const broker = new PaperBroker({ ...defaultConfig, ackLatencyMs: 200, maxFutureSkewMs: 100 });
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0 }), 1000);
    // Engine clock 1300 is past liveAt 1200, the quote (1150) is not: no arrival
    expect(broker.onQuote(q(100.0, 100.1, 1150), 1300)).toEqual([]);
    expect(broker.resting()[0].arrived).toBe(false);
    // A through quote stamped 1180 must not fill
    expect(broker.onQuote(q(99.8, 99.9, 1180), 1310)).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1180, reason: 'would_cross' },
    ]);
  });

  it('applies the marketable tolerance before arrival and at placement on both sides', () => {
    const config = { ...defaultConfig, ackLatencyMs: 200, maxFutureSkewMs: 100 };
    // Buy: 0.7 + 0.1 is 0.7999999999999999, a touch of ask 0.8 only through the tolerance
    const buyBroker = new PaperBroker(config);
    onQuote(buyBroker, q(0.6, 0.9, 1000));
    expect(
      buyBroker.place(makeOrder({ orderId: 'b', side: 'buy', limitPrice: 0.7 + 0.1, tickSize: 0.1 }), 1000),
    ).toEqual([{ kind: 'accepted', orderId: 'b', t: 1000 }]);
    expect(onQuote(buyBroker, q(0.7, 0.8, 1200))).toEqual([
      { kind: 'rejected', orderId: 'b', t: 1200, reason: 'would_cross' },
    ]);
    expect(onQuote(buyBroker, q(0.6, 0.7, 1300))).toEqual([]);

    // Sell: 0.1 + 0.2 is 0.30000000000000004, a touch of bid 0.3 only through the tolerance
    const sellBroker = new PaperBroker(config);
    onQuote(sellBroker, q(0.1, 0.2, 1000));
    expect(
      sellBroker.place(makeOrder({ orderId: 's', side: 'sell', limitPrice: 0.1 + 0.2, tickSize: 0.1 }), 1000),
    ).toEqual([{ kind: 'accepted', orderId: 's', t: 1000 }]);
    expect(onQuote(sellBroker, q(0.3, 0.4, 1200))).toEqual([
      { kind: 'rejected', orderId: 's', t: 1200, reason: 'would_cross' },
    ]);

    // Sell at placement: the same limit on a book whose bid is 0.3 is refused
    const placeBroker = new PaperBroker(config);
    onQuote(placeBroker, q(0.3, 0.4, 1000));
    expect(
      placeBroker.place(makeOrder({ orderId: 'p', side: 'sell', limitPrice: 0.1 + 0.2, tickSize: 0.1 }), 1000),
    ).toEqual([{ kind: 'rejected', orderId: 'p', t: 1000, reason: 'would_cross' }]);
  });

  it('fills a sell through the tolerance: limit 0.2, tick 0.1, bid 0.3', () => {
    // 0.2 + 0.1 is 0.30000000000000004, so bid 0.3 is one tick through only with the tolerance
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(0.0999, 0.1, 1000));
    expect(
      broker.place(makeOrder({ orderId: 's1', side: 'sell', limitPrice: 0.2, tickSize: 0.1 }), 1000),
    ).toEqual([{ kind: 'accepted', orderId: 's1', t: 1000 }]);
    expect(onQuote(broker, q(0.0999, 0.1, 1100))).toEqual([]);
    expect(broker.resting()[0].arrived).toBe(true);
    expect(onQuote(broker, q(0.25, 0.35, 1200))).toEqual([]);
    const events = onQuote(broker, q(0.3, 0.4, 1300));
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ kind: 'fill', orderId: 's1', price: 0.2, liquidity: 'maker', t: 1300 });
  });

  it('rejects a market order whose price or fee would not be finite', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(1e9, 1e9 + 1, 1000));
    expect(broker.place(makeOrder({ orderId: 'm1', type: 'market', limitPrice: null, qty: 1e305 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'm1', t: 1000, reason: 'invalid_order' },
    ]);
    onQuote(broker, q(1e308, 1.7976e308, 1100));
    expect(broker.place(makeOrder({ orderId: 'm2', type: 'market', limitPrice: null, qty: 1 }), 1100)).toEqual([
      { kind: 'rejected', orderId: 'm2', t: 1100, reason: 'invalid_order' },
    ]);
  });

  it('restore does not believe an arrived flag inside the latency window, and drops broken entries', () => {
    const base: BrokerOrder = {
      orderId: 'young',
      symbol: defaultSymbol,
      side: 'buy',
      type: 'limit',
      limitPrice: 100.0,
      qty: 1,
      tickSize: defaultTick,
      createdAt: 9_950,
      expiresAt: null,
      arrived: true,
    };
    const restore: BrokerRestore = {
      now: 10_000,
      orders: [
        base,
        { ...base, orderId: 'edge', createdAt: 9_900 },
        { ...base, orderId: 'at-now', createdAt: 10_000, arrived: false },
        { ...base, orderId: 'stringy', createdAt: 5_000, arrived: 'true' as unknown as boolean },
        null as unknown as BrokerOrder,
        { ...base, orderId: 'no-symbol', symbol: 42 as unknown as string },
        { ...base, orderId: '' },
      ],
    };
    const broker = new PaperBroker(defaultConfig, restore);
    const byId = new Map(broker.resting().map((o) => [o.orderId, o]));
    // createdAt 9_950 + 100 is after now: not arrived, whatever the stored flag says
    expect(byId.get('young')?.arrived).toBe(false);
    // createdAt 9_900 + 100 equals now: the flag is believed
    expect(byId.get('edge')?.arrived).toBe(true);
    expect(byId.get('at-now')?.arrived).toBe(false);
    expect(byId.get('stringy')?.arrived).toBe(false);
    expect(byId.size).toBe(4);
    expect(broker.droppedOnRestore()).toEqual(['null', 'no-symbol', '']);
    // The young order cannot fill 1 ms after it was placed. The arrived one does not fill on a quote
    // stamped at the restore time (a replayed tape is no new price), only on a later quote.
    expect(broker.onQuote(q(99.8, 99.9, 10_000), 10_000)).toEqual([
      { kind: 'rejected', orderId: 'young', t: 10_000, reason: 'would_cross' },
      { kind: 'rejected', orderId: 'at-now', t: 10_000, reason: 'would_cross' },
      { kind: 'rejected', orderId: 'stringy', t: 10_000, reason: 'would_cross' },
    ]);
    expect(broker.onQuote(q(99.8, 99.9, 10_001), 10_001)).toEqual([
      { kind: 'fill', orderId: 'edge', symbol: defaultSymbol, side: 'buy', price: 100.0, qty: 1, fee: 0.0002 * 100.0, liquidity: 'maker', t: 10_001, bid: 99.8, ask: 99.9 },
    ]);
    expect(() => new PaperBroker(defaultConfig, { orders: [], now: Number.POSITIVE_INFINITY })).toThrowError(
      RangeError,
    );
  });

  it('expires order before fill when quote time reaches expiresAt', () => {
    // Case 1: expiresAt 3000, quote at 3000 -> expires, no fill
    const broker1 = new PaperBroker(defaultConfig);
    onQuote(broker1, q(100.0, 100.1, 1000));
    broker1.place(makeOrder({ orderId: 'o1', limitPrice: 100.0, expiresAt: 3000 }), 1000);

    expect(onQuote(broker1, q(99.8, 99.9, 3000))).toEqual([
      { kind: 'expired', orderId: 'o1', t: 3000 },
    ]);
    expect(broker1.resting()).toEqual([]);

    // Case 2: expiresAt 3001, quote at 3000 -> fills after arrival
    const broker2 = new PaperBroker(defaultConfig);
    onQuote(broker2, q(100.0, 100.1, 1000));
    broker2.place(makeOrder({ orderId: 'o2', limitPrice: 100.0, expiresAt: 3001 }), 1000);
    // Arrival quote at 1100
    onQuote(broker2, q(100.0, 100.1, 1100));

    const events = onQuote(broker2, q(99.8, 99.9, 3000));
    expect(events).toHaveLength(1);
    expect(events[0].kind).toBe('fill');
  });

  it('expires resting order across symbols on any quote', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(2000.0, 2001.0, 1000, 'ETHUSDT'));
    broker.place(
      makeOrder({ orderId: 'eth1', symbol: 'ETHUSDT', limitPrice: 2000.0, expiresAt: 3000 }),
      1000,
    );

    // BTCUSDT quote at t 3000 expires ETHUSDT order
    const events = onQuote(broker, q(100.0, 100.1, 3000, 'BTCUSDT'));
    expect(events).toEqual([
      { kind: 'expired', orderId: 'eth1', t: 3000 },
    ]);
    expect(broker.resting()).toEqual([]);
  });

  it('expires orders by time alone with onTime() and never fills', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', expiresAt: 3000 }), 1000);

    expect(broker.onTime(2999)).toEqual([]);
    expect(broker.resting()).toHaveLength(1);

    expect(broker.onTime(Number.NaN)).toEqual([]);
    expect(broker.resting()).toHaveLength(1);

    expect(broker.onTime(3000)).toEqual([
      { kind: 'expired', orderId: 'o1', t: 3000 },
    ]);
    expect(broker.resting()).toEqual([]);
  });

  it('a cancel takes effect after the latency: the order still fills on a through quote before then', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0 }), 1000);
    onQuote(broker, q(100.0, 100.1, 1100)); // arrival

    expect(broker.cancel('o1', 2000)).toBe(true);
    expect(broker.cancelPending('o1')).toBe(true);
    // A second ask keeps the first time: the cancel still lands at 2100, not 2150.
    expect(broker.cancel('o1', 2050)).toBe(true);
    expect(onQuote(broker, q(99.8, 99.9, 2099))).toEqual([
      { kind: 'fill', orderId: 'o1', symbol: defaultSymbol, side: 'buy', price: 100.0, qty: 1, fee: 0.0002 * 100.0, liquidity: 'maker', t: 2099, bid: 99.8, ask: 99.9 },
    ]);
    expect(broker.resting()).toEqual([]);
    expect(broker.cancelPending('o1')).toBe(false);
    expect(broker.cancel('o1', 2100)).toBe(false);

    // The second ask did not move the cancel: a through quote between the two times finds it cancelled.
    const again = new PaperBroker(defaultConfig);
    onQuote(again, q(100.0, 100.1, 1000));
    again.place(makeOrder({ orderId: 'o1', limitPrice: 100.0 }), 1000);
    onQuote(again, q(100.0, 100.1, 1100));
    again.cancel('o1', 2000);
    again.cancel('o1', 2050);
    expect(onQuote(again, q(99.8, 99.9, 2120))).toEqual([{ kind: 'cancelled', orderId: 'o1', t: 2120 }]);
  });

  it('a pending cancel ends the order at the first quote at or after its time, of any symbol, before a fill on that quote', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0 }), 1000);
    broker.place(makeOrder({ orderId: 'o2', limitPrice: 99.0 }), 1000);
    onQuote(broker, q(100.0, 100.1, 1100)); // both arrive
    broker.cancel('o1', 2000);
    broker.cancel('o2', 2040);

    // Through quote exactly at o1's cancel time: the cancel has reached the venue, no fill.
    expect(onQuote(broker, q(99.8, 99.9, 2100))).toEqual([{ kind: 'cancelled', orderId: 'o1', t: 2100 }]);
    // A quote of another symbol after o2's cancel time ends o2.
    expect(onQuote(broker, q(50.0, 50.1, 2140, 'ETHUSDT'))).toEqual([{ kind: 'cancelled', orderId: 'o2', t: 2140 }]);
    expect(broker.resting()).toEqual([]);
    // Nothing fills afterwards.
    expect(onQuote(broker, q(98.0, 98.1, 3000))).toEqual([]);
  });

  it('onTime ends a pending cancel by time alone, and an expiry before the cancel time wins', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0 }), 1000);
    broker.place(makeOrder({ orderId: 'o2', limitPrice: 100.0, expiresAt: 2050 }), 1000);
    broker.cancel('o1', 2000);
    broker.cancel('o2', 2000);

    expect(broker.onTime(2099)).toEqual([{ kind: 'expired', orderId: 'o2', t: 2099 }]);
    expect(broker.resting().map((o) => o.orderId)).toEqual(['o1']);
    expect(broker.onTime(2100)).toEqual([{ kind: 'cancelled', orderId: 'o1', t: 2100 }]);
    expect(broker.resting()).toEqual([]);

    // Both times passed before one observation: the earlier one decides.
    const both = new PaperBroker(defaultConfig);
    onQuote(both, q(100.0, 100.1, 1000));
    both.place(makeOrder({ orderId: 'exp-first', limitPrice: 100.0, expiresAt: 2050 }), 1000);
    both.place(makeOrder({ orderId: 'cancel-first', limitPrice: 99.0, expiresAt: 2500 }), 1000);
    both.cancel('exp-first', 2000); // lands 2100, after the expiry
    both.cancel('cancel-first', 2000); // lands 2100, before the expiry
    expect(both.onTime(3000)).toEqual([
      { kind: 'expired', orderId: 'exp-first', t: 3000 },
      { kind: 'cancelled', orderId: 'cancel-first', t: 3000 },
    ]);
  });

  it('cancel returns false for an order that expired, was rejected or was never placed, and for a time that is not finite', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0, expiresAt: 1500 }), 1000);
    broker.place(makeOrder({ orderId: 'o2', limitPrice: 99.0 }), 1000);
    expect(broker.onTime(1500)).toEqual([{ kind: 'expired', orderId: 'o1', t: 1500 }]);
    expect(broker.cancel('o1', 1600)).toBe(false);
    expect(broker.cancel('never', 1600)).toBe(false);
    expect(broker.place(makeOrder({ orderId: 'o3', limitPrice: 100.1 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 'o3', t: 1000, reason: 'would_cross' },
    ]);
    expect(broker.cancel('o3', 1600)).toBe(false);

    expect(broker.cancel('o2', Number.NaN)).toBe(false);
    expect(broker.cancelPending('o2')).toBe(false);
    expect(broker.resting()).toHaveLength(1);
    expect(broker.onTime(1_000_000)).toEqual([]);
  });

  it('rejects as arrival_gap an order whose first quote at or after its arrival time comes more than maxArrivalGapMs later', () => {
    const broker = new PaperBroker(defaultConfig); // ackLatencyMs 100, maxArrivalGapMs 3000
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
    broker.place(makeOrder({ orderId: 'sell', side: 'sell', limitPrice: 100.1 }), 1000);
    // liveAt 1100. The stream is silent until 4101: the venue judged the orders on prices never seen.
    expect(onQuote(broker, q(100.0, 100.1, 4101))).toEqual([
      { kind: 'rejected', orderId: 'buy', t: 4101, reason: 'arrival_gap' },
      { kind: 'rejected', orderId: 'sell', t: 4101, reason: 'arrival_gap' },
    ]);
    expect(broker.resting()).toEqual([]);
  });

  it('a quote exactly maxArrivalGapMs after the arrival time still marks the arrival', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0 }), 1000);
    expect(onQuote(broker, q(100.0, 100.1, 4100))).toEqual([]);
    expect(broker.resting()[0].arrived).toBe(true);
    expect(onQuote(broker, q(99.8, 99.9, 4101))).toEqual([
      { kind: 'fill', orderId: 'o1', symbol: defaultSymbol, side: 'buy', price: 100.0, qty: 1, fee: 0.0002 * 100.0, liquidity: 'maker', t: 4101, bid: 99.8, ask: 99.9 },
    ]);
  });

  it('a second quote with the timestamp of the arrival quote does not fill, a later one does', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
    broker.place(makeOrder({ orderId: 'sell', side: 'sell', limitPrice: 100.1 }), 1000);
    expect(onQuote(broker, q(100.0, 100.1, 1100))).toEqual([]); // both arrive on this quote
    // Same timestamp, through both orders: one moment, no fill.
    expect(onQuote(broker, q(99.8, 99.9, 1100))).toEqual([]);
    expect(onQuote(broker, q(100.2, 100.3, 1100))).toEqual([]);
    expect(broker.resting()).toHaveLength(2);
    expect(onQuote(broker, q(100.2, 100.3, 1101))).toEqual([
      { kind: 'fill', orderId: 'sell', symbol: defaultSymbol, side: 'sell', price: 100.1, qty: 1, fee: 0.0002 * 100.1, liquidity: 'maker', t: 1101, bid: 100.2, ask: 100.3 },
    ]);
  });

  it('rejects duplicate_order and keeps original order resting', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0, qty: 1 }), 1000);

    expect(
      broker.place(makeOrder({ orderId: 'o1', limitPrice: 99.0, qty: 5 }), 1500),
    ).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1500, reason: 'duplicate_order' },
    ]);

    const resting = broker.resting();
    expect(resting).toHaveLength(1);
    expect(resting[0].limitPrice).toBe(100.0);
    expect(resting[0].qty).toBe(1);
  });

  it('returns events in placement order with expiries first then fills', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));

    // Two resting buys placed in order A then B
    broker.place(makeOrder({ orderId: 'A', limitPrice: 100.0 }), 1000);
    broker.place(makeOrder({ orderId: 'B', limitPrice: 100.0 }), 1000);
    // Arrival quote at 1100
    onQuote(broker, q(100.0, 100.1, 1100));

    const fillEvents = onQuote(broker, q(99.8, 99.9, 2000));
    expect(fillEvents.map((e) => e.orderId)).toEqual(['A', 'B']);

    // One expiring and one filling: expiry comes first
    const broker2 = new PaperBroker(defaultConfig);
    onQuote(broker2, q(100.0, 100.1, 1000));
    broker2.place(makeOrder({ orderId: 'fillOrder', limitPrice: 100.0, expiresAt: null }), 1000);
    broker2.place(makeOrder({ orderId: 'expireOrder', limitPrice: 100.0, expiresAt: 3000 }), 1000);
    // Arrival quote at 1100
    onQuote(broker2, q(100.0, 100.1, 1100));

    const mixedEvents = onQuote(broker2, q(99.8, 99.9, 3000));
    expect(mixedEvents.map((e) => ({ kind: e.kind, orderId: e.orderId }))).toEqual([
      { kind: 'expired', orderId: 'expireOrder' },
      { kind: 'fill', orderId: 'fillOrder' },
    ]);
  });

  describe('arrival rules (second pass)', () => {
    const latencyConfig: BrokerConfig = {
      ...defaultConfig,
      ackLatencyMs: 200,
      maxFutureSkewMs: 100,
    };

    it('rejects would_cross at t 1250 when quote at t 1100 not marketable and through quote at t 1250', () => {
      const broker = new PaperBroker(latencyConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, tickSize: 0.1 }), 1000);

      // Quote 100.0 / 100.1 at t 1100 inside window: not marketable, does nothing
      expect(onQuote(broker, q(100.0, 100.1, 1100))).toEqual([]);
      expect(broker.resting()[0].arrived).toBe(false);

      // Through quote 99.8 / 99.9 at t 1250: rejected would_cross (the move may predate arrival), no fill
      const events = onQuote(broker, q(99.8, 99.9, 1250));
      expect(events).toEqual([
        { kind: 'rejected', orderId: 'o1', t: 1250, reason: 'would_cross' },
      ]);
      expect(broker.resting()).toEqual([]);
    });

    it('rejects would_cross on through quote after window with stream gap', () => {
      const broker = new PaperBroker(latencyConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, tickSize: 0.1 }), 1000);

      // No quote in the window, then a through quote 99.5 / 99.6 at t 1400: rejected would_cross, no fill
      const events = onQuote(broker, q(99.5, 99.6, 1400));
      expect(events).toEqual([
        { kind: 'rejected', orderId: 'o1', t: 1400, reason: 'would_cross' },
      ]);
      expect(broker.resting()).toEqual([]);
    });

    it('rejects would_cross on touching quote at exactly liveAt', () => {
      const broker = new PaperBroker(latencyConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, tickSize: 0.1 }), 1000);

      // Touching quote 99.9 / 100.0 at exactly t 1200: rejected would_cross
      const events = onQuote(broker, q(99.9, 100.0, 1200));
      expect(events).toEqual([
        { kind: 'rejected', orderId: 'o1', t: 1200, reason: 'would_cross' },
      ]);
      expect(broker.resting()).toEqual([]);
    });

    it('does not mark arrival at t 1199, and through quote at t 1300 rejects', () => {
      const broker = new PaperBroker(latencyConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, tickSize: 0.1 }), 1000);

      // Quote 100.0 / 100.1 at t 1199 does not mark arrival
      expect(onQuote(broker, q(100.0, 100.1, 1199))).toEqual([]);
      expect(broker.resting()[0].arrived).toBe(false);

      // Through quote at t 1300 rejects would_cross
      const events = onQuote(broker, q(99.8, 99.9, 1300));
      expect(events).toEqual([
        { kind: 'rejected', orderId: 'o1', t: 1300, reason: 'would_cross' },
      ]);
      expect(broker.resting()).toEqual([]);
    });

    it('marks arrival on non-marketable quote at exactly liveAt and fills on subsequent through quote', () => {
      const broker = new PaperBroker(latencyConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, qty: 1, tickSize: 0.1 }), 1000);

      // Quote 100.0 / 100.1 at exactly t 1200 marks arrival (resting()[0].arrived is true, no event)
      expect(onQuote(broker, q(100.0, 100.1, 1200))).toEqual([]);
      expect(broker.resting()[0].arrived).toBe(true);

      // Through quote 99.8 / 99.9 at t 1300 fills at 100.0 as maker with fee 0.0002 * 100.0 * qty
      const events = onQuote(broker, q(99.8, 99.9, 1300));
      expect(events).toEqual([
        {
          kind: 'fill',
          orderId: 'o1',
          symbol: defaultSymbol,
          side: 'buy',
          price: 100.0,
          qty: 1,
          fee: 0.0002 * 100.0 * 1,
          liquidity: 'maker',
          t: 1300,
          bid: 99.8,
          ask: 99.9,
        },
      ]);
      expect(broker.resting()).toEqual([]);
    });

    it('handles real dip and recovery: dip inside window rejects would_cross and later quote does nothing', () => {
      const broker = new PaperBroker(latencyConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, tickSize: 0.1 }), 1000);

      // A through quote 99.8 / 99.9 at t 1100 rejects would_cross
      expect(onQuote(broker, q(99.8, 99.9, 1100))).toEqual([
        { kind: 'rejected', orderId: 'o1', t: 1100, reason: 'would_cross' },
      ]);
      expect(broker.resting()).toEqual([]);

      // Later quote 100.0 / 100.1 does nothing
      expect(onQuote(broker, q(100.0, 100.1, 1300))).toEqual([]);
    });

    it('handles sell side: touching quote inside window rejects would_cross', () => {
      const broker = new PaperBroker(latencyConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 's1', side: 'sell', limitPrice: 100.1, tickSize: 0.1 }), 1000);

      // Quote 100.1 / 100.2 at t 1100 (bid touches the limit) rejects would_cross
      expect(onQuote(broker, q(100.1, 100.2, 1100))).toEqual([
        { kind: 'rejected', orderId: 's1', t: 1100, reason: 'would_cross' },
      ]);
      expect(broker.resting()).toEqual([]);
    });

    it('does not mark arrival on future-stamped quote when engine clock is before liveAt', () => {
      const broker = new PaperBroker(latencyConfig);
      broker.onQuote(q(100.0, 100.1, 1000), 1000);
      broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0, tickSize: 0.1 }), 1000);

      // onQuote(q(100.0, 100.1, 1200), 1100) accepted as quote but does not mark arrival
      expect(broker.onQuote(q(100.0, 100.1, 1200), 1100)).toEqual([]);
      expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 1200));
      expect(broker.resting()[0].arrived).toBe(false);

      // Following onQuote(q(100.0, 100.1, 1250), 1250) marks arrival
      expect(broker.onQuote(q(100.0, 100.1, 1250), 1250)).toEqual([]);
      expect(broker.resting()[0].arrived).toBe(true);
    });
  });

  describe('sell-side float fill and tolerance', () => {
    it('verifies sell limit rests when above book and fills through tolerance at exactly limitPrice', () => {
      const broker = new PaperBroker(defaultConfig);
      // On quote 0.2 / 0.3, sell limit 0.3 joins ask and rests; on quote 0.3 / 0.4, bid touches 0.3 and would_cross
      onQuote(broker, q(0.3, 0.4, 900));
      expect(broker.place(makeOrder({ orderId: 'cross', side: 'sell', limitPrice: 0.3, tickSize: 0.1 }), 900)).toEqual([
        { kind: 'rejected', orderId: 'cross', t: 900, reason: 'would_cross' },
      ]);

      // On quote 0.1 / 0.2, sell limit 0.3 rests
      onQuote(broker, q(0.1, 0.2, 1000));
      expect(
        broker.place(makeOrder({ orderId: 's1', side: 'sell', limitPrice: 0.3, tickSize: 0.1, qty: 1 }), 1000),
      ).toEqual([{ kind: 'accepted', orderId: 's1', t: 1000 }]);

      // Arrival quote at t 1100
      expect(onQuote(broker, q(0.1, 0.2, 1100))).toEqual([]);
      expect(broker.resting()[0].arrived).toBe(true);

      // Bid 0.35 does not fill (0.35 < 0.3 + 0.1)
      expect(onQuote(broker, q(0.35, 0.45, 1200))).toEqual([]);
      expect(broker.resting()).toHaveLength(1);

      // Bid 0.4 fills at exactly 0.3 (0.3 + 0.1 is 0.4 in floating point only through the tolerance)
      const events = onQuote(broker, q(0.4, 0.5, 1300));
      expect(events).toEqual([
        {
          kind: 'fill',
          orderId: 's1',
          symbol: defaultSymbol,
          side: 'sell',
          price: 0.3,
          qty: 1,
          fee: 0.0002 * 0.3 * 1,
          liquidity: 'maker',
          t: 1300,
          bid: 0.4,
          ask: 0.5,
        },
      ]);
      expect(broker.resting()).toEqual([]);
    });
  });

  describe('restore', () => {
    it('throws RangeError when restore.now is NaN', () => {
      expect(
        () => new PaperBroker(defaultConfig, { orders: [], now: Number.NaN }),
      ).toThrowError(RangeError);
    });

    it('returns empty droppedOnRestore list when built without restore', () => {
      const broker = new PaperBroker(defaultConfig);
      expect(broker.droppedOnRestore()).toEqual([]);
    });

    it('handles restore with now 10_000 and arrival status correctly', () => {
      const orderNoArrived = {
        orderId: 'no-arrived',
        symbol: defaultSymbol,
        side: 'buy' as const,
        type: 'limit' as const,
        limitPrice: 100.0,
        qty: 1,
        tickSize: defaultTick,
        createdAt: 5_000,
        expiresAt: null,
      } as unknown as BrokerOrder;

      const orderArrivedTrue: BrokerOrder = {
        orderId: 'arrived-true',
        symbol: defaultSymbol,
        side: 'buy',
        type: 'limit',
        limitPrice: 100.0,
        qty: 1,
        tickSize: defaultTick,
        createdAt: 5_000,
        expiresAt: null,
        arrived: true,
      };

      const orderFuture: BrokerOrder = {
        orderId: 'future-order',
        symbol: defaultSymbol,
        side: 'buy',
        type: 'limit',
        limitPrice: 100.0,
        qty: 1,
        tickSize: defaultTick,
        createdAt: 20_000,
        expiresAt: null,
        arrived: true,
      };

      const orderOffGrid: BrokerOrder = {
        orderId: 'off-grid',
        symbol: defaultSymbol,
        side: 'buy',
        type: 'limit',
        limitPrice: 100.05,
        qty: 1,
        tickSize: 0.1,
        createdAt: 5_000,
        expiresAt: null,
        arrived: true,
      };

      const orderSubRes: BrokerOrder = {
        orderId: 'sub-res',
        symbol: defaultSymbol,
        side: 'buy',
        type: 'limit',
        limitPrice: 100.0,
        qty: 1,
        tickSize: 1e-15,
        createdAt: 5_000,
        expiresAt: null,
        arrived: true,
      };

      const orderExpired: BrokerOrder = {
        orderId: 'expired-order',
        symbol: defaultSymbol,
        side: 'buy',
        type: 'limit',
        limitPrice: 100.0,
        qty: 1,
        tickSize: defaultTick,
        createdAt: 5_000,
        expiresAt: 9_000,
        arrived: true,
      };

      const restore: BrokerRestore = {
        orders: [
          orderNoArrived,
          orderArrivedTrue,
          orderFuture,
          orderOffGrid,
          orderSubRes,
          orderExpired,
        ],
        now: 10_000,
      };

      const broker = new PaperBroker(defaultConfig, restore);

      // Dropped orders: future, off-grid, sub-res
      expect(broker.droppedOnRestore()).toEqual(['future-order', 'off-grid', 'sub-res']);

      // Kept orders: no-arrived (with arrived: false), arrived-true (with arrived: true), expired-order
      const resting = broker.resting();
      expect(resting.map((o) => o.orderId)).toEqual(['no-arrived', 'arrived-true', 'expired-order']);
      expect(resting.find((o) => o.orderId === 'no-arrived')?.arrived).toBe(false);
      expect(resting.find((o) => o.orderId === 'arrived-true')?.arrived).toBe(true);

      // Expired order expires on first onTime(10_000)
      expect(broker.onTime(10_000)).toEqual([
        { kind: 'expired', orderId: 'expired-order', t: 10_000 },
      ]);
      expect(broker.resting().map((o) => o.orderId)).toEqual(['no-arrived', 'arrived-true']);

      // First quote at 10_100 is marketable (99.8 / 99.9)
      // no-arrived rejects would_cross instead of filling, arrived-true fills
      const events = onQuote(broker, q(99.8, 99.9, 10_100));
      expect(events).toEqual([
        { kind: 'rejected', orderId: 'no-arrived', t: 10_100, reason: 'would_cross' },
        {
          kind: 'fill',
          orderId: 'arrived-true',
          symbol: defaultSymbol,
          side: 'buy',
          price: 100.0,
          qty: 1,
          fee: 0.0002 * 100.0 * 1,
          liquidity: 'maker',
          t: 10_100,
          bid: 99.8,
          ask: 99.9,
        },
      ]);
      expect(broker.resting()).toEqual([]);
    });

    it('drops duplicate orderIds and non-well-formed orders on restore', () => {
      const good: BrokerOrder = {
        ...makeOrder({ orderId: 'good', side: 'sell', type: 'limit', limitPrice: 100.1 }),
        createdAt: 500,
        arrived: true,
      };
      const dupGood: BrokerOrder = {
        ...makeOrder({ orderId: 'good', side: 'sell', type: 'limit', limitPrice: 100.1 }),
        createdAt: 500,
        arrived: true,
      };
      const noPrice = {
        ...makeOrder({ orderId: 'no-price', side: 'sell', type: 'limit', limitPrice: null }),
        createdAt: 500,
        arrived: true,
      } as unknown as BrokerOrder;
      const market = {
        ...makeOrder({ orderId: 'market', side: 'sell', type: 'market', limitPrice: null }),
        createdAt: 500,
        arrived: true,
      } as unknown as BrokerOrder;
      const badQty = {
        ...makeOrder({ orderId: 'bad-qty', side: 'sell', type: 'limit', limitPrice: 100.1, qty: Number.NaN }),
        createdAt: 500,
        arrived: true,
      } as unknown as BrokerOrder;

      const broker = new PaperBroker(defaultConfig, {
        orders: [good, dupGood, noPrice, market, badQty],
        now: 1000,
      });

      expect(broker.resting().map((o) => o.orderId)).toEqual(['good']);
      expect(broker.droppedOnRestore()).toEqual(['good', 'no-price', 'market', 'bad-qty']);
    });
  });

  describe('marketFillPrice', () => {
    it('returns null before any quote and for another symbol', () => {
      const broker = new PaperBroker(defaultConfig);
      expect(broker.marketFillPrice('BTCUSDT', 'buy')).toBeNull();
      expect(broker.marketFillPrice('BTCUSDT', 'sell')).toBeNull();

      broker.onQuote(q(100.0, 100.1, 1000, 'BTCUSDT'), 1000);
      expect(broker.marketFillPrice('ETHUSDT', 'buy')).toBeNull();
      expect(broker.marketFillPrice('ETHUSDT', 'sell')).toBeNull();
    });

    it('computes fill price using slippage formula and matches market order fill price', () => {
      const broker = new PaperBroker(defaultConfig);
      broker.onQuote(q(100.0, 100.1, 1000, 'BTCUSDT'), 1000);

      // Slippage is 2 bps = 0.0002
      // buy: ask * (1 + 2 / 10000)
      const expectedBuyPrice = 100.1 * (1 + 2 / 10000);
      // sell: bid * (1 - 2 / 10000)
      const expectedSellPrice = 100.0 * (1 - 2 / 10000);

      const buyFillPrice = broker.marketFillPrice('BTCUSDT', 'buy');
      const sellFillPrice = broker.marketFillPrice('BTCUSDT', 'sell');

      expect(buyFillPrice).toBe(expectedBuyPrice);
      expect(sellFillPrice).toBe(expectedSellPrice);

      const buyEvents = broker.place(
        makeOrder({ orderId: 'm-buy', type: 'market', side: 'buy', limitPrice: null }),
        1000
      );
      expect(buyEvents).toHaveLength(1);
      expect(buyEvents[0].kind).toBe('fill');
      if (buyEvents[0].kind === 'fill') {
        expect(buyEvents[0].price).toBe(buyFillPrice);
      }

      const sellEvents = broker.place(
        makeOrder({ orderId: 'm-sell', type: 'market', side: 'sell', limitPrice: null }),
        1000
      );
      expect(sellEvents).toHaveLength(1);
      expect(sellEvents[0].kind).toBe('fill');
      if (sellEvents[0].kind === 'fill') {
        expect(sellEvents[0].price).toBe(sellFillPrice);
      }
    });
  });

  it('prevents external mutation and maintains internal immutability', () => {
    const broker = new PaperBroker(defaultConfig);

    const quoteInput = Object.freeze(q(100.0, 100.1, 1000));
    expect(() => onQuote(broker, quoteInput)).not.toThrow();

    const orderInput = Object.freeze(makeOrder({ orderId: 'o1', limitPrice: 100.0 }));
    expect(() => broker.place(orderInput, 1000)).not.toThrow();

    // Modifying resting() return value does not mutate broker state
    const resting = broker.resting();
    expect(resting).toHaveLength(1);
    resting[0].qty = 999;
    expect(broker.resting()[0].qty).toBe(1);

    // Modifying lastQuote() return value does not mutate broker state
    const last = broker.lastQuote(defaultSymbol);
    expect(last).not.toBeNull();
    if (last) {
      last.bid = 555;
      expect(broker.lastQuote(defaultSymbol)?.bid).toBe(100.0);
    }

    // Modifying droppedOnRestore() return value does not mutate broker state
    const dropped = broker.droppedOnRestore();
    dropped.push('fake');
    expect(broker.droppedOnRestore()).toEqual([]);
  });

  describe('engine version 7: pricing at the send and arrival on a real receipt', () => {
    const fill = (orderId: string, side: 'buy' | 'sell', price: number, t: number, bid: number, ask: number) => ({
      kind: 'fill', orderId, symbol: defaultSymbol, side, price, qty: 1, fee: 0.0002 * price, liquidity: 'maker', t, bid, ask,
    });

    it('reprice stores a newer valid quote and judges nothing: no event, a resting order neither arrives, fills, expires nor is cancelled by it', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0, expiresAt: 1500 }), 1000);
      broker.place(makeOrder({ orderId: 'eth', symbol: 'ETHUSDT', limitPrice: 100.0 }), 1000); // refused: no ETH quote
      broker.cancel('buy', 1000);
      // A quote far through the buy limit, after its expiry and after its cancel landed: reprice acts on none of it.
      expect(broker.reprice(q(99.0, 99.1, 2000), 2000)).toBe(true);
      expect(broker.lastQuote(defaultSymbol)).toEqual(q(99.0, 99.1, 2000));
      expect(broker.resting()).toEqual([
        { orderId: 'buy', symbol: defaultSymbol, side: 'buy', type: 'limit', limitPrice: 100.0, qty: 1, tickSize: defaultTick, createdAt: 1000, expiresAt: 1500, arrived: false },
      ]);
      expect(broker.cancelPending('buy')).toBe(true);
      // The next order is priced on the repriced quote.
      expect(broker.marketFillPrice(defaultSymbol, 'buy')).toBeCloseTo(99.1 * 1.0002, 10);
      expect(broker.place(makeOrder({ orderId: 'm', type: 'market', limitPrice: null }), 2000)).toMatchObject([{ kind: 'fill', t: 2000, bid: 99.0, ask: 99.1 }]);
    });

    it('reprice refuses a quote that is not valid, is later than the send, or is not newer than the stored one, and keeps the stored quote', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      const stored = q(100.0, 100.1, 1000);
      const refused: Array<[BrokerQuote, number]> = [
        [q(99.0, 99.1, 2001), 2000], // later than the send
        [q(99.0, 99.1, 1000), 2000], // the stored moment
        [q(99.0, 99.1, 999), 2000], // older
        [q(99.1, 99.1, 1500), 2000], // not a spread
        [q(99.2, 99.1, 1500), 2000], // crossed
        [q(0, 99.1, 1500), 2000],
        [q(Number.NaN, 99.1, 1500), 2000],
        [q(99.0, Number.POSITIVE_INFINITY, 1500), 2000],
        [q(99.0, 99.1, Number.NaN), 2000],
        [q(99.0, 99.1, 1500), Number.NaN],
        [q(99.0, 99.1, 1500, ''), 2000],
      ];
      for (const [quote, sentAt] of refused) {
        expect(broker.reprice(quote, sentAt)).toBe(false);
        expect(broker.lastQuote(defaultSymbol)).toEqual(stored);
      }
      // A first quote of a coin the broker has never seen is stored.
      expect(broker.reprice(q(50.0, 50.1, 1500, 'ETHUSDT'), 1500)).toBe(true);
      expect(broker.lastQuote('ETHUSDT')).toEqual(q(50.0, 50.1, 1500, 'ETHUSDT'));
      // The object handed in is copied.
      const mine = q(98.0, 98.1, 1800);
      expect(broker.reprice(mine, 1800)).toBe(true);
      mine.bid = 1;
      expect(broker.lastQuote(defaultSymbol)).toEqual(q(98.0, 98.1, 1800));
    });

    it('pendingArrivals lists the orders that have not arrived, in placement order, with the time each reaches the venue', () => {
      const broker = new PaperBroker(defaultConfig); // ackLatencyMs 100
      onQuote(broker, q(100.0, 100.1, 1000));
      onQuote(broker, q(50.0, 50.1, 1000, 'ETHUSDT'));
      expect(broker.pendingArrivals()).toEqual([]);
      broker.place(makeOrder({ orderId: 'a', limitPrice: 100.0 }), 1000);
      broker.place(makeOrder({ orderId: 'b', symbol: 'ETHUSDT', side: 'sell', limitPrice: 50.1 }), 1040);
      expect(broker.pendingArrivals()).toEqual([
        { orderId: 'a', symbol: defaultSymbol, liveAt: 1100 },
        { orderId: 'b', symbol: 'ETHUSDT', liveAt: 1140 },
      ]);
      onQuote(broker, q(100.0, 100.1, 1100)); // a arrives
      expect(broker.pendingArrivals()).toEqual([{ orderId: 'b', symbol: 'ETHUSDT', liveAt: 1140 }]);
    });

    it('arrive marks an order arrived on a receipt at or after its arrival time, however late the engine asks, and only a LATER quote can fill it', () => {
      const broker = new PaperBroker(defaultConfig); // ackLatencyMs 100, maxArrivalGapMs 3000
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
      broker.place(makeOrder({ orderId: 'sell', side: 'sell', limitPrice: 100.1 }), 1000);
      // The engine's tick took 8 s. The feed saw a quote 20 ms after the arrival time.
      expect(broker.arrive('buy', { bid: 100.0, ask: 100.1, t: 1120 }, 9000)).toEqual([]);
      expect(broker.arrive('sell', { bid: 100.0, ask: 100.1, t: 1100 }, 9000)).toEqual([]); // exactly at the arrival time
      expect(broker.resting().map((o) => [o.orderId, o.arrived])).toEqual([['buy', true], ['sell', true]]);
      expect(broker.pendingArrivals()).toEqual([]);
      // The stored quote is the tick's, not the receipt.
      expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 1000));
      // The tick's quote 8 s later is not an arrival_gap any more, and being later than the receipt it can fill.
      expect(onQuote(broker, q(99.8, 99.9, 9000))).toEqual([fill('buy', 'buy', 100.0, 9000, 99.8, 99.9)]);
      // A quote with the receipt's own time cannot fill the order that arrived on it.
      const same = new PaperBroker(defaultConfig);
      onQuote(same, q(100.0, 100.1, 1000));
      same.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
      same.arrive('buy', { bid: 100.0, ask: 100.1, t: 1120 }, 1200);
      expect(onQuote(same, q(99.8, 99.9, 1120), 1200)).toEqual([]);
      expect(onQuote(same, q(99.8, 99.9, 1121), 1200)).toEqual([fill('buy', 'buy', 100.0, 1121, 99.8, 99.9)]);
    });

    it('arrive never fills: a receipt far through the limit that is not marketable for the order leaves it resting and arrived', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'sell', side: 'sell', limitPrice: 100.1 }), 1000);
      // The market fell: a sell limit at 100.1 is far above the book. No fill, no event.
      expect(broker.arrive('sell', { bid: 90.0, ask: 90.1, t: 1150 }, 1200)).toEqual([]);
      expect(broker.resting()).toHaveLength(1);
      expect(broker.resting()[0].arrived).toBe(true);
    });

    it('arrive rejects as would_cross a receipt on which the post-only order would match, and as arrival_gap a receipt more than maxArrivalGapMs after the arrival time', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
      broker.place(makeOrder({ orderId: 'sell', side: 'sell', limitPrice: 100.1 }), 1000);
      broker.place(makeOrder({ orderId: 'late', limitPrice: 99.0 }), 1000);
      broker.place(makeOrder({ orderId: 'edge', limitPrice: 99.0 }), 1000);
      // The ask came down to the buy limit: the order would take.
      expect(broker.arrive('buy', { bid: 99.9, ask: 100.0, t: 1150 }, 1200)).toEqual([{ kind: 'rejected', orderId: 'buy', t: 1150, reason: 'would_cross' }]);
      // The bid rose to the sell limit.
      expect(broker.arrive('sell', { bid: 100.1, ask: 100.2, t: 1150 }, 1200)).toEqual([{ kind: 'rejected', orderId: 'sell', t: 1150, reason: 'would_cross' }]);
      // liveAt 1100: a receipt at 4101 is one ms too late, one at 4100 is in time.
      expect(broker.arrive('late', { bid: 100.0, ask: 100.1, t: 4101 }, 5000)).toEqual([{ kind: 'rejected', orderId: 'late', t: 4101, reason: 'arrival_gap' }]);
      expect(broker.arrive('edge', { bid: 100.0, ask: 100.1, t: 4100 }, 5000)).toEqual([]);
      expect(broker.resting().map((o) => [o.orderId, o.arrived])).toEqual([['edge', true]]);
      // A rejected order is gone: asking again gives nothing.
      expect(broker.arrive('buy', { bid: 99.0, ask: 99.1, t: 1160 }, 1200)).toEqual([]);
    });

    it('arrive changes nothing for an unknown order, one that has arrived, a receipt before the arrival time or after now, and a receipt that is not valid', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
      const before = broker.resting();
      expect(broker.arrive('nope', { bid: 100.0, ask: 100.1, t: 1150 }, 1200)).toEqual([]);
      expect(broker.arrive('buy', { bid: 99.0, ask: 99.1, t: 1099 }, 1200)).toEqual([]); // marketable, but before the arrival time
      expect(broker.arrive('buy', { bid: 100.0, ask: 100.1, t: 1201 }, 1200)).toEqual([]); // later than now
      expect(broker.arrive('buy', { bid: 100.0, ask: 100.1, t: 1150 }, Number.NaN)).toEqual([]);
      expect(broker.arrive('buy', { bid: 100.1, ask: 100.1, t: 1150 }, 1200)).toEqual([]);
      expect(broker.arrive('buy', { bid: 0, ask: 100.1, t: 1150 }, 1200)).toEqual([]);
      expect(broker.arrive('buy', { bid: Number.NaN, ask: 100.1, t: 1150 }, 1200)).toEqual([]);
      expect(broker.arrive('buy', { bid: 100.0, ask: 100.1, t: Number.NaN }, 1200)).toEqual([]);
      expect(broker.resting()).toEqual(before);
      // Once arrived, a second receipt (a marketable one) does not reject it.
      expect(broker.arrive('buy', { bid: 100.0, ask: 100.1, t: 1150 }, 1200)).toEqual([]);
      expect(broker.arrive('buy', { bid: 99.9, ask: 100.0, t: 1160 }, 1200)).toEqual([]);
      expect(broker.resting()[0].arrived).toBe(true);
    });

    it('arrive leaves an order that had already ended at the receipt to onQuote and onTime: a landed cancel is cancelled, an expiry is expired, never a rejection', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'cancelled', limitPrice: 100.0 }), 1000);
      broker.place(makeOrder({ orderId: 'expired', limitPrice: 100.0, expiresAt: 1140 }), 1000);
      broker.place(makeOrder({ orderId: 'open', limitPrice: 100.0 }), 1000);
      broker.cancel('cancelled', 1020); // lands at 1120
      broker.cancel('open', 1100); // lands at 1200
      // A marketable receipt at 1150: the first two had ended before it, the third's cancel has not landed.
      const marketable = { bid: 99.9, ask: 100.0, t: 1150 };
      expect(broker.arrive('cancelled', marketable, 1300)).toEqual([]);
      expect(broker.arrive('expired', marketable, 1300)).toEqual([]);
      expect(broker.arrive('open', marketable, 1300)).toEqual([{ kind: 'rejected', orderId: 'open', t: 1150, reason: 'would_cross' }]);
      expect(broker.onTime(1300)).toEqual([
        { kind: 'cancelled', orderId: 'cancelled', t: 1300 },
        { kind: 'expired', orderId: 'expired', t: 1300 },
      ]);
      expect(broker.resting()).toEqual([]);
    });

    it('with no receipt the tick rule is unchanged: real silence still ends in arrival_gap', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
      expect(onQuote(broker, q(100.0, 100.1, 4101))).toEqual([{ kind: 'rejected', orderId: 'buy', t: 4101, reason: 'arrival_gap' }]);
    });

    it('a cancel asked with a time before the order was placed counts from the placement, and one asked later is unchanged', () => {
      const broker = new PaperBroker(defaultConfig); // ackLatencyMs 100
      onQuote(broker, q(100.0, 100.1, 1000));
      onQuote(broker, q(100.0, 100.1, 2500));
      // Placed at its send, 2.5 s into the tick. The caller cancels with the tick's clock.
      broker.place(makeOrder({ orderId: 'sent', limitPrice: 100.0 }), 2500);
      broker.place(makeOrder({ orderId: 'plain', limitPrice: 100.0 }), 2500);
      expect(broker.cancel('sent', 1000)).toBe(true);
      expect(broker.cancel('plain', 2700)).toBe(true);
      // The first lands at 2600, not at 1100. The second at 2800.
      expect(broker.onTime(2599)).toEqual([]);
      expect(broker.onTime(2600)).toEqual([{ kind: 'cancelled', orderId: 'sent', t: 2600 }]);
      expect(broker.onTime(2799)).toEqual([]);
      expect(broker.onTime(2800)).toEqual([{ kind: 'cancelled', orderId: 'plain', t: 2800 }]);
    });

    it('reprice and arrive take no quote object that is null and no symbol that is not text: they answer false or nothing and change nothing', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
      const before = broker.resting();
      expect(broker.reprice(null as unknown as BrokerQuote, 2000)).toBe(false);
      expect(broker.reprice({ symbol: 7, bid: 99.0, ask: 99.1, t: 1500 } as unknown as BrokerQuote, 2000)).toBe(false);
      expect(broker.arrive('buy', null as unknown as { bid: number; ask: number; t: number }, 1200)).toEqual([]);
      expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 1000));
      expect(broker.resting()).toEqual(before);
    });

    it('reprice stores the quote with its own time, not the send time', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      expect(broker.reprice(q(99.0, 99.1, 1500), 2000)).toBe(true);
      expect(broker.lastQuote(defaultSymbol)).toEqual(q(99.0, 99.1, 1500));
      // A quote between the stored time and the send is still newer than what was stored.
      expect(broker.reprice(q(98.0, 98.1, 1600), 2000)).toBe(true);
      expect(broker.lastQuote(defaultSymbol)).toEqual(q(98.0, 98.1, 1600));
    });

    it('arrive refuses a receipt with an ask that is not a number, and one stamped exactly now is judged', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(100.0, 100.1, 1000));
      broker.place(makeOrder({ orderId: 'buy', limitPrice: 100.0 }), 1000);
      expect(broker.arrive('buy', { bid: 100.0, ask: Number.NaN, t: 1150 }, 1200)).toEqual([]);
      expect(broker.arrive('buy', { bid: 100.0, ask: Number.POSITIVE_INFINITY, t: 1150 }, 1200)).toEqual([]);
      expect(broker.resting()[0].arrived).toBe(false);
      // t equal to now is not in the future.
      expect(broker.arrive('buy', { bid: 100.0, ask: 100.1, t: 1200 }, 1200)).toEqual([]);
      expect(broker.resting()[0].arrived).toBe(true);
    });

    it('arrive counts a limit within a millionth of a tick of the ask as marketable, as onQuote does: float noise does not let a crossing order arrive', () => {
      const broker = new PaperBroker(defaultConfig);
      onQuote(broker, q(0.1, 0.5, 1000));
      // 0.1 + 0.2 is 0.30000000000000004: a buy limit of 0.3 is the ask to the float.
      broker.place(makeOrder({ orderId: 'noise', limitPrice: 0.3, tickSize: 0.1 }), 1000);
      expect(broker.arrive('noise', { bid: 0.2, ask: 0.1 + 0.2, t: 1150 }, 1200)).toEqual([
        { kind: 'rejected', orderId: 'noise', t: 1150, reason: 'would_cross' },
      ]);
    });
  });

  describe('engine version 7 follow-up: held arrivals and the state of an order', () => {
    /** A buy limit of 100.0 placed at 1000 (arrives at 1100), on a book of 99.9 / 100.2. */
    function resting(config: BrokerConfig = defaultConfig, orderId = 'o1', overrides: Partial<NewBrokerOrder> = {}) {
      const broker = new PaperBroker(config);
      onQuote(broker, q(99.9, 100.2, 1000));
      expect(broker.place(makeOrder({ orderId, ...overrides }), 1000)).toEqual([{ kind: 'accepted', orderId, t: 1000 }]);
      return broker;
    }
    const marketable = (t: number) => q(99.8, 100.0, t); // a buy limit of 100.0 would cross
    const calm = (t: number) => q(99.9, 100.2, t);

    it('quoteStaleMs answers the configured age limit and cannot be set', () => {
      expect(new PaperBroker(defaultConfig).quoteStaleMs).toBe(5000);
      expect(new PaperBroker({ ...defaultConfig, quoteStaleMs: 1500 }).quoteStaleMs).toBe(1500);
      const broker = new PaperBroker(defaultConfig);
      expect(() => {
        (broker as unknown as { quoteStaleMs: number }).quoteStaleMs = 1;
      }).toThrow();
      expect(broker.quoteStaleMs).toBe(5000);
    });

    it('arrivalState: pending after placement, arrived after the arrival, gone when filled, expired, cancelled, rejected or never placed', () => {
      const broker = resting(defaultConfig, 'a');
      expect(broker.arrivalState('a')).toBe('pending');
      expect(broker.arrivalState('nope')).toBe('gone');
      expect(onQuote(broker, calm(1150))).toEqual([]);
      expect(broker.arrivalState('a')).toBe('arrived');
      // Filled.
      expect(onQuote(broker, q(99.7, 99.8, 1200)).map((e) => e.kind)).toEqual(['fill']);
      expect(broker.arrivalState('a')).toBe('gone');
      // Rejected.
      const rej = resting(defaultConfig, 'r');
      expect(onQuote(rej, marketable(1150)).map((e) => e.kind)).toEqual(['rejected']);
      expect(rej.arrivalState('r')).toBe('gone');
      // Expired.
      const exp = resting(defaultConfig, 'e', { expiresAt: 2000 });
      expect(exp.onTime(2000).map((e) => e.kind)).toEqual(['expired']);
      expect(exp.arrivalState('e')).toBe('gone');
      // Cancelled.
      const can = resting(defaultConfig, 'c');
      expect(can.cancel('c', 1000)).toBe(true);
      expect(can.arrivalState('c')).toBe('pending'); // the cancel is in flight: still resting
      expect(can.onTime(1100).map((e) => e.kind)).toEqual(['cancelled']);
      expect(can.arrivalState('c')).toBe('gone');
      // Marked arrived by arrive().
      const arr = resting(defaultConfig, 'x');
      expect(arr.arrive('x', { bid: 99.9, ask: 100.2, t: 1150 }, 1200)).toEqual([]);
      expect(arr.arrivalState('x')).toBe('arrived');
    });

    it('a held order is not rejected would_cross by a marketable tick quote, and the order stays resting and not arrived', () => {
      const held = resting();
      expect(held.holdArrival('o1', true)).toBe(true);
      expect(onQuote(held, marketable(1150))).toEqual([]);
      expect(held.resting()).toMatchObject([{ orderId: 'o1', arrived: false }]);
      expect(held.arrivalState('o1')).toBe('pending');
      // The same order, not held: rejected.
      const free = resting();
      expect(onQuote(free, marketable(1150))).toEqual([{ kind: 'rejected', orderId: 'o1', t: 1150, reason: 'would_cross' }]);
    });

    it('a held order is not marked arrived by a calm tick quote at or after its arrival time, so it cannot fill on the next one either', () => {
      const held = resting();
      held.holdArrival('o1', true);
      expect(onQuote(held, calm(1100))).toEqual([]);
      expect(onQuote(held, calm(1150))).toEqual([]);
      expect(held.resting()[0].arrived).toBe(false);
      // A price through the limit is no fill for an order that has not arrived.
      expect(onQuote(held, q(99.7, 99.8, 1200))).toEqual([]);
      expect(held.resting()[0].arrived).toBe(false);
      const free = resting();
      expect(onQuote(free, calm(1150))).toEqual([]);
      expect(free.resting()[0].arrived).toBe(true);
    });

    it('a held order is still rejected arrival_gap past the bound, and not at the bound: a quote 3000 ms after the arrival time waits, 3001 rejects', () => {
      const held = resting(); // arrives at 1100, bound 3000
      held.holdArrival('o1', true);
      expect(onQuote(held, calm(4100))).toEqual([]);
      expect(held.resting()).toHaveLength(1);
      expect(onQuote(held, calm(4101))).toEqual([{ kind: 'rejected', orderId: 'o1', t: 4101, reason: 'arrival_gap' }]);
      expect(held.resting()).toEqual([]);
      // Past the bound the reason is the gap also for a marketable quote (a free order says would_cross).
      const held2 = resting();
      held2.holdArrival('o1', true);
      expect(onQuote(held2, marketable(4101))).toEqual([{ kind: 'rejected', orderId: 'o1', t: 4101, reason: 'arrival_gap' }]);
      const free = resting();
      expect(onQuote(free, marketable(4101))).toEqual([{ kind: 'rejected', orderId: 'o1', t: 4101, reason: 'would_cross' }]);
    });

    it('the bound looks at the quote time only from the arrival time on: an early quote and a marketable one before the arrival never reject a held order', () => {
      const held = resting();
      held.holdArrival('o1', true);
      expect(onQuote(held, marketable(1050))).toEqual([]);
      expect(onQuote(held, calm(1099))).toEqual([]);
      expect(held.resting()).toHaveLength(1);
    });

    it('releasing the hold restores the old rule on the next quote: a marketable quote rejects, a calm one arrives', () => {
      const a = resting();
      a.holdArrival('o1', true);
      expect(onQuote(a, marketable(1150))).toEqual([]);
      expect(a.holdArrival('o1', false)).toBe(true);
      expect(onQuote(a, marketable(1200))).toEqual([{ kind: 'rejected', orderId: 'o1', t: 1200, reason: 'would_cross' }]);

      const b = resting();
      b.holdArrival('o1', true);
      expect(onQuote(b, calm(1150))).toEqual([]);
      expect(b.holdArrival('o1', false)).toBe(true);
      expect(onQuote(b, calm(1200))).toEqual([]);
      expect(b.resting()[0].arrived).toBe(true);
    });

    it('arrive still judges a held order: a calm receipt marks it arrived, a marketable one rejects it, and a held order that arrived can fill', () => {
      const a = resting();
      a.holdArrival('o1', true);
      expect(a.arrive('o1', { bid: 99.9, ask: 100.2, t: 1150 }, 1200)).toEqual([]);
      expect(a.arrivalState('o1')).toBe('arrived');
      // Only a quote after the arrival quote fills it.
      expect(onQuote(a, q(99.7, 99.8, 1150))).toEqual([]);
      expect(onQuote(a, q(99.7, 99.8, 1200)).map((e) => e.kind)).toEqual(['fill']);

      const b = resting();
      b.holdArrival('o1', true);
      expect(b.arrive('o1', { bid: 99.8, ask: 100.0, t: 1150 }, 1200)).toEqual([{ kind: 'rejected', orderId: 'o1', t: 1150, reason: 'would_cross' }]);
      expect(b.arrivalState('o1')).toBe('gone');
    });

    it('holdArrival is false and changes nothing for an arrived order, an order that is not resting, and a missing id', () => {
      const broker = resting();
      broker.arrive('o1', { bid: 99.9, ask: 100.2, t: 1150 }, 1200);
      const before = broker.resting();
      expect(broker.holdArrival('o1', true)).toBe(false);
      expect(broker.holdArrival('o1', false)).toBe(false);
      expect(broker.holdArrival('nope', true)).toBe(false);
      expect(broker.resting()).toEqual(before);
      // The arrived order still fills as before.
      expect(onQuote(broker, q(99.7, 99.8, 1300)).map((e) => e.kind)).toEqual(['fill']);
      // A filled order is not resting.
      expect(broker.holdArrival('o1', true)).toBe(false);
    });

    it('a new order and a restored order are not held, and holdArrival on a pending one answers true', () => {
      const broker = resting();
      expect(onQuote(broker, marketable(1150)).map((e) => e.kind)).toEqual(['rejected']);

      const orders: BrokerOrder[] = [
        { orderId: 'r1', symbol: defaultSymbol, side: 'buy', type: 'limit', limitPrice: 100.0, qty: 1, tickSize: defaultTick, createdAt: 1000, expiresAt: null, arrived: false },
      ];
      const restored = new PaperBroker(defaultConfig, { orders, now: 1050 });
      expect(restored.arrivalState('r1')).toBe('pending');
      expect(onQuote(restored, marketable(1150))).toEqual([{ kind: 'rejected', orderId: 'r1', t: 1150, reason: 'would_cross' }]);
      const restored2 = new PaperBroker(defaultConfig, { orders, now: 1050 });
      expect(restored2.holdArrival('r1', false)).toBe(true);
      expect(restored2.holdArrival('r1', true)).toBe(true);
      expect(onQuote(restored2, marketable(1150))).toEqual([]);
    });

    it('a held order still expires and still cancels at the same times, on a quote or on time alone', () => {
      const exp = resting(defaultConfig, 'o1', { expiresAt: 2000 });
      exp.holdArrival('o1', true);
      expect(onQuote(exp, calm(1999))).toEqual([]);
      expect(onQuote(exp, calm(2000))).toEqual([{ kind: 'expired', orderId: 'o1', t: 2000 }]);
      expect(exp.resting()).toEqual([]);

      const exp2 = resting(defaultConfig, 'o1', { expiresAt: 2000 });
      exp2.holdArrival('o1', true);
      expect(exp2.onTime(1999)).toEqual([]);
      expect(exp2.onTime(2000)).toEqual([{ kind: 'expired', orderId: 'o1', t: 2000 }]);

      const can = resting();
      can.holdArrival('o1', true);
      expect(can.cancel('o1', 1200)).toBe(true); // lands at 1300
      expect(onQuote(can, marketable(1299))).toEqual([]);
      expect(onQuote(can, marketable(1300))).toEqual([{ kind: 'cancelled', orderId: 'o1', t: 1300 }]);
      expect(can.resting()).toEqual([]);

      const can2 = resting();
      can2.holdArrival('o1', true);
      can2.cancel('o1', 1200);
      expect(can2.onTime(1299)).toEqual([]);
      expect(can2.onTime(1300)).toEqual([{ kind: 'cancelled', orderId: 'o1', t: 1300 }]);
    });

    it('a hold touches one order only: another order of the symbol is judged as before, and a quote of another symbol changes nothing', () => {
      const broker = resting();
      broker.place(makeOrder({ orderId: 'o2' }), 1000);
      broker.holdArrival('o1', true);
      expect(onQuote(broker, marketable(1150))).toEqual([{ kind: 'rejected', orderId: 'o2', t: 1150, reason: 'would_cross' }]);
      expect(broker.resting().map((o) => o.orderId)).toEqual(['o1']);
      expect(onQuote(broker, q(50, 50.1, 1160, 'ETHUSDT'))).toEqual([]);
      expect(broker.arrivalState('o1')).toBe('pending');
    });
  });
});
