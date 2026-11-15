// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'fs';
import { join } from 'path';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { BAR_MS, DAY_MS, type CoinSeries, type DailyRow } from './call-sim';
import {
  PILOT_P1_LOCK,
  VIEW_IDS,
  bootstrapPath,
  buildCoinSeries,
  decide,
  main,
  parseArgs,
  powerStatement,
  runPilot,
  runView,
  sliceDaily,
  viewParams,
  type PilotConfig,
} from './pilot-p1';

function makeSyntheticCoin(
  symbol: string,
  startMs: number,
  bars: number,
  scoreFn: (i: number, t: number) => number,
  priceFn: (i: number, t: number) => number = () => 100
): CoinSeries {
  const t: number[] = [];
  const score: number[] = [];
  const perpOpen = new Map<number, number>();
  for (let i = 0; i < bars; i++) {
    const barT = startMs + i * BAR_MS;
    t.push(barT);
    score.push(scoreFn(i, barT));
    perpOpen.set(barT, priceFn(i, barT));
  }
  return {
    symbol,
    t,
    score,
    perpOpen,
    funding: [],
  };
}

describe('PILOT_P1_LOCK specification', () => {
  it('matches required lock values and structure', () => {
    expect(PILOT_P1_LOCK.id).toBe('pilot-p1');
    expect(PILOT_P1_LOCK.signature).toBeNull();
    expect(PILOT_P1_LOCK.symbols).toEqual(SIGNAL_SYMBOLS);
    expect(PILOT_P1_LOCK.symbols.length).toBe(10);
    expect(PILOT_P1_LOCK.interval).toBe('4h');
    expect(PILOT_P1_LOCK.datasetHashPrefix).toBe('e84cd66dbe01');
    expect(PILOT_P1_LOCK.fundingHashPrefix).toBe('11c87b9c8a97');
    expect(PILOT_P1_LOCK.span.startMs).toBe(Date.UTC(2022, 0, 1));
    expect(PILOT_P1_LOCK.span.endMs).toBe(Date.UTC(2026, 6, 1));

    expect(PILOT_P1_LOCK.thirds.map((t) => t.id)).toEqual(['T1', 'T2', 'T3']);
    expect(PILOT_P1_LOCK.thirds[0]).toEqual({
      id: 'T1',
      startMs: Date.UTC(2022, 0, 1),
      endMs: Date.UTC(2023, 6, 1),
    });
    expect(PILOT_P1_LOCK.thirds[1]).toEqual({
      id: 'T2',
      startMs: Date.UTC(2023, 6, 1),
      endMs: Date.UTC(2025, 0, 1),
    });
    expect(PILOT_P1_LOCK.thirds[2]).toEqual({
      id: 'T3',
      startMs: Date.UTC(2025, 0, 1),
      endMs: Date.UTC(2026, 6, 1),
    });

    // Contiguous and cover the span exactly
    expect(PILOT_P1_LOCK.thirds[0].startMs).toBe(PILOT_P1_LOCK.span.startMs);
    expect(PILOT_P1_LOCK.thirds[0].endMs).toBe(PILOT_P1_LOCK.thirds[1].startMs);
    expect(PILOT_P1_LOCK.thirds[1].endMs).toBe(PILOT_P1_LOCK.thirds[2].startMs);
    expect(PILOT_P1_LOCK.thirds[2].endMs).toBe(PILOT_P1_LOCK.span.endMs);

    expect(PILOT_P1_LOCK.stressedSlippageBps).toBe(4);
    expect(PILOT_P1_LOCK.hedgeSymbol).toBe('BTCUSDT');
    expect(PILOT_P1_LOCK.stats).toEqual({ meanBlockDays: 10, resamples: 4000, seed: 20261115 });
    expect(PILOT_P1_LOCK.power).toEqual({
      gridDays: [180, 365, 730, 1095, 1460, 1825, 2555, 3650],
      paths: 1000,
      meanBlockDays: 10,
      hacLag: 5,
      rejectAboveT: 1.645,
      targetShare: 0.8,
      seed: 20261115,
    });
    expect(PILOT_P1_LOCK.prediction.p1aFailsDecisionRule).toBe(0.65);
    expect(PILOT_P1_LOCK.ledgerBefore).toBe(4512);
    expect(PILOT_P1_LOCK.ledgerAfter).toBe(4514);
  });

  it('matches exact policy parameters for P1-A and CONTROL', () => {
    expect(PILOT_P1_LOCK.policies['P1-A']).toEqual({
      column: 'cat.trend',
      params: {
        mode: 'tail',
        threshold: 0,
        lookbackBars: 1080,
        minBars: 540,
        upperQ: 0.9,
        lowerQ: 0.1,
        holdBars: 4,
        sizeFraction: 0.1,
        feeRate: 0.0005,
        slippageBps: 2,
        sides: 'both',
        hedgeSymbol: null,
      },
    });

    expect(PILOT_P1_LOCK.policies.CONTROL).toEqual({
      column: 'composite',
      params: {
        mode: 'threshold',
        threshold: 28,
        lookbackBars: 1080,
        minBars: 540,
        upperQ: 0.9,
        lowerQ: 0.1,
        holdBars: 4,
        sizeFraction: 0.1,
        feeRate: 0.0005,
        slippageBps: 2,
        sides: 'both',
        hedgeSymbol: null,
      },
    });
  });
});

