// @vitest-environment node

import { describe, expect, it } from 'vitest';
import { exitCategory, orderKind, PAIR_MIN_N, PAIR_SIGNALS, pairFollower, pairReport } from './pairs';
import type { LiveTradeRecord } from './live/types';
import { DIRECTION_EXIT_PREFIX, directionExits } from './rules-flip';
import type { TraderAuditRecord, TraderOrderRecord, TraderPositionRecord } from './types';

function makeOrder(overrides: Partial<TraderOrderRecord> = {}): TraderOrderRecord {
  return {
    orderId: 'ord-default',
    book: 'control',
    engineVersion: 3,
    ruleId: 'rule-1',
    symbol: 'BTCUSDT',
    side: 'buy',
    type: 'market',
    role: 'entry',
    limitPrice: null,
    qty: 1,
    status: 'filled',
    positionId: 'pos-default',
    signalBarT: 1_700_000_000_000,
    replacesOrderId: null,
    reason: 'test',
    createdAt: 1_000_000,
    expiresAt: null,
    closedAt: 1_000_000,
    closeReason: null,
    ...overrides,
  };
}

function makePosition(overrides: Partial<TraderPositionRecord> = {}): TraderPositionRecord {
  return {
    positionId: 'pos-default',
    book: 'control',
    engineVersion: 3,
    ruleId: 'rule-1',
    symbol: 'BTCUSDT',
    side: 'long',
    qty: 1,
    entryPrice: 100,
    entryT: 1_000_000,
    leverage: 1,
    liquidationPrice: null,
    exitPlan: { timeStopAt: null, stopPrice: null },
    status: 'closed',
    exitPrice: 102,
    exitT: 2_000_000,
    exitReason: 'time stop reached',
    fees: 0.1,
    funding: 0.02,
    realisedPnl: 1.88,
    ...overrides,
  };
}

function makeAudit(overrides: Partial<TraderAuditRecord> = {}): TraderAuditRecord {
  return {
    t: 1_000_000,
    kind: 'evaluate',
    caller: 'engine',
    engineVersion: 3,
    book: 'p1a',
    symbol: null,
    detail: {},
    ...overrides,
  };
}

