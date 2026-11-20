import type { OHLCV } from '@/types/market';
import type { SignalLevelKey, SignalLevels, SignalSide, SignalTouches } from './types';

/**
 * Judges closed 1m bars against the four printed levels. Returns the touches after these bars.
 * A bar counts when its `timestamp` (open time) is at or after `fromMs`. The touch time is the
 * bar's CLOSE time (`timestamp + 60_000`).
 */
export function applyTouches(input: {
  side: SignalSide;
  levels: Pick<SignalLevels, 'tp1' | 'tp2' | 'sl1' | 'sl2'>;
  touches: SignalTouches;
  /** Closed 1m bars, oldest first. */
  bars: readonly OHLCV[];
  fromMs: number;
}): { touches: SignalTouches; newlyTouched: SignalLevelKey[]; trackedUntil: number | null } {
  const touches: SignalTouches = {
    tp1T: input.touches.tp1T,
    tp2T: input.touches.tp2T,
    sl1T: input.touches.sl1T,
    sl2T: input.touches.sl2T,
    ambiguous: [...input.touches.ambiguous],
  };

  const newlyTouched: SignalLevelKey[] = [];
  let trackedUntil: number | null = null;

  for (const bar of input.bars) {
    if (!Number.isFinite(bar.high) || !Number.isFinite(bar.low) || !Number.isFinite(bar.timestamp)) {
      continue;
    }

    if (bar.timestamp < input.fromMs) {
      continue;
    }

    const closeTime = bar.timestamp + 60_000;
    trackedUntil = closeTime;

    let sl1Hit = false;
    let sl2Hit = false;
    let tp1Hit = false;
    let tp2Hit = false;

    if (input.side === 'long') {
      sl1Hit = bar.low <= input.levels.sl1;
      sl2Hit = bar.low <= input.levels.sl2;
      tp1Hit = bar.high >= input.levels.tp1;
      tp2Hit = bar.high >= input.levels.tp2;
    } else {
      sl1Hit = bar.high >= input.levels.sl1;
      sl2Hit = bar.high >= input.levels.sl2;
      tp1Hit = bar.low <= input.levels.tp1;
      tp2Hit = bar.low <= input.levels.tp2;
    }

    const sl1New = sl1Hit && touches.sl1T === null;
    const sl2New = sl2Hit && touches.sl2T === null;
    const tp1New = tp1Hit && touches.tp1T === null;
    const tp2New = tp2Hit && touches.tp2T === null;

    // Stops before targets, tier 1 before tier 2
    const barNewlyTouched: SignalLevelKey[] = [];
    if (sl1New) {
      touches.sl1T = closeTime;
      barNewlyTouched.push('sl1');
    }
    if (sl2New) {
      touches.sl2T = closeTime;
      barNewlyTouched.push('sl2');
    }
    if (tp1New) {
      touches.tp1T = closeTime;
      barNewlyTouched.push('tp1');
    }
    if (tp2New) {
      touches.tp2T = closeTime;
      barNewlyTouched.push('tp2');
    }

    const hasNewStop = sl1New || sl2New;
    const hasNewTarget = tp1New || tp2New;
    if (hasNewStop && hasNewTarget) {
      for (const key of barNewlyTouched) {
        if (!touches.ambiguous.includes(key)) {
          touches.ambiguous.push(key);
        }
      }
    }

    newlyTouched.push(...barNewlyTouched);
  }

  return { touches, newlyTouched, trackedUntil };
}

/** Which side was touched first: 'target' when tp1T is earlier than sl1T, 'stop' when sl1T is earlier or both are in the same bar, 'neither' when both are null. */
export function firstTouch(touches: SignalTouches): 'target' | 'stop' | 'neither' {
  if (touches.tp1T === null && touches.sl1T === null) {
    return 'neither';
  }
  if (touches.tp1T !== null && touches.sl1T === null) {
    return 'target';
  }
  if (touches.sl1T !== null && touches.tp1T === null) {
    return 'stop';
  }
  if (touches.tp1T !== null && touches.sl1T !== null) {
    if (touches.tp1T < touches.sl1T) {
      return 'target';
    }
    return 'stop';
  }
  return 'neither';
}
