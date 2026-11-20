import type { OHLCV } from '@/types/market';
import { type TailParams, tailCutoffs, tailSignal } from './tail';

/** The newest bar a seed writes must have closed at least this long ago, so its klines are final. */
export const SEED_SAFETY_MS = 900_000;

/** The parameters of the rule P1-A, as its lock registered them. */
export const P1A_TAIL_PARAMS: TailParams & { holdBars: number } = {
  lookbackBars: 1080,
  minReadings: 540,
  upperQ: 0.9,
  lowerQ: 0.1,
  holdBars: 4,
};

/** Open time of the newest bar that closed at or before now - SEED_SAFETY_MS. */
export function newestSeedBarT(now: number, barMs: number): number {
  if (!Number.isFinite(now) || !Number.isFinite(barMs) || barMs <= 0) {
    throw new RangeError('now and barMs must be finite numbers, and barMs must be positive');
  }
  return Math.floor((now - SEED_SAFETY_MS) / barMs) * barMs - barMs;
}

/** Closed bars needed for `readings` consecutive readings that each score a window of `window` bars. */
export function barsNeeded(readings: number, window: number): number {
  if (
    !Number.isInteger(readings) ||
    readings < 1 ||
    !Number.isInteger(window) ||
    window < 1
  ) {
    throw new RangeError('readings and window must be whole numbers of 1 or more');
  }
  return readings + window - 1;
}

/** One ascending series from kline pages: bars on the grid with timestamp <= lastBarT, one per timestamp (the first seen wins). */
export function mergePages(
  pages: ReadonlyArray<readonly OHLCV[]>,
  lastBarT: number,
  barMs: number
): OHLCV[] {
  if (!Number.isFinite(barMs) || barMs <= 0 || !Number.isFinite(lastBarT)) {
    throw new RangeError('barMs must be positive and lastBarT must be a finite number');
  }
  const seen = new Set<number>();
  const result: OHLCV[] = [];

  for (const page of pages) {
    for (const bar of page) {
      const t = bar.timestamp;
      if (!Number.isFinite(t) || t > lastBarT || t % barMs !== 0) {
        continue;
      }
      if (seen.has(t)) {
        continue;
      }
      seen.add(t);
      result.push(bar);
    }
  }

  result.sort((a, b) => a.timestamp - b.timestamp);
  return result;
}

export interface ReadingComparison {
  /** Stored rows whose computed reading is within the tolerance. */
  equal: number;
  /** Stored rows whose computed reading differs by more than the tolerance, or has no finite computed reading (computed: null). */
  different: Array<{ barT: number; stored: number; computed: number | null }>;
  /** Largest absolute difference among the stored rows that have a finite computed reading. 0 when there is none. */
  maxAbsDiff: number;
  /** Bar times with a finite computed reading and no stored row, oldest first. */
  toWrite: number[];
}

export function compareReadings(
  computed: ReadonlyArray<{ barT: number; value: number | null }>,
  stored: ReadonlyArray<{ barT: number; value: number }>,
  tolerance: number
): ReadingComparison {
  if (!Number.isFinite(tolerance) || tolerance < 0) {
    throw new RangeError('tolerance must be a finite number >= 0');
  }

  const computedMap = new Map<number, number | null>();
  for (const c of computed) {
    if (!computedMap.has(c.barT)) {
      const v = c.value !== null && Number.isFinite(c.value) ? c.value : null;
      computedMap.set(c.barT, v);
    }
  }

  let equal = 0;
  const different: Array<{ barT: number; stored: number; computed: number | null }> = [];
  let maxAbsDiff = 0;
  const storedBarTs = new Set<number>();

  for (const s of stored) {
    storedBarTs.add(s.barT);
    const compVal = computedMap.has(s.barT) ? computedMap.get(s.barT)! : null;
    if (compVal === null) {
      different.push({ barT: s.barT, stored: s.value, computed: null });
    } else {
      const diff = Math.abs(s.value - compVal);
      if (diff > maxAbsDiff) {
        maxAbsDiff = diff;
      }
      if (diff > tolerance) {
        different.push({ barT: s.barT, stored: s.value, computed: compVal });
      } else {
        equal++;
      }
    }
  }

  different.sort((a, b) => a.barT - b.barT);

  const toWriteSet = new Set<number>();
  for (const c of computed) {
    if (c.value !== null && Number.isFinite(c.value) && !storedBarTs.has(c.barT)) {
      toWriteSet.add(c.barT);
    }
  }
  const toWrite = Array.from(toWriteSet).sort((a, b) => a - b);

  return {
    equal,
    different,
    maxAbsDiff,
    toWrite,
  };
}

