import { describe, expect, it } from 'vitest';
import {
  MAX_SERIES_STEPS,
  TREND_READING_MISSES,
  kindReadingOf,
  readingRowAt,
  readingRowSeries,
  trendOfComponents,
  trendReadingAt,
  trendReadingSeries,
} from './trend-readings';
import { PRICE4_CATEGORIES, price4OfComponents, readingOf } from './reading-kinds';
import { READING_KINDS } from './types';
import { scoreBar } from '@/lib/signals/score-bar';
import { computeSuperTrend } from '@/lib/indicators/supertrend';
import {
  PERP_SCORE_INTERVAL,
  PERP_SCORE_STYLE,
  type PerpScoreDeps,
  scorePerpBars,
} from './perp-score';
import { intervalToMs } from '@/lib/intervals';
import type { OHLCV } from '@/types/market';
import type { FuturesData } from '@/types/futures';
import type {
  CompositeSignal,
  SentimentData,
  SignalComponent,
  SignalWeights,
} from '@/types/signal';
import type { ScoreBarInput } from '@/lib/signals/score-bar';
import { DEFAULT_TEMPLATE_WEIGHTS } from '@/lib/models/signal-template';

const BAR_MS = intervalToMs(PERP_SCORE_INTERVAL); // 14_400_000
const BASE_BART = Date.UTC(2026, 0, 1, 20, 0, 0); // 1767307200000, 4h grid aligned

