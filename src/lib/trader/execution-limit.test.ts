// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { ExecDeps, ExecStore } from './execution';
import { executeEntry, executeExit, sendTimeOf } from './execution';
import { limitPriceFor, placeLimitEntry, placeLimitExit } from './execution-limit';
import type { EnterIntent } from './intents';
import type { MarginConfig } from './margin';
import { PaperBroker } from './paper-broker';
import type { RiskCaps, RiskOrder, RiskState } from './risk';
import type {
  TraderAuditRecord,
  TraderFillRecord,
  TraderOrderRecord,
  TraderPositionRecord,
} from './types';

interface ExecStoreCall {
  method: string;
  args: unknown[];
}

function makeFakeStore() {
  const calls: ExecStoreCall[] = [];
  const positions: TraderPositionRecord[] = [];
  const orders: TraderOrderRecord[] = [];
  const fills: TraderFillRecord[] = [];
  const audits: TraderAuditRecord[] = [];

  const store: ExecStore = {
    async insertPosition(rec: TraderPositionRecord): Promise<void> {
      calls.push({ method: 'insertPosition', args: [rec] });
      positions.push(rec);
    },
    async insertOrder(rec: TraderOrderRecord): Promise<void> {
      calls.push({ method: 'insertOrder', args: [rec] });
      orders.push(rec);
    },
    async insertFill(rec: TraderFillRecord): Promise<void> {
      calls.push({ method: 'insertFill', args: [rec] });
      fills.push(rec);
    },
    async closePosition(
      positionId: string,
      patch: {
        exitPrice: number;
        exitT: number;
        exitReason: string;
        fees: number;
        funding: number;
        realisedPnl: number;
      }
    ): Promise<boolean> {
      calls.push({ method: 'closePosition', args: [positionId, patch] });
      return true;
    },
    async sumFunding(positionId: string): Promise<number> {
      calls.push({ method: 'sumFunding', args: [positionId] });
      return 0;
    },
    async appendAudit(row: TraderAuditRecord): Promise<void> {
      calls.push({ method: 'appendAudit', args: [row] });
      audits.push(row);
    },
    async closeOrder(orderId, patch): Promise<boolean> {
      calls.push({ method: 'closeOrder', args: [orderId, patch] });
      const order = orders.find((o) => o.orderId === orderId);
      if (!order || order.status !== 'resting') {
        return false;
      }
      Object.assign(order, patch);
      return true;
    },
  };

  return { store, calls, positions, orders, fills, audits };
}

function makeIdGen(prefix = 'id') {
  let counter = 0;
  return () => `${prefix}-${++counter}`;
}

const defaultBrokerConfig = {
  makerFee: 0.0002,
  takerFee: 0.0005,
  marketSlippageBps: 2,
  quoteStaleMs: 5000,
  ackLatencyMs: 100,
  maxFutureSkewMs: 100,
  maxArrivalGapMs: 3000,
};

const defaultMargin: MarginConfig = {
  leverage: 1,
  maintenanceMarginRate: 0.01,
  liquidationFeeRate: 0.0125,
};

const defaultFilter: ParsedVenueFilter = {
  symbol: 'BTCUSDT',
  status: 'TRADING',
  stepSize: 0.001,
  minQty: 0.001,
  minNotional: 5,
  tickSize: 0.1,
};

const baseRiskState: RiskState = {
  equity: 1000,
  equityAtDayStart: 1000,
  dayLowEquity: 1000,
  openNotional: 0,
  pendingEntryNotional: 0,
  openPositions: 0,
  pendingEntries: 0,
  paused: false,
  killed: false,
  busySymbols: [],
};

const defaultCaps: RiskCaps = {
  maxGrossExposure: 1,
  maxOrderNotional: 200,
  maxOpenPositions: 10,
  dailyLossStop: 0.05,
};

const baseLongPosition: TraderPositionRecord = {
  positionId: 'pos-1',
  book: 'p1a',
  engineVersion: 3,
  ruleId: 'trend-pullback',
  symbol: 'BTCUSDT',
  side: 'long',
  qty: 1,
  entryPrice: 100,
  entryT: 1000,
  leverage: 1,
  liquidationPrice: null,
  exitPlan: { timeStopAt: null, stopPrice: null },
  status: 'open',
  exitPrice: null,
  exitT: null,
  exitReason: null,
  fees: 0.05,
  funding: 0,
  realisedPnl: null,
};

const baseExitRiskOrder: RiskOrder = {
  role: 'exit',
  symbol: 'BTCUSDT',
  side: 'sell',
  qty: 1,
  position: {
    symbol: 'BTCUSDT',
    status: 'open',
    side: 'long',
    qty: 1,
    pendingExitQty: 0,
  },
};

