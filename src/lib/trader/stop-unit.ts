import type { OHLCV } from '@/types/market';
import { STOP_WINDOW_BARS, stopsFor } from '@/lib/trade-plan/rule';

export interface StopUnit {
  /** The stop distance as a fraction of the entry price: stopsFor(...).stopLossPercent. */
  pct: number;
  /** The median true range as a fraction: stopsFor(...).medianTrueRangePercent. */
  medianTrueRangePct: number;
  /** True ranges the median was taken over: min(bars given, STOP_WINDOW_BARS + 1) - 1. */
  ranges: number;
  /** True when the floor or the cap set pct (it is not 2 median true ranges). */
  flooredOrCapped: boolean;
}

/**
 * The stop distance of the bar that opened at barT, from closed bars oldest first. Uses only the bars
 * with timestamp <= barT, and the last of those must be barT itself. Null when no bar has timestamp
 * barT, when the bars up to barT are not strictly ascending by timestamp, when fewer than 2 bars are
 * left, or when the result is not a finite number above 0.
 */
export function computeStopUnit(bars: readonly OHLCV[], barT: number): StopUnit | null {
  if (!Number.isFinite(barT)) {
    return null;
  }

  const kept: OHLCV[] = [];
  for (const bar of bars) {
    if (bar.timestamp <= barT) {
      kept.push(bar);
    }
  }

  if (kept.length < 2) {
    return null;
  }

  if (kept[kept.length - 1].timestamp !== barT) {
    return null;
  }

  for (let i = 1; i < kept.length; i++) {
    if (kept[i].timestamp <= kept[i - 1].timestamp) {
      return null;
    }
  }

  const s = stopsFor([...kept]);
  const pct = s.stopLossPercent;
  const medianTrueRangePct = s.medianTrueRangePercent;
  const ranges = Math.min(kept.length, STOP_WINDOW_BARS + 1) - 1;
  const flooredOrCapped = Math.abs(s.stopLossPercent - 2 * s.medianTrueRangePercent) > 1e-12;

  if (!Number.isFinite(pct) || pct <= 0) {
    return null;
  }

  return {
    pct,
    medianTrueRangePct,
    ranges,
    flooredOrCapped,
  };
}
