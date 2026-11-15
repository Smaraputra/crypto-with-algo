// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { createHash } from 'crypto';
import { readFileSync } from 'fs';
import { join } from 'path';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { BAR_MS, DAY_MS, type CoinSeries, type DailyRow } from './call-sim';
import {
  PILOT_P1_LOCK,
  VIEW_IDS,
  assertFilesListed,
  assembleSeries,
  bootstrapPath,
  buildCoinSeries,
  decide,
  main,
  parseArgs,
  powerStatement,
  requiredDatasetFiles,
  requiredFundingFiles,
  runPilot,
  runView,
  sliceDaily,
  sourceHashes,
  viewParams,
  type LoadedSymbol,
  type PilotConfig,
} from './pilot-p1';

function makeSyntheticCoin(
  symbol: string,
  startMs: number,
  bars: number,
  scoreFn: (i: number, t: number) => number,
  priceFn: ((i: number, t: number) => number) | null = null
): CoinSeries {
  const t: number[] = [];
  const score: number[] = [];
  const perpOpen = new Map<number, number>();
  for (let i = 0; i < bars; i++) {
    const barT = startMs + i * BAR_MS;
    t.push(barT);
    score.push(scoreFn(i, barT));
    perpOpen.set(barT, priceFn === null ? 100 : priceFn(i, barT));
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
    expect(PILOT_P1_LOCK.signature).toEqual({ by: 'owner', date: '2026-11-15' });
    const LITERAL_SYMBOLS = [
      'BTCUSDT',
      'ETHUSDT',
      'BNBUSDT',
      'SOLUSDT',
      'XRPUSDT',
      'ADAUSDT',
      'DOGEUSDT',
      'AVAXUSDT',
      'DOTUSDT',
      'LINKUSDT',
    ];
    expect(PILOT_P1_LOCK.symbols).toEqual(LITERAL_SYMBOLS);
    expect(PILOT_P1_LOCK.symbols).toEqual([...SIGNAL_SYMBOLS]);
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
      views: ['stressed', 'base'],
      levels: [
        { alpha: 0.05, rejectAboveT: 1.645 },
        { alpha: 0.0025, rejectAboveT: 2.807 },
      ],
      gridDays: [180, 365, 730, 1095, 1460, 1825, 2555, 3650],
      paths: 1000,
      meanBlockDays: 10,
      hacLag: 5,
      targetShare: 0.8,
      seed: 20261115,
    });
    expect(PILOT_P1_LOCK.checks).toEqual({
      perpBarsInSpan: {
        BTCUSDT: 9852,
        ETHUSDT: 9852,
        BNBUSDT: 9852,
        SOLUSDT: 9822,
        XRPUSDT: 9822,
        ADAUSDT: 9852,
        DOGEUSDT: 9852,
        AVAXUSDT: 9852,
        DOTUSDT: 9852,
        LINKUSDT: 9852,
      },
      minFundingRowsInSpan: 4926,
      maxFundingGapMs: 28_800_000,
    });
    const perpSum = Object.values(PILOT_P1_LOCK.checks.perpBarsInSpan).reduce((s, v) => s + v, 0);
    expect(perpSum).toBe(98460);
    expect((PILOT_P1_LOCK.span.endMs - PILOT_P1_LOCK.span.startMs) / BAR_MS).toBe(9852);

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
    expect(rEmpty.levels).toEqual([]);

    const rZeros = powerStatement([0, 0, 0, 0, 0]);
    expect(rZeros.defined).toBe(false);
    expect(rZeros.levels).toEqual([]);

    const rNeg = powerStatement([-0.01, -0.02, -0.005]);
    expect(rNeg.defined).toBe(false);
    expect(rNeg.levels).toEqual([]);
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
    expect(resStrong.levels).toHaveLength(2);
    for (const lvl of resStrong.levels) {
      expect(lvl.rows[0].rejectShare).toBe(1);
      expect(lvl.daysFor80).toBe(30);
    }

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
    expect(resWeak.levels).toHaveLength(2);
    for (const lvl of resWeak.levels) {
      expect(lvl.daysFor80).toBeNull();
      for (const row of lvl.rows) {
        expect(row.rejectShare).toBeLessThan(0.5);
      }
    }
  });

  it('rejectShare of 0.0025 level is at most that of 0.05 level, and deterministic', () => {
    // seeded series with mean 0.0005 and noise SD 0.005, grid [30, 60, 120], 200 paths
    const raw: number[] = [];
    let state = 777;
    for (let i = 0; i < 1000; i++) {
      state = (state * 1664525 + 1013904223) % 4294967296;
      raw.push((state / 4294967296 - 0.5) * 0.005 * Math.sqrt(12));
    }
    const noiseMean = raw.reduce((s, v) => s + v, 0) / raw.length;
    const rets = raw.map((n) => 0.0005 + (n - noiseMean));

    const res1 = powerStatement(rets, {
      ...PILOT_P1_LOCK.power,
      gridDays: [30, 60, 120],
      paths: 200,
    });
    expect(res1.defined).toBe(true);
    expect(res1.levels).toHaveLength(2);
    const lvl05 = res1.levels.find((l) => l.alpha === 0.05)!;
    const lvl0025 = res1.levels.find((l) => l.alpha === 0.0025)!;
    expect(lvl05).toBeDefined();
    expect(lvl0025).toBeDefined();

    for (let i = 0; i < lvl05.rows.length; i++) {
      expect(lvl0025.rows[i].rejectShare).toBeLessThanOrEqual(lvl05.rows[i].rejectShare);
    }

    // Same input twice gives identical output
    const res2 = powerStatement(rets, {
      ...PILOT_P1_LOCK.power,
      gridDays: [30, 60, 120],
      paths: 200,
    });
    expect(res1).toEqual(res2);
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

    // power assertions:
    expect(rep1.power.map((p) => p.view)).toEqual(testCfg.power.views);
    const stressedPower = rep1.power.find((p) => p.view === 'stressed')!;
    const p1aStressedView = rep1.policies['P1-A'].views[1];
    expect(p1aStressedView.view).toBe('stressed');
    expect(Math.abs(stressedPower.measuredMean - p1aStressedView.full.mean)).toBeLessThanOrEqual(1e-12);

    expect(rep1).toEqual(rep2);
  });
});

