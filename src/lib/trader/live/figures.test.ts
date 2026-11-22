import { describe, expect, it } from 'vitest';
import { liveTradeFigures } from './figures';
import type { LiveOrderRecord, LiveTradeRecord } from './types';

function createMockTrade(partial: Partial<LiveTradeRecord>): LiveTradeRecord {
  return {
    venue: 'demo',
    tradeId: '00000000-0000-0000-0000-000000000000',
    book: 't80d',
    ruleId: 't80d-trend-tail-managed-perp-4h',
    engineVersion: 1,
    symbol: 'ETHUSDT',
    side: 'short',
    paper: {
      entryPrice: 1683.6,
      entryT: 1000,
      qty: 0.122,
      stopPrice: 1728.59,
      signalBarT: 1000,
      reason: null,
    },
    active: false,
    phase: 'closed',
    endReason: null,
    plan: null,
    recovery: null,
    leverageConfirmed: null,
    leverageConfirmedAt: null,
    entry: null,
    stop: null,
    venueLiqPrice: null,
    closeCause: null,
    closeStartedAt: null,
    flatAt: 2000,
    closeSeq: 1,
    result: null,
    createdAt: 1000,
    updatedAt: 2000,
    ...partial,
  };
}

function createMockOrder(partial: Partial<LiveOrderRecord>): LiveOrderRecord {
  return {
    venue: 'demo',
    clientId: 'ord-1',
    tradeId: '00000000-0000-0000-0000-000000000000',
    kind: 'exit',
    symbol: 'ETHUSDT',
    side: 'buy',
    qty: 0.1,
    reduceOnly: true,
    triggerPrice: null,
    status: 'filled',
    reason: null,
    venueCode: null,
    venueOrderId: 101,
    triggeredOrderId: null,
    venueStatus: 'FILLED',
    executedQty: 0.1,
    avgPrice: 1740,
    venueBid: null,
    venueAsk: null,
    attempts: 1,
    claimedBy: null,
    claimedAt: null,
    sentAt: 1500,
    venueT: 1500,
    createdAt: 1500,
    updatedAt: 1500,
    ...partial,
  };
}

