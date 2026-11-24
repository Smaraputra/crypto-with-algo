import { describe, expect, it, vi } from 'vitest';
import type { OHLCV } from '@/types/market';
import { FAST_STATE_LOCK } from './fast-state-v1';
import type { SimTrade } from './fast-state-sim';
import {
  rowsToBars,
  SignatureRefusal,
  assertSigned,
  buildReadings,
  circularBlockLowerBound,
  coverageProblems,
  fundingProblems,
  fundingStats,
  gapCount,
  judgeTrial,
  parseArgs,
  runCli,
  summarizeTrades,
  thirdsMeans,
} from './fast-state-run';

/** A reproducible noise in [-1, 1) (a tiny LCG), so the series are fixed without the code under test. */
function noise(n: number, seed: number): number[] {
  let s = seed;
  const out: number[] = [];
  for (let i = 0; i < n; i++) {
    s = (s * 1664525 + 1013904223) % 4294967296;
    out.push((s / 4294967296) * 2 - 1);
  }
  return out;
}

const JUDGE = { alpha: 0.05, trialCount: 18, blockDays: 10, resamples: 2000, seed: 20261124 };

describe('thirdsMeans', () => {
  it('splits into three equal consecutive parts, the remainder going to the last', () => {
    // 7 days: parts of 2, 2 and 3
    const [a, b, c] = thirdsMeans([1, 3, 10, 20, 100, 200, 300]);
    expect(a).toBe(2);
    expect(b).toBe(15);
    expect(c).toBe(200);
    // 9 days: 3, 3, 3
    expect(thirdsMeans([1, 1, 1, 2, 2, 2, 3, 3, 3])).toEqual([1, 2, 3]);
  });
});

describe('circularBlockLowerBound', () => {
  it('is deterministic for a fixed seed and changes with the seed', () => {
    const days = noise(300, 7).map((x) => x * 0.01 + 0.002);
    const o = { blockDays: 10, resamples: 1000, level: 0.9972, seed: 5 };
    const a = circularBlockLowerBound(days, o);
    expect(circularBlockLowerBound(days, o)).toBe(a);
    expect(circularBlockLowerBound(days, { ...o, seed: 6 })).not.toBe(a);
  });

  it('equals the constant of a constant series and sits below the sample mean otherwise', () => {
    expect(circularBlockLowerBound(new Array(50).fill(0.003), { blockDays: 10, resamples: 500, level: 0.99, seed: 1 })).toBeCloseTo(
      0.003,
      12
    );
    const days = noise(400, 11).map((x) => x * 0.01 + 0.001);
    const m = days.reduce((s, x) => s + x, 0) / days.length;
    const lb = circularBlockLowerBound(days, { blockDays: 10, resamples: 2000, level: 0.99, seed: 1 });
    expect(lb).toBeLessThan(m);
    // roughly mean - 2.3 standard errors: sd 0.0058 / sqrt(400)
    expect(lb).toBeGreaterThan(m - 5 * (0.0058 / Math.sqrt(400)));
  });
});

describe('circularBlockLowerBound blocks', () => {
  const opts = { resamples: 4000, level: 0.9972, seed: 3 };

  it('is lower (more conservative) with blocks of 10 than with blocks of 1 on a strongly autocorrelated series', () => {
    // runs of 20 equal days alternating +0.03 and -0.01 around the mean +0.01
    const days: number[] = [];
    for (let i = 0; i < 400; i++) days.push(Math.floor(i / 20) % 2 === 0 ? 0.03 : -0.01);
    const m = days.reduce((s, x) => s + x, 0) / days.length;
    expect(m).toBeCloseTo(0.01, 12);
    const b1 = circularBlockLowerBound(days, { ...opts, blockDays: 1 });
    const b10 = circularBlockLowerBound(days, { ...opts, blockDays: 10 });
    expect(b10).toBeLessThan(b1);
    // the blocks of 10 widen the interval materially, not by rounding
    expect(b1 - b10).toBeGreaterThan(0.0005);
  });

  it('wraps around the end: a block that starts near the end continues at the start', () => {
    // one block as long as the series covers every day exactly once from any start only with a circular
    // wrap, so every resample has the sample mean and the bound equals it at any level
    const days = [1, 0, 0, 0, 0, 0, 0, 0, 0, 5];
    const mean = 0.6;
    for (const level of [0.6, 0.99, 0.9999]) {
      expect(circularBlockLowerBound(days, { blockDays: 10, resamples: 500, level, seed: 9 })).toBeCloseTo(mean, 12);
    }
  });
});

