import { describe, expect, it } from 'vitest';
import type { DemoVenueFilter } from '@/lib/execution/binance-demo';
import type { TraderFillRecord, TraderOrderRecord } from '../types';
import {
  type DemoConfig,
  DEMO_BOOK,
  DEMO_CONFIG_DEFAULTS,
  type TraderDemoOrderRecord,
} from './types';
import {
  classifyVenueOrder,
  demoClientOrderId,
  demoGap,
  type DemoPlanInput,
  planDemoOrder,
  reconcileDemo,
  summariseDemo,
  utcDayStart,
} from './plan';

const BASE_T = 1_000_000;

function paperOrder(overrides?: Partial<TraderOrderRecord>): TraderOrderRecord {
  return {
    orderId: '11111111-1111-4111-8111-111111111111',
    book: DEMO_BOOK,
    engineVersion: 1,
    ruleId: 'rule-1',
    symbol: 'XRPUSDT',
    side: 'buy',
    type: 'market',
    role: 'entry',
    limitPrice: null,
    qty: 195.3,
    status: 'filled',
    positionId: 'pos-1',
    signalBarT: BASE_T - 60_000,
    replacesOrderId: null,
    reason: 'test signal',
    createdAt: BASE_T,
    expiresAt: null,
    closedAt: BASE_T,
    closeReason: 'fill',
    ...overrides,
  };
}

function paperFill(overrides?: Partial<TraderFillRecord>): TraderFillRecord {
  return {
    fillId: 'fill-1',
    orderId: '11111111-1111-4111-8111-111111111111',
    book: DEMO_BOOK,
    engineVersion: 1,
    symbol: 'XRPUSDT',
    side: 'buy',
    price: 0.512,
    qty: 195.3,
    fee: 0.05,
    liquidity: 'taker',
    t: BASE_T,
    bid: 0.5119,
    ask: 0.512,
    ...overrides,
  };
}

function filter(overrides?: Partial<DemoVenueFilter>): DemoVenueFilter {
  return {
    symbol: 'XRPUSDT',
    status: 'TRADING',
    stepSize: 0.1,
    minQty: 0.1,
    minNotional: 5,
    tickSize: 0.0001,
    ...overrides,
  };
}

function config(overrides?: Partial<DemoConfig>): DemoConfig {
  return {
    ...DEMO_CONFIG_DEFAULTS,
    allowedSymbols: ['XRPUSDT', 'BTCUSDT'],
    ...overrides,
  };
}

function demoRow(overrides?: Partial<TraderDemoOrderRecord>): TraderDemoOrderRecord {
  return {
    paperOrderId: '11111111-1111-4111-8111-111111111111',
    paperPositionId: 'pos-1',
    book: DEMO_BOOK,
    engineVersion: 1,
    symbol: 'XRPUSDT',
    side: 'buy',
    role: 'entry',
    clientOrderId: 'td-order1',
    paperQty: 195.3,
    paperPrice: 0.512,
    paperT: BASE_T,
    qty: 195.3,
    reduceOnly: false,
    status: 'filled',
    reason: null,
    venueCode: null,
    venueOrderId: 12345,
    venueStatus: 'FILLED',
    executedQty: 195.3,
    avgPrice: 0.512,
    commission: 0.04,
    venueBid: 0.5119,
    venueAsk: 0.5121,
    attempts: 1,
    claimedBy: 'demo',
    claimedAt: BASE_T + 100,
    sentAt: BASE_T + 200,
    venueT: BASE_T + 300,
    late: false,
    createdAt: BASE_T,
    updatedAt: BASE_T + 300,
    ...overrides,
  };
}

function makeBaseInput(overrides?: Partial<DemoPlanInput>): DemoPlanInput {
  return {
    order: paperOrder(),
    fill: paperFill(),
    entryRow: null,
    filter: filter(),
    now: BASE_T + 1_500,
    enabled: true,
    config: config(),
    heldSymbols: [],
    sendsToday: 0,
    ...overrides,
  };
}

