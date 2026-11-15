// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  type BrokerConfig,
  type BrokerEvent,
  type BrokerOrder,
  type BrokerQuote,
  type NewBrokerOrder,
  PaperBroker,
} from './paper-broker';
import type { OrderSide, OrderType } from './types';

const defaultConfig: BrokerConfig = {
  makerFee: 0.0002,
  takerFee: 0.0005,
  marketSlippageBps: 2,
  quoteStaleMs: 5000,
  ackLatencyMs: 0,
  maxFutureSkewMs: 1000,
};

const defaultSymbol = 'BTCUSDT';
const defaultTick = 0.1;

function q(bid: number, ask: number, t: number, symbol = defaultSymbol): BrokerQuote {
  return { symbol, bid, ask, t };
}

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
      ['maxFutureSkewMs', { maxFutureSkewMs: Number.NaN }],
    ];

    for (const [field, patch] of invalidConfigs) {
      expect(() => new PaperBroker({ ...defaultConfig, ...patch })).toThrowError(RangeError);
      expect(() => new PaperBroker({ ...defaultConfig, ...patch })).toThrowError(
        new RegExp(field),
      );
    }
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

    // A quote stamped now + 1000 is accepted, now + 1001 is dropped
    expect(broker.onQuote(q(100.0, 100.1, 3501), 2500)).toEqual([]);
    expect(broker.onQuote(q(100.0, 100.1, 3500), 2500)).toEqual([]);
    expect(broker.lastQuote(defaultSymbol)).toEqual(q(100.0, 100.1, 3500));

    // A NaN now drops the quote
    expect(broker.onQuote(q(100.0, 100.1, 3600), Number.NaN)).toEqual([]);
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

    // Buy limit at 100.0 (joining bid) accepted
    expect(broker.place(makeOrder({ orderId: 'b3', side: 'buy', limitPrice: 100.0 }), 1000)).toEqual([
      { kind: 'accepted', orderId: 'b3', t: 1000 },
    ]);

    // Sell limit at 100.0 (bid) rejected would_cross
    expect(broker.place(makeOrder({ orderId: 's1', side: 'sell', limitPrice: 100.0 }), 1000)).toEqual([
      { kind: 'rejected', orderId: 's1', t: 1000, reason: 'would_cross' },
    ]);

    // Sell limit at 100.1 (joining ask) accepted
    expect(broker.place(makeOrder({ orderId: 's2', side: 'sell', limitPrice: 100.1 }), 1000)).toEqual([
      { kind: 'accepted', orderId: 's2', t: 1000 },
    ]);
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

  it('does not fill order on a quote with the same time as placement', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 900));
    broker.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0 }), 1000);

    // Quote stamped 1000 (same as placement) -> no fill
    expect(onQuote(broker, q(99.8, 99.9, 1000))).toEqual([]);
    expect(broker.resting()).toHaveLength(1);

    // Stamped 1001 -> fill
    const events = onQuote(broker, q(99.8, 99.9, 1001));
    expect(events).toHaveLength(1);
    expect(events[0].kind).toBe('fill');
    expect(broker.resting()).toEqual([]);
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

    // Case 2: expiresAt 3001, quote at 3000 -> fills
    const broker2 = new PaperBroker(defaultConfig);
    onQuote(broker2, q(100.0, 100.1, 1000));
    broker2.place(makeOrder({ orderId: 'o2', limitPrice: 100.0, expiresAt: 3001 }), 1000);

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

  it('cancels resting order and ignores subsequent cancels and fills', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0 }), 1000);

    expect(broker.cancel('o1', 2000)).toEqual([
      { kind: 'cancelled', orderId: 'o1', t: 2000 },
    ]);
    expect(broker.cancel('o1', 2000)).toEqual([]);

    // A cancelled order does not fill on a later through quote
    expect(onQuote(broker, q(99.8, 99.9, 3000))).toEqual([]);
  });

  it('cancel with NaN t returns [] and keeps order resting', () => {
    const broker = new PaperBroker(defaultConfig);
    onQuote(broker, q(100.0, 100.1, 1000));
    broker.place(makeOrder({ orderId: 'o1', limitPrice: 100.0 }), 1000);

    expect(broker.cancel('o1', Number.NaN)).toEqual([]);
    expect(broker.resting()).toHaveLength(1);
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

    const fillEvents = onQuote(broker, q(99.8, 99.9, 2000));
    expect(fillEvents.map((e) => e.orderId)).toEqual(['A', 'B']);

    // One expiring and one filling: expiry comes first
    const broker2 = new PaperBroker(defaultConfig);
    onQuote(broker2, q(100.0, 100.1, 1000));
    broker2.place(makeOrder({ orderId: 'fillOrder', limitPrice: 100.0, expiresAt: null }), 1000);
    broker2.place(makeOrder({ orderId: 'expireOrder', limitPrice: 100.0, expiresAt: 3000 }), 1000);

    const mixedEvents = onQuote(broker2, q(99.8, 99.9, 3000));
    expect(mixedEvents.map((e) => ({ kind: e.kind, orderId: e.orderId }))).toEqual([
      { kind: 'expired', orderId: 'expireOrder' },
      { kind: 'fill', orderId: 'fillOrder' },
    ]);
  });

  it('handles latency window: rejected would_cross if marketable, fills only when live', () => {
    const latencyConfig: BrokerConfig = {
      ...defaultConfig,
      ackLatencyMs: 200,
    };

    // Case 1: through quote 99.8 / 99.9 at t 1100 does NOT fill and rejects would_cross
    const broker1 = new PaperBroker(latencyConfig);
    onQuote(broker1, q(100.0, 100.1, 1000));
    broker1.place(makeOrder({ orderId: 'o1', side: 'buy', limitPrice: 100.0 }), 1000);
    const events1 = onQuote(broker1, q(99.8, 99.9, 1100));
    expect(events1).toEqual([
      { kind: 'rejected', orderId: 'o1', t: 1100, reason: 'would_cross' },
    ]);
    expect(broker1.resting()).toEqual([]);

    // Case 2: quote 99.9 / 100.0 at t 1100 (ask touches limit) also rejects would_cross
    const broker2 = new PaperBroker(latencyConfig);
    onQuote(broker2, q(100.0, 100.1, 1000));
    broker2.place(makeOrder({ orderId: 'o2', side: 'buy', limitPrice: 100.0 }), 1000);
    const events2 = onQuote(broker2, q(99.9, 100.0, 1100));
    expect(events2).toEqual([
      { kind: 'rejected', orderId: 'o2', t: 1100, reason: 'would_cross' },
    ]);
    expect(broker2.resting()).toEqual([]);

    // Case 3: quote 100.0 / 100.1 at t 1100 does nothing, then through quote 99.8 / 99.9 at t 1200 (exactly liveAt) fills at 100.0 as maker
    const broker3 = new PaperBroker(latencyConfig);
    onQuote(broker3, q(100.0, 100.1, 1000));
    broker3.place(makeOrder({ orderId: 'o3', side: 'buy', limitPrice: 100.0 }), 1000);
    expect(onQuote(broker3, q(100.0, 100.1, 1100))).toEqual([]);
    expect(broker3.resting()).toHaveLength(1);
    const events3 = onQuote(broker3, q(99.8, 99.9, 1200));
    expect(events3).toEqual([
      {
        kind: 'fill',
        orderId: 'o3',
        symbol: defaultSymbol,
        side: 'buy',
        price: 100.0,
        qty: 1,
        fee: 0.0002 * 100.0 * 1,
        liquidity: 'maker',
        t: 1200,
        bid: 99.8,
        ask: 99.9,
      },
    ]);
    expect(broker3.resting()).toEqual([]);

    // Case 4: dip and recovery: quote 100.0 / 100.1 at t 1100, then 100.0 / 100.1 at t 1250: no fill, order rests
    const broker4 = new PaperBroker(latencyConfig);
    onQuote(broker4, q(100.0, 100.1, 1000));
    broker4.place(makeOrder({ orderId: 'o4', side: 'buy', limitPrice: 100.0 }), 1000);
    expect(onQuote(broker4, q(100.0, 100.1, 1100))).toEqual([]);
    expect(onQuote(broker4, q(100.0, 100.1, 1250))).toEqual([]);
    expect(broker4.resting()).toHaveLength(1);
  });

  it('drops a restored order that is not a well-formed limit order, so it can never fill at a null price', () => {
    const good = { ...makeOrder({ orderId: 'good', side: 'sell', type: 'limit', limitPrice: 100.1 }), createdAt: 500 };
    const noPrice = { ...makeOrder({ orderId: 'no-price', side: 'sell', type: 'limit', limitPrice: null }), createdAt: 500 };
    const market = { ...makeOrder({ orderId: 'market', side: 'sell', type: 'market', limitPrice: null }), createdAt: 500 };
    const badQty = { ...makeOrder({ orderId: 'bad-qty', side: 'sell', type: 'limit', limitPrice: 100.1, qty: Number.NaN }), createdAt: 500 };
    const broker = new PaperBroker(defaultConfig, [good, noPrice, market, badQty]);
    expect(broker.resting().map((o) => o.orderId)).toEqual(['good']);
    const events = onQuote(broker, q(100.2, 100.3, 1000));
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({ kind: 'fill', orderId: 'good', price: 100.1 });
  });

  it('drops restored orders with NaN expiresAt or invalid side', () => {
    const good = { ...makeOrder({ orderId: 'good', side: 'sell', type: 'limit', limitPrice: 100.1 }), createdAt: 500 };
    const nanExpiry = { ...makeOrder({ orderId: 'nan-exp', side: 'sell', type: 'limit', limitPrice: 100.1, expiresAt: Number.NaN }), createdAt: 500 };
    const badSide = { ...makeOrder({ orderId: 'bad-side', side: 'BUY' as unknown as OrderSide, type: 'limit', limitPrice: 100.1 }), createdAt: 500 };
    const broker = new PaperBroker(defaultConfig, [good, nanExpiry, badSide]);
    expect(broker.resting().map((o) => o.orderId)).toEqual(['good']);
  });

  it('restores resting orders in constructor and drops duplicate orderId', () => {
    const orderA: BrokerOrder = {
      orderId: 'A',
      symbol: defaultSymbol,
      side: 'buy',
      type: 'limit',
      limitPrice: 100.0,
      qty: 1,
      tickSize: defaultTick,
      createdAt: 1000,
      expiresAt: null,
    };
    const orderB: BrokerOrder = {
      orderId: 'B',
      symbol: defaultSymbol,
      side: 'buy',
      type: 'limit',
      limitPrice: 100.0,
      qty: 2,
      tickSize: defaultTick,
      createdAt: 1000,
      expiresAt: null,
    };
    const orderDupA: BrokerOrder = {
      orderId: 'A',
      symbol: defaultSymbol,
      side: 'sell',
      type: 'limit',
      limitPrice: 105.0,
      qty: 9,
      tickSize: defaultTick,
      createdAt: 1000,
      expiresAt: null,
    };

    const broker = new PaperBroker(defaultConfig, [orderA, orderB, orderDupA]);
    expect(broker.resting().map((o) => o.orderId)).toEqual(['A', 'B']);

    const events = onQuote(broker, q(99.8, 99.9, 2000));
    expect(events.map((e) => e.orderId)).toEqual(['A', 'B']);
    expect(events.every((e) => e.kind === 'fill')).toBe(true);
    expect(broker.resting()).toEqual([]);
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
  });
});
