/**
 * Pure arithmetic for tail-based percentile cutoffs and signals.
 */

/** Type 7 quantile of an ascending array. The body is the lock's, statement for statement. */
export function quantileType7(sortedAscending: readonly number[], q: number): number {
  const n = sortedAscending.length;
  if (n === 0) return NaN;
  if (n === 1) return sortedAscending[0];
  if (q <= 0) return sortedAscending[0];
  if (q >= 1) return sortedAscending[n - 1];

  const idx = q * (n - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  if (lo === hi) return sortedAscending[lo];

  const frac = idx - lo;
  return sortedAscending[lo] * (1 - frac) + sortedAscending[hi] * frac;
}

export interface TailParams {
  lookbackBars: number;
  minReadings: number;
  upperQ: number;
  lowerQ: number;
}

export interface TailCutoffs {
  /** Null when fewer than minReadings readings were usable. */
  upper: number | null;
  lower: number | null;
  /** How many readings the cutoffs were computed from. */
  used: number;
  /** The window, both ends included: barT - lookbackBars * barMs to barT - barMs. */
  fromBarT: number;
  toBarT: number;
}

/**
 * The cutoffs of the bar that opens at barT, from the readings of the lookbackBars bars before it.
 * The window is a span of TIME. On a complete grid that is the lock's index window. A bar with no
 * stored reading is a missing reading in its slot, as a NaN is in the lock's series: it is not
 * counted, and the window never reaches further back to make up for it.
 */
export function tailCutoffs(
  history: ReadonlyArray<{ barT: number; value: number }>,
  q: { barT: number; barMs: number } & TailParams
): TailCutoffs {
  if (
    !Number.isFinite(q.barT) ||
    !Number.isFinite(q.barMs) ||
    q.barMs <= 0 ||
    q.barT % q.barMs !== 0 ||
    !Number.isInteger(q.lookbackBars) ||
    q.lookbackBars < 1 ||
    !Number.isInteger(q.minReadings) ||
    q.minReadings < 1 ||
    q.minReadings > q.lookbackBars ||
    !Number.isFinite(q.lowerQ) ||
    !Number.isFinite(q.upperQ) ||
    !(q.lowerQ > 0 && q.lowerQ < q.upperQ && q.upperQ < 1)
  ) {
    throw new RangeError('Invalid tailCutoffs arguments');
  }

  const fromBarT = q.barT - q.lookbackBars * q.barMs;
  const toBarT = q.barT - q.barMs;

  const seen = new Set<number>();
  const keptValues: number[] = [];

  for (let idx = 0; idx < history.length; idx++) {
    const row = history[idx];
    const t = row.barT;
    if (t < fromBarT || t > toBarT || t % q.barMs !== 0) {
      continue;
    }
    if (seen.has(t)) {
      continue;
    }
    seen.add(t);
    const v = row.value;
    if (Number.isFinite(v)) {
      keptValues.push(v);
    }
  }

  const used = keptValues.length;
  if (used < q.minReadings) {
    return {
      upper: null,
      lower: null,
      used,
      fromBarT,
      toBarT,
    };
  }

  keptValues.sort((a, b) => a - b);
  return {
    upper: quantileType7(keptValues, q.upperQ),
    lower: quantileType7(keptValues, q.lowerQ),
    used,
    fromBarT,
    toBarT,
  };
}

/** +1 long, -1 short, 0 nothing. */
export function tailSignal(
  reading: number | null,
  cutoffs: Pick<TailCutoffs, 'upper' | 'lower'>
): 1 | -1 | 0 {
  if (reading === null || !Number.isFinite(reading)) {
    return 0;
  }
  if (cutoffs.upper === null || cutoffs.lower === null) {
    return 0;
  }
  if (reading > cutoffs.upper && reading > 0) {
    return 1;
  }
  if (reading < cutoffs.lower && reading < 0) {
    return -1;
  }
  return 0;
}
