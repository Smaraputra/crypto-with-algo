import { describe, expect, it } from 'vitest';
import { viewParams } from '../../../scripts/research/pilot-p1';
import { CONTROL_RULE, type RuleOpenPosition } from './rules';
import {
  MT90D_RULE,
  P1A_RULE,
  PC90D_RULE,
  T80D_RULE,
  T80E_RULE,
  T80T_RULE,
  T80X_RULE,
  T80_RULE,
  tailEntries,
  tailReasonText,
  type TailRuleConfig,
  type TailRuleReading,
} from './rules-tail';
import { P1A_TAIL_PARAMS } from './seed-plan';

describe('trader rules: tail rule', () => {
  const BAR = 14_400_000;
  const barT = Date.UTC(2026, 10, 17, 0);
  const barClose = barT + BAR;

  const SMALL: TailRuleConfig = {
    ...P1A_RULE,
    lookbackBars: 4,
    minReadings: 2,
    upperQ: 0.75,
    lowerQ: 0.25,
  };

  /**
   * Helper returning rows for the bars right before barT.
   * The last value is the bar at barT - BAR.
   */
  function hist(values: readonly number[]): Array<{ barT: number; value: number }> {
    return values.map((val, idx) => ({
      barT: barT - (values.length - idx) * BAR,
      value: val,
    }));
  }

  it("1. P1A_RULE is the registered rule: kind 'tail', ruleId 'p1a-trend-tail-perp-4h', book 'p1a', interval '4h', reading 'trend', maxEntryDelayMs 600_000, and its lookbackBars, minReadings, upperQ, lowerQ, holdBars and sizeFraction equal lookbackBars, minBars, upperQ, lowerQ, holdBars and sizeFraction of viewParams('P1-A', 'base'), whose mode is 'tail'. They also equal P1A_TAIL_PARAMS of ./seed-plan. holdBars, sizeFraction and maxEntryDelayMs equal the control rule's (CONTROL_RULE).", () => {
    expect(P1A_RULE.kind).toBe('tail');
    expect(P1A_RULE.ruleId).toBe('p1a-trend-tail-perp-4h');
    expect(P1A_RULE.book).toBe('p1a');
    expect(P1A_RULE.interval).toBe('4h');
    expect(P1A_RULE.reading).toBe('trend');
    expect(P1A_RULE.maxEntryDelayMs).toBe(600_000);

    const baseParams = viewParams('P1-A', 'base');
    expect(baseParams.mode).toBe('tail');
    expect(P1A_RULE.lookbackBars).toBe(baseParams.lookbackBars);
    expect(P1A_RULE.minReadings).toBe(baseParams.minBars);
    expect(P1A_RULE.upperQ).toBe(baseParams.upperQ);
    expect(P1A_RULE.lowerQ).toBe(baseParams.lowerQ);
    expect(P1A_RULE.holdBars).toBe(baseParams.holdBars);
    expect(P1A_RULE.sizeFraction).toBe(baseParams.sizeFraction);

    expect(P1A_RULE.lookbackBars).toBe(P1A_TAIL_PARAMS.lookbackBars);
    expect(P1A_RULE.minReadings).toBe(P1A_TAIL_PARAMS.minReadings);
    expect(P1A_RULE.upperQ).toBe(P1A_TAIL_PARAMS.upperQ);
    expect(P1A_RULE.lowerQ).toBe(P1A_TAIL_PARAMS.lowerQ);
    expect(P1A_RULE.holdBars).toBe(P1A_TAIL_PARAMS.holdBars);

    expect(P1A_RULE.holdBars).toBe(CONTROL_RULE.holdBars);
    expect(P1A_RULE.sizeFraction).toBe(CONTROL_RULE.sizeFraction);
    expect(P1A_RULE.maxEntryDelayMs).toBe(CONTROL_RULE.maxEntryDelayMs);
  });

  it('2. A long and a short, whole intents (toEqual): with history [1, 2, 3, 4, 5] a reading of 6 gives one long intent with score 6, timeStopAt barClose + 4 * BAR, signalBarT barT, orderType \'market\', ruleId of the config and the reason v8 trend on perp 4h bars 6.00 above its 0.7-day 75th percentile 4.25 (4 bars of 4 hours are 0.666 days, one decimal). With history [-1, -2, -3, -4, -5] a reading of -6 gives one short intent whose reason is v8 trend on perp 4h bars -6.00 below its 0.7-day 25th percentile -4.25.', () => {
    // Window calculation worked out by hand:
    // Window 1: values [1, 2, 3, 4, 5], lookbackBars 4 -> last 4 values [2, 3, 4, 5].
    // upper = 4 * (1 - 0.25) + 5 * 0.25 = 4.25
    // lower = 2 * (1 - 0.75) + 3 * 0.75 = 2.75
    //
    // Window 2: values [-1, -2, -3, -4, -5], lookbackBars 4 -> last 4 values [-2, -3, -4, -5].
    // Sorted ascending: [-5, -4, -3, -2], length n = 4.
    // lower (q = 0.25): idx = 0.25 * 3 = 0.75, lo = 0 (-5), hi = 1 (-4), frac = 0.75.
    // lower = -5 * (1 - 0.75) + -4 * 0.75 = -1.25 - 3.0 = -4.25.
    // upper (q = 0.75): idx = 0.75 * 3 = 2.25, lo = 2 (-3), hi = 3 (-2), frac = 0.25.
    // upper = -3 * (1 - 0.25) + -2 * 0.25 = -2.25 - 0.5 = -2.75.
    // Reading -6 is below lower (-4.25) and below 0 -> short signal.
    // 4 bars of 4 hours = 16 hours = 16 / 24 = 0.666... days -> "0.7" days.
    const readings: TailRuleReading[] = [
      {
        symbol: 'BTCUSDT',
        barT,
        reading: 6,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'ETHUSDT',
        barT,
        reading: -6,
        history: hist([-1, -2, -3, -4, -5]),
      },
    ];

    const decision = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decision.intents).toHaveLength(2);
    expect(decision.intents[0]).toEqual({
      kind: 'enter',
      ruleId: SMALL.ruleId,
      symbol: 'BTCUSDT',
      side: 'long',
      orderType: 'market',
      signalBarT: barT,
      score: 6,
      timeStopAt: barClose + 4 * BAR,
      reason: 'v8 trend on perp 4h bars 6.00 above its 0.7-day 75th percentile 4.25',
    });
    expect(decision.intents[1]).toEqual({
      kind: 'enter',
      ruleId: SMALL.ruleId,
      symbol: 'ETHUSDT',
      side: 'short',
      orderType: 'market',
      signalBarT: barT,
      score: -6,
      timeStopAt: barClose + 4 * BAR,
      reason: 'v8 trend on perp 4h bars -6.00 below its 0.7-day 25th percentile -4.25',
    });
  });

  it('3. The detail row of each of those two coins is exactly { symbol, reading, upper, lower, readingsUsed: 4, fromBarT: barT - 4 * BAR, toBarT: barT - BAR }.', () => {
    const readings: TailRuleReading[] = [
      {
        symbol: 'BTCUSDT',
        barT,
        reading: 6,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'ETHUSDT',
        barT,
        reading: -6,
        history: hist([-1, -2, -3, -4, -5]),
      },
    ];

    const decision = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decision.detail).toEqual([
      {
        symbol: 'BTCUSDT',
        reading: 6,
        upper: 4.25,
        lower: 2.75,
        readingsUsed: 4,
        fromBarT: barT - 4 * BAR,
        toBarT: barT - BAR,
      },
      {
        symbol: 'ETHUSDT',
        reading: -6,
        upper: -2.75,
        lower: -4.25,
        readingsUsed: 4,
        fromBarT: barT - 4 * BAR,
        toBarT: barT - BAR,
      },
    ]);
  });

  it('4. Strict cutoffs and the zero floor: a reading exactly on the upper cutoff (4.25) is inside_cutoffs. A reading above the upper cutoff that is not above 0 is inside_cutoffs (history [-9, -8, -7, -6], reading -1). A reading below the lower cutoff that is not below 0 is inside_cutoffs (history [6, 7, 8, 9], reading 1). A reading between the cutoffs is inside_cutoffs. Each skip row carries the reading as score.', () => {
    const readings: TailRuleReading[] = [
      {
        symbol: 'COIN_ON_UPPER',
        barT,
        reading: 4.25,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'COIN_ABOVE_UPPER_NOT_ABOVE_ZERO',
        barT,
        reading: -1,
        // Sorted ascending: [-9, -8, -7, -6]. upperQ 0.75: idx 2.25 -> lo -7, hi -6 -> upper = -6.75.
        // -1 > -6.75, but -1 is not > 0.
        history: hist([-9, -8, -7, -6]),
      },
      {
        symbol: 'COIN_BELOW_LOWER_NOT_BELOW_ZERO',
        barT,
        reading: 1,
        // Sorted ascending: [6, 7, 8, 9]. lowerQ 0.25: idx 0.75 -> lo 6, hi 7 -> lower = 6.25.
        // 1 < 6.25, but 1 is not < 0.
        history: hist([6, 7, 8, 9]),
      },
      {
        symbol: 'COIN_BETWEEN_CUTOFFS',
        barT,
        reading: 3.5,
        // cutoffs [2.75, 4.25]
        history: hist([1, 2, 3, 4, 5]),
      },
    ];

    const decision = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decision.intents).toHaveLength(0);
    expect(decision.skips).toEqual([
      { symbol: 'COIN_ON_UPPER', reason: 'inside_cutoffs', score: 4.25 },
      { symbol: 'COIN_ABOVE_UPPER_NOT_ABOVE_ZERO', reason: 'inside_cutoffs', score: -1 },
      { symbol: 'COIN_BELOW_LOWER_NOT_BELOW_ZERO', reason: 'inside_cutoffs', score: 1 },
      { symbol: 'COIN_BETWEEN_CUTOFFS', reason: 'inside_cutoffs', score: 3.5 },
    ]);
  });

  it('5. short_history: a history with one usable reading (minReadings 2) is skipped with that reason even for an extreme reading, and its detail row has upper: null, lower: null, readingsUsed: 1. With exactly 2 usable readings it decides.', () => {
    const singleReading: TailRuleReading[] = [
      {
        symbol: 'SHORT_COIN',
        barT,
        reading: 100,
        history: [{ barT: barT - BAR, value: 5 }],
      },
    ];

    const decision1 = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings: singleReading,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decision1.intents).toHaveLength(0);
    expect(decision1.skips).toEqual([
      { symbol: 'SHORT_COIN', reason: 'short_history', score: 100 },
    ]);
    expect(decision1.detail).toEqual([
      {
        symbol: 'SHORT_COIN',
        reading: 100,
        upper: null,
        lower: null,
        readingsUsed: 1,
        fromBarT: barT - 4 * BAR,
        toBarT: barT - BAR,
      },
    ]);

    // With exactly 2 usable readings it decides:
    const twoReadings: TailRuleReading[] = [
      {
        symbol: 'ENOUGH_COIN',
        barT,
        reading: 100,
        history: [
          { barT: barT - 2 * BAR, value: 1 },
          { barT: barT - BAR, value: 2 },
        ],
      },
    ];

    const decision2 = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings: twoReadings,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decision2.intents).toHaveLength(1);
    expect(decision2.intents[0].symbol).toBe('ENOUGH_COIN');
    expect(decision2.skips).toHaveLength(0);
    expect(decision2.detail[0].readingsUsed).toBe(2);
    expect(decision2.detail[0].upper).not.toBeNull();
    expect(decision2.detail[0].lower).not.toBeNull();
  });

  it("6. The signal bar's own reading and later bars are not in the window: a history that also holds rows at barT and barT + BAR with extreme values gives the same cutoffs as without them.", () => {
    const cleanReading: TailRuleReading[] = [
      {
        symbol: 'BTCUSDT',
        barT,
        reading: 6,
        history: hist([1, 2, 3, 4, 5]),
      },
    ];

    const contaminatedReading: TailRuleReading[] = [
      {
        symbol: 'BTCUSDT',
        barT,
        reading: 6,
        history: [
          ...hist([1, 2, 3, 4, 5]),
          { barT, value: 999_999 },
          { barT: barT + BAR, value: 999_999 },
        ],
      },
    ];

    const decClean = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings: cleanReading,
      open: [],
      pendingEntrySymbols: [],
    });

    const decContaminated = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings: contaminatedReading,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(decContaminated.detail).toEqual(decClean.detail);
    expect(decContaminated.intents).toEqual(decClean.intents);
    expect(decContaminated.skips).toEqual(decClean.skips);
  });

  it('7. The other skips, in the order of the checks: a row of another bar is wrong_bar and has no detail row. A null reading and a NaN reading are no_score with score: null and a detail row whose reading is null. An open position gives position_open and a pending entry gives entry_pending, each also when the reading would signal. A coin that is open AND has too short a history is position_open (the order of the checks). A symbol given twice is decided once, by its first row.', () => {
    const readings: TailRuleReading[] = [
      {
        symbol: 'WRONG_BAR_COIN',
        barT: barT - BAR,
        reading: 50,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'NULL_SCORE_COIN',
        barT,
        reading: null,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'NAN_SCORE_COIN',
        barT,
        reading: NaN,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'OPEN_COIN',
        barT,
        reading: 6,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'PENDING_COIN',
        barT,
        reading: 6,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'OPEN_AND_SHORT_HIST_COIN',
        barT,
        reading: 6,
        history: [{ barT: barT - BAR, value: 5 }],
      },
      {
        symbol: 'DUPE_COIN',
        barT,
        reading: 6,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'DUPE_COIN',
        barT,
        reading: -6,
        history: hist([1, 2, 3, 4, 5]),
      },
    ];

    const openPositions: RuleOpenPosition[] = [
      {
        positionId: 'pos-1',
        symbol: 'OPEN_COIN',
        side: 'long',
        timeStopAt: barClose + 4 * BAR,
        exitPending: false,
      },
      {
        positionId: 'pos-2',
        symbol: 'OPEN_AND_SHORT_HIST_COIN',
        side: 'short',
        timeStopAt: barClose + 4 * BAR,
        exitPending: false,
      },
    ];

    const pendingEntrySymbols = ['PENDING_COIN'];

    const decision = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings,
      open: openPositions,
      pendingEntrySymbols,
    });

    // DUPE_COIN produces 1 long intent from its first row
    expect(decision.intents).toHaveLength(1);
    expect(decision.intents[0].symbol).toBe('DUPE_COIN');
    expect(decision.intents[0].side).toBe('long');

    // Skips in check order
    expect(decision.skips).toEqual([
      { symbol: 'WRONG_BAR_COIN', reason: 'wrong_bar', score: 50 },
      { symbol: 'NULL_SCORE_COIN', reason: 'no_score', score: null },
      { symbol: 'NAN_SCORE_COIN', reason: 'no_score', score: null },
      { symbol: 'OPEN_COIN', reason: 'position_open', score: 6 },
      { symbol: 'PENDING_COIN', reason: 'entry_pending', score: 6 },
      { symbol: 'OPEN_AND_SHORT_HIST_COIN', reason: 'position_open', score: 6 },
    ]);

    // Detail rows: WRONG_BAR_COIN has no detail row.
    // DUPE_COIN is present once.
    const detailSymbols = decision.detail.map((d) => d.symbol);
    expect(detailSymbols).toEqual([
      'NULL_SCORE_COIN',
      'NAN_SCORE_COIN',
      'OPEN_COIN',
      'PENDING_COIN',
      'OPEN_AND_SHORT_HIST_COIN',
      'DUPE_COIN',
    ]);
    expect(decision.detail.find((d) => d.symbol === 'NULL_SCORE_COIN')?.reading).toBeNull();
    expect(decision.detail.find((d) => d.symbol === 'NAN_SCORE_COIN')?.reading).toBeNull();
  });

  it('8. Lateness, as the control rule: at now = barClose + maxEntryDelayMs it decides, one millisecond later every row is late and detail is [], and at now = barClose - 1 every row is late.', () => {
    const readings: TailRuleReading[] = [
      {
        symbol: 'BTCUSDT',
        barT,
        reading: 6,
        history: hist([1, 2, 3, 4, 5]),
      },
    ];

    // At now = barClose + maxEntryDelayMs: decides
    const decExact = tailEntries({
      config: SMALL,
      barT,
      now: barClose + SMALL.maxEntryDelayMs,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(decExact.intents).toHaveLength(1);
    expect(decExact.skips).toHaveLength(0);
    expect(decExact.detail).toHaveLength(1);

    // 1 ms later: every row is late, detail is []
    const decLate = tailEntries({
      config: SMALL,
      barT,
      now: barClose + SMALL.maxEntryDelayMs + 1,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(decLate.intents).toHaveLength(0);
    expect(decLate.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'late', score: 6 },
    ]);
    expect(decLate.detail).toEqual([]);

    // 1 ms before close: every row is late, detail is []
    const decEarly = tailEntries({
      config: SMALL,
      barT,
      now: barClose - 1,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(decEarly.intents).toHaveLength(0);
    expect(decEarly.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'late', score: 6 },
    ]);
    expect(decEarly.detail).toEqual([]);
  });

  it("9. Validation: barT of NaN, now of NaN, a barT off the 4h grid, holdBars 0, maxEntryDelayMs 0, lookbackBars 0, minReadings above lookbackBars, lowerQ equal to upperQ, and a reading of 'momentum' (cast) each throw a RangeError.", () => {
    expect(() =>
      tailEntries({
        config: SMALL,
        barT: NaN,
        now: barClose + 60_000,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      tailEntries({
        config: SMALL,
        barT,
        now: NaN,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      tailEntries({
        config: SMALL,
        barT: barT + 1000,
        now: barClose + 60_000,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      tailEntries({
        config: { ...SMALL, holdBars: 0 },
        barT,
        now: barClose + 60_000,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      tailEntries({
        config: { ...SMALL, maxEntryDelayMs: 0 },
        barT,
        now: barClose + 60_000,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      tailEntries({
        config: { ...SMALL, lookbackBars: 0 },
        barT,
        now: barClose + 60_000,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      tailEntries({
        config: { ...SMALL, minReadings: 5 },
        barT,
        now: barClose + 60_000,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      tailEntries({
        config: { ...SMALL, lowerQ: 0.5, upperQ: 0.5 },
        barT,
        now: barClose + 60_000,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      tailEntries({
        config: { ...SMALL, reading: 'supertrend' as unknown as 'trend' },
        barT,
        now: barClose + 60_000,
        readings: [],
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);
  });

  it('10. Purity: the readings, open and pendingEntrySymbols arrays and every history are deep-equal to their copies afterwards, and two calls give deep-equal results.', () => {
    const readings: TailRuleReading[] = [
      {
        symbol: 'BTCUSDT',
        barT,
        reading: 6,
        history: hist([1, 2, 3, 4, 5]),
      },
      {
        symbol: 'ETHUSDT',
        barT,
        reading: -6,
        history: hist([-1, -2, -3, -4, -5]),
      },
    ];

    const open: RuleOpenPosition[] = [
      {
        positionId: 'pos-1',
        symbol: 'SOLUSDT',
        side: 'long',
        timeStopAt: barClose + 4 * BAR,
        exitPending: false,
      },
    ];

    const pendingEntrySymbols = ['ADAUSDT'];

    const readingsBefore = structuredClone(readings);
    const openBefore = structuredClone(open);
    const pendingBefore = structuredClone(pendingEntrySymbols);

    const res1 = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings,
      open,
      pendingEntrySymbols,
    });

    expect(readings).toEqual(readingsBefore);
    expect(open).toEqual(openBefore);
    expect(pendingEntrySymbols).toEqual(pendingBefore);

    const res2 = tailEntries({
      config: SMALL,
      barT,
      now: barClose + 60_000,
      readings,
      open,
      pendingEntrySymbols,
    });

    expect(res1).toEqual(res2);
  });

  it('11. tailReasonText: with P1A_RULE a long reads v8 trend on perp 4h bars 41.20 above its 180-day 90th percentile 37.85 and a short reads v8 trend on perp 4h bars -39.10 below its 180-day 10th percentile -35.02. The ordinal endings: quantiles 0.01, 0.02, 0.03, 0.04, 0.11, 0.12, 0.13, 0.21, 0.22 and 0.23 print 1st, 2nd, 3rd, 4th, 11th, 12th, 13th, 21st, 22nd and 23rd.', () => {
    const longText = tailReasonText({
      config: P1A_RULE,
      side: 'long',
      reading: 41.2,
      cutoff: 37.85,
    });
    expect(longText).toBe(
      'v8 trend on perp 4h bars 41.20 above its 180-day 90th percentile 37.85'
    );

    const shortText = tailReasonText({
      config: P1A_RULE,
      side: 'short',
      reading: -39.1,
      cutoff: -35.02,
    });
    expect(shortText).toBe(
      'v8 trend on perp 4h bars -39.10 below its 180-day 10th percentile -35.02'
    );

    const testQuantiles = [
      { q: 0.01, expected: '1st' },
      { q: 0.02, expected: '2nd' },
      { q: 0.03, expected: '3rd' },
      { q: 0.04, expected: '4th' },
      { q: 0.11, expected: '11th' },
      { q: 0.12, expected: '12th' },
      { q: 0.13, expected: '13th' },
      { q: 0.21, expected: '21st' },
      { q: 0.22, expected: '22nd' },
      { q: 0.23, expected: '23rd' },
    ];

    for (const { q, expected } of testQuantiles) {
      const text = tailReasonText({
        config: { ...P1A_RULE, upperQ: q },
        side: 'long',
        reading: 10,
        cutoff: 5,
      });
      expect(text).toContain(`${expected} percentile`);
    }
  });

  it('12. Ten coins in one bar, mixed: with the real P1A_RULE and histories of 1,080 readings alternating +1 and -1, three coins with readings 50, 60 and 70 give three long intents in input order, three with -50, -60 and -70 give three short intents, two with 0.5 give inside_cutoffs, one with a history of 539 readings gives short_history, and one that is open gives position_open. detail has ten rows in input order.', () => {
    const altValues1080 = Array.from({ length: 1080 }, (_, i) => (i % 2 === 0 ? 1 : -1));
    const altHist1080 = hist(altValues1080);

    const altValues539 = Array.from({ length: 539 }, (_, i) => (i % 2 === 0 ? 1 : -1));
    const altHist539 = hist(altValues539);

    const symbols = [
      'COIN_L1', // reading 50 -> long intent
      'COIN_L2', // reading 60 -> long intent
      'COIN_L3', // reading 70 -> long intent
      'COIN_S1', // reading -50 -> short intent
      'COIN_S2', // reading -60 -> short intent
      'COIN_S3', // reading -70 -> short intent
      'COIN_I1', // reading 0.5 -> inside_cutoffs
      'COIN_I2', // reading 0.5 -> inside_cutoffs
      'COIN_SHORT_HIST', // reading 50, 539 readings -> short_history
      'COIN_OPEN', // reading 50, open position -> position_open
    ];

    const readings: TailRuleReading[] = [
      { symbol: 'COIN_L1', barT, reading: 50, history: altHist1080 },
      { symbol: 'COIN_L2', barT, reading: 60, history: altHist1080 },
      { symbol: 'COIN_L3', barT, reading: 70, history: altHist1080 },
      { symbol: 'COIN_S1', barT, reading: -50, history: altHist1080 },
      { symbol: 'COIN_S2', barT, reading: -60, history: altHist1080 },
      { symbol: 'COIN_S3', barT, reading: -70, history: altHist1080 },
      { symbol: 'COIN_I1', barT, reading: 0.5, history: altHist1080 },
      { symbol: 'COIN_I2', barT, reading: 0.5, history: altHist1080 },
      { symbol: 'COIN_SHORT_HIST', barT, reading: 50, history: altHist539 },
      { symbol: 'COIN_OPEN', barT, reading: 50, history: altHist1080 },
    ];

    const openPositions: RuleOpenPosition[] = [
      {
        positionId: 'pos-open-1',
        symbol: 'COIN_OPEN',
        side: 'long',
        timeStopAt: barClose + 4 * BAR,
        exitPending: false,
      },
    ];

    const decision = tailEntries({
      config: P1A_RULE,
      barT,
      now: barClose + 60_000,
      readings,
      open: openPositions,
      pendingEntrySymbols: [],
    });

    // Three long intents followed by three short intents in input order
    expect(decision.intents).toHaveLength(6);
    expect(decision.intents.map((it) => it.symbol)).toEqual([
      'COIN_L1',
      'COIN_L2',
      'COIN_L3',
      'COIN_S1',
      'COIN_S2',
      'COIN_S3',
    ]);
    expect(decision.intents[0].side).toBe('long');
    expect(decision.intents[1].side).toBe('long');
    expect(decision.intents[2].side).toBe('long');
    expect(decision.intents[3].side).toBe('short');
    expect(decision.intents[4].side).toBe('short');
    expect(decision.intents[5].side).toBe('short');

    // Skips: two inside_cutoffs, one short_history, one position_open
    expect(decision.skips).toHaveLength(4);
    expect(decision.skips).toEqual([
      { symbol: 'COIN_I1', reason: 'inside_cutoffs', score: 0.5 },
      { symbol: 'COIN_I2', reason: 'inside_cutoffs', score: 0.5 },
      { symbol: 'COIN_SHORT_HIST', reason: 'short_history', score: 50 },
      { symbol: 'COIN_OPEN', reason: 'position_open', score: 50 },
    ]);

    // Detail: 10 rows in input order
    expect(decision.detail).toHaveLength(10);
    expect(decision.detail.map((d) => d.symbol)).toEqual(symbols);
    expect(decision.detail.find((d) => d.symbol === 'COIN_SHORT_HIST')).toEqual({
      symbol: 'COIN_SHORT_HIST',
      reading: 50,
      upper: null,
      lower: null,
      readingsUsed: 539,
      fromBarT: barT - 1080 * BAR,
      toBarT: barT - BAR,
    });
  });

  describe('task 78: episode and trail books (t80t, t80e, t80x)', () => {
    function makeBaseHistory1079(): Array<{ barT: number; value: number }> {
      return Array.from({ length: 1079 }, (_, i) => ({
        barT: barT - (1080 - i) * BAR,
        value: -540 + i,
      }));
    }

    it('1. the three new rules are T80D with one or two parts added, and nothing else differs', () => {
      expect(T80D_RULE.managed?.trail).toBeUndefined();
      expect(T80D_RULE.episode).toBeUndefined();

      expect(T80T_RULE).toEqual({
        ...T80D_RULE,
        ruleId: 't80t-trend-tail-trail-perp-4h',
        book: 't80t',
        managed: {
          ...T80D_RULE.managed!,
          trail: { activateUnits: 2, distanceUnits: 2 },
        },
      });

      expect(T80E_RULE).toEqual({
        ...T80D_RULE,
        ruleId: 't80e-trend-tail-episode-perp-4h',
        book: 't80e',
        episode: { rearmShift: 0.2, maxBars: 180 },
      });

      expect(T80X_RULE).toEqual({
        ...T80D_RULE,
        ruleId: 't80x-trend-tail-trail-episode-perp-4h',
        book: 't80x',
        managed: {
          ...T80D_RULE.managed!,
          trail: { activateUnits: 2, distanceUnits: 2 },
        },
        episode: { rearmShift: 0.2, maxBars: 180 },
      });
    });

    it('2. an episode rule enters the first signal of an episode and skips the bars that follow it', () => {
      // Short side (mirror of test 6)
      const historyRearmed = [
        ...makeBaseHistory1079(),
        { barT: barT - BAR, value: -50 },
      ];
      const readings1: TailRuleReading[] = [
        {
          symbol: 'BTCUSDT',
          barT,
          reading: -400,
          history: historyRearmed,
        },
      ];
      const decision1 = tailEntries({
        config: T80E_RULE,
        barT,
        now: barClose + 60_000,
        readings: readings1,
        open: [],
        pendingEntrySymbols: [],
      });

      expect(decision1.intents).toHaveLength(1);
      expect(decision1.intents[0].side).toBe('short');
      expect(decision1.intents[0].reason.endsWith(', first signal of its episode')).toBe(true);
      expect(decision1.skips).toHaveLength(0);
      expect(decision1.detail).toHaveLength(1);
      expect(decision1.detail[0].fresh).toEqual({
        fresh: true,
        why: 'rearmed',
        decidedAtBarT: barT - BAR,
      });

      const historySignalBefore = [
        ...makeBaseHistory1079(),
        { barT: barT - BAR, value: -400 },
      ];
      const readings2: TailRuleReading[] = [
        {
          symbol: 'BTCUSDT',
          barT,
          reading: -400,
          history: historySignalBefore,
        },
      ];
      const decision2 = tailEntries({
        config: T80E_RULE,
        barT,
        now: barClose + 60_000,
        readings: readings2,
        open: [],
        pendingEntrySymbols: [],
      });

      expect(decision2.intents).toHaveLength(0);
      expect(decision2.skips).toEqual([
        { symbol: 'BTCUSDT', reason: 'not_fresh', score: -400 },
      ]);
      expect(decision2.detail).toHaveLength(1);
      expect(decision2.detail[0].fresh).toEqual({
        fresh: false,
        why: 'still_on',
        decidedAtBarT: barT - BAR,
      });
    });

    it('3. the same readings give T80D an entry on BOTH bars', () => {
      const historySignalBefore = [
        ...makeBaseHistory1079(),
        { barT: barT - BAR, value: -400 },
      ];
      const readings: TailRuleReading[] = [
        {
          symbol: 'BTCUSDT',
          barT,
          reading: -400,
          history: historySignalBefore,
        },
      ];
      const decision = tailEntries({
        config: T80D_RULE,
        barT,
        now: barClose + 60_000,
        readings,
        open: [],
        pendingEntrySymbols: [],
      });

      expect(decision.intents).toHaveLength(1);
      expect(decision.intents[0].side).toBe('short');
      expect(decision.intents[0].reason).not.toContain('episode');
      expect(decision.skips).toHaveLength(0);
      expect(decision.detail).toHaveLength(1);
      expect('fresh' in decision.detail[0]).toBe(false);
    });

    it('4. a signal after bars that only drifted between the two lines is not fresh, and one after a bar back inside the re-arm line is', () => {
      const base1076 = Array.from({ length: 1076 }, (_, i) => ({
        barT: barT - (1080 - i) * BAR,
        value: -540 + i,
      }));

      const historyDrifted = [
        ...base1076,
        { barT: barT - 4 * BAR, value: -400 },
        { barT: barT - 3 * BAR, value: -200 },
        { barT: barT - 2 * BAR, value: -200 },
        { barT: barT - BAR, value: -200 },
      ];

      const decisionDrifted = tailEntries({
        config: T80E_RULE,
        barT,
        now: barClose + 60_000,
        readings: [{ symbol: 'BTCUSDT', barT, reading: -400, history: historyDrifted }],
        open: [],
        pendingEntrySymbols: [],
      });

      expect(decisionDrifted.intents).toHaveLength(0);
      expect(decisionDrifted.skips).toEqual([
        { symbol: 'BTCUSDT', reason: 'not_fresh', score: -400 },
      ]);
      expect(decisionDrifted.detail[0].fresh).toEqual({
        fresh: false,
        why: 'still_on',
        decidedAtBarT: barT - 4 * BAR,
      });

      const historyRearmedBetween = [
        ...base1076,
        { barT: barT - 4 * BAR, value: -400 },
        { barT: barT - 3 * BAR, value: -200 },
        { barT: barT - 2 * BAR, value: -50 },
        { barT: barT - BAR, value: -200 },
      ];

      const decisionRearmed = tailEntries({
        config: T80E_RULE,
        barT,
        now: barClose + 60_000,
        readings: [{ symbol: 'BTCUSDT', barT, reading: -400, history: historyRearmedBetween }],
        open: [],
        pendingEntrySymbols: [],
      });

      expect(decisionRearmed.intents).toHaveLength(1);
      expect(decisionRearmed.skips).toHaveLength(0);
      expect(decisionRearmed.detail[0].fresh).toEqual({
        fresh: true,
        why: 'rearmed',
        decidedAtBarT: barT - 2 * BAR,
      });
    });

    it('4b. reviewer: the long side has its own re-arm line: drifting between the two lines does not re-arm a long', () => {
      const base1076 = Array.from({ length: 1076 }, (_, i) => ({ barT: barT - (1080 - i) * BAR, value: -540 + i }));
      const run = (tail: number[]) =>
        tailEntries({
          config: T80E_RULE,
          barT,
          now: barClose + 60_000,
          readings: [
            {
              symbol: 'BTCUSDT',
              barT,
              reading: 400,
              history: [...base1076, ...tail.map((value, i) => ({ barT: barT - (4 - i) * BAR, value }))],
            },
          ],
          open: [],
          pendingEntrySymbols: [],
        });
      // A long signal, three bars between the 60th and the 80th percentile line, then a signal again.
      const drifted = run([400, 200, 200, 200]);
      expect(drifted.intents).toHaveLength(0);
      expect(drifted.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'not_fresh', score: 400 }]);
      expect(drifted.detail[0].fresh).toEqual({ fresh: false, why: 'still_on', decidedAtBarT: barT - 4 * BAR });
      // One of the three back inside the 60th percentile line: fresh.
      const rearmed = run([400, 200, 50, 200]);
      expect(rearmed.intents).toHaveLength(1);
      expect(rearmed.intents[0].side).toBe('long');
      expect(rearmed.detail[0].fresh).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: barT - 2 * BAR });
    });

    it('5. not_fresh is judged after the other skips, and only for a coin that signals', () => {
      const historySignalBefore = [
        ...makeBaseHistory1079(),
        { barT: barT - BAR, value: -400 },
      ];

      const readings: TailRuleReading[] = [
        { symbol: 'COIN_OPEN', barT, reading: -400, history: historySignalBefore },
        { symbol: 'COIN_INSIDE', barT, reading: -200, history: historySignalBefore },
      ];

      const openPositions: RuleOpenPosition[] = [
        {
          positionId: 'pos-1',
          symbol: 'COIN_OPEN',
          side: 'short',
          timeStopAt: barClose + 4 * BAR,
          exitPending: false,
        },
      ];

      const decision = tailEntries({
        config: T80E_RULE,
        barT,
        now: barClose + 60_000,
        readings,
        open: openPositions,
        pendingEntrySymbols: [],
      });

      expect(decision.intents).toHaveLength(0);
      expect(decision.skips).toEqual([
        { symbol: 'COIN_OPEN', reason: 'position_open', score: -400 },
        { symbol: 'COIN_INSIDE', reason: 'inside_cutoffs', score: -200 },
      ]);
      expect('fresh' in decision.detail[0]).toBe(false);
      expect('fresh' in decision.detail[1]).toBe(false);
    });

    it('6. a long episode is the mirror', () => {
      const historyRearmed = [
        ...makeBaseHistory1079(),
        { barT: barT - BAR, value: 50 },
      ];
      const readings1: TailRuleReading[] = [
        {
          symbol: 'BTCUSDT',
          barT,
          reading: 400,
          history: historyRearmed,
        },
      ];
      const decision1 = tailEntries({
        config: T80E_RULE,
        barT,
        now: barClose + 60_000,
        readings: readings1,
        open: [],
        pendingEntrySymbols: [],
      });

      expect(decision1.intents).toHaveLength(1);
      expect(decision1.intents[0].side).toBe('long');
      expect(decision1.intents[0].reason.endsWith(', first signal of its episode')).toBe(true);
      expect(decision1.skips).toHaveLength(0);
      expect(decision1.detail[0].fresh).toEqual({
        fresh: true,
        why: 'rearmed',
        decidedAtBarT: barT - BAR,
      });

      const historySignalBefore = [
        ...makeBaseHistory1079(),
        { barT: barT - BAR, value: 400 },
      ];
      const readings2: TailRuleReading[] = [
        {
          symbol: 'BTCUSDT',
          barT,
          reading: 400,
          history: historySignalBefore,
        },
      ];
      const decision2 = tailEntries({
        config: T80E_RULE,
        barT,
        now: barClose + 60_000,
        readings: readings2,
        open: [],
        pendingEntrySymbols: [],
      });

      expect(decision2.intents).toHaveLength(0);
      expect(decision2.skips).toEqual([
        { symbol: 'BTCUSDT', reason: 'not_fresh', score: 400 },
      ]);
      expect(decision2.detail[0].fresh).toEqual({
        fresh: false,
        why: 'still_on',
        decidedAtBarT: barT - BAR,
      });
    });

    it('7. a bad rearmShift is refused', () => {
      const base = { ...T80E_RULE };
      const readings: TailRuleReading[] = [];

      expect(() =>
        tailEntries({
          config: { ...base, episode: { rearmShift: 0, maxBars: 180 } },
          barT,
          now: barClose + 60_000,
          readings,
          open: [],
          pendingEntrySymbols: [],
        })
      ).toThrow(RangeError);

      expect(() =>
        tailEntries({
          config: { ...base, episode: { rearmShift: -0.1, maxBars: 180 } },
          barT,
          now: barClose + 60_000,
          readings,
          open: [],
          pendingEntrySymbols: [],
        })
      ).toThrow(RangeError);

      expect(() =>
        tailEntries({
          config: { ...base, episode: { rearmShift: Number.NaN, maxBars: 180 } },
          barT,
          now: barClose + 60_000,
          readings,
          open: [],
          pendingEntrySymbols: [],
        })
      ).toThrow(RangeError);

      expect(() =>
        tailEntries({
          config: { ...base, episode: { rearmShift: 0.3, maxBars: 180 } },
          barT,
          now: barClose + 60_000,
          readings,
          open: [],
          pendingEntrySymbols: [],
        })
      ).toThrow(RangeError);

      expect(() =>
        tailEntries({
          config: { ...base, episode: { rearmShift: 0.2, maxBars: 180 } },
          barT,
          now: barClose + 60_000,
          readings,
          open: [],
          pendingEntrySymbols: [],
        })
      ).not.toThrow();
    });

    it('8. rules without episode are untouched', () => {
      const history = [
        ...makeBaseHistory1079(),
        { barT: barT - BAR, value: 400 },
      ];
      const sharedReadings: TailRuleReading[] = [
        { symbol: 'BTCUSDT', barT, reading: 400, history },
        { symbol: 'ETHUSDT', barT, reading: -400, history },
        { symbol: 'SOLUSDT', barT, reading: 0, history },
      ];

      const rules = [T80_RULE, T80D_RULE, P1A_RULE, PC90D_RULE, MT90D_RULE];
      for (const rule of rules) {
        const decision = tailEntries({
          config: rule,
          barT,
          now: barClose + 60_000,
          readings: sharedReadings,
          open: [],
          pendingEntrySymbols: [],
        });

        for (const d of decision.detail) {
          expect('fresh' in d).toBe(false);
        }
        for (const s of decision.skips) {
          expect(s.reason).not.toBe('not_fresh');
        }
      }
    });
  });
});
