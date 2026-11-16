/**
 * Signal reasons builder.
 *
 * This module mirrors scorePerpBars in src/lib/trader/perp-score.ts. Test 1 in
 * reasons.test.ts fails when the two drift apart.
 *
 * Pure scoring recomputation and reason line formatting for signal notifications.
 * No Date.now(), no timer, and no database calls except through injected deps.
 */

import type { LeanSnapshot } from '@/lib/backtest/snapshot-series';
import type { FuturesData } from '@/types/futures';
import type { OHLCV } from '@/types/market';
import type {
  CompositeSignal,
  HtfContext,
  SentimentData,
} from '@/types/signal';
import {
  defaultPerpScoreDeps,
  PERP_SCORE_INTERVAL,
  PERP_SCORE_STYLE,
  type PerpScoreDeps,
} from '@/lib/trader/perp-score';
import { getStyleConfig } from '@/lib/indicators/style-configs';
import { intervalToMs } from '@/lib/intervals';
import { dropOpenBars } from '@/lib/candle-ingestion';
import { getConfirmationInterval } from '@/lib/signals/htf';
import { htfContextFromClosed } from '@/lib/signals/scoring-inputs';
import { scoreBar } from '@/lib/signals/score-bar';
import type { SignalReasons, SignalSide } from '@/lib/trader/signals/types';
import type { TraderScoreRecord } from '@/lib/trader/types';

/**
 * Scores ONE symbol's bar again exactly the way scorePerpBars does and returns the whole
 * CompositeSignal (with the indicator descriptions), or null when the bar cannot be scored
 * (a fetch error, the bar missing, too few candles, a scorer error, the bar not closed at now).
 * Never throws.
 */
