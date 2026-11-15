import { describe, expect, it } from 'vitest';
import { assembleMarketState } from './market-state';

describe('assembleMarketState', () => {
  const nowMs = Date.UTC(2026, 10, 15, 14, 0, 0); // 2026-11-15 14:00:00 UTC

  it('gives volatility.state null when regimeHigh is null', () => {
    const res = assembleMarketState({
      nowMs,
      regimeHigh: null,
      points: [],
    });

    expect(res.asOf).toBe(nowMs);
    expect(res.volatility).toEqual({ state: null });
  });

  it('gives volatility.state "high" when regimeHigh is true', () => {
    const res = assembleMarketState({
      nowMs,
      regimeHigh: true,
      points: [],
    });

    expect(res.asOf).toBe(nowMs);
    expect(res.volatility).toEqual({ state: 'high' });
  });

  it('gives volatility.state "normal" when regimeHigh is false', () => {
    const res = assembleMarketState({
      nowMs,
      regimeHigh: false,
      points: [],
    });

    expect(res.asOf).toBe(nowMs);
    expect(res.volatility).toEqual({ state: 'normal' });
  });

  it('populates release, positioning, and session correctly', () => {
    const res = assembleMarketState({
      nowMs,
      regimeHigh: true,
      points: [],
    });

    expect(res).toHaveProperty('asOf', nowMs);
    expect(res).toHaveProperty('volatility');
    expect(res).toHaveProperty('release');
    expect(res).toHaveProperty('positioning');
    expect(res).toHaveProperty('session');
    expect(res.positioning).toEqual({
      state: null,
      z: null,
      pointMs: null,
    });
    expect(typeof res.session).toBe('string');
  });
});