describe('viewParams', () => {
  it('derives parameters for each of the six views without mutating lock', () => {
    const originalP1aParams = JSON.parse(JSON.stringify(PILOT_P1_LOCK.policies['P1-A'].params));

    const base = viewParams('P1-A', 'base');
    expect(base.slippageBps).toBe(2);
    expect(base.sides).toBe('both');
    expect(base.hedgeSymbol).toBeNull();

    const stressed = viewParams('P1-A', 'stressed');
    expect(stressed.slippageBps).toBe(4);
    expect(stressed.sides).toBe('both');
    expect(stressed.hedgeSymbol).toBeNull();

    const longOnly = viewParams('P1-A', 'long');
    expect(longOnly.slippageBps).toBe(2);
    expect(longOnly.sides).toBe('long');
    expect(longOnly.hedgeSymbol).toBeNull();

    const shortOnly = viewParams('P1-A', 'short');
    expect(shortOnly.slippageBps).toBe(2);
    expect(shortOnly.sides).toBe('short');
    expect(shortOnly.hedgeSymbol).toBeNull();

    const hedged = viewParams('P1-A', 'hedged');
    expect(hedged.slippageBps).toBe(2);
    expect(hedged.sides).toBe('both');
    expect(hedged.hedgeSymbol).toBe('BTCUSDT');

    const hedgedStressed = viewParams('P1-A', 'hedgedStressed');
    expect(hedgedStressed.slippageBps).toBe(4);
    expect(hedgedStressed.sides).toBe('both');
    expect(hedgedStressed.hedgeSymbol).toBe('BTCUSDT');

    // Every other field unchanged
    expect(base.lookbackBars).toBe(1080);
    expect(stressed.lookbackBars).toBe(1080);
    expect(longOnly.lookbackBars).toBe(1080);
    expect(shortOnly.lookbackBars).toBe(1080);
    expect(hedged.lookbackBars).toBe(1080);
    expect(hedgedStressed.lookbackBars).toBe(1080);

    // PILOT_P1_LOCK is unchanged afterwards
    expect(PILOT_P1_LOCK.policies['P1-A'].params).toEqual(originalP1aParams);
  });
});