describe('demo plan', () => {
  it('1. client order id formats UUID and validates length and characters', () => {
    expect(demoClientOrderId('123e4567-e89b-12d3-a456-426614174000')).toBe(
      'td-123e4567e89b12d3a456426614174000'
    );
    expect(demoClientOrderId('123e4567-e89b-12d3-a456-426614174000').length).toBe(35);

    expect(() => demoClientOrderId('a'.repeat(40))).toThrow(RangeError);
    expect(() => demoClientOrderId('order with space')).toThrow(RangeError);
  });

  it('2. base case sends market entry buy rounded down to step', () => {
    const plan = planDemoOrder(makeBaseInput());
    expect(plan).toEqual({
      action: 'send',
      side: 'buy',
      qty: 195.3,
      reduceOnly: false,
      late: false,
    });

    const roundedPlan = planDemoOrder(
      makeBaseInput({
        order: paperOrder({ qty: 195.37 }),
        fill: paperFill({ qty: 195.37 }),
      })
    );
    expect(roundedPlan).toEqual({
      action: 'send',
      side: 'buy',
      qty: 195.3,
      reduceOnly: false,
      late: false,
    });
  });

  it('3. skips unsupported order when book, type, status, or positionId is invalid', () => {
    expect(planDemoOrder(makeBaseInput({ order: paperOrder({ book: 'manual' }) }))).toEqual({
      action: 'skip',
      reason: 'unsupported_order',
    });
    expect(planDemoOrder(makeBaseInput({ order: paperOrder({ type: 'limit' }) }))).toEqual({
      action: 'skip',
      reason: 'unsupported_order',
    });
    expect(planDemoOrder(makeBaseInput({ order: paperOrder({ status: 'resting' }) }))).toEqual({
      action: 'skip',
      reason: 'unsupported_order',
    });
    expect(planDemoOrder(makeBaseInput({ order: paperOrder({ positionId: null }) }))).toEqual({
      action: 'skip',
      reason: 'unsupported_order',
    });
  });

  it('4. skips no_paper_fill when fill is missing or does not match order', () => {
    expect(planDemoOrder(makeBaseInput({ fill: null }))).toEqual({
      action: 'skip',
      reason: 'no_paper_fill',
    });
    expect(planDemoOrder(makeBaseInput({ fill: paperFill({ orderId: 'other-order' }) }))).toEqual({
      action: 'skip',
      reason: 'no_paper_fill',
    });
    expect(planDemoOrder(makeBaseInput({ fill: paperFill({ symbol: 'BTCUSDT' }) }))).toEqual({
      action: 'skip',
      reason: 'no_paper_fill',
    });
    expect(planDemoOrder(makeBaseInput({ fill: paperFill({ side: 'sell' }) }))).toEqual({
      action: 'skip',
      reason: 'no_paper_fill',
    });
    expect(planDemoOrder(makeBaseInput({ fill: paperFill({ qty: 0 }) }))).toEqual({
      action: 'skip',
      reason: 'no_paper_fill',
    });
    expect(planDemoOrder(makeBaseInput({ fill: paperFill({ price: Number.NaN }) }))).toEqual({
      action: 'skip',
      reason: 'no_paper_fill',
    });
    expect(planDemoOrder(makeBaseInput({ now: Number.NaN }))).toEqual({
      action: 'skip',
      reason: 'no_paper_fill',
    });
  });

  it('5. skips symbol_not_allowed and prioritizes it over disabled', () => {
    expect(
      planDemoOrder(
        makeBaseInput({
          order: paperOrder({ symbol: 'SOLUSDT' }),
          fill: paperFill({ symbol: 'SOLUSDT' }),
          filter: filter({ symbol: 'SOLUSDT' }),
          enabled: true,
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'symbol_not_allowed',
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: paperOrder({ symbol: 'SOLUSDT' }),
          fill: paperFill({ symbol: 'SOLUSDT' }),
          filter: filter({ symbol: 'SOLUSDT' }),
          enabled: false,
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'symbol_not_allowed',
    });
  });

  it('6. checks entry conditions in order: disabled, stale, filters, caps, and notionals', () => {
    expect(planDemoOrder(makeBaseInput({ enabled: false, now: BASE_T + 40_000 }))).toEqual({
      action: 'skip',
      reason: 'disabled',
    });

    expect(planDemoOrder(makeBaseInput({ now: BASE_T + 30_001 }))).toEqual({
      action: 'skip',
      reason: 'stale',
    });
    expect(planDemoOrder(makeBaseInput({ now: BASE_T + 30_000 }))).toEqual({
      action: 'send',
      side: 'buy',
      qty: 195.3,
      reduceOnly: false,
      late: false,
    });

    expect(planDemoOrder(makeBaseInput({ filter: undefined }))).toEqual({
      action: 'skip',
      reason: 'no_filter',
    });
    expect(planDemoOrder(makeBaseInput({ filter: filter({ symbol: 'BTCUSDT' }) }))).toEqual({
      action: 'skip',
      reason: 'no_filter',
    });

    expect(planDemoOrder(makeBaseInput({ filter: filter({ status: 'BREAK' }) }))).toEqual({
      action: 'skip',
      reason: 'not_trading',
    });

    expect(planDemoOrder(makeBaseInput({ heldSymbols: ['XRPUSDT'] }))).toEqual({
      action: 'skip',
      reason: 'symbol_already_open',
    });

    const tenHeldSymbols = [
      'ADAUSDT',
      'BNBUSDT',
      'BTCUSDT',
      'DOGEUSDT',
      'DOTUSDT',
      'ETHUSDT',
      'LINKUSDT',
      'LTCUSDT',
      'SOLUSDT',
      'TRXUSDT',
    ];
    expect(planDemoOrder(makeBaseInput({ heldSymbols: tenHeldSymbols }))).toEqual({
      action: 'skip',
      reason: 'over_position_cap',
    });

    expect(planDemoOrder(makeBaseInput({ sendsToday: 80 }))).toEqual({
      action: 'skip',
      reason: 'over_daily_order_cap',
    });
    // An unknown count never allows a send.
    expect(planDemoOrder(makeBaseInput({ sendsToday: Number.NaN }))).toEqual({
      action: 'skip',
      reason: 'over_daily_order_cap',
    });
    expect(planDemoOrder(makeBaseInput({ sendsToday: 79 }))).toEqual({
      action: 'send',
      side: 'buy',
      qty: 195.3,
      reduceOnly: false,
      late: false,
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: paperOrder({ qty: 0.05 }),
          fill: paperFill({ qty: 0.05 }),
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'below_min_qty',
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: paperOrder({ qty: 9.0 }),
          fill: paperFill({ qty: 9.0, price: 0.512 }),
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'below_min_notional',
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: paperOrder({ qty: 500 }),
          fill: paperFill({ qty: 500, price: 0.512 }),
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'over_notional_cap',
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: paperOrder({ qty: 488.2 }),
          fill: paperFill({ qty: 488.2, price: 0.512 }),
        })
      )
    ).toEqual({
      action: 'send',
      side: 'buy',
      qty: 488.2,
      reduceOnly: false,
      late: false,
    });
  });

  it('7. enforces priority order among entry skip checks', () => {
    expect(
      planDemoOrder(
        makeBaseInput({
          now: BASE_T + 30_001,
          filter: undefined,
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'stale',
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          heldSymbols: ['XRPUSDT'],
          sendsToday: 80,
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'symbol_already_open',
    });
  });

  it('8. exit sends opposite side with entry row executedQty and reduceOnly true', () => {
    const entry = demoRow({
      role: 'entry',
      side: 'buy',
      status: 'filled',
      executedQty: 195.3,
      paperPositionId: 'pos-1',
    });
    const exitOrder = paperOrder({
      role: 'exit',
      side: 'sell',
      qty: 195.37,
      positionId: 'pos-1',
    });
    const exitFill = paperFill({
      side: 'sell',
      qty: 195.37,
    });

    const plan = planDemoOrder(
      makeBaseInput({
        order: exitOrder,
        fill: exitFill,
        entryRow: entry,
      })
    );

    expect(plan).toEqual({
      action: 'send',
      side: 'sell',
      qty: 195.3,
      reduceOnly: true,
      late: false,
    });

    const partialEntry = demoRow({
      role: 'entry',
      side: 'buy',
      status: 'partial',
      executedQty: 100,
      paperPositionId: 'pos-1',
    });
    const partialPlan = planDemoOrder(
      makeBaseInput({
        order: exitOrder,
        fill: exitFill,
        entryRow: partialEntry,
      })
    );

    expect(partialPlan).toEqual({
      action: 'send',
      side: 'sell',
      qty: 100,
      reduceOnly: true,
      late: false,
    });
  });

  it('9. skips no_demo_position when entry row is invalid, missing, or mismatched', () => {
    const baseExitOrder = paperOrder({ role: 'exit', side: 'sell', positionId: 'pos-1' });
    const baseExitFill = paperFill({ side: 'sell' });
    const goodEntry = demoRow({
      role: 'entry',
      side: 'buy',
      status: 'filled',
      executedQty: 195.3,
      paperPositionId: 'pos-1',
      symbol: 'XRPUSDT',
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: baseExitOrder,
          fill: baseExitFill,
          entryRow: null,
        })
      )
    ).toEqual({ action: 'skip', reason: 'no_demo_position' });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: baseExitOrder,
          fill: baseExitFill,
          entryRow: { ...goodEntry, paperPositionId: 'other-pos' },
        })
      )
    ).toEqual({ action: 'skip', reason: 'no_demo_position' });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: baseExitOrder,
          fill: baseExitFill,
          entryRow: { ...goodEntry, symbol: 'BTCUSDT' },
        })
      )
    ).toEqual({ action: 'skip', reason: 'no_demo_position' });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: baseExitOrder,
          fill: baseExitFill,
          entryRow: { ...goodEntry, role: 'exit' },
        })
      )
    ).toEqual({ action: 'skip', reason: 'no_demo_position' });

    for (const status of ['rejected', 'skipped', 'pending', 'unknown'] as const) {
      expect(
        planDemoOrder(
          makeBaseInput({
            order: baseExitOrder,
            fill: baseExitFill,
            entryRow: { ...goodEntry, status },
          })
        )
      ).toEqual({ action: 'skip', reason: 'no_demo_position' });
    }

    expect(
      planDemoOrder(
        makeBaseInput({
          order: baseExitOrder,
          fill: baseExitFill,
          entryRow: { ...goodEntry, executedQty: null },
        })
      )
    ).toEqual({ action: 'skip', reason: 'no_demo_position' });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: baseExitOrder,
          fill: baseExitFill,
          entryRow: { ...goodEntry, executedQty: 0 },
        })
      )
    ).toEqual({ action: 'skip', reason: 'no_demo_position' });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: baseExitOrder,
          fill: baseExitFill,
          entryRow: { ...goodEntry, executedQty: Number.NaN },
        })
      )
    ).toEqual({ action: 'skip', reason: 'no_demo_position' });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: baseExitOrder,
          fill: baseExitFill,
          entryRow: { ...goodEntry, side: 'sell' },
        })
      )
    ).toEqual({ action: 'skip', reason: 'no_demo_position' });
  });

  it('10. skips exit as disabled only after verifying valid demo position', () => {
    const exitOrder = paperOrder({ role: 'exit', side: 'sell', positionId: 'pos-1' });
    const exitFill = paperFill({ side: 'sell' });
    const goodEntry = demoRow({
      role: 'entry',
      side: 'buy',
      status: 'filled',
      executedQty: 195.3,
      paperPositionId: 'pos-1',
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: exitOrder,
          fill: exitFill,
          entryRow: goodEntry,
          enabled: false,
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'disabled',
    });

    expect(
      planDemoOrder(
        makeBaseInput({
          order: exitOrder,
          fill: exitFill,
          entryRow: null,
          enabled: false,
        })
      )
    ).toEqual({
      action: 'skip',
      reason: 'no_demo_position',
    });
  });

  it('11. exit is never blocked by lateness or caps but marks late correctly', () => {
    const exitOrder = paperOrder({ role: 'exit', side: 'sell', positionId: 'pos-1' });
    const exitFill = paperFill({ side: 'sell', t: BASE_T });
    const goodEntry = demoRow({
      role: 'entry',
      side: 'buy',
      status: 'filled',
      executedQty: 195.3,
      paperPositionId: 'pos-1',
    });

    const latePlan = planDemoOrder(
      makeBaseInput({
        order: exitOrder,
        fill: exitFill,
        entryRow: goodEntry,
        now: BASE_T + 3_600_000,
        heldSymbols: [
          'ADAUSDT',
          'BNBUSDT',
          'BTCUSDT',
          'DOGEUSDT',
          'DOTUSDT',
          'ETHUSDT',
          'LINKUSDT',
          'LTCUSDT',
          'SOLUSDT',
          'TRXUSDT',
        ],
        sendsToday: 80,
        filter: undefined,
      })
    );

    expect(latePlan).toEqual({
      action: 'send',
      side: 'sell',
      qty: 195.3,
      reduceOnly: true,
      late: true,
    });

    const notLatePlan = planDemoOrder(
      makeBaseInput({
        order: exitOrder,
        fill: exitFill,
        entryRow: goodEntry,
        now: BASE_T + 30_000,
      })
    );

    expect(notLatePlan).toEqual({
      action: 'send',
      side: 'sell',
      qty: 195.3,
      reduceOnly: true,
      late: false,
    });
  });

  it('12. classifyVenueOrder maps status and executedQty to order status and reason', () => {
    expect(classifyVenueOrder({ status: 'FILLED', executedQty: 12.5 })).toEqual({
      status: 'filled',
      reason: null,
    });

    expect(classifyVenueOrder({ status: 'EXPIRED', executedQty: 4 })).toEqual({
      status: 'partial',
      reason: null,
    });

    for (const status of ['EXPIRED', 'CANCELED', 'REJECTED', 'EXPIRED_IN_MATCH']) {
      expect(classifyVenueOrder({ status, executedQty: 0 })).toEqual({
        status: 'rejected',
        reason: 'no_fill',
      });
    }

    expect(classifyVenueOrder({ status: 'NEW', executedQty: 0 })).toEqual({
      status: 'unknown',
      reason: null,
    });
    expect(classifyVenueOrder({ status: 'PARTIALLY_FILLED', executedQty: 3 })).toEqual({
      status: 'unknown',
      reason: null,
    });
    expect(classifyVenueOrder({ status: 'WHATEVER', executedQty: 0 })).toEqual({
      status: 'unknown',
      reason: null,
    });
    expect(classifyVenueOrder({ status: 'FILLED', executedQty: 0 })).toEqual({
      status: 'unknown',
      reason: null,
    });
    expect(classifyVenueOrder({ status: 'FILLED', executedQty: Number.NaN })).toEqual({
      status: 'unknown',
      reason: null,
    });
  });

  it('13. reconcileDemo reports ok when matching and lists mismatches sorted by symbol', () => {
    const stepMap: Record<string, number> = {
      BTCUSDT: 0.001,
      ETHUSDT: 0.01,
      XRPUSDT: 0.1,
    };
    const stepOf = (s: string) => stepMap[s];

    const matchRes = reconcileDemo({
      expected: [
        { symbol: 'BTCUSDT', qty: 1.5 },
        { symbol: 'ETHUSDT', qty: -2.0 },
      ],
      actual: [
        { symbol: 'BTCUSDT', positionAmt: 1.5 },
        { symbol: 'ETHUSDT', positionAmt: -2.0 },
      ],
      openOrderCount: 0,
      stepOf,
    });
    expect(matchRes).toEqual({
      ok: true,
      reason: null,
      mismatches: [],
    });

    const mismatchRes = reconcileDemo({
      expected: [
        { symbol: 'XRPUSDT', qty: 100 },
        { symbol: 'BTCUSDT', qty: 1.0 },
      ],
      actual: [
        { symbol: 'BTCUSDT', positionAmt: -1.0 },
        { symbol: 'ETHUSDT', positionAmt: 5.0 },
      ],
      openOrderCount: 0,
      stepOf,
    });
    expect(mismatchRes.ok).toBe(false);
    expect(mismatchRes.reason).toBe('position_mismatch');
    expect(mismatchRes.mismatches).toEqual([
      { symbol: 'BTCUSDT', expected: 1.0, actual: -1.0 },
      { symbol: 'ETHUSDT', expected: 0, actual: 5.0 },
      { symbol: 'XRPUSDT', expected: 100, actual: 0 },
    ]);
  });

  it('14. reconcileDemo evaluates step-based tolerance and fallback step', () => {
    const resWithin = reconcileDemo({
      expected: [{ symbol: 'BTCUSDT', qty: 0.3 }],
      actual: [{ symbol: 'BTCUSDT', positionAmt: 0.30000000001 }],
      openOrderCount: 0,
      stepOf: () => 0.1,
    });
    expect(resWithin.ok).toBe(true);
    expect(resWithin.mismatches).toEqual([]);

    const resOver = reconcileDemo({
      expected: [{ symbol: 'BTCUSDT', qty: 0.3 }],
      actual: [{ symbol: 'BTCUSDT', positionAmt: 0.36 }],
      openOrderCount: 0,
      stepOf: () => 0.1,
    });
    expect(resOver.ok).toBe(false);
    expect(resOver.reason).toBe('position_mismatch');
    expect(resOver.mismatches).toHaveLength(1);

    const resUnknownDiff1 = reconcileDemo({
      expected: [{ symbol: 'XYZUSDT', qty: 1.0 }],
      actual: [{ symbol: 'XYZUSDT', positionAmt: 1.0001 }],
      openOrderCount: 0,
      stepOf: () => undefined,
    });
    expect(resUnknownDiff1.ok).toBe(false);
    expect(resUnknownDiff1.mismatches).toHaveLength(1);

    const resUnknownDiff2 = reconcileDemo({
      expected: [{ symbol: 'XYZUSDT', qty: 1.0 }],
      actual: [{ symbol: 'XYZUSDT', positionAmt: 1.0 + 1e-10 }],
      openOrderCount: 0,
      stepOf: () => undefined,
    });
    expect(resUnknownDiff2.ok).toBe(true);
    expect(resUnknownDiff2.mismatches).toEqual([]);
  });

  it('15. reconcileDemo handles open orders, NaN values, and sums duplicate symbols', () => {
    const openOrderRes = reconcileDemo({
      expected: [{ symbol: 'BTCUSDT', qty: 1.0 }],
      actual: [{ symbol: 'BTCUSDT', positionAmt: 1.0 }],
      openOrderCount: 1,
      stepOf: () => 0.001,
    });
    expect(openOrderRes).toEqual({
      ok: false,
      reason: 'open_order_on_venue',
      mismatches: [],
    });

    const bothRes = reconcileDemo({
      expected: [{ symbol: 'BTCUSDT', qty: 1.0 }],
      actual: [{ symbol: 'BTCUSDT', positionAmt: 2.0 }],
      openOrderCount: 1,
      stepOf: () => 0.001,
    });
    expect(bothRes.ok).toBe(false);
    expect(bothRes.reason).toBe('position_mismatch');
    expect(bothRes.mismatches).toHaveLength(1);

    const nanOpenRes = reconcileDemo({
      expected: [{ symbol: 'BTCUSDT', qty: 1.0 }],
      actual: [{ symbol: 'BTCUSDT', positionAmt: 1.0 }],
      openOrderCount: Number.NaN,
      stepOf: () => 0.001,
    });
    expect(nanOpenRes.ok).toBe(false);
    expect(nanOpenRes.reason).toBe('open_order_on_venue');

    const nanActualRes = reconcileDemo({
      expected: [{ symbol: 'BTCUSDT', qty: 1.0 }],
      actual: [{ symbol: 'BTCUSDT', positionAmt: Number.NaN }],
      openOrderCount: 0,
      stepOf: () => 0.001,
    });
    expect(nanActualRes.ok).toBe(false);
    expect(nanActualRes.reason).toBe('position_mismatch');
    expect(nanActualRes.mismatches).toHaveLength(1);

    const duplicatesRes = reconcileDemo({
      expected: [
        { symbol: 'BTCUSDT', qty: 1.0 },
        { symbol: 'BTCUSDT', qty: 0.5 },
      ],
      actual: [
        { symbol: 'BTCUSDT', positionAmt: 0.7 },
        { symbol: 'BTCUSDT', positionAmt: 0.8 },
      ],
      openOrderCount: 0,
      stepOf: () => 0.001,
    });
    expect(duplicatesRes.ok).toBe(true);
    expect(duplicatesRes.mismatches).toEqual([]);
  });

  it('16. demoGap computes bps gaps, touch slippage, basis, and delay correctly', () => {
    const buyRow = demoRow({
      side: 'buy',
      paperPrice: 100,
      avgPrice: 100.05,
      venueAsk: 100.02,
      paperT: 1_000,
      venueT: 2_200,
      executedQty: 10,
      paperQty: 10,
    });
    const buyGap = demoGap(buyRow);
    expect(buyGap).not.toBeNull();
    if (!buyGap) return;

    expect(buyGap.gapBps).toBeCloseTo(5, 4);
    expect(buyGap.venueSlipBps).toBeCloseTo(2.9994, 4);
    expect(buyGap.basisBps).toBeCloseTo(2, 4);
    expect(buyGap.delayMs).toBe(1_200);

    const sellRow = demoRow({
      side: 'sell',
      paperPrice: 100,
      avgPrice: 99.9,
      venueBid: 99.95,
      paperT: 1_000,
      venueT: 2_000,
      executedQty: 10,
      paperQty: 10,
    });
    const sellGap = demoGap(sellRow);
    expect(sellGap).not.toBeNull();
    if (!sellGap) return;

    expect(sellGap.gapBps).toBeCloseTo(10, 4);
    expect(sellGap.venueSlipBps).toBeCloseTo(5.0025, 4);
    expect(sellGap.basisBps).toBeCloseTo(5, 4);

    const favorableBuyRow = demoRow({
      side: 'buy',
      paperPrice: 100,
      avgPrice: 99.95,
      venueAsk: 99.98,
      executedQty: 10,
      paperQty: 10,
    });
    const favorableGap = demoGap(favorableBuyRow);
    expect(favorableGap).not.toBeNull();
    if (!favorableGap) return;
    expect(favorableGap.gapBps).toBeLessThan(0);
  });

  it('17. demoGap returns null for invalid rows and handles missing touches or timestamps', () => {
    const validRow = demoRow({
      status: 'filled',
      executedQty: 10,
      avgPrice: 100,
      paperPrice: 100,
      paperQty: 10,
    });

    for (const status of ['pending', 'unknown', 'rejected', 'skipped'] as const) {
      expect(demoGap({ ...validRow, status })).toBeNull();
    }

    expect(demoGap({ ...validRow, executedQty: 0 })).toBeNull();
    expect(demoGap({ ...validRow, avgPrice: 0 })).toBeNull();
    expect(demoGap({ ...validRow, avgPrice: null })).toBeNull();

    const noTouchRow = demoRow({
      side: 'buy',
      paperPrice: 100,
      avgPrice: 101,
      venueAsk: null,
      venueBid: null,
      executedQty: 50,
      paperQty: 100,
      venueT: null,
    });
    const noTouchGap = demoGap(noTouchRow);
    expect(noTouchGap).not.toBeNull();
    if (!noTouchGap) return;

    expect(noTouchGap.venueSlipBps).toBeNull();
    expect(noTouchGap.basisBps).toBeNull();
    expect(typeof noTouchGap.gapBps).toBe('number');
    expect(noTouchGap.delayMs).toBeNull();
    expect(noTouchGap.qtyRatio).toBe(0.5);
  });

  it('18. summariseDemo aggregates counts, reasons, and gap statistics over mixed rows', () => {
    // 3 filled rows: gaps +2, +4, +9 (with +9 late)
    // 1 partial row: gap -1
    // 1 rejected: reason 'no_fill'
    // 1 rejected: null reason
    // 2 skipped: 'stale'
    // 1 skipped: 'disabled'
    // 1 pending
    const rows: TraderDemoOrderRecord[] = [
      demoRow({
        status: 'filled',
        paperPrice: 100,
        avgPrice: 100.02,
        executedQty: 10,
        paperQty: 10,
        commission: 0.1,
        late: false,
      }), // gap +2
      demoRow({
        status: 'filled',
        paperPrice: 100,
        avgPrice: 100.04,
        executedQty: 10,
        paperQty: 10,
        commission: 0.2,
        late: false,
      }), // gap +4
      demoRow({
        status: 'filled',
        paperPrice: 100,
        avgPrice: 100.09,
        executedQty: 10,
        paperQty: 10,
        commission: 0.3,
        late: true,
      }), // gap +9 (late)
      demoRow({
        status: 'partial',
        paperPrice: 100,
        avgPrice: 99.99,
        executedQty: 5,
        paperQty: 10,
        commission: 0.05,
        late: false,
      }), // gap -1
      demoRow({
        status: 'rejected',
        reason: 'no_fill',
        executedQty: 0,
        commission: null,
      }),
      demoRow({
        status: 'rejected',
        reason: null,
        executedQty: 0,
        commission: null,
      }),
      demoRow({
        status: 'skipped',
        reason: 'stale',
        executedQty: null,
        commission: null,
      }),
      demoRow({
        status: 'skipped',
        reason: 'stale',
        executedQty: null,
        commission: null,
      }),
      demoRow({
        status: 'skipped',
        reason: 'disabled',
        executedQty: null,
        commission: null,
      }),
      demoRow({
        status: 'pending',
        executedQty: null,
        commission: null,
      }),
    ];

    const summary = summariseDemo(rows);

    expect(summary.rows).toBe(10);
    expect(summary.byStatus).toEqual({
      pending: 1,
      unknown: 0,
      filled: 3,
      partial: 1,
      rejected: 2,
      skipped: 3,
    });
    expect(summary.skipReasons).toEqual({
      stale: 2,
      disabled: 1,
    });
    expect(summary.rejectReasons).toEqual({
      no_fill: 1,
      unknown: 1,
    });
    expect(summary.late).toBe(1);
    expect(summary.compared).toBe(3);
    expect(summary.gapBps).not.toBeNull();
    if (summary.gapBps) {
      expect(summary.gapBps.n).toBe(3);
      expect(summary.gapBps.mean).toBeCloseTo(5 / 3, 5);
      expect(summary.gapBps.median).toBeCloseTo(2, 5);
      expect(summary.gapBps.min).toBeCloseTo(-1, 5);
      expect(summary.gapBps.max).toBeCloseTo(4, 5);
    }
    expect(summary.commission).toBeCloseTo(0.65, 5);
  });

  it('19. summariseDemo handles empty rows list', () => {
    const summary = summariseDemo([]);
    expect(summary.rows).toBe(0);
    expect(summary.byStatus).toEqual({
      pending: 0,
      unknown: 0,
      filled: 0,
      partial: 0,
      rejected: 0,
      skipped: 0,
    });
    expect(summary.skipReasons).toEqual({});
    expect(summary.rejectReasons).toEqual({});
    expect(summary.late).toBe(0);
    expect(summary.compared).toBe(0);
    expect(summary.gapBps).toBeNull();
    expect(summary.venueSlipBps).toBeNull();
    expect(summary.basisBps).toBeNull();
    expect(summary.delayMs).toBeNull();
    expect(summary.commission).toBe(0);
  });

  it('20. utcDayStart truncates timestamp to 00:00 UTC', () => {
    const t = Date.UTC(2026, 10, 16, 13, 5, 7);
    const expected = Date.UTC(2026, 10, 16);
    expect(utcDayStart(t)).toBe(expected);

    const midnight = Date.UTC(2026, 10, 16, 0, 0, 0, 0);
    expect(utcDayStart(midnight)).toBe(midnight);
  });

  // Review 2026-11-16.

  it('21. an exit is never held back by the allowed list: a coin taken off it is still closed', () => {
    const exitOrder = paperOrder({ role: 'exit', side: 'sell', positionId: 'pos-1' });
    const plan = planDemoOrder(
      makeBaseInput({
        order: exitOrder,
        fill: paperFill({ side: 'sell' }),
        entryRow: demoRow(),
        config: config({ allowedSymbols: ['BTCUSDT'] }),
      })
    );
    expect(plan).toEqual({ action: 'send', side: 'sell', qty: 195.3, reduceOnly: true, late: false });
    // The same list still blocks an entry.
    expect(planDemoOrder(makeBaseInput({ config: config({ allowedSymbols: ['BTCUSDT'] }) }))).toEqual({
      action: 'skip',
      reason: 'symbol_not_allowed',
    });
  });

  it('22. a limit that is not a number blocks an entry, each under its own reason', () => {
    const big = { fill: paperFill({ qty: 100_000 }) };
    expect(planDemoOrder(makeBaseInput({ config: config({ maxEntryLagMs: Number.NaN }) }))).toEqual({
      action: 'skip',
      reason: 'stale',
    });
    expect(
      planDemoOrder(makeBaseInput({ config: config({ maxOpenPositions: Number.NaN }), heldSymbols: ['BTCUSDT'] }))
    ).toEqual({ action: 'skip', reason: 'over_position_cap' });
    expect(
      planDemoOrder(makeBaseInput({ config: config({ maxOrdersPerDay: Number.NaN }), sendsToday: 500 }))
    ).toEqual({ action: 'skip', reason: 'over_daily_order_cap' });
    expect(planDemoOrder(makeBaseInput({ ...big, config: config({ maxOrderNotional: Number.NaN }) }))).toEqual({
      action: 'skip',
      reason: 'over_notional_cap',
    });
    for (const bad of [
      { stepSize: Number.NaN },
      { stepSize: 0 },
      { minQty: Number.NaN },
      { minNotional: Number.NaN },
      { minNotional: Number.POSITIVE_INFINITY },
    ]) {
      expect(planDemoOrder(makeBaseInput({ filter: filter(bad) })), JSON.stringify(bad)).toEqual({
        action: 'skip',
        reason: 'no_filter',
      });
    }
  });

  it('23. a negative send count and a paper fill dated in the future block an entry', () => {
    expect(planDemoOrder(makeBaseInput({ sendsToday: -1 }))).toEqual({
      action: 'skip',
      reason: 'over_daily_order_cap',
    });
    const base = makeBaseInput();
    // One minute ahead is tolerated, more is not.
    expect(planDemoOrder(makeBaseInput({ fill: paperFill({ t: base.now + 60_000 }) })).action).toBe('send');
    expect(planDemoOrder(makeBaseInput({ fill: paperFill({ t: base.now + 60_001 }) }))).toEqual({
      action: 'skip',
      reason: 'stale',
    });
    expect(planDemoOrder(makeBaseInput({ fill: paperFill({ t: base.now + 3_600_000 }) }))).toEqual({
      action: 'skip',
      reason: 'stale',
    });
  });

  it('24. the notional limits are inclusive and the minimum quantity is checked on its own', () => {
    // Exactly the minimum notional: 10 at 0.5 is 5.
    expect(
      planDemoOrder(makeBaseInput({ fill: paperFill({ qty: 10, price: 0.5 }), filter: filter({ minNotional: 5 }) }))
    ).toEqual({ action: 'send', side: 'buy', qty: 10, reduceOnly: false, late: false });
    // Exactly the cap: 500 at 0.5 is 250.
    expect(
      planDemoOrder(
        makeBaseInput({ fill: paperFill({ qty: 500, price: 0.5 }), config: config({ maxOrderNotional: 250 }) })
      )
    ).toEqual({ action: 'send', side: 'buy', qty: 500, reduceOnly: false, late: false });
    // Above the minimum notional (0.5 at 20 is 10) but below the minimum quantity.
    expect(
      planDemoOrder(
        makeBaseInput({ fill: paperFill({ qty: 0.5, price: 20 }), filter: filter({ stepSize: 0.1, minQty: 1 }) })
      )
    ).toEqual({ action: 'skip', reason: 'below_min_qty' });
  });

  it('25. a paper order id that is not a lower-case UUID has no client order id and is unsupported', () => {
    for (const bad of ['ab-cd', 'abcd', '11111111-1111-4111-8111-11111111111', '11111111-1111-4111-8111-11111111111G']) {
      expect(() => demoClientOrderId(bad), bad).toThrow(RangeError);
      expect(
        planDemoOrder(makeBaseInput({ order: paperOrder({ orderId: bad }), fill: paperFill({ orderId: bad }) })),
        bad
      ).toEqual({ action: 'skip', reason: 'unsupported_order' });
    }
    expect(() => demoClientOrderId('11111111-1111-4111-8111-11111111111A')).toThrow(RangeError);
  });

  it('26. an exit with a limit that is not a number is still sent, and marked late', () => {
    const exitOrder = paperOrder({ role: 'exit', side: 'sell', positionId: 'pos-1' });
    expect(
      planDemoOrder(
        makeBaseInput({
          order: exitOrder,
          fill: paperFill({ side: 'sell' }),
          entryRow: demoRow(),
          config: config({ maxEntryLagMs: Number.NaN, maxOrdersPerDay: Number.NaN, maxOpenPositions: Number.NaN }),
          sendsToday: Number.NaN,
        })
      )
    ).toEqual({ action: 'send', side: 'sell', qty: 195.3, reduceOnly: true, late: true });
  });
});
