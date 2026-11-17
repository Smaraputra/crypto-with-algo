/**
 * Trend-rule signal reason builder.
 *
 * Formats indicator reasons for P1-A trend-rule entries from the v8 trend category
 * components (EMA cross, SMA trend, Ichimoku, SuperTrend).
 *
 * Indicator descriptions are printed only when a recomputation of the bar's
 * trend reading equals the engine's stored trend reading within TREND_PARITY_TOLERANCE (1e-6).
 * Otherwise the lines say the stored number and no description.
 *
 * Pure scoring recomputation and formatting: no Date.now(), no timer, and no
 * I/O except through the injected fetchOhlcv dependency.
 */

import type { OHLCV } from '@/types/market';
import type { CompositeSignal, SignalComponent } from '@/types/signal';
import type { TraderScoreRecord } from '@/lib/trader/types';
import type { SignalReasons, SignalSide } from './types';
import { fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import { getStyleConfig } from '@/lib/indicators/style-configs';
import { intervalToMs } from '@/lib/intervals';
import { dropOpenBars } from '@/lib/candle-ingestion';
import { scoreBar } from '@/lib/signals/score-bar';
import { DEFAULT_TEMPLATE_WEIGHTS } from '@/lib/models/signal-template';
import { PERP_SCORE_INTERVAL, PERP_SCORE_STYLE } from '@/lib/trader/perp-score';
import { trendOfComponents } from '@/lib/trader/trend-readings';

export const TREND_PARITY_TOLERANCE = 1e-6;
export const TREND_REASON_FALLBACK = 'v8 trend on perp 4h bars (no reason recorded)';

export interface TrendReasonDeps {
  /** Perpetual klines, oldest first, the forming bar last when present. */
  fetchOhlcv: (symbol: string, interval: string, limit: number) => Promise<OHLCV[]>;
}

/** fetchPerpKlinesOhlcv of '@/lib/binance-futures'. */
export const defaultTrendReasonDeps: TrendReasonDeps = {
  fetchOhlcv: (symbol: string, interval: string, limit: number) =>
    fetchPerpKlinesOhlcv(symbol, interval, limit),
};

/** The trend component of the bar that opened at barT, scored as the engine scores it, or null. Never throws. */
export async function recomputeTrendComponent(
  args: { symbol: string; barT: number; now: number },
  deps?: TrendReasonDeps
): Promise<SignalComponent | null> {
  try {
    const { symbol, barT, now } = args;
    const interval = PERP_SCORE_INTERVAL;
    const style = PERP_SCORE_STYLE;
    const profile = getStyleConfig(style);
    const want = profile.recommendedCandles;
    const barMs = intervalToMs(interval);

    if (!Number.isFinite(barT) || !Number.isFinite(now)) {
      return null;
    }
    if (barT % barMs !== 0) {
      return null;
    }
    if (now < barT + barMs) {
      return null;
    }

    const resolvedDeps = deps ?? defaultTrendReasonDeps;
    let raw: OHLCV[];
    try {
      raw = await resolvedDeps.fetchOhlcv(symbol, interval, want + 2);
    } catch {
      return null;
    }

    if (!Array.isArray(raw)) {
      return null;
    }

    const window = dropOpenBars(raw, interval, now)
      .filter((b) => b.timestamp <= barT)
      .slice(-want);

    if (window.length === 0 || window[window.length - 1].timestamp !== barT) {
      return null;
    }

    if (window.length < want) {
      return null;
    }

    for (let i = 1; i < window.length; i++) {
      if (window[i].timestamp <= window[i - 1].timestamp) {
        return null;
      }
    }

    let signal: CompositeSignal;
    try {
      signal = scoreBar({
        candles: window,
        symbol,
        interval,
        style,
        futures: null,
        sentiment: null,
        weights: DEFAULT_TEMPLATE_WEIGHTS[style],
        htfContext: null,
      });
    } catch {
      return null;
    }

    const trendComponents = signal?.components?.filter((c) => c.category === 'trend') ?? [];
    if (trendComponents.length !== 1) {
      return null;
    }

    return trendComponents[0];
  } catch {
    return null;
  }
}

function formatStoredTrend(score: number): string {
  const formatted = score.toFixed(1);
  if (formatted === '0.0' || formatted === '-0.0') {
    return 'Trend 0.0';
  }
  return score > 0 ? `Trend +${formatted}` : `Trend ${formatted}`;
}

function cleanSignalDescription(sig: { name: string; description?: string }): string {
  if (typeof sig.description === 'string' && sig.description.trim().length > 0) {
    const cleaned = sig.description.replace(/[\r\n\t]+/g, ' ').slice(0, 160);
    if (cleaned.length > 0) {
      return cleaned;
    }
  }
  return sig.name;
}

/** The lines (without a leading dash), at most maxLines (default 5). */
export function buildTrendReasonLines(input: {
  side: SignalSide;
  engineReason: string | null;
  /** The engine's stored trend reading, or null when the score row has none. */
  storedTrend: number | null;
  /** The recomputed trend component, or null to build from the stored reading only. */
  recomputed: SignalComponent | null;
  maxLines?: number;
}): string[] {
  const maxLines = input.maxLines ?? 5;
  if (maxLines <= 0) {
    return [];
  }

  const line1 =
    input.engineReason && input.engineReason.trim().length > 0
      ? input.engineReason
      : TREND_REASON_FALLBACK;

  if (maxLines === 1) {
    return [line1];
  }

  if (!input.recomputed) {
    const line2 =
      input.storedTrend === null || !Number.isFinite(input.storedTrend)
        ? "The engine's trend reading was not found"
        : formatStoredTrend(input.storedTrend);
    return [line1, line2];
  }

  const targetAgreeing = input.side === 'long' ? 'bullish' : 'bearish';
  const targetOpposing = input.side === 'long' ? 'bearish' : 'bullish';

  const rawSignals = Array.isArray(input.recomputed.signals) ? input.recomputed.signals : [];

  const agreeing = rawSignals.filter((s) => s.direction === targetAgreeing);
  const opposing = rawSignals.filter((s) => s.direction === targetOpposing);

  const sortSignals = (
    a: { name: string; strength: number },
    b: { name: string; strength: number }
  ) => {
    if (b.strength !== a.strength) {
      return b.strength - a.strength;
    }
    return a.name.localeCompare(b.name);
  };

  agreeing.sort(sortSignals);
  opposing.sort(sortSignals);

  const agreeingLines = agreeing.map(cleanSignalDescription);
  const againstLine =
    opposing.length > 0 ? `Against: ${cleanSignalDescription(opposing[0])}` : null;

  const budget = maxLines - 1;

  if (againstLine !== null) {
    if (budget === 1) {
      return [line1, agreeingLines.length > 0 ? agreeingLines[0] : againstLine];
    }
    const numAgreeing = Math.min(agreeingLines.length, 3, budget - 1);
    return [line1, ...agreeingLines.slice(0, numAgreeing), againstLine];
  }

  const numAgreeing = Math.min(agreeingLines.length, 3, budget);
  return [line1, ...agreeingLines.slice(0, numAgreeing)];
}

/** The whole step for one trend-rule signal. Same arguments as buildSignalReasons. Never throws. */
export async function buildTrendReasons(
  args: {
    symbol: string;
    side: SignalSide;
    signalBarT: number;
    now: number;
    engineReason: string | null;
    stored: Pick<TraderScoreRecord, 'score' | 'components'> | null;
  },
  deps?: TrendReasonDeps
): Promise<SignalReasons> {
  // Outside the try, so it must not throw whatever it is handed.
  const line1 =
    typeof args?.engineReason === 'string' && args.engineReason.trim().length > 0
      ? args.engineReason
      : TREND_REASON_FALLBACK;

  try {
    const { symbol, side, signalBarT, now, engineReason, stored } = args;

    if (!stored) {
      return {
        lines: [line1, "The engine's score row was not found"],
        source: 'categories',
        parityOk: null,
        dScore: null,
      };
    }

    const storedTrend =
      Array.isArray(stored.components) ? trendOfComponents(stored.components) : null;

    if (storedTrend === null) {
      const lines = buildTrendReasonLines({
        side,
        engineReason,
        storedTrend: null,
        recomputed: null,
      });
      return {
        lines,
        source: 'categories',
        parityOk: null,
        dScore: null,
      };
    }

    let recomputed: SignalComponent | null = null;
    try {
      recomputed = await recomputeTrendComponent(
        { symbol, barT: signalBarT, now },
        deps
      );
    } catch {
      recomputed = null;
    }

    if (
      !recomputed ||
      typeof recomputed.score !== 'number' ||
      !Number.isFinite(recomputed.score)
    ) {
      const lines = buildTrendReasonLines({
        side,
        engineReason,
        storedTrend,
        recomputed: null,
      });
      return {
        lines,
        source: 'categories',
        parityOk: null,
        dScore: null,
      };
    }

    const d = recomputed.score - storedTrend;
    if (Math.abs(d) > TREND_PARITY_TOLERANCE) {
      const lines = buildTrendReasonLines({
        side,
        engineReason,
        storedTrend,
        recomputed: null,
      });
      return {
        lines,
        source: 'categories',
        parityOk: false,
        dScore: Number.isFinite(d) ? d : null,
      };
    }

    const lines = buildTrendReasonLines({
      side,
      engineReason,
      storedTrend,
      recomputed,
    });
    return {
      lines,
      source: 'recomputed',
      parityOk: true,
      dScore: d,
    };
  } catch {
    return {
      lines: [line1],
      source: 'categories',
      parityOk: null,
      dScore: null,
    };
  }
}