export async function recomputePerpSignal(
  args: { symbol: string; barT: number; now: number },
  deps?: PerpScoreDeps
): Promise<CompositeSignal | null> {
  try {
    const { symbol, barT, now } = args;
    const interval = PERP_SCORE_INTERVAL;
    const style = PERP_SCORE_STYLE;
    const profile = getStyleConfig(style);
    const barMs = intervalToMs(interval);
    const ltfClose = barT + barMs;
    const want = profile.recommendedCandles;

    if (!Number.isFinite(barT) || !Number.isFinite(now)) {
      return null;
    }
    if (barT % barMs !== 0) {
      return null;
    }
    if (now < ltfClose) {
      return null;
    }

    const resolvedDeps = deps ?? defaultPerpScoreDeps;
    const rowsCache = new Map<string, Promise<LeanSnapshot[]>>();
    const [weights, fearGreed, newsMap] = await Promise.all([
      resolvedDeps.weights(style),
      resolvedDeps.fearAndGreed().catch(() => null),
      resolvedDeps
        .newsSentiment([symbol], ltfClose)
        .catch(() => new Map<string, { count: number; avgSentiment: number }>()),
    ]);

    let raw: OHLCV[];
    try {
      raw = await resolvedDeps.fetchOhlcv(symbol, interval, want + 2);
    } catch {
      return null;
    }

    const closed = dropOpenBars(raw, interval, now)
      .filter((b) => b.timestamp <= barT)
      .slice(-want);

    if (closed.length === 0 || closed[closed.length - 1].timestamp !== barT) {
      return null;
    }

    if (closed.length < want) {
      return null;
    }

    let htfContext: HtfContext | null = null;
    const htfInterval = getConfirmationInterval(interval, style);
    if (htfInterval !== null) {
      try {
        const htfRaw = await resolvedDeps.fetchOhlcv(symbol, htfInterval, want + 2);
        const htfClosed = dropOpenBars(htfRaw, htfInterval, ltfClose).slice(-want);
        htfContext = htfContextFromClosed(htfClosed, htfInterval, profile.config);
      } catch {
        htfContext = null;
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

    try {
      return scoreBar({
        candles: closed,
        symbol,
        interval,
        style,
        futures,
        sentiment,
        weights,
        htfContext,
      });
    } catch {
      return null;
    }
  } catch {
    return null;
  }
}

/** Compares a recomputed signal with the engine's stored row. */
export function checkScoreParity(
  stored: Pick<TraderScoreRecord, 'score' | 'components'>,
  recomputed: CompositeSignal,
  tolerance = 1e-6
): { ok: boolean; dScore: number } {
  const dScore = recomputed.score - stored.score;
  if (!Number.isFinite(stored.score) || !Number.isFinite(recomputed.score)) {
    return { ok: false, dScore };
  }
  if (Math.abs(dScore) > tolerance) {
    return { ok: false, dScore };
  }

  const storedMap = new Map<string, { score: number; weight: number }>();
  for (const c of stored.components) {
    storedMap.set(c.category, c);
  }

  const recomputedMap = new Map<string, { score: number; weight: number }>();
  for (const c of recomputed.components) {
    recomputedMap.set(c.category, c);
  }

  if (
    storedMap.size !== stored.components.length ||
    recomputedMap.size !== recomputed.components.length ||
    storedMap.size !== recomputedMap.size
  ) {
    return { ok: false, dScore };
  }

  for (const [category, storedComp] of storedMap.entries()) {
    const recomputedComp = recomputedMap.get(category);
    if (!recomputedComp) {
      return { ok: false, dScore };
    }
    if (
      !Number.isFinite(storedComp.score) ||
      !Number.isFinite(recomputedComp.score) ||
      !Number.isFinite(storedComp.weight) ||
      !Number.isFinite(recomputedComp.weight)
    ) {
      return { ok: false, dScore };
    }
    if (Math.abs(recomputedComp.score - storedComp.score) > tolerance) {
      return { ok: false, dScore };
    }
    if (Math.abs(recomputedComp.weight - storedComp.weight) > tolerance) {
      return { ok: false, dScore };
    }
  }

  return { ok: true, dScore };
}

export const REASON_CATEGORY_LABELS: Record<string, string> = {
  trend: 'Trend',
  momentum: 'Momentum',
  volume: 'Volume',
  volatility: 'Volatility',
  futures: 'Futures positioning',
  sentiment: 'Sentiment',
  htf: 'Higher timeframe',
};

function formatScoreWithSign(score: number): string {
  const formatted = score.toFixed(1);
  return score > 0 ? `+${formatted}` : formatted;
}

/**
 * The reason lines (without a leading dash), at most maxLines (default 5):
 * 1. engineReason, or v8 composite on perp 4h bars (no reason recorded) when it is null or empty.
 * 2. Up to three lines for the categories that push in the signal's direction, largest first.
 * 3. One line that starts with Against: for the largest category pushing the other way, when there is one.
 */
export function buildReasonLines(input: {
  side: SignalSide;
  engineReason: string | null;
  /** The engine's stored components. */
  stored: ReadonlyArray<{ category: string; score: number; weight: number }>;
  /** The recomputed signal, or null to build from the stored components only. */
  recomputed: CompositeSignal | null;
  maxLines?: number;
}): string[] {
  const maxLines = input.maxLines ?? 5;
  if (maxLines <= 0) {
    return [];
  }

  const firstLine =
    input.engineReason && input.engineReason.trim().length > 0
      ? input.engineReason
      : 'v8 composite on perp 4h bars (no reason recorded)';

  if (maxLines === 1) {
    return [firstLine];
  }

  const valid = input.stored.filter((c) => {
    if (!Number.isFinite(c.score) || !Number.isFinite(c.weight)) {
      return false;
    }
    const contrib = c.score * c.weight;
    return contrib !== 0;
  });

  const sorted = [...valid].sort((a, b) => {
    const absA = Math.abs(a.score * a.weight);
    const absB = Math.abs(b.score * b.weight);
    const diff = absB - absA;
    if (Math.abs(diff) > 1e-12) {
      return diff;
    }
    return a.category.localeCompare(b.category);
  });

  const agreeingCandidates: Array<{ category: string; score: number; weight: number }> = [];
  const opposingCandidates: Array<{ category: string; score: number; weight: number }> = [];

  for (const c of sorted) {
    const contrib = c.score * c.weight;
    const isAgreeing = input.side === 'long' ? contrib > 0 : contrib < 0;
    if (isAgreeing) {
      agreeingCandidates.push(c);
    } else {
      opposingCandidates.push(c);
    }
  }

  function formatCategoryLine(
    comp: { category: string; score: number; weight: number },
    isAgainst: boolean
  ): string {
    const label = REASON_CATEGORY_LABELS[comp.category] ?? comp.category;
    const scoreStr = formatScoreWithSign(comp.score);

    let description: string | null = null;
    if (input.recomputed && input.recomputed.components) {
      const rComp = input.recomputed.components.find((rc) => rc.category === comp.category);
      if (rComp && rComp.signals && rComp.signals.length > 0) {
        const targetDirection = comp.score > 0 ? 'bullish' : 'bearish';
        let bestSignal: (typeof rComp.signals)[number] | null = null;
        for (const sig of rComp.signals) {
          if (sig.direction === targetDirection) {
            if (!bestSignal || sig.strength > bestSignal.strength) {
              bestSignal = sig;
            }
          }
        }
        if (bestSignal && typeof bestSignal.description === 'string') {
          const cleaned = bestSignal.description
            .replace(/[\r\n\t]+/g, ' ')
            .slice(0, 160);
          description = cleaned;
        }
      }
    }

    let lineBody: string;
    if (description !== null) {
      lineBody = `${label} ${scoreStr}: ${description}`;
    } else {
      const wPct = Math.round(comp.weight * 100);
      lineBody = `${label} ${scoreStr} (weight ${wPct}%)`;
    }

    return isAgainst ? `Against: ${lineBody}` : lineBody;
  }

  const agreeingLines = agreeingCandidates.map((c) => formatCategoryLine(c, false));
  const againstLine =
    opposingCandidates.length > 0 ? formatCategoryLine(opposingCandidates[0], true) : null;

  const budget = maxLines - 1;

  if (againstLine !== null) {
    if (budget === 1) {
      return [firstLine, agreeingLines.length > 0 ? agreeingLines[0] : againstLine];
    }
    const numAgreeing = Math.min(agreeingLines.length, 3, budget - 1);
    return [firstLine, ...agreeingLines.slice(0, numAgreeing), againstLine];
  }

  const numAgreeing = Math.min(agreeingLines.length, 3, budget);
  return [firstLine, ...agreeingLines.slice(0, numAgreeing)];
}

/**
 * The whole step for one signal. Never throws.
 * - stored is null: lines from the engine reason alone plus the line
 *   The engine's score row was not found, source 'categories', parityOk null, dScore null.
 * - The recomputation returns null or throws: source 'categories', parityOk null, dScore null.
 * - Parity fails: source 'categories', parityOk false, dScore set, and the lines use NO description.
 * - Parity holds: source 'recomputed', parityOk true, dScore set, the lines use descriptions.
 */
export async function buildSignalReasons(
  args: {
    symbol: string;
    side: SignalSide;
    signalBarT: number;
    now: number;
    engineReason: string | null;
    stored: Pick<TraderScoreRecord, 'score' | 'components'> | null;
  },
  deps?: PerpScoreDeps
): Promise<SignalReasons> {
  try {
    const { symbol, side, signalBarT, now, engineReason, stored } = args;

    if (!stored) {
      const firstLine =
        engineReason && engineReason.trim().length > 0
          ? engineReason
          : 'v8 composite on perp 4h bars (no reason recorded)';
      return {
        lines: [firstLine, "The engine's score row was not found"],
        source: 'categories',
        parityOk: null,
        dScore: null,
      };
    }

    let recomputed: CompositeSignal | null = null;
    try {
      recomputed = await recomputePerpSignal(
        { symbol, barT: signalBarT, now },
        deps
      );
    } catch {
      recomputed = null;
    }

    if (!recomputed) {
      const lines = buildReasonLines({
        side,
        engineReason,
        stored: stored.components,
        recomputed: null,
      });
      return {
        lines,
        source: 'categories',
        parityOk: null,
        dScore: null,
      };
    }

    let parity: { ok: boolean; dScore: number };
    try {
      parity = checkScoreParity(stored, recomputed);
    } catch {
      parity = { ok: false, dScore: recomputed.score - stored.score };
    }

    if (!parity.ok) {
      const lines = buildReasonLines({
        side,
        engineReason,
        stored: stored.components,
        recomputed: null,
      });
      return {
        lines,
        source: 'categories',
        parityOk: false,
        // A difference that is not a number is stored as "not known", never as NaN.
        dScore: Number.isFinite(parity.dScore) ? parity.dScore : null,
      };
    }

    const lines = buildReasonLines({
      side,
      engineReason,
      stored: stored.components,
      recomputed,
    });
    return {
      lines,
      source: 'recomputed',
      parityOk: true,
      dScore: parity.dScore,
    };
  } catch {
    const firstLine =
      args.engineReason && args.engineReason.trim().length > 0
        ? args.engineReason
        : 'v8 composite on perp 4h bars (no reason recorded)';
    return {
      lines: [firstLine],
      source: 'categories',
      parityOk: null,
      dScore: null,
    };
  }
}
