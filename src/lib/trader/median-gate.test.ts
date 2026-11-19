// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { gateMedian, medianGate, type MedianGateParams } from './median-gate';
import { tailCutoffs } from './tail';

describe('median-gate', () => {
  const BAR = 14_400_000;
  const barT = 1000 * BAR;

  function rows(values: readonly number[]): Array<{ barT: number; value: number }> {
    return values.map((value, i) => ({
      barT: barT - (i + 1) * BAR,
      value,
    }));
  }

  const defaultParams: MedianGateParams = {
    barT,
    barMs: BAR,
    lookbackBars: 20,
    minReadings: 10,
  };

  it('1. the median of an odd count is the middle value and of an even count the mean of the two middle values', () => {
    const oddValues = [7, 2, 11, 4, 1, 9, 3, 6, 8, 5, 10];
    const oddRes = gateMedian(rows(oddValues), defaultParams);
    expect(oddRes.median).toBe(6);
    expect(oddRes.readingsUsed).toBe(11);
    expect(oddRes.fromBarT).toBe(barT - 20 * BAR);
    expect(oddRes.toBarT).toBe(barT - BAR);

    const evenValues = [-10, -9, -8, -7, -6, -5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9];
    const evenRes = gateMedian(rows(evenValues), defaultParams);
    expect(evenRes.median).toBe(-0.5);
    expect(evenRes.readingsUsed).toBe(20);
    expect(evenRes.fromBarT).toBe(barT - 20 * BAR);
    expect(evenRes.toBarT).toBe(barT - BAR);
  });

  it('2. a long passes above the median, a short below it, and each is closed on the other side', () => {
    const evenValues = [-10, -9, -8, -7, -6, -5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9];
    const history = rows(evenValues);

    const longPass = medianGate({ value: 3, history, side: 'long', params: defaultParams });
    expect(longPass).toEqual({
      open: true,
      why: 'open',
      value: 3,
      median: -0.5,
      readingsUsed: 20,
      fromBarT: barT - 20 * BAR,
      toBarT: barT - BAR,
    });

    const shortFail = medianGate({ value: 3, history, side: 'short', params: defaultParams });
    expect(shortFail).toEqual({
      open: false,
      why: 'gate_closed',
      value: 3,
      median: -0.5,
      readingsUsed: 20,
      fromBarT: barT - 20 * BAR,
      toBarT: barT - BAR,
    });

    const shortPass = medianGate({ value: -4, history, side: 'short', params: defaultParams });
    expect(shortPass).toEqual({
      open: true,
      why: 'open',
      value: -4,
      median: -0.5,
      readingsUsed: 20,
      fromBarT: barT - 20 * BAR,
      toBarT: barT - BAR,
    });

    const longFail = medianGate({ value: -4, history, side: 'long', params: defaultParams });
    expect(longFail).toEqual({
      open: false,
      why: 'gate_closed',
      value: -4,
      median: -0.5,
      readingsUsed: 20,
      fromBarT: barT - 20 * BAR,
      toBarT: barT - BAR,
    });
  });

  it('3. a value equal to the median is closed for both sides', () => {
    const oddValues = [7, 2, 11, 4, 1, 9, 3, 6, 8, 5, 10];
    const history = rows(oddValues);

    const longRes = medianGate({ value: 6, history, side: 'long', params: defaultParams });
    expect(longRes.open).toBe(false);
    expect(longRes.why).toBe('gate_closed');
    expect(longRes.value).toBe(6);
    expect(longRes.median).toBe(6);
    expect(longRes.readingsUsed).toBe(11);

    const shortRes = medianGate({ value: 6, history, side: 'short', params: defaultParams });
    expect(shortRes.open).toBe(false);
    expect(shortRes.why).toBe('gate_closed');
    expect(shortRes.value).toBe(6);
    expect(shortRes.median).toBe(6);
    expect(shortRes.readingsUsed).toBe(11);
  });

  it('4. a missing gate reading is gate_missing for both sides: null, NaN, Infinity and -Infinity', () => {
    const evenValues = [-10, -9, -8, -7, -6, -5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9];
    const history = rows(evenValues);
    const nonFiniteValues = [null, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY];

    for (const side of ['long', 'short'] as const) {
      for (const val of nonFiniteValues) {
        const res = medianGate({ value: val, history, side, params: defaultParams });
        expect(res).toEqual({
          open: false,
          why: 'gate_missing',
          value: null,
          median: -0.5,
          readingsUsed: 20,
          fromBarT: barT - 20 * BAR,
          toBarT: barT - BAR,
        });
      }
    }
  });

  it('5. fewer readings than minReadings: no median, gate_missing, and exactly minReadings readings give a median', () => {
    const values9 = [1, 2, 3, 4, 5, 6, 7, 8, 9];
    const history9 = rows(values9);

    const gm9 = gateMedian(history9, defaultParams);
    expect(gm9.median).toBeNull();
    expect(gm9.readingsUsed).toBe(9);

    const mg9Long = medianGate({ value: 5, history: history9, side: 'long', params: defaultParams });
    expect(mg9Long.open).toBe(false);
    expect(mg9Long.why).toBe('gate_missing');
    expect(mg9Long.median).toBeNull();
    expect(mg9Long.readingsUsed).toBe(9);

    const mg9Short = medianGate({ value: 5, history: history9, side: 'short', params: defaultParams });
    expect(mg9Short.open).toBe(false);
    expect(mg9Short.why).toBe('gate_missing');
    expect(mg9Short.median).toBeNull();
    expect(mg9Short.readingsUsed).toBe(9);

    const values10 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];
    const history10 = rows(values10);

    const gm10 = gateMedian(history10, defaultParams);
    expect(gm10.median).toBe(5.5);
    expect(gm10.readingsUsed).toBe(10);

    const mg10 = medianGate({ value: 7, history: history10, side: 'long', params: defaultParams });
    expect(mg10.open).toBe(true);
    expect(mg10.why).toBe('open');
    expect(mg10.value).toBe(7);
    expect(mg10.median).toBe(5.5);
    expect(mg10.readingsUsed).toBe(10);
  });

  it('6. the window is a span of time: rows before fromBarT, at barT itself and after it are not read, and the rows at fromBarT and at toBarT are', () => {
    const fromBarT = barT - 20 * BAR;
    const toBarT = barT - BAR;

    const windowRows = Array.from({ length: 20 }, (_, i) => ({
      barT: barT - (i + 1) * BAR,
      value: 1,
    }));
    const history = [
      ...windowRows,
      { barT, value: 1000 },
      { barT: barT + BAR, value: 1000 },
      { barT: fromBarT - BAR, value: 1000 },
    ];

    const res = gateMedian(history, defaultParams);
    expect(res.median).toBe(1);
    expect(res.readingsUsed).toBe(20);
    expect(res.fromBarT).toBe(fromBarT);
    expect(res.toBarT).toBe(toBarT);

    const twoRowsHistory = [
      { barT: fromBarT, value: 10 },
      { barT: toBarT, value: 20 },
    ];
    const twoRowsRes = gateMedian(twoRowsHistory, {
      barT,
      barMs: BAR,
      lookbackBars: 20,
      minReadings: 2,
    });
    expect(twoRowsRes.readingsUsed).toBe(2);
    expect(twoRowsRes.median).toBe(15);
    expect(twoRowsRes.fromBarT).toBe(fromBarT);
    expect(twoRowsRes.toBarT).toBe(toBarT);
  });

  it('7. a bar without a reading is a missing reading: the window does not reach further back', () => {
    const fromBarT = barT - 20 * BAR;

    const oldest10 = Array.from({ length: 10 }, (_, i) => ({
      barT: fromBarT + i * BAR,
      value: i + 1,
    }));
    const older15 = Array.from({ length: 15 }, (_, i) => ({
      barT: fromBarT - (i + 1) * BAR,
      value: 100 + i,
    }));

    const history10 = [...oldest10, ...older15];
    const res10 = gateMedian(history10, defaultParams);
    expect(res10.readingsUsed).toBe(10);
    expect(typeof res10.median).toBe('number');

    const oldest9 = oldest10.slice(0, 9);
    const history9 = [...oldest9, ...older15];
    const res9 = gateMedian(history9, defaultParams);
    expect(res9.readingsUsed).toBe(9);
    expect(res9.median).toBeNull();
  });

  it('8. of two rows of one bar the first counts, also when it is not finite, and a row off the grid is skipped', () => {
    const history = [
      { barT: barT - BAR, value: 5 },
      { barT: barT - BAR, value: 500 },
      { barT: barT - 2 * BAR, value: Number.NaN },
      { barT: barT - 2 * BAR, value: 7 },
      { barT: barT - BAR - 1, value: 1000 },
      ...Array.from({ length: 9 }, (_, i) => ({
        barT: barT - (i + 3) * BAR,
        value: i + 3,
      })),
    ];

    const res = gateMedian(history, defaultParams);
    expect(res.readingsUsed).toBe(10);
    expect(res.median).toBe(6.5);
  });

  it('9. the same window as tailCutoffs: on a history with gaps, duplicates, an off-grid row and non-finite values, readingsUsed, fromBarT and toBarT equal those of tailCutoffs, and the median lies between its 0.49 and 0.51 quantiles', () => {
    const history: Array<{ barT: number; value: number }> = [
      { barT: barT - 25 * BAR, value: 100 },
      { barT: barT - 22 * BAR, value: 105 },
      { barT: barT - 21 * BAR, value: 110 },
      { barT: barT - 20 * BAR, value: 10 },
      { barT: barT - 19 * BAR, value: 12 },
      { barT: barT - 19 * BAR, value: 999 },
      { barT: barT - 18 * BAR, value: Number.NaN },
      { barT: barT - 18 * BAR, value: 50 },
      { barT: barT - 17 * BAR, value: 14 },
      { barT: barT - 16 * BAR, value: Number.POSITIVE_INFINITY },
      { barT: barT - 14 * BAR, value: 16 },
      { barT: barT - 14 * BAR + 123, value: 777 },
      { barT: barT - 13 * BAR, value: 18 },
      { barT: barT - 12 * BAR, value: 20 },
      { barT: barT - 11 * BAR, value: 22 },
      { barT: barT - 8 * BAR, value: 24 },
      { barT: barT - 7 * BAR, value: 26 },
      { barT: barT - 6 * BAR, value: 28 },
      { barT: barT - 5 * BAR, value: 30 },
      { barT: barT - 4 * BAR, value: 32 },
      { barT: barT - 3 * BAR, value: 34 },
      { barT: barT - 2 * BAR, value: 36 },
      { barT: barT - BAR, value: 38 },
      { barT: barT - BAR, value: 888 },
      { barT, value: 500 },
      { barT: barT + BAR, value: 600 },
      { barT: barT + 2 * BAR, value: 700 },
    ];
    for (let i = 1; i <= 13; i++) {
      history.push({ barT: barT + (2 + i) * BAR, value: 1000 + i });
    }
    expect(history.length).toBe(40);

    const tailRes = tailCutoffs(history, {
      barT,
      barMs: BAR,
      lookbackBars: 20,
      minReadings: 5,
      upperQ: 0.51,
      lowerQ: 0.49,
    });
    const gateRes = gateMedian(history, {
      barT,
      barMs: BAR,
      lookbackBars: 20,
      minReadings: 5,
    });

    expect(gateRes.readingsUsed).toBe(tailRes.used);
    expect(gateRes.fromBarT).toBe(tailRes.fromBarT);
    expect(gateRes.toBarT).toBe(tailRes.toBarT);
    expect(gateRes.median).not.toBeNull();
    expect(tailRes.lower).not.toBeNull();
    expect(tailRes.upper).not.toBeNull();
    expect(gateRes.median!).toBeGreaterThanOrEqual(tailRes.lower!);
    expect(gateRes.median!).toBeLessThanOrEqual(tailRes.upper!);
  });

  it('10. validation: a RangeError for a barT off the grid, a barMs of 0, a NaN barT, lookbackBars 0 and 1.5, minReadings 0 and above lookbackBars, and for a side that is neither long nor short', () => {
    const valid = {
      barT,
      barMs: BAR,
      lookbackBars: 20,
      minReadings: 10,
    };

    expect(() => gateMedian([], { ...valid, barT: barT + 1 })).toThrow(RangeError);
    expect(() => gateMedian([], { ...valid, barMs: 0 })).toThrow(RangeError);
    expect(() => gateMedian([], { ...valid, barT: Number.NaN })).toThrow(RangeError);
    expect(() => gateMedian([], { ...valid, lookbackBars: 0 })).toThrow(RangeError);
    expect(() => gateMedian([], { ...valid, lookbackBars: 1.5 })).toThrow(RangeError);
    expect(() => gateMedian([], { ...valid, minReadings: 0 })).toThrow(RangeError);
    expect(() => gateMedian([], { ...valid, minReadings: 21 })).toThrow(RangeError);

    expect(() =>
      medianGate({
        value: 1,
        history: [],
        side: 'flat' as never,
        params: valid,
      })
    ).toThrow(RangeError);
  });

  it('11. purity: the history array and its rows are deep-equal to a copy afterwards, also when the history is given unsorted, and two calls give deep-equal results', () => {
    const unsortedHistory = [
      { barT: barT - 5 * BAR, value: 50 },
      { barT: barT - 1 * BAR, value: 10 },
      { barT: barT - 15 * BAR, value: 150 },
      { barT: barT - 3 * BAR, value: 30 },
      { barT: barT - 8 * BAR, value: 80 },
      { barT: barT - 2 * BAR, value: 20 },
      { barT: barT - 10 * BAR, value: 100 },
      { barT: barT - 7 * BAR, value: 70 },
      { barT: barT - 12 * BAR, value: 120 },
      { barT: barT - 4 * BAR, value: 40 },
    ];
    const copyHistory = JSON.parse(JSON.stringify(unsortedHistory));

    const gm1 = gateMedian(unsortedHistory, defaultParams);
    expect(unsortedHistory).toEqual(copyHistory);

    const mg1 = medianGate({ value: 60, history: unsortedHistory, side: 'long', params: defaultParams });
    expect(unsortedHistory).toEqual(copyHistory);

    const gm2 = gateMedian(unsortedHistory, defaultParams);
    expect(gm2).toEqual(gm1);

    const mg2 = medianGate({ value: 60, history: unsortedHistory, side: 'long', params: defaultParams });
    expect(mg2).toEqual(mg1);
  });

  it('12. negative and fractional readings sort numerically: readings [-10, -2, 3, 20, 100, -1.5, 0.25, 7, 11, -30] give the median 1.625', () => {
    const values = [-10, -2, 3, 20, 100, -1.5, 0.25, 7, 11, -30];
    const history = rows(values);
    const res = gateMedian(history, defaultParams);

    expect(res.readingsUsed).toBe(10);
    expect(res.median).toBe(1.625);
  });
});