describe('judgeTrial', () => {
  it('passes a series with a known positive mean in every third', () => {
    const d = noise(900, 3).map((x) => x * 0.002 + 0.002);
    const j = judgeTrial(d, JUDGE);
    expect(j.level).toBeCloseTo(1 - 0.05 / 18, 12);
    expect(j.mean).toBeGreaterThan(0.0015);
    expect(j.lowerBound).toBeGreaterThan(0);
    expect(j.thirds.every((m) => m > 0)).toBe(true);
    expect(j.pass).toBe(true);
  });

  it('fails a zero-mean series', () => {
    const raw = noise(900, 4);
    const m = raw.reduce((s, x) => s + x, 0) / raw.length;
    const d = raw.map((x) => (x - m) * 0.002);
    const j = judgeTrial(d, JUDGE);
    expect(Math.abs(j.mean)).toBeLessThan(1e-12);
    expect(j.lowerBound).toBeLessThan(0);
    expect(j.pass).toBe(false);
  });

  it('fails when one third is negative although the bound is above zero', () => {
    // 900 days: third 1 and 2 at +0.01, third 3 at -0.0005: mean +0.0065, a tiny noise
    const d = noise(900, 5).map((x, i) => x * 0.0005 + (i < 600 ? 0.01 : -0.0005));
    const j = judgeTrial(d, JUDGE);
    expect(j.lowerBound).toBeGreaterThan(0);
    expect(j.thirds[2]).toBeLessThan(0);
    expect(j.pass).toBe(false);
  });
});

describe('refusal without a signature', () => {
  it('assertSigned throws SignatureRefusal for a null signature and passes a signature', () => {
    expect(() => assertSigned({ signature: null })).toThrow(SignatureRefusal);
    expect(() => assertSigned({ signature: { by: 'owner', date: '2026-11-24', words: 'sign', textCommit: 'abc' } })).not.toThrow();
  });

  it('the shipped lock carries the owner signature for the text at f2769be0', () => {
    expect(FAST_STATE_LOCK.signature).toEqual({
      by: 'owner',
      date: '2026-11-24',
      words: 'Sign as written',
      textCommit: 'f2769be049f9add1b141403f513124901ecb5d87',
    });
  });

  it('runCli exits 2 before reading any file when the lock is unsigned and --check-only is absent', async () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const code = await runCli(
      ['--dataset-dir', '/nonexistent/a', '--funding-dir', '/nonexistent/b', '--out', '/nonexistent/c.json'],
      { lock: { ...FAST_STATE_LOCK, signature: null }, log: () => undefined }
    );
    expect(code).toBe(2);
    expect(err.mock.calls.join(' ')).toContain('not signed');
    err.mockRestore();
  });

  it('--check-only is not refused: it proceeds to the data checks (and fails here on the missing directory)', async () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const code = await runCli(
      ['--dataset-dir', '/nonexistent/a', '--funding-dir', '/nonexistent/b', '--out', '/nonexistent/c.json', '--check-only'],
      { log: () => undefined }
    );
    expect(code).toBe(1);
    err.mockRestore();
  });
});

describe('parseArgs', () => {
  it('reads the flags and rejects unknown and missing ones', () => {
    const a = parseArgs(['--dataset-dir', 'd', '--funding-dir', 'f', '--out', 'o.json', '--check-only', '--commit', 'abc']);
    expect(a).toEqual({ datasetDir: 'd', fundingDir: 'f', out: 'o.json', checkOnly: true, commit: 'abc' });
    expect(parseArgs(['--dataset-dir', 'd', '--funding-dir', 'f', '--out', 'o']).checkOnly).toBe(false);
    expect(() => parseArgs(['--dataset-dir', 'd', '--funding-dir', 'f'])).toThrow();
    expect(() => parseArgs(['--dataset-dir', 'd', '--funding-dir', 'f', '--out', 'o', '--allow-lockbox'])).toThrow();
  });
});

