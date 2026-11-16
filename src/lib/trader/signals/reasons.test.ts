// @vitest-environment node

import { describe, expect, it } from 'vitest';
import {
  PERP_SCORE_INTERVAL,
  type PerpScoreDeps,
  scorePerpBars,
} from '@/lib/trader/perp-score';
import { intervalToMs } from '@/lib/intervals';
import type { OHLCV } from '@/types/market';
import type { FuturesData } from '@/types/futures';
import type { CompositeSignal, SentimentData, SignalWeights } from '@/types/signal';
import {
  buildReasonLines,
  buildSignalReasons,
  checkScoreParity,
  recomputePerpSignal,
} from './reasons';

const BAR_MS = intervalToMs(PERP_SCORE_INTERVAL); // 4h = 14_400_000
const BASE_BART = Date.UTC(2026, 0, 1, 20, 0, 0); // 2026-01-01 20:00:00 UTC
const BASE_LTF_CLOSE = BASE_BART + BAR_MS; // 2026-01-02 00:00:00 UTC

function makeDeterministicCandles(opts: {
  count: number;
  interval: string;
  endOpenTime: number;
  startPrice?: number;
  seed?: number;
  driftMultiplier?: number;
}): OHLCV[] {
  const {
    count,
    interval,
    endOpenTime,
    startPrice = 100,
    seed = 42,
    driftMultiplier = 1,
  } = opts;
  const step = intervalToMs(interval);
  const candles: OHLCV[] = [];
  let price = startPrice;

  for (let i = 0; i < count; i++) {
    const timestamp = endOpenTime - (count - 1 - i) * step;
    const drift = Math.sin((i + seed) * 0.1) * 2 * driftMultiplier;
    const open = price;
    const close = Math.max(10, open + drift + Math.cos(i * 0.2));
    const high = Math.max(open, close) + 1.5;
    const low = Math.max(5, Math.min(open, close) - 1.5);
    const volume = 1000 + (i % 50) * 10;
    const takerBuyVolume = volume * 0.55;

    candles.push({
      timestamp,
      open,
      high,
      low,
      close,
      volume,
      takerBuyVolume,
    });
    price = close;
  }
  return candles;
}

const FIXTURE_FUTURES: FuturesData = {
  fundingRate: {
    symbol: 'BTCUSDT',
    fundingRate: 0.0001,
    fundingTime: BASE_LTF_CLOSE,
    markPrice: 60000,
  },
  openInterest: {
    symbol: 'BTCUSDT',
    openInterest: 1000000,
    time: BASE_LTF_CLOSE,
  },
  longShortRatio: {
    symbol: 'BTCUSDT',
    longShortRatio: 1.2,
    longAccount: 0.55,
    shortAccount: 0.45,
    timestamp: BASE_LTF_CLOSE,
    zScore: 0.5,
  },
};

const FIXTURE_FEAR_GREED: SentimentData = {
  fearGreedIndex: 55,
  label: 'Neutral',
};

const FIXTURE_WEIGHTS: SignalWeights = {
  trend: 0.25,
  momentum: 0.2,
  volatility: 0.15,
  volume: 0.15,
  futures: 0.1,
  sentiment: 0.1,
  htf: 0.05,
};

function createMockDeps(overrides: Partial<PerpScoreDeps> = {}): PerpScoreDeps {
  return {
    fetchOhlcv: async (_symbol, interval, limit) => {
      return makeDeterministicCandles({
        count: limit,
        interval,
        endOpenTime: interval === '4h' ? BASE_BART : BASE_LTF_CLOSE - intervalToMs('1d'),
      });
    },
    storedFutures: async () => FIXTURE_FUTURES,
    newsSentiment: async () =>
      new Map([['BTCUSDT', { count: 8, avgSentiment: 0.42 }]]),
    fearAndGreed: async () => FIXTURE_FEAR_GREED,
    weights: async () => FIXTURE_WEIGHTS,
    sleep: async () => {},
    ...overrides,
  };
}

