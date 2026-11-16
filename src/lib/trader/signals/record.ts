import type { TraderSignalRecord } from './types';
import { firstTouch } from './touches';

export interface SignalRecord {
  closed: number;
  firstTarget: number;
  firstStop: number;
  firstNeither: number;
  touched: { tp1: number; tp2: number; sl1: number; sl2: number };
  /** Mean of closed.grossPct over closed signals, or null when none. */
  meanGrossPct: number | null;
}

/** The running record over the signals that are closed (`closed !== null`). Signals without levels count in `closed` and in the mean and in `firstNeither`. */
export function summariseSignals(
  signals: ReadonlyArray<Pick<TraderSignalRecord, 'touches' | 'closed' | 'levels'>>
): SignalRecord {
  let closed = 0;
  let firstTarget = 0;
  let firstStop = 0;
  let firstNeither = 0;
  const touched = { tp1: 0, tp2: 0, sl1: 0, sl2: 0 };
  let grossPctSum = 0;

  for (const signal of signals) {
    if (signal.closed === null) {
      continue;
    }

    closed++;
    grossPctSum += signal.closed.grossPct;

    if (signal.levels === null) {
      firstNeither++;
    } else {
      const outcome = firstTouch(signal.touches);
      if (outcome === 'target') {
        firstTarget++;
      } else if (outcome === 'stop') {
        firstStop++;
      } else {
        firstNeither++;
      }

      if (signal.touches.tp1T !== null) {
        touched.tp1++;
      }
      if (signal.touches.tp2T !== null) {
        touched.tp2++;
      }
      if (signal.touches.sl1T !== null) {
        touched.sl1++;
      }
      if (signal.touches.sl2T !== null) {
        touched.sl2++;
      }
    }
  }

  const meanGrossPct = closed > 0 ? grossPctSum / closed : null;

  return {
    closed,
    firstTarget,
    firstStop,
    firstNeither,
    touched,
    meanGrossPct,
  };
}