describe('data checks', () => {
  const H = 3_600_000;
  const bars = (from: number, to: number, ms: number): OHLCV[] => {
    const out: OHLCV[] = [];
    for (let t = from; t <= to; t += ms) out.push({ timestamp: t, open: 1, high: 1, low: 1, close: 1, volume: 1 });
    return out;
  };
  const span = { dataStartMs: Date.UTC(2022, 0, 1), endMs: Date.UTC(2022, 0, 3) };

  it('accepts bars covering the start to the last bar before the span end', () => {
    const b4 = bars(span.dataStartMs, span.endMs - 4 * H, 4 * H);
    const b1 = bars(span.dataStartMs, span.endMs - H, H);
    expect(coverageProblems('X', b4, b1, span)).toEqual([]);
  });

  it('reports a late start, an early end, a bar at the span end and a disorder', () => {
    const b4 = bars(span.dataStartMs + 4 * H, span.endMs - 4 * H, 4 * H);
    const b1 = bars(span.dataStartMs, span.endMs, H); // opens at the span end
    const p = coverageProblems('X', b4, b1, span);
    expect(p.some((x) => x.includes('4h') && x.includes('after the data start'))).toBe(true);
    expect(p.some((x) => x.includes('1h') && x.includes('at or after the span end'))).toBe(true);
    const short = bars(span.dataStartMs, span.endMs - 12 * H, 4 * H);
    expect(coverageProblems('X', short, bars(span.dataStartMs, span.endMs - H, H), span).some((x) => x.includes('does not reach'))).toBe(true);
    const bad = bars(span.dataStartMs, span.endMs - H, H);
    [bad[3], bad[4]] = [bad[4], bad[3]];
    expect(coverageProblems('X', bars(span.dataStartMs, span.endMs - 4 * H, 4 * H), bad, span).some((x) => x.includes('ascending'))).toBe(true);
  });

  it('counts the missing slots', () => {
    const b = bars(0, 9 * H, H).filter((x) => x.timestamp !== 3 * H && x.timestamp !== 4 * H);
    expect(gapCount(b, H)).toBe(2);
  });
});

describe('funding coverage', () => {
  const H = 3_600_000;
  const lock = { dataStartMs: Date.UTC(2022, 0, 1), decisionSpan: { endMs: Date.UTC(2022, 0, 11) } };
  /** A clean 8h grid from the data start to the last settlement before the span end. */
  const grid = (): Array<{ t: number; rate: number }> => {
    const out: Array<{ t: number; rate: number }> = [];
    for (let t = lock.dataStartMs; t < lock.decisionSpan.endMs; t += 8 * H) out.push({ t, rate: 0.0001 });
    return out;
  };

  it('gives no problem for a clean 8h grid and none for exactly 8h edges', () => {
    expect(fundingProblems('X', grid(), lock)).toEqual([]);
    // first settlement exactly 8h after the start and last exactly 8h before the end are allowed
    const rows = grid().slice(1);
    expect(fundingProblems('X', rows, lock)).toEqual([]);
  });

  it('reports a settlement time that is not a whole hour', () => {
    const rows = grid();
    rows[10] = { ...rows[10], t: rows[10].t + 60_000 };
    expect(fundingProblems('X', rows, lock).some((p) => p.includes('whole hour'))).toBe(true);
  });

  it('reports a 9h gap', () => {
    const rows = grid().map((r, i) => (i >= 10 ? { ...r, t: r.t + H } : r));
    const p = fundingProblems('X', rows, lock);
    expect(p.some((x) => x.includes('gap of 9h'))).toBe(true);
    expect(p.some((x) => x.includes('whole hour'))).toBe(false);
  });

  it('reports a late first row', () => {
    const p = fundingProblems('X', grid().slice(2), lock);
    expect(p.some((x) => x.includes('first settlement'))).toBe(true);
  });

  it('reports an early last row', () => {
    const rows = grid();
    const p = fundingProblems('X', rows.slice(0, rows.length - 2), lock);
    expect(p.some((x) => x.includes('last settlement'))).toBe(true);
  });

  it('reports an empty span and ignores rows outside the span', () => {
    const outside = [
      { t: lock.dataStartMs - 8 * H, rate: 0 },
      { t: lock.decisionSpan.endMs, rate: 0 },
    ];
    expect(fundingProblems('X', outside, lock).some((x) => x.includes('no settlements'))).toBe(true);
    // a stray row at the span end is not counted and does not hide an early end
    const rows = [...grid().slice(0, -2), outside[1]];
    expect(fundingProblems('X', rows, lock).some((x) => x.includes('last settlement'))).toBe(true);
  });

  it('fundingStats gives the in-span count, first, last and the maximum gap', () => {
    const rows = grid().map((r, i) => (i >= 10 ? { ...r, t: r.t + H } : r));
    const s = fundingStats(rows, lock);
    expect(s.rowsInSpan).toBe(30);
    expect(s.first).toBe(lock.dataStartMs);
    expect(s.last).toBe(rows[29].t);
    expect(s.maxGapMs).toBe(9 * H);
    expect(fundingStats([], lock)).toEqual({ rowsInSpan: 0, first: null, last: null, maxGapMs: null });
  });
});

