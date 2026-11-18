/**
 * Perpetual bar scoring engine (v8).
 *
 * Computes composite v8 signal scores for closed 4h perpetual bars using klines
 * from Binance Futures (fapi.binance.com) rather than the spot candles used by
 * production scheduler scoring. Composite thresholds were originally calibrated
 * against spot scores, so perpetual scores provide a venue-specific evaluation
 * for comparison.
 *
 * This module is read-only. It never writes to globalsignals, signaloutcomes, or
 * any database collection, and never invokes computeSignalBatch. It also provides
 * readSpotScores to query stored production spot scores for side-by-side comparison.
 */

import type { LeanSnapshot } from '@/lib/backtest/snapshot-series';
import type { TradingStyle } from '@/lib/models/signal-template';
import type { FuturesData } from '@/types/futures';
import type { OHLCV } from '@/types/market';
import type { HtfContext, SentimentData, SignalWeights } from '@/types/signal';
import { fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import {
  fetchNewsSentimentMap,
  getWeightsForStyle,
  htfContextFromClosed,
  storedFuturesForCandle,
} from '@/lib/signals/scoring-inputs';
import { fetchFearAndGreedUncached } from '@/lib/external/fear-greed';
import { getStyleConfig } from '@/lib/indicators/style-configs';
import { intervalToMs } from '@/lib/intervals';
import { dropOpenBars } from '@/lib/candle-ingestion';
import { getConfirmationInterval } from '@/lib/signals/htf';
import { scoreBar } from '@/lib/signals/score-bar';
import { computeSuperTrend } from '@/lib/indicators/supertrend';
import { supertrendDirOf } from './reading-kinds';
import { GlobalSignal } from '@/lib/models/global-signal';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';

/** The one interval engine version 1 scores, and the style production scores it under. */
export const PERP_SCORE_INTERVAL = '4h';
export const PERP_SCORE_STYLE: TradingStyle = 'swing_trading';

export interface PerpScoreDeps {
  /** Perpetual klines, oldest first, the forming bar last when present. */
  fetchOhlcv: (symbol: string, interval: string, limit: number) => Promise<OHLCV[]>;
  storedFutures: (
    symbol: string,
    interval: string,
    candle: OHLCV,
    now: number,
    rowsCache: Map<string, Promise<LeanSnapshot[]>>
  ) => Promise<FuturesData | null>;
  newsSentiment: (symbols: string[], ltfClose: number) => Promise<Map<string, { count: number; avgSentiment: number }>>;
  fearAndGreed: () => Promise<SentimentData>;
  weights: (style: TradingStyle) => Promise<SignalWeights>;
  sleep: (ms: number) => Promise<void>;
}

/** The real dependencies: fetchPerpKlinesOhlcv, storedFuturesForCandle, fetchNewsSentimentMap, fetchFearAndGreedUncached, getWeightsForStyle and a timer sleep. */
export const defaultPerpScoreDeps: PerpScoreDeps = {
  fetchOhlcv: (symbol: string, interval: string, limit: number) =>
    fetchPerpKlinesOhlcv(symbol, interval, limit),
  storedFutures: storedFuturesForCandle,
  newsSentiment: fetchNewsSentimentMap,
  fearAndGreed: fetchFearAndGreedUncached,
  weights: getWeightsForStyle,
  sleep: (ms: number) => new Promise((resolve) => setTimeout(resolve, ms)),
};

export const PERP_SCORE_SKIP_REASONS = [
  'bar_not_closed',
  'bar_missing',
  'insufficient_candles',
  'fetch_error',
  'score_error',
] as const;
export type PerpScoreSkipReason = (typeof PERP_SCORE_SKIP_REASONS)[number];

export type PerpScoreOutcome =
  | {
      status: 'scored';
      symbol: string;
      interval: string;
      /** Open time of the scored bar. */
      barT: number;
      score: number;
      tier: string;
      confidence: number;
      /** Close of the scored bar (the last closed perp bar). Not stored with the score row. */
      close?: number;
      components: Array<{ category: string; score: number; weight: number }>;
      /** SuperTrend direction (10, 3) of the scored window, the one the trend category votes with: +1 up, -1 down. Null or absent when it could not be computed. */
      supertrendDir?: 1 | -1 | null;
      inputs: { candles: number; htfCandles: number; hasFutures: boolean; hasSentiment: boolean; hasHtf: boolean };
    }
  | { status: 'skipped'; symbol: string; interval: string; barT: number; reason: PerpScoreSkipReason; detail: string };

/** Scores the bar that opened at barT for every symbol, in the given order, one symbol after the other. Never throws for one symbol's failure. */
export async function scorePerpBars(
  args: { symbols: readonly string[]; barT: number; now: number; paceMs?: number },
  deps?: PerpScoreDeps
): Promise<PerpScoreOutcome[]> {
  const { symbols, barT, now, paceMs } = args;
  const interval = PERP_SCORE_INTERVAL;
  const style = PERP_SCORE_STYLE;
  const profile = getStyleConfig(style);
  const barMs = intervalToMs(interval);
  const ltfClose = barT + barMs;
  const want = profile.recommendedCandles;

  if (!Number.isFinite(barT)) {
    throw new RangeError(`barT must be a finite number, received: ${barT}`);
  }
  if (!Number.isFinite(now)) {
    throw new RangeError(`now must be a finite number, received: ${now}`);
  }
  if (barT % barMs !== 0) {
    throw new RangeError(`barT ${barT} is not aligned to ${interval} grid (${barMs}ms)`);
  }
  if (paceMs !== undefined && (!Number.isFinite(paceMs) || paceMs < 0)) {
    throw new RangeError(`paceMs must be a finite number >= 0, received: ${paceMs}`);
  }

  if (now < ltfClose) {
    return symbols.map((symbol) => ({
      status: 'skipped',
      symbol,
      interval,
      barT,
      reason: 'bar_not_closed',
      detail: `Bar ending at ${ltfClose} is not closed at ${now}`,
    }));
  }

  const resolvedDeps = deps ?? defaultPerpScoreDeps;
  const rowsCache = new Map<string, Promise<LeanSnapshot[]>>();
  const [weights, fearGreed, newsMap] = await Promise.all([
    resolvedDeps.weights(style),
    resolvedDeps.fearAndGreed().catch(() => null),
    resolvedDeps
      .newsSentiment([...symbols], ltfClose)
      .catch(() => new Map<string, { count: number; avgSentiment: number }>()),
  ]);

  const effectivePaceMs = paceMs ?? 250;
  const outcomes: PerpScoreOutcome[] = [];

  for (let i = 0; i < symbols.length; i++) {
    if (i > 0 && effectivePaceMs > 0) {
      await resolvedDeps.sleep(effectivePaceMs);
    }
    const symbol = symbols[i];

    let raw: OHLCV[];
    try {
      raw = await resolvedDeps.fetchOhlcv(symbol, interval, want + 2);
    } catch (err) {
      outcomes.push({
        status: 'skipped',
        symbol,
        interval,
        barT,
        reason: 'fetch_error',
        detail: err instanceof Error ? err.message : String(err),
      });
      continue;
    }

    const closed = dropOpenBars(raw, interval, now)
      .filter((b) => b.timestamp <= barT)
      .slice(-want);

    if (closed.length === 0 || closed[closed.length - 1].timestamp !== barT) {
      outcomes.push({
        status: 'skipped',
        symbol,
        interval,
        barT,
        reason: 'bar_missing',
        detail:
          closed.length === 0
            ? 'No closed bars available'
            : `Last closed bar timestamp ${closed[closed.length - 1].timestamp} does not match barT ${barT}`,
      });
      continue;
    }

    if (closed.length < want) {
      outcomes.push({
        status: 'skipped',
        symbol,
        interval,
        barT,
        reason: 'insufficient_candles',
        detail: `Insufficient candles: ${closed.length} < ${want}`,
      });
      continue;
    }

    let htfContext: HtfContext | null = null;
    let htfCandles = 0;
    const htfInterval = getConfirmationInterval(interval, style);
    if (htfInterval !== null) {
      try {
        const htfRaw = await resolvedDeps.fetchOhlcv(symbol, htfInterval, want + 2);
        const htfClosed = dropOpenBars(htfRaw, htfInterval, ltfClose).slice(-want);
        htfContext = htfContextFromClosed(htfClosed, htfInterval, profile.config);
        htfCandles = htfClosed.length;
      } catch {
        htfContext = null;
        htfCandles = 0;
      }
    }

    let futures: FuturesData | null = null;
    try {
      futures = await resolvedDeps.storedFutures(
        symbol,
        interval,
        closed[closed.length - 1],
        now,
        rowsCache
      );
    } catch {
      futures = null;
    }

    const sentiment: SentimentData | null = fearGreed
      ? { ...fearGreed, news: newsMap.get(symbol) ?? null }
      : null;

    let signal: ReturnType<typeof scoreBar>;
    try {
      signal = scoreBar({
        candles: closed,
        symbol,
        interval,
        style,
        futures,
        sentiment,
        weights,
        htfContext,
      });
    } catch (err) {
      outcomes.push({
        status: 'skipped',
        symbol,
        interval,
        barT,
        reason: 'score_error',
        detail: err instanceof Error ? err.message : String(err),
      });
      continue;
    }

    // The direction of the scored window, by the same call scoreBar makes for its trend category.
    let supertrendDir: 1 | -1 | null = null;
    try {
      supertrendDir = supertrendDirOf(computeSuperTrend(closed).current.direction);
    } catch {
      supertrendDir = null;
    }

    outcomes.push({
      status: 'scored',
      symbol,
      interval,
      barT,
      score: signal.score,
      tier: signal.tier,
      confidence: signal.confidence,
      close: closed[closed.length - 1].close,
      components: signal.components.map((c) => ({
        category: c.category,
        score: c.score,
        weight: c.weight,
      })),
      supertrendDir,
      inputs: {
        candles: closed.length,
        htfCandles,
        hasFutures: futures !== null,
        hasSentiment: sentiment !== null,
        hasHtf: htfContext !== null,
      },
    });
  }

  return outcomes;
}

const SYMBOL_REGEX = /^[A-Z0-9]{2,30}$/;

/** The stored production v8 score (computed on SPOT candles) of the bar that opened at barT, by symbol. Read-only. Symbols with no stored row are absent. */
export async function readSpotScores(args: {
  symbols: readonly string[];
  barT: number;
}): Promise<Map<string, number>> {
  const { symbols, barT } = args;

  if (!Number.isFinite(barT)) {
    throw new RangeError(`barT must be a finite number, received: ${barT}`);
  }

  for (const symbol of symbols) {
    if (typeof symbol !== 'string' || !SYMBOL_REGEX.test(symbol)) {
      throw new RangeError(`Symbol must match /^[A-Z0-9]{2,30}$/, received: ${String(symbol)}`);
    }
  }

  if (symbols.length === 0) {
    return new Map();
  }

  const barMs = intervalToMs(PERP_SCORE_INTERVAL);

  const rows = await GlobalSignal.find({
    symbol: { $in: symbols as string[] },
    tradingStyle: PERP_SCORE_STYLE,
    interval: PERP_SCORE_INTERVAL,
    candleTimestamp: barT,
    configVersion: SCORER_CONFIG_VERSION,
    createdAt: { $gte: new Date(barT + barMs) },
  })
    .sort({ createdAt: 1 })
    .lean();

  const scores = new Map<string, number>();
  for (const row of rows) {
    if (!scores.has(row.symbol) && typeof row.score === 'number' && Number.isFinite(row.score)) {
      scores.set(row.symbol, row.score);
    }
  }

  return scores;
}