describe('engine version 3 task 53 pairs report', () => {
  it('1. orderKind and exitCategory: every case listed above, null included.', () => {
    // orderKind cases
    expect(orderKind({ type: 'limit', replacesOrderId: null })).toBe('maker');
    expect(orderKind({ type: 'limit', replacesOrderId: 'ord-prev' })).toBe('maker');
    expect(orderKind({ type: 'market', replacesOrderId: 'ord-prev' })).toBe('fallback');
    expect(orderKind({ type: 'market', replacesOrderId: null })).toBe('market');

    // exitCategory cases
    expect(exitCategory('time stop reached')).toBe('time_stop');
    expect(exitCategory('protective stop')).toBe('stop');
    expect(exitCategory('trailing stop')).toBe('trail');
    expect(exitCategory('reading fell back')).toBe('information');
    expect(exitCategory('reading fell back to baseline')).toBe('information');
    expect(exitCategory('reading crossed zero')).toBe('information');
    expect(exitCategory('reading crossed zero downwards')).toBe('information');
    // The direction exit of a flip rule (engine version 6) is an information exit, in the engine's own words.
    expect(DIRECTION_EXIT_PREFIX).toBe('direction turned');
    expect(exitCategory('direction turned: SuperTrend down')).toBe('information');
    expect(exitCategory('direction turned: SuperTrend up')).toBe('information');
    for (const side of ['long', 'short'] as const) {
      const turned = directionExits({
        readings: [{ symbol: 'BTCUSDT', direction: side === 'long' ? -1 : 1 }],
        open: [{ positionId: 'p', symbol: 'BTCUSDT', side, exitPending: false }],
      });
      expect(exitCategory(turned.exits[0].reason)).toBe('information');
    }
    expect(exitCategory('the direction turned')).toBe('other');
    expect(PAIR_SIGNALS).toEqual({
      t80: { staticBook: 't80', dynamicBook: 't80d' },
      pc90: { staticBook: 'pc90', dynamicBook: 'pc90d' },
      mt90: { staticBook: 'mt90', dynamicBook: 'mt90d' },
      stf: { staticBook: 'stf', dynamicBook: 'stfd' },
      t80t: { staticBook: 't80d', dynamicBook: 't80t' },
      t80e: { staticBook: 't80d', dynamicBook: 't80e' },
      t80x: { staticBook: 't80d', dynamicBook: 't80x' },
      pc90p: { staticBook: 'pc90d', dynamicBook: 'pc90p' },
      t80ep: { staticBook: 't80e', dynamicBook: 't80ep' },
    });
    expect(exitCategory('liquidated')).toBe('liquidation');
    expect(exitCategory('operator flatten')).toBe('flatten');
    expect(exitCategory('take profit')).toBe('target');
    expect(exitCategory(null)).toBe('other');
    expect(exitCategory('manual take profit')).toBe('other');
    expect(exitCategory('')).toBe('other');
  });

  it('2. One signal both twins entered and closed: pairs 1, closedPairs 1, entries 1 and 1, means null, meansWithheld \'fewer than 100 closed pairs\', and no field of the report (walk it recursively) holds a number other than the counts listed in the interface.', () => {
    const signalBarT = 1_700_000_000_000;
    const symbol = 'BTCUSDT';

    const ordStatic = makeOrder({
      orderId: 'ord-s-1',
      book: 'control',
      role: 'entry',
      status: 'filled',
      positionId: 'pos-s-1',
      signalBarT,
      symbol,
      createdAt: 1000,
    });
    const ordDynamic = makeOrder({
      orderId: 'ord-d-1',
      book: 'p1a',
      role: 'entry',
      status: 'filled',
      positionId: 'pos-d-1',
      signalBarT,
      symbol,
      createdAt: 1000,
    });

    const posStatic = makePosition({
      positionId: 'pos-s-1',
      book: 'control',
      symbol,
      status: 'closed',
      realisedPnl: 10,
      exitPrice: 102,
      exitT: 2000,
      entryPrice: 100,
      entryT: 1000,
      fees: 0.1,
      funding: 0.01,
      exitReason: 'time stop reached',
    });
    const posDynamic = makePosition({
      positionId: 'pos-d-1',
      book: 'p1a',
      symbol,
      status: 'closed',
      realisedPnl: 12,
      exitPrice: 103,
      exitT: 2000,
      entryPrice: 100,
      entryT: 1000,
      fees: 0.1,
      funding: 0.01,
      exitReason: 'time stop reached',
    });

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders: [ordStatic, ordDynamic],
      positions: [posStatic, posDynamic],
      audit: [],
    });

    expect(report.pairs).toBe(1);
    expect(report.closedPairs).toBe(1);
    expect(report.entries).toEqual({ static: 1, dynamic: 1 });
    expect(report.means).toBeNull();
    expect(report.meansWithheld).toBe('fewer than 100 closed pairs');

    // Walk report recursively and assert all numbers are non-negative integer counts
    function collectNumbers(obj: unknown): number[] {
      if (typeof obj === 'number') {
        return [obj];
      }
      if (typeof obj !== 'object' || obj === null) {
        return [];
      }
      const nums: number[] = [];
      for (const val of Object.values(obj)) {
        nums.push(...collectNumbers(val));
      }
      return nums;
    }

    const numbers = collectNumbers(report);
    expect(numbers.length).toBeGreaterThan(0);
    for (const num of numbers) {
      expect(Number.isInteger(num)).toBe(true);
      expect(num).toBeGreaterThanOrEqual(0);
      // Ensure realised PnL (10, 12) or exit prices (102, 103) do not leak into the report
      expect(num).not.toBe(10);
      expect(num).not.toBe(12);
      expect(num).not.toBe(102);
      expect(num).not.toBe(103);
    }
  });

  it('3. A pair whose dynamic position is still open counts in pairs, not in closedPairs.', () => {
    const signalBarT = 1_700_000_000_000;
    const symbol = 'BTCUSDT';

    const ordStatic = makeOrder({
      orderId: 'ord-s-3',
      book: 'control',
      role: 'entry',
      status: 'filled',
      positionId: 'pos-s-3',
      signalBarT,
      symbol,
    });
    const ordDynamic = makeOrder({
      orderId: 'ord-d-3',
      book: 'p1a',
      role: 'entry',
      status: 'filled',
      positionId: 'pos-d-3',
      signalBarT,
      symbol,
    });

    const posStatic = makePosition({
      positionId: 'pos-s-3',
      book: 'control',
      symbol,
      status: 'closed',
      realisedPnl: 10,
      exitPrice: 102,
      exitT: 2000,
    });
    const posDynamic = makePosition({
      positionId: 'pos-d-3',
      book: 'p1a',
      symbol,
      status: 'open',
      realisedPnl: null,
      exitPrice: null,
      exitT: null,
    });

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders: [ordStatic, ordDynamic],
      positions: [posStatic, posDynamic],
      audit: [],
    });

    expect(report.pairs).toBe(1);
    expect(report.closedPairs).toBe(0);
  });

  it('4. Unpaired by reason, one each: the dynamic twin skipped position_open in its evaluate row (onlyStatic.position_open 1), the dynamic twin\'s entry lost with cause kill (onlyStatic[\'entry_lost:kill\'] 1), a risk block gross_exposure_cap (onlyStatic[\'risk_block:gross_exposure_cap\']), a rejected entry order with closeReason no_fresh_quote (onlyStatic[\'rejected:no_fresh_quote\']), and a static-only entry with no trace in the dynamic book (onlyStatic.unknown). A dynamic-only entry whose static evaluate row skipped no_stop_unit counts in onlyDynamic.no_stop_unit. The evaluate row wins over an entry_lost row for the same key.', () => {
    const orders: TraderOrderRecord[] = [
      // 1. Static entered BTCUSDT at 1000
      makeOrder({ orderId: 's-1', book: 'control', signalBarT: 1000, symbol: 'BTCUSDT', positionId: 'pos-s-1' }),
      // 2. Static entered ETHUSDT at 2000
      makeOrder({ orderId: 's-2', book: 'control', signalBarT: 2000, symbol: 'ETHUSDT', positionId: 'pos-s-2' }),
      // 3. Static entered SOLUSDT at 3000
      makeOrder({ orderId: 's-3', book: 'control', signalBarT: 3000, symbol: 'SOLUSDT', positionId: 'pos-s-3' }),
      // 4. Static entered DOGEUSDT at 4000; dynamic rejected order
      makeOrder({ orderId: 's-4', book: 'control', signalBarT: 4000, symbol: 'DOGEUSDT', positionId: 'pos-s-4' }),
      makeOrder({
        orderId: 'd-4-rej',
        book: 'p1a',
        role: 'entry',
        status: 'rejected',
        signalBarT: 4000,
        symbol: 'DOGEUSDT',
        closeReason: 'no_fresh_quote',
      }),
      // 5. Static entered AVAXUSDT at 5000; no dynamic trace
      makeOrder({ orderId: 's-5', book: 'control', signalBarT: 5000, symbol: 'AVAXUSDT', positionId: 'pos-s-5' }),
      // 6. Dynamic entered LINKUSDT at 6000
      makeOrder({ orderId: 'd-6', book: 'p1a', signalBarT: 6000, symbol: 'LINKUSDT', positionId: 'pos-d-6' }),
      // 7. Static entered BNBUSDT at 7000; dynamic has evaluate AND entry_lost
      makeOrder({ orderId: 's-7', book: 'control', signalBarT: 7000, symbol: 'BNBUSDT', positionId: 'pos-s-7' }),
    ];

    const audit: TraderAuditRecord[] = [
      // 1. Dynamic evaluate skips BTCUSDT with position_open
      makeAudit({
        kind: 'evaluate',
        book: 'p1a',
        detail: { barT: 1000, skips: [{ symbol: 'BTCUSDT', reason: 'position_open' }] },
      }),
      // 2. Dynamic entry_lost on ETHUSDT with cause kill
      makeAudit({
        kind: 'entry_lost',
        book: 'p1a',
        symbol: 'ETHUSDT',
        detail: { signalBarT: 2000, cause: 'kill' },
      }),
      // 3. Dynamic risk_block on SOLUSDT with reason gross_exposure_cap
      makeAudit({
        kind: 'risk_block',
        book: 'p1a',
        symbol: 'SOLUSDT',
        detail: { signalBarT: 3000, reason: 'gross_exposure_cap' },
      }),
      // 6. Static evaluate skips LINKUSDT with no_stop_unit
      makeAudit({
        kind: 'evaluate',
        book: 'control',
        detail: { barT: 6000, skips: [{ symbol: 'LINKUSDT', reason: 'no_stop_unit' }] },
      }),
      // 7. Dynamic evaluate skips BNBUSDT with position_open, AND entry_lost with cause kill
      makeAudit({
        kind: 'evaluate',
        book: 'p1a',
        detail: { barT: 7000, skips: [{ symbol: 'BNBUSDT', reason: 'position_open' }] },
      }),
      makeAudit({
        kind: 'entry_lost',
        book: 'p1a',
        symbol: 'BNBUSDT',
        detail: { signalBarT: 7000, cause: 'kill' },
      }),
    ];

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders,
      positions: [],
      audit,
    });

    expect(report.unpaired.onlyStatic['position_open']).toBe(2); // Key 1 and Key 7
    expect(report.unpaired.onlyStatic['entry_lost:kill']).toBe(1); // Key 2 only, evaluate won on Key 7
    expect(report.unpaired.onlyStatic['risk_block:gross_exposure_cap']).toBe(1);
    expect(report.unpaired.onlyStatic['rejected:no_fresh_quote']).toBe(1);
    expect(report.unpaired.onlyStatic['unknown']).toBe(1);
    expect(report.unpaired.onlyDynamic['no_stop_unit']).toBe(1);
  });

  it('5. Dynamic entry kinds and exit kinds: a limit entry (maker), a market entry with replacesOrderId (fallback), a plain market entry (market); exits counted the same way; exit categories for one position of each category.', () => {
    const orders: TraderOrderRecord[] = [
      // Dynamic entries: maker, fallback, market
      makeOrder({ orderId: 'd-e-maker', book: 'p1a', role: 'entry', type: 'limit', replacesOrderId: null, positionId: 'pos-d-1', signalBarT: 1000, symbol: 'COIN1' }),
      makeOrder({ orderId: 'd-e-fallback', book: 'p1a', role: 'entry', type: 'market', replacesOrderId: 'old-e-1', positionId: 'pos-d-2', signalBarT: 2000, symbol: 'COIN2' }),
      makeOrder({ orderId: 'd-e-market', book: 'p1a', role: 'entry', type: 'market', replacesOrderId: null, positionId: 'pos-d-3', signalBarT: 3000, symbol: 'COIN3' }),

      // Dynamic exits: maker, fallback, market
      makeOrder({ orderId: 'd-x-maker', book: 'p1a', role: 'exit', status: 'filled', type: 'limit', replacesOrderId: null, positionId: 'pos-d-1' }),
      makeOrder({ orderId: 'd-x-fallback', book: 'p1a', role: 'exit', status: 'filled', type: 'market', replacesOrderId: 'old-x-1', positionId: 'pos-d-2' }),
      makeOrder({ orderId: 'd-x-market', book: 'p1a', role: 'exit', status: 'filled', type: 'market', replacesOrderId: null, positionId: 'pos-d-3' }),
    ];

    const positions: TraderPositionRecord[] = [
      // Dynamic closed positions with the 3 exit orders
      makePosition({ positionId: 'pos-d-1', book: 'p1a', status: 'closed', exitReason: 'time stop reached' }),
      makePosition({ positionId: 'pos-d-2', book: 'p1a', status: 'closed', exitReason: 'protective stop' }),
      makePosition({ positionId: 'pos-d-3', book: 'p1a', status: 'closed', exitReason: 'reading fell back' }),
      // Additional positions to test all 6 exit categories
      makePosition({ positionId: 'pos-d-4', book: 'p1a', status: 'closed', exitReason: 'liquidated' }),
      makePosition({ positionId: 'pos-d-5', book: 'p1a', status: 'closed', exitReason: 'operator flatten' }),
      makePosition({ positionId: 'pos-d-6', book: 'p1a', status: 'closed', exitReason: 'manual override' }),
      makePosition({ positionId: 'pos-d-7', book: 'p1a', status: 'closed', exitReason: 'take profit' }),
    ];

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders,
      positions,
      audit: [],
    });

    expect(report.dynamicEntryKinds).toEqual({
      maker: 1,
      fallback: 1,
      market: 1,
    });

    expect(report.dynamicExitKinds).toEqual({
      maker: 1,
      fallback: 1,
      forced: 0,
      market: 1,
    });

    expect(report.exits.dynamic).toEqual({
      time_stop: 1,
      stop: 1,
      trail: 0,
      information: 1,
      liquidation: 1,
      flatten: 1,
      target: 1,
      other: 1,
    });
  });

  it('6. Two filled entries of one book with one key: the earlier one is used, the pair count is 1.', () => {
    const signalBarT = 1_700_000_000_000;
    const symbol = 'BTCUSDT';

    const ordStaticEarly = makeOrder({
      orderId: 's-early',
      book: 'control',
      signalBarT,
      symbol,
      createdAt: 1000,
      positionId: 'pos-s-early',
    });
    const ordStaticLate = makeOrder({
      orderId: 's-late',
      book: 'control',
      signalBarT,
      symbol,
      createdAt: 2000,
      positionId: 'pos-s-late',
    });
    const ordDynamic = makeOrder({
      orderId: 'd-1',
      book: 'p1a',
      signalBarT,
      symbol,
      createdAt: 1500,
      positionId: 'pos-d-1',
    });

    // pos-s-early is closed, pos-s-late is open
    const posSEarly = makePosition({ positionId: 'pos-s-early', book: 'control', status: 'closed', realisedPnl: 5, exitPrice: 101, exitT: 2000 });
    const posSLate = makePosition({ positionId: 'pos-s-late', book: 'control', status: 'open', realisedPnl: null, exitPrice: null, exitT: null });
    const posD = makePosition({ positionId: 'pos-d-1', book: 'p1a', status: 'closed', realisedPnl: 6, exitPrice: 101, exitT: 2000 });

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders: [ordStaticLate, ordStaticEarly, ordDynamic],
      positions: [posSEarly, posSLate, posD],
      audit: [],
    });

    expect(report.pairs).toBe(1);
    expect(report.closedPairs).toBe(1);
    expect(report.entries.static).toBe(1);
  });

  it('7. Exactly 99 closed pairs: means null. Exactly 100 closed pairs: means present.', () => {
    function generatePairs(n: number) {
      const orders: TraderOrderRecord[] = [];
      const positions: TraderPositionRecord[] = [];
      for (let i = 0; i < n; i++) {
        const signalBarT = 1_000_000 + i * 1000;
        const symbol = `COIN${i}`;
        orders.push(
          makeOrder({ orderId: `s-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-${i}`, createdAt: 1000 }),
          makeOrder({ orderId: `d-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-${i}`, createdAt: 1000 })
        );
        positions.push(
          makePosition({ positionId: `pos-s-${i}`, book: 'control', symbol, status: 'closed', realisedPnl: 1, exitPrice: 101, exitT: 2000 }),
          makePosition({ positionId: `pos-d-${i}`, book: 'p1a', symbol, status: 'closed', realisedPnl: 1.1, exitPrice: 101, exitT: 2000 })
        );
      }
      return { orders, positions };
    }

    const data99 = generatePairs(PAIR_MIN_N - 1);
    const report99 = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders: data99.orders,
      positions: data99.positions,
      audit: [],
    });
    expect(report99.closedPairs).toBe(99);
    expect(report99.means).toBeNull();
    expect(report99.meansWithheld).toBe('fewer than 100 closed pairs');

    const data100 = generatePairs(PAIR_MIN_N);
    const report100 = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders: data100.orders,
      positions: data100.positions,
      audit: [],
    });
    expect(report100.closedPairs).toBe(100);
    expect(report100.means).not.toBeNull();
    expect(report100.meansWithheld).toBeNull();
  });

  it('8. Means on 100 identical long pairs: static entry 100, exit 102, qty 1, fees 0.1, funding 0.02, pnl 1.88; dynamic entry 99.9, exit 102.2, qty 1, fees 0.06, funding 0.01, pnl 2.23, holds 16 h and 20 h. Work out by hand: diff = 2.23 / 99.9 - 1.88 / 100, entryPrice = (100 - 99.9) / 100 = 0.001, exitPrice = (102.2 - 102) / 100 = 0.002, costs = -(0.07 / 99.9 - 0.12 / 100), residual = diff minus their sum, holdHours 4. Assert each with toBeCloseTo(value, 12).', () => {
    const orders: TraderOrderRecord[] = [];
    const positions: TraderPositionRecord[] = [];

    const holdStaticMs = 16 * 3_600_000;
    const holdDynamicMs = 20 * 3_600_000;

    for (let i = 0; i < 100; i++) {
      const signalBarT = 1_000_000 + i * 1000;
      const symbol = `COIN${i}`;
      orders.push(
        makeOrder({ orderId: `s-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-${i}`, createdAt: 1000 }),
        makeOrder({ orderId: `d-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-${i}`, createdAt: 1000, type: 'limit' })
      );
      positions.push(
        makePosition({
          positionId: `pos-s-${i}`,
          book: 'control',
          symbol,
          side: 'long',
          qty: 1,
          entryPrice: 100,
          entryT: 1_000_000,
          exitPrice: 102,
          exitT: 1_000_000 + holdStaticMs,
          fees: 0.1,
          funding: 0.02,
          realisedPnl: 1.88,
          status: 'closed',
        }),
        makePosition({
          positionId: `pos-d-${i}`,
          book: 'p1a',
          symbol,
          side: 'long',
          qty: 1,
          entryPrice: 99.9,
          entryT: 1_000_000,
          exitPrice: 102.2,
          exitT: 1_000_000 + holdDynamicMs,
          fees: 0.06,
          funding: 0.01,
          realisedPnl: 2.23,
          status: 'closed',
        })
      );
    }

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders,
      positions,
      audit: [],
    });

    expect(report.means).not.toBeNull();
    const means = report.means!;

    const diffExpected = 2.23 / 99.9 - 1.88 / 100;
    const entryPriceExpected = (100 - 99.9) / 100; // 0.001
    const exitPriceExpected = (102.2 - 102) / 100; // 0.002
    const costsExpected = -(0.07 / 99.9 - 0.12 / 100);
    const residualExpected = diffExpected - (entryPriceExpected + exitPriceExpected + costsExpected);
    const holdHoursExpected = 4;

    expect(means.diff).toBeCloseTo(diffExpected, 12);
    expect(means.entryPrice).toBeCloseTo(entryPriceExpected, 12);
    expect(means.exitPrice).toBeCloseTo(exitPriceExpected, 12);
    expect(means.costs).toBeCloseTo(costsExpected, 12);
    expect(means.residual).toBeCloseTo(residualExpected, 12);
    expect(means.holdHours).toBeCloseTo(holdHoursExpected, 12);
    // Identical pairs have identical diffs: their sd is 0.
    expect(means.diffSd).toBeCloseTo(0, 12);
  });

  it('8b. diffSd is the sample sd of the per-pair diffs: 100 pairs whose diffs are 0.001, 0.002, ..., 0.1 give sd 0.001 * sd(1..100).', () => {
    const orders: TraderOrderRecord[] = [];
    const positions: TraderPositionRecord[] = [];
    // diff = pnlDynamic / notionalDynamic - pnlStatic / notionalStatic = (1 + i * 0.1) / 100 - 1 / 100 = i * 0.001
    for (let i = 1; i <= 100; i++) {
      const signalBarT = 1_000_000 + i * 1000;
      const symbol = `COIN${i}`;
      orders.push(
        makeOrder({ orderId: `s-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-${i}` }),
        makeOrder({ orderId: `d-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-${i}` })
      );
      const closed = { status: 'closed' as const, side: 'long' as const, qty: 1, entryPrice: 100, entryT: 1_000_000, exitPrice: 101, exitT: 2_000_000, fees: 0, funding: 0 };
      positions.push(
        makePosition({ positionId: `pos-s-${i}`, book: 'control', symbol, ...closed, realisedPnl: 1 }),
        makePosition({ positionId: `pos-d-${i}`, book: 'p1a', symbol, ...closed, realisedPnl: 1 + i * 0.1 })
      );
    }
    const report = pairReport({ staticBook: 'control', dynamicBook: 'p1a', orders, positions, audit: [] });
    expect(report.means).not.toBeNull();
    expect(report.means!.diff).toBeCloseTo(0.0505, 12);
    expect(report.means!.diffSd).toBeCloseTo(0.001 * Math.sqrt((100 * 101) / 12), 12);
  });

  it('8c. diffSd is null when the means are over a single pair: 99 mismatched-side pairs plus 1 matching.', () => {
    const orders: TraderOrderRecord[] = [];
    const positions: TraderPositionRecord[] = [];
    for (let i = 1; i <= 100; i++) {
      const signalBarT = 3_000_000 + i * 1000;
      const symbol = `COIN${i}`;
      orders.push(
        makeOrder({ orderId: `s-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-${i}` }),
        makeOrder({ orderId: `d-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-${i}` })
      );
      const closed = { status: 'closed' as const, qty: 1, entryPrice: 100, entryT: 1_000_000, exitPrice: 101, exitT: 2_000_000, fees: 0, funding: 0, realisedPnl: 1 };
      positions.push(
        makePosition({ positionId: `pos-s-${i}`, book: 'control', symbol, side: 'long', ...closed }),
        // Only the first pair matches sides; the rest count in closedPairs but not in the means.
        makePosition({ positionId: `pos-d-${i}`, book: 'p1a', symbol, side: i === 1 ? 'long' : 'short', ...closed })
      );
    }
    const report = pairReport({ staticBook: 'control', dynamicBook: 'p1a', orders, positions, audit: [] });
    expect(report.closedPairs).toBe(100);
    expect(report.means!.n).toBe(1);
    expect(report.means!.diffSd).toBeNull();
  });

  it('9. Means on 100 short pairs mirrored (static entry 100 exit 98, dynamic entry 100.1 exit 97.8): entryPrice = -(100 - 100.1) / 100 = 0.001, exitPrice = -(97.8 - 98) / 100 = 0.002.', () => {
    const orders: TraderOrderRecord[] = [];
    const positions: TraderPositionRecord[] = [];

    for (let i = 0; i < 100; i++) {
      const signalBarT = 1_000_000 + i * 1000;
      const symbol = `COIN${i}`;
      orders.push(
        makeOrder({ orderId: `s-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-${i}`, createdAt: 1000 }),
        makeOrder({ orderId: `d-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-${i}`, createdAt: 1000 })
      );
      positions.push(
        makePosition({
          positionId: `pos-s-${i}`,
          book: 'control',
          symbol,
          side: 'short',
          qty: 1,
          entryPrice: 100,
          entryT: 1_000_000,
          exitPrice: 98,
          exitT: 2_000_000,
          fees: 0.1,
          funding: 0.02,
          realisedPnl: 1.88,
          status: 'closed',
        }),
        makePosition({
          positionId: `pos-d-${i}`,
          book: 'p1a',
          symbol,
          side: 'short',
          qty: 1,
          entryPrice: 100.1,
          entryT: 1_000_000,
          exitPrice: 97.8,
          exitT: 2_000_000,
          fees: 0.06,
          funding: 0.01,
          realisedPnl: 2.23,
          status: 'closed',
        })
      );
    }

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders,
      positions,
      audit: [],
    });

    expect(report.means).not.toBeNull();
    const means = report.means!;

    const entryPriceExpected = -(100 - 100.1) / 100; // 0.001
    const exitPriceExpected = -(97.8 - 98) / 100; // 0.002

    expect(means.entryPrice).toBeCloseTo(entryPriceExpected, 12);
    expect(means.exitPrice).toBeCloseTo(exitPriceExpected, 12);
  });

  it('10. byDynamicEntry: 60 maker pairs with diff a and 40 fallback pairs with diff b give { maker: { n: 60, diff: a }, fallback: { n: 40, diff: b } }, no market key, and the overall diff is (60a + 40b) / 100.', () => {
    const a = 0.05;
    const b = 0.01;

    const orders: TraderOrderRecord[] = [];
    const positions: TraderPositionRecord[] = [];

    // Static has Ns = 100, pnl = 2 -> pnl / Ns = 0.02
    // Maker: Nd = 100, pnl = 7 -> pnl / Nd = 0.07 -> diff = 0.07 - 0.02 = 0.05 (a)
    // Fallback: Nd = 100, pnl = 3 -> pnl / Nd = 0.03 -> diff = 0.03 - 0.02 = 0.01 (b)

    for (let i = 0; i < 60; i++) {
      const signalBarT = 1_000_000 + i * 1000;
      const symbol = `MAKER${i}`;
      orders.push(
        makeOrder({ orderId: `s-m-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-m-${i}` }),
        makeOrder({ orderId: `d-m-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-m-${i}`, type: 'limit', replacesOrderId: null })
      );
      positions.push(
        makePosition({ positionId: `pos-s-m-${i}`, book: 'control', symbol, qty: 1, entryPrice: 100, realisedPnl: 2, status: 'closed' }),
        makePosition({ positionId: `pos-d-m-${i}`, book: 'p1a', symbol, qty: 1, entryPrice: 100, realisedPnl: 7, status: 'closed' })
      );
    }

    for (let i = 0; i < 40; i++) {
      const signalBarT = 2_000_000 + i * 1000;
      const symbol = `FALLBACK${i}`;
      orders.push(
        makeOrder({ orderId: `s-f-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-f-${i}` }),
        makeOrder({ orderId: `d-f-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-f-${i}`, type: 'market', replacesOrderId: `old-${i}` })
      );
      positions.push(
        makePosition({ positionId: `pos-s-f-${i}`, book: 'control', symbol, qty: 1, entryPrice: 100, realisedPnl: 2, status: 'closed' }),
        makePosition({ positionId: `pos-d-f-${i}`, book: 'p1a', symbol, qty: 1, entryPrice: 100, realisedPnl: 3, status: 'closed' })
      );
    }

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders,
      positions,
      audit: [],
    });

    expect(report.means).not.toBeNull();
    const means = report.means!;

    expect(means.byDynamicEntry.maker).toBeDefined();
    expect(means.byDynamicEntry.maker!.n).toBe(60);
    expect(means.byDynamicEntry.maker!.diff).toBeCloseTo(a, 12);

    expect(means.byDynamicEntry.fallback).toBeDefined();
    expect(means.byDynamicEntry.fallback!.n).toBe(40);
    expect(means.byDynamicEntry.fallback!.diff).toBeCloseTo(b, 12);

    expect(means.byDynamicEntry.market).toBeUndefined();

    const expectedOverallDiff = (60 * a + 40 * b) / 100;
    expect(means.diff).toBeCloseTo(expectedOverallDiff, 12);
  });

  it('11. A pair whose sides differ is counted in closedPairs but left out of every mean (100 good pairs plus 1 mismatched: the means equal those of the 100).', () => {
    const orders: TraderOrderRecord[] = [];
    const positions: TraderPositionRecord[] = [];

    const holdStaticMs = 16 * 3_600_000;
    const holdDynamicMs = 20 * 3_600_000;

    for (let i = 0; i < 100; i++) {
      const signalBarT = 1_000_000 + i * 1000;
      const symbol = `COIN${i}`;
      orders.push(
        makeOrder({ orderId: `s-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-${i}`, createdAt: 1000 }),
        makeOrder({ orderId: `d-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-${i}`, createdAt: 1000, type: 'limit' })
      );
      positions.push(
        makePosition({
          positionId: `pos-s-${i}`,
          book: 'control',
          symbol,
          side: 'long',
          qty: 1,
          entryPrice: 100,
          entryT: 1_000_000,
          exitPrice: 102,
          exitT: 1_000_000 + holdStaticMs,
          fees: 0.1,
          funding: 0.02,
          realisedPnl: 1.88,
          status: 'closed',
        }),
        makePosition({
          positionId: `pos-d-${i}`,
          book: 'p1a',
          symbol,
          side: 'long',
          qty: 1,
          entryPrice: 99.9,
          entryT: 1_000_000,
          exitPrice: 102.2,
          exitT: 1_000_000 + holdDynamicMs,
          fees: 0.06,
          funding: 0.01,
          realisedPnl: 2.23,
          status: 'closed',
        })
      );
    }

    // Add 1 mismatched pair: static is long, dynamic is short
    const signalBarTMismatch = 9_999_999;
    const symbolMismatch = 'MISMATCH';
    orders.push(
      makeOrder({ orderId: 's-mismatch', book: 'control', signalBarT: signalBarTMismatch, symbol: symbolMismatch, positionId: 'pos-s-mismatch' }),
      makeOrder({ orderId: 'd-mismatch', book: 'p1a', signalBarT: signalBarTMismatch, symbol: symbolMismatch, positionId: 'pos-d-mismatch' })
    );
    positions.push(
      makePosition({
        positionId: 'pos-s-mismatch',
        book: 'control',
        symbol: symbolMismatch,
        side: 'long',
        status: 'closed',
        realisedPnl: 50,
        exitPrice: 200,
        exitT: 3_000_000,
      }),
      makePosition({
        positionId: 'pos-d-mismatch',
        book: 'p1a',
        symbol: symbolMismatch,
        side: 'short',
        status: 'closed',
        realisedPnl: -50,
        exitPrice: 50,
        exitT: 3_000_000,
      })
    );

    const report = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders,
      positions,
      audit: [],
    });

    expect(report.closedPairs).toBe(101);
    expect(report.means).not.toBeNull();
    const means = report.means!;

    const diffExpected = 2.23 / 99.9 - 1.88 / 100;
    const entryPriceExpected = (100 - 99.9) / 100;
    const exitPriceExpected = (102.2 - 102) / 100;
    const costsExpected = -(0.07 / 99.9 - 0.12 / 100);
    const residualExpected = diffExpected - (entryPriceExpected + exitPriceExpected + costsExpected);
    const holdHoursExpected = 4;

    expect(means.diff).toBeCloseTo(diffExpected, 12);
    expect(means.entryPrice).toBeCloseTo(entryPriceExpected, 12);
    expect(means.exitPrice).toBeCloseTo(exitPriceExpected, 12);
    expect(means.costs).toBeCloseTo(costsExpected, 12);
    expect(means.residual).toBeCloseTo(residualExpected, 12);
    expect(means.holdHours).toBeCloseTo(holdHoursExpected, 12);
    expect(means.byDynamicEntry.maker!.n).toBe(100);
  });

  it('12. Orders, positions and audit rows of a third book are ignored.', () => {
    const signalBarT = 1_700_000_000_000;
    const symbol = 'BTCUSDT';

    const ordStatic = makeOrder({ orderId: 'ord-s', book: 'control', signalBarT, symbol, positionId: 'pos-s' });
    const ordDynamic = makeOrder({ orderId: 'ord-d', book: 'p1a', signalBarT, symbol, positionId: 'pos-d' });
    const posStatic = makePosition({ positionId: 'pos-s', book: 'control', symbol, status: 'closed' });
    const posDynamic = makePosition({ positionId: 'pos-d', book: 'p1a', symbol, status: 'closed' });

    const baseReport = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders: [ordStatic, ordDynamic],
      positions: [posStatic, posDynamic],
      audit: [],
    });

    // Third book items
    const ordThird = makeOrder({ orderId: 'ord-third', book: 'manual', signalBarT, symbol, positionId: 'pos-third' });
    const posThird = makePosition({ positionId: 'pos-third', book: 'manual', symbol, status: 'closed' });
    const auditThird = makeAudit({ book: 'manual', detail: { barT: signalBarT, skips: [{ symbol, reason: 'inside_threshold' }] } });

    const reportWithThird = pairReport({
      staticBook: 'control',
      dynamicBook: 'p1a',
      orders: [ordStatic, ordDynamic, ordThird],
      positions: [posStatic, posDynamic, posThird],
      audit: [auditThird],
    });

    expect(reportWithThird).toEqual(baseReport);
  });

  it('13. 100 closed pairs that all differ in side give no mean at all, never a fabricated zero', () => {
    const orders: TraderOrderRecord[] = [];
    const positions: TraderPositionRecord[] = [];
    for (let i = 0; i < 100; i++) {
      const signalBarT = 2_000_000 + i * 1000;
      const symbol = `COIN${i}`;
      orders.push(
        makeOrder({ orderId: `s-${i}`, book: 'control', signalBarT, symbol, positionId: `pos-s-${i}`, createdAt: 1000 }),
        makeOrder({ orderId: `d-${i}`, book: 'p1a', signalBarT, symbol, positionId: `pos-d-${i}`, createdAt: 1000 })
      );
      const closed = { qty: 1, entryPrice: 100, entryT: 1_000_000, exitPrice: 101, exitT: 2_000_000, fees: 0.1, funding: 0, realisedPnl: 0.9, status: 'closed' as const };
      positions.push(
        makePosition({ positionId: `pos-s-${i}`, book: 'control', symbol, side: 'long', ...closed }),
        makePosition({ positionId: `pos-d-${i}`, book: 'p1a', symbol, side: 'short', ...closed })
      );
    }
    const report = pairReport({ staticBook: 'control', dynamicBook: 'p1a', orders, positions, audit: [] });
    expect(report.closedPairs).toBe(100);
    expect(report.means).toBeNull();
    expect(report.meansWithheld).toBe('no closed pair with matching sides');
  });

  it('14. A market close after a cancelled limit is forced, not a fallback; a re-entry lost to a restart reads reentry_planned; the means carry their n; one coin on two bars is two keys', () => {
    // The dynamic exits: one fallback (the limit expired), one forced (the limit was cancelled for a stop).
    const orders: TraderOrderRecord[] = [
      makeOrder({ orderId: 'd-1', book: 'p1a', signalBarT: 1000, symbol: 'BTCUSDT', positionId: 'pd-1', type: 'limit' }),
      makeOrder({ orderId: 'd-2', book: 'p1a', signalBarT: 2000, symbol: 'BTCUSDT', positionId: 'pd-2', type: 'limit' }),
      makeOrder({ orderId: 'x-lim-1', book: 'p1a', role: 'exit', type: 'limit', status: 'expired', positionId: 'pd-1', signalBarT: null }),
      makeOrder({ orderId: 'x-mkt-1', book: 'p1a', role: 'exit', status: 'filled', positionId: 'pd-1', signalBarT: null, replacesOrderId: 'x-lim-1' }),
      makeOrder({ orderId: 'x-lim-2', book: 'p1a', role: 'exit', type: 'limit', status: 'cancelled', positionId: 'pd-2', signalBarT: null }),
      makeOrder({ orderId: 'x-mkt-2', book: 'p1a', role: 'exit', status: 'filled', positionId: 'pd-2', signalBarT: null, replacesOrderId: 'x-lim-2' }),
      // The static twin entered BTC on both bars, and ETH on bar 1000, which the dynamic twin planned as a re-entry.
      makeOrder({ orderId: 's-1', book: 'control', signalBarT: 1000, symbol: 'BTCUSDT', positionId: 'ps-1' }),
      makeOrder({ orderId: 's-2', book: 'control', signalBarT: 2000, symbol: 'BTCUSDT', positionId: 'ps-2' }),
      makeOrder({ orderId: 's-3', book: 'control', signalBarT: 1000, symbol: 'ETHUSDT', positionId: 'ps-3' }),
    ];
    const closed = { status: 'closed' as const, exitPrice: 101, exitT: 5000, realisedPnl: 1 };
    const positions = [
      makePosition({ positionId: 'pd-1', book: 'p1a', ...closed }),
      makePosition({ positionId: 'pd-2', book: 'p1a', ...closed }),
      makePosition({ positionId: 'ps-1', book: 'control', ...closed }),
      makePosition({ positionId: 'ps-2', book: 'control', ...closed }),
    ];
    const audit = [makeAudit({ kind: 'reentry_planned', book: 'p1a', symbol: 'ETHUSDT', detail: { symbol: 'ETHUSDT', signalBarT: 1000 } })];
    const report = pairReport({ staticBook: 'control', dynamicBook: 'p1a', orders, positions, audit });
    expect(report.dynamicExitKinds).toEqual({ maker: 0, fallback: 1, forced: 1, market: 0 });
    // One coin on two bars is two pairs, not one.
    expect(report.pairs).toBe(2);
    expect(report.closedPairs).toBe(2);
    expect(report.unpaired.onlyStatic).toEqual({ reentry_planned: 1 });
  });

  it('15. The means carry the n they were taken over', () => {
    const orders: TraderOrderRecord[] = [];
    const positions: TraderPositionRecord[] = [];
    for (let i = 0; i < 100; i++) {
      orders.push(
        makeOrder({ orderId: `s-${i}`, book: 'control', signalBarT: 3_000_000 + i, symbol: 'BTCUSDT', positionId: `ps-${i}` }),
        makeOrder({ orderId: `d-${i}`, book: 'p1a', signalBarT: 3_000_000 + i, symbol: 'BTCUSDT', positionId: `pd-${i}` })
      );
      const closed = { status: 'closed' as const, side: 'long' as const, qty: 1, entryPrice: 100, exitPrice: 101, entryT: 0, exitT: 3_600_000, fees: 0, funding: 0, realisedPnl: 1 };
      positions.push(makePosition({ positionId: `ps-${i}`, book: 'control', ...closed }), makePosition({ positionId: `pd-${i}`, book: 'p1a', ...closed }));
    }
    const report = pairReport({ staticBook: 'control', dynamicBook: 'p1a', orders, positions, audit: [] });
    expect(report.means?.n).toBe(100);
    expect(report.means?.diff).toBe(0);
  });

  it('16. Of two filled entries of one book with one key, the earlier is the one counted', () => {
    const orders: TraderOrderRecord[] = [
      makeOrder({ orderId: 's', book: 'control', signalBarT: 7000, symbol: 'BTCUSDT', positionId: 'ps' }),
      // Listed in both orders, so neither the first nor the last one listed wins by position.
      makeOrder({ orderId: 'd-early', book: 'p1a', signalBarT: 7000, symbol: 'BTCUSDT', positionId: 'pd-early', createdAt: 1000, type: 'limit' }),
      makeOrder({ orderId: 'd-late', book: 'p1a', signalBarT: 7000, symbol: 'BTCUSDT', positionId: 'pd-late', createdAt: 2000 }),
    ];
    for (const list of [orders, [orders[0], orders[2], orders[1]]]) {
      const report = pairReport({ staticBook: 'control', dynamicBook: 'p1a', orders: list, positions: [], audit: [] });
      expect(report.dynamicEntryKinds).toEqual({ maker: 1, fallback: 0, market: 0 });
      expect(report.pairs).toBe(1);
    }
  });
});

