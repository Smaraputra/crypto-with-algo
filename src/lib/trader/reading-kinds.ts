import { READING_KINDS, type ReadingKind } from './types';

/** The four price categories of the v8 score, in the fixed order price4 sums them. */
export const PRICE4_CATEGORIES = ['trend', 'momentum', 'volume', 'volatility'] as const;
export type Price4Category = (typeof PRICE4_CATEGORIES)[number];

/**
 * Fixed weights of price4: the swing_trading template weights of the four price categories
 * (0.27, 0.18, 0.09, 0.09) renormalised over their sum 0.63, written as exact fractions. They are
 * constants on purpose: a change of the template weights must not move a stored history. A test
 * pins them to the template.
 */
export const PRICE4_WEIGHTS: Readonly<Record<Price4Category, number>> = Object.freeze({
  trend: 3 / 7,
  momentum: 2 / 7,
  volume: 1 / 7,
  volatility: 1 / 7,
});

/** What a reading is taken from: the components of a score row and its SuperTrend direction. */
export interface ReadingRow {
  components: ReadonlyArray<{ category: string; score: number }>;
  supertrendDir?: number | null;
}

/** The score of the one entry with that category. Null when components is not an array, when there is no such entry or more than one, or when its score is not a finite number. */
export function categoryOfComponents(
  components: ReadonlyArray<{ category: string; score: number }>,
  category: string
): number | null {
  if (!Array.isArray(components)) {
    return null;
  }
  const entries = components.filter((c) => c && c.category === category);
  if (entries.length !== 1) {
    return null;
  }
  const score = entries[0].score;
  if (typeof score !== 'number' || !Number.isFinite(score)) {
    return null;
  }
  return score;
}

/** PRICE4_WEIGHTS applied to the four category scores, summed in the order of PRICE4_CATEGORIES. Null when any of the four is null or the sum is not a finite number. The stored `weight` of a component is never read. */
export function price4OfComponents(
  components: ReadonlyArray<{ category: string; score: number }>
): number | null {
  const trend = categoryOfComponents(components, 'trend');
  if (trend === null) {
    return null;
  }
  const momentum = categoryOfComponents(components, 'momentum');
  if (momentum === null) {
    return null;
  }
  const volume = categoryOfComponents(components, 'volume');
  if (volume === null) {
    return null;
  }
  const volatility = categoryOfComponents(components, 'volatility');
  if (volatility === null) {
    return null;
  }

  const val =
    PRICE4_WEIGHTS.trend * trend +
    PRICE4_WEIGHTS.momentum * momentum +
    PRICE4_WEIGHTS.volume * volume +
    PRICE4_WEIGHTS.volatility * volatility;

  if (!Number.isFinite(val)) {
    return null;
  }
  return val;
}

/**
 * The SuperTrend direction a scored bar's trend category voted with: the one signal named
 * 'SuperTrend' of the one component with the category 'trend'. 'bullish' is 1, 'bearish' is -1.
 * Null when there is no such single vote or it says anything else. Never throws. Reading the vote,
 * and not computing the indicator a second time, makes the stored direction the scorer's own by
 * construction.
 */
export function supertrendVoteOf(components: unknown): 1 | -1 | null {
  try {
    if (!Array.isArray(components)) {
      return null;
    }
    const trend = components.filter((c) => c !== null && typeof c === 'object' && c.category === 'trend');
    if (trend.length !== 1 || !Array.isArray(trend[0].signals)) {
      return null;
    }
    const votes = (trend[0].signals as unknown[]).filter(
      (v) => v !== null && typeof v === 'object' && (v as { name?: unknown }).name === 'SuperTrend'
    );
    if (votes.length !== 1) {
      return null;
    }
    const direction = (votes[0] as { direction?: unknown }).direction;
    return direction === 'bullish' ? 1 : direction === 'bearish' ? -1 : null;
  } catch {
    return null;
  }
}

/**
 * The reading of one kind from a score row: 'trend' and 'momentum' are categoryOfComponents,
 * 'price4' is price4OfComponents, 'supertrend' is row.supertrendDir when it is exactly 1 or -1.
 * Null when the row does not hold that reading. Throws a RangeError for a kind that is not in
 * READING_KINDS.
 */
export function readingOf(kind: ReadingKind, row: ReadingRow): number | null {
  if (!(READING_KINDS as readonly string[]).includes(kind)) {
    throw new RangeError(`kind must be one of ${READING_KINDS.join(', ')}`);
  }
  if (!row || typeof row !== 'object') {
    return null;
  }
  switch (kind) {
    case 'trend':
      return categoryOfComponents(row.components, 'trend');
    case 'momentum':
      return categoryOfComponents(row.components, 'momentum');
    case 'price4':
      return price4OfComponents(row.components);
    case 'supertrend':
      return row.supertrendDir === 1 ? 1 : row.supertrendDir === -1 ? -1 : null;
    default:
      return null;
  }
}

/** readingOf for every kind of READING_KINDS, as an object with exactly those keys. */
export function readingsOfRow(row: ReadingRow): Record<ReadingKind, number | null> {
  const result = {} as Record<ReadingKind, number | null>;
  for (const kind of READING_KINDS) {
    result[kind] = readingOf(kind, row);
  }
  return result;
}