describe('summarizeTrades', () => {
  const trade = (over: Partial<SimTrade>): SimTrade => ({
    symbol: 'X',
    side: 1,
    kind: 'base',
    signalBarT: 0,
    entryT: 0,
    entryPrice: 100,
    qty: 1,
    exitT: 1,
    exitPrice: 101,
    exitReason: 'info',
    fees: 0,
    funding: 0,
    pnl: 1,
    btcReturn: 0.004,
    ...over,
  });

  it('counts by kind and exit reason and averages the per-trade returns', () => {
    const s = summarizeTrades([
      trade({}),
      trade({ kind: 'rebound', exitReason: 'stop', pnl: -2, btcReturn: null }),
      trade({ exitReason: 'stop', pnl: 3, btcReturn: 0.01 }),
    ]);
    expect(s.trades).toBe(3);
    expect(s.byKind).toEqual({ base: 2, rebound: 1 });
    expect(s.byExitReason).toEqual({ info: 1, stop: 2 });
    expect(s.perTradeMeanNetReturn).toBeCloseTo((0.01 - 0.02 + 0.03) / 3, 12);
    expect(s.tradesWithBtc).toBe(2);
    expect(s.perTradeMeanNetMinusBtc).toBeCloseTo((0.01 - 0.004 + (0.03 - 0.01)) / 2, 12);
  });
});

describe('buildReadings', () => {
  it('gives the same readings whatever the chunk size, from the 501st bar on', () => {
    const FOUR_H = 4 * 3_600_000;
    const t0 = Date.UTC(2022, 0, 1);
    const r = noise(540, 9);
    const bars: OHLCV[] = [];
    let px = 100;
    for (let i = 0; i < 540; i++) {
      const open = px;
      px = px * (1 + r[i] * 0.01);
      bars.push({ timestamp: t0 + i * FOUR_H, open, high: Math.max(open, px) * 1.002, low: Math.min(open, px) * 0.998, close: px, volume: 10 + i });
    }
    const whole = buildReadings(bars, 'XUSDT');
    const parts = buildReadings(bars, 'XUSDT', 7);
    expect(whole.firstBarT).toBe(t0 + 500 * FOUR_H);
    expect(whole.lastBarT).toBe(t0 + 539 * FOUR_H);
    expect(whole.readings.trend.size).toBe(40);
    expect([...parts.readings.trend]).toEqual([...whole.readings.trend]);
    expect([...parts.readings.price4]).toEqual([...whole.readings.price4]);
    expect([...parts.readings.supertrend]).toEqual([...whole.readings.supertrend]);
    expect(whole.readings.supertrend.size).toBe(40);
  });
});

describe('rowsToBars', () => {
  it('keeps the taker-buy volume the engine bars carry, and leaves a null one out', () => {
    const bars = rowsToBars([
      { t: 0, o: 1, h: 2, l: 0.5, c: 1.5, v: 10, qv: 15, n: 3, tbv: 4 },
      { t: 3_600_000, o: 1.5, h: 2, l: 1, c: 1.8, v: 8, qv: 14, n: 2, tbv: null },
    ]);
    expect(bars[0]).toEqual({ timestamp: 0, open: 1, high: 2, low: 0.5, close: 1.5, volume: 10, takerBuyVolume: 4 });
    expect(bars[1]).toEqual({ timestamp: 3_600_000, open: 1.5, high: 2, low: 1, close: 1.8, volume: 8 });
    expect('takerBuyVolume' in bars[1]).toBe(false);
  });
});