describe('pairFollower', () => {
  const trade = (book: LiveTradeRecord['book'], net: number | null, createdAt: number, closeSeq: number | null = 1): LiveTradeRecord =>
    ({
      venue: 'demo',
      tradeId: `t-${book}-${createdAt}`,
      book,
      closeSeq,
      createdAt,
      plan: { margin: 100 },
      result: net === null ? null : { pnl: net, commission: 0, funding: 0, net, fills: 2, unmatchedFills: 0, fundingMissing: false, readAt: 1 },
    }) as unknown as LiveTradeRecord;

  it('sums only the dynamic book and averages net as a percentage of margin, and says what the read covered', () => {
    const out = pairFollower({
      venue: 'demo',
      dynamicBook: 't80x',
      cap: 200,
      finished: [trade('t80x', -10, 1), trade('t80x', 30, 2), trade('stfd', 99, 3), trade('t80x', null, 4)],
    });
    expect(out.followerReason).toBeNull();
    expect(out.follower).toMatchObject({ venue: 'demo', book: 't80x', trades: 3, withResult: 2, wins: 1, losses: 1, net: 20, meanNetPctOfMargin: 10 });
    expect(out.follower?.window).toEqual({
      finishedRead: 4,
      cap: 200,
      note: 'covers at most the newest 200 finished trades of the venue (all books together), so older trades are not counted',
    });
  });

  it('a book with no follower trade gets null and a reason, a read cut at its cap says so, and a book that has rows is shown even when the follower no longer follows it', () => {
    expect(pairFollower({ venue: 'live', dynamicBook: 't80d', cap: 200, finished: [] })).toEqual({
      follower: null,
      followerReason: 'no follower trades of t80d on live',
    });
    expect(pairFollower({ venue: 'live', dynamicBook: 'pc90d', cap: 200, finished: [] }).follower).toBeNull();
    const full = Array.from({ length: 3 }, (_, i) => trade('stfd', 1, i + 1));
    expect(pairFollower({ venue: 'demo', dynamicBook: 'pc90d', cap: 3, finished: full }).followerReason).toBe(
      'no follower trades of pc90d on demo among the newest 3 finished trades'
    );
    // t80d is not in LIVE_BOOKS today, but its finished rows are still on the venue.
    const old = pairFollower({ venue: 'demo', dynamicBook: 't80d', cap: 200, finished: [trade('t80d', 5, 1), trade('t80d', null, 2)] });
    expect(old.followerReason).toBeNull();
    expect(old.follower).toMatchObject({ book: 't80d', trades: 2, withResult: 1, net: 5 });
    // The same book with its rows outside the span has none to show.
    expect(pairFollower({ venue: 'demo', dynamicBook: 't80d', cap: 200, finished: [trade('t80d', 5, 1)], fromMs: 10 }).follower).toBeNull();
  });

  it('a span keeps only the trades created inside it', () => {
    const rows = [trade('stfd', 1, 100), trade('stfd', 2, 200), trade('stfd', 4, 300)];
    expect(pairFollower({ venue: 'demo', dynamicBook: 'stfd', finished: rows, cap: 200, fromMs: 150, toMs: 300 }).follower).toMatchObject({ trades: 1, net: 2 });
  });
});