function mulberry32(seed: number): () => number {
  return function () {
    let t = (seed += 0x6d2b79f5);
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function makeBars(count: number, seed: number, endBarT: number): OHLCV[] {
  const step = BAR_MS;
  const rand = mulberry32(seed);
  const bars: OHLCV[] = [];
  let price = 100;

  for (let i = 0; i < count; i++) {
    const timestamp = endBarT - (count - 1 - i) * step;
    const open = price;
    const delta = (rand() - 0.48) * 4;
    const close = Math.max(10, open + delta);
    const high = Math.max(open, close) + rand() * 2 + 0.1;
    const low = Math.max(1, Math.min(open, close) - (rand() * 2 + 0.1));
    const volume = 1000 + rand() * 500;
    const takerBuyVolume = volume * (0.4 + rand() * 0.2);

    bars.push({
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
  return bars;
}

function make1dBars(count: number, seed: number, endOpenTime: number): OHLCV[] {
  const step = intervalToMs('1d');
  const rand = mulberry32(seed);
  const bars: OHLCV[] = [];
  let price = 100;

  for (let i = 0; i < count; i++) {
    const timestamp = endOpenTime - (count - 1 - i) * step;
    const open = price;
    const delta = (rand() - 0.48) * 8;
    const close = Math.max(10, open + delta);
    const high = Math.max(open, close) + rand() * 3 + 0.2;
    const low = Math.max(1, Math.min(open, close) - (rand() * 3 + 0.2));
    const volume = 10000 + rand() * 5000;
    const takerBuyVolume = volume * 0.5;

    bars.push({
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
  return bars;
}

function buildFixtureFutures(timestamp: number): FuturesData {
  return {
    fundingRate: {
      symbol: 'XRPUSDT',
      fundingRate: 0.0001,
      fundingTime: timestamp,
      markPrice: 1.5,
    },
    openInterest: {
      symbol: 'XRPUSDT',
      openInterest: 500000,
      time: timestamp,
    },
    longShortRatio: {
      symbol: 'XRPUSDT',
      longShortRatio: 1.1,
      longAccount: 0.52,
      shortAccount: 0.48,
      timestamp,
      zScore: 0.3,
    },
  };
}

const FIXTURE_FEAR_GREED: SentimentData = {
  fearGreedIndex: 65,
  label: 'Greed',
};

const CUSTOM_WEIGHTS: SignalWeights = {
  trend: 0.35,
  momentum: 0.15,
  volume: 0.1,
  volatility: 0.1,
  futures: 0.15,
  sentiment: 0.1,
  htf: 0.05,
};

describe('trend-readings', () => {
  it('1. Mirror of the live engine', async () => {
    const series = makeBars(520, 12345, BASE_BART + 519 * BAR_MS);
    const testIndices = [500, 508, 515];

    for (const index of testIndices) {
      const barT = series[index].timestamp;
      const formingBarT = barT + BAR_MS;
      const now = barT + BAR_MS + 75_000;
      const ltfClose = barT + BAR_MS;

      const fakeDeps: PerpScoreDeps = {
        fetchOhlcv: async (_symbol, interval, limit) => {
          if (interval === '4h') {
            return series.filter((b) => b.timestamp <= formingBarT).slice(-limit);
          }
          if (interval === '1d') {
            return make1dBars(500, 99999, ltfClose - intervalToMs('1d'));
          }
          return [];
        },
        storedFutures: async () => buildFixtureFutures(ltfClose),
        newsSentiment: async () => new Map([['XRPUSDT', { count: 12, avgSentiment: 0.55 }]]),
        fearAndGreed: async () => FIXTURE_FEAR_GREED,
        weights: async () => CUSTOM_WEIGHTS,
        sleep: async () => {},
      };

      const outcomes = await scorePerpBars(
        { symbols: ['XRPUSDT'], barT, now, paceMs: 0 },
        fakeDeps
      );

      expect(outcomes).toHaveLength(1);
      const outcome = outcomes[0];
      expect(outcome.status).toBe('scored');

      if (outcome.status === 'scored') {
        expect(outcome.inputs.hasFutures).toBe(true);
        expect(outcome.inputs.hasSentiment).toBe(true);
        expect(outcome.inputs.hasHtf).toBe(true);

        const barsUpToBarT = series.filter((b) => b.timestamp <= barT);
        const reading = trendReadingAt(barsUpToBarT, barT, 'XRPUSDT');

        expect(reading.ok).toBe(true);
        if (reading.ok) {
          expect(reading.candles).toBe(500);
          const trendComponent = outcome.components.find((c) => c.category === 'trend');
          expect(trendComponent).toBeDefined();
          expect(trendComponent!.score).toBe(reading.value);
        }
      }
    }
  });

  it('2. The reading does not depend on the other inputs', async () => {
    const series = makeBars(520, 12345, BASE_BART + 519 * BAR_MS);
    const testIndices = [500, 508, 515];
    let differsCount = 0;

    for (const index of testIndices) {
      const barT = series[index].timestamp;
      const formingBarT = barT + BAR_MS;
      const now = barT + BAR_MS + 75_000;
      const ltfClose = barT + BAR_MS;

      const fakeDepsFull: PerpScoreDeps = {
        fetchOhlcv: async (_symbol, interval, limit) => {
          if (interval === '4h') {
            return series.filter((b) => b.timestamp <= formingBarT).slice(-limit);
          }
          if (interval === '1d') {
            return make1dBars(500, 99999, ltfClose - intervalToMs('1d'));
          }
          return [];
        },
        storedFutures: async () => buildFixtureFutures(ltfClose),
        newsSentiment: async () => new Map([['XRPUSDT', { count: 12, avgSentiment: 0.55 }]]),
        fearAndGreed: async () => FIXTURE_FEAR_GREED,
        weights: async () => CUSTOM_WEIGHTS,
        sleep: async () => {},
      };

      const fakeDepsMinimal: PerpScoreDeps = {
        fetchOhlcv: async (_symbol, interval, limit) => {
          if (interval === '4h') {
            return series.filter((b) => b.timestamp <= formingBarT).slice(-limit);
          }
          if (interval === '1d') {
            throw new Error('HTF 1d fetch error');
          }
          return [];
        },
        storedFutures: async () => null,
        newsSentiment: async () => new Map(),
        fearAndGreed: async () => {
          throw new Error('Fear & Greed unavailable');
        },
        weights: async (style) => DEFAULT_TEMPLATE_WEIGHTS[style],
        sleep: async () => {},
      };

      const [outcomesFull, outcomesMinimal] = await Promise.all([
        scorePerpBars({ symbols: ['XRPUSDT'], barT, now, paceMs: 0 }, fakeDepsFull),
        scorePerpBars({ symbols: ['XRPUSDT'], barT, now, paceMs: 0 }, fakeDepsMinimal),
      ]);

      const outcomeFull = outcomesFull[0];
      const outcomeMinimal = outcomesMinimal[0];

      expect(outcomeFull.status).toBe('scored');
      expect(outcomeMinimal.status).toBe('scored');

      if (outcomeFull.status === 'scored' && outcomeMinimal.status === 'scored') {
        expect(outcomeMinimal.inputs.hasFutures).toBe(false);
        expect(outcomeMinimal.inputs.hasSentiment).toBe(false);
        expect(outcomeMinimal.inputs.hasHtf).toBe(false);

        const trendFull = outcomeFull.components.find((c) => c.category === 'trend')!.score;
        const trendMinimal = outcomeMinimal.components.find((c) => c.category === 'trend')!.score;
        expect(trendMinimal).toBe(trendFull);

        const barsUpToBarT = series.filter((b) => b.timestamp <= barT);
        const reading = trendReadingAt(barsUpToBarT, barT, 'XRPUSDT');
        expect(reading.ok).toBe(true);
        if (reading.ok) {
          expect(trendMinimal).toBe(reading.value);
        }

        if (outcomeFull.score !== outcomeMinimal.score) {
          differsCount++;
        }
      }
    }

    expect(differsCount).toBeGreaterThan(0);
  });

  it('3. bar_missing', () => {
    expect(TREND_READING_MISSES).toContain('bar_missing');
    const resEmpty = trendReadingAt([], BASE_BART, 'XRPUSDT');
    expect(resEmpty).toMatchObject({ ok: false, reason: 'bar_missing' });

    const bars500 = makeBars(500, 11, BASE_BART);
    const barsNoBarT = bars500.filter((b) => b.timestamp !== BASE_BART);
    const resMissing = trendReadingAt(barsNoBarT, BASE_BART, 'XRPUSDT');
    expect(resMissing).toMatchObject({ ok: false, reason: 'bar_missing' });
  });

  it('4. insufficient_candles', () => {
    const bars499 = makeBars(499, 22, BASE_BART);
    const res499 = trendReadingAt(bars499, BASE_BART, 'XRPUSDT');
    expect(res499).toEqual({
      ok: false,
      barT: BASE_BART,
      reason: 'insufficient_candles',
      detail: 'Insufficient candles: 499 < 500',
    });

    const bars500 = makeBars(500, 22, BASE_BART);
    const res500 = trendReadingAt(bars500, BASE_BART, 'XRPUSDT');
    expect(res500.ok).toBe(true);
    if (res500.ok) {
      expect(res500.candles).toBe(500);
    }
  });

  it('5. A gap inside the window', async () => {
    const bars501 = makeBars(501, 33, BASE_BART);
    const gapBarTimestamp = bars501[400].timestamp;
    const barsWithGap = bars501.filter((b) => b.timestamp !== gapBarTimestamp);
    expect(barsWithGap).toHaveLength(500);
    expect(barsWithGap[barsWithGap.length - 1].timestamp).toBe(BASE_BART);

    const reading = trendReadingAt(barsWithGap, BASE_BART, 'XRPUSDT');
    expect(reading.ok).toBe(true);
    if (reading.ok) {
      expect(reading.candles).toBe(500);
    }

    const formingBar = makeBars(1, 44, BASE_BART + BAR_MS)[0];
    const now = BASE_BART + BAR_MS + 75_000;
    const ltfClose = BASE_BART + BAR_MS;

    const fakeDeps: PerpScoreDeps = {
      fetchOhlcv: async (_symbol, interval, limit) => {
        if (interval === '4h') {
          return [...barsWithGap, formingBar].slice(-limit);
        }
        if (interval === '1d') {
          return make1dBars(500, 99999, ltfClose - intervalToMs('1d'));
        }
        return [];
      },
      storedFutures: async () => buildFixtureFutures(ltfClose),
      newsSentiment: async () => new Map([['XRPUSDT', { count: 12, avgSentiment: 0.55 }]]),
      fearAndGreed: async () => FIXTURE_FEAR_GREED,
      weights: async () => CUSTOM_WEIGHTS,
      sleep: async () => {},
    };

    const outcomes = await scorePerpBars(
      { symbols: ['XRPUSDT'], barT: BASE_BART, now, paceMs: 0 },
      fakeDeps
    );

    expect(outcomes).toHaveLength(1);
    const outcome = outcomes[0];
    expect(outcome.status).toBe('scored');
    if (outcome.status === 'scored' && reading.ok) {
      const liveTrend = outcome.components.find((c) => c.category === 'trend')!.score;
      expect(reading.value).toBe(liveTrend);
    }
  });

  it('6. Causality and window', () => {
    const bars500 = makeBars(500, 55, BASE_BART);
    const baseReading = trendReadingAt(bars500, BASE_BART, 'XRPUSDT');
    expect(baseReading.ok).toBe(true);

    const laterBars = makeBars(20, 66, BASE_BART + 20 * BAR_MS).filter(
      (b) => b.timestamp > BASE_BART
    );
    const barsWithLater = [...bars500, ...laterBars];
    const readingLater = trendReadingAt(barsWithLater, BASE_BART, 'XRPUSDT');
    expect(readingLater.ok).toBe(true);
    if (baseReading.ok && readingLater.ok) {
      expect(readingLater.value).toBe(baseReading.value);
    }

    const oldestT = bars500[0].timestamp;
    const olderBars = makeBars(300, 77, oldestT - BAR_MS);
    const barsWithOlder = [...olderBars, ...bars500];
    const readingOlder = trendReadingAt(barsWithOlder, BASE_BART, 'XRPUSDT');
    expect(readingOlder.ok).toBe(true);
    if (baseReading.ok && readingOlder.ok) {
      expect(readingOlder.value).toBe(baseReading.value);
    }

    const bars499Oldest = bars500.slice(1);
    const readingOldestRemoved = trendReadingAt(bars499Oldest, BASE_BART, 'XRPUSDT');
    expect(readingOldestRemoved).toMatchObject({
      ok: false,
      reason: 'insufficient_candles',
    });
  });

  it('7. An injected scorer', () => {
    const bars500 = makeBars(500, 88, BASE_BART);

    const resThrow = trendReadingAt(bars500, BASE_BART, 'XRPUSDT', {
      scoreBar: () => {
        throw new Error('x'.repeat(300));
      },
    });
    expect(resThrow).toEqual({
      ok: false,
      barT: BASE_BART,
      reason: 'score_error',
      detail: 'x'.repeat(200),
    });
    if (!resThrow.ok) {
      expect(resThrow.detail).toHaveLength(200);
    }

    const buildSignalWithComponents = (components: SignalComponent[]): CompositeSignal => ({
      symbol: 'XRPUSDT',
      interval: '4h',
      score: 10,
      tier: 'neutral',
      confidence: 50,
      components,
      timestamp: BASE_BART,
    });

    const resNoTrend = trendReadingAt(bars500, BASE_BART, 'XRPUSDT', {
      scoreBar: () =>
        buildSignalWithComponents([
          { category: 'momentum', score: 10, weight: 1, weightedScore: 10, signals: [] },
        ]),
    });
    expect(resNoTrend).toEqual({
      ok: false,
      barT: BASE_BART,
      reason: 'not_finite',
      detail: 'no finite trend component',
    });

    const resTwoTrend = trendReadingAt(bars500, BASE_BART, 'XRPUSDT', {
      scoreBar: () =>
        buildSignalWithComponents([
          { category: 'trend', score: 10, weight: 0.5, weightedScore: 5, signals: [] },
          { category: 'trend', score: 20, weight: 0.5, weightedScore: 10, signals: [] },
        ]),
    });
    expect(resTwoTrend).toEqual({
      ok: false,
      barT: BASE_BART,
      reason: 'not_finite',
      detail: 'no finite trend component',
    });

    const resNanTrend = trendReadingAt(bars500, BASE_BART, 'XRPUSDT', {
      scoreBar: () =>
        buildSignalWithComponents([
          { category: 'trend', score: NaN, weight: 1, weightedScore: 0, signals: [] },
        ]),
    });
    expect(resNanTrend).toEqual({
      ok: false,
      barT: BASE_BART,
      reason: 'not_finite',
      detail: 'no finite trend component',
    });

    let passedInput: ScoreBarInput | null = null;
    trendReadingAt(bars500, BASE_BART, 'XRPUSDT', {
      scoreBar: (input) => {
        passedInput = input;
        return buildSignalWithComponents([
          { category: 'trend', score: 40, weight: 1, weightedScore: 40, signals: [] },
        ]);
      },
    });

    expect(passedInput).not.toBeNull();
    if (passedInput !== null) {
      const input: ScoreBarInput = passedInput;
      expect(input.futures).toBeNull();
      expect(input.sentiment).toBeNull();
      expect(input.htfContext).toBeNull();
      expect(input.interval).toBe('4h');
      expect(input.style).toBe(PERP_SCORE_STYLE);
      expect(input.candles).toHaveLength(500);
      expect(input.candles[input.candles.length - 1].timestamp).toBe(BASE_BART);
    }
  });

  it('8. trendOfComponents', () => {
    expect(
      trendOfComponents([
        { category: 'momentum', score: 20 },
        { category: 'trend', score: 45.5 },
        { category: 'volume', score: 10 },
      ])
    ).toBe(45.5);
    expect(trendOfComponents([])).toBeNull();
    expect(trendOfComponents([{ category: 'momentum', score: 20 }])).toBeNull();
    expect(
      trendOfComponents([
        { category: 'trend', score: 10 },
        { category: 'trend', score: 20 },
      ])
    ).toBeNull();
    expect(trendOfComponents([{ category: 'trend', score: NaN }])).toBeNull();
    expect(trendOfComponents([{ category: 'trend', score: Infinity }])).toBeNull();
    expect(trendOfComponents([{ category: 'trend', score: -Infinity }])).toBeNull();

    const scoreZero = trendOfComponents([{ category: 'trend', score: 0 }]);
    expect(typeof scoreZero).toBe('number');
    expect(scoreZero).toBe(0);

    const scoreNegZero = trendOfComponents([{ category: 'trend', score: -0 }]);
    expect(typeof scoreNegZero).toBe('number');
    expect(scoreNegZero).toBe(-0);
  });

  it('9. trendReadingSeries', () => {
    const fromBarT = BASE_BART;
    const toBarT = BASE_BART + 5 * BAR_MS;
    const bars505 = makeBars(505, 99, toBarT);

    const missingT = BASE_BART + 2 * BAR_MS;
    const barsWithRemoved = bars505.filter((b) => b.timestamp !== missingT);

    const seriesResult = trendReadingSeries(barsWithRemoved, fromBarT, toBarT, 'XRPUSDT');
    expect(seriesResult).toHaveLength(6);

    for (let i = 0; i < 6; i++) {
      const stepT = fromBarT + i * BAR_MS;
      expect(seriesResult[i]).toEqual(
        trendReadingAt(barsWithRemoved, stepT, 'XRPUSDT')
      );
    }
    expect(seriesResult[2]).toMatchObject({ ok: false, reason: 'bar_missing' });

    expect(() =>
      trendReadingSeries(bars505, toBarT, fromBarT - BAR_MS, 'XRPUSDT')
    ).toThrow(RangeError);

    expect(() =>
      trendReadingSeries(bars505, fromBarT + 1, toBarT, 'XRPUSDT')
    ).toThrow(RangeError);

    expect(() =>
      trendReadingSeries(bars505, fromBarT, NaN, 'XRPUSDT')
    ).toThrow(RangeError);

    expect(() =>
      trendReadingSeries(
        bars505,
        fromBarT,
        fromBarT + MAX_SERIES_STEPS * BAR_MS,
        'XRPUSDT'
      )
    ).toThrow(RangeError);

    // Exactly MAX_SERIES_STEPS steps are accepted (an empty series of bars: every step reads bar_missing).
    const full = trendReadingSeries([], fromBarT, fromBarT + (MAX_SERIES_STEPS - 1) * BAR_MS, 'XRPUSDT');
    expect(full).toHaveLength(MAX_SERIES_STEPS);
    expect(full[0].barT).toBe(fromBarT);
    expect(full[MAX_SERIES_STEPS - 1].barT).toBe(fromBarT + (MAX_SERIES_STEPS - 1) * BAR_MS);

    // An injected scorer is used for every step.
    let calls = 0;
    const injected = trendReadingSeries(bars505, toBarT - BAR_MS, toBarT, 'XRPUSDT', {
      scoreBar: () => {
        calls += 1;
        throw new Error('injected');
      },
    });
    expect(calls).toBe(2);
    expect(injected.map((r) => (r.ok ? 'ok' : r.reason))).toEqual(['score_error', 'score_error']);

    const singleResult = trendReadingSeries(bars505, fromBarT, fromBarT, 'XRPUSDT');
    expect(singleResult).toHaveLength(1);
    expect(singleResult[0]).toEqual(trendReadingAt(bars505, fromBarT, 'XRPUSDT'));
  });

  it('10. trendReadingAt with a barT off the 4h grid and with NaN throws a RangeError', () => {
    expect(() => trendReadingAt([], BASE_BART + 1, 'XRPUSDT')).toThrow(RangeError);
    expect(() => trendReadingAt([], NaN, 'XRPUSDT')).toThrow(RangeError);
  });

  it('11. Bars that are not strictly ascending are refused: a repeated bar and two swapped bars inside the window each read unordered_bars, and the same bars in order read ok.', () => {
    const barT = BASE_BART + 519 * BAR_MS;
    const clean = makeBars(520, 777, barT);
    expect(trendReadingAt(clean, barT, 'XRPUSDT').ok).toBe(true);

    const repeated = [...clean.slice(0, 270), clean[269], ...clean.slice(270)];
    expect(trendReadingAt(repeated, barT, 'XRPUSDT')).toMatchObject({ ok: false, reason: 'unordered_bars' });

    const swapped = [...clean];
    [swapped[300], swapped[301]] = [swapped[301], swapped[300]];
    expect(trendReadingAt(swapped, barT, 'XRPUSDT')).toMatchObject({ ok: false, reason: 'unordered_bars' });

    // Disorder older than the window does not matter: those bars are not scored.
    const oldSwap = [...clean];
    [oldSwap[2], oldSwap[3]] = [oldSwap[3], oldSwap[2]];
    expect(trendReadingAt(oldSwap, barT, 'XRPUSDT')).toEqual(trendReadingAt(clean, barT, 'XRPUSDT'));
    expect(TREND_READING_MISSES).toContain('unordered_bars');
  });

  it('12. A long series after the bar changes nothing: the reading at a bar with 2,000 later bars behind it equals the reading from the bars up to it.', () => {
    const all = makeBars(2600, 4242, BASE_BART + 2599 * BAR_MS);
    const barT = all[599].timestamp;
    const upTo = all.slice(0, 600);
    const withLater = trendReadingAt(all, barT, 'XRPUSDT');
    const alone = trendReadingAt(upTo, barT, 'XRPUSDT');
    expect(withLater.ok).toBe(true);
    expect(withLater).toEqual(alone);
  });

  it('13. A scorer that answers without a components list gives not_finite, never a throw.', () => {
    const barT = BASE_BART + 499 * BAR_MS;
    const bars = makeBars(500, 31, barT);
    const res = trendReadingAt(bars, barT, 'XRPUSDT', {
      scoreBar: () => ({ score: 1 }) as unknown as CompositeSignal,
    });
    expect(res).toMatchObject({ ok: false, reason: 'not_finite' });
  });

  it('14. Mirror of the live engine for every kind: the four price categories, price4, and the SuperTrend direction of readingRowAt equal what scorePerpBars returns, with full inputs and with none, and the direction is the SuperTrend vote inside the trend category. Both directions occur.', async () => {
    const directions = new Set<number>();
    for (const seed of [12345, 777, 4242, 9001]) {
      const series = makeBars(520, seed, BASE_BART + 519 * BAR_MS);
      for (const index of [500, 508, 515, 519]) {
        const barT = series[index].timestamp;
        const formingBarT = barT + BAR_MS;
        const now = barT + BAR_MS + 75_000;
        const ltfClose = barT + BAR_MS;
        const fetch4h = (limit: number) => series.filter((b) => b.timestamp <= formingBarT).slice(-limit);
        const full: PerpScoreDeps = {
          fetchOhlcv: async (_symbol, interval, limit) =>
            interval === '4h' ? fetch4h(limit) : interval === '1d' ? make1dBars(500, 99999, ltfClose - intervalToMs('1d')) : [],
          storedFutures: async () => buildFixtureFutures(ltfClose),
          newsSentiment: async () => new Map([['XRPUSDT', { count: 12, avgSentiment: 0.55 }]]),
          fearAndGreed: async () => FIXTURE_FEAR_GREED,
          weights: async () => CUSTOM_WEIGHTS,
          sleep: async () => {},
        };
        const minimal: PerpScoreDeps = {
          fetchOhlcv: async (_symbol, interval, limit) => {
            if (interval === '4h') return fetch4h(limit);
            throw new Error('HTF 1d fetch error');
          },
          storedFutures: async () => null,
          newsSentiment: async () => new Map(),
          fearAndGreed: async () => {
            throw new Error('Fear & Greed unavailable');
          },
          weights: async (style) => DEFAULT_TEMPLATE_WEIGHTS[style],
          sleep: async () => {},
        };

        const barsUpToBarT = series.filter((b) => b.timestamp <= barT);
        const row = readingRowAt(barsUpToBarT, barT, 'XRPUSDT');
        expect(row.ok).toBe(true);
        if (!row.ok) continue;
        expect(row.candles).toBe(500);
        expect(row.supertrendDir === 1 || row.supertrendDir === -1).toBe(true);
        directions.add(row.supertrendDir as number);

        // The direction is the vote the trend category was scored with.
        const signal = scoreBar({
          candles: barsUpToBarT.slice(-500),
          symbol: 'XRPUSDT',
          interval: '4h',
          style: PERP_SCORE_STYLE,
          futures: null,
          sentiment: null,
          weights: DEFAULT_TEMPLATE_WEIGHTS[PERP_SCORE_STYLE],
          htfContext: null,
        });
        const vote = signal.components.find((c) => c.category === 'trend')!.signals.find((sg) => sg.name === 'SuperTrend')!;
        expect(vote.direction === 'bullish' ? 1 : vote.direction === 'bearish' ? -1 : 0).toBe(row.supertrendDir);

        for (const deps of [full, minimal]) {
          const [outcome] = await scorePerpBars({ symbols: ['XRPUSDT'], barT, now, paceMs: 0 }, deps);
          expect(outcome.status).toBe('scored');
          if (outcome.status !== 'scored') continue;
          expect(outcome.supertrendDir).toBe(row.supertrendDir);
          for (const category of PRICE4_CATEGORIES) {
            const engine = outcome.components.find((c) => c.category === category)!.score;
            const seed4 = row.components.find((c) => c.category === category)!.score;
            expect(Number.isFinite(engine)).toBe(true);
            expect(seed4).toBe(engine);
          }
          for (const kind of READING_KINDS) {
            const fromEngine = readingOf(kind, outcome);
            const fromRow = kindReadingOf(kind, row);
            expect(fromEngine).not.toBeNull();
            expect(fromRow.ok).toBe(true);
            if (fromRow.ok) {
              expect(fromRow.value).toBe(fromEngine);
              expect(fromRow.candles).toBe(500);
            }
          }
          expect(price4OfComponents(row.components)).toBe(price4OfComponents(outcome.components));
        }
      }
    }
    expect([...directions].sort()).toEqual([-1, 1]);
  });

  it('15. kindReadingOf: a miss is passed on unchanged, a row without a finite reading of the kind is not_finite with the kind in its detail (the trend text is the old one), and trendReadingAt is kindReadingOf of the row.', () => {
    const series = makeBars(520, 12345, BASE_BART + 519 * BAR_MS);
    const barT = series[510].timestamp;
    const row = readingRowAt(series, barT, 'XRPUSDT');
    expect(row.ok).toBe(true);
    expect(trendReadingAt(series, barT, 'XRPUSDT')).toEqual(kindReadingOf('trend', row));

    const miss = readingRowAt(series.slice(0, 100), series[99].timestamp, 'XRPUSDT');
    expect(miss).toMatchObject({ ok: false, reason: 'insufficient_candles' });
    for (const kind of READING_KINDS) {
      expect(kindReadingOf(kind, miss)).toBe(miss);
    }

    const bare = { ok: true as const, barT, components: [{ category: 'trend', score: 12 }], supertrendDir: null, candles: 500 };
    expect(kindReadingOf('trend', bare)).toEqual({ ok: true, barT, value: 12, candles: 500 });
    expect(kindReadingOf('momentum', bare)).toEqual({ ok: false, barT, reason: 'not_finite', detail: 'no finite momentum reading' });
    expect(kindReadingOf('price4', bare)).toEqual({ ok: false, barT, reason: 'not_finite', detail: 'no finite price4 reading' });
    expect(kindReadingOf('supertrend', bare)).toEqual({ ok: false, barT, reason: 'not_finite', detail: 'no finite supertrend reading' });
    expect(kindReadingOf('trend', { ...bare, components: [] })).toEqual({
      ok: false,
      barT,
      reason: 'not_finite',
      detail: 'no finite trend component',
    });
    expect(kindReadingOf('supertrend', { ...bare, supertrendDir: -1 })).toEqual({ ok: true, barT, value: -1, candles: 500 });
  });

  it('16. readingRowSeries is readingRowAt at every grid step, oldest first, and trendReadingSeries is its trend view. The same bounds are refused.', () => {
    const series = makeBars(520, 12345, BASE_BART + 519 * BAR_MS);
    const from = series[505].timestamp;
    const to = series[510].timestamp;
    const rows = readingRowSeries(series, from, to, 'XRPUSDT');
    expect(rows).toHaveLength(6);
    rows.forEach((row, i) => {
      expect(row).toEqual(readingRowAt(series, from + i * BAR_MS, 'XRPUSDT'));
    });
    expect(trendReadingSeries(series, from, to, 'XRPUSDT')).toEqual(rows.map((row) => kindReadingOf('trend', row)));
    expect(() => readingRowSeries(series, to, from, 'XRPUSDT')).toThrow(RangeError);
    expect(() => readingRowSeries(series, from + 1, to, 'XRPUSDT')).toThrow(RangeError);
    expect(() => readingRowSeries(series, from, from + MAX_SERIES_STEPS * BAR_MS, 'XRPUSDT')).toThrow(RangeError);
  });

  it('17. The direction is the trend category`s own SuperTrend vote: bullish is 1, bearish is -1, and a score with no vote, two votes, another word, or no trend category gives null with the categories as they were. An entry that is not an object or cannot be read is left out and nothing throws.', () => {
    const series = makeBars(520, 12345, BASE_BART + 519 * BAR_MS);
    const barT = series[510].timestamp;
    const plain = readingRowAt(series, barT, 'XRPUSDT');
    expect(plain.ok).toBe(true);
    if (!plain.ok) return;

    type Vote = { name: string; direction: string; strength: number; description: string };
    /** The real score with the trend category's signals rewritten. */
    const withVotes = (edit: (signals: Vote[]) => Vote[]) =>
      readingRowAt(series, barT, 'XRPUSDT', {
        scoreBar: (input: ScoreBarInput) => {
          const real = scoreBar(input);
          return {
            ...real,
            components: real.components.map((c) =>
              c.category === 'trend' ? { ...c, signals: edit(c.signals as Vote[]) } : c
            ),
          } as CompositeSignal;
        },
      });
    const vote = (direction: string): Vote => ({ name: 'SuperTrend', direction, strength: 60, description: 'x' });
    const others = (signals: Vote[]) => signals.filter((v) => v.name !== 'SuperTrend');

    expect(withVotes((sg) => [...others(sg), vote('bullish')])).toEqual({ ...plain, supertrendDir: 1 });
    expect(withVotes((sg) => [...others(sg), vote('bearish')])).toEqual({ ...plain, supertrendDir: -1 });
    expect(withVotes((sg) => others(sg))).toEqual({ ...plain, supertrendDir: null });
    expect(withVotes((sg) => [...others(sg), vote('bullish'), vote('bullish')])).toEqual({ ...plain, supertrendDir: null });
    expect(withVotes((sg) => [...others(sg), vote('neutral')])).toEqual({ ...plain, supertrendDir: null });
    expect(withVotes((sg) => [...others(sg), vote('up')])).toEqual({ ...plain, supertrendDir: null });
    // The vote is found by its name whatever its place among the signals.
    expect(withVotes((sg) => [vote('bearish'), ...others(sg)])).toEqual({ ...plain, supertrendDir: -1 });

    // Odd answers of a scorer: no reading of what cannot be read, never a throw.
    const odd = (components: unknown[]) =>
      readingRowAt(series, barT, 'XRPUSDT', {
        scoreBar: () => ({ score: 1, components }) as unknown as CompositeSignal,
      });
    const throwing = {
      get category(): string {
        throw new Error('unreadable');
      },
      score: 1,
    };
    const row = odd([null, undefined, 7, 'trend', throwing, { category: 'momentum', score: 4 }]);
    expect(row).toEqual({ ok: true, barT, components: [{ category: 'momentum', score: 4 }], supertrendDir: null, candles: 500 });
    expect(kindReadingOf('trend', row)).toMatchObject({ ok: false, reason: 'not_finite' });
    expect(kindReadingOf('momentum', row)).toEqual({ ok: true, barT, value: 4, candles: 500 });
    expect(odd([{ category: 'trend', score: 9, signals: 'none' }])).toMatchObject({ ok: true, supertrendDir: null });
    expect(trendReadingAt(series, barT, 'XRPUSDT', { scoreBar: () => ({ score: 1, components: [null, { category: 'trend', score: 9 }] }) as unknown as CompositeSignal })).toEqual({
      ok: true,
      barT,
      value: 9,
      candles: 500,
    });
  });

  it('18. The stored direction is SuperTrend with period 10 and multiplier 3 of the scored 500 bars, on the seed side and on the engine side, over 800 windows that hold flips and that a period of 14 or a multiplier of 2 would get wrong.', async () => {
    let windows = 0;
    let flips = 0;
    let period14Differs = 0;
    let multiplier2Differs = 0;
    /** A sideways walk with short wicks, so the SuperTrend turns often. */
    const choppy = (count: number, seed: number, endBarT: number): OHLCV[] => {
      const rand = mulberry32(seed);
      const out: OHLCV[] = [];
      let price = 100;
      for (let i = 0; i < count; i++) {
        const open = price;
        const close = Math.max(20, open + (rand() - 0.5) * 6);
        const volume = 1000 + rand() * 500;
        out.push({
          timestamp: endBarT - (count - 1 - i) * BAR_MS,
          open,
          high: Math.max(open, close) + rand() * 0.4,
          low: Math.min(open, close) - rand() * 0.4,
          close,
          volume,
          takerBuyVolume: volume * (0.4 + rand() * 0.2),
        });
        price = close;
      }
      return out;
    };
    for (const seed of [2026, 1118, 31, 4242]) {
      const series = choppy(700, seed, BASE_BART + 699 * BAR_MS);
      const from = series[500].timestamp;
      const to = series[699].timestamp;
      const rows = readingRowSeries(series, from, to, 'XRPUSDT');
      expect(rows).toHaveLength(200);
      let previous: number | null = null;
      for (const row of rows) {
        expect(row.ok).toBe(true);
        if (!row.ok) continue;
        const window = series.filter((b) => b.timestamp <= row.barT).slice(-500);
        expect(window).toHaveLength(500);
        const expected = computeSuperTrend(window, 10, 3).current.direction === 'up' ? 1 : -1;
        expect(row.supertrendDir).toBe(expected);
        if ((computeSuperTrend(window, 14, 3).current.direction === 'up' ? 1 : -1) !== expected) period14Differs++;
        if ((computeSuperTrend(window, 10, 2).current.direction === 'up' ? 1 : -1) !== expected) multiplier2Differs++;
        if (previous !== null && previous !== expected) flips++;
        previous = expected;
        windows++;

        // The engine's scoring of the same bar stores the same direction.
        const barT = row.barT;
        const [outcome] = await scorePerpBars(
          { symbols: ['XRPUSDT'], barT, now: barT + BAR_MS + 75_000, paceMs: 0 },
          {
            fetchOhlcv: async (_symbol, interval, limit) =>
              interval === '4h' ? series.filter((b) => b.timestamp <= barT + BAR_MS).slice(-limit) : [],
            storedFutures: async () => null,
            newsSentiment: async () => new Map(),
            fearAndGreed: async () => {
              throw new Error('Fear & Greed unavailable');
            },
            weights: async (style) => DEFAULT_TEMPLATE_WEIGHTS[style],
            sleep: async () => {},
          }
        );
        expect(outcome.status).toBe('scored');
        if (outcome.status === 'scored') {
          expect(outcome.supertrendDir).toBe(expected);
        }
      }
    }
    expect(windows).toBe(800);
    // The test has power: the direction turns inside the windows, and other parameters disagree on some of them.
    expect(flips).toBeGreaterThanOrEqual(20);
    expect(period14Differs).toBeGreaterThanOrEqual(5);
    expect(multiplier2Differs).toBeGreaterThanOrEqual(50);
  }, 120_000);
});