describe('buildCoinSeries', () => {
  it('keeps NaN scores as NaN and accepts Float64Array score', () => {
    const timestamps = [1000, 2000, 3000];
    const scoreArr = new Float64Array([1.5, NaN, -2.5]);
    const series = buildCoinSeries({
      symbol: 'ETHUSDT',
      timestamps,
      score: scoreArr,
      perp: [{ t: 1000, o: 100 }],
      funding: [],
    });
    expect(series.symbol).toBe('ETHUSDT');
    expect(series.t).toEqual(timestamps);
    expect(series.score).toHaveLength(3);
    expect(series.score[0]).toBe(1.5);
    expect(Number.isNaN(series.score[1])).toBe(true);
    expect(series.score[2]).toBe(-2.5);
  });

  it('throws on length mismatch and on non-ascending timestamps', () => {
    expect(() =>
      buildCoinSeries({
        symbol: 'BTCUSDT',
        timestamps: [1000, 2000],
        score: [1],
        perp: [],
        funding: [],
      })
    ).toThrow();

    expect(() =>
      buildCoinSeries({
        symbol: 'BTCUSDT',
        timestamps: [2000, 1000],
        score: [1, 2],
        perp: [],
        funding: [],
      })
    ).toThrow();

    expect(() =>
      buildCoinSeries({
        symbol: 'BTCUSDT',
        timestamps: [1000, 1000],
        score: [1, 2],
        perp: [],
        funding: [],
      })
    ).toThrow();
  });

  it('skips a perp row with o of 0 or NaN, and sorts funding by t', () => {
    const series = buildCoinSeries({
      symbol: 'BTCUSDT',
      timestamps: [1000],
      score: [0],
      perp: [
        { t: 1000, o: 100 },
        { t: 2000, o: 0 },
        { t: 3000, o: NaN },
        { t: 4000, o: -10 },
        { t: 5000, o: 200 },
      ],
      funding: [
        { t: 4000, rate: 0.0002 },
        { t: 2000, rate: 0.0001 },
        { t: 3000, rate: NaN },
      ],
    });

    expect(series.perpOpen.get(1000)).toBe(100);
    expect(series.perpOpen.has(2000)).toBe(false);
    expect(series.perpOpen.has(3000)).toBe(false);
    expect(series.perpOpen.has(4000)).toBe(false);
    expect(series.perpOpen.get(5000)).toBe(200);

    expect(series.funding).toEqual([
      { t: 2000, rate: 0.0001 },
      { t: 4000, rate: 0.0002 },
    ]);
  });
});