describe('liveTradeFigures', () => {
  it('1. filled short gives real leverage, entry-based margin, notional, stopPctOfMargin and netPctOfMargin', () => {
    const trade = createMockTrade({
      leverageConfirmed: 23,
      entry: { qty: 0.122, avgPrice: 1683.60557, t: 1000 },
      stop: {
        clientAlgoId: 'stop-algo-1',
        algoId: 201,
        triggerPrice: 1728.59,
        qty: 0.122,
        seq: 0,
        confirmedAt: 1000,
      },
      venueLiqPrice: 1748.15,
      result: {
        pnl: -6.0,
        commission: 1.0,
        funding: -0.05130651,
        net: -7.05130651,
        fills: 2,
        unmatchedFills: 0,
        fundingMissing: false,
        readAt: 2000,
      },
    });

    const figures = liveTradeFigures(trade);

    const expectedMargin = (0.122 * 1683.60557) / 23;
    const expectedNotional = 0.122 * 1683.60557;
    const expectedStopPct =
      -((1728.59 - 1683.60557) / 1683.60557) * 23 * 100;
    const expectedNetPct = (-7.05130651 / expectedMargin) * 100;

    expect(figures.leverage).toBe(23);
    expect(figures.leverageBasis).toBe('confirmed');
    expect(figures.margin).toBeCloseTo(expectedMargin, 8);
    expect(figures.marginBasis).toBe('entry');
    expect(figures.notional).toBeCloseTo(expectedNotional, 8);
    expect(figures.entryPrice).toBe(1683.60557);
    expect(figures.stopPrice).toBe(1728.59);
    expect(figures.stopPctOfMargin).toBeCloseTo(expectedStopPct, 6);
    expect(figures.stopPctOfMargin).toBeCloseTo(-61.47, 1);
    expect(figures.liquidationPrice).toBe(1748.15);
    expect(figures.exitPrice).toBeNull();
    expect(figures.netUsdt).toBe(-7.05130651);
    expect(figures.netPctOfMargin).toBeCloseTo(expectedNetPct, 6);
    expect(figures.fundingMissing).toBe(false);
    expect(figures.venueStopFirst).toBe(false);
  });

  it('2. planned row with no entry gives plan.margin basis sized, entryPrice null, stopPctOfMargin null, netPctOfMargin null', () => {
    const trade = createMockTrade({
      plan: {
        touch: 1680,
        stopPrice: 1720,
        stopDistance: 40,
        buffer: 1,
        required: 10,
        mmr: 0.05,
        bracketMaxLeverage: 20,
        bracketNotionalCap: 50000,
        leverage: 15,
        availableBalance: 1000,
        marginInUse: 0,
        sizingBalance: 1000,
        baseMargin: 100,
        recoveryNotional: 0,
        margin: 100,
        capped: false,
        notional: 1500,
        qty: 0.89,
      },
      entry: null,
      leverageConfirmed: null,
      result: null,
      stop: null,
    });

    const figures = liveTradeFigures(trade);

    expect(figures.leverage).toBe(15);
    expect(figures.leverageBasis).toBe('planned');
    expect(figures.margin).toBe(100);
    expect(figures.marginBasis).toBe('sized');
    expect(figures.notional).toBe(1500);
    expect(figures.entryPrice).toBeNull();
    expect(figures.stopPrice).toBe(1720);
    expect(figures.stopPctOfMargin).toBeNull();
    expect(figures.liquidationPrice).toBeNull();
    expect(figures.exitPrice).toBeNull();
    expect(figures.netUsdt).toBeNull();
    expect(figures.netPctOfMargin).toBeNull();
    expect(figures.fundingMissing).toBe(false);
    expect(figures.venueStopFirst).toBe(false);
  });

  it('3. row with no plan and no entry gives every number null, bases null', () => {
    const trade = createMockTrade({
      plan: null,
      entry: null,
      leverageConfirmed: null,
      stop: null,
      venueLiqPrice: null,
      result: null,
      closeCause: null,
    });

    const figures = liveTradeFigures(trade);

    expect(figures.leverage).toBeNull();
    expect(figures.leverageBasis).toBeNull();
    expect(figures.margin).toBeNull();
    expect(figures.marginBasis).toBeNull();
    expect(figures.notional).toBeNull();
    expect(figures.entryPrice).toBeNull();
    expect(figures.stopPrice).toBeNull();
    expect(figures.stopPctOfMargin).toBeNull();
    expect(figures.liquidationPrice).toBeNull();
    expect(figures.exitPrice).toBeNull();
    expect(figures.netUsdt).toBeNull();
    expect(figures.netPctOfMargin).toBeNull();
    expect(figures.fundingMissing).toBe(false);
    expect(figures.venueStopFirst).toBe(false);
  });

  it('4. exitPrice from two filled exit orders is their weighted mean, ignoring entry and rejected stop', () => {
    const trade = createMockTrade({
      entry: { qty: 0.122, avgPrice: 1683.6, t: 1000 },
      leverageConfirmed: 20,
    });

    const orders: LiveOrderRecord[] = [
      createMockOrder({
        clientId: 'ord-entry',
        kind: 'entry',
        status: 'filled',
        executedQty: 0.122,
        avgPrice: 1683.6,
      }),
      createMockOrder({
        clientId: 'ord-stop-rejected',
        kind: 'stop',
        status: 'rejected',
        executedQty: 0,
        avgPrice: null,
      }),
      createMockOrder({
        clientId: 'ord-exit-1',
        kind: 'exit',
        status: 'filled',
        executedQty: 0.1,
        avgPrice: 1740,
      }),
      createMockOrder({
        clientId: 'ord-exit-2',
        kind: 'exit',
        status: 'filled',
        executedQty: 0.022,
        avgPrice: 1741,
      }),
      // A flatten row belongs to a flatten request, not to a trade: it never counts.
      createMockOrder({
        clientId: 'ord-flatten',
        kind: 'flatten',
        status: 'filled',
        executedQty: 5,
        avgPrice: 2000,
      }),
    ];

    const figures = liveTradeFigures(trade, orders);

    const expectedExit = (0.1 * 1740 + 0.022 * 1741) / (0.1 + 0.022);
    expect(figures.exitPrice).toBeCloseTo(expectedExit, 6);
  });

  it('5. venueStopFirst is true only for closeCause stop_fired', () => {
    const tradeFired = createMockTrade({ closeCause: 'stop_fired' });
    expect(liveTradeFigures(tradeFired).venueStopFirst).toBe(true);

    const tradeExit = createMockTrade({ closeCause: 'paper_exit' });
    expect(liveTradeFigures(tradeExit).venueStopFirst).toBe(false);

    const tradeLiq = createMockTrade({ closeCause: 'liq_inside_stop' });
    expect(liveTradeFigures(tradeLiq).venueStopFirst).toBe(false);

    const tradeNull = createMockTrade({ closeCause: null });
    expect(liveTradeFigures(tradeNull).venueStopFirst).toBe(false);
  });

  it('6. result with net 0 gives netPctOfMargin 0, result null gives null', () => {
    const tradeZeroNet = createMockTrade({
      leverageConfirmed: 10,
      entry: { qty: 1, avgPrice: 100, t: 1000 },
      result: {
        pnl: 1.0,
        commission: 1.0,
        funding: 0,
        net: 0,
        fills: 2,
        unmatchedFills: 0,
        fundingMissing: false,
        readAt: 2000,
      },
    });
    expect(liveTradeFigures(tradeZeroNet).netPctOfMargin).toBe(0);

    const tradeNullResult = createMockTrade({
      leverageConfirmed: 10,
      entry: { qty: 1, avgPrice: 100, t: 1000 },
      result: null,
    });
    expect(liveTradeFigures(tradeNullResult).netPctOfMargin).toBeNull();
  });
});
