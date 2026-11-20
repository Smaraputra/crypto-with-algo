import { quantileType7 } from './tail';

export interface MedianGateParams {
  /** Open time of the signal bar. */
  barT: number;
  barMs: number;
  /** The window: this many bars before the signal bar. */
  lookbackBars: number;
  /** No median with fewer readings than this in the window. */
  minReadings: number;
}

export interface GateMedian {
  /** Null when fewer than minReadings readings were usable. */
  median: number | null;
  /** How many readings the median was computed from. */
  readingsUsed: number;
  /** The window, both ends included: barT - lookbackBars * barMs to barT - barMs. */
  fromBarT: number;
  toBarT: number;
}

export const MEDIAN_GATE_WHYS = ['open', 'gate_closed', 'gate_missing'] as const;
export type MedianGateWhy = (typeof MEDIAN_GATE_WHYS)[number];

export interface MedianGateResult extends GateMedian {
  open: boolean;
  why: MedianGateWhy;
  /** The gate reading of the signal bar, null when it was missing or not a finite number. */
  value: number | null;
}

/**
 * The median (type 7 quantile at 0.5) of the readings of the lookbackBars bars before the bar that
 * opens at barT. The window is the one tailCutoffs uses: a span of time, a bar without a reading is a
 * missing reading and the window never reaches further back to make up for it.
 */
export function gateMedian(
  history: ReadonlyArray<{ barT: number; value: number }>,
  params: MedianGateParams
): GateMedian {
  if (
    !Number.isFinite(params.barT) ||
    !Number.isFinite(params.barMs) ||
    params.barMs <= 0 ||
    params.barT % params.barMs !== 0 ||
    !Number.isInteger(params.lookbackBars) ||
    params.lookbackBars < 1 ||
    !Number.isInteger(params.minReadings) ||
    params.minReadings < 1 ||
    params.minReadings > params.lookbackBars
  ) {
    throw new RangeError('Invalid median gate arguments');
  }

  const fromBarT = params.barT - params.lookbackBars * params.barMs;
  const toBarT = params.barT - params.barMs;

  const seen = new Set<number>();
  const keptValues: number[] = [];

  for (let idx = 0; idx < history.length; idx++) {
    const row = history[idx];
    const t = row.barT;
    if (t < fromBarT || t > toBarT || t % params.barMs !== 0) {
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

  const readingsUsed = keptValues.length;
  if (readingsUsed < params.minReadings) {
    return {
      median: null,
      readingsUsed,
      fromBarT,
      toBarT,
    };
  }

  keptValues.sort((a, b) => a - b);
  return {
    median: quantileType7(keptValues, 0.5),
    readingsUsed,
    fromBarT,
    toBarT,
  };
}

/**
 * The gate of one coin: a long passes when its gate reading is ABOVE the median of the window, a
 * short when it is BELOW it. Equal to the median: closed. No finite gate reading, or no median
 * (too few readings): missing.
 */
export function medianGate(args: {
  value: number | null;
  history: ReadonlyArray<{ barT: number; value: number }>;
  side: 'long' | 'short';
  params: MedianGateParams;
}): MedianGateResult {
  if (args.side !== 'long' && args.side !== 'short') {
    throw new RangeError('Invalid median gate arguments');
  }

  const gate = gateMedian(args.history, args.params);
  const value = args.value !== null && Number.isFinite(args.value) ? args.value : null;

  if (value === null || gate.median === null) {
    return {
      ...gate,
      open: false,
      why: 'gate_missing',
      value,
    };
  }

  if (args.side === 'long') {
    if (value > gate.median) {
      return {
        ...gate,
        open: true,
        why: 'open',
        value,
      };
    }
    return {
      ...gate,
      open: false,
      why: 'gate_closed',
      value,
    };
  }

  if (value < gate.median) {
    return {
      ...gate,
      open: true,
      why: 'open',
      value,
    };
  }
  return {
    ...gate,
    open: false,
    why: 'gate_closed',
    value,
  };
}
