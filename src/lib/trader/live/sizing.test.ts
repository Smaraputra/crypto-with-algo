// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  assertLiveSizingConfig,
  FinishedTrade,
  leverageFor,
  liquidationDistance,
  LIVE_SIZING_DEFAULTS,
  LiveSizingConfig,
  recoveryFor,
  sizeTrade,
  SizeInput,
  stopDistance,
} from './sizing';

describe('task 62: live sizing and recovery', () => {
  it('1. the defaults are the owner\'s numbers and pass the config check', () => {
    expect(LIVE_SIZING_DEFAULTS.maxLeverage).toBe(30);
    expect(LIVE_SIZING_DEFAULTS.baseMarginFraction).toBe(0.1);
    expect(LIVE_SIZING_DEFAULTS.maxMarginFraction).toBe(0.2);
    expect(LIVE_SIZING_DEFAULTS.bufferFloor).toBe(0.01);
    expect(LIVE_SIZING_DEFAULTS.bufferOfStop).toBe(0.25);
    expect(LIVE_SIZING_DEFAULTS.balanceCap).toBe(100);

    expect(() => assertLiveSizingConfig(LIVE_SIZING_DEFAULTS)).not.toThrow();
  });

  it('2. the config check refuses a leverage above 30, a margin fraction above 0.2, a thinner buffer and nonsense', () => {
    const invalidConfigs: Array<Partial<LiveSizingConfig>> = [
      { maxLeverage: 31 },
      { maxLeverage: 0 },
      { maxLeverage: 29.5 },
      { maxLeverage: NaN },
      { maxLeverage: Infinity },
      { maxLeverage: -Infinity },

      { baseMarginFraction: 0 },
      { baseMarginFraction: -0.01 },
      { baseMarginFraction: 0.25, maxMarginFraction: 0.2 },
      { baseMarginFraction: NaN },
      { baseMarginFraction: Infinity },
      { baseMarginFraction: -Infinity },

      { maxMarginFraction: 0.21 },
      { maxMarginFraction: 0 },
      { maxMarginFraction: -0.1 },
      { maxMarginFraction: NaN },
      { maxMarginFraction: Infinity },
      { maxMarginFraction: -Infinity },

      { bufferFloor: 0.009 },
      { bufferFloor: 0 },
      { bufferFloor: -0.01 },
      { bufferFloor: NaN },
      { bufferFloor: Infinity },
      { bufferFloor: -Infinity },

      { bufferOfStop: 0.24 },
      { bufferOfStop: 0 },
      { bufferOfStop: -0.1 },
      { bufferOfStop: NaN },
      { bufferOfStop: Infinity },
      { bufferOfStop: -Infinity },

      { balanceCap: 0 },
      { balanceCap: -1 },
      { balanceCap: NaN },
      { balanceCap: Infinity },
      { balanceCap: -Infinity },
    ];

    for (const patch of invalidConfigs) {
      const cfg: LiveSizingConfig = { ...LIVE_SIZING_DEFAULTS, ...patch };
      expect(() => assertLiveSizingConfig(cfg)).toThrow(RangeError);
    }
  });

  it('3. leverageFor and sizeTrade refuse to run on a bad config', () => {
    const badConfig: LiveSizingConfig = { ...LIVE_SIZING_DEFAULTS, maxLeverage: 100 };
    expect(() =>
      leverageFor(
        { stopDistance: 0.02, mmr: 0.005, bracketMaxLeverage: 75 },
        badConfig
      )
    ).toThrow(RangeError);

    const baseInput: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 98,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };
    expect(() => sizeTrade(baseInput, badConfig)).toThrow(RangeError);
  });

  it('4. stopDistance: long and short, at and through the stop, nonsense', () => {
    const longDist = stopDistance('long', 100, 98);
    expect(longDist).not.toBeNull();
    expect(longDist!).toBeCloseTo(0.02, 9);

    const shortDist = stopDistance('short', 100, 102);
    expect(shortDist).not.toBeNull();
    expect(shortDist!).toBeCloseTo(0.02, 9);

    expect(stopDistance('long', 100, 100)).toBeNull();
    expect(stopDistance('long', 100, 101)).toBeNull();
    expect(stopDistance('short', 100, 100)).toBeNull();
    expect(stopDistance('short', 100, 99)).toBeNull();

    const nonsenseValues = [NaN, 0, -1, -100, Infinity, -Infinity];
    for (const v of nonsenseValues) {
      expect(stopDistance('long', v, 98)).toBeNull();
      expect(stopDistance('long', 100, v)).toBeNull();
      expect(stopDistance('short', v, 102)).toBeNull();
      expect(stopDistance('short', 100, v)).toBeNull();
    }
  });

  it('5. liquidationDistance uses the short form', () => {
    const d1 = liquidationDistance(30, 0.004);
    expect(d1).not.toBeNull();
    expect(d1!).toBeCloseTo(0.029216467463479416, 9);

    const d2 = liquidationDistance(1, 0.01);
    expect(d2).not.toBeNull();
    expect(d2!).toBeCloseTo(0.9801980198019802, 9);

    expect(liquidationDistance(0.5, 0.004)).toBeNull();
    expect(liquidationDistance(30, 1)).toBeNull();
    expect(liquidationDistance(30, -0.1)).toBeNull();
    expect(liquidationDistance(NaN, 0.004)).toBeNull();
    expect(liquidationDistance(30, NaN)).toBeNull();
    expect(liquidationDistance(200, 0.005)).toBeNull();
  });

  it('6. leverageFor: the table of worked values', () => {
    const table = [
      { stopDistance: 0.0192, mmr: 0.004, bracketMaxLeverage: 125, buffer: 0.01, required: 0.0292, leverage: 30 },
      { stopDistance: 0.0201, mmr: 0.005, bracketMaxLeverage: 75, buffer: 0.01, required: 0.0301, leverage: 28 },
      { stopDistance: 0.026, mmr: 0.005, bracketMaxLeverage: 100, buffer: 0.01, required: 0.036, leverage: 24 },
      { stopDistance: 0.0306, mmr: 0.005, bracketMaxLeverage: 100, buffer: 0.01, required: 0.0406, leverage: 21 },
      { stopDistance: 0.042, mmr: 0.005, bracketMaxLeverage: 75, buffer: 0.0105, required: 0.0525, leverage: 17 },
      { stopDistance: 0.10, mmr: 0.01, bracketMaxLeverage: 50, buffer: 0.025, required: 0.125, leverage: 7 },
      { stopDistance: 0.25, mmr: 0.01, bracketMaxLeverage: 50, buffer: 0.0625, required: 0.3125, leverage: 3 },
      { stopDistance: 0.005, mmr: 0.004, bracketMaxLeverage: 125, buffer: 0.01, required: 0.015, leverage: 30 },
      { stopDistance: 0.0192, mmr: 0.004, bracketMaxLeverage: 20, buffer: 0.01, required: 0.0292, leverage: 20 },
      { stopDistance: 0.0192, mmr: 0.004, bracketMaxLeverage: 20.9, buffer: 0.01, required: 0.0292, leverage: 20 },
    ];

    for (const row of table) {
      const res = leverageFor({
        stopDistance: row.stopDistance,
        mmr: row.mmr,
        bracketMaxLeverage: row.bracketMaxLeverage,
      });
      expect(res.ok).toBe(true);
      if (res.ok) {
        expect(res.leverage).toBe(row.leverage);
        expect(res.buffer).toBeCloseTo(row.buffer, 9);
        expect(res.required).toBeCloseTo(row.required, 9);
      }
    }

    const refused = leverageFor({
      stopDistance: 0.9,
      mmr: 0.5,
      bracketMaxLeverage: 125,
    });
    expect(refused).toEqual({ ok: false, reason: 'stop_too_wide' });
  });

  it('7. leverageFor: the leverage it gives always leaves the liquidation distance at or beyond required, and one more would not', () => {
    const stopRows = [
      { stopDistance: 0.0201, mmr: 0.005, bracketMaxLeverage: 75 },
      { stopDistance: 0.026, mmr: 0.005, bracketMaxLeverage: 100 },
      { stopDistance: 0.0306, mmr: 0.005, bracketMaxLeverage: 100 },
      { stopDistance: 0.042, mmr: 0.005, bracketMaxLeverage: 75 },
      { stopDistance: 0.10, mmr: 0.01, bracketMaxLeverage: 50 },
      { stopDistance: 0.25, mmr: 0.01, bracketMaxLeverage: 50 },
    ];

    for (const row of stopRows) {
      const res = leverageFor(row);
      expect(res.ok).toBe(true);
      if (res.ok) {
        const atLeverage = liquidationDistance(res.leverage, row.mmr);
        expect(atLeverage).not.toBeNull();
        expect(atLeverage!).toBeGreaterThanOrEqual(res.required);

        const atPlusOne = liquidationDistance(res.leverage + 1, row.mmr);
        expect(atPlusOne).not.toBeNull();
        expect(atPlusOne!).toBeLessThan(res.required);
      }
    }
  });

  it('8. leverageFor: bad input', () => {
    const badStopDistances = [0, -0.01, 1, NaN];
    for (const stopDist of badStopDistances) {
      expect(
        leverageFor({ stopDistance: stopDist, mmr: 0.005, bracketMaxLeverage: 75 })
      ).toEqual({ ok: false, reason: 'bad_input' });
    }

    const badMmrs = [-0.001, 1, NaN];
    for (const mmr of badMmrs) {
      expect(
        leverageFor({ stopDistance: 0.02, mmr, bracketMaxLeverage: 75 })
      ).toEqual({ ok: false, reason: 'bad_input' });
    }

    const badBrackets = [0.9, NaN];
    for (const bracketMaxLeverage of badBrackets) {
      expect(
        leverageFor({ stopDistance: 0.02, mmr: 0.005, bracketMaxLeverage })
      ).toEqual({ ok: false, reason: 'bad_input' });
    }
  });

  it('9. sizeTrade: a base long and the same short (cases A and B)', () => {
    const caseA: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 98,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };

    const resA = sizeTrade(caseA);
    expect(resA.ok).toBe(true);
    if (resA.ok) {
      expect(resA.plan.stopDistance).toBeCloseTo(0.02, 9);
      expect(resA.plan.buffer).toBeCloseTo(0.01, 9);
      expect(resA.plan.required).toBeCloseTo(0.03, 9);
      expect(resA.plan.leverage).toBe(28);
      expect(resA.plan.sizingBalance).toBeCloseTo(100, 9);
      expect(resA.plan.baseMargin).toBeCloseTo(10, 9);
      expect(resA.plan.recoveryNotional).toBeCloseTo(0, 9);
      expect(resA.plan.margin).toBeCloseTo(10, 9);
      expect(resA.plan.capped).toBe(false);
      expect(resA.plan.notional).toBeCloseTo(280, 9);
      expect(resA.plan.qty).toBe(2.8);
      expect(resA.plan.qtyNotional).toBeCloseTo(280, 9);
    }

    const caseB: SizeInput = {
      ...caseA,
      side: 'short',
      stop: 102,
    };

    const resB = sizeTrade(caseB);
    expect(resB.ok).toBe(true);
    if (resB.ok && resA.ok) {
      expect(resB.plan.stopDistance).toBeCloseTo(resA.plan.stopDistance, 9);
      expect(resB.plan.buffer).toBeCloseTo(resA.plan.buffer, 9);
      expect(resB.plan.required).toBeCloseTo(resA.plan.required, 9);
      expect(resB.plan.leverage).toBe(resA.plan.leverage);
      expect(resB.plan.sizingBalance).toBeCloseTo(resA.plan.sizingBalance, 9);
      expect(resB.plan.baseMargin).toBeCloseTo(resA.plan.baseMargin, 9);
      expect(resB.plan.recoveryNotional).toBeCloseTo(resA.plan.recoveryNotional, 9);
      expect(resB.plan.margin).toBeCloseTo(resA.plan.margin, 9);
      expect(resB.plan.capped).toBe(resA.plan.capped);
      expect(resB.plan.notional).toBeCloseTo(resA.plan.notional, 9);
      expect(resB.plan.qty).toBe(resA.plan.qty);
      expect(resB.plan.qtyNotional).toBeCloseTo(resA.plan.qtyNotional, 9);
    }
  });

  it('10. sizeTrade: recovery adds loss / stopDistance of notional (case C) and is cut at 20% of the sizing balance (case D)', () => {
    const caseA: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 98,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };

    const caseC: SizeInput = {
      ...caseA,
      recoveryLoss: 2.8,
    };
    const resC = sizeTrade(caseC);
    expect(resC.ok).toBe(true);
    if (resC.ok) {
      expect(resC.plan.stopDistance).toBeCloseTo(0.02, 9);
      expect(resC.plan.buffer).toBeCloseTo(0.01, 9);
      expect(resC.plan.required).toBeCloseTo(0.03, 9);
      expect(resC.plan.leverage).toBe(28);
      expect(resC.plan.sizingBalance).toBeCloseTo(100, 9);
      expect(resC.plan.baseMargin).toBeCloseTo(10, 9);
      expect(resC.plan.recoveryNotional).toBeCloseTo(140, 9);
      expect(resC.plan.margin).toBeCloseTo(15, 9);
      expect(resC.plan.capped).toBe(false);
      expect(resC.plan.notional).toBeCloseTo(420, 9);
      expect(resC.plan.qty).toBe(4.2);
      expect(resC.plan.qtyNotional).toBeCloseTo(420, 9);
    }

    const caseD: SizeInput = {
      ...caseA,
      recoveryLoss: 6,
    };
    const resD = sizeTrade(caseD);
    expect(resD.ok).toBe(true);
    if (resD.ok) {
      expect(resD.plan.stopDistance).toBeCloseTo(0.02, 9);
      expect(resD.plan.buffer).toBeCloseTo(0.01, 9);
      expect(resD.plan.required).toBeCloseTo(0.03, 9);
      expect(resD.plan.leverage).toBe(28);
      expect(resD.plan.sizingBalance).toBeCloseTo(100, 9);
      expect(resD.plan.baseMargin).toBeCloseTo(10, 9);
      expect(resD.plan.recoveryNotional).toBeCloseTo(300, 9);
      expect(resD.plan.margin).toBeCloseTo(20, 9);
      expect(resD.plan.capped).toBe(true);
      expect(resD.plan.notional).toBeCloseTo(560, 9);
      expect(resD.plan.qty).toBe(5.6);
      expect(resD.plan.qtyNotional).toBeCloseTo(560, 9);
    }
  });

  it('11. sizeTrade: the sizing balance is the smaller of the available balance and the cap less margin in use (cases E and F)', () => {
    const caseA: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 98,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };

    const caseE: SizeInput = {
      ...caseA,
      availableBalance: 5000,
      marginInUse: 30,
    };
    const resE = sizeTrade(caseE);
    expect(resE.ok).toBe(true);
    if (resE.ok) {
      expect(resE.plan.sizingBalance).toBeCloseTo(70, 9);
      expect(resE.plan.baseMargin).toBeCloseTo(7, 9);
      expect(resE.plan.margin).toBeCloseTo(7, 9);
      expect(resE.plan.notional).toBeCloseTo(196, 9);
      expect(resE.plan.qty).toBe(1.96);
    }

    const caseF: SizeInput = {
      ...caseA,
      availableBalance: 40,
      marginInUse: 0,
    };
    const resF = sizeTrade(caseF);
    expect(resF.ok).toBe(true);
    if (resF.ok) {
      expect(resF.plan.sizingBalance).toBeCloseTo(40, 9);
      expect(resF.plan.baseMargin).toBeCloseTo(4, 9);
      expect(resF.plan.margin).toBeCloseTo(4, 9);
      expect(resF.plan.notional).toBeCloseTo(112, 9);
      expect(resF.plan.qty).toBe(1.12);
    }
  });

  it('12. sizeTrade: quantity is rounded down to the step, never up (case G)', () => {
    const caseG: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 98,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.3,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };

    const resG = sizeTrade(caseG);
    expect(resG.ok).toBe(true);
    if (resG.ok) {
      expect(resG.plan.qty).toBe(2.7);
      expect(resG.plan.qtyNotional).toBeCloseTo(270, 9);
    }
  });

  it('13. sizeTrade: refusals in order (cases H, I, J, K) and the exact limits pass', () => {
    const caseA: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 98,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };

    // Case H: no_balance
    expect(sizeTrade({ ...caseA, marginInUse: 100 })).toEqual({ ok: false, reason: 'no_balance' });
    expect(sizeTrade({ ...caseA, marginInUse: 130 })).toEqual({ ok: false, reason: 'no_balance' });
    expect(sizeTrade({ ...caseA, availableBalance: 0 })).toEqual({ ok: false, reason: 'no_balance' });

    // Case I: below_min_qty & below_min_notional
    expect(sizeTrade({ ...caseA, minQty: 3 })).toEqual({ ok: false, reason: 'below_min_qty' });
    expect(sizeTrade({ ...caseA, minQty: 2.8 }).ok).toBe(true);

    expect(sizeTrade({ ...caseA, minNotional: 281 })).toEqual({ ok: false, reason: 'below_min_notional' });
    expect(sizeTrade({ ...caseA, minNotional: 280 }).ok).toBe(true);

    // Case J: over_bracket
    expect(sizeTrade({ ...caseA, bracketNotionalCap: 279 })).toEqual({ ok: false, reason: 'over_bracket' });
    expect(sizeTrade({ ...caseA, bracketNotionalCap: 280 }).ok).toBe(true);

    // Case K: through_stop
    expect(sizeTrade({ ...caseA, side: 'long', touch: 100, stop: 100 })).toEqual({ ok: false, reason: 'through_stop' });
    expect(sizeTrade({ ...caseA, side: 'long', touch: 100, stop: 101 })).toEqual({ ok: false, reason: 'through_stop' });
    expect(sizeTrade({ ...caseA, side: 'short', touch: 100, stop: 100 })).toEqual({ ok: false, reason: 'through_stop' });
    expect(sizeTrade({ ...caseA, side: 'short', touch: 100, stop: 99 })).toEqual({ ok: false, reason: 'through_stop' });

    // Order of refusals: through_stop before no_balance
    expect(
      sizeTrade({ ...caseA, side: 'long', touch: 100, stop: 100, availableBalance: 0 })
    ).toEqual({ ok: false, reason: 'through_stop' });
  });

  it('14. sizeTrade: bad input', () => {
    const base: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 98,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };

    const numericFields: Array<keyof SizeInput> = [
      'touch',
      'stop',
      'availableBalance',
      'marginInUse',
      'mmr',
      'bracketMaxLeverage',
      'bracketNotionalCap',
      'stepSize',
      'minQty',
      'minNotional',
    ];

    for (const field of numericFields) {
      expect(sizeTrade({ ...base, [field]: NaN })).toEqual({ ok: false, reason: 'bad_input' });
    }

    expect(sizeTrade({ ...base, recoveryLoss: 0 })).toEqual({ ok: false, reason: 'bad_input' });
    expect(sizeTrade({ ...base, recoveryLoss: -1 })).toEqual({ ok: false, reason: 'bad_input' });
    expect(sizeTrade({ ...base, touch: 0 })).toEqual({ ok: false, reason: 'bad_input' });
  });

  it('15. sizeTrade: the margin is never above 20% of the sizing balance and the leverage never above 30, whatever the loss', () => {
    const base: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 98,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };

    const losses = [1, 10, 100, 1e6];
    const stops = [99.9, 99, 98, 95, 90];

    for (const loss of losses) {
      for (const stop of stops) {
        const res = sizeTrade({ ...base, recoveryLoss: loss, stop });
        if (res.ok) {
          expect(res.plan.margin).toBeLessThanOrEqual(0.2 * res.plan.sizingBalance + 1e-9);
          expect(res.plan.leverage).toBeLessThanOrEqual(30);
          expect(res.plan.qtyNotional).toBeLessThanOrEqual(
            res.plan.margin * res.plan.leverage + 1e-9
          );
        }
      }
    }
  });

  it('16. recoveryFor: the sequences', () => {
    expect(recoveryFor([])).toBeNull();

    expect(recoveryFor([{ tradeId: 't1', closeSeq: 1, result: 1, wasRecovery: false }])).toBeNull();

    expect(
      recoveryFor([{ tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false }])
    ).toEqual({ fromTradeId: 't1', loss: 2 });

    expect(recoveryFor([{ tradeId: 't1', closeSeq: 1, result: 0, wasRecovery: false }])).toBeNull();

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false },
        { tradeId: 't2', closeSeq: 2, result: -3, wasRecovery: true },
      ])
    ).toBeNull();

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false },
        { tradeId: 't2', closeSeq: 2, result: -3, wasRecovery: true },
        { tradeId: 't3', closeSeq: 3, result: -1, wasRecovery: false },
      ])
    ).toBeNull();

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false },
        { tradeId: 't2', closeSeq: 2, result: -3, wasRecovery: true },
        { tradeId: 't3', closeSeq: 3, result: 1, wasRecovery: false },
        { tradeId: 't4', closeSeq: 4, result: -4, wasRecovery: false },
      ])
    ).toEqual({ fromTradeId: 't4', loss: 4 });

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false },
        { tradeId: 't2', closeSeq: 2, result: 5, wasRecovery: true },
      ])
    ).toBeNull();

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false },
        { tradeId: 't2', closeSeq: 2, result: 5, wasRecovery: true },
        { tradeId: 't3', closeSeq: 3, result: -1, wasRecovery: false },
      ])
    ).toEqual({ fromTradeId: 't3', loss: 1 });

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: 1, wasRecovery: false },
        { tradeId: 't2', closeSeq: 2, result: -2, wasRecovery: false },
      ])
    ).toEqual({ fromTradeId: 't2', loss: 2 });

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: 0, wasRecovery: false },
        { tradeId: 't2', closeSeq: 2, result: -2, wasRecovery: false },
      ])
    ).toEqual({ fromTradeId: 't2', loss: 2 });

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: -1, wasRecovery: false },
        { tradeId: 't2', closeSeq: 2, result: -2, wasRecovery: false },
      ])
    ).toBeNull();
  });

  it('17. recoveryFor: order of the input does not matter, the input is not changed, and an unreadable history gives null', () => {
    const list: FinishedTrade[] = [
      { tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false },
      { tradeId: 't2', closeSeq: 2, result: -3, wasRecovery: true },
      { tradeId: 't3', closeSeq: 3, result: 1, wasRecovery: false },
      { tradeId: 't4', closeSeq: 4, result: -4, wasRecovery: false },
    ];
    const shuffled: FinishedTrade[] = [list[2], list[0], list[3], list[1]];

    const expected = { fromTradeId: 't4', loss: 4 };
    expect(recoveryFor(list)).toEqual(expected);
    expect(recoveryFor(shuffled)).toEqual(expected);

    const frozen = Object.freeze([
      Object.freeze({ tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false }),
    ]);
    expect(() => recoveryFor(frozen)).not.toThrow();
    expect(recoveryFor(frozen)).toEqual({ fromTradeId: 't1', loss: 2 });

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: NaN, result: -2, wasRecovery: false },
      ])
    ).toBeNull();

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: NaN, wasRecovery: false },
      ])
    ).toBeNull();

    expect(
      recoveryFor([
        { tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: false },
        { tradeId: 't2', closeSeq: 1, result: -3, wasRecovery: false },
      ])
    ).toBeNull();

    // A row that does not say whether it was a recovery trade never adds size.
    expect(
      recoveryFor([{ tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: undefined as never }])
    ).toBeNull();
    expect(
      recoveryFor([{ tradeId: 't1', closeSeq: 1, result: -2, wasRecovery: 'false' as never }])
    ).toBeNull();
  });

  it('18. review additions: the (1 + mmr) term, a margin exactly at the cap, a tied closeSeq, and the config check before any refusal', () => {
    // required = 0.02492 + 0.01 = 0.03492. 1 / (0.005 + 0.03492 * 1.005) = 24.94, so 24.
    // Without the (1 + mmr) term it would be 1 / 0.03992 = 25.05, so 25, whose liquidation
    // distance (1 / 25 - 0.005) / 1.005 = 0.034826 is INSIDE the required 0.03492.
    const edge = leverageFor({ stopDistance: 0.02492, mmr: 0.005, bracketMaxLeverage: 125 });
    expect(edge.ok).toBe(true);
    if (edge.ok) {
      expect(edge.leverage).toBe(24);
      expect(edge.required).toBeCloseTo(0.03492, 9);
      expect(liquidationDistance(24, 0.005)!).toBeGreaterThanOrEqual(edge.required);
      expect(liquidationDistance(25, 0.005)!).toBeLessThan(edge.required);
    }

    // Stop distance 0.25 gives leverage 3 (1 / (0.005 + 0.3125 * 1.005) = 3.13). A loss of 7.5
    // adds 7.5 / 0.25 = 30 of notional, so wanted = 10 + 30 / 3 = 20, exactly the cap of 20.
    const atCap = sizeTrade({
      side: 'long',
      touch: 100,
      stop: 75,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: 7.5,
    });
    expect(atCap.ok).toBe(true);
    if (atCap.ok) {
      expect(atCap.plan.leverage).toBe(3);
      expect(atCap.plan.recoveryNotional).toBe(30);
      expect(atCap.plan.margin).toBe(20);
      expect(atCap.plan.capped).toBe(false);
      expect(atCap.plan.notional).toBe(60);
      expect(atCap.plan.qty).toBe(0.6);
    }

    // A tied closeSeq is an unreadable order of finishing, in either input order, also when one
    // reading of the tie would allow a recovery.
    const win: FinishedTrade = { tradeId: 'w', closeSeq: 5, result: 1, wasRecovery: false };
    const loss: FinishedTrade = { tradeId: 'l', closeSeq: 5, result: -2, wasRecovery: false };
    expect(recoveryFor([win, loss])).toBeNull();
    expect(recoveryFor([loss, win])).toBeNull();

    // A bad config throws before sizeTrade answers anything, also for an input it would refuse.
    const badConfig: LiveSizingConfig = { ...LIVE_SIZING_DEFAULTS, maxMarginFraction: 0.5 };
    const through: SizeInput = {
      side: 'long',
      touch: 100,
      stop: 101,
      availableBalance: 100,
      marginInUse: 0,
      mmr: 0.005,
      bracketMaxLeverage: 75,
      bracketNotionalCap: 50000,
      stepSize: 0.01,
      minQty: 0.01,
      minNotional: 5,
      recoveryLoss: null,
    };
    expect(() => sizeTrade(through, badConfig)).toThrow(RangeError);
    expect(() => sizeTrade({ ...through, touch: NaN }, badConfig)).toThrow(RangeError);
  });
});