describe('requiredDatasetFiles, requiredFundingFiles, assertFilesListed', () => {
  it('lists expected required files and asserts presence correctly', () => {
    const datasetFiles = requiredDatasetFiles();
    expect(datasetFiles).toHaveLength(50);
    expect(datasetFiles[0]).toBe('candles/BTCUSDT/4h.jsonl.gz');
    expect(datasetFiles).toContain('snapshots/LINKUSDT/1h.jsonl.gz');

    const fundingFiles = requiredFundingFiles();
    expect(fundingFiles).toHaveLength(10);

    expect(() => assertFilesListed(datasetFiles, datasetFiles, 'dataset')).not.toThrow();

    const missingA = 'candles/BTCUSDT/4h.jsonl.gz';
    const missingB = 'perp/ETHUSDT/4h.jsonl.gz';
    const partial = datasetFiles.filter((f) => f !== missingA && f !== missingB);
    expect(() => assertFilesListed(datasetFiles, partial, 'dataset')).toThrowError(
      new RegExp(`(${missingA}.*${missingB}|${missingB}.*${missingA})`)
    );
  });
});

describe('assembleSeries', () => {
  const startMs = Date.UTC(2022, 0, 1);
  const span = { startMs, endMs: startMs + 10 * DAY_MS };
  const syntheticCfg: PilotConfig = {
    ...PILOT_P1_LOCK,
    span,
    symbols: ['BTCUSDT', 'ETHUSDT'],
    policies: {
      'P1-A': {
        column: 'cat.trend',
        params: { ...PILOT_P1_LOCK.policies['P1-A'].params, lookbackBars: 60, minBars: 30 },
      },
      CONTROL: {
        column: 'composite',
        params: { ...PILOT_P1_LOCK.policies.CONTROL.params, lookbackBars: 60, minBars: 30 },
      },
    },
    checks: {
      perpBarsInSpan: { BTCUSDT: 60, ETHUSDT: 60 },
      minFundingRowsInSpan: 30,
      maxFundingGapMs: 28_800_000,
    },
  };

  function buildValidLoadedSymbol(symbol: string): LoadedSymbol {
    // 70 bars before span + 60 bars in span = 130 bars total
    const timestamps: number[] = [];
    const catTrend: number[] = [];
    const composite: number[] = [];
    for (let i = -70; i < 60; i++) {
      const t = startMs + i * BAR_MS;
      timestamps.push(t);
      catTrend.push(1.5);
      composite.push(2.5);
    }

    // perp rows for every span bar
    const perp: Array<{ t: number; o: number }> = [];
    for (let i = 0; i < 60; i++) {
      perp.push({ t: startMs + i * BAR_MS, o: 100 });
    }

    // funding row every 8 hours across span (10 days * 3 = 30 settlements)
    const funding: Array<{ t: number; rate: number }> = [];
    for (let i = 0; i < 30; i++) {
      funding.push({ t: startMs + i * 8 * 3600_000, rate: 0.0001 });
    }

    return {
      symbol,
      names: ['composite', 'cat.trend'],
      values: [composite, catTrend],
      timestamps,
      perp,
      funding,
    };
  }

  it('assembles valid loaded symbols into series and coverage', () => {
    const loaded = [buildValidLoadedSymbol('BTCUSDT'), buildValidLoadedSymbol('ETHUSDT')];
    const res = assembleSeries(loaded, syntheticCfg);

    expect(res.series['P1-A']).toHaveLength(2);
    expect(res.series.CONTROL).toHaveLength(2);

    expect(res.series['P1-A'][0].score).toEqual(loaded[0].values[1]);
    expect(res.series.CONTROL[0].score).toEqual(loaded[0].values[0]);

    expect(res.coverage).toHaveLength(2);
    expect(res.coverage[0].perpBarsInSpan).toBe(60);
    expect(res.coverage[0].fundingRowsInSpan).toBe(30);
    expect(res.coverage[1].perpBarsInSpan).toBe(60);
    expect(res.coverage[1].fundingRowsInSpan).toBe(30);
  });

  it('throws an error naming the symbol when symbols are in the wrong order', () => {
    const loaded = [buildValidLoadedSymbol('ETHUSDT'), buildValidLoadedSymbol('BTCUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/ETHUSDT|BTCUSDT/);
  });

  it('throws an error naming the symbol when missing cat.trend column', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    btc.names = ['composite'];
    btc.values = [btc.values[0]];
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });

  it('throws an error naming the symbol when one perp bar is removed', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    btc.perp = btc.perp.slice(1);
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });

  it('throws an error naming the symbol when one perp t is moved off grid', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    btc.perp = [{ t: btc.perp[0].t + 1000, o: btc.perp[0].o }, ...btc.perp.slice(1)];
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });

  it('throws an error naming the symbol when a symbol is absent from perpBarsInSpan', () => {
    const customCfg = {
      ...syntheticCfg,
      checks: {
        ...syntheticCfg.checks,
        perpBarsInSpan: { BTCUSDT: 60 },
      },
    };
    const loaded = [buildValidLoadedSymbol('BTCUSDT'), buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, customCfg)).toThrow(/ETHUSDT/);
  });

  it('throws an error naming the symbol when funding has 29 rows', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    btc.funding = btc.funding.slice(1);
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });

  it('throws an error naming the symbol when funding has a 16 hour hole', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    // Remove the 5th settlement (at 32h), creating gap from 24h to 40h (16h gap)
    btc.funding = [btc.funding[0], btc.funding[1], btc.funding[2], btc.funding[3], ...btc.funding.slice(5)];
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });

  it('throws an error naming the symbol when funding starts 12 hours after span start', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    btc.funding = btc.funding.map((f) => ({ ...f, t: f.t + 12 * 3600_000 }));
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });

  it('throws an error naming the symbol when one spot timestamp is removed inside the span', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    const removeIdx = btc.timestamps.indexOf(startMs);
    btc.timestamps = btc.timestamps.filter((_, idx) => idx !== removeIdx);
    btc.values = [
      (btc.values[0] as number[]).filter((_, idx) => idx !== removeIdx),
      (btc.values[1] as number[]).filter((_, idx) => idx !== removeIdx),
    ];
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });

  it('throws an error naming the symbol when one spot timestamp is removed in lookback before span', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    const removeIdx = btc.timestamps.indexOf(startMs - 10 * BAR_MS);
    btc.timestamps = btc.timestamps.filter((_, idx) => idx !== removeIdx);
    btc.values = [
      (btc.values[0] as number[]).filter((_, idx) => idx !== removeIdx),
      (btc.values[1] as number[]).filter((_, idx) => idx !== removeIdx),
    ];
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });

  it('throws an error naming the symbol when scores are all NaN before the span', () => {
    const btc = buildValidLoadedSymbol('BTCUSDT');
    const catTrendNaN = (btc.values[1] as number[]).map((val, idx) =>
      btc.timestamps[idx] < startMs ? NaN : val
    );
    btc.values = [btc.values[0], catTrendNaN];
    const loaded = [btc, buildValidLoadedSymbol('ETHUSDT')];
    expect(() => assembleSeries(loaded, syntheticCfg)).toThrow(/BTCUSDT/);
  });
});

