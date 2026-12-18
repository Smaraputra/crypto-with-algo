import { describe, it, expect } from 'vitest';
import type { TraderSignalRecord } from './types';
import { summariseSignals } from './record';

describe('record', () => {
  it('29. Empty input: zeros and a null mean. Three closed signals (one target first, one stop first, one without levels) and one open signal: closed 3, the three first-touch counts, the per-level counts, the mean of the three grossPct.', () => {
    // Empty input
    const emptyResult = summariseSignals([]);
    expect(emptyResult).toEqual({
      closed: 0,
      firstTarget: 0,
      firstStop: 0,
      firstNeither: 0,
      touched: { tp1: 0, tp2: 0, sl1: 0, sl2: 0 },
      meanGrossPct: null,
    });

    const mockLevels = {
      unitPct: 0.01,
      sl1Pct: 0.01,
      sl2Pct: 0.02,
      tp1Pct: 0.02,
      tp2Pct: 0.04,
      flooredOrCapped: false,
      bars: 1001,
      tick: 0.01,
      tp1: 102,
      tp2: 104,
      sl1: 99,
      sl2: 98,
    };

    const targetFirstSignal: Pick<TraderSignalRecord, 'touches' | 'closed' | 'levels'> = {
      levels: mockLevels,
      touches: {
        tp1T: 1000,
        tp2T: null,
        sl1T: null,
        sl2T: null,
        ambiguous: [],
      },
      closed: {
        exitT: 3000,
        exitPrice: 102,
        exitReason: 'tp',
        realisedPnl: 2,
        grossPct: 0.02,
        exitKind: null,
      },
    };

    const stopFirstSignal: Pick<TraderSignalRecord, 'touches' | 'closed' | 'levels'> = {
      levels: mockLevels,
      touches: {
        tp1T: null,
        tp2T: null,
        sl1T: 1000,
        sl2T: 1500,
        ambiguous: [],
      },
      closed: {
        exitT: 3000,
        exitPrice: 98,
        exitReason: 'sl',
        realisedPnl: -2,
        grossPct: -0.02,
        exitKind: null,
      },
    };

    const noLevelsSignal: Pick<TraderSignalRecord, 'touches' | 'closed' | 'levels'> = {
      levels: null,
      touches: {
        tp1T: null,
        tp2T: null,
        sl1T: null,
        sl2T: null,
        ambiguous: [],
      },
      closed: {
        exitT: 3000,
        exitPrice: 103,
        exitReason: 'time stop',
        realisedPnl: 3,
        grossPct: 0.03,
        exitKind: null,
      },
    };

    const openSignal: Pick<TraderSignalRecord, 'touches' | 'closed' | 'levels'> = {
      levels: mockLevels,
      touches: {
        tp1T: 1000,
        tp2T: null,
        sl1T: null,
        sl2T: null,
        ambiguous: [],
      },
      closed: null,
    };

    const summary = summariseSignals([
      targetFirstSignal,
      stopFirstSignal,
      noLevelsSignal,
      openSignal,
    ]);

    expect(summary.closed).toBe(3);
    expect(summary.firstTarget).toBe(1);
    expect(summary.firstStop).toBe(1);
    expect(summary.firstNeither).toBe(1);
    expect(summary.touched).toEqual({
      tp1: 1,
      tp2: 0,
      sl1: 1,
      sl2: 1,
    });
    // mean of 0.02, -0.02, 0.03 is 0.03 / 3 = 0.01
    expect(summary.meanGrossPct).toBeCloseTo(0.01, 8);
  });

  it('29a2. A close whose move was not measured (grossPct null) counts in closed but not in the mean, and no measured close gives a null mean', () => {
    const close = (grossPct: number | null): Pick<TraderSignalRecord, 'touches' | 'closed' | 'levels'> => ({
      levels: null,
      touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
      closed: { exitT: 3000, exitPrice: 100, exitReason: null, realisedPnl: null, grossPct, exitKind: null },
    });
    const mixed = summariseSignals([close(null), close(-0.02), close(0.03)]);
    expect(mixed.closed).toBe(3);
    // mean of the two measured closes, -0.02 and 0.03
    expect(mixed.meanGrossPct).toBeCloseTo(0.005, 8);
    expect(summariseSignals([close(null)]).meanGrossPct).toBeNull();
  });

  it('29b. Each level has its own count, a closed signal with levels and no touch is a neither, and a signal without levels adds no touch whatever its row holds.', () => {
    const levels = {
      unitPct: 0.01,
      sl1Pct: 0.01,
      sl2Pct: 0.02,
      tp1Pct: 0.02,
      tp2Pct: 0.04,
      flooredOrCapped: false,
      bars: 1001,
      tick: 0.01,
      tp1: 102,
      tp2: 104,
      sl1: 99,
      sl2: 98,
    };
    const closed = (grossPct: number) => ({
      exitT: 3000,
      exitPrice: 100,
      exitReason: 'time stop reached',
      realisedPnl: 0,
      grossPct,
      exitKind: null,
    });
    const rows: Array<Pick<TraderSignalRecord, 'touches' | 'closed' | 'levels'>> = [
      // Both targets.
      { levels, touches: { tp1T: 1000, tp2T: 2000, sl1T: null, sl2T: null, ambiguous: [] }, closed: closed(0.04) },
      // The first target only.
      { levels, touches: { tp1T: 1000, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] }, closed: closed(0.01) },
      // Both stops.
      { levels, touches: { tp1T: null, tp2T: null, sl1T: 1000, sl2T: 2000, ambiguous: [] }, closed: closed(-0.02) },
      // Nothing touched.
      { levels, touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] }, closed: closed(0.01) },
      // No levels: a row that holds touch times all the same counts none of them.
      { levels: null, touches: { tp1T: 1000, tp2T: 2000, sl1T: 3000, sl2T: 4000, ambiguous: [] }, closed: closed(0) },
    ];

    const summary = summariseSignals(rows);
    expect(summary.closed).toBe(5);
    expect(summary.firstTarget).toBe(2);
    expect(summary.firstStop).toBe(1);
    expect(summary.firstNeither).toBe(2);
    expect(summary.touched).toEqual({ tp1: 2, tp2: 1, sl1: 1, sl2: 1 });
    expect(summary.meanGrossPct).toBeCloseTo(0.008, 8);
  });
});
