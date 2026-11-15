import { describe, expect, it } from 'vitest';
import { L4_PERIOD_MS } from '@/lib/signals/lab/candidates';
import type { RatioPoint } from '@/lib/signals/lab/factors';
import { positioningState, POSITIONING_Z_STRETCH } from './positioning';

function createPointsWithTargetZ(targetZ: number, cutoffMs: number): RatioPoint[] {
  const y: number[] = [];
  for (let k = 0; k < 179; k++) {
    y.push(k % 2 === 0 ? 2 : 4);
  }

  let low = 0.001;
  let high = 1000;
  for (let iter = 0; iter < 100; iter++) {
    const mid = (low + high) / 2;
    const all = [...y, mid];
    const mean = all.reduce((a, b) => a + b, 0) / all.length;
    const variance =
      all.reduce((a, b) => a + (b - mean) ** 2, 0) / (all.length - 1);
    const sd = Math.sqrt(variance);
    const z = (mid - mean) / sd;
    if (z < targetZ) {
      low = mid;
    } else {
      high = mid;
    }
  }

  const lastRatio = (low + high) / 2;
  const ratios = [...y, lastRatio];

  return ratios.map((ratio, index) => ({
    timestamp: cutoffMs - (179 - index) * L4_PERIOD_MS,
    longShortRatio: ratio,
  }));
}

describe('positioningState', () => {
  const nowMs = 1700000000000;
  const barClose = Math.floor(nowMs / L4_PERIOD_MS) * L4_PERIOD_MS;
  const cutoffMs = barClose - L4_PERIOD_MS;

  it('exports POSITIONING_Z_STRETCH as 2', () => {
    expect(POSITIONING_Z_STRETCH).toBe(2);
  });

  it('gives stretched_long for 180 points with last z at +2.5', () => {
    const points = createPointsWithTargetZ(2.5, cutoffMs);
    const res = positioningState(points, nowMs);

    expect(res.state).toBe('stretched_long');
    expect(res.z).toBeCloseTo(2.5, 4);
    expect(res.pointMs).toBe(cutoffMs);
  });

  it('gives stretched_short for 180 points with last z at -2 exactly', () => {
    const points = createPointsWithTargetZ(-2.0, cutoffMs);
    const res = positioningState(points, nowMs);

    expect(res.state).toBe('stretched_short');
    expect(res.z).toBeCloseTo(-2.0, 4);
    expect(res.pointMs).toBe(cutoffMs);
  });

  it('gives normal for 180 points with last z at +1.99', () => {
    const points = createPointsWithTargetZ(1.99, cutoffMs);
    const res = positioningState(points, nowMs);

    expect(res.state).toBe('normal');
    expect(res.z).toBeCloseTo(1.99, 4);
    expect(res.pointMs).toBe(cutoffMs);
  });

  it('gives all nulls when positioningZ returns a skip reason', () => {
    // Incomplete: fewer than 180 points
    const points50 = createPointsWithTargetZ(2.5, cutoffMs).slice(0, 50);
    const resIncomplete = positioningState(points50, nowMs);
    expect(resIncomplete).toEqual({
      state: null,
      z: null,
      pointMs: null,
    });

    // Stale: points do not reach cutoffMs
    const pointsStale = createPointsWithTargetZ(2.5, cutoffMs - L4_PERIOD_MS);
    const resStale = positioningState(pointsStale, nowMs);
    expect(resStale).toEqual({
      state: null,
      z: null,
      pointMs: null,
    });

    // No spread: all points identical
    const flatPoints: RatioPoint[] = Array.from({ length: 180 }, (_, k) => ({
      timestamp: cutoffMs - (179 - k) * L4_PERIOD_MS,
      longShortRatio: 1.5,
    }));
    const resFlat = positioningState(flatPoints, nowMs);
    expect(resFlat).toEqual({
      state: null,
      z: null,
      pointMs: null,
    });
  });

  it('does not use a point stamped later than barClose - 4h', () => {
    // 180 points ending at cutoffMs giving z = +2.5 (stretched_long)
    const points = createPointsWithTargetZ(2.5, cutoffMs);

    // Add a point stamped at barClose (cutoffMs + 4h) with extreme low ratio
    const futurePoint: RatioPoint = {
      timestamp: barClose,
      longShortRatio: 0.001,
    };
    const pointsWithFuture = [...points, futurePoint];

    const res = positioningState(pointsWithFuture, nowMs);
    expect(res.state).toBe('stretched_long');
    expect(res.z).toBeCloseTo(2.5, 4);
    expect(res.pointMs).toBe(cutoffMs);
  });
});
