import { L4_PERIOD_MS } from '@/lib/signals/lab/candidates';
import { positioningZ, type RatioPoint } from '@/lib/signals/lab/factors';

export const POSITIONING_Z_STRETCH = 2;

export interface PositioningState {
  state: 'stretched_long' | 'stretched_short' | 'normal' | null;
  z: number | null;
  pointMs: number | null;
}

export function positioningState(
  points: readonly RatioPoint[],
  nowMs: number
): PositioningState {
  if (!Number.isFinite(nowMs)) {
    return {
      state: null,
      z: null,
      pointMs: null,
    };
  }

  const barClose = Math.floor(nowMs / L4_PERIOD_MS) * L4_PERIOD_MS;
  const result = positioningZ(points, barClose);

  if (typeof result === 'string') {
    return {
      state: null,
      z: null,
      pointMs: null,
    };
  }

  let state: 'stretched_long' | 'stretched_short' | 'normal';
  if (result.z >= POSITIONING_Z_STRETCH) {
    state = 'stretched_long';
  } else if (result.z <= -POSITIONING_Z_STRETCH) {
    state = 'stretched_short';
  } else {
    state = 'normal';
  }

  return {
    state,
    z: result.z,
    pointMs: result.latestTimestamp,
  };
}