describe('alignment and runView', () => {
  it('executes exactly 1 trade with flat prices and achieves expected final equity', () => {
    const startMs = Date.UTC(2022, 0, 1);
    const k = 10;
    const bars = 30;
    const coin = makeSyntheticCoin(
      'ETHUSDT',
      startMs,
      bars,
      (idx) => (idx === k ? 50 : 0),
      (idx, t) => {
        if (t === startMs + (k + 1) * BAR_MS) return 100;
        if (t === startMs + (k + 5) * BAR_MS) return 101;
        return 100;
      }
    );

    const customCfg: PilotConfig = {
      ...PILOT_P1_LOCK,
      span: { startMs, endMs: startMs + bars * BAR_MS },
      policies: {
        ...PILOT_P1_LOCK.policies,
        CONTROL: {
          column: 'composite',
          params: {
            ...PILOT_P1_LOCK.policies.CONTROL.params,
            feeRate: 0,
            slippageBps: 0,
          },
        },
      },
    };

    const { report } = runView([coin], 'CONTROL', 'base', customCfg);
    expect(report.trades).toBe(1);
    expect(report.finalEquity).toBeCloseTo(1 + 0.1 * 0.01, 9);
  });

  it('sliceDaily includes row at startMs and excludes row at endMs', () => {
    const rows: DailyRow[] = [
      { day: 1000, ret: 0.01, grossExposure: 0.1 },
      { day: 2000, ret: 0.02, grossExposure: 0.2 },
      { day: 3000, ret: 0.03, grossExposure: 0.3 },
      { day: 4000, ret: 0.04, grossExposure: 0.4 },
    ];
    const sliced = sliceDaily(rows, 2000, 4000);
    expect(sliced.map((r) => r.day)).toEqual([2000, 3000]);
  });

  it('verifies runView thirds sum and byCoin totals', () => {
    const startMs = Date.UTC(2022, 0, 1);
    const days = 60;
    const span = { startMs, endMs: startMs + days * DAY_MS };
    const thirds = [
      { id: 'T1' as const, startMs, endMs: startMs + 20 * DAY_MS },
      { id: 'T2' as const, startMs: startMs + 20 * DAY_MS, endMs: startMs + 40 * DAY_MS },
      { id: 'T3' as const, startMs: startMs + 40 * DAY_MS, endMs: span.endMs },
    ];

    const coinA = makeSyntheticCoin('ADAUSDT', startMs - 70 * BAR_MS, (days + 20) * 6, (i) => (i % 20 === 0 ? 30 : 0));
    const coinB = makeSyntheticCoin('SOLUSDT', startMs - 70 * BAR_MS, (days + 20) * 6, (i) => (i % 25 === 0 ? -30 : 0));

    const testCfg: PilotConfig = {
      ...PILOT_P1_LOCK,
      span,
      thirds,
      policies: {
        ...PILOT_P1_LOCK.policies,
        CONTROL: {
          column: 'composite',
          params: {
            ...PILOT_P1_LOCK.policies.CONTROL.params,
            lookbackBars: 60,
            minBars: 30,
          },
        },
      },
      stats: { meanBlockDays: 5, resamples: 50, seed: 7 },
    };

    const { report } = runView([coinA, coinB], 'CONTROL', 'base', testCfg);
    const thirdsDaysSum = report.thirds.reduce((sum, t) => sum + t.days, 0);
    expect(thirdsDaysSum).toBe(report.full.days);

    expect(report.byCoin.map((c) => c.symbol)).toEqual(['ADAUSDT', 'SOLUSDT']);
    const byCoinTradesSum = report.byCoin.reduce((sum, c) => sum + c.trades, 0);
    expect(byCoinTradesSum).toBe(report.trades);
  });

  it('hedged view opens hedge trades on BTCUSDT with 0 primary trades for BTCUSDT', () => {
    const startMs = Date.UTC(2022, 0, 1);
    const days = 20;
    const span = { startMs, endMs: startMs + days * DAY_MS };
    // Signal bar at startMs (index 70), so entry at startMs + BAR_MS
    const btc = makeSyntheticCoin('BTCUSDT', startMs - 70 * BAR_MS, (days + 20) * 6, () => 0);
    const eth = makeSyntheticCoin('ETHUSDT', startMs - 70 * BAR_MS, (days + 20) * 6, (i) => (i === 70 ? 50 : 0));

    const testCfg: PilotConfig = {
      ...PILOT_P1_LOCK,
      span,
      stats: { meanBlockDays: 5, resamples: 50, seed: 7 },
    };

    const { report } = runView([btc, eth], 'CONTROL', 'hedged', testCfg);
    expect(report.trades).toBeGreaterThan(0);
    expect(report.hedgeTrades).toBe(report.trades);

    const btcCoin = report.byCoin.find((c) => c.symbol === 'BTCUSDT')!;
    expect(btcCoin.trades).toBe(0);
    expect(btcCoin.hedgeTrades).toBeGreaterThan(0);
  });
});

