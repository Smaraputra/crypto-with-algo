import { describe, it, expect } from 'vitest';
import type { OHLCV } from '@/types/market';
import { EMPTY_SIGNAL_TOUCHES, type SignalTouches } from './types';
import { applyTouches, firstTouch } from './touches';

function bar(timestamp: number, high: number, low: number, open = 100, close = 100): OHLCV {
  return {
    timestamp,
    open,
    high,
    low,
    close,
    volume: 1000,
  };
}

describe('touches', () => {
  it('9. Long, levels tp1 102, tp2 104, sl1 99, sl2 98: bars that reach 102.5 then 104 then 98.9: tp1T, tp2T, sl1T are the close times of the three bars, newlyTouched is [\'tp1\', \'tp2\', \'sl1\'], nothing ambiguous.', () => {
    const levels = { tp1: 102, tp2: 104, sl1: 99, sl2: 98 };
    const bars: OHLCV[] = [
      bar(1_000_000, 102.5, 100),
      bar(1_060_000, 104, 101),
      bar(1_120_000, 100, 98.9),
    ];

    const result = applyTouches({
      side: 'long',
      levels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars,
      fromMs: 1_000_000,
    });

    expect(result.touches.tp1T).toBe(1_060_000);
    expect(result.touches.tp2T).toBe(1_120_000);
    expect(result.touches.sl1T).toBe(1_180_000);
    expect(result.touches.sl2T).toBeNull();
    expect(result.newlyTouched).toEqual(['tp1', 'tp2', 'sl1']);
    expect(result.touches.ambiguous).toEqual([]);
    expect(result.trackedUntil).toBe(1_180_000);
  });

  it('10. Short with the mirrored levels: a bar with low 97.9 touches tp1, a bar with high 102 touches sl1 and sl2.', () => {
    const levels = { tp1: 98, tp2: 96, sl1: 101, sl2: 102 };
    const bars: OHLCV[] = [
      bar(1_000_000, 100, 97.9),
      bar(1_060_000, 102, 99),
    ];

    const result = applyTouches({
      side: 'short',
      levels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars,
      fromMs: 1_000_000,
    });

    expect(result.touches.tp1T).toBe(1_060_000);
    expect(result.touches.sl1T).toBe(1_120_000);
    expect(result.touches.sl2T).toBe(1_120_000);
    expect(result.newlyTouched).toEqual(['tp1', 'sl1', 'sl2']);
  });

  it('11. Exactly on the level counts (high equal to tp1).', () => {
    const levels = { tp1: 102, tp2: 104, sl1: 99, sl2: 98 };
    const bars: OHLCV[] = [bar(1_000_000, 102, 100)];

    const result = applyTouches({
      side: 'long',
      levels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars,
      fromMs: 1_000_000,
    });

    expect(result.touches.tp1T).toBe(1_060_000);
    expect(result.newlyTouched).toEqual(['tp1']);
  });

  it('12. One bar that touches tp1 and sl1 (high 102, low 99): both newly touched, newlyTouched is [\'sl1\', \'tp1\'], both in ambiguous. A LATER bar that touches tp2 alone is not ambiguous.', () => {
    const levels = { tp1: 102, tp2: 104, sl1: 99, sl2: 98 };
    const bars: OHLCV[] = [
      bar(1_000_000, 102, 99),
      bar(1_060_000, 104.5, 100),
    ];

    const result = applyTouches({
      side: 'long',
      levels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars,
      fromMs: 1_000_000,
    });

    expect(result.newlyTouched).toEqual(['sl1', 'tp1', 'tp2']);
    expect(result.touches.ambiguous).toEqual(['sl1', 'tp1']);
  });

  it('13. A level already touched keeps its first time and is not in newlyTouched again.', () => {
    const levels = { tp1: 102, tp2: 104, sl1: 99, sl2: 98 };
    const initialTouches: SignalTouches = {
      tp1T: 900_000,
      tp2T: null,
      sl1T: null,
      sl2T: null,
      ambiguous: [],
    };
    const bars: OHLCV[] = [bar(1_000_000, 103, 100)];

    const result = applyTouches({
      side: 'long',
      levels,
      touches: initialTouches,
      bars,
      fromMs: 1_000_000,
    });

    expect(result.touches.tp1T).toBe(900_000);
    expect(result.newlyTouched).toEqual([]);
  });

  it('14. Bars before fromMs do not count, trackedUntil is the close of the last counted bar, null when none counted. A bar with a NaN high is skipped. The input object is not mutated (deep-equal to a copy made before the call).', () => {
    const levels = { tp1: 102, tp2: 104, sl1: 99, sl2: 98 };
    const initialTouches: SignalTouches = {
      tp1T: null,
      tp2T: null,
      sl1T: null,
      sl2T: null,
      ambiguous: [],
    };
    const copyOfInitial = JSON.parse(JSON.stringify(initialTouches));

    const bars: OHLCV[] = [
      bar(800_000, 105, 100), // before fromMs
      bar(1_000_000, Number.NaN, 100), // NaN high
      bar(1_060_000, 101, 100), // counts, but touches nothing
    ];

    const result = applyTouches({
      side: 'long',
      levels,
      touches: initialTouches,
      bars,
      fromMs: 1_000_000,
    });

    expect(result.trackedUntil).toBe(1_120_000);
    expect(result.newlyTouched).toEqual([]);
    expect(initialTouches).toEqual(copyOfInitial);

    const noneCounted = applyTouches({
      side: 'long',
      levels,
      touches: initialTouches,
      bars: [bar(800_000, 105, 100)],
      fromMs: 1_000_000,
    });
    expect(noneCounted.trackedUntil).toBeNull();
  });

  it('15. firstTouch: target, stop, the same bar (stop), neither.', () => {
    expect(firstTouch({ tp1T: 1000, tp2T: null, sl1T: 2000, sl2T: null, ambiguous: [] })).toBe('target');
    expect(firstTouch({ tp1T: 3000, tp2T: null, sl1T: 2000, sl2T: null, ambiguous: [] })).toBe('stop');
    expect(firstTouch({ tp1T: 2000, tp2T: null, sl1T: 2000, sl2T: null, ambiguous: [] })).toBe('stop');
    expect(firstTouch({ tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] })).toBe('neither');
    // One side alone.
    expect(firstTouch({ tp1T: 1000, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] })).toBe('target');
    expect(firstTouch({ tp1T: null, tp2T: null, sl1T: 2000, sl2T: null, ambiguous: [] })).toBe('stop');
  });

  it('15b. A price exactly on a level touches it, for each of the eight comparisons.', () => {
    const longLevels = { tp1: 102, tp2: 104, sl1: 99, sl2: 98 };
    const longStops = applyTouches({
      side: 'long',
      levels: longLevels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars: [bar(1_000_000, 100, 99), bar(1_060_000, 100, 98)],
      fromMs: 0,
    });
    expect(longStops.touches.sl1T).toBe(1_060_000);
    expect(longStops.touches.sl2T).toBe(1_120_000);
    expect(longStops.newlyTouched).toEqual(['sl1', 'sl2']);

    const longTargets = applyTouches({
      side: 'long',
      levels: longLevels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars: [bar(1_000_000, 102, 100), bar(1_060_000, 104, 100)],
      fromMs: 0,
    });
    expect(longTargets.touches.tp1T).toBe(1_060_000);
    expect(longTargets.touches.tp2T).toBe(1_120_000);

    const shortLevels = { tp1: 98, tp2: 96, sl1: 101, sl2: 102 };
    const shortStops = applyTouches({
      side: 'short',
      levels: shortLevels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars: [bar(1_000_000, 101, 100), bar(1_060_000, 102, 100)],
      fromMs: 0,
    });
    expect(shortStops.touches.sl1T).toBe(1_060_000);
    expect(shortStops.touches.sl2T).toBe(1_120_000);
    expect(shortStops.touches.tp1T).toBeNull();

    const shortTargets = applyTouches({
      side: 'short',
      levels: shortLevels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars: [bar(1_000_000, 100, 98), bar(1_060_000, 100, 96)],
      fromMs: 0,
    });
    expect(shortTargets.touches.tp1T).toBe(1_060_000);
    expect(shortTargets.touches.tp2T).toBe(1_120_000);
    expect(shortTargets.touches.sl1T).toBeNull();
  });

  it('15c. A level already touched keeps its first time and is not reported again.', () => {
    const before: SignalTouches = { tp1T: 5, tp2T: 7, sl1T: 6, sl2T: 8, ambiguous: [] };
    const result = applyTouches({
      side: 'long',
      levels: { tp1: 102, tp2: 104, sl1: 99, sl2: 98 },
      touches: before,
      bars: [bar(1_000_000, 105, 97)],
      fromMs: 0,
    });
    expect(result.touches).toEqual({ tp1T: 5, tp2T: 7, sl1T: 6, sl2T: 8, ambiguous: [] });
    expect(result.newlyTouched).toEqual([]);
    expect(result.trackedUntil).toBe(1_060_000);
  });

  it('15d. A bar with a value that is not a number is skipped, and the touches passed in are not changed.', () => {
    const levels = { tp1: 102, tp2: 104, sl1: 99, sl2: 98 };
    const skipped = applyTouches({
      side: 'long',
      levels,
      touches: EMPTY_SIGNAL_TOUCHES,
      bars: [bar(1_000_000, Number.NaN, 90), bar(1_060_000, 110, Number.NaN), bar(Number.NaN, 110, 90)],
      fromMs: 0,
    });
    expect(skipped.touches).toEqual(EMPTY_SIGNAL_TOUCHES);
    expect(skipped.newlyTouched).toEqual([]);
    expect(skipped.trackedUntil).toBeNull();

    const before: SignalTouches = { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] };
    const both = applyTouches({
      side: 'long',
      levels,
      touches: before,
      bars: [bar(1_000_000, 103, 98.5)],
      fromMs: 0,
    });
    expect(both.touches.ambiguous).toEqual(['sl1', 'tp1']);
    expect(before).toEqual({ tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] });
  });
});
