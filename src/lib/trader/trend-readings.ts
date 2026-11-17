/**
 * Pure trend reading of closed perpetual bars (v8).
 *
 * Computes the v8 trend category score for closed 4h bars from perpetual klines alone.
 * The reading is identical to the trend score computed by scorePerpBars in perp-score.ts,
 * requiring only the candle window (recommendedCandles = 500 for swing_trading)
 * without HTF context, futures snapshots, sentiment, or custom weights.
 */

import type { OHLCV } from '@/types/market';
import type { CompositeSignal } from '@/types/signal';
import { type ScoreBarInput, scoreBar } from '@/lib/signals/score-bar';
import { PERP_SCORE_INTERVAL, PERP_SCORE_STYLE } from './perp-score';
import { getStyleConfig } from '@/lib/indicators/style-configs';
import { intervalToMs } from '@/lib/intervals';
import { DEFAULT_TEMPLATE_WEIGHTS } from '@/lib/models/signal-template';

export const TREND_READING_MISSES = [
  'bar_missing',
  'insufficient_candles',
  'unordered_bars',
  'score_error',
  'not_finite',
] as const;
export type TrendReadingMiss = (typeof TREND_READING_MISSES)[number];

export type TrendReading =
  | { ok: true; barT: number; value: number; candles: number }
  | { ok: false; barT: number; reason: TrendReadingMiss; detail: string };

/** The most grid steps trendReadingSeries computes in one call. */
export const MAX_SERIES_STEPS = 5000;

/** The score of the one entry with category 'trend'. Null when there is none, more than one, or its score is not a finite number. */
export function trendOfComponents(
  components: ReadonlyArray<{ category: string; score: number }>
): number | null {
  const trendEntries = components.filter((c) => c.category === 'trend');
  if (trendEntries.length !== 1) {
    return null;
  }
  const score = trendEntries[0].score;
  if (typeof score !== 'number' || !Number.isFinite(score)) {
    return null;
  }
  return score;
}

/**
 * The v8 trend category score of the bar that opened at barT, from closed perpetual bars.
 * `bars`: oldest first, one per timestamp. The caller passes only bars that are closed, or passes a
 * barT whose bar is closed (every bar with timestamp <= barT is then closed too): this function does
 * not know the time. Bars after barT are ignored. One answer of the venue is ascending and unique,
 * pages put together by a caller may not be, so a window that is not strictly ascending is refused
 * (a repeated or swapped bar would give a reading that looks valid and is not the engine's).
 */
export function trendReadingAt(
  bars: readonly OHLCV[],
  barT: number,
  symbol: string,
  deps?: { scoreBar: (input: ScoreBarInput) => CompositeSignal }
): TrendReading {
  const interval = PERP_SCORE_INTERVAL;
  const style = PERP_SCORE_STYLE;
  const barMs = intervalToMs(interval);
  const want = getStyleConfig(style).recommendedCandles;

  if (!Number.isFinite(barT)) {
    throw new RangeError(`barT must be a finite number, received: ${barT}`);
  }
  if (barT % barMs !== 0) {
    throw new RangeError(`barT ${barT} is not aligned to ${interval} grid (${barMs}ms)`);
  }

  const window = bars.filter((b) => b.timestamp <= barT).slice(-want);

  if (window.length === 0 || window[window.length - 1].timestamp !== barT) {
    const detail =
      window.length === 0
        ? 'No closed bars available'
        : `Last closed bar timestamp ${window[window.length - 1].timestamp} does not match barT ${barT}`;
    return { ok: false, barT, reason: 'bar_missing', detail };
  }

  if (window.length < want) {
    return {
      ok: false,
      barT,
      reason: 'insufficient_candles',
      detail: `Insufficient candles: ${window.length} < ${want}`,
    };
  }

  for (let i = 1; i < window.length; i++) {
    if (!(window[i].timestamp > window[i - 1].timestamp)) {
      return {
        ok: false,
        barT,
        reason: 'unordered_bars',
        detail: `Bars are not strictly ascending at ${window[i].timestamp}`,
      };
    }
  }

  const scorer = deps?.scoreBar ?? scoreBar;
  let signal: CompositeSignal;
  try {
    signal = scorer({
      candles: window,
      symbol,
      interval,
      style,
      futures: null,
      sentiment: null,
      weights: DEFAULT_TEMPLATE_WEIGHTS[style],
      htfContext: null,
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return {
      ok: false,
      barT,
      reason: 'score_error',
      detail: message.slice(0, 200),
    };
  }

  const value =
    signal && Array.isArray(signal.components) ? trendOfComponents(signal.components) : null;
  if (value === null) {
    return {
      ok: false,
      barT,
      reason: 'not_finite',
      detail: 'no finite trend component',
    };
  }

  return {
    ok: true,
    barT,
    value,
    candles: window.length,
  };
}

/** trendReadingAt for every grid step of the interval from fromBarT to toBarT, both included, oldest first. */
export function trendReadingSeries(
  bars: readonly OHLCV[],
  fromBarT: number,
  toBarT: number,
  symbol: string,
  deps?: { scoreBar: (input: ScoreBarInput) => CompositeSignal }
): TrendReading[] {
  const barMs = intervalToMs(PERP_SCORE_INTERVAL);

  if (!Number.isFinite(fromBarT) || fromBarT % barMs !== 0) {
    throw new RangeError(
      `fromBarT must be a finite number aligned to grid (${barMs}ms), received: ${fromBarT}`
    );
  }
  if (!Number.isFinite(toBarT) || toBarT % barMs !== 0) {
    throw new RangeError(
      `toBarT must be a finite number aligned to grid (${barMs}ms), received: ${toBarT}`
    );
  }
  if (fromBarT > toBarT) {
    throw new RangeError(
      `fromBarT ${fromBarT} cannot be greater than toBarT ${toBarT}`
    );
  }

  const steps = Math.round((toBarT - fromBarT) / barMs) + 1;
  if (steps > MAX_SERIES_STEPS) {
    throw new RangeError(
      `Requested series steps ${steps} exceeds MAX_SERIES_STEPS ${MAX_SERIES_STEPS}`
    );
  }

  const readings: TrendReading[] = [];
  for (let i = 0; i < steps; i++) {
    const stepBarT = fromBarT + i * barMs;
    readings.push(trendReadingAt(bars, stepBarT, symbol, deps));
  }

  return readings;
}