describe('decide', () => {
  it('evaluates truth table exactly as specified', () => {
    expect(decide({ stressedThirdMeans: [1e-6, 1e-6, 1e-6], hedgedStressedMean: 1e-6 })).toEqual({
      clauseA: true,
      clauseB: true,
      promote: true,
    });

    expect(decide({ stressedThirdMeans: [1, 1, 0], hedgedStressedMean: 1 })).toEqual({
      clauseA: false,
      clauseB: true,
      promote: false,
    });

    expect(decide({ stressedThirdMeans: [1, 1, -1e-9], hedgedStressedMean: 1 })).toEqual({
      clauseA: false,
      clauseB: true,
      promote: false,
    });

    expect(decide({ stressedThirdMeans: [1, 1, 1], hedgedStressedMean: 0 })).toEqual({
      clauseA: true,
      clauseB: false,
      promote: false,
    });

    expect(decide({ stressedThirdMeans: [1, 1, 1], hedgedStressedMean: -1 })).toEqual({
      clauseA: true,
      clauseB: false,
      promote: false,
    });

    expect(decide({ stressedThirdMeans: [1, 1], hedgedStressedMean: 1 })).toEqual({
      clauseA: false,
      clauseB: true,
      promote: false,
    });

    expect(decide({ stressedThirdMeans: [1, NaN, 1], hedgedStressedMean: 1 })).toEqual({
      clauseA: false,
      clauseB: true,
      promote: false,
    });

    expect(decide({ stressedThirdMeans: [1, 1, 1], hedgedStressedMean: NaN })).toEqual({
      clauseA: true,
      clauseB: false,
      promote: false,
    });
  });
});

describe('bootstrapPath', () => {
  it('satisfies length, index range, determinism, and large meanBlock properties', () => {
    const seriesLen = 10;
    const pathLen = 25;
    const rng = () => 0.42;

    const path = bootstrapPath(seriesLen, pathLen, 10, rng);
    expect(path).toHaveLength(pathLen);
    for (const idx of path) {
      expect(Number.isInteger(idx)).toBe(true);
      expect(idx).toBeGreaterThanOrEqual(0);
      expect(idx).toBeLessThan(seriesLen);
    }

    // Deterministic with same seeded rng
    const makeRng = () => {
      let state = 12345;
      return () => {
        state = (state * 1664525 + 1013904223) % 4294967296;
        return state / 4294967296;
      };
    };
    const path1 = bootstrapPath(seriesLen, pathLen, 10, makeRng());
    const path2 = bootstrapPath(seriesLen, pathLen, 10, makeRng());
    expect(path1).toEqual(path2);

    // Large meanBlock (1e9) produces consecutive indices modulo seriesLen
    const pathLinear = bootstrapPath(seriesLen, 20, 1e9, makeRng());
    const start = pathLinear[0];
    for (let i = 0; i < pathLinear.length; i++) {
      expect(pathLinear[i]).toBe((start + i) % seriesLen);
    }
  });
});

