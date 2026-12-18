// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { LIVE_BOOKS } from './types';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { TraderPositionRecord } from '../types';
import type { LiveConfig } from './types';
import type {
  LiveBracket,
  LiveEntryInput,
  ReconcileInput,
  ReconcileTrade,
  ResultFill,
} from './plan';
import {
  assertLiveLimits,
  entrySideOf,
  exitSideOf,
  isLiveTradeId,
  liquidationRoom,
  liveEntryClientId,
  liveExitClientId,
  liveFlattenClientId,
  liveStopClientId,
  liveTradeResult,
  planLiveEntry,
  reconcileLive,
} from './plan';

const basePosition: TraderPositionRecord = {
  positionId: '0f8fad5b-d9cb-469f-a165-70867728950e',
  book: 't80x',
  engineVersion: 1,
  ruleId: 'test-rule',
  symbol: 'BNBUSDT',
  side: 'long',
  qty: 2.8,
  entryPrice: 100,
  entryT: 1_000_000,
  leverage: 28,
  liquidationPrice: 97,
  exitPlan: {
    timeStopAt: null,
    stopPrice: 98,
  },
  status: 'open',
  exitPrice: null,
  exitT: null,
  exitReason: null,
  fees: 0,
  funding: 0,
  realisedPnl: null,
};

const baseConfig: LiveConfig = {
  allowedSymbols: ['BNBUSDT', 'BTCUSDT'],
  maxEntryLagMs: 30_000,
  maxCoins: 5,
  maxEntriesPerDay: 40,
  maxAttempts: 3,
  unresolvedHaltMs: 120_000,
  maxNakedMs: 15_000,
  lookbackMs: 48 * 3_600_000,
  reconcileEveryMs: 30_000,
  heartbeatEveryMs: 30_000,
  retryBackoffMs: 30_000,
  settleMs: 5_000,
  fundingWaitMs: 300_000,
};

const baseBracket: LiveBracket = {
  initialLeverage: 75,
  notionalCap: 50_000,
  maintMarginRatio: 0.005,
};

const baseFilter: ParsedVenueFilter = {
  symbol: 'BNBUSDT',
  status: 'TRADING',
  stepSize: 0.01,
  minQty: 0.01,
  minNotional: 5,
  tickSize: 0.01,
};

const baseQuote = {
  bid: 99.99,
  ask: 100,
};

function baseInput(): LiveEntryInput {
  return {
    position: { ...basePosition, exitPlan: { ...basePosition.exitPlan } },
    now: 1_005_000,
    enabled: true,
    halted: false,
    config: { ...baseConfig },
    heldSymbols: [],
    entriesToday: 0,
    venueFlat: true,
    filter: { ...baseFilter },
    bracket: { ...baseBracket },
    quote: { ...baseQuote },
    availableBalance: 100,
    marginInUse: 0,
    recoveryLoss: null,
  };
}

