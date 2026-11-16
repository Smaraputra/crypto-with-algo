import { describe, it, expect } from 'vitest';
import type { OHLCV } from '@/types/market';
import { computeSignalLevels, formatSignalPrice } from './levels';

function makeBars(count: number, r: number, basePrice = 100, startT = 1_700_000_000_000): OHLCV[] {
  return Array.from({ length: count }, (_, i) => ({
    timestamp: startT + i * 60_000,
    open: basePrice,
    high: basePrice * (1 + r),
    low: basePrice,
    close: basePrice,
    volume: 1000,
  }));
}

describe('levels', () => {
  it('1. Long, entry 100 on SOLUSDT-like symbol SOLUSDT (tick 0.01), r = 0.01: unitPct 0.01, sl2Pct 0.02, tp2Pct 0.04, sl1Pct 0.01, tp1Pct 0.02, prices tp1 102, tp2 104, sl1 99, sl2 98, flooredOrCapped false, tick 0.01.', () => {
    const bars = makeBars(100, 0.01);
    const levels = computeSignalLevels({
      symbol: 'SOLUSDT',
      side: 'long',
      entryPrice: 100,
      bars,
    });
    expect(levels).not.toBeNull();
    expect(levels?.unitPct).toBeCloseTo(0.01, 8);
    expect(levels?.sl2Pct).toBeCloseTo(0.02, 8);
    expect(levels?.tp2Pct).toBeCloseTo(0.04, 8);
    expect(levels?.sl1Pct).toBeCloseTo(0.01, 8);
    expect(levels?.tp1Pct).toBeCloseTo(0.02, 8);
    expect(levels?.tp1).toBe(102);
    expect(levels?.tp2).toBe(104);
    expect(levels?.sl1).toBe(99);
    expect(levels?.sl2).toBe(98);
    expect(levels?.flooredOrCapped).toBe(false);
    expect(levels?.tick).toBe(0.01);
  });

  it('2. Short, same bars: tp1 98, tp2 96, sl1 101, sl2 102.', () => {
    const bars = makeBars(100, 0.01);
    const levels = computeSignalLevels({
      symbol: 'SOLUSDT',
      side: 'short',
      entryPrice: 100,
      bars,
    });
    expect(levels).not.toBeNull();
    expect(levels?.tp1).toBe(98);
    expect(levels?.tp2).toBe(96);
    expect(levels?.sl1).toBe(101);
    expect(levels?.sl2).toBe(102);
  });

  it('3. The floor: r = 0.001 (2u is 0.2%, under the 0.5% floor): sl2Pct 0.005, sl1Pct 0.0025, tp2Pct 0.01, tp1Pct 0.005, flooredOrCapped true, and sl1 differs from sl2.', () => {
    const bars = makeBars(100, 0.001);
    const levels = computeSignalLevels({
      symbol: 'SOLUSDT',
      side: 'long',
      entryPrice: 100,
      bars,
    });
    expect(levels).not.toBeNull();
    expect(levels?.sl2Pct).toBeCloseTo(0.005, 8);
    expect(levels?.sl1Pct).toBeCloseTo(0.0025, 8);
    expect(levels?.tp2Pct).toBeCloseTo(0.01, 8);
    expect(levels?.tp1Pct).toBeCloseTo(0.005, 8);
    expect(levels?.flooredOrCapped).toBe(true);
    expect(levels?.sl1).not.toBe(levels?.sl2);
  });

  it('4. The cap: r = 0.2: sl2Pct 0.25, flooredOrCapped true.', () => {
    const bars = makeBars(100, 0.2);
    const levels = computeSignalLevels({
      symbol: 'SOLUSDT',
      side: 'long',
      entryPrice: 100,
      bars,
    });
    expect(levels).not.toBeNull();
    expect(levels?.sl2Pct).toBeCloseTo(0.25, 8);
    expect(levels?.flooredOrCapped).toBe(true);
  });

  it('5. Rounding to the tick: XRPUSDT (tick 0.0001), entry 0.9712, r = 0.01: tp1 0.9906, tp2 1.01, sl1 0.9615, sl2 0.9518.', () => {
    const bars = makeBars(100, 0.01);
    const levels = computeSignalLevels({
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      bars,
    });
    expect(levels).not.toBeNull();
    expect(levels?.tp1).toBe(0.9906);
    expect(levels?.tp2).toBe(1.01);
    expect(levels?.sl1).toBe(0.9615);
    expect(levels?.sl2).toBe(0.9518);
  });

  it('6. Only the last 1001 bars count: 1500 bars whose first 499 have r = 0.5 and the rest r = 0.01 give unitPct 0.01 and bars 1001. With 10 bars, bars is 10.', () => {
    const bars499 = makeBars(499, 0.5, 100, 1_700_000_000_000);
    const bars1001 = makeBars(1001, 0.01, 100, 1_700_000_000_000 + 499 * 60_000);
    const bars1500 = [...bars499, ...bars1001];

    const levels1500 = computeSignalLevels({
      symbol: 'SOLUSDT',
      side: 'long',
      entryPrice: 100,
      bars: bars1500,
    });
    expect(levels1500).not.toBeNull();
    expect(levels1500?.unitPct).toBeCloseTo(0.01, 8);
    expect(levels1500?.bars).toBe(1001);

    const bars10 = makeBars(10, 0.01);
    const levels10 = computeSignalLevels({
      symbol: 'SOLUSDT',
      side: 'long',
      entryPrice: 100,
      bars: bars10,
    });
    expect(levels10).not.toBeNull();
    expect(levels10?.bars).toBe(10);
  });

  it('7. Null for an entry of 0, NaN, -1, and for the symbol FOOUSDT. No bars at all gives the floor (sl2Pct 0.005, unitPct 0).', () => {
    const bars = makeBars(10, 0.01);
    expect(computeSignalLevels({ symbol: 'SOLUSDT', side: 'long', entryPrice: 0, bars })).toBeNull();
    expect(computeSignalLevels({ symbol: 'SOLUSDT', side: 'long', entryPrice: Number.NaN, bars })).toBeNull();
    expect(computeSignalLevels({ symbol: 'SOLUSDT', side: 'long', entryPrice: -1, bars })).toBeNull();
    expect(computeSignalLevels({ symbol: 'FOOUSDT', side: 'long', entryPrice: 100, bars })).toBeNull();

    const emptyLevels = computeSignalLevels({
      symbol: 'SOLUSDT',
      side: 'long',
      entryPrice: 100,
      bars: [],
    });
    expect(emptyLevels).not.toBeNull();
    expect(emptyLevels?.sl2Pct).toBeCloseTo(0.005, 8);
    expect(emptyLevels?.unitPct).toBe(0);
  });

  it("8. formatSignalPrice: ('XRPUSDT', 0.9712) is '0.9712', ('XRPUSDT', 1.01) is '1.0100', ('BTCUSDT', 76010.5) is '76010.5', ('DOGEUSDT', 0.12345) is '0.12345'.", () => {
    expect(formatSignalPrice('XRPUSDT', 0.9712)).toBe('0.9712');
    expect(formatSignalPrice('XRPUSDT', 1.01)).toBe('1.0100');
    expect(formatSignalPrice('BTCUSDT', 76010.5)).toBe('76010.5');
    expect(formatSignalPrice('DOGEUSDT', 0.12345)).toBe('0.12345');
    // A symbol without a venue filter: 8 significant digits.
    expect(formatSignalPrice('NOSUCHCOINUSDT', 1.5)).toBe('1.5000000');
    expect(formatSignalPrice('NOSUCHCOINUSDT', 123456.789123)).toBe('123456.79');
  });

  it('8b. Every level is rounded to the tick, for a short and for a long, when the entry is off the tick grid.', () => {
    const bars = makeBars(100, 0.01);
    const short = computeSignalLevels({ symbol: 'SOLUSDT', side: 'short', entryPrice: 100.004, bars });
    expect(short).not.toBeNull();
    expect(short?.sl1).toBe(101);
    expect(short?.sl2).toBe(102);
    expect(short?.tp1).toBe(98);
    expect(short?.tp2).toBe(96);

    const long = computeSignalLevels({ symbol: 'SOLUSDT', side: 'long', entryPrice: 100.004, bars });
    expect(long).not.toBeNull();
    expect(long?.sl1).toBe(99);
    expect(long?.sl2).toBe(98);
    expect(long?.tp1).toBe(102);
    expect(long?.tp2).toBe(104);
  });
});
