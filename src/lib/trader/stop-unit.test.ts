// @vitest-environment node
import { describe, it, expect } from 'vitest';
import type { OHLCV } from '@/types/market';
import { computeSignalLevels } from './signals/levels';
import { computeStopUnit } from './stop-unit';

const BAR = 14400000;
const t0 = BAR * 10;

function bar(t: number, open: number, high: number, low: number, close: number): OHLCV {
  return {
    timestamp: t,
    open,
    high,
    low,
    close,
    volume: 1,
  };
}

describe('computeStopUnit', () => {
  it('1. Three bars at t0, t0+BAR, t0+2*BAR with previous closes 100 and true ranges you choose so that the two true ranges as fractions of the previous close are 0.02 and 0.04: the median is 0.03 (even count, mean of the middle two), pct 0.06, ranges 2, flooredOrCapped false. Write the true range arithmetic in a comment.', () => {
    /*
     * True range arithmetic for test 1:
     * Bar 0: timestamp = t0, close = 100.
     * Bar 1: timestamp = t0 + BAR, open = 100, high = 101, low = 99, close = 100, prevClose = 100.
     *   trueRange1 = max(high - low, |high - prevClose|, |low - prevClose|)
     *              = max(101 - 99, |101 - 100|, |99 - 100|)
     *              = max(2, 1, 1) = 2.
     *   rangeFraction1 = trueRange1 / prevClose = 2 / 100 = 0.02.
     * Bar 2: timestamp = t0 + 2*BAR, open = 100, high = 102, low = 98, close = 100, prevClose = 100.
     *   trueRange2 = max(high - low, |high - prevClose|, |low - prevClose|)
     *              = max(102 - 98, |102 - 100|, |98 - 100|)
     *              = max(4, 2, 2) = 4.
     *   rangeFraction2 = trueRange2 / prevClose = 4 / 100 = 0.04.
     * Sorted ranges: [0.02, 0.04].
     * Count: 2 (even count), median = (0.02 + 0.04) / 2 = 0.03.
     * Stop multiple: 2 * median = 2 * 0.03 = 0.06.
     * Floor: 5 round trips at 0.0005 taker fee = 0.005. Cap: 0.25.
     * pct: min(0.25, max(0.005, 0.06)) = 0.06.
     * ranges: min(3, STOP_WINDOW_BARS + 1) - 1 = min(3, 1001) - 1 = 2.
     * flooredOrCapped: |0.06 - 2 * 0.03| = 0 <= 1e-12 -> false.
     */
    const bars: OHLCV[] = [
      bar(t0, 100, 100, 100, 100),
      bar(t0 + BAR, 100, 101, 99, 100),
      bar(t0 + 2 * BAR, 100, 102, 98, 100),
    ];

    const res = computeStopUnit(bars, t0 + 2 * BAR);
    expect(res).not.toBeNull();
    expect(res?.pct).toBe(0.06);
    expect(res?.medianTrueRangePct).toBe(0.03);
    expect(res?.ranges).toBe(2);
    expect(res?.flooredOrCapped).toBe(false);
  });

  it('2. A tiny range (true ranges 0.001 of the price): pct is the floor 0.005 (five taker round trips at 0.0005), flooredOrCapped true.', () => {
    // With price 1000 and high 1001, low 1000, the true range is exactly 1 / 1000 = 0.001.
    const bars: OHLCV[] = [
      bar(t0, 1000, 1000, 1000, 1000),
      bar(t0 + BAR, 1000, 1001, 1000, 1000),
      bar(t0 + 2 * BAR, 1000, 1001, 1000, 1000),
    ];

    const res = computeStopUnit(bars, t0 + 2 * BAR);
    expect(res).not.toBeNull();
    expect(res?.pct).toBe(0.005);
    expect(res?.medianTrueRangePct).toBe(0.001);
    expect(res?.ranges).toBe(2);
    expect(res?.flooredOrCapped).toBe(true);
  });

  it('3. A huge range (true ranges 0.2): pct is the cap 0.25, flooredOrCapped true.', () => {
    const bars: OHLCV[] = [
      bar(t0, 100, 100, 100, 100),
      bar(t0 + BAR, 100, 110, 90, 100),
      bar(t0 + 2 * BAR, 100, 110, 90, 100),
    ];

    const res = computeStopUnit(bars, t0 + 2 * BAR);
    expect(res).not.toBeNull();
    expect(res?.pct).toBe(0.25);
    expect(res?.medianTrueRangePct).toBe(0.2);
    expect(res?.ranges).toBe(2);
    expect(res?.flooredOrCapped).toBe(true);
  });

  it('4. Bars after barT are ignored: the same three bars plus a fourth after barT with an enormous range give the result of test 1.', () => {
    const bars: OHLCV[] = [
      bar(t0, 100, 100, 100, 100),
      bar(t0 + BAR, 100, 101, 99, 100),
      bar(t0 + 2 * BAR, 100, 102, 98, 100),
      bar(t0 + 3 * BAR, 100, 200, 50, 100),
    ];

    const res = computeStopUnit(bars, t0 + 2 * BAR);
    expect(res).toEqual({
      pct: 0.06,
      medianTrueRangePct: 0.03,
      ranges: 2,
      flooredOrCapped: false,
    });
  });

  it('5. Null: barT not among the timestamps (between two bars), only one bar up to barT, two bars with the same timestamp, bars out of order.', () => {
    // barT not among the timestamps (between two bars)
    const twoBars: OHLCV[] = [
      bar(t0, 100, 100, 100, 100),
      bar(t0 + BAR, 100, 101, 99, 100),
    ];
    expect(computeStopUnit(twoBars, t0 + BAR / 2)).toBeNull();
    expect(computeStopUnit(twoBars, t0 + 2 * BAR)).toBeNull();
    expect(computeStopUnit(twoBars, t0 - BAR)).toBeNull();

    // only one bar up to barT
    const oneBar: OHLCV[] = [bar(t0, 100, 100, 100, 100)];
    expect(computeStopUnit(oneBar, t0)).toBeNull();
    expect(computeStopUnit(twoBars, t0)).toBeNull();

    // two bars with the same timestamp
    const duplicateBars: OHLCV[] = [
      bar(t0, 100, 100, 100, 100),
      bar(t0 + BAR, 100, 101, 99, 100),
      bar(t0 + BAR, 100, 102, 98, 100),
    ];
    expect(computeStopUnit(duplicateBars, t0 + BAR)).toBeNull();

    // bars out of order
    const outOfOrderBars: OHLCV[] = [
      bar(t0 + BAR, 100, 101, 99, 100),
      bar(t0, 100, 100, 100, 100),
      bar(t0 + 2 * BAR, 100, 102, 98, 100),
    ];
    expect(computeStopUnit(outOfOrderBars, t0 + 2 * BAR)).toBeNull();
  });

  it('6. Window: 1,005 bars ending at barT where the first 5 true ranges are huge (0.5) and the rest 0.01: ranges is 1000 and the median is 0.01 (the oldest bars fall outside STOP_WINDOW_BARS + 1), pct 0.02.', () => {
    const bars1005: OHLCV[] = [bar(t0, 100, 100, 100, 100)];
    for (let i = 1; i < 1005; i++) {
      const t = t0 + i * BAR;
      if (i <= 5) {
        bars1005.push(bar(t, 100, 125, 75, 100));
      } else {
        bars1005.push(bar(t, 100, 100.5, 99.5, 100));
      }
    }

    const res = computeStopUnit(bars1005, t0 + 1004 * BAR);
    expect(res).not.toBeNull();
    expect(res?.ranges).toBe(1000);
    expect(res?.medianTrueRangePct).toBe(0.01);
    expect(res?.pct).toBe(0.02);
    expect(res?.flooredOrCapped).toBe(false);
  });

  it('7. Parity with the notifier: for the bars of test 1 and of test 6, computeStopUnit(bars, barT).pct equals computeSignalLevels({ symbol: \'BTCUSDT\', side: \'long\', entryPrice: 100, bars: <bars up to barT> }).sl2Pct exactly, and medianTrueRangePct equals its unitPct.', () => {
    // Parity with test 1 bars
    const test1Bars: OHLCV[] = [
      bar(t0, 100, 100, 100, 100),
      bar(t0 + BAR, 100, 101, 99, 100),
      bar(t0 + 2 * BAR, 100, 102, 98, 100),
    ];
    const unit1 = computeStopUnit(test1Bars, t0 + 2 * BAR);
    const levels1 = computeSignalLevels({
      symbol: 'BTCUSDT',
      side: 'long',
      entryPrice: 100,
      bars: test1Bars,
    });
    expect(unit1).not.toBeNull();
    expect(levels1).not.toBeNull();
    expect(unit1?.pct).toBe(levels1?.sl2Pct);
    expect(unit1?.medianTrueRangePct).toBe(levels1?.unitPct);

    // Parity with test 6 bars
    const bars1005: OHLCV[] = [bar(t0, 100, 100, 100, 100)];
    for (let i = 1; i < 1005; i++) {
      const t = t0 + i * BAR;
      if (i <= 5) {
        bars1005.push(bar(t, 100, 125, 75, 100));
      } else {
        bars1005.push(bar(t, 100, 100.5, 99.5, 100));
      }
    }
    const unit6 = computeStopUnit(bars1005, t0 + 1004 * BAR);
    const levels6 = computeSignalLevels({
      symbol: 'BTCUSDT',
      side: 'long',
      entryPrice: 100,
      bars: bars1005,
    });
    expect(unit6).not.toBeNull();
    expect(levels6).not.toBeNull();
    expect(unit6?.pct).toBe(levels6?.sl2Pct);
    expect(unit6?.medianTrueRangePct).toBe(levels6?.unitPct);
  });
});