describe('signals reason builder unit tests', () => {
  it('1. Parity with the engine: BTCUSDT, ETHUSDT and falling trend fixture', async () => {
    const candles4hBtc = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART,
      seed: 101,
    });
    const candles1dBtc = makeDeterministicCandles({
      count: 500,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE - intervalToMs('1d'),
      seed: 202,
    });

    const depsBtc = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => {
        if (interval === '4h') return candles4hBtc;
        if (interval === '1d') return candles1dBtc;
        return [];
      },
    });

    const now = BASE_LTF_CLOSE + 60_000;
    const engineOutcomesBtc = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now, paceMs: 0 },
      depsBtc
    );
    expect(engineOutcomesBtc).toHaveLength(1);
    expect(engineOutcomesBtc[0].status).toBe('scored');
    const btcOutcome = engineOutcomesBtc[0];

    const recomputedBtc = await recomputePerpSignal(
      { symbol: 'BTCUSDT', barT: BASE_BART, now },
      depsBtc
    );
    expect(recomputedBtc).not.toBeNull();
    if (btcOutcome.status === 'scored' && recomputedBtc) {
      expect(recomputedBtc.score).toBe(btcOutcome.score);
      expect(recomputedBtc.tier).toBe(btcOutcome.tier);
      for (const comp of btcOutcome.components) {
        const recomputedComp = recomputedBtc.components.find(
          (c) => c.category === comp.category
        );
        expect(recomputedComp).toBeDefined();
        expect(recomputedComp?.score).toBe(comp.score);
        expect(recomputedComp?.weight).toBe(comp.weight);
      }
    }

    // Repeat for second symbol: ETHUSDT
    const depsEth = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => {
        if (interval === '4h') return candles4hBtc;
        if (interval === '1d') return candles1dBtc;
        return [];
      },
      newsSentiment: async () =>
        new Map([['ETHUSDT', { count: 5, avgSentiment: -0.15 }]]),
    });
    const engineOutcomesEth = await scorePerpBars(
      { symbols: ['ETHUSDT'], barT: BASE_BART, now, paceMs: 0 },
      depsEth
    );
    expect(engineOutcomesEth[0].status).toBe('scored');
    const ethOutcome = engineOutcomesEth[0];

    const recomputedEth = await recomputePerpSignal(
      { symbol: 'ETHUSDT', barT: BASE_BART, now },
      depsEth
    );
    expect(recomputedEth).not.toBeNull();
    if (ethOutcome.status === 'scored' && recomputedEth) {
      expect(recomputedEth.score).toBe(ethOutcome.score);
      expect(recomputedEth.tier).toBe(ethOutcome.tier);
      for (const comp of ethOutcome.components) {
        const recomputedComp = recomputedEth.components.find(
          (c) => c.category === comp.category
        );
        expect(recomputedComp).toBeDefined();
        expect(recomputedComp?.score).toBe(comp.score);
        expect(recomputedComp?.weight).toBe(comp.weight);
      }
    }

    // Repeat for falling trend fixture
    const falling4h = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART,
      startPrice: 200,
      driftMultiplier: -2.5,
    });
    const falling1d = makeDeterministicCandles({
      count: 500,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE - intervalToMs('1d'),
      startPrice: 200,
      driftMultiplier: -2.5,
    });
    const depsFalling = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => {
        if (interval === '4h') return falling4h;
        if (interval === '1d') return falling1d;
        return [];
      },
    });
    const engineOutcomesFalling = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now, paceMs: 0 },
      depsFalling
    );
    expect(engineOutcomesFalling[0].status).toBe('scored');
    const fallingOutcome = engineOutcomesFalling[0];

    const recomputedFalling = await recomputePerpSignal(
      { symbol: 'BTCUSDT', barT: BASE_BART, now },
      depsFalling
    );
    expect(recomputedFalling).not.toBeNull();
    if (fallingOutcome.status === 'scored' && recomputedFalling) {
      expect(recomputedFalling.score).toBe(fallingOutcome.score);
      expect(recomputedFalling.tier).toBe(fallingOutcome.tier);
      for (const comp of fallingOutcome.components) {
        const recomputedComp = recomputedFalling.components.find(
          (c) => c.category === comp.category
        );
        expect(recomputedComp).toBeDefined();
        expect(recomputedComp?.score).toBe(comp.score);
        expect(recomputedComp?.weight).toBe(comp.weight);
      }
    }
  });

  it('2. Engine parity when storedFutures, fearAndGreed or HTF fetch rejects', async () => {
    const candles4h = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART,
    });
    const candles1d = makeDeterministicCandles({
      count: 500,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE - intervalToMs('1d'),
    });
    const now = BASE_LTF_CLOSE + 60_000;

    // Case A: storedFutures rejects
    const depsNoFutures = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? candles4h : candles1d),
      storedFutures: async () => {
        throw new Error('Futures snapshot store down');
      },
    });
    const engineA = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now, paceMs: 0 },
      depsNoFutures
    );
    const recomputedA = await recomputePerpSignal(
      { symbol: 'BTCUSDT', barT: BASE_BART, now },
      depsNoFutures
    );
    expect(engineA[0].status).toBe('scored');
    expect(recomputedA).not.toBeNull();
    if (engineA[0].status === 'scored' && recomputedA) {
      expect(recomputedA.score).toBe(engineA[0].score);
      expect(recomputedA.tier).toBe(engineA[0].tier);
      for (const comp of engineA[0].components) {
        const rc = recomputedA.components.find((c) => c.category === comp.category);
        expect(rc?.score).toBe(comp.score);
        expect(rc?.weight).toBe(comp.weight);
      }
    }

    // Case B: fearAndGreed rejects
    const depsNoFg = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? candles4h : candles1d),
      fearAndGreed: async () => {
        throw new Error('Fear greed API down');
      },
    });
    const engineB = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now, paceMs: 0 },
      depsNoFg
    );
    const recomputedB = await recomputePerpSignal(
      { symbol: 'BTCUSDT', barT: BASE_BART, now },
      depsNoFg
    );
    expect(engineB[0].status).toBe('scored');
    expect(recomputedB).not.toBeNull();
    if (engineB[0].status === 'scored' && recomputedB) {
      expect(recomputedB.score).toBe(engineB[0].score);
      expect(recomputedB.tier).toBe(engineB[0].tier);
      for (const comp of engineB[0].components) {
        const rc = recomputedB.components.find((c) => c.category === comp.category);
        expect(rc?.score).toBe(comp.score);
        expect(rc?.weight).toBe(comp.weight);
      }
    }

    // Case C: HTF fetch rejects
    const depsNoHtf = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => {
        if (interval === '1d') throw new Error('HTF 1d fetch failed');
        return candles4h;
      },
    });
    const engineC = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now, paceMs: 0 },
      depsNoHtf
    );
    const recomputedC = await recomputePerpSignal(
      { symbol: 'BTCUSDT', barT: BASE_BART, now },
      depsNoHtf
    );
    expect(engineC[0].status).toBe('scored');
    expect(recomputedC).not.toBeNull();
    if (engineC[0].status === 'scored' && recomputedC) {
      expect(recomputedC.score).toBe(engineC[0].score);
      expect(recomputedC.tier).toBe(engineC[0].tier);
      for (const comp of engineC[0].components) {
        const rc = recomputedC.components.find((c) => c.category === comp.category);
        expect(rc?.score).toBe(comp.score);
        expect(rc?.weight).toBe(comp.weight);
      }
    }
  });

  it('3. recomputePerpSignal returns null without throwing on fetch error, missing bar, too few candles, now before close', async () => {
    const now = BASE_LTF_CLOSE + 60_000;

    // kline fetch rejects
    const depsFetchError = createMockDeps({
      fetchOhlcv: async () => {
        throw new Error('Network timeout');
      },
    });
    await expect(
      recomputePerpSignal({ symbol: 'BTCUSDT', barT: BASE_BART, now }, depsFetchError)
    ).resolves.toBeNull();

    // last closed bar is not barT
    const barsOld = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART - BAR_MS,
    });
    const depsBarMissing = createMockDeps({
      fetchOhlcv: async () => barsOld,
    });
    await expect(
      recomputePerpSignal({ symbol: 'BTCUSDT', barT: BASE_BART, now }, depsBarMissing)
    ).resolves.toBeNull();

    // too few candles
    const bars300 = makeDeterministicCandles({
      count: 300,
      interval: '4h',
      endOpenTime: BASE_BART,
    });
    const depsTooFew = createMockDeps({
      fetchOhlcv: async () => bars300,
    });
    await expect(
      recomputePerpSignal({ symbol: 'BTCUSDT', barT: BASE_BART, now }, depsTooFew)
    ).resolves.toBeNull();

    // now before bar close
    const depsNormal = createMockDeps();
    const nowBeforeClose = BASE_LTF_CLOSE - 1_000;
    await expect(
      recomputePerpSignal(
        { symbol: 'BTCUSDT', barT: BASE_BART, now: nowBeforeClose },
        depsNormal
      )
    ).resolves.toBeNull();
  });

  it('4. checkScoreParity handles exact, tolerance boundary, missing category and weight mismatch', () => {
    const baseStored = {
      score: 30.5,
      components: [
        { category: 'trend', score: 40, weight: 0.25 },
        { category: 'momentum', score: 20, weight: 0.2 },
      ],
    };

    const makeRecomputed = (
      score: number,
      components: Array<{ category: keyof SignalWeights; score: number; weight: number }>
    ): CompositeSignal => ({
      symbol: 'BTCUSDT',
      interval: '4h',
      score,
      tier: 'buy',
      confidence: 50,
      timestamp: 0,
      components: components.map((c) => ({
        category: c.category,
        score: c.score,
        weight: c.weight,
        weightedScore: c.score * c.weight,
        signals: [],
      })),
    });

    // Equal is ok
    const exact = makeRecomputed(30.5, [
      { category: 'trend', score: 40, weight: 0.25 },
      { category: 'momentum', score: 20, weight: 0.2 },
    ]);
    const resExact = checkScoreParity(baseStored, exact);
    expect(resExact.ok).toBe(true);
    expect(resExact.dScore).toBe(0);

    // Score off by 1e-5 is not ok, dScore is 1e-5
    const scoreOff = makeRecomputed(30.50001, [
      { category: 'trend', score: 40, weight: 0.25 },
      { category: 'momentum', score: 20, weight: 0.2 },
    ]);
    const resScoreOff = checkScoreParity(baseStored, scoreOff);
    expect(resScoreOff.ok).toBe(false);
    expect(resScoreOff.dScore).toBeCloseTo(1e-5, 8);

    // One category score off by 1e-5 is not ok
    const catScoreOff = makeRecomputed(30.5, [
      { category: 'trend', score: 40.00001, weight: 0.25 },
      { category: 'momentum', score: 20, weight: 0.2 },
    ]);
    const resCatScoreOff = checkScoreParity(baseStored, catScoreOff);
    expect(resCatScoreOff.ok).toBe(false);

    // Missing category on recomputed side is not ok
    const missingCat = makeRecomputed(30.5, [
      { category: 'trend', score: 40, weight: 0.25 },
    ]);
    expect(checkScoreParity(baseStored, missingCat).ok).toBe(false);

    // Extra category on recomputed side is not ok
    const extraCat = makeRecomputed(30.5, [
      { category: 'trend', score: 40, weight: 0.25 },
      { category: 'momentum', score: 20, weight: 0.2 },
      { category: 'volume', score: 10, weight: 0.1 },
    ]);
    expect(checkScoreParity(baseStored, extraCat).ok).toBe(false);

    // Weight off by 1e-5 is not ok
    const weightOff = makeRecomputed(30.5, [
      { category: 'trend', score: 40, weight: 0.25001 },
      { category: 'momentum', score: 20, weight: 0.2 },
    ]);
    expect(checkScoreParity(baseStored, weightOff).ok).toBe(false);

    // Off by 1e-9 is ok
    const tinyOff = makeRecomputed(30.5 + 1e-9, [
      { category: 'trend', score: 40 + 1e-9, weight: 0.25 + 1e-9 },
      { category: 'momentum', score: 20 - 1e-9, weight: 0.2 - 1e-9 },
    ]);
    const resTiny = checkScoreParity(baseStored, tinyOff);
    expect(resTiny.ok).toBe(true);
    expect(resTiny.dScore).toBeCloseTo(1e-9, 12);
  });

  it('5. buildReasonLines for a long with stored components and recomputed trend signals', () => {
    const stored = [
      { category: 'trend', score: 44, weight: 0.225 },
      { category: 'momentum', score: 20, weight: 0.225 },
      { category: 'volume', score: -30, weight: 0.135 },
      { category: 'futures', score: 5, weight: 0.135 },
      { category: 'sentiment', score: 0, weight: 0.09 },
    ];

    const recomputed: CompositeSignal = {
      symbol: 'BTCUSDT',
      interval: '4h',
      score: 31.2,
      tier: 'buy',
      confidence: 50,
      timestamp: 0,
      components: [
        {
          category: 'trend',
          score: 44,
          weight: 0.225,
          weightedScore: 9.9,
          signals: [
            {
              name: 'supertrend',
              direction: 'bullish',
              strength: 60,
              description: 'SuperTrend bullish',
            },
            {
              name: 'sma',
              direction: 'bullish',
              strength: 80,
              description: 'Price above SMA50 & SMA200, golden cross',
            },
            {
              name: 'x',
              direction: 'bearish',
              strength: 90,
              description: 'X',
            },
          ],
        },
        {
          category: 'momentum',
          score: 20,
          weight: 0.225,
          weightedScore: 4.5,
          signals: [],
        },
        {
          category: 'volume',
          score: -30,
          weight: 0.135,
          weightedScore: -4.05,
          signals: [],
        },
        {
          category: 'futures',
          score: 5,
          weight: 0.135,
          weightedScore: 0.675,
          signals: [],
        },
      ],
    };

    const lines = buildReasonLines({
      side: 'long',
      engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
      stored,
      recomputed,
    });

    expect(lines).toEqual([
      'v8 composite on perp 4h bars 31.20 above +28',
      'Trend +44.0: Price above SMA50 & SMA200, golden cross',
      'Momentum +20.0 (weight 23%)',
      'Futures positioning +5.0 (weight 14%)',
      'Against: Volume -30.0 (weight 14%)',
    ]);
  });

  it('6. buildReasonLines for a short with the same components', () => {
    const stored = [
      { category: 'trend', score: 44, weight: 0.225 },
      { category: 'momentum', score: 20, weight: 0.225 },
      { category: 'volume', score: -30, weight: 0.135 },
      { category: 'futures', score: 5, weight: 0.135 },
      { category: 'sentiment', score: 0, weight: 0.09 },
    ];

    const recomputed: CompositeSignal = {
      symbol: 'BTCUSDT',
      interval: '4h',
      score: -31.2,
      tier: 'sell',
      confidence: 50,
      timestamp: 0,
      components: [
        {
          category: 'trend',
          score: 44,
          weight: 0.225,
          weightedScore: 9.9,
          signals: [
            {
              name: 'sma',
              direction: 'bullish',
              strength: 80,
              description: 'Price above SMA50 & SMA200, golden cross',
            },
          ],
        },
      ],
    };

    const lines = buildReasonLines({
      side: 'short',
      engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
      stored,
      recomputed,
    });

    expect(lines).toEqual([
      'v8 composite on perp 4h bars 31.20 above +28',
      'Volume -30.0 (weight 14%)',
      'Against: Trend +44.0: Price above SMA50 & SMA200, golden cross',
    ]);
  });

  it('7. buildReasonLines with recomputed: null falls back to weight form for all categories', () => {
    const stored = [
      { category: 'trend', score: 44, weight: 0.225 },
      { category: 'momentum', score: 20, weight: 0.225 },
      { category: 'volume', score: -30, weight: 0.135 },
      { category: 'futures', score: 5, weight: 0.135 },
      { category: 'sentiment', score: 0, weight: 0.09 },
    ];

    const lines = buildReasonLines({
      side: 'long',
      engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
      stored,
      recomputed: null,
    });

    expect(lines).toEqual([
      'v8 composite on perp 4h bars 31.20 above +28',
      'Trend +44.0 (weight 23%)',
      'Momentum +20.0 (weight 23%)',
      'Futures positioning +5.0 (weight 14%)',
      'Against: Volume -30.0 (weight 14%)',
    ]);
  });

  it('8. buildReasonLines maxLines budget keeps against line and respects bounds', () => {
    const stored = [
      { category: 'trend', score: 44, weight: 0.225 },
      { category: 'momentum', score: 20, weight: 0.225 },
      { category: 'volume', score: -30, weight: 0.135 },
      { category: 'futures', score: 5, weight: 0.135 },
      { category: 'sentiment', score: 0, weight: 0.09 },
    ];

    const recomputed: CompositeSignal = {
      symbol: 'BTCUSDT',
      interval: '4h',
      score: 31.2,
      tier: 'buy',
      confidence: 50,
      timestamp: 0,
      components: [
        {
          category: 'trend',
          score: 44,
          weight: 0.225,
          weightedScore: 9.9,
          signals: [
            {
              name: 'sma',
              direction: 'bullish',
              strength: 80,
              description: 'Price above SMA50 & SMA200, golden cross',
            },
          ],
        },
      ],
    };

    // maxLines: 3 keeps engine reason, largest agreeing category, and against line
    const lines3 = buildReasonLines({
      side: 'long',
      engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
      stored,
      recomputed,
      maxLines: 3,
    });
    expect(lines3).toEqual([
      'v8 composite on perp 4h bars 31.20 above +28',
      'Trend +44.0: Price above SMA50 & SMA200, golden cross',
      'Against: Volume -30.0 (weight 14%)',
    ]);

    // maxLines: 1 keeps only engine reason
    const lines1 = buildReasonLines({
      side: 'long',
      engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
      stored,
      recomputed,
      maxLines: 1,
    });
    expect(lines1).toEqual(['v8 composite on perp 4h bars 31.20 above +28']);
  });

  it('9. buildReasonLines engineReason fallback, whitespace flattening, length cutoff, unknown category and NaN filtering', () => {
    // Null engineReason gives fallback first line
    const linesNullReason = buildReasonLines({
      side: 'long',
      engineReason: null,
      stored: [],
      recomputed: null,
    });
    expect(linesNullReason).toEqual([
      'v8 composite on perp 4h bars (no reason recorded)',
    ]);

    // Empty engineReason gives fallback first line
    const linesEmptyReason = buildReasonLines({
      side: 'long',
      engineReason: '',
      stored: [],
      recomputed: null,
    });
    expect(linesEmptyReason).toEqual([
      'v8 composite on perp 4h bars (no reason recorded)',
    ]);

    // Line break and tab in description become one space
    const longDesc = 'A'.repeat(300);
    const recomputedCustom: CompositeSignal = {
      symbol: 'BTCUSDT',
      interval: '4h',
      score: 10,
      tier: 'buy',
      confidence: 50,
      timestamp: 0,
      components: [
        {
          category: 'trend',
          score: 10,
          weight: 0.5,
          weightedScore: 5,
          signals: [
            {
              name: 's1',
              direction: 'bullish',
              strength: 50,
              description: 'First line\nwith newline\tand tab',
            },
          ],
        },
        {
          category: 'momentum',
          score: 10,
          weight: 0.5,
          weightedScore: 5,
          signals: [
            {
              name: 's2',
              direction: 'bullish',
              strength: 50,
              description: longDesc,
            },
          ],
        },
      ],
    };

    const linesWhitespace = buildReasonLines({
      side: 'long',
      engineReason: 'test',
      stored: [{ category: 'trend', score: 10, weight: 0.5 }],
      recomputed: recomputedCustom,
    });
    expect(linesWhitespace[1]).toBe(
      'Trend +10.0: First line with newline and tab'
    );

    // 300 character description is cut to 160 characters
    const linesCutoff = buildReasonLines({
      side: 'long',
      engineReason: 'test',
      stored: [{ category: 'momentum', score: 10, weight: 0.5 }],
      recomputed: recomputedCustom,
    });
    expect(linesCutoff[1]).toBe(`Momentum +10.0: ${'A'.repeat(160)}`);
    expect(linesCutoff[1].length).toBe('Momentum +10.0: '.length + 160);

    // Unknown category foo printed as foo
    const linesUnknown = buildReasonLines({
      side: 'long',
      engineReason: 'test',
      stored: [{ category: 'foo', score: 15, weight: 0.2 }],
      recomputed: null,
    });
    expect(linesUnknown[1]).toBe('foo +15.0 (weight 20%)');

    // NaN score component is left out
    const linesNan = buildReasonLines({
      side: 'long',
      engineReason: 'test',
      stored: [
        { category: 'trend', score: NaN, weight: 0.2 },
        { category: 'momentum', score: 20, weight: 0.2 },
      ],
      recomputed: null,
    });
    expect(linesNan).toEqual([
      'test',
      'Momentum +20.0 (weight 20%)',
    ]);
  });

  it('10. buildSignalReasons handles null stored, null recomputation, score mismatch, parity success and sync throw', async () => {
    const now = BASE_LTF_CLOSE + 60_000;
    const baseStored = {
      score: 31.2,
      components: [
        { category: 'trend', score: 44, weight: 0.225 },
        { category: 'momentum', score: 20, weight: 0.225 },
        { category: 'volume', score: -30, weight: 0.135 },
      ],
    };

    // 1. stored is null
    const resNullStored = await buildSignalReasons({
      symbol: 'BTCUSDT',
      side: 'long',
      signalBarT: BASE_BART,
      now,
      engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
      stored: null,
    });
    expect(resNullStored).toEqual({
      lines: [
        'v8 composite on perp 4h bars 31.20 above +28',
        "The engine's score row was not found",
      ],
      source: 'categories',
      parityOk: null,
      dScore: null,
    });

    // 2. recomputation returns null (fetch error)
    const depsNullRecomp = createMockDeps({
      fetchOhlcv: async () => {
        throw new Error('fetch failed');
      },
    });
    const resNullRecomp = await buildSignalReasons(
      {
        symbol: 'BTCUSDT',
        side: 'long',
        signalBarT: BASE_BART,
        now,
        engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
        stored: baseStored,
      },
      depsNullRecomp
    );
    expect(resNullRecomp.source).toBe('categories');
    expect(resNullRecomp.parityOk).toBeNull();
    expect(resNullRecomp.dScore).toBeNull();
    // Lines should be weight format without descriptions
    for (const line of resNullRecomp.lines.slice(1)) {
      expect(line).toMatch(/\(weight \d+%\)$/);
    }

    // 3. recomputation score differs by 0.5: parityOk false, dScore 0.5, no description
    const candles4h = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART,
    });
    const candles1d = makeDeterministicCandles({
      count: 500,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE - intervalToMs('1d'),
    });
    const depsParityMismatch = createMockDeps({
      fetchOhlcv: async (_s, interval) => (interval === '4h' ? candles4h : candles1d),
    });
    // Compute what normal signal scores to
    const computedSignal = await recomputePerpSignal(
      { symbol: 'BTCUSDT', barT: BASE_BART, now },
      depsParityMismatch
    );
    expect(computedSignal).not.toBeNull();
    const actualScore = computedSignal!.score;
    // Set stored to actualScore - 0.5 so recomputed - stored === 0.5
    const resMismatch = await buildSignalReasons(
      {
        symbol: 'BTCUSDT',
        side: 'long',
        signalBarT: BASE_BART,
        now,
        engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
        stored: {
          score: actualScore - 0.5,
          components: baseStored.components,
        },
      },
      depsParityMismatch
    );
    expect(resMismatch.source).toBe('categories');
    expect(resMismatch.parityOk).toBe(false);
    expect(resMismatch.dScore).toBeCloseTo(0.5, 6);
    // No descriptions in lines
    for (const line of resMismatch.lines.slice(1)) {
      expect(line).toMatch(/\(weight \d+%\)$/);
    }

    // 4. Parity holding: source 'recomputed', parityOk true, descriptions present
    const resParityOk = await buildSignalReasons(
      {
        symbol: 'BTCUSDT',
        side: 'long',
        signalBarT: BASE_BART,
        now,
        engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
        stored: {
          score: actualScore,
          components: computedSignal!.components.map((c) => ({
            category: c.category,
            score: c.score,
            weight: c.weight,
          })),
        },
      },
      depsParityMismatch
    );
    expect(resParityOk.source).toBe('recomputed');
    expect(resParityOk.parityOk).toBe(true);
    expect(resParityOk.dScore).toBeCloseTo(0, 8);
    // At least one description line is present (has a colon and not just weight)
    const hasDescription = resParityOk.lines
      .slice(1)
      .some((l) => l.includes(': ') && !l.includes('(weight '));
    expect(hasDescription).toBe(true);

    // 5. Dependency throws synchronously inside recomputation: still resolves, source 'categories'
    const depsSyncThrow = createMockDeps({
      weights: () => {
        throw new Error('Synchronous throw in dependency');
      },
    });
    const resSyncThrow = await buildSignalReasons(
      {
        symbol: 'BTCUSDT',
        side: 'long',
        signalBarT: BASE_BART,
        now,
        engineReason: 'test',
        stored: baseStored,
      },
      depsSyncThrow
    );
    expect(resSyncThrow.source).toBe('categories');
    expect(resSyncThrow.parityOk).toBeNull();
    expect(resSyncThrow.dScore).toBeNull();
  });

  it('11. No line of any test output contains an em dash, an en dash or an emoji', async () => {
    // Collect strings from all functions and verify no em dash, en dash, or emoji exists
    const forbiddenPattern = /[\u2013\u2014\p{Extended_Pictographic}]/u;

    const stored = [
      { category: 'trend', score: 44, weight: 0.225 },
      { category: 'momentum', score: 20, weight: 0.225 },
      { category: 'volume', score: -30, weight: 0.135 },
      { category: 'futures', score: 5, weight: 0.135 },
      { category: 'sentiment', score: 0, weight: 0.09 },
    ];

    const linesLong = buildReasonLines({
      side: 'long',
      engineReason: 'v8 composite on perp 4h bars 31.20 above +28',
      stored,
      recomputed: null,
    });
    for (const line of linesLong) {
      expect(forbiddenPattern.test(line)).toBe(false);
    }

    const linesFallback = buildReasonLines({
      side: 'long',
      engineReason: null,
      stored,
      recomputed: null,
    });
    for (const line of linesFallback) {
      expect(forbiddenPattern.test(line)).toBe(false);
    }

    const resNullStored = await buildSignalReasons({
      symbol: 'BTCUSDT',
      side: 'long',
      signalBarT: BASE_BART,
      now: BASE_LTF_CLOSE + 60_000,
      engineReason: null,
      stored: null,
    });
    for (const line of resNullStored.lines) {
      expect(forbiddenPattern.test(line)).toBe(false);
    }
  });

  // Main session review 2026-11-16.

  it('12. Categories are ordered by contribution (score times weight), not by score', () => {
    // sentiment has the higher score, trend the higher contribution: 50 * 0.09 = 4.5 against 30 * 0.225 = 6.75.
    const lines = buildReasonLines({
      side: 'long',
      engineReason: 'r',
      stored: [
        { category: 'sentiment', score: 50, weight: 0.09 },
        { category: 'trend', score: 30, weight: 0.225 },
      ],
      recomputed: null,
    });
    expect(lines).toEqual(['r', 'Trend +30.0 (weight 23%)', 'Sentiment +50.0 (weight 9%)']);
  });

  it('13. A category that contributes nothing is never a reason and never the against line', () => {
    const lines = buildReasonLines({
      side: 'long',
      engineReason: 'r',
      stored: [
        { category: 'trend', score: 30, weight: 0.225 },
        { category: 'volume', score: 0, weight: 0.135 },
        { category: 'futures', score: 20, weight: 0 },
      ],
      recomputed: null,
    });
    expect(lines).toEqual(['r', 'Trend +30.0 (weight 23%)']);
  });

  it('14. At most three agreeing categories are printed, however many lines are allowed', () => {
    const lines = buildReasonLines({
      side: 'long',
      engineReason: 'r',
      stored: [
        { category: 'trend', score: 50, weight: 0.2 },
        { category: 'momentum', score: 40, weight: 0.2 },
        { category: 'volume', score: 30, weight: 0.2 },
        { category: 'futures', score: 20, weight: 0.2 },
        { category: 'sentiment', score: -10, weight: 0.2 },
      ],
      recomputed: null,
      maxLines: 10,
    });
    expect(lines).toEqual([
      'r',
      'Trend +50.0 (weight 20%)',
      'Momentum +40.0 (weight 20%)',
      'Volume +30.0 (weight 20%)',
      'Against: Sentiment -10.0 (weight 20%)',
    ]);
  });

  it('15. A recomputation one bar later still scores the SIGNAL bar, equal to the engine at that later time', async () => {
    // The fetch returns bars up to one bar AFTER the signal bar, as it does when the notifier is late.
    const laterEnd = BASE_BART + BAR_MS;
    const candles4h = makeDeterministicCandles({ count: 502, interval: '4h', endOpenTime: laterEnd, seed: 7 });
    const candles1d = makeDeterministicCandles({
      count: 500,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE - intervalToMs('1d'),
      seed: 9,
    });
    const deps = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? candles4h : candles1d),
    });
    // Now is after the later bar closed too.
    const now = laterEnd + BAR_MS + 60_000;
    const engine = await scorePerpBars({ symbols: ['BTCUSDT'], barT: BASE_BART, now, paceMs: 0 }, deps);
    expect(engine[0].status).toBe('scored');
    const recomputed = await recomputePerpSignal({ symbol: 'BTCUSDT', barT: BASE_BART, now }, deps);
    expect(recomputed).not.toBeNull();
    if (engine[0].status === 'scored') {
      expect(recomputed!.score).toBe(engine[0].score);
    }
  });

  it('16. A score difference that is not a number is stored as null', async () => {
    const deps = createMockDeps();
    const res = await buildSignalReasons(
      {
        symbol: 'BTCUSDT',
        side: 'long',
        signalBarT: BASE_BART,
        now: BASE_LTF_CLOSE + 60_000,
        engineReason: 'r',
        stored: { score: Number.NaN, components: [{ category: 'trend', score: 10, weight: 0.2 }] },
      },
      deps
    );
    expect(res.source).toBe('categories');
    expect(res.parityOk).toBe(false);
    expect(res.dScore).toBeNull();
  });
});
