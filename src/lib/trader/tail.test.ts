import { describe, expect, it } from 'vitest';
import { quantileType7, tailCutoffs, tailSignal } from './tail';

describe('tail', () => {
  it('1. quantileType7 by hand: [] gives NaN. [5] gives 5 for any q. [1, 2, 3, 4] gives 1 at q 0 and at q -1, 4 at q 1 and at q 2, 2.5 at q 0.5, 3 * (1 - 0.7) + 4 * 0.7 at q 0.9 (compute the expected value with exactly that expression, toBe), and 2 at q 1/3 (an exact index).', () => {
    expect(quantileType7([], 0.5)).toBeNaN();

    for (const q of [-1, 0, 0.5, 1, 2]) {
      expect(quantileType7([5], q)).toBe(5);
    }

    const arr = [1, 2, 3, 4];
    expect(quantileType7(arr, 0)).toBe(1);
    expect(quantileType7(arr, -1)).toBe(1);
    expect(quantileType7(arr, 1)).toBe(4);
    expect(quantileType7(arr, 2)).toBe(4);
    expect(quantileType7(arr, 0.5)).toBe(2.5);
    expect(quantileType7(arr, 0.9)).toBe(3 * (1 - 0.7) + 4 * 0.7);
    expect(quantileType7(arr, 1 / 3)).toBe(2);
  });

  it("2. The window's edges, with barMs 10, barT 1000, lookbackBars 5, minReadings 1: rows at 950, 960, 970, 980, 990 are all used (used 5, fromBarT 950, toBarT 990). A row at 940 is not. A row at 1000 (the signal bar) is not. A row at 1010 is not. A row at 955 (off the grid) is not.", () => {
    const history = [
      { barT: 940, value: 10 },
      { barT: 950, value: 20 },
      { barT: 955, value: 25 },
      { barT: 960, value: 30 },
      { barT: 970, value: 40 },
      { barT: 980, value: 50 },
      { barT: 990, value: 60 },
      { barT: 1000, value: 70 },
      { barT: 1010, value: 80 },
    ];

    const cutoffs = tailCutoffs(history, {
      barT: 1000,
      barMs: 10,
      lookbackBars: 5,
      minReadings: 1,
      upperQ: 0.9,
      lowerQ: 0.1,
    });

    expect(cutoffs.used).toBe(5);
    expect(cutoffs.fromBarT).toBe(950);
    expect(cutoffs.toBarT).toBe(990);

    // Assert that rows at 940, 1000, 1010, and 955 are not counted
    expect(
      tailCutoffs([{ barT: 940, value: 10 }], {
        barT: 1000,
        barMs: 10,
        lookbackBars: 5,
        minReadings: 1,
        upperQ: 0.9,
        lowerQ: 0.1,
      }).used
    ).toBe(0);

    expect(
      tailCutoffs([{ barT: 1000, value: 70 }], {
        barT: 1000,
        barMs: 10,
        lookbackBars: 5,
        minReadings: 1,
        upperQ: 0.9,
        lowerQ: 0.1,
      }).used
    ).toBe(0);

    expect(
      tailCutoffs([{ barT: 1010, value: 80 }], {
        barT: 1000,
        barMs: 10,
        lookbackBars: 5,
        minReadings: 1,
        upperQ: 0.9,
        lowerQ: 0.1,
      }).used
    ).toBe(0);

    expect(
      tailCutoffs([{ barT: 955, value: 25 }], {
        barT: 1000,
        barMs: 10,
        lookbackBars: 5,
        minReadings: 1,
        upperQ: 0.9,
        lowerQ: 0.1,
      }).used
    ).toBe(0);
  });

  it("3. Unusable rows: values NaN, Infinity and -Infinity are not counted, and of two rows at the same barT the first counts (assert through the cutoffs: with the duplicate's value far away the cutoffs do not move).", () => {
    const historyUnusable = [
      { barT: 950, value: 10 },
      { barT: 960, value: NaN },
      { barT: 970, value: Infinity },
      { barT: 980, value: -Infinity },
      { barT: 990, value: 50 },
    ];
    const resUnusable = tailCutoffs(historyUnusable, {
      barT: 1000,
      barMs: 10,
      lookbackBars: 5,
      minReadings: 1,
      upperQ: 0.9,
      lowerQ: 0.1,
    });
    expect(resUnusable.used).toBe(2);

    const baseHistory = [
      { barT: 950, value: 10 },
      { barT: 960, value: 20 },
      { barT: 970, value: 30 },
      { barT: 980, value: 40 },
      { barT: 990, value: 50 },
    ];
    const baseCutoffs = tailCutoffs(baseHistory, {
      barT: 1000,
      barMs: 10,
      lookbackBars: 5,
      minReadings: 1,
      upperQ: 0.9,
      lowerQ: 0.1,
    });

    const duplicateHistory = [
      { barT: 950, value: 10 },
      { barT: 960, value: 20 },
      { barT: 960, value: 9999999 },
      { barT: 970, value: 30 },
      { barT: 980, value: 40 },
      { barT: 990, value: 50 },
    ];
    const duplicateCutoffs = tailCutoffs(duplicateHistory, {
      barT: 1000,
      barMs: 10,
      lookbackBars: 5,
      minReadings: 1,
      upperQ: 0.9,
      lowerQ: 0.1,
    });

    expect(duplicateCutoffs.upper).toBe(baseCutoffs.upper);
    expect(duplicateCutoffs.lower).toBe(baseCutoffs.lower);
    expect(duplicateCutoffs.used).toBe(baseCutoffs.used);
  });

  it('4. The minimum: with minReadings 540 and lookbackBars 1080, 539 finite readings give upper: null, lower: null and used: 539. 540 give numbers.', () => {
    const barMs = 10;
    const history539 = Array.from({ length: 539 }, (_, i) => ({
      barT: (1 + i) * barMs,
      value: i + 1,
    }));
    const params = {
      barT: 1081 * barMs,
      barMs,
      lookbackBars: 1080,
      minReadings: 540,
      upperQ: 0.9,
      lowerQ: 0.1,
    };

    const res539 = tailCutoffs(history539, params);
    expect(res539.upper).toBeNull();
    expect(res539.lower).toBeNull();
    expect(res539.used).toBe(539);

    const history540 = [
      ...history539,
      { barT: 540 * barMs, value: 540 },
    ];
    const res540 = tailCutoffs(history540, params);
    expect(typeof res540.upper).toBe('number');
    expect(typeof res540.lower).toBe('number');
    expect(res540.used).toBe(540);
  });

  it('5. Order and purity: a shuffled history gives cutoffs toBe equal to the sorted one, and the input array is deep-equal to its copy afterwards. Values 2, 10, 9, 100, 1 are sorted as numbers (the cutoffs are those of [1, 2, 9, 10, 100]).', () => {
    const sortedHistory = [
      { barT: 10, value: 15 },
      { barT: 20, value: 25 },
      { barT: 30, value: 35 },
      { barT: 40, value: 45 },
      { barT: 50, value: 55 },
    ];
    const shuffledHistory = [
      { barT: 40, value: 45 },
      { barT: 10, value: 15 },
      { barT: 50, value: 55 },
      { barT: 20, value: 25 },
      { barT: 30, value: 35 },
    ];
    const copyShuffled = JSON.parse(JSON.stringify(shuffledHistory));
    const p = {
      barT: 60,
      barMs: 10,
      lookbackBars: 5,
      minReadings: 1,
      upperQ: 0.9,
      lowerQ: 0.1,
    };

    const cutoffsSorted = tailCutoffs(sortedHistory, p);
    const cutoffsShuffled = tailCutoffs(shuffledHistory, p);
    expect(cutoffsShuffled.upper).toBe(cutoffsSorted.upper);
    expect(cutoffsShuffled.lower).toBe(cutoffsSorted.lower);
    expect(shuffledHistory).toStrictEqual(copyShuffled);

    const numericHistory = [
      { barT: 10, value: 2 },
      { barT: 20, value: 10 },
      { barT: 30, value: 9 },
      { barT: 40, value: 100 },
      { barT: 50, value: 1 },
    ];
    const cutoffsNumeric = tailCutoffs(numericHistory, p);
    expect(cutoffsNumeric.upper).toBe(quantileType7([1, 2, 9, 10, 100], 0.9));
    expect(cutoffsNumeric.lower).toBe(quantileType7([1, 2, 9, 10, 100], 0.1));
  });

  it('6. Validation: each of barMs 0, barT off the grid, lookbackBars 0, lookbackBars 1.5, minReadings 0, minReadings above lookbackBars, lowerQ 0, upperQ 1, lowerQ equal to upperQ, and lowerQ above upperQ throws a RangeError.', () => {
    const valid = {
      barT: 1000,
      barMs: 10,
      lookbackBars: 5,
      minReadings: 1,
      upperQ: 0.9,
      lowerQ: 0.1,
    };

    expect(() => tailCutoffs([], { ...valid, barMs: 0 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, barT: 1005 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, lookbackBars: 0 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, lookbackBars: 1.5 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, barMs: -valid.barMs })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, minReadings: 0 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, minReadings: 6 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, lowerQ: 0 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, upperQ: 1 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, lowerQ: 0.5, upperQ: 0.5 })).toThrow(RangeError);
    expect(() => tailCutoffs([], { ...valid, lowerQ: 0.8, upperQ: 0.2 })).toThrow(RangeError);
  });

  it('7. tailSignal as a table: above the upper cutoff and above 0 is 1. Below the lower and below 0 is -1. Exactly on the upper cutoff is 0. Exactly on the lower is 0. Above the upper cutoff but equal to 0 or negative is 0 (cutoffs { upper: -5, lower: -9 }, readings -1 and 0). Below the lower but equal to 0 or positive is 0 (cutoffs { upper: 9, lower: 5 }, readings 1 and 0). A null reading, a NaN reading, a null upper and a null lower each give 0.', () => {
    const normalCutoffs = { upper: 10, lower: -10 };
    expect(tailSignal(15, normalCutoffs)).toBe(1);
    expect(tailSignal(-15, normalCutoffs)).toBe(-1);
    expect(tailSignal(10, normalCutoffs)).toBe(0);
    expect(tailSignal(-10, normalCutoffs)).toBe(0);

    const negativeCutoffs = { upper: -5, lower: -9 };
    expect(tailSignal(-1, negativeCutoffs)).toBe(0);
    expect(tailSignal(0, negativeCutoffs)).toBe(0);

    const positiveCutoffs = { upper: 9, lower: 5 };
    expect(tailSignal(1, positiveCutoffs)).toBe(0);
    expect(tailSignal(0, positiveCutoffs)).toBe(0);

    expect(tailSignal(null, normalCutoffs)).toBe(0);
    expect(tailSignal(NaN, normalCutoffs)).toBe(0);
    // A reading that is not finite is no reading, also when it would compare as beyond a cutoff.
    expect(tailSignal(Number.POSITIVE_INFINITY, normalCutoffs)).toBe(0);
    expect(tailSignal(Number.NEGATIVE_INFINITY, normalCutoffs)).toBe(0);
    expect(tailSignal(15, { upper: null, lower: -10 })).toBe(0);
    expect(tailSignal(15, { upper: 10, lower: null })).toBe(0);
  });

  it('8. A row that is not a finite number still holds its bar: of two rows at one barT the first counts also when it is NaN, so the later finite row is not used.', () => {
    const q = { barT: 1000, barMs: 10, lookbackBars: 5, minReadings: 1, upperQ: 0.9, lowerQ: 0.1 };
    const res = tailCutoffs(
      [
        { barT: 950, value: Number.NaN },
        { barT: 950, value: 7 },
        { barT: 960, value: 3 },
      ],
      q
    );
    expect(res.used).toBe(1);
    expect(res.upper).toBe(3);
    expect(res.lower).toBe(3);
  });

  it('9. The two quantiles are taken as given, not as mirror images: upperQ 0.75 and lowerQ 0.1 of [1, 2, 3, 4, 5] are 4 and 1 * (1 - 0.4) + 2 * 0.4.', () => {
    const history = [1, 2, 3, 4, 5].map((value, i) => ({ barT: 950 + i * 10, value }));
    const res = tailCutoffs(history, { barT: 1000, barMs: 10, lookbackBars: 5, minReadings: 1, upperQ: 0.75, lowerQ: 0.1 });
    expect(res.used).toBe(5);
    expect(res.upper).toBe(4);
    expect(res.lower).toBe(1 * (1 - 0.4) + 2 * 0.4);
  });
});