const baseEnterIntent: EnterIntent = {
  kind: 'enter',
  ruleId: 'trend-pullback',
  symbol: 'BTCUSDT',
  side: 'long',
  orderType: 'limit',
  signalBarT: 900_000,
  score: 85,
  timeStopAt: 1_000_000 + 3_600_000,
  reason: 'bullish pullback to support',
};

describe('execution-limit', () => {
  it('1. limitPriceFor: buy reference 100.37 tick 0.1 bid 100.5 ask 100.6 gives 100.3 not clamped. Sell reference 100.32 with bid 100.0 ask 100.1 gives 100.4 not clamped', () => {
    const buyResult = limitPriceFor('buy', 100.37, { bid: 100.5, ask: 100.6 }, 0.1);
    expect(buyResult).toEqual({ price: 100.3, clamped: false });

    const sellResult = limitPriceFor('sell', 100.32, { bid: 100.0, ask: 100.1 }, 0.1);
    expect(sellResult).toEqual({ price: 100.4, clamped: false });
  });

  it('2. limitPriceFor clamps: buy reference 101.0 with bid 100.5 ask 100.6 gives 100.5 clamped. Sell reference 99.0 with bid 100.0 ask 100.1 gives 100.1 clamped', () => {
    const buyResult = limitPriceFor('buy', 101.0, { bid: 100.5, ask: 100.6 }, 0.1);
    expect(buyResult).toEqual({ price: 100.5, clamped: true });

    const sellResult = limitPriceFor('sell', 99.0, { bid: 100.0, ask: 100.1 }, 0.1);
    expect(sellResult).toEqual({ price: 100.1, clamped: true });
  });

  it('3. limitPriceFor float edges: buy reference 0.3 tick 0.1 with bid 1 ask 2 gives 0.3 (not 0.2). Sell reference 0.3 tick 0.1 with bid 0.1 ask 0.2 gives 0.3. Null for reference 0, NaN tick, ask equal to bid', () => {
    const buyFloat = limitPriceFor('buy', 0.3, { bid: 1, ask: 2 }, 0.1);
    expect(buyFloat).toEqual({ price: 0.3, clamped: false });

    const sellFloat = limitPriceFor('sell', 0.3, { bid: 0.1, ask: 0.2 }, 0.1);
    expect(sellFloat).toEqual({ price: 0.3, clamped: false });

    expect(limitPriceFor('buy', 0, { bid: 1, ask: 2 }, 0.1)).toBeNull();
    expect(limitPriceFor('buy', 100, { bid: 100, ask: 101 }, Number.NaN)).toBeNull();
    expect(limitPriceFor('buy', 100, { bid: 100, ask: 100 }, 0.1)).toBeNull();
    expect(limitPriceFor('buy', 100, { bid: 101, ask: 100 }, 0.1)).toBeNull();
  });

  it('4. placeLimitEntry long: equity 1000, sizeFraction 0.1, leverage 1, filter tick 0.1 step 0.001 min qty 0.001 min notional 5, quote bid 100.0 ask 100.1, reference 99.95. Result resting, limitPrice 99.9, qty 1.001 (100 / 99.9 floored to the step: work it out in the test), the order row resting with expiresAt = now + 900000, the order_placed audit row with every field above, and the returned riskState with pendingEntries up by 1, pendingEntryNotional up by the notional and the symbol in busySymbols. The broker holds one resting order', async () => {
    const { store, orders, audits } = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const now = 1_000_000;
    const restMs = 900_000;
    broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: now }, now);

    const deps: ExecDeps = {
      store,
      broker,
      newId: makeIdGen('ord'),
      engineVersion: 3,
    };

    // Expected values worked out by hand:
    // limit price: reference 99.95 floored to tick 0.1 -> 99.9. Bid 100.0 >= 99.9, clamped = false.
    const expectedLimitPrice = 99.9;
    // target notional: 1000 * 0.1 * 1 = 100.
    // target qty: 100 / 99.9 = 1.001001001...
    // floored to step 0.001: 1.001.
    const expectedQty = 1.001;
    const expectedNotional = expectedQty * expectedLimitPrice; // 99.9999
    const expectedExpiresAt = now + restMs; // 1_900_000

    const { result, riskState } = await placeLimitEntry(
      {
        book: 'p1a',
        intent: baseEnterIntent,
        referencePrice: 99.95,
        riskState: baseRiskState,
        caps: defaultCaps,
        sizeFraction: 0.1,
        margin: defaultMargin,
        filter: defaultFilter,
        now,
        caller: 'engine',
        restMs,
      },
      deps
    );

    expect(result).toEqual({
      status: 'resting',
      orderId: 'ord-1',
      limitPrice: expectedLimitPrice,
      qty: expectedQty,
      notional: expectedNotional,
      clamped: false,
      expiresAt: expectedExpiresAt,
    });

    expect(riskState.pendingEntries).toBe(baseRiskState.pendingEntries + 1);
    expect(riskState.pendingEntryNotional).toBeCloseTo(baseRiskState.pendingEntryNotional + expectedNotional);
    expect(riskState.busySymbols).toEqual(['BTCUSDT']);

    expect(orders).toHaveLength(1);
    expect(orders[0]).toEqual({
      orderId: 'ord-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: expectedLimitPrice,
      qty: expectedQty,
      status: 'resting',
      positionId: null,
      signalBarT: 900_000,
      replacesOrderId: null,
      reason: 'bullish pullback to support',
      createdAt: now,
      expiresAt: expectedExpiresAt,
      closedAt: null,
      closeReason: null,
    });

    expect(audits).toHaveLength(1);
    expect(audits[0]).toEqual({
      t: now,
      kind: 'order_placed',
      caller: 'engine',
      engineVersion: 3,
      book: 'p1a',
      symbol: 'BTCUSDT',
      detail: {
        orderId: 'ord-1',
        role: 'entry',
        side: 'buy',
        qty: expectedQty,
        limitPrice: expectedLimitPrice,
        referencePrice: 99.95,
        clamped: false,
        expiresAt: expectedExpiresAt,
        notional: expectedNotional,
        score: 85,
        signalBarT: 900_000,
      },
    });

    expect(broker.resting()).toHaveLength(1);
    expect(broker.resting()[0]).toMatchObject({
      orderId: 'ord-1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      limitPrice: expectedLimitPrice,
      qty: expectedQty,
      expiresAt: expectedExpiresAt,
    });
  });

  it('5. placeLimitEntry clamp: reference above the bid for a long gives a limit at the bid, clamped: true, and the order reason ends with (limit clamped to the touch)', async () => {
    const { store, orders } = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const now = 1_000_000;
    const restMs = 900_000;
    broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: now }, now);

    const deps: ExecDeps = {
      store,
      broker,
      newId: makeIdGen('ord'),
      engineVersion: 3,
    };

    const { result } = await placeLimitEntry(
      {
        book: 'p1a',
        intent: baseEnterIntent,
        referencePrice: 101.0,
        riskState: baseRiskState,
        caps: defaultCaps,
        sizeFraction: 0.1,
        margin: defaultMargin,
        filter: defaultFilter,
        now,
        caller: 'engine',
        restMs,
      },
      deps
    );

    expect(result.status).toBe('resting');
    if (result.status === 'resting') {
      expect(result.limitPrice).toBe(100.0);
      expect(result.clamped).toBe(true);
    }
    expect(orders).toHaveLength(1);
    expect(orders[0]?.reason).toBe('bullish pullback to support (limit clamped to the touch)');
  });

  it('6. placeLimitEntry skips: no filter (no_filter), no quote (no_quote), a quote with no valid price (no_limit_price, use a reference of 0). Each writes exactly one entry_skipped row, no order row, and returns the riskState unchanged (same object)', async () => {
    // 6a: no filter
    {
      const { store, orders, audits } = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const now = 1_000_000;
      broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: now }, now);
      const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

      const res = await placeLimitEntry(
        {
          book: 'p1a',
          intent: baseEnterIntent,
          referencePrice: 99.9,
          riskState: baseRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: undefined,
          now,
          caller: 'engine',
          restMs: 900_000,
        },
        deps
      );

      expect(res.result.status).toBe('skipped');
      if (res.result.status === 'skipped') {
        expect(res.result.reason).toBe('no_filter');
      }
      expect(res.riskState).toBe(baseRiskState);
      expect(orders).toHaveLength(0);
      expect(audits).toHaveLength(1);
      expect(audits[0]?.kind).toBe('entry_skipped');
      expect(audits[0]?.detail.reason).toBe('no_filter');
    }

    // 6b: no quote
    {
      const { store, orders, audits } = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const now = 1_000_000;
      const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

      const res = await placeLimitEntry(
        {
          book: 'p1a',
          intent: baseEnterIntent,
          referencePrice: 99.9,
          riskState: baseRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: defaultFilter,
          now,
          caller: 'engine',
          restMs: 900_000,
        },
        deps
      );

      expect(res.result.status).toBe('skipped');
      if (res.result.status === 'skipped') {
        expect(res.result.reason).toBe('no_quote');
      }
      expect(res.riskState).toBe(baseRiskState);
      expect(orders).toHaveLength(0);
      expect(audits).toHaveLength(1);
      expect(audits[0]?.kind).toBe('entry_skipped');
      expect(audits[0]?.detail.reason).toBe('no_quote');
    }

    // 6c: quote with no valid price (reference of 0)
    {
      const { store, orders, audits } = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const now = 1_000_000;
      broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: now }, now);
      const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

      const res = await placeLimitEntry(
        {
          book: 'p1a',
          intent: baseEnterIntent,
          referencePrice: 0,
          riskState: baseRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: defaultFilter,
          now,
          caller: 'engine',
          restMs: 900_000,
        },
        deps
      );

      expect(res.result.status).toBe('skipped');
      if (res.result.status === 'skipped') {
        expect(res.result.reason).toBe('no_limit_price');
      }
      expect(res.riskState).toBe(baseRiskState);
      expect(orders).toHaveLength(0);
      expect(audits).toHaveLength(1);
      expect(audits[0]?.kind).toBe('entry_skipped');
      expect(audits[0]?.detail.reason).toBe('no_limit_price');
    }
  });

  it('7. placeLimitEntry risk block: paused: true in the riskState gives blocked paused, one risk_block row, no order, the broker holds nothing', async () => {
    const { store, orders, audits } = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const now = 1_000_000;
    broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: now }, now);
    const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

    const pausedRiskState: RiskState = {
      ...baseRiskState,
      paused: true,
    };

    const { result, riskState } = await placeLimitEntry(
      {
        book: 'p1a',
        intent: baseEnterIntent,
        referencePrice: 99.9,
        riskState: pausedRiskState,
        caps: defaultCaps,
        sizeFraction: 0.1,
        margin: defaultMargin,
        filter: defaultFilter,
        now,
        caller: 'engine',
        restMs: 900_000,
      },
      deps
    );

    expect(result).toEqual({
      status: 'blocked',
      reason: 'paused',
      detail: 'trading is paused',
    });
    expect(riskState).toBe(pausedRiskState);
    expect(orders).toHaveLength(0);
    expect(broker.resting()).toHaveLength(0);
    expect(audits).toHaveLength(1);
    expect(audits[0]?.kind).toBe('risk_block');
    expect(audits[0]?.detail.reason).toBe('paused');
  });

  it('8. placeLimitEntry broker reject: a stale quote (quote time older than quoteStaleMs before now) gives rejected no_fresh_quote, one order row with status rejected and closeReason: \'no_fresh_quote\', one order_rejected row with role: \'entry\', riskState unchanged', async () => {
    const { store, orders, audits } = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    // quoteStaleMs is 5000; quote at t = 1000, now = 7000 (diff 6000 > 5000)
    broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: 1000 }, 1000);
    const now = 7000;
    const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

    const { result, riskState } = await placeLimitEntry(
      {
        book: 'p1a',
        intent: baseEnterIntent,
        referencePrice: 99.9,
        riskState: baseRiskState,
        caps: defaultCaps,
        sizeFraction: 0.1,
        margin: defaultMargin,
        filter: defaultFilter,
        now,
        caller: 'engine',
        restMs: 900_000,
      },
      deps
    );

    expect(result).toEqual({
      status: 'rejected',
      reason: 'no_fresh_quote',
    });
    expect(riskState).toBe(baseRiskState);
    expect(orders).toHaveLength(1);
    expect(orders[0]?.status).toBe('rejected');
    expect(orders[0]?.closeReason).toBe('no_fresh_quote');
    expect(audits).toHaveLength(1);
    expect(audits[0]?.kind).toBe('order_rejected');
    expect(audits[0]?.detail.role).toBe('entry');
    expect(audits[0]?.detail.reason).toBe('no_fresh_quote');
  });

  it('9. placeLimitExit long position (qty 1, entry 100): quote bid 101.0 ask 101.1 places a SELL at 101.1, the order row resting with role: \'exit\', positionId, reason and ruleId as given, the order_placed row, the broker holds one resting sell', async () => {
    const { store, orders, audits } = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const now = 2000;
    const restMs = 900_000;
    broker.onQuote({ symbol: 'BTCUSDT', bid: 101.0, ask: 101.1, t: now }, now);
    const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

    const position: TraderPositionRecord = {
      ...baseLongPosition,
      positionId: 'pos-long-1',
      qty: 1,
      entryPrice: 100,
    };

    const riskOrder: RiskOrder = {
      role: 'exit',
      symbol: 'BTCUSDT',
      side: 'sell',
      qty: 1,
      position: {
        symbol: 'BTCUSDT',
        status: 'open',
        side: 'long',
        qty: 1,
        pendingExitQty: 0,
      },
    };

    const result = await placeLimitExit(
      {
        position,
        riskOrder,
        riskState: baseRiskState,
        caps: defaultCaps,
        filter: defaultFilter,
        ruleId: 'take-profit-rule',
        reason: 'target reached',
        now,
        caller: 'engine',
        restMs,
      },
      deps
    );

    expect(result).toEqual({
      status: 'resting',
      orderId: 'ord-1',
      limitPrice: 101.1,
      expiresAt: now + restMs,
    });

    expect(orders).toHaveLength(1);
    expect(orders[0]).toEqual({
      orderId: 'ord-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'take-profit-rule',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'limit',
      role: 'exit',
      limitPrice: 101.1,
      qty: 1,
      status: 'resting',
      positionId: 'pos-long-1',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'target reached',
      createdAt: now,
      expiresAt: now + restMs,
      closedAt: null,
      closeReason: null,
    });

    expect(audits).toHaveLength(1);
    expect(audits[0]).toEqual({
      t: now,
      kind: 'order_placed',
      caller: 'engine',
      engineVersion: 3,
      book: 'p1a',
      symbol: 'BTCUSDT',
      detail: {
        orderId: 'ord-1',
        role: 'exit',
        positionId: 'pos-long-1',
        side: 'sell',
        qty: 1,
        limitPrice: 101.1,
        expiresAt: now + restMs,
        reason: 'target reached',
      },
    });

    expect(broker.resting()).toHaveLength(1);
    expect(broker.resting()[0]).toMatchObject({
      orderId: 'ord-1',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'limit',
      limitPrice: 101.1,
      qty: 1,
      expiresAt: now + restMs,
    });
  });

  it('10. placeLimitExit short position: quote bid 99.0 ask 99.1 places a BUY at 99.0', async () => {
    const { store, orders, audits } = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const now = 2000;
    const restMs = 900_000;
    broker.onQuote({ symbol: 'BTCUSDT', bid: 99.0, ask: 99.1, t: now }, now);
    const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

    const position: TraderPositionRecord = {
      ...baseLongPosition,
      positionId: 'pos-short-1',
      side: 'short',
      qty: 1,
      entryPrice: 100,
    };

    const riskOrder: RiskOrder = {
      role: 'exit',
      symbol: 'BTCUSDT',
      side: 'buy',
      qty: 1,
      position: {
        symbol: 'BTCUSDT',
        status: 'open',
        side: 'short',
        qty: 1,
        pendingExitQty: 0,
      },
    };

    const result = await placeLimitExit(
      {
        position,
        riskOrder,
        riskState: baseRiskState,
        caps: defaultCaps,
        filter: defaultFilter,
        ruleId: 'short-tp-rule',
        reason: 'short target reached',
        now,
        caller: 'engine',
        restMs,
      },
      deps
    );

    expect(result).toEqual({
      status: 'resting',
      orderId: 'ord-1',
      limitPrice: 99.0,
      expiresAt: now + restMs,
    });

    expect(orders).toHaveLength(1);
    expect(orders[0]?.side).toBe('buy');
    expect(orders[0]?.limitPrice).toBe(99.0);
    expect(audits).toHaveLength(1);
    expect(broker.resting()).toHaveLength(1);
    expect(broker.resting()[0]?.side).toBe('buy');
    expect(broker.resting()[0]?.limitPrice).toBe(99.0);
  });

  it('11. placeLimitExit refusals: a risk order whose qty differs from the position (blocked exit_not_reducing, one risk_block row), a position with status: \'closed\' (blocked exit_not_reducing), no filter (skipped no_filter, no row), no quote (skipped no_quote, no row). None places an order', async () => {
    const now = 2000;

    // 11a: risk order qty differs from position
    {
      const { store, orders, audits } = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 101.0, ask: 101.1, t: now }, now);
      const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

      const diffQtyRiskOrder: RiskOrder = {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'sell',
        qty: 0.5,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 0.5,
          pendingExitQty: 0,
        },
      };

      const res = await placeLimitExit(
        {
          position: baseLongPosition,
          riskOrder: diffQtyRiskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: defaultFilter,
          ruleId: 'tp',
          reason: 'target',
          now,
          caller: 'engine',
          restMs: 900_000,
        },
        deps
      );

      expect(res).toEqual({
        status: 'blocked',
        reason: 'exit_not_reducing',
        detail: 'exit order does not match open position',
      });
      expect(audits).toHaveLength(1);
      expect(audits[0]?.kind).toBe('risk_block');
      expect(orders).toHaveLength(0);
      expect(broker.resting()).toHaveLength(0);
    }

    // 11b: position with status: 'closed'
    {
      const { store, orders, audits } = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 101.0, ask: 101.1, t: now }, now);
      const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

      const closedPosition: TraderPositionRecord = {
        ...baseLongPosition,
        status: 'closed',
      };

      const res = await placeLimitExit(
        {
          position: closedPosition,
          riskOrder: baseExitRiskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: defaultFilter,
          ruleId: 'tp',
          reason: 'target',
          now,
          caller: 'engine',
          restMs: 900_000,
        },
        deps
      );

      expect(res).toEqual({
        status: 'blocked',
        reason: 'exit_not_reducing',
        detail: 'exit order does not match open position',
      });
      expect(audits).toHaveLength(1);
      expect(audits[0]?.kind).toBe('risk_block');
      expect(orders).toHaveLength(0);
      expect(broker.resting()).toHaveLength(0);
    }

    // 11c: no filter
    {
      const { store, orders, audits } = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 101.0, ask: 101.1, t: now }, now);
      const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

      const res = await placeLimitExit(
        {
          position: baseLongPosition,
          riskOrder: baseExitRiskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: undefined,
          ruleId: 'tp',
          reason: 'target',
          now,
          caller: 'engine',
          restMs: 900_000,
        },
        deps
      );

      expect(res.status).toBe('skipped');
      if (res.status === 'skipped') {
        expect(res.reason).toBe('no_filter');
      }
      expect(audits).toHaveLength(0);
      expect(orders).toHaveLength(0);
      expect(broker.resting()).toHaveLength(0);
    }

    // 11d: no quote
    {
      const { store, orders, audits } = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      // No quote on broker
      const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

      const res = await placeLimitExit(
        {
          position: baseLongPosition,
          riskOrder: baseExitRiskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: defaultFilter,
          ruleId: 'tp',
          reason: 'target',
          now,
          caller: 'engine',
          restMs: 900_000,
        },
        deps
      );

      expect(res.status).toBe('skipped');
      if (res.status === 'skipped') {
        expect(res.reason).toBe('no_quote');
      }
      expect(audits).toHaveLength(0);
      expect(orders).toHaveLength(0);
      expect(broker.resting()).toHaveLength(0);
    }
  });

  it('12. placeLimitExit while killed: a riskState with killed: true and a plain rule exit gives blocked (the reason checkOrder returns), one risk_block row, nothing placed', async () => {
    const { store, orders, audits } = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const now = 2000;
    broker.onQuote({ symbol: 'BTCUSDT', bid: 101.0, ask: 101.1, t: now }, now);
    const deps: ExecDeps = { store, broker, newId: makeIdGen('ord'), engineVersion: 3 };

    const killedRiskState: RiskState = {
      ...baseRiskState,
      killed: true,
    };

    const res = await placeLimitExit(
      {
        position: baseLongPosition,
        riskOrder: baseExitRiskOrder,
        riskState: killedRiskState,
        caps: defaultCaps,
        filter: defaultFilter,
        ruleId: 'plain-rule-exit',
        reason: 'signal reversal',
        now,
        caller: 'engine',
        restMs: 900_000,
      },
      deps
    );

    expect(res).toEqual({
      status: 'blocked',
      reason: 'killed',
      detail: 'trading is killed',
    });
    expect(audits).toHaveLength(1);
    expect(audits[0]?.kind).toBe('risk_block');
    expect(audits[0]?.detail.reason).toBe('killed');
    expect(orders).toHaveLength(0);
    expect(broker.resting()).toHaveLength(0);
  });

  it('13. edges: a limit equal to the touch is not clamped, a ceiling just above a tick multiple stays on it, and an exit rests at the touch on a two-tick spread', async () => {
    // Equal to the cap: not clamped.
    expect(limitPriceFor('buy', 100.0, { bid: 100.0, ask: 100.1 }, 0.1)).toEqual({ price: 100.0, clamped: false });
    expect(limitPriceFor('sell', 100.1, { bid: 100.0, ask: 100.1 }, 0.1)).toEqual({ price: 100.1, clamped: false });
    // 0.07 / 0.01 is 7.000000000000001: without the epsilon the ceiling would give 0.08.
    expect(0.07 / 0.01).toBeGreaterThan(7);
    expect(limitPriceFor('sell', 0.07, { bid: 0.05, ask: 0.06 }, 0.01)).toEqual({ price: 0.07, clamped: false });

    const exitAt = async (side: 'long' | 'short', bid: number, ask: number): Promise<number | null> => {
      const { store } = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const now = 2000;
      broker.onQuote({ symbol: 'BTCUSDT', bid, ask, t: now }, now);
      const position: TraderPositionRecord = { ...baseLongPosition, positionId: `pos-${side}`, side, qty: 1, entryPrice: 100 };
      const riskOrder: RiskOrder = {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: side === 'long' ? 'sell' : 'buy',
        qty: 1,
        position: { symbol: 'BTCUSDT', status: 'open', side, qty: 1, pendingExitQty: 0 },
      };
      const res = await placeLimitExit(
        {
          position,
          riskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: defaultFilter,
          ruleId: 'r',
          reason: 'time stop reached',
          now,
          caller: 'engine',
          restMs: 900_000,
        },
        { store, broker, newId: makeIdGen('ord'), engineVersion: 3 }
      );
      return res.status === 'resting' ? res.limitPrice : null;
    };
    // The far side of the book from the exiting order: a sell at the ask, a buy at the bid.
    expect(await exitAt('long', 101.0, 101.2)).toBe(101.2);
    expect(await exitAt('short', 99.0, 99.2)).toBe(99.0);
  });

  it('14. placeLimitExit refused by the broker (a stale quote) writes no order row and no audit row, like a refused market exit', async () => {
    const { store, orders, audits } = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    broker.onQuote({ symbol: 'BTCUSDT', bid: 101.0, ask: 101.1, t: 1000 }, 1000);
    const now = 1000 + 5001; // older than quoteStaleMs 5000
    const position: TraderPositionRecord = { ...baseLongPosition, positionId: 'pos-stale', side: 'long', qty: 1, entryPrice: 100 };
    const riskOrder: RiskOrder = {
      role: 'exit',
      symbol: 'BTCUSDT',
      side: 'sell',
      qty: 1,
      position: { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 },
    };
    const res = await placeLimitExit(
      { position, riskOrder, riskState: baseRiskState, caps: defaultCaps, filter: defaultFilter, ruleId: 'r', reason: 'time stop reached', now, caller: 'engine', restMs: 900_000 },
      { store, broker, newId: makeIdGen('ord'), engineVersion: 3 }
    );
    expect(res).toEqual({ status: 'rejected', reason: 'no_fresh_quote' });
    expect(orders).toEqual([]);
    expect(audits).toEqual([]);
    expect(broker.resting()).toEqual([]);
  });

  describe('engine version 7: the send time', () => {
    const NOW = 1_000_000;
    const SENT = NOW + 2_500; // the order goes out 2.5 s into the tick
    const REST = 900_000;
    const setup = (quoteT: number) => {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: quoteT }, quoteT);
      const deps: ExecDeps = { store: fake.store, broker, newId: makeIdGen('ord'), engineVersion: 7 };
      return { ...fake, broker, deps };
    };
    const entryArgs = {
      book: 'p1a' as const,
      intent: baseEnterIntent,
      referencePrice: 99.95,
      riskState: baseRiskState,
      caps: defaultCaps,
      sizeFraction: 0.1,
      margin: defaultMargin,
      filter: defaultFilter,
      now: NOW,
      caller: 'engine',
      restMs: REST,
    };
    const exitArgs = {
      position: baseLongPosition,
      riskOrder: baseExitRiskOrder,
      riskState: { ...baseRiskState, openNotional: 100, openPositions: 1, busySymbols: ['BTCUSDT'] },
      caps: defaultCaps,
      filter: defaultFilter,
      ruleId: 'trend-pullback',
      reason: 'time stop reached',
      now: NOW,
      caller: 'engine',
    };

    it('15. sendTimeOf: a later finite time is the send time, anything else is now', () => {
      expect(sendTimeOf(SENT, NOW)).toBe(SENT);
      expect(sendTimeOf(undefined, NOW)).toBe(NOW);
      expect(sendTimeOf(NOW, NOW)).toBe(NOW);
      expect(sendTimeOf(NOW - 1, NOW)).toBe(NOW);
      expect(sendTimeOf(Number.NaN, NOW)).toBe(NOW);
      expect(sendTimeOf(Number.POSITIVE_INFINITY, NOW)).toBe(NOW);
    });

    it('16. a limit entry sent later than the tick started is stamped and rests from its send, at the broker and in its row, while its audit row keeps the tick time', async () => {
      const { deps, broker, orders, audits } = setup(SENT);
      const { result } = await placeLimitEntry({ ...entryArgs, sentAt: SENT }, deps);
      expect(result).toMatchObject({ status: 'resting', expiresAt: SENT + REST });
      expect(orders).toHaveLength(1);
      expect(orders[0]).toMatchObject({ status: 'resting', createdAt: SENT, expiresAt: SENT + REST, closedAt: null });
      expect(broker.resting()).toMatchObject([{ createdAt: SENT, expiresAt: SENT + REST, arrived: false }]);
      // The order reaches the venue its latency after the SEND.
      expect(broker.pendingArrivals()).toEqual([{ orderId: 'ord-1', symbol: 'BTCUSDT', liveAt: SENT + 100 }]);
      expect(audits.map((a) => [a.kind, a.t])).toEqual([['order_placed', NOW]]);
      expect((audits[0].detail as { expiresAt: number }).expiresAt).toBe(SENT + REST);

      // Without a send time, or with one that is not later, everything is stamped with the tick time as before.
      for (const sentAt of [undefined, NOW, NOW - 5, Number.NaN]) {
        const plain = setup(NOW);
        const res = await placeLimitEntry({ ...entryArgs, sentAt }, plain.deps);
        expect(res.result).toMatchObject({ status: 'resting', expiresAt: NOW + REST });
        expect(plain.orders[0]).toMatchObject({ createdAt: NOW, expiresAt: NOW + REST });
        expect(plain.broker.resting()[0].createdAt).toBe(NOW);
      }
    });

    it('17. a limit entry the broker refuses at its send is written as rejected at the send time, with the audit row at the tick time', async () => {
      // The stored quote is 5.5 s older than the send: no fresh quote at the send.
      const { deps, orders, audits, broker } = setup(SENT - 5_500);
      const { result } = await placeLimitEntry({ ...entryArgs, sentAt: SENT }, deps);
      expect(result).toEqual({ status: 'rejected', reason: 'no_fresh_quote' });
      expect(orders).toMatchObject([{ status: 'rejected', createdAt: SENT, closedAt: SENT, expiresAt: SENT + REST, closeReason: 'no_fresh_quote' }]);
      expect(audits.map((a) => [a.kind, a.t])).toEqual([['order_rejected', NOW]]);
      expect(broker.resting()).toEqual([]);
    });

    it('18. a limit exit sent later is stamped and rests from its send, its audit row keeps the tick time', async () => {
      const { deps, broker, orders, audits } = setup(SENT);
      const result = await placeLimitExit({ ...exitArgs, sentAt: SENT, restMs: REST }, deps);
      expect(result).toMatchObject({ status: 'resting', limitPrice: 100.1, expiresAt: SENT + REST });
      expect(orders).toMatchObject([{ role: 'exit', status: 'resting', createdAt: SENT, expiresAt: SENT + REST }]);
      expect(broker.resting()).toMatchObject([{ createdAt: SENT, expiresAt: SENT + REST }]);
      expect(audits.map((a) => [a.kind, a.t])).toEqual([['order_placed', NOW]]);
    });

    it('19. a market entry and a market exit sent later fill at the send time: the order, the fill, the position entry and exit carry it, the audit rows keep the tick time', async () => {
      const entry = setup(SENT);
      const { result } = await executeEntry({ ...entryArgs, intent: { ...baseEnterIntent, orderType: 'market' }, sentAt: SENT }, entry.deps);
      expect(result.status).toBe('filled');
      expect(entry.orders).toMatchObject([{ type: 'market', status: 'filled', createdAt: SENT, closedAt: SENT }]);
      expect(entry.fills).toMatchObject([{ t: SENT }]);
      expect(entry.positions).toMatchObject([{ entryT: SENT }]);
      // The fill row of the audit trail carries the fill's own time, every other row the tick time.
      expect(entry.audits.every((a) => a.t === NOW || a.t === SENT)).toBe(true);
      expect(entry.audits.filter((a) => a.t === NOW).length).toBeGreaterThan(0);

      const exit = setup(SENT);
      const closed = await executeExit({ ...exitArgs, sentAt: SENT }, exit.deps);
      expect(closed.status).toBe('closed');
      expect(exit.orders).toMatchObject([{ role: 'exit', type: 'market', status: 'filled', createdAt: SENT, closedAt: SENT }]);
      expect(exit.fills).toMatchObject([{ t: SENT }]);
      const close = exit.calls.find((c) => c.method === 'closePosition')!;
      expect((close.args[1] as { exitT: number }).exitT).toBe(SENT);

      // The stored quote at the tick time is older than the stale limit only when the send is far later: here it is fresh.
      const plain = setup(NOW);
      const before = await executeEntry({ ...entryArgs, intent: { ...baseEnterIntent, orderType: 'market' } }, plain.deps);
      expect(before.result.status).toBe('filled');
      expect(plain.orders).toMatchObject([{ createdAt: NOW, closedAt: NOW }]);
      expect(plain.positions).toMatchObject([{ entryT: NOW }]);
    });

    it('20. a market entry the broker refuses at its send is written as rejected at the send time, with the audit row at the tick time', async () => {
      // The stored quote is 5.5 s older than the send: no fresh quote at the send.
      const { deps, orders, audits, fills } = setup(SENT - 5_500);
      const { result } = await executeEntry({ ...entryArgs, intent: { ...baseEnterIntent, orderType: 'market' }, sentAt: SENT }, deps);
      expect(result).toEqual({ status: 'rejected', reason: 'no_fresh_quote' });
      expect(orders).toMatchObject([{ type: 'market', status: 'rejected', createdAt: SENT, closedAt: SENT, closeReason: 'no_fresh_quote' }]);
      expect(fills).toEqual([]);
      expect(audits.map((a) => [a.kind, a.t])).toEqual([['order_rejected', NOW]]);
    });
  });
});