describe('powerStatement', () => {
  it('is not defined for empty series, all zeros, and negative-mean series', () => {
    const rEmpty = powerStatement([]);
    expect(rEmpty.defined).toBe(false);
    expect(rEmpty.rows).toEqual([]);
    expect(rEmpty.daysFor80).toBeNull();

    const rZeros = powerStatement([0, 0, 0, 0, 0]);
    expect(rZeros.defined).toBe(false);
    expect(rZeros.rows).toEqual([]);
    expect(rZeros.daysFor80).toBeNull();

    const rNeg = powerStatement([-0.01, -0.02, -0.005]);
    expect(rNeg.defined).toBe(false);
    expect(rNeg.rows).toEqual([]);
    expect(rNeg.daysFor80).toBeNull();
  });

  it('rejects with share 1 when mean is strong, and daysFor80 is null when mean is weak noise', () => {
    // 1,000 seeded values with mean 0.002 and noise SD 0.001
    const rawStrong: number[] = [];
    let stateStrong = 42;
    for (let i = 0; i < 1000; i++) {
      stateStrong = (stateStrong * 1664525 + 1013904223) % 4294967296;
      rawStrong.push((stateStrong / 4294967296 - 0.5) * 0.001 * Math.sqrt(12));
    }
    const strongNoiseMean = rawStrong.reduce((s, v) => s + v, 0) / rawStrong.length;
    const strongRets = rawStrong.map((n) => 0.002 + (n - strongNoiseMean));

    const resStrong = powerStatement(strongRets, {
      ...PILOT_P1_LOCK.power,
      gridDays: [30, 60],
      paths: 100,
    });
    expect(resStrong.defined).toBe(true);
    expect(resStrong.rows[0].rejectShare).toBe(1);
    expect(resStrong.daysFor80).toBe(30);

    // 1,000 seeded values with mean 0.00001 and noise SD 0.02 and grid [30, 60]
    const rawWeak: number[] = [];
    let stateWeak = 99;
    for (let i = 0; i < 1000; i++) {
      stateWeak = (stateWeak * 1664525 + 1013904223) % 4294967296;
      rawWeak.push((stateWeak / 4294967296 - 0.5) * 0.02 * Math.sqrt(12));
    }
    const weakNoiseMean = rawWeak.reduce((s, v) => s + v, 0) / rawWeak.length;
    const weakRets = rawWeak.map((n) => 0.00001 + (n - weakNoiseMean));

    const resWeak = powerStatement(weakRets, {
      ...PILOT_P1_LOCK.power,
      gridDays: [30, 60],
      paths: 100,
    });
    expect(resWeak.defined).toBe(true);
    expect(resWeak.daysFor80).toBeNull();
    for (const row of resWeak.rows) {
      expect(row.rejectShare).toBeLessThan(0.5);
    }

    // Identical output on same input twice
    const run1 = powerStatement(strongRets, { ...PILOT_P1_LOCK.power, gridDays: [30, 60], paths: 50 });
    const run2 = powerStatement(strongRets, { ...PILOT_P1_LOCK.power, gridDays: [30, 60], paths: 50 });
    expect(run1).toEqual(run2);
  });
});

describe('runPilot', () => {
  it('runs all six views for both policies and produces consistent report', () => {
    const startMs = Date.UTC(2022, 0, 1);
    const days = 60;
    const span = { startMs, endMs: startMs + days * DAY_MS };
    const thirds = [
      { id: 'T1' as const, startMs, endMs: startMs + 20 * DAY_MS },
      { id: 'T2' as const, startMs: startMs + 20 * DAY_MS, endMs: startMs + 40 * DAY_MS },
      { id: 'T3' as const, startMs: startMs + 40 * DAY_MS, endMs: span.endMs },
    ];

    const btc = makeSyntheticCoin('BTCUSDT', startMs - 70 * BAR_MS, (days + 20) * 6, (i) => (i % 10 === 0 ? 1 : -1));
    const eth = makeSyntheticCoin('ETHUSDT', startMs - 70 * BAR_MS, (days + 20) * 6, (i) => (i % 12 === 0 ? 2 : -2));
    const sol = makeSyntheticCoin('SOLUSDT', startMs - 70 * BAR_MS, (days + 20) * 6, (i) => (i % 14 === 0 ? 3 : -3));
    const xrp = makeSyntheticCoin('XRPUSDT', startMs - 70 * BAR_MS, (days + 20) * 6, (i) => (i % 16 === 0 ? 4 : -4));

    const coins = [btc, eth, sol, xrp];

    const testCfg: PilotConfig = {
      ...PILOT_P1_LOCK,
      span,
      thirds,
      policies: {
        'P1-A': {
          column: 'cat.trend',
          params: { ...PILOT_P1_LOCK.policies['P1-A'].params, lookbackBars: 60, minBars: 30 },
        },
        CONTROL: {
          column: 'composite',
          params: { ...PILOT_P1_LOCK.policies.CONTROL.params, threshold: 1, lookbackBars: 60, minBars: 30 },
        },
      },
      stats: { meanBlockDays: 5, resamples: 50, seed: 7 },
      power: { ...PILOT_P1_LOCK.power, gridDays: [30, 60], paths: 50 },
    };

    const series = {
      'P1-A': coins,
      CONTROL: coins,
    };

    const rep1 = runPilot(series, testCfg);
    const rep2 = runPilot(series, testCfg);

    expect(rep1.policies['P1-A'].views.map((v) => v.view)).toEqual(VIEW_IDS);
    expect(rep1.policies.CONTROL.views.map((v) => v.view)).toEqual(VIEW_IDS);

    const p1aStressed = rep1.policies['P1-A'].views.find((v) => v.view === 'stressed')!;
    expect(rep1.decision.stressedThirdMeans).toEqual(p1aStressed.thirds.map((t) => t.mean));

    const p1aHedgedStressed = rep1.policies['P1-A'].views.find((v) => v.view === 'hedgedStressed')!;
    expect(rep1.decision.hedgedStressedMean).toBe(p1aHedgedStressed.full.mean);

    expect(rep1).toEqual(rep2);
  });
});

