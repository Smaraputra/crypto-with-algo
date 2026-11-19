import type { TraderScoreRecord } from '@/lib/trader/types';
import { PRICE4_CATEGORIES, categoryOfComponents, type Price4Category } from '@/lib/trader/reading-kinds';
import type { SignalReasons, SignalSide } from './types';

export const PRICE4_REASON_FALLBACK = 'v8 price composite on perp 4h bars (no reason recorded)';

/** How each category is named in a reason line. */
export const PRICE4_CATEGORY_LABELS: Readonly<Record<Price4Category, string>> = {
  trend: 'Trend',
  momentum: 'Momentum',
  volume: 'Volume',
  volatility: 'Volatility',
};

/** The weight of each category as the fraction printed in a reason line. A test holds them equal to PRICE4_WEIGHTS. */
export const PRICE4_WEIGHT_LABELS: Readonly<Record<Price4Category, string>> = {
  trend: '3/7',
  momentum: '2/7',
  volume: '1/7',
  volatility: '1/7',
};

function formatSignedScore(score: number): string {
  const formatted = score.toFixed(1);
  if (formatted === '0.0' || formatted === '-0.0') {
    return '0.0';
  }
  return score > 0 ? `+${formatted}` : formatted;
}

/**
 * The lines (without a leading dash): the engine's reason, then one line per price category in the
 * order of PRICE4_CATEGORIES, at most maxLines (default 5). `components` null: the score row was
 * not found.
 */
export function buildPrice4ReasonLines(input: {
  engineReason: string | null;
  components: ReadonlyArray<{ category: string; score: number }> | null;
  maxLines?: number;
}): string[] {
  const maxLines = input.maxLines ?? 5;
  if (maxLines <= 0) {
    return [];
  }

  const line1 =
    typeof input.engineReason === 'string' && input.engineReason.trim().length > 0
      ? input.engineReason
      : PRICE4_REASON_FALLBACK;

  if (maxLines === 1) {
    return [line1];
  }

  if (input.components === null) {
    return [line1, "The engine's score row was not found"];
  }

  const categoryLines: string[] = [];
  const budget = maxLines - 1;

  for (const category of PRICE4_CATEGORIES) {
    if (categoryLines.length >= budget) {
      break;
    }
    const label = PRICE4_CATEGORY_LABELS[category];
    const weightLabel = PRICE4_WEIGHT_LABELS[category];
    const score = categoryOfComponents(input.components, category);
    if (score !== null) {
      categoryLines.push(`${label} ${formatSignedScore(score)} (weight ${weightLabel})`);
    } else {
      categoryLines.push(`${label}: not in the score row`);
    }
  }

  return [line1, ...categoryLines];
}

/** The whole step for one signal of the price composite rule. Same arguments as buildTrendReasons. Never throws. */
export async function buildPrice4Reasons(args: {
  symbol: string;
  side: SignalSide;
  signalBarT: number;
  now: number;
  engineReason: string | null;
  stored: Pick<TraderScoreRecord, 'score' | 'components'> | null;
}): Promise<SignalReasons> {
  const line1 =
    typeof args?.engineReason === 'string' && args.engineReason.trim().length > 0
      ? args.engineReason
      : PRICE4_REASON_FALLBACK;

  try {
    if (!args || typeof args !== 'object') {
      return {
        lines: [line1],
        source: 'categories',
        parityOk: null,
        dScore: null,
      };
    }

    const { engineReason, stored } = args;
    const components = stored
      ? Array.isArray(stored.components)
        ? stored.components
        : []
      : null;

    const lines = buildPrice4ReasonLines({
      engineReason,
      components,
    });

    return {
      lines,
      source: 'categories',
      parityOk: null,
      dScore: null,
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
