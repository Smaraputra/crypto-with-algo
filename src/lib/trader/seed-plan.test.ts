import { describe, expect, it } from 'vitest';
import type { OHLCV } from '@/types/market';
import {
  barsNeeded,
  compareReadings,
  countTailSignals,
  mergePages,
  newestSeedBarT,
  P1A_TAIL_PARAMS,
  SEED_SAFETY_MS,
} from './seed-plan';

const BAR = 14_400_000;

describe('seed-plan', () => {
  it('1. newestSeedBarT: 5 minutes after a 4h close it returns the bar BEFORE the one that just closed. Exactly 15 minutes after a close it returns the bar that just closed. One millisecond less returns the bar before. Invalid arguments throw.', () => {
    expect(SEED_SAFETY_MS).toBe(900_000);

    // Bar B0 opens at 2 * BAR (28_800_000) and closes at 3 * BAR (43_200_000).
    // The bar before B0 opens at 1 * BAR (14_400_000).
    const b0Close = 3 * BAR;

    // 5 minutes (300_000 ms) after close:
    const fiveMinutesAfter = b0Close + 5 * 60_000;
    expect(newestSeedBarT(fiveMinutesAfter, BAR)).toBe(1 * BAR);

    // Exactly 15 minutes (900_000 ms) after close:
    const fifteenMinutesAfter = b0Close + 15 * 60_000;
    expect(newestSeedBarT(fifteenMinutesAfter, BAR)).toBe(2 * BAR);

    // One millisecond less than 15 minutes after close:
    const oneMsBeforeFifteen = fifteenMinutesAfter - 1;
    expect(newestSeedBarT(oneMsBeforeFifteen, BAR)).toBe(1 * BAR);

    // Invalid arguments throw RangeError:
    expect(() => newestSeedBarT(NaN, BAR)).toThrow(RangeError);
    expect(() => newestSeedBarT(Infinity, BAR)).toThrow(RangeError);
    expect(() => newestSeedBarT(fifteenMinutesAfter, 0)).toThrow(RangeError);
    expect(() => newestSeedBarT(fifteenMinutesAfter, -BAR)).toThrow(RangeError);
    expect(() => newestSeedBarT(fifteenMinutesAfter, NaN)).toThrow(RangeError);
  });

  it('2. barsNeeded(2160, 500) is 2659, barsNeeded(1, 1) is 1, and 0, 1.5 and a negative number each throw a RangeError.', () => {
    expect(barsNeeded(2160, 500)).toBe(2659);
    expect(barsNeeded(1, 1)).toBe(1);

    expect(() => barsNeeded(0, 500)).toThrow(RangeError);
    expect(() => barsNeeded(2160, 0)).toThrow(RangeError);
    expect(() => barsNeeded(1.5, 500)).toThrow(RangeError);
    expect(() => barsNeeded(2160, 1.5)).toThrow(RangeError);
    expect(() => barsNeeded(-1, 500)).toThrow(RangeError);
    expect(() => barsNeeded(2160, -1)).toThrow(RangeError);
  });

  it('3. mergePages: two overlapping pages given newest page first come out as one ascending series without duplicates, the duplicate timestamp keeps the bar of the page given FIRST (assert by its close), bars above lastBarT and off the grid and with a NaN timestamp are dropped, and the input arrays are deep-equal to their copies afterwards.', () => {
    const lastBarT = 3 * BAR;

    // Page 1 (given first, newest page):
    const page1: OHLCV[] = [
      { timestamp: 3 * BAR, open: 1, high: 2, low: 0, close: 100, volume: 10 },
      { timestamp: 2 * BAR, open: 1, high: 2, low: 0, close: 200, volume: 10 }, // duplicate timestamp
      { timestamp: 4 * BAR, open: 1, high: 2, low: 0, close: 400, volume: 10 }, // above lastBarT
      { timestamp: 2 * BAR + 100, open: 1, high: 2, low: 0, close: 250, volume: 10 }, // off the grid
      { timestamp: NaN, open: 1, high: 2, low: 0, close: 999, volume: 10 }, // NaN timestamp
    ];

    // Page 2 (given second, older page):
    const page2: OHLCV[] = [
      { timestamp: 2 * BAR, open: 1, high: 2, low: 0, close: 299, volume: 10 }, // duplicate timestamp, should be dropped
      { timestamp: 1 * BAR, open: 1, high: 2, low: 0, close: 300, volume: 10 },
      { timestamp: 0, open: 1, high: 2, low: 0, close: 400, volume: 10 },
    ];

    const page1Copy = page1.map((b) => ({ ...b }));
    const page2Copy = page2.map((b) => ({ ...b }));

    const result = mergePages([page1, page2], lastBarT, BAR);

    // Assert ascending series without duplicates
    expect(result).toHaveLength(4);
    expect(result.map((b) => b.timestamp)).toEqual([0, 1 * BAR, 2 * BAR, 3 * BAR]);

    // Assert duplicate timestamp keeps the bar of the page given FIRST (close 200, not 299)
    expect(result[2].close).toBe(200);

    // Assert input arrays are deep-equal to their copies afterwards
    expect(page1).toEqual(page1Copy);
    expect(page2).toEqual(page2Copy);
  });

  it('4. compareReadings on a hand-built case: stored rows at five bars, of which one equals, one differs by 5e-7 (within a tolerance of 1e-6, counts as equal), one differs by 2e-6 (different), one has a computed value of null (different with computed: null) and one has no computed entry at all (different with computed: null). Two more computed bars have no stored row, one finite (in toWrite) and one null (not in toWrite). Assert the whole result object with toEqual, including maxAbsDiff 2e-6 (use toBeCloseTo for that one field only if needed).', () => {
    const tolerance = 1e-6;

    const stored = [
      { barT: 100, value: 1.0 },
      { barT: 200, value: 0 },
      { barT: 300, value: 0 },
      { barT: 400, value: 4.0 },
      { barT: 500, value: 5.0 },
    ];

    const computed = [
      { barT: 100, value: 1.0 }, // diff 0 <= 1e-6 -> equal
      { barT: 200, value: 5e-7 }, // diff 5e-7 <= 1e-6 -> equal
      { barT: 300, value: 2e-6 }, // diff 2e-6 > 1e-6 -> different
      { barT: 400, value: null }, // computed null -> different with computed: null
      // barT 500 has no computed entry -> different with computed: null
      { barT: 600, value: 6.0 }, // no stored row, finite -> toWrite
      { barT: 700, value: null }, // no stored row, null -> not in toWrite
    ];

    const result = compareReadings(computed, stored, tolerance);

    expect(result).toEqual({
      equal: 2,
      different: [
        { barT: 300, stored: 0, computed: 2e-6 },
        { barT: 400, stored: 4.0, computed: null },
        { barT: 500, stored: 5.0, computed: null },
      ],
      maxAbsDiff: 2e-6,
      toWrite: [600],
    });
  });

  it('5. compareReadings with nothing stored: equal 0, different [], maxAbsDiff 0, toWrite every finite computed bar ascending even when the computed input is given newest first. A negative tolerance and a NaN tolerance throw.', () => {
    const computed = [
      { barT: 300, value: 3 },
      { barT: 100, value: 1 },
      { barT: 200, value: 2 },
    ];

    const result = compareReadings(computed, [], 1e-6);

    expect(result).toEqual({
      equal: 0,
      different: [],
      maxAbsDiff: 0,
      toWrite: [100, 200, 300],
    });

    expect(() => compareReadings(computed, [], -1e-6)).toThrow(RangeError);
    expect(() => compareReadings(computed, [], NaN)).toThrow(RangeError);
  });

  it('6. countTailSignals, signals: a hand-built series with lookbackBars 4, minReadings 2, upperQ 0.75, lowerQ 0.25, holdBars 1, countBars 3. Write the readings so that the three judged bars are, by hand calculation: a long signal, no signal (the reading sits exactly on the upper cutoff), and a short signal. Show the hand calculation of each bar\'s cutoffs in a comment. Assert the whole result object with toEqual.', () => {
    // Hand calculation of cutoffs:
    // Parameters: lookbackBars = 4, minReadings = 2, upperQ = 0.75, lowerQ = 0.25, holdBars = 1, countBars = 3
    // Judged bars: 4 * BAR, 5 * BAR, 6 * BAR (lastBarT = 6 * BAR).
    //
    // Input readings:
    // Bar 0 (0 * BAR): 6
    // Bar 1 (1 * BAR): 6
    // Bar 2 (2 * BAR): -6
    // Bar 3 (3 * BAR): -6
    // Bar 4 (4 * BAR): 10  (judged bar 1)
    // Bar 5 (5 * BAR): 7   (judged bar 2)
    // Bar 6 (6 * BAR): -10 (judged bar 3)
    //
    // 1) Judged Bar 4 (4 * BAR):
    // Window ends at 4 * BAR - BAR = 3 * BAR, from 0 * BAR to 3 * BAR.
    // Window readings: [6, 6, -6, -6].
    // Sorted: [-6, -6, 6, 6]. used = 4.
    // upperQ (0.75): idx = 0.75 * 3 = 2.25. lo = 2, hi = 3, frac = 0.25.
    //   upper = sorted[2] * 0.75 + sorted[3] * 0.25 = 6 * 0.75 + 6 * 0.25 = 6.
    // lowerQ (0.25): idx = 0.25 * 3 = 0.75. lo = 0, hi = 1, frac = 0.75.
    //   lower = sorted[0] * 0.25 + sorted[1] * 0.75 = -6 * 0.25 + -6 * 0.75 = -6.
    // Bar 4 reading: 10.
    // Since 10 > upper (6) and 10 > 0, tailSignal is 1 (long signal).
    // No prior entry: opens long entry (longEntries = 1, lastEntryBarT = 4 * BAR).
    //
    // 2) Judged Bar 5 (5 * BAR):
    // Window ends at 5 * BAR - BAR = 4 * BAR, from 1 * BAR to 4 * BAR.
    // Window readings: [6, -6, -6, 10].
    // Sorted: [-6, -6, 6, 10]. used = 4.
    // upperQ (0.75): idx = 2.25.
    //   upper = sorted[2] * 0.75 + sorted[3] * 0.25 = 6 * 0.75 + 10 * 0.25 = 4.5 + 2.5 = 7.
    // lowerQ (0.25): idx = 0.75.
    //   lower = sorted[0] * 0.25 + sorted[1] * 0.75 = -6 * 0.25 + -6 * 0.75 = -1.5 - 4.5 = -6.
    // Bar 5 reading: 7.
    // The reading sits exactly on upper cutoff (7 === 7), not > upper and not < lower, tailSignal is 0 (no signal).
    //
    // 3) Judged Bar 6 (6 * BAR = lastBarT):
    // Window ends at 6 * BAR - BAR = 5 * BAR, from 2 * BAR to 5 * BAR.
    // Window readings: [-6, -6, 10, 7].
    // Sorted: [-6, -6, 7, 10]. used = 4.
    // upperQ (0.75): idx = 2.25.
    //   upper = sorted[2] * 0.75 + sorted[3] * 0.25 = 7 * 0.75 + 10 * 0.25 = 5.25 + 2.5 = 7.75.
    // lowerQ (0.25): idx = 0.75.
    //   lower = sorted[0] * 0.25 + sorted[1] * 0.75 = -6 * 0.25 + -6 * 0.75 = -6.
    // Bar 6 reading: -10.
    // Since -10 < lower (-6) and -10 < 0, tailSignal is -1 (short signal).
    // Hold is 1 bar: 6 * BAR >= 4 * BAR + 1 * BAR, opens short entry (shortEntries = 1).
    //
    // Cutoffs at newest bar (lastBarT = 6 * BAR):
    // newestUsed = 4, newestUpper = 7.75, newestLower = -6.

    const readings = [
      { barT: 0 * BAR, value: 6 },
      { barT: 1 * BAR, value: 6 },
      { barT: 2 * BAR, value: -6 },
      { barT: 3 * BAR, value: -6 },
      { barT: 4 * BAR, value: 10 },
      { barT: 5 * BAR, value: 7 },
      { barT: 6 * BAR, value: -10 },
    ];

    const result = countTailSignals(readings, {
      lastBarT: 6 * BAR,
      barMs: BAR,
      countBars: 3,
      lookbackBars: 4,
      minReadings: 2,
      upperQ: 0.75,
      lowerQ: 0.25,
      holdBars: 1,
    });

    expect(result).toEqual({
      bars: 3,
      shortHistory: 0,
      noReading: 0,
      longSignals: 1,
      shortSignals: 1,
      longEntries: 1,
      shortEntries: 1,
      newestUsed: 4,
      newestUpper: 7.75,
      newestLower: -6,
    });
  });

  it('7. countTailSignals, short history and missing readings: bars whose window holds fewer than minReadings readings count in shortHistory and give no signal even with an extreme reading. A judged bar with a null reading counts in noReading and gives no signal. A reading above its upper cutoff that is negative (all readings negative) gives no long signal.', () => {
    // 1) Fewer than minReadings readings: counts in shortHistory, gives no signal even with extreme reading (1000)
    const resShortHistory = countTailSignals(
      [
        { barT: 0 * BAR, value: 10 },
        { barT: 1 * BAR, value: 1000 },
      ],
      {
        lastBarT: 1 * BAR,
        barMs: BAR,
        countBars: 1,
        lookbackBars: 4,
        minReadings: 2, // window for 1 * BAR only has 0 * BAR (1 reading < 2)
        upperQ: 0.9,
        lowerQ: 0.1,
        holdBars: 1,
      }
    );
    expect(resShortHistory.shortHistory).toBe(1);
    expect(resShortHistory.longSignals).toBe(0);
    expect(resShortHistory.longEntries).toBe(0);

    // 2) Judged bar with a null reading: counts in noReading and gives no signal
    const resNoReading = countTailSignals(
      [
        { barT: 0 * BAR, value: 10 },
        { barT: 1 * BAR, value: 20 },
        { barT: 2 * BAR, value: null },
      ],
      {
        lastBarT: 2 * BAR,
        barMs: BAR,
        countBars: 1,
        lookbackBars: 4,
        minReadings: 2,
        upperQ: 0.9,
        lowerQ: 0.1,
        holdBars: 1,
      }
    );
    expect(resNoReading.noReading).toBe(1);
    expect(resNoReading.longSignals).toBe(0);
    expect(resNoReading.shortSignals).toBe(0);

    // 3) Reading above its upper cutoff that is negative (all readings negative) gives no long signal
    // Window for 2 * BAR: [-20, -10]. Sorted: [-20, -10].
    // upperQ = 0.75: upper = -20 * 0.25 + -10 * 0.75 = -12.5.
    // Bar 2 reading = -5 > -12.5, but -5 < 0, so long signal is NOT triggered.
    const resNegativeLong = countTailSignals(
      [
        { barT: 0 * BAR, value: -20 },
        { barT: 1 * BAR, value: -10 },
        { barT: 2 * BAR, value: -5 },
      ],
      {
        lastBarT: 2 * BAR,
        barMs: BAR,
        countBars: 1,
        lookbackBars: 4,
        minReadings: 2,
        upperQ: 0.75,
        lowerQ: 0.25,
        holdBars: 1,
      }
    );
    expect(resNegativeLong.longSignals).toBe(0);
    expect(resNegativeLong.shortSignals).toBe(0);
    expect(resNegativeLong.longEntries).toBe(0);
  });

  it('8. countTailSignals, the entry gate with holdBars 4: long signals at judged bars 0, 1, 2, 3, 4, 5 and 8 (and none elsewhere) give longSignals 7 and longEntries 3 (bars 0, 4 and 8). With holdBars 1 the same signals give 7 entries. A short signal at bar 2 between long signals at bars 0 and 4 is counted as a signal and not as an entry.', () => {
    expect(P1A_TAIL_PARAMS).toEqual({
      lookbackBars: 1080,
      minReadings: 540,
      upperQ: 0.9,
      lowerQ: 0.1,
      holdBars: 4,
    });

    // Provide 100 historical zero readings before bar 0 so cutoffs are always upper = 0, lower = 0
    const historyBefore: Array<{ barT: number; value: number }> = [];
    for (let i = -100; i < 0; i++) {
      historyBefore.push({ barT: i * BAR, value: 0 });
    }

    // Long signals at bars 0, 1, 2, 3, 4, 5, 8 (value 10 > 0), no signals at 6, 7 (value 0)
    const readingsRun1 = [
      ...historyBefore,
      { barT: 0 * BAR, value: 10 },
      { barT: 1 * BAR, value: 10 },
      { barT: 2 * BAR, value: 10 },
      { barT: 3 * BAR, value: 10 },
      { barT: 4 * BAR, value: 10 },
      { barT: 5 * BAR, value: 10 },
      { barT: 6 * BAR, value: 0 },
      { barT: 7 * BAR, value: 0 },
      { barT: 8 * BAR, value: 10 },
    ];

    // With holdBars 4: signals at 0, 1, 2, 3, 4, 5, 8 -> longSignals 7, longEntries 3 (bars 0, 4, 8)
    const resHold4 = countTailSignals(readingsRun1, {
      lastBarT: 8 * BAR,
      barMs: BAR,
      countBars: 9,
      lookbackBars: 150,
      minReadings: 10,
      upperQ: 0.8,
      lowerQ: 0.2,
      holdBars: 4,
    });
    expect(resHold4.longSignals).toBe(7);
    expect(resHold4.longEntries).toBe(3);

    // With holdBars 1: the same signals give 7 entries
    const resHold1 = countTailSignals(readingsRun1, {
      lastBarT: 8 * BAR,
      barMs: BAR,
      countBars: 9,
      lookbackBars: 150,
      minReadings: 10,
      upperQ: 0.8,
      lowerQ: 0.2,
      holdBars: 1,
    });
    expect(resHold1.longSignals).toBe(7);
    expect(resHold1.longEntries).toBe(7);

    // Short signal at bar 2 (-10 < 0) between long signals at bars 0 and 4
    const readingsRun2 = [
      ...historyBefore,
      { barT: 0 * BAR, value: 10 },
      { barT: 1 * BAR, value: 10 },
      { barT: 2 * BAR, value: -10 }, // short signal
      { barT: 3 * BAR, value: 10 },
      { barT: 4 * BAR, value: 10 },
      { barT: 5 * BAR, value: 10 },
      { barT: 6 * BAR, value: 0 },
      { barT: 7 * BAR, value: 0 },
      { barT: 8 * BAR, value: 10 },
    ];

    const resShortBar2 = countTailSignals(readingsRun2, {
      lastBarT: 8 * BAR,
      barMs: BAR,
      countBars: 9,
      lookbackBars: 150,
      minReadings: 10,
      upperQ: 0.8,
      lowerQ: 0.2,
      holdBars: 4,
    });
    // Bar 2 short signal is counted as a signal, but cannot enter because bar 0 is held through bar 4
    expect(resShortBar2.longSignals).toBe(6);
    expect(resShortBar2.shortSignals).toBe(1);
    expect(resShortBar2.longEntries).toBe(3);
    expect(resShortBar2.shortEntries).toBe(0);
  });

  it("9. countTailSignals reports the newest bar's window: newestUsed, newestUpper and newestLower equal the hand-computed values of the window that ends one bar before lastBarT, and readings AFTER lastBarT in the input are ignored (adding them changes nothing).", () => {
    // Window for lastBarT = 10 * BAR ends at 9 * BAR (from 6 * BAR to 9 * BAR with lookbackBars 4)
    // Values: 6 * BAR: -10, 7 * BAR: -5, 8 * BAR: 5, 9 * BAR: 10.
    // Sorted: [-10, -5, 5, 10].
    // upperQ = 0.75: 5 * 0.75 + 10 * 0.25 = 6.25.
    // lowerQ = 0.25: -10 * 0.25 + -5 * 0.75 = -6.25.
    const baseReadings = [
      { barT: 6 * BAR, value: -10 },
      { barT: 7 * BAR, value: -5 },
      { barT: 8 * BAR, value: 5 },
      { barT: 9 * BAR, value: 10 },
      { barT: 10 * BAR, value: 0 },
    ];

    const q = {
      lastBarT: 10 * BAR,
      barMs: BAR,
      countBars: 1,
      lookbackBars: 4,
      minReadings: 2,
      upperQ: 0.75,
      lowerQ: 0.25,
      holdBars: 1,
    };

    const res = countTailSignals(baseReadings, q);
    expect(res.newestUsed).toBe(4);
    expect(res.newestUpper).toBe(6.25);
    expect(res.newestLower).toBe(-6.25);

    // Readings AFTER lastBarT in the input are ignored
    const readingsWithExtra = [
      ...baseReadings,
      { barT: 11 * BAR, value: 999 },
      { barT: 12 * BAR, value: -999 },
    ];

    const resWithExtra = countTailSignals(readingsWithExtra, q);
    expect(resWithExtra).toEqual(res);
  });

  it('10. countTailSignals throws a RangeError for countBars 0, holdBars 0, and a lastBarT off the grid.', () => {
    const validParams = {
      lastBarT: 2 * BAR,
      barMs: BAR,
      countBars: 1,
      lookbackBars: 4,
      minReadings: 2,
      upperQ: 0.9,
      lowerQ: 0.1,
      holdBars: 1,
    };

    expect(() => countTailSignals([], { ...validParams, countBars: 0 })).toThrow(RangeError);
    expect(() => countTailSignals([], { ...validParams, countBars: -1 })).toThrow(RangeError);
    expect(() => countTailSignals([], { ...validParams, holdBars: 0 })).toThrow(RangeError);
    expect(() => countTailSignals([], { ...validParams, holdBars: -1 })).toThrow(RangeError);
    expect(() => countTailSignals([], { ...validParams, lastBarT: 2 * BAR + 100 })).toThrow(RangeError);
    expect(() => countTailSignals([], { ...validParams, lastBarT: NaN })).toThrow(RangeError);
  });

  it('11. compareReadings at the edge: a difference exactly equal to the tolerance is equal, maxAbsDiff counts rows that are equal too, and different is ascending whatever the stored order.', () => {
    const atEdge = compareReadings([{ barT: BAR, value: 1.5 }], [{ barT: BAR, value: 1 }], 0.5);
    expect(atEdge).toEqual({ equal: 1, different: [], maxAbsDiff: 0.5, toWrite: [] });

    const beyond = compareReadings([{ barT: BAR, value: 1.5 }], [{ barT: BAR, value: 1 }], 0.25);
    expect(beyond).toEqual({
      equal: 0,
      different: [{ barT: BAR, stored: 1, computed: 1.5 }],
      maxAbsDiff: 0.5,
      toWrite: [],
    });

    const unordered = compareReadings(
      [
        { barT: BAR, value: 3 },
        { barT: 2 * BAR, value: 3 },
        { barT: 3 * BAR, value: 3 },
      ],
      [
        { barT: 3 * BAR, value: 9 },
        { barT: BAR, value: 7 },
        { barT: 2 * BAR, value: 3.25 },
      ],
      0.5
    );
    expect(unordered.different.map((d) => d.barT)).toEqual([BAR, 3 * BAR]);
    expect(unordered.equal).toBe(1);
    expect(unordered.maxAbsDiff).toBe(6);
  });

  it('12. countTailSignals, a short entry blocks a later long: with holdBars 4 a short signal at judged bar 0 keeps the long signal of bar 2 from entering.', () => {
    // lookbackBars 2, minReadings 2, upperQ 0.75, lowerQ 0.25: the window is the two readings before
    // the bar, [lo, hi] sorted, upper = lo * 0.25 + hi * 0.75, lower = lo * 0.75 + hi * 0.25.
    // bars -2 and -1: -1 and 1.
    // bar 0: window [-1, 1], lower -0.5. Reading -5 is below it and below 0: SHORT.
    // bar 1: window [-5, 1], upper -0.5, lower -3.5. Reading 0 is above the upper but not above 0: nothing.
    // bar 2: window [-5, 0], upper -1.25. Reading 5: LONG.
    // bar 3: window [0, 5], upper 3.75, lower 1.25. Reading 2: nothing.
    // bar 4: window [2, 5], upper 4.25, lower 2.75. Reading 3: nothing.
    const t0 = 100 * BAR;
    const values = [-1, 1, -5, 0, 5, 2, 3];
    const readings = values.map((value, i) => ({ barT: t0 + (i - 2) * BAR, value }));
    const result = countTailSignals(readings, {
      lastBarT: t0 + 4 * BAR,
      barMs: BAR,
      countBars: 5,
      lookbackBars: 2,
      minReadings: 2,
      upperQ: 0.75,
      lowerQ: 0.25,
      holdBars: 4,
    });
    expect(result).toEqual({
      bars: 5,
      shortHistory: 0,
      noReading: 0,
      longSignals: 1,
      shortSignals: 1,
      longEntries: 0,
      shortEntries: 1,
      newestUsed: 2,
      newestUpper: 4.25,
      newestLower: 2.75,
    });
  });
});