describe('parseArgs', () => {
  it('parses the four flags in any order', () => {
    const args = parseArgs([
      '--dataset-dir',
      '/tmp/data',
      '--funding-dir',
      '/tmp/funding',
      '--out',
      '/tmp/out.json',
      '--commit',
      '123456',
    ]);
    expect(args).toEqual({
      datasetDir: '/tmp/data',
      fundingDir: '/tmp/funding',
      out: '/tmp/out.json',
      commit: '123456',
    });

    const reversed = parseArgs([
      '--commit',
      'abcdef',
      '--out',
      '/out/path',
      '--funding-dir',
      '/funding/dir',
      '--dataset-dir',
      '/data/dir',
    ]);
    expect(reversed).toEqual({
      datasetDir: '/data/dir',
      fundingDir: '/funding/dir',
      out: '/out/path',
      commit: 'abcdef',
    });
  });

  it('throws on unknown flag, missing value, or missing required flag', () => {
    expect(() => parseArgs(['--unknown', 'val'])).toThrow(/--unknown/);
    expect(() => parseArgs(['--dataset-dir'])).toThrow(/--dataset-dir/);
    expect(() => parseArgs(['--dataset-dir', '--out', '/out.json'])).toThrow(/--dataset-dir/);
    expect(() =>
      parseArgs(['--dataset-dir', '/data', '--funding-dir', '/funding', '--out', '/out.json'])
    ).toThrow(/--commit/);
  });
});

describe('main execution and guards', () => {
  it('refuses while unsigned before touching anything', async () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const exitCode = await main(
      ['--dataset-dir', '/nonexistent', '--funding-dir', '/nonexistent', '--out', '/nonexistent/x.json', '--commit', 'abc'],
      { ...PILOT_P1_LOCK, signature: null }
    );
    expect(exitCode).toBe(2);
    expect(errorSpy).toHaveBeenCalledTimes(1);
    expect(errorSpy.mock.calls[0][0]).toContain('pilot-p1: the lock is unsigned, refusing to run');
    errorSpy.mockRestore();
  });

  it('signed config rejects on nonexistent dataset directory (reaches manifest verification)', async () => {
    await expect(
      main(
        ['--dataset-dir', '/nonexistent', '--funding-dir', '/nonexistent', '--out', '/nonexistent/x.json', '--commit', 'abc'],
        { ...PILOT_P1_LOCK, signature: { by: 'owner', date: '2026-11-15' } }
      )
    ).rejects.toThrow();
  });

  it('source guard: ensures forbidden strings are absent and draft status is present', () => {
    const content = readFileSync(join(__dirname, 'pilot-p1.ts'), 'utf8');
    expect(content.includes('allowLockbox: true')).toBe(false);
    expect(content.includes('allowHoldoutA')).toBe(false);
    expect(content.includes('readJsonlGz')).toBe(false);
    expect(content.includes('parseJsonlGz')).toBe(false);
    expect(content.includes('STATUS: DRAFT, unsigned')).toBe(true);
  });
});
