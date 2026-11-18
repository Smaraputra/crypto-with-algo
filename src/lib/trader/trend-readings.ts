/**
 * Pure readings of closed perpetual bars (v8).
 *
 * Computes the v8 score row of a closed 4h bar from perpetual klines alone: the category scores
 * that need only the candle window (trend, momentum, volume, volatility) and the SuperTrend
 * direction of that window. They are identical to what scorePerpBars in perp-score.ts stores,
 * requiring only the candle window (recommendedCandles = 500 for swing_trading)
 * without HTF context, futures snapshots, sentiment, or custom weights. The futures, sentiment and
 * higher-timeframe categories of such a row are NOT the engine's and are never read from it.
 */

import type { OHLCV } from '@/types/market';
import type { CompositeSignal } from '@/types/signal';
import { type ScoreBarInput, scoreBar } from '@/lib/signals/score-bar';
import { PERP_SCORE_INTERVAL, PERP_SCORE_STYLE } from './perp-score';
import { getStyleConfig } from '@/lib/indicators/style-configs';
import { intervalToMs } from '@/lib/intervals';
import { DEFAULT_TEMPLATE_WEIGHTS } from '@/lib/models/signal-template';
import { computeSuperTrend } from '@/lib/indicators/supertrend';
import { readingOf, supertrendDirOf } from './reading-kinds';
import type { ReadingKind } from './types';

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

/** The score row of one closed bar, as far as the candle window alone gives it. */
export type ReadingRowResult =
  | {
      ok: true;
      barT: number;
      /** Category and score of every component the scorer returned. Only the four price categories are the engine's. */
      components: Array<{ category: string; score: number }>;
      /** SuperTrend direction (10, 3) of the window: +1 up, -1 down, null when it could not be computed. */
      supertrendDir: 1 | -1 | null;
      candles: number;
    }
  | { ok: false; barT: number; reason: TrendReadingMiss; detail: string };

export interface ReadingRowDeps {
  scoreBar: (input: ScoreBarInput) => CompositeSignal;
  /** The SuperTrend of the window. Default: computeSuperTrend, the call scoreBar itself makes. */
  superTrend?: (candles: OHLCV[]) => { current: { direction: unknown } };
}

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
  deps?: ReadingRowDeps
): TrendReading {
  return kindReadingOf('trend', readingRowAt(bars, barT, symbol, deps));
}

/** The reading of one kind from a bar's score row. A row that holds no finite reading of that kind is a miss with the reason 'not_finite'. */
export function kindReadingOf(kind: ReadingKind, row: ReadingRowResult): TrendReading {
  if (!row.ok) {
    return row;
  }
  const value = kind === 'trend' ? trendOfComponents(row.components) : readingOf(kind, row);
  if (value === null) {
    return {
      ok: false,
      barT: row.barT,
      reason: 'not_finite',
      detail: kind === 'trend' ? 'no finite trend component' : `no finite ${kind} reading`,
    };
  }
  return { ok: true, barT: row.barT, value, candles: row.candles };
}

/**
 * The score row of the bar that opened at barT, from closed perpetual bars: what trendReadingAt
 * reads its trend from, with every category score and the SuperTrend direction of the same window.
 * The rules for `bars` and barT are those of trendReadingAt.
 */
export function readingRowAt(
  bars: readonly OHLCV[],
  barT: number,
  symbol: string,
  deps?: ReadingRowDeps
): ReadingRowResult {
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

  const components =
    signal && Array.isArray(signal.components)
      ? signal.components
          .filter((c) => c !== null && typeof c === 'object')
          .map((c) => ({ category: c.category, score: c.score }))
      : [];

  // The direction of the same window by the same call scoreBar makes. It cannot fail where the
  // scoring succeeded, and if it ever does the bar has no direction, not a wrong one.
  let supertrendDir: 1 | -1 | null = null;
  try {
    supertrendDir = supertrendDirOf((deps?.superTrend ?? computeSuperTrend)(window).current.direction);
  } catch {
    supertrendDir = null;
  }

  return {
    ok: true,
    barT,
    components,
    supertrendDir,
    candles: window.length,
  };
}

/** trendReadingAt for every grid step of the interval from fromBarT to toBarT, both included, oldest first. */
export function trendReadingSeries(
  bars: readonly OHLCV[],
  fromBarT: number,
  toBarT: number,
  symbol: string,
  deps?: ReadingRowDeps
): TrendReading[] {
  return readingRowSeries(bars, fromBarT, toBarT, symbol, deps).map((row) => kindReadingOf('trend', row));
}

/** readingRowAt for every grid step of the interval from fromBarT to toBarT, both included, oldest first. */
export function readingRowSeries(
  bars: readonly OHLCV[],
  fromBarT: number,
  toBarT: number,
  symbol: string,
  deps?: ReadingRowDeps
): ReadingRowResult[] {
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

  const rows: ReadingRowResult[] = [];
  for (let i = 0; i < steps; i++) {
    const stepBarT = fromBarT + i * barMs;
    rows.push(readingRowAt(bars, stepBarT, symbol, deps));
  }

  return rows;
}
