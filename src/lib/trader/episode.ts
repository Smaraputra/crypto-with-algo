/** One stored reading of a coin: the open time of its bar and the value. */
export interface EpisodeReading {
  barT: number;
  value: number;
}

export type Freshness =
  | { fresh: true; why: 'rearmed'; decidedAtBarT: number }
  | { fresh: false; why: 'still_on' | 'no_rearm_in_window'; decidedAtBarT: number | null };

/**
 * Whether a signal on the bar that opened at `barT` is the FIRST of its episode.
 * Going back from the bar before it, bar by bar, at most `maxBars` bars: the first DECISIVE bar decides.
 */
export function signalFreshness(args: {
  side: 'long' | 'short';
  barT: number;
  barMs: number;
  /** How many bars back to look, at least 1. */
  maxBars: number;
  /** Stored readings of the coin, in any order, duplicates allowed (the first row of a bar wins). */
  history: readonly EpisodeReading[];
  /** The entry cutoffs of bar barT: a long signal is a reading above `upper` and above 0, a short one below `lower` and below 0. */
  upper: number;
  lower: number;
  /** The re-arm cutoffs of bar barT (the 60th and 40th percentile for T80). */
  rearmUpper: number;
  rearmLower: number;
  /**
   * The cutoffs each earlier bar had on ITS OWN bar (its own window of readings), or null when that
   * bar had too few readings to rank (it is then skipped). Absent: every earlier bar is judged on the
   * cutoffs of bar barT. The cutoffs move a little with every bar, so a bar that was a signal on its
   * own bar can read as "between the lines" one bar later: judging it on its own cutoffs is what the
   * engine decided at the time (Opus review of engine version 8, 2026-11-21).
   */
  cutoffsAt?: (earlierBarT: number) => { upper: number; lower: number; rearmUpper: number; rearmLower: number } | null;
}): Freshness {
  const { side, barT, barMs, maxBars, history, upper, lower, rearmUpper, rearmLower } = args;

  if (
    side !== 'long' &&
    side !== 'short'
  ) {
    throw new RangeError('side must be either long or short');
  }

  if (
    !Number.isFinite(barT) ||
    !Number.isFinite(barMs) ||
    barMs <= 0 ||
    !Number.isInteger(maxBars) ||
    maxBars < 1 ||
    !Number.isFinite(upper) ||
    !Number.isFinite(lower) ||
    !Number.isFinite(rearmUpper) ||
    !Number.isFinite(rearmLower) ||
    rearmUpper > upper ||
    rearmLower < lower
  ) {
    throw new RangeError('Invalid arguments for signalFreshness');
  }

  // The first row of history with that barT and a finite value wins.
  const readings = new Map<number, number>();
  if (Array.isArray(history)) {
    for (const row of history) {
      if (row && Number.isFinite(row.barT) && Number.isFinite(row.value)) {
        if (!readings.has(row.barT)) {
          readings.set(row.barT, row.value);
        }
      }
    }
  }

  for (let k = 1; k <= maxBars; k++) {
    const targetT = barT - k * barMs;
    const value = readings.get(targetT);
    if (value === undefined) {
      continue;
    }
    let up = upper;
    let lo = lower;
    let rUp = rearmUpper;
    let rLo = rearmLower;
    if (args.cutoffsAt !== undefined) {
      const own = args.cutoffsAt(targetT);
      if (own === null) {
        continue;
      }
      up = own.upper;
      lo = own.lower;
      rUp = own.rearmUpper;
      rLo = own.rearmLower;
    }

    if (side === 'long') {
      // Signal test comes first: a bar that is a signal bar is never read as a re-arm bar
      if (value > up && value > 0) {
        return { fresh: false, why: 'still_on', decidedAtBarT: targetT };
      }
      if (value <= rUp || value <= 0) {
        return { fresh: true, why: 'rearmed', decidedAtBarT: targetT };
      }
    } else {
      // Short side
      if (value < lo && value < 0) {
        return { fresh: false, why: 'still_on', decidedAtBarT: targetT };
      }
      if (value >= rLo || value >= 0) {
        return { fresh: true, why: 'rearmed', decidedAtBarT: targetT };
      }
    }
  }

  return { fresh: false, why: 'no_rearm_in_window', decidedAtBarT: null };
}