describe('plan live module', () => {
  it('1. ids: the four examples, their lengths, and the venue pattern', () => {
    const tradeId = '0f8fad5b-d9cb-469f-a165-70867728950e';
    const pattern = /^[.A-Z:/a-z0-9_-]{1,36}$/;

    const entryId = liveEntryClientId(tradeId);
    expect(entryId).toBe('le-0f8fad5bd9cb469fa16570867728950e');
    expect(entryId.length).toBe(35);
    expect(pattern.test(entryId)).toBe(true);

    const exitId = liveExitClientId(tradeId, 0);
    expect(exitId).toBe('lx0-0f8fad5bd9cb469fa16570867728950e');
    expect(exitId.length).toBe(36);
    expect(pattern.test(exitId)).toBe(true);

    const stopId = liveStopClientId(tradeId, 3);
    expect(stopId).toBe('ls3-0f8fad5bd9cb469fa16570867728950e');
    expect(stopId.length).toBe(36);
    expect(pattern.test(stopId)).toBe(true);

    const flattenId = liveFlattenClientId(tradeId, 7);
    expect(flattenId).toBe('lf070f8fad5bd9cb469fa16570867728950e');
    expect(flattenId.length).toBe(36);
    expect(pattern.test(flattenId)).toBe(true);
  });

  it('2. ids refuse an id that is not a lower-case UUID and a seq or index out of range', () => {
    const upperUuid = '0F8FAD5B-D9CB-469F-A165-70867728950E';
    const noDash = '0f8fad5bd9cb469fa16570867728950e';
    const validUuid = '0f8fad5b-d9cb-469f-a165-70867728950e';

    expect(isLiveTradeId(upperUuid)).toBe(false);
    expect(isLiveTradeId(noDash)).toBe(false);
    expect(isLiveTradeId('')).toBe(false);
    expect(isLiveTradeId(123)).toBe(false);
    expect(isLiveTradeId(validUuid)).toBe(true);

    expect(() => liveEntryClientId(upperUuid)).toThrow(RangeError);
    expect(() => liveEntryClientId(noDash)).toThrow(RangeError);
    expect(() => liveEntryClientId('')).toThrow(RangeError);
    expect(() => liveEntryClientId(123 as unknown as string)).toThrow(RangeError);

    expect(() => liveExitClientId(validUuid, -1)).toThrow(RangeError);
    expect(() => liveExitClientId(validUuid, 10)).toThrow(RangeError);
    expect(() => liveExitClientId(validUuid, 1.5)).toThrow(RangeError);
    expect(() => liveExitClientId(validUuid, NaN)).toThrow(RangeError);

    expect(() => liveStopClientId(validUuid, -1)).toThrow(RangeError);
    expect(() => liveStopClientId(validUuid, 10)).toThrow(RangeError);
    expect(() => liveStopClientId(validUuid, 1.5)).toThrow(RangeError);
    expect(() => liveStopClientId(validUuid, NaN)).toThrow(RangeError);

    expect(() => liveFlattenClientId(validUuid, -1)).toThrow(RangeError);
    expect(() => liveFlattenClientId(validUuid, 100)).toThrow(RangeError);
    expect(() => liveFlattenClientId(validUuid, 1.5)).toThrow(RangeError);
    expect(() => liveFlattenClientId(validUuid, NaN)).toThrow(RangeError);
  });

  it('3. ids of different trades, kinds and seqs never collide', () => {
    const u1 = '0f8fad5b-d9cb-469f-a165-70867728950e';
    const u2 = '1f8fad5b-d9cb-469f-a165-70867728950f';
    const ids = new Set<string>();

    for (const u of [u1, u2]) {
      ids.add(liveEntryClientId(u));
      for (let seq = 0; seq <= 9; seq++) {
        ids.add(liveExitClientId(u, seq));
        ids.add(liveStopClientId(u, seq));
      }
    }

    expect(ids.size).toBe(42);
  });

  it('4. entrySideOf and exitSideOf', () => {
    expect(entrySideOf('long')).toBe('buy');
    expect(entrySideOf('short')).toBe('sell');
    expect(exitSideOf('long')).toBe('sell');
    expect(exitSideOf('short')).toBe('buy');

    expect(() => entrySideOf('buy' as unknown as 'long')).toThrow(RangeError);
    expect(() => exitSideOf('buy' as unknown as 'long')).toThrow(RangeError);
  });

  it('5. planLiveEntry: the worked long and the worked short', () => {
    const longInput = baseInput();
    const longRes = planLiveEntry(longInput);
    expect(longRes.action).toBe('enter');
    if (longRes.action !== 'enter') throw new Error('Expected enter');
    expect(longRes.orderSide).toBe('buy');
    expect(longRes.plan.touch).toBeCloseTo(100, 9);
    expect(longRes.plan.stopPrice).toBeCloseTo(98, 9);
    expect(longRes.plan.stopDistance).toBeCloseTo(0.02, 9);
    expect(longRes.plan.buffer).toBeCloseTo(0.01, 9);
    expect(longRes.plan.required).toBeCloseTo(0.03, 9);
    expect(longRes.plan.leverage).toBe(28);
    expect(longRes.plan.sizingBalance).toBeCloseTo(100, 9);
    expect(longRes.plan.baseMargin).toBeCloseTo(10, 9);
    expect(longRes.plan.margin).toBeCloseTo(10, 9);
    expect(longRes.plan.capped).toBe(false);
    expect(longRes.plan.notional).toBeCloseTo(280, 9);
    expect(longRes.plan.qty).toBeCloseTo(2.8, 9);
    expect(longRes.plan.mmr).toBeCloseTo(0.005, 9);
    expect(longRes.plan.bracketMaxLeverage).toBe(75);
    expect(longRes.plan.bracketNotionalCap).toBe(50_000);
    expect(longRes.plan.availableBalance).toBeCloseTo(100, 9);
    expect(longRes.plan.marginInUse).toBeCloseTo(0, 9);
    expect(longRes.plan.recoveryNotional).toBeCloseTo(0, 9);

    const shortInput = baseInput();
    shortInput.position.side = 'short';
    shortInput.position.exitPlan.stopPrice = 102;
    shortInput.quote = { bid: 100, ask: 100.01 };
    const shortRes = planLiveEntry(shortInput);
    expect(shortRes.action).toBe('enter');
    if (shortRes.action !== 'enter') throw new Error('Expected enter');
    expect(shortRes.orderSide).toBe('sell');
    expect(shortRes.plan.touch).toBeCloseTo(100, 9);
    expect(shortRes.plan.stopPrice).toBeCloseTo(102, 9);
    expect(shortRes.plan.stopDistance).toBeCloseTo(0.02, 9);
    expect(shortRes.plan.buffer).toBeCloseTo(0.01, 9);
    expect(shortRes.plan.required).toBeCloseTo(0.03, 9);
    expect(shortRes.plan.leverage).toBe(28);
    expect(shortRes.plan.sizingBalance).toBeCloseTo(100, 9);
    expect(shortRes.plan.baseMargin).toBeCloseTo(10, 9);
    expect(shortRes.plan.margin).toBeCloseTo(10, 9);
    expect(shortRes.plan.capped).toBe(false);
    expect(shortRes.plan.notional).toBeCloseTo(280, 9);
    expect(shortRes.plan.qty).toBeCloseTo(2.8, 9);
    expect(shortRes.plan.mmr).toBeCloseTo(0.005, 9);
    expect(shortRes.plan.bracketMaxLeverage).toBe(75);
    expect(shortRes.plan.bracketNotionalCap).toBe(50_000);
    expect(shortRes.plan.availableBalance).toBeCloseTo(100, 9);
    expect(shortRes.plan.marginInUse).toBeCloseTo(0, 9);
    expect(shortRes.plan.recoveryNotional).toBeCloseTo(0, 9);
  });

  it('6. planLiveEntry: each skip reason in order', () => {
    // 1. not_followed
    let input = baseInput();
    input.position.book = 'control';
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'not_followed', plan: null });

    input = baseInput();
    input.position.book = 't80';
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'not_followed', plan: null });

    input = baseInput();
    input.position.positionId = 'not-a-uuid';
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'not_followed', plan: null });

    input = baseInput();
    input.position.symbol = 'ETHUSDT';
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'not_followed', plan: null });

    // 2. closed_before_entry
    input = baseInput();
    input.position.status = 'closed';
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'closed_before_entry', plan: null });

    // 3. no_stop
    input = baseInput();
    input.position.exitPlan.stopPrice = null;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_stop', plan: null });

    input = baseInput();
    input.position.exitPlan.stopPrice = 0;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_stop', plan: null });

    input = baseInput();
    input.position.exitPlan.stopPrice = NaN;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_stop', plan: null });

    // 4. stale
    input = baseInput();
    input.now = input.position.entryT + 30_001;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'stale', plan: null });

    input = baseInput();
    input.now = input.position.entryT - 60_001;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'stale', plan: null });

    input = baseInput();
    input.position.entryT = NaN;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'stale', plan: null });

    input = baseInput();
    input.now = input.position.entryT + 30_000;
    expect(planLiveEntry(input).action).toBe('enter');

    input = baseInput();
    input.now = input.position.entryT - 60_000;
    expect(planLiveEntry(input).action).toBe('enter');

    // 5. coin_held
    input = baseInput();
    input.heldSymbols = ['BNBUSDT'];
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'coin_held', plan: null });

    // 6. over_coin_limit
    input = baseInput();
    input.heldSymbols = ['SOLUSDT', 'ADAUSDT', 'DOGEUSDT', 'XRPUSDT', 'AVAXUSDT'];
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'over_coin_limit', plan: null });

    input = baseInput();
    input.heldSymbols = ['SOLUSDT', 'ADAUSDT', 'DOGEUSDT', 'XRPUSDT'];
    expect(planLiveEntry(input).action).toBe('enter');

    // 7. over_daily_cap
    input = baseInput();
    input.entriesToday = 40;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'over_daily_cap', plan: null });

    input = baseInput();
    input.entriesToday = NaN;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'over_daily_cap', plan: null });

    input = baseInput();
    input.entriesToday = 39;
    expect(planLiveEntry(input).action).toBe('enter');

    // 8. halted
    input = baseInput();
    input.halted = true;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'halted', plan: null });

    // 9. no_filter / not_trading
    input = baseInput();
    input.filter = undefined;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_filter', plan: null });

    input = baseInput();
    input.filter = { ...baseFilter, symbol: 'BTCUSDT' };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_filter', plan: null });

    input = baseInput();
    input.filter = { ...baseFilter, tickSize: 0 };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_filter', plan: null });

    input = baseInput();
    input.filter = { ...baseFilter, stepSize: NaN };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_filter', plan: null });

    input = baseInput();
    input.filter = { ...baseFilter, status: 'BREAK' };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'not_trading', plan: null });

    // 10. no_bracket
    input = baseInput();
    input.bracket = undefined;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_bracket', plan: null });

    input = baseInput();
    input.bracket = { ...baseBracket, maintMarginRatio: NaN };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_bracket', plan: null });

    // 11. no_quote
    input = baseInput();
    input.quote = undefined;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_quote', plan: null });

    input = baseInput();
    input.quote = { bid: 0, ask: 100 };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_quote', plan: null });

    input = baseInput();
    input.quote = { bid: 101, ask: 100 };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_quote', plan: null });

    // 12. venue_not_flat
    input = baseInput();
    input.venueFlat = false;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'venue_not_flat', plan: null });
  });

  it('7. planLiveEntry: earlier checks win', () => {
    // Closed AND stale AND on a held coin -> closed_before_entry
    let input = baseInput();
    input.position.status = 'closed';
    input.now = input.position.entryT + 100_000;
    input.heldSymbols = ['BNBUSDT'];
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'closed_before_entry', plan: null });

    // Stale and held -> stale
    input = baseInput();
    input.now = input.position.entryT + 100_000;
    input.heldSymbols = ['BNBUSDT'];
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'stale', plan: null });

    // Held while halted -> coin_held
    input = baseInput();
    input.heldSymbols = ['BNBUSDT'];
    input.halted = true;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'coin_held', plan: null });

    // Halted without a filter -> halted
    input = baseInput();
    input.halted = true;
    input.filter = undefined;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'halted', plan: null });
  });

  it('8. planLiveEntry: sizing refusals pass through', () => {
    // stop 100.5 for the long -> through_stop
    let input = baseInput();
    input.position.exitPlan.stopPrice = 100.5;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'through_stop', plan: null });

    // availableBalance 0 -> no_balance
    input = baseInput();
    input.availableBalance = 0;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'no_balance', plan: null });

    // minNotional 281 -> below_min_notional
    input = baseInput();
    input.filter = { ...baseFilter, minNotional: 281 };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'below_min_notional', plan: null });

    // minQty 3 -> below_min_qty
    input = baseInput();
    input.filter = { ...baseFilter, minQty: 3 };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'below_min_qty', plan: null });

    // notionalCap 279 -> over_bracket
    input = baseInput();
    input.bracket = { ...baseBracket, notionalCap: 279 };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'over_bracket', plan: null });

    // availableBalance: NaN -> bad_input
    input = baseInput();
    input.availableBalance = NaN;
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'bad_input', plan: null });
  });

  it('9. planLiveEntry: a dry run keeps the plan and sends nothing', () => {
    const enabledInput = baseInput();
    const enabledRes = planLiveEntry(enabledInput);
    expect(enabledRes.action).toBe('enter');

    const dryInput = baseInput();
    dryInput.enabled = false;
    const dryRes = planLiveEntry(dryInput);
    expect(dryRes.action).toBe('skip');
    if (dryRes.action !== 'skip') throw new Error('Expected skip');
    expect(dryRes.reason).toBe('disabled');
    if (enabledRes.action === 'enter') {
      expect(dryRes.plan).toEqual(enabledRes.plan);
    }

    dryInput.heldSymbols = ['BNBUSDT'];
    const heldRes = planLiveEntry(dryInput);
    expect(heldRes).toEqual({ action: 'skip', reason: 'coin_held', plan: null });
  });

  it('10. planLiveEntry: the market lot step and minimum are used when the filter has them', () => {
    let input = baseInput();
    input.filter = {
      ...baseFilter,
      stepSize: 0.01,
      marketStepSize: 0.1,
      marketMinQty: 3,
    };
    expect(planLiveEntry(input)).toEqual({ action: 'skip', reason: 'below_min_qty', plan: null });

    input = baseInput();
    input.filter = {
      ...baseFilter,
      stepSize: 0.01,
      marketStepSize: 0.5,
      marketMinQty: 0.1,
    };
    const res = planLiveEntry(input);
    expect(res.action).toBe('enter');
    if (res.action === 'enter') {
      expect(res.plan.qty).toBeCloseTo(2.5, 9);
    }
  });

  it('11. planLiveEntry: the stop is put on the venue\'s tick', () => {
    let input = baseInput();
    input.position.exitPlan.stopPrice = 98.004;
    input.filter = { ...baseFilter, tickSize: 0.01 };
    let res = planLiveEntry(input);
    expect(res.action).toBe('enter');
    if (res.action === 'enter') {
      expect(res.plan.stopPrice).toBeCloseTo(98, 9);
      expect(res.plan.stopDistance).toBeCloseTo(0.02, 9);
    }

    input = baseInput();
    input.position.exitPlan.stopPrice = 97.996;
    input.filter = { ...baseFilter, tickSize: 0.01 };
    res = planLiveEntry(input);
    expect(res.action).toBe('enter');
    if (res.action === 'enter') {
      expect(res.plan.stopPrice).toBeCloseTo(98, 9);
    }

    input = baseInput();
    input.position.exitPlan.stopPrice = 98.2;
    input.filter = { ...baseFilter, tickSize: 0.5 };
    res = planLiveEntry(input);
    expect(res.action).toBe('enter');
    if (res.action === 'enter') {
      expect(res.plan.stopPrice).toBeCloseTo(98, 9);
    }
  });

  it('12. planLiveEntry: recovery adds size up to the cap', () => {
    let input = baseInput();
    input.recoveryLoss = 2.8;
    let res = planLiveEntry(input);
    expect(res.action).toBe('enter');
    if (res.action === 'enter') {
      expect(res.plan.margin).toBeCloseTo(15, 9);
      expect(res.plan.notional).toBeCloseTo(420, 9);
      expect(res.plan.qty).toBeCloseTo(4.2, 9);
      expect(res.plan.capped).toBe(false);
    }

    input = baseInput();
    input.recoveryLoss = 6;
    res = planLiveEntry(input);
    expect(res.action).toBe('enter');
    if (res.action === 'enter') {
      expect(res.plan.margin).toBeCloseTo(20, 9);
      expect(res.plan.notional).toBeCloseTo(560, 9);
      expect(res.plan.qty).toBeCloseTo(5.6, 9);
      expect(res.plan.capped).toBe(true);
    }
  });

  it('13. liquidationRoom: the examples', () => {
    expect(liquidationRoom({ side: 'long', stopPrice: 98, liqPrice: 97.5, buffer: 0.01 })).toBe('ok');
    expect(liquidationRoom({ side: 'long', stopPrice: 98, liqPrice: 97.52, buffer: 0.01 })).toBe('inside');
    expect(liquidationRoom({ side: 'long', stopPrice: 98, liqPrice: 98.5, buffer: 0.01 })).toBe('inside');

    expect(liquidationRoom({ side: 'short', stopPrice: 102, liqPrice: 102.52, buffer: 0.01 })).toBe('ok');
    expect(liquidationRoom({ side: 'short', stopPrice: 102, liqPrice: 102.5, buffer: 0.01 })).toBe('inside');
    expect(liquidationRoom({ side: 'short', stopPrice: 102, liqPrice: 101, buffer: 0.01 })).toBe('inside');

    expect(liquidationRoom({ side: 'long', stopPrice: 98, liqPrice: 0, buffer: 0.01 })).toBe('unknown');
    expect(liquidationRoom({ side: 'long', stopPrice: 98, liqPrice: NaN, buffer: 0.01 })).toBe('unknown');
    expect(liquidationRoom({ side: 'long', stopPrice: 98, liqPrice: -1, buffer: 0.01 })).toBe('unknown');

    expect(liquidationRoom({ side: 'long', stopPrice: 98, liqPrice: 98, buffer: 0 })).toBe('ok');
    expect(liquidationRoom({ side: 'long', stopPrice: 98, liqPrice: 98.01, buffer: 0 })).toBe('inside');
  });

  it('14. reconcileLive: a clean account has no finding', () => {
    const trades: ReconcileTrade[] = [
      {
        symbol: 'BNBUSDT',
        side: 'long',
        phase: 'protected',
        plannedQty: 2.8,
        entryQty: 2.8,
        stopClientAlgoId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
        stopTrigger: 98,
      },
    ];
    const positions = [{ symbol: 'BNBUSDT', positionAmt: 2.8 }];
    const openOrders: ReconcileInput['openOrders'] = [];
    const algoOrders = [
      {
        symbol: 'BNBUSDT',
        clientAlgoId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
        side: 'SELL',
        type: 'STOP_MARKET',
        triggerPrice: 98,
        quantity: 2.8,
        reduceOnly: true,
        closePosition: false,
        workingType: 'CONTRACT_PRICE',
      },
    ];

    const findings = reconcileLive({
      trades,
      positions,
      openOrders,
      algoOrders,
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(findings).toEqual([]);
  });

  it('15. reconcileLive: a coin without a trade', () => {
    const findings = reconcileLive({
      trades: [],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 1.5 }],
      openOrders: [{ symbol: 'BNBUSDT', clientOrderId: 'test-order-1' }],
      algoOrders: [
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'test-algo-1',
          side: 'SELL',
          type: 'STOP_MARKET',
          triggerPrice: 98,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
      ],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });

    expect(findings.length).toBe(3);
    expect(findings[0].kind).toBe('unknown_position');
    expect(findings[0].symbol).toBe('BNBUSDT');
    expect(findings[1].kind).toBe('unexpected_order');
    expect(findings[1].symbol).toBe('BNBUSDT');
    expect(findings[1].detail).toContain('test-order-1');
    expect(findings[2].kind).toBe('unexpected_algo');
    expect(findings[2].symbol).toBe('BNBUSDT');
    expect(findings[2].detail).toContain('test-algo-1');
  });

  it('16. reconcileLive: position findings of a held trade', () => {
    const baseTrade: ReconcileTrade = {
      symbol: 'BNBUSDT',
      side: 'long',
      phase: 'protected',
      plannedQty: 2.8,
      entryQty: 2.8,
      stopClientAlgoId: 'ls0-stop',
      stopTrigger: 98,
    };
    const validAlgo = [
      {
        symbol: 'BNBUSDT',
        clientAlgoId: 'ls0-stop',
        side: 'SELL',
        type: 'STOP_MARKET',
        triggerPrice: 98,
        quantity: 2.8,
        reduceOnly: true,
        closePosition: false,
        workingType: 'CONTRACT_PRICE',
      },
    ];

    // Wrong sign
    let f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: -2.8 }],
      openOrders: [],
      algoOrders: validAlgo,
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['wrong_side']);

    // Flat while protected
    f = reconcileLive({
      trades: [{ ...baseTrade, phase: 'protected' }],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 0 }],
      openOrders: [],
      algoOrders: validAlgo,
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['missing_position']);

    // Flat while open
    f = reconcileLive({
      trades: [{ ...baseTrade, phase: 'open', stopClientAlgoId: null }],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 0 }],
      openOrders: [],
      algoOrders: [],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['missing_position']);

    // Flat while closing, planned, entering -> no finding
    for (const phase of ['closing', 'planned', 'entering'] as const) {
      f = reconcileLive({
        trades: [{ ...baseTrade, phase, stopClientAlgoId: null }],
        positions: [{ symbol: 'BNBUSDT', positionAmt: 0 }],
        openOrders: [],
        algoOrders: [],
        stepOf: () => 0.01,
        tickOf: () => 0.01,
      });
      expect(f).toEqual([]);
    }

    // Position 2.81 against entry 2.8 with step 0.01 -> qty_above_entry, and the stop of 2.8 no
    // longer covers the whole position -> stop_mismatch
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.81 }],
      openOrders: [],
      algoOrders: validAlgo,
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['qty_above_entry', 'stop_mismatch']);

    // Position 2.804 against 2.8 with step 0.01 -> no finding
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.804 }],
      openOrders: [],
      algoOrders: validAlgo,
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f).toEqual([]);

    // Position 1.4 against 2.8 -> no finding (partial exit)
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 1.4 }],
      openOrders: [],
      algoOrders: validAlgo,
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f).toEqual([]);

    // positionAmt: NaN -> unknown_position
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: NaN }],
      openOrders: [],
      algoOrders: validAlgo,
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['unknown_position']);
  });

  it('17. reconcileLive: the stop', () => {
    const baseTrade: ReconcileTrade = {
      symbol: 'BNBUSDT',
      side: 'long',
      phase: 'protected',
      plannedQty: 2.8,
      entryQty: 2.8,
      stopClientAlgoId: 'ls0-stop',
      stopTrigger: 98,
    };

    // protected with position and no stop -> stop_missing
    let f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['stop_missing']);

    // open with position and no stop -> no finding
    f = reconcileLive({
      trades: [{ ...baseTrade, phase: 'open', stopClientAlgoId: null }],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f).toEqual([]);

    // A stop with side BUY for a long -> stop_mismatch
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'ls0-stop',
          side: 'BUY',
          type: 'STOP_MARKET',
          triggerPrice: 98,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
      ],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['stop_mismatch']);

    // A stop with type TAKE_PROFIT_MARKET -> stop_mismatch
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'ls0-stop',
          side: 'SELL',
          type: 'TAKE_PROFIT_MARKET',
          triggerPrice: 98,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
      ],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['stop_mismatch']);

    // A stop with reduceOnly: false -> stop_mismatch
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'ls0-stop',
          side: 'SELL',
          type: 'STOP_MARKET',
          triggerPrice: 98,
          quantity: 2.8,
          reduceOnly: false,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
      ],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['stop_mismatch']);

    // Trigger 98.02 against 98 and tick 0.01 -> stop_mismatch
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'ls0-stop',
          side: 'SELL',
          type: 'STOP_MARKET',
          triggerPrice: 98.02,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
      ],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['stop_mismatch']);

    // Trigger 98.004 against 98 with tick 0.01 -> no finding
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'ls0-stop',
          side: 'SELL',
          type: 'STOP_MARKET',
          triggerPrice: 98.004,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
      ],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f).toEqual([]);

    // A second algo order with another client id -> unexpected_algo
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'ls0-stop',
          side: 'SELL',
          type: 'STOP_MARKET',
          triggerPrice: 98,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'other-algo',
          side: 'SELL',
          type: 'STOP_MARKET',
          triggerPrice: 98,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
      ],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['unexpected_algo']);
    expect(f[0].detail).toContain('other-algo');

    // The same client id twice -> one unexpected_algo
    f = reconcileLive({
      trades: [baseTrade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [],
      algoOrders: [
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'ls0-stop',
          side: 'SELL',
          type: 'STOP_MARKET',
          triggerPrice: 98,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
        {
          symbol: 'BNBUSDT',
          clientAlgoId: 'ls0-stop',
          side: 'SELL',
          type: 'STOP_MARKET',
          triggerPrice: 98,
          quantity: 2.8,
          reduceOnly: true,
          closePosition: false,
          workingType: 'CONTRACT_PRICE',
        },
      ],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(f.map((x) => x.kind)).toEqual(['unexpected_algo']);
    expect(f[0].detail).toContain('ls0-stop');
  });

  it('18. reconcileLive: a regular order on a held coin is unexpected, and two trades on one coin are one unknown_position', () => {
    const trade: ReconcileTrade = {
      symbol: 'BNBUSDT',
      side: 'long',
      phase: 'open',
      plannedQty: 2.8,
      entryQty: 2.8,
      stopClientAlgoId: null,
      stopTrigger: null,
    };

    const regularOrderFindings = reconcileLive({
      trades: [trade],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [{ symbol: 'BNBUSDT', clientOrderId: 'resting-limit-1' }],
      algoOrders: [],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(regularOrderFindings.length).toBe(1);
    expect(regularOrderFindings[0].kind).toBe('unexpected_order');
    expect(regularOrderFindings[0].detail).toContain('resting-limit-1');

    const twoTradesFindings = reconcileLive({
      trades: [trade, { ...trade, side: 'short' }],
      positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
      openOrders: [{ symbol: 'BNBUSDT', clientOrderId: 'resting-limit-1' }],
      algoOrders: [],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });
    expect(twoTradesFindings).toEqual([
      {
        kind: 'unknown_position',
        symbol: 'BNBUSDT',
        detail: 'two active trades',
      },
    ]);
  });

  it('19. reconcileLive: findings come in ascending symbol order whatever the input order', () => {
    const findings = reconcileLive({
      trades: [],
      positions: [
        { symbol: 'XRPUSDT', positionAmt: 10 },
        { symbol: 'ADAUSDT', positionAmt: 20 },
        { symbol: 'BTCUSDT', positionAmt: 0.1 },
      ],
      openOrders: [],
      algoOrders: [],
      stepOf: () => 0.01,
      tickOf: () => 0.01,
    });

    expect(findings.map((f) => f.symbol)).toEqual(['ADAUSDT', 'BTCUSDT', 'XRPUSDT']);
    expect(findings.every((f) => f.kind === 'unknown_position')).toBe(true);
  });

  it('20. liveTradeResult: the example, an empty trade, and unmatched fills', () => {
    const fills: ResultFill[] = [
      { orderId: 1, realizedPnl: 0, commission: 0.14, commissionAsset: 'USDT' },
      { orderId: 2, realizedPnl: -5.6, commission: 0.137, commissionAsset: 'USDT' },
    ];
    const res = liveTradeResult({
      fills,
      knownOrderIds: [1, 2],
      funding: [-0.02],
      fundingMissing: false,
      readAt: 1234567,
    });
    expect(res).not.toBeNull();
    if (res) {
      expect(res.pnl).toBeCloseTo(-5.6, 9);
      expect(res.commission).toBeCloseTo(0.277, 9);
      expect(res.funding).toBeCloseTo(-0.02, 9);
      expect(res.net).toBeCloseTo(-5.897, 9);
      expect(res.fills).toBe(2);
      expect(res.unmatchedFills).toBe(0);
      expect(res.fundingMissing).toBe(false);
      expect(res.readAt).toBe(1234567);
    }

    const emptyRes = liveTradeResult({
      fills: [],
      knownOrderIds: [],
      funding: [],
      fundingMissing: false,
      readAt: 1234567,
    });
    // A trade that held a position has fills: an empty read is an unread result, never a zero
    // (a zero would count as "did not lose" and re-arm the recovery step).
    expect(emptyRes).toBeNull();
    // Fills on the coin of which none belongs to a known order of the trade are unread too.
    expect(
      liveTradeResult({
        fills: [{ orderId: 9, realizedPnl: -3, commission: 0.01, commissionAsset: 'USDT' }],
        knownOrderIds: [1, 2],
        funding: [],
        fundingMissing: false,
        readAt: 1234567,
      })
    ).toBeNull();

    const unmatchedRes = liveTradeResult({
      fills: [
        { orderId: 1, realizedPnl: 1, commission: 0.01, commissionAsset: 'USDT' },
        { orderId: 9, realizedPnl: 2, commission: 0.02, commissionAsset: 'USDT' },
      ],
      knownOrderIds: [1],
      funding: [0],
      fundingMissing: false,
      readAt: 1234567,
    });
    expect(unmatchedRes).not.toBeNull();
    if (unmatchedRes) {
      // A fill of an order the trade does not know is another trade's on the same coin (a re-entry
      // moments after this one went flat): it is counted, and neither its price result nor its
      // commission is this trade's.
      expect(unmatchedRes.fills).toBe(1);
      expect(unmatchedRes.unmatchedFills).toBe(1);
      expect(unmatchedRes.pnl).toBeCloseTo(1, 9);
      expect(unmatchedRes.commission).toBeCloseTo(0.01, 9);
      expect(unmatchedRes.net).toBeCloseTo(0.99, 9);
    }
    // An unknown fill paid in another asset, or with a number that cannot be read, does not make
    // the trade's own result unreadable.
    const foreign = liveTradeResult({
      fills: [
        { orderId: 1, realizedPnl: 1, commission: 0.01, commissionAsset: 'USDT' },
        { orderId: 9, realizedPnl: Number.NaN, commission: 0.02, commissionAsset: 'BNB' },
      ],
      knownOrderIds: [1],
      funding: [0],
      fundingMissing: false,
      readAt: 1234567,
    });
    expect(foreign).toMatchObject({ fills: 1, unmatchedFills: 1, pnl: 1, commission: 0.01 });
  });

  it('21. liveTradeResult: funding missing counts as 0 and is marked, and unreadable money gives null', () => {
    const missingRes = liveTradeResult({
      fills: [{ orderId: 1, realizedPnl: 1, commission: 0.05, commissionAsset: 'USDT' }],
      knownOrderIds: [1],
      funding: [NaN, 5],
      fundingMissing: true,
      readAt: 1234567,
    });
    expect(missingRes).not.toBeNull();
    if (missingRes) {
      expect(missingRes.funding).toBe(0);
      expect(missingRes.fundingMissing).toBe(true);
      expect(missingRes.net).toBeCloseTo(0.95, 9);
    }

    // realizedPnl: NaN
    expect(
      liveTradeResult({
        fills: [{ orderId: 1, realizedPnl: NaN, commission: 0.05, commissionAsset: 'USDT' }],
        knownOrderIds: [1],
        funding: [],
        fundingMissing: false,
        readAt: 1234567,
      })
    ).toBeNull();

    // commission: Infinity
    expect(
      liveTradeResult({
        fills: [{ orderId: 1, realizedPnl: 1, commission: Infinity, commissionAsset: 'USDT' }],
        knownOrderIds: [1],
        funding: [],
        fundingMissing: false,
        readAt: 1234567,
      })
    ).toBeNull();

    // commission of 0.01 in BNB
    expect(
      liveTradeResult({
        fills: [{ orderId: 1, realizedPnl: 1, commission: 0.01, commissionAsset: 'BNB' }],
        knownOrderIds: [1],
        funding: [],
        fundingMissing: false,
        readAt: 1234567,
      })
    ).toBeNull();

    // fundingMissing: false with funding [NaN]
    expect(
      liveTradeResult({
        fills: [{ orderId: 1, realizedPnl: 1, commission: 0.05, commissionAsset: 'USDT' }],
        knownOrderIds: [1],
        funding: [NaN],
        fundingMissing: false,
        readAt: 1234567,
      })
    ).toBeNull();

    // commission of 0 in BNB is accepted
    const zeroBnbRes = liveTradeResult({
      fills: [{ orderId: 1, realizedPnl: 1, commission: 0, commissionAsset: 'BNB' }],
      knownOrderIds: [1],
      funding: [0.1],
      fundingMissing: false,
      readAt: 1234567,
    });
    expect(zeroBnbRes).not.toBeNull();
    if (zeroBnbRes) {
      expect(zeroBnbRes.commission).toBe(0);
      expect(zeroBnbRes.pnl).toBe(1);
    }
  });

  it('22. review additions: the account bracket caps the leverage, and reconcile on shorts, unreadable positions and a flat protected trade', () => {
    // The stop allows 28x, the account's first bracket only 20x: 10 of margin at 20x is 200 of notional.
    const capped = planLiveEntry({ ...baseInput(), bracket: { ...baseBracket, initialLeverage: 20 } });
    expect(capped.action).toBe('enter');
    if (capped.action === 'enter') {
      expect(capped.plan.leverage).toBe(20);
      expect(capped.plan.bracketMaxLeverage).toBe(20);
      expect(capped.plan.margin).toBeCloseTo(10, 9);
      expect(capped.plan.notional).toBeCloseTo(200, 9);
      expect(capped.plan.qty).toBe(2);
    }

    const noSteps = { stepOf: () => 0.01, tickOf: () => 0.01 };

    // A coin without a trade: a SHORT position and an unreadable one are unknown positions too.
    expect(
      reconcileLive({
        trades: [],
        positions: [{ symbol: 'ADAUSDT', positionAmt: -5 }],
        openOrders: [],
        algoOrders: [],
        ...noSteps,
      }).map((f) => [f.kind, f.symbol])
    ).toEqual([['unknown_position', 'ADAUSDT']]);
    expect(
      reconcileLive({
        trades: [],
        positions: [{ symbol: 'ADAUSDT', positionAmt: NaN }],
        openOrders: [],
        algoOrders: [],
        ...noSteps,
      }).map((f) => [f.kind, f.symbol])
    ).toEqual([['unknown_position', 'ADAUSDT']]);

    // A short trade whose coin shows a LONG position is on the wrong side.
    const shortTrade: ReconcileTrade = {
      symbol: 'BNBUSDT',
      side: 'short',
      phase: 'open',
      plannedQty: 2.8,
      entryQty: 2.8,
      stopClientAlgoId: null,
      stopTrigger: null,
    };
    expect(
      reconcileLive({
        trades: [shortTrade],
        positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }],
        openOrders: [],
        algoOrders: [],
        ...noSteps,
      }).map((f) => f.kind)
    ).toEqual(['wrong_side']);
    // The same short with its own short position is clean.
    expect(
      reconcileLive({
        trades: [shortTrade],
        positions: [{ symbol: 'BNBUSDT', positionAmt: -2.8 }],
        openOrders: [],
        algoOrders: [],
        ...noSteps,
      })
    ).toEqual([]);

    // A protected trade that reads flat with its stop gone is ONE finding: the position is missing.
    // It is not also a missing stop, which would send the follower to place a stop on a flat coin.
    const protectedLong: ReconcileTrade = {
      symbol: 'BNBUSDT',
      side: 'long',
      phase: 'protected',
      plannedQty: 2.8,
      entryQty: 2.8,
      stopClientAlgoId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
      stopTrigger: 98,
    };
    expect(
      reconcileLive({
        trades: [protectedLong],
        positions: [],
        openOrders: [],
        algoOrders: [],
        ...noSteps,
      }).map((f) => f.kind)
    ).toEqual(['missing_position']);
  });

  it('23. review 2026-11-21: only strict booleans let an entry through', () => {
    // A flag read from the environment or a database row may be a string or missing.
    for (const enabled of ['false', 'true', 1, undefined, null]) {
      const res = planLiveEntry({ ...baseInput(), enabled: enabled as never });
      expect(res.action).toBe('skip');
      if (res.action === 'skip') {
        expect(res.reason).toBe('disabled');
        expect(res.plan).not.toBeNull();
      }
    }
    for (const halted of [undefined, null, 'false', 0, 1, 'true']) {
      const res = planLiveEntry({ ...baseInput(), halted: halted as never });
      expect(res).toEqual({ action: 'skip', reason: 'halted', plan: null });
    }
    for (const venueFlat of ['false', 'true', 1, undefined, null]) {
      const res = planLiveEntry({ ...baseInput(), venueFlat: venueFlat as never });
      expect(res).toEqual({ action: 'skip', reason: 'venue_not_flat', plan: null });
    }
    // The three real booleans together still enter.
    expect(planLiveEntry(baseInput()).action).toBe('enter');
  });

  it('24. review 2026-11-21: a config can tighten the owner limits, never loosen them', () => {
    const withConfig = (patch: Partial<LiveConfig>) => () =>
      planLiveEntry({ ...baseInput(), config: { ...baseConfig, ...patch } });

    for (const maxCoins of [6, 50, 0, 2.5, NaN, Infinity]) {
      expect(withConfig({ maxCoins })).toThrow(RangeError);
    }
    for (const maxEntryLagMs of [30_001, 3_600_000, Infinity, 0, -1, NaN]) {
      expect(withConfig({ maxEntryLagMs })).toThrow(RangeError);
    }
    for (const maxEntriesPerDay of [41, 1000, -1, 1.5, NaN, Infinity]) {
      expect(withConfig({ maxEntriesPerDay })).toThrow(RangeError);
    }
    // Tighter values are accepted and applied.
    expect(withConfig({ maxCoins: 1, maxEntryLagMs: 10_000, maxEntriesPerDay: 5 })().action).toBe('enter');
    expect(
      planLiveEntry({ ...baseInput(), heldSymbols: ['BTCUSDT'], config: { ...baseConfig, maxCoins: 1 } })
    ).toEqual({ action: 'skip', reason: 'over_coin_limit', plan: null });
    // An entry of the limit of 30 s exactly is followed, and the limit cannot be stretched to follow an older one.
    expect(() => assertLiveLimits({ maxCoins: 5, maxEntryLagMs: 30_000, maxEntriesPerDay: 40 })).not.toThrow();
    expect(() => assertLiveLimits({ maxCoins: 5, maxEntryLagMs: 30_000.5, maxEntriesPerDay: 40 })).toThrow(RangeError);
  });

  it('25. review 2026-11-21: reconcile sees a position before the entry, more than the planned quantity, two rows of one coin, and a stop that cannot close the position', () => {
    const steps = { stepOf: () => 0.01, tickOf: () => 0.01 };
    const stopId = 'ls0-0f8fad5bd9cb469fa16570867728950e';
    const trade = (patch: Partial<ReconcileTrade>): ReconcileTrade => ({
      symbol: 'BNBUSDT',
      side: 'long',
      phase: 'protected',
      plannedQty: 2.8,
      entryQty: 2.8,
      stopClientAlgoId: stopId,
      stopTrigger: 98,
      ...patch,
    });
    const stop = (patch: Record<string, unknown> = {}) => ({
      symbol: 'BNBUSDT',
      clientAlgoId: stopId,
      side: 'SELL',
      type: 'STOP_MARKET',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      ...patch,
    });
    const kinds = (input: Partial<ReconcileInput>) =>
      reconcileLive({ trades: [], positions: [], openOrders: [], algoOrders: [], ...steps, ...input }).map((f) => f.kind);

    // planned: nothing was sent, so any position is not the trade's own.
    expect(
      kinds({
        trades: [trade({ phase: 'planned', entryQty: null, stopClientAlgoId: null, stopTrigger: null })],
        positions: [{ symbol: 'BNBUSDT', positionAmt: 50 }],
      })
    ).toEqual(['unknown_position']);
    expect(
      kinds({ trades: [trade({ phase: 'planned', entryQty: null, stopClientAlgoId: null, stopTrigger: null })] })
    ).toEqual([]);

    // entering: up to the planned quantity is the entry filling. Twice the plan is a double send.
    const entering = trade({ phase: 'entering', entryQty: null, stopClientAlgoId: null, stopTrigger: null });
    expect(kinds({ trades: [entering], positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }] })).toEqual([]);
    expect(kinds({ trades: [entering], positions: [{ symbol: 'BNBUSDT', positionAmt: 1.4 }] })).toEqual([]);
    expect(kinds({ trades: [entering], positions: [{ symbol: 'BNBUSDT', positionAmt: 5.6 }] })).toEqual(['qty_above_entry']);
    expect(
      kinds({ trades: [{ ...entering, plannedQty: null }], positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8 }] })
    ).toEqual(['qty_above_entry']);

    // Two rows of one coin (hedge mode) that sum to zero hide nothing: with and without a trade.
    const twoRows = [
      { symbol: 'BNBUSDT', positionAmt: 1 },
      { symbol: 'BNBUSDT', positionAmt: -1 },
    ];
    expect(kinds({ positions: twoRows })).toEqual(['unknown_position']);
    expect(kinds({ trades: [trade({})], positions: twoRows, algoOrders: [stop()] })).toEqual(['unknown_position']);

    // The stop must cover the whole position.
    const held = [{ symbol: 'BNBUSDT', positionAmt: 2.8 }];
    expect(kinds({ trades: [trade({})], positions: held, algoOrders: [stop()] })).toEqual([]);
    expect(kinds({ trades: [trade({})], positions: held, algoOrders: [stop({ quantity: 0.1 })] })).toEqual(['stop_mismatch']);
    expect(kinds({ trades: [trade({})], positions: held, algoOrders: [stop({ quantity: NaN })] })).toEqual(['stop_mismatch']);
    // A stop larger than what is left after a partial exit still covers it.
    expect(
      kinds({ trades: [trade({})], positions: [{ symbol: 'BNBUSDT', positionAmt: 1.4 }], algoOrders: [stop()] })
    ).toEqual([]);
    // The venue's close-position kind covers any quantity and counts as closing only.
    expect(
      kinds({
        trades: [trade({})],
        positions: held,
        algoOrders: [stop({ quantity: 0, reduceOnly: false, closePosition: true })],
      })
    ).toEqual([]);
    // Neither reduce-only nor close-position: it could open a position.
    expect(
      kinds({ trades: [trade({})], positions: held, algoOrders: [stop({ reduceOnly: false })] })
    ).toEqual(['stop_mismatch']);
    expect(
      kinds({ trades: [trade({})], positions: held, algoOrders: [stop({ reduceOnly: undefined })] })
    ).toEqual(['stop_mismatch']);
    // A stop on the mark price is not the stop the follower placed. A venue that reports no kind is accepted.
    expect(
      kinds({ trades: [trade({})], positions: held, algoOrders: [stop({ workingType: 'MARK_PRICE' })] })
    ).toEqual(['stop_mismatch']);
    expect(kinds({ trades: [trade({})], positions: held, algoOrders: [stop({ workingType: '' })] })).toEqual([]);
    // A row without a side is a finding, not a crash. So is a stored trigger that is missing.
    expect(
      kinds({ trades: [trade({})], positions: held, algoOrders: [stop({ side: undefined })] })
    ).toEqual(['stop_mismatch']);
    expect(
      kinds({ trades: [trade({ stopTrigger: null })], positions: held, algoOrders: [stop()] })
    ).toEqual(['stop_mismatch']);
    expect(
      kinds({ trades: [trade({})], positions: held, algoOrders: [stop({ triggerPrice: NaN })] })
    ).toEqual(['stop_mismatch']);

    // A held coin without its stop is a finding while closing too (an exit that failed), not while open.
    expect(kinds({ trades: [trade({ phase: 'closing' })], positions: held })).toEqual(['stop_missing']);
    expect(kinds({ trades: [trade({ phase: 'protected' })], positions: held })).toEqual(['stop_missing']);
    expect(kinds({ trades: [trade({ phase: 'open' })], positions: held })).toEqual([]);
    expect(kinds({ trades: [trade({ phase: 'closing' })] })).toEqual([]);

    // An entry quantity that is not a number is a finding, never a skipped check.
    expect(
      kinds({
        trades: [trade({ phase: 'open', entryQty: '2.8' as never })],
        positions: [{ symbol: 'BNBUSDT', positionAmt: 50 }],
      })
    ).toEqual(['unknown_position']);
  });

  it('26. review 2026-11-21: flatten ids never collide with trade ids, and a bracket number that is not finite is no bracket', () => {
    const a = '0f8fad5b-d9cb-469f-a165-70867728950e';
    const b = '1f8fad5b-d9cb-469f-a165-70867728950e';
    const ids = new Set<string>();
    for (const id of [a, b]) {
      ids.add(liveEntryClientId(id));
      for (let seq = 0; seq <= 9; seq++) {
        ids.add(liveExitClientId(id, seq));
        ids.add(liveStopClientId(id, seq));
      }
      for (let index = 0; index <= 99; index++) {
        ids.add(liveFlattenClientId(id, index));
      }
    }
    // 2 * (1 entry + 10 exits + 10 stops + 100 flatten ids), all different.
    expect(ids.size).toBe(242);
    for (const id of ids) {
      expect(id).toMatch(/^[.A-Z:/a-z0-9_-]{1,36}$/);
    }

    for (const patch of [{ initialLeverage: NaN }, { notionalCap: Infinity }, { maintMarginRatio: NaN }]) {
      expect(planLiveEntry({ ...baseInput(), bracket: { ...baseBracket, ...patch } })).toEqual({
        action: 'skip',
        reason: 'no_bracket',
        plan: null,
      });
    }
  });

  it('27. engine version 8: the follower follows t80x in place of t80d, and an entry of t80d is not followed', () => {
    expect(LIVE_BOOKS).toEqual(['t80x', 'pc90d', 'mt90d', 'stfd']);
  });

  it('28. engine version 8 review: a paper position whose stop was already trailed is sized on, and stopped at, its ENTRY stop', () => {
    const position = { ...basePosition, side: 'short' as const, entryPrice: 100, exitPlan: { timeStopAt: null, stopPrice: 100, trail: { unit: 1, best: 98 } } };
    const withTrail = planLiveEntry({ ...baseInput(), position } as never);
    const entryStop = planLiveEntry({ ...baseInput(), position: { ...position, exitPlan: { timeStopAt: null, stopPrice: 102 } } } as never);
    expect(withTrail).toEqual(entryStop);
    expect(withTrail.action === 'enter' && withTrail.plan.stopPrice).toBe(102);
  });
});