describe('sourceHashes', () => {
  it('returns 64-character lowercase hex sha256 for pilot-p1.ts and call-sim.ts', () => {
    const hashes = sourceHashes();
    expect(Object.keys(hashes).sort()).toEqual(['call-sim.ts', 'pilot-p1.ts']);
    expect(hashes['pilot-p1.ts']).toMatch(/^[0-9a-f]{64}$/);
    expect(hashes['call-sim.ts']).toMatch(/^[0-9a-f]{64}$/);

    const expectedSha = createHash('sha256')
      .update(readFileSync(join(__dirname, 'pilot-p1.ts')))
      .digest('hex');
    expect(hashes['pilot-p1.ts']).toBe(expectedSha);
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
    ).rejects.toThrow(/manifest/i);
  });

  it('source guard: ensures forbidden strings are absent and draft status is present', () => {
    const content = readFileSync(join(__dirname, 'pilot-p1.ts'), 'utf8');
    expect(content.includes('allowLockbox: true')).toBe(false);
    expect(content.includes('allowHoldoutA')).toBe(false);
    expect(content.includes('readJsonlGz')).toBe(false);
    expect(content.includes('parseJsonlGz')).toBe(false);
    expect(content.includes('STATUS: SIGNED by the owner on 2026-11-15')).toBe(true);
  });
});