export interface TailCount {
  /** Bars judged: the newest countBars grid steps ending at lastBarT. */
  bars: number;
  /** Bars whose window held fewer than minReadings readings (no cutoffs, so no signal). */
  shortHistory: number;
  /** Bars with no finite reading of their own. */
  noReading: number;
  longSignals: number;
  shortSignals: number;
  /** Signals that would open a position under one position at a time with a hold of holdBars. */
  longEntries: number;
  shortEntries: number;
  /** The newest bar's window: how many readings it used, and its cutoffs. */
  newestUsed: number;
  newestUpper: number | null;
  newestLower: number | null;
}

export function countTailSignals(
  readings: ReadonlyArray<{ barT: number; value: number | null }>,
  q: { lastBarT: number; barMs: number; countBars: number } & TailParams & { holdBars: number }
): TailCount {
  if (
    !Number.isInteger(q.countBars) ||
    q.countBars < 1 ||
    !Number.isInteger(q.holdBars) ||
    q.holdBars < 1 ||
    !Number.isFinite(q.barMs) ||
    q.barMs <= 0 ||
    !Number.isFinite(q.lastBarT) ||
    q.lastBarT % q.barMs !== 0
  ) {
    throw new RangeError('Invalid countTailSignals arguments');
  }

  const history: Array<{ barT: number; value: number }> = [];
  const readingsMap = new Map<number, number | null>();

  for (const r of readings) {
    const isFiniteVal = r.value !== null && Number.isFinite(r.value);
    if (isFiniteVal) {
      history.push({ barT: r.barT, value: r.value as number });
    }
    if (!readingsMap.has(r.barT)) {
      readingsMap.set(r.barT, isFiniteVal ? (r.value as number) : null);
    }
  }

  let shortHistory = 0;
  let noReading = 0;
  let longSignals = 0;
  let shortSignals = 0;
  let longEntries = 0;
  let shortEntries = 0;

  let lastEntryBarT: number | null = null;
  let newestUsed = 0;
  let newestUpper: number | null = null;
  let newestLower: number | null = null;

  const startBarT = q.lastBarT - (q.countBars - 1) * q.barMs;

  for (let i = 0; i < q.countBars; i++) {
    const t = startBarT + i * q.barMs;
    const c = tailCutoffs(history, {
      barT: t,
      barMs: q.barMs,
      lookbackBars: q.lookbackBars,
      minReadings: q.minReadings,
      upperQ: q.upperQ,
      lowerQ: q.lowerQ,
    });

    if (i === q.countBars - 1) {
      newestUsed = c.used;
      newestUpper = c.upper;
      newestLower = c.lower;
    }

    if (c.upper === null) {
      shortHistory++;
    }

    const ownReading = readingsMap.has(t) ? readingsMap.get(t)! : null;
    if (ownReading === null) {
      noReading++;
    }

    const s = tailSignal(ownReading, c);
    if (s === 1) {
      longSignals++;
      if (lastEntryBarT === null || t >= lastEntryBarT + q.holdBars * q.barMs) {
        lastEntryBarT = t;
        longEntries++;
      }
    } else if (s === -1) {
      shortSignals++;
      if (lastEntryBarT === null || t >= lastEntryBarT + q.holdBars * q.barMs) {
        lastEntryBarT = t;
        shortEntries++;
      }
    }
  }

  return {
    bars: q.countBars,
    shortHistory,
    noReading,
    longSignals,
    shortSignals,
    longEntries,
    shortEntries,
    newestUsed,
    newestUpper,
    newestLower,
  };
}
