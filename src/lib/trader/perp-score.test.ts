import { describe, expect, it } from 'vitest';
import {
  PERP_SCORE_INTERVAL,
  PERP_SCORE_STYLE,
  type PerpScoreDeps,
  scorePerpBars,
} from './perp-score';
import { scoreBar } from '@/lib/signals/score-bar';
import { computeSuperTrend } from '@/lib/indicators/supertrend';
import { htfContextFromClosed } from '@/lib/signals/scoring-inputs';
import { getStyleConfig } from '@/lib/indicators/style-configs';
import { intervalToMs } from '@/lib/intervals';
import type { OHLCV } from '@/types/market';
import type { FuturesData } from '@/types/futures';
import type { SentimentData, SignalWeights } from '@/types/signal';
import type { LeanSnapshot } from '@/lib/backtest/snapshot-series';

const BAR_MS = intervalToMs(PERP_SCORE_INTERVAL); // 4h = 14_400_000
const BASE_BART = Date.UTC(2026, 0, 1, 20, 0, 0); // Aligns to 4h grid: 2026-01-01 20:00:00 UTC
const BASE_LTF_CLOSE = BASE_BART + BAR_MS; // 2026-01-02 00:00:00 UTC

function makeDeterministicCandles(opts: {
  count: number;
  interval: string;
  endOpenTime: number;
  startPrice?: number;
  seed?: number;
}): OHLCV[] {
  const { count, interval, endOpenTime, startPrice = 100, seed = 42 } = opts;
  const step = intervalToMs(interval);
  const candles: OHLCV[] = [];
  let price = startPrice;

  for (let i = 0; i < count; i++) {
    const timestamp = endOpenTime - (count - 1 - i) * step;
    const drift = Math.sin((i + seed) * 0.1) * 2;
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

function createMockDeps(overrides: Partial<PerpScoreDeps> = {}): {
  deps: PerpScoreDeps;
  calls: {
    fetchOhlcv: Array<{ symbol: string; interval: string; limit: number }>;
    storedFutures: Array<{ symbol: string; interval: string; candle: OHLCV; now: number; rowsCache: Map<string, Promise<LeanSnapshot[]>> }>;
    newsSentiment: Array<{ symbols: string[]; ltfClose: number }>;
    fearAndGreed: number;
    weights: Array<string>;
    sleep: Array<number>;
  };
} {
  const calls = {
    fetchOhlcv: [] as Array<{ symbol: string; interval: string; limit: number }>,
    storedFutures: [] as Array<{ symbol: string; interval: string; candle: OHLCV; now: number; rowsCache: Map<string, Promise<LeanSnapshot[]>> }>,
    newsSentiment: [] as Array<{ symbols: string[]; ltfClose: number }>,
    fearAndGreed: 0,
    weights: [] as Array<string>,
    sleep: [] as Array<number>,
  };

  const deps: PerpScoreDeps = {
    fetchOhlcv: async (symbol, interval, limit) => {
      calls.fetchOhlcv.push({ symbol, interval, limit });
      return makeDeterministicCandles({
        count: limit,
        interval,
        endOpenTime: interval === '4h' ? BASE_BART : BASE_LTF_CLOSE - intervalToMs('1d'),
      });
    },
    storedFutures: async (symbol, interval, candle, now, rowsCache) => {
      calls.storedFutures.push({ symbol, interval, candle, now, rowsCache });
      return FIXTURE_FUTURES;
    },
    newsSentiment: async (symbols, ltfClose) => {
      calls.newsSentiment.push({ symbols, ltfClose });
      return new Map([['BTCUSDT', { count: 8, avgSentiment: 0.42 }]]);
    },
    fearAndGreed: async () => {
      calls.fearAndGreed++;
      return FIXTURE_FEAR_GREED;
    },
    weights: async (style) => {
      calls.weights.push(style);
      return FIXTURE_WEIGHTS;
    },
    sleep: async (ms) => {
      calls.sleep.push(ms);
    },
    ...overrides,
  };

  return { deps, calls };
}

describe('scorePerpBars unit tests', () => {
  it('1. Parity by construction with 500 closed 4h bars and 500 closed 1d bars', async () => {
    const candles4h = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART,
      seed: 101,
    });
    const candles1d = makeDeterministicCandles({
      count: 500,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE - intervalToMs('1d'),
      seed: 202,
    });

    const newsEntry = { count: 8, avgSentiment: 0.42 };
    const newsMap = new Map([['BTCUSDT', newsEntry]]);

    const { deps } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => {
        if (interval === '4h') return candles4h;
        if (interval === '1d') return candles1d;
        return [];
      },
      newsSentiment: async () => newsMap,
    });

    const now = BASE_LTF_CLOSE + 60_000;
    const outcomes = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(outcomes).toHaveLength(1);
    const outcome = outcomes[0];
    expect(outcome.status).toBe('scored');

    if (outcome.status === 'scored') {
      const profile = getStyleConfig(PERP_SCORE_STYLE);
      const expectedHtf = htfContextFromClosed(candles1d, '1d', profile.config);
      const expectedSignal = scoreBar({
        candles: candles4h,
        symbol: 'BTCUSDT',
        interval: '4h',
        style: PERP_SCORE_STYLE,
        futures: FIXTURE_FUTURES,
        sentiment: { ...FIXTURE_FEAR_GREED, news: newsEntry },
        weights: FIXTURE_WEIGHTS,
        htfContext: expectedHtf,
      });

      expect(outcome.symbol).toBe('BTCUSDT');
      expect(outcome.interval).toBe('4h');
      expect(outcome.barT).toBe(BASE_BART);
      expect(outcome.score).toBe(expectedSignal.score);
      expect(outcome.tier).toBe(expectedSignal.tier);
      expect(outcome.confidence).toBe(expectedSignal.confidence);
      expect(outcome.components).toEqual(
        expectedSignal.components.map((c) => ({
          category: c.category,
          score: c.score,
          weight: c.weight,
        }))
      );
      expect(outcome.inputs).toEqual({
        candles: 500,
        htfCandles: 500,
        hasFutures: true,
        hasSentiment: true,
        hasHtf: true,
      });
      // The direction is the SuperTrend vote the trend category was scored with.
      const vote = expectedSignal.components
        .find((c) => c.category === 'trend')!
        .signals.find((sg) => sg.name === 'SuperTrend')!;
      expect(['bullish', 'bearish']).toContain(vote.direction);
      expect(outcome.supertrendDir).toBe(vote.direction === 'bullish' ? 1 : -1);
    }
  });

  it('1b. supertrendDir is +1 for an up and -1 for a down SuperTrend of the scored 500 bars, over series that give both, and the forming bar does not move it', async () => {
    const seen = new Set<number>();
    for (const seed of [101, 7, 31, 58, 404, 9001]) {
      const candles4h = makeDeterministicCandles({ count: 500, interval: '4h', endOpenTime: BASE_BART, seed });
      const forming: OHLCV = {
        ...candles4h[candles4h.length - 1],
        timestamp: BASE_BART + intervalToMs('4h'),
        // A forming bar far away from the last close: it would flip any SuperTrend if it were read.
        high: candles4h[candles4h.length - 1].close * 3,
        low: candles4h[candles4h.length - 1].close / 3,
        close: seed % 2 === 0 ? candles4h[candles4h.length - 1].close * 3 : candles4h[candles4h.length - 1].close / 3,
      };
      const { deps } = createMockDeps({
        fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? [...candles4h, forming] : []),
      });
      const [outcome] = await scorePerpBars({ symbols: ['BTCUSDT'], barT: BASE_BART, now: BASE_LTF_CLOSE + 60_000 }, deps);
      expect(outcome.status).toBe('scored');
      if (outcome.status !== 'scored') continue;
      const expected = computeSuperTrend(candles4h, 10, 3).current.direction === 'up' ? 1 : -1;
      expect(outcome.supertrendDir).toBe(expected);
      seen.add(expected);
    }
    expect([...seen].sort()).toEqual([-1, 1]);
  });

  it('2. The forming bar is dropped when fetchOhlcv returns 501 bars ending at barT + barMs', async () => {
    const bars501 = makeDeterministicCandles({
      count: 501,
      interval: '4h',
      endOpenTime: BASE_BART + BAR_MS,
    });
    const candles1d = makeDeterministicCandles({
      count: 500,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE - intervalToMs('1d'),
    });

    const { deps } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => {
        if (interval === '4h') return bars501;
        return candles1d;
      },
    });

    const now = BASE_LTF_CLOSE + 60_000; // 60s after ltfClose
    const outcomes = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(outcomes).toHaveLength(1);
    expect(outcomes[0].status).toBe('scored');
    if (outcomes[0].status === 'scored') {
      expect(outcomes[0].barT).toBe(BASE_BART);
      expect(outcomes[0].inputs.candles).toBe(500);
      // The close is the signal bar's own (index 499), never the forming bar's (index 500).
      expect(bars501[499].timestamp).toBe(BASE_BART);
      expect(bars501[500].close).not.toBe(bars501[499].close);
      expect(outcomes[0].close).toBe(bars501[499].close);
    }
  });

  it('3. Late evaluation two bars after ltfClose: scored window still ends at barT', async () => {
    const now = BASE_LTF_CLOSE + 2 * BAR_MS;
    // 502 bars ending at barT + 2 * BAR_MS (so 500 bars end at barT)
    const bars502 = makeDeterministicCandles({
      count: 502,
      interval: '4h',
      endOpenTime: BASE_BART + 2 * BAR_MS,
    });
    const candles1d = makeDeterministicCandles({
      count: 500,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE - intervalToMs('1d'),
    });

    const { deps: depsSuccess } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? bars502 : candles1d),
    });

    const outcomesSuccess = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      depsSuccess
    );
    expect(outcomesSuccess).toHaveLength(1);
    expect(outcomesSuccess[0].status).toBe('scored');
    if (outcomesSuccess[0].status === 'scored') {
      expect(outcomesSuccess[0].barT).toBe(BASE_BART);
      expect(outcomesSuccess[0].inputs.candles).toBe(500);
    }

    // When not enough older bars were returned (e.g. only 402 bars total, 400 <= barT)
    const bars402 = makeDeterministicCandles({
      count: 402,
      interval: '4h',
      endOpenTime: BASE_BART + 2 * BAR_MS,
    });
    const { deps: depsInsufficient } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? bars402 : candles1d),
    });

    const outcomesInsufficient = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      depsInsufficient
    );
    expect(outcomesInsufficient).toHaveLength(1);
    expect(outcomesInsufficient[0].status).toBe('skipped');
    if (outcomesInsufficient[0].status === 'skipped') {
      expect(outcomesInsufficient[0].reason).toBe('insufficient_candles');
      expect(outcomesInsufficient[0].detail).toContain('400');
      expect(outcomesInsufficient[0].detail).toContain('500');
    }
  });

  it('4. now < ltfClose: every symbol is bar_not_closed and no deps are called', async () => {
    const { deps, calls } = createMockDeps();
    const now = BASE_LTF_CLOSE - 1_000;

    const outcomes = await scorePerpBars(
      { symbols: ['BTCUSDT', 'ETHUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(outcomes).toHaveLength(2);
    expect(outcomes[0]).toEqual({
      status: 'skipped',
      symbol: 'BTCUSDT',
      interval: '4h',
      barT: BASE_BART,
      reason: 'bar_not_closed',
      detail: expect.any(String),
    });
    expect(outcomes[1]).toEqual({
      status: 'skipped',
      symbol: 'ETHUSDT',
      interval: '4h',
      barT: BASE_BART,
      reason: 'bar_not_closed',
      detail: expect.any(String),
    });

    expect(calls.fetchOhlcv).toHaveLength(0);
    expect(calls.weights).toHaveLength(0);
    expect(calls.fearAndGreed).toBe(0);
    expect(calls.newsSentiment).toHaveLength(0);
    expect(calls.storedFutures).toHaveLength(0);
    expect(calls.sleep).toHaveLength(0);
  });

  it('5. The bar is absent (newest closed bar is barT - barMs): bar_missing', async () => {
    const barsOld = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART - BAR_MS,
    });
    const { deps } = createMockDeps({
      fetchOhlcv: async () => barsOld,
    });

    const now = BASE_LTF_CLOSE + 60_000;
    const outcomes = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(outcomes).toHaveLength(1);
    expect(outcomes[0].status).toBe('skipped');
    if (outcomes[0].status === 'skipped') {
      expect(outcomes[0].reason).toBe('bar_missing');
    }
  });

  it('6. 300 closed bars: insufficient_candles with counts in detail', async () => {
    const bars300 = makeDeterministicCandles({
      count: 300,
      interval: '4h',
      endOpenTime: BASE_BART,
    });
    const { deps } = createMockDeps({
      fetchOhlcv: async () => bars300,
    });

    const now = BASE_LTF_CLOSE + 60_000;
    const outcomes = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(outcomes).toHaveLength(1);
    expect(outcomes[0].status).toBe('skipped');
    if (outcomes[0].status === 'skipped') {
      expect(outcomes[0].reason).toBe('insufficient_candles');
      expect(outcomes[0].detail).toContain('300');
      expect(outcomes[0].detail).toContain('500');
    }
  });

  it('7. fetchOhlcv rejects for 4h of one symbol: fetch_error for that symbol, next is scored', async () => {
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

    const { deps } = createMockDeps({
      fetchOhlcv: async (symbol, interval) => {
        if (symbol === 'BTCUSDT' && interval === '4h') {
          throw new Error('Network timeout fetching BTC 4h');
        }
        return interval === '4h' ? candles4h : candles1d;
      },
    });

    const now = BASE_LTF_CLOSE + 60_000;
    const outcomes = await scorePerpBars(
      { symbols: ['BTCUSDT', 'ETHUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(outcomes).toHaveLength(2);
    expect(outcomes[0]).toEqual({
      status: 'skipped',
      symbol: 'BTCUSDT',
      interval: '4h',
      barT: BASE_BART,
      reason: 'fetch_error',
      detail: 'Network timeout fetching BTC 4h',
    });
    expect(outcomes[1].status).toBe('scored');
    expect(outcomes[1].symbol).toBe('ETHUSDT');
  });

  it('8. fetchOhlcv rejects for 1d call only: symbol is scored with hasHtf false and htfCandles 0', async () => {
    const candles4h = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART,
    });

    const { deps } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => {
        if (interval === '1d') {
          throw new Error('HTF 1d fetch error');
        }
        return candles4h;
      },
    });

    const now = BASE_LTF_CLOSE + 60_000;
    const outcomes = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(outcomes).toHaveLength(1);
    expect(outcomes[0].status).toBe('scored');
    if (outcomes[0].status === 'scored') {
      expect(outcomes[0].inputs.hasHtf).toBe(false);
      expect(outcomes[0].inputs.htfCandles).toBe(0);
      expect(outcomes[0].inputs.candles).toBe(500);
    }
  });

  it('9. Partial rejections: storedFutures, fearAndGreed, and newsSentiment', async () => {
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

    // storedFutures rejects: hasFutures is false
    const { deps: depsNoFutures } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? candles4h : candles1d),
      storedFutures: async () => {
        throw new Error('Snapshot DB unavailable');
      },
    });
    const outcomesNoFutures = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      depsNoFutures
    );
    expect(outcomesNoFutures[0].status).toBe('scored');
    if (outcomesNoFutures[0].status === 'scored') {
      expect(outcomesNoFutures[0].inputs.hasFutures).toBe(false);
    }

    // fearAndGreed rejects: hasSentiment is false
    const { deps: depsNoFearGreed } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? candles4h : candles1d),
      fearAndGreed: async () => {
        throw new Error('Fear and Greed API down');
      },
    });
    const outcomesNoFearGreed = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      depsNoFearGreed
    );
    expect(outcomesNoFearGreed[0].status).toBe('scored');
    if (outcomesNoFearGreed[0].status === 'scored') {
      expect(outcomesNoFearGreed[0].inputs.hasSentiment).toBe(false);
    }

    // newsSentiment rejects: scored with news: null
    const { deps: depsNoNews } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? candles4h : candles1d),
      newsSentiment: async () => {
        throw new Error('News sentiment aggregate failed');
      },
    });
    const outcomesNoNews = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      depsNoNews
    );
    expect(outcomesNoNews[0].status).toBe('scored');
    if (outcomesNoNews[0].status === 'scored') {
      expect(outcomesNoNews[0].inputs.hasSentiment).toBe(true);

      const profile = getStyleConfig(PERP_SCORE_STYLE);
      const expectedHtf = htfContextFromClosed(candles1d, '1d', profile.config);
      const expectedDirect = scoreBar({
        candles: candles4h,
        symbol: 'BTCUSDT',
        interval: '4h',
        style: PERP_SCORE_STYLE,
        futures: FIXTURE_FUTURES,
        sentiment: { ...FIXTURE_FEAR_GREED, news: null },
        weights: FIXTURE_WEIGHTS,
        htfContext: expectedHtf,
      });
      expect(outcomesNoNews[0].score).toBe(expectedDirect.score);
    }
  });

  it('10. HTF bars are filtered at ltfClose, not at now', async () => {
    // barT ends at midnight UTC (BASE_LTF_CLOSE = 2026-01-02 00:00:00 UTC)
    // 1d bar 0 closes at 2026-01-02 00:00:00 UTC (exact match with ltfClose)
    // 1d bar 1 closes at 2026-01-03 00:00:00 UTC (closes after ltfClose)
    const candles4h = makeDeterministicCandles({
      count: 500,
      interval: '4h',
      endOpenTime: BASE_BART,
    });
    // Build 501 1d bars ending at 2026-01-02 00:00:00 UTC (which closes at 2026-01-03)
    const candles1dWithFutureBar = makeDeterministicCandles({
      count: 501,
      interval: '1d',
      endOpenTime: BASE_LTF_CLOSE,
    });

    const { deps } = createMockDeps({
      fetchOhlcv: async (_symbol, interval) => (interval === '4h' ? candles4h : candles1dWithFutureBar),
    });

    // now is 36 hours after ltfClose, so the future 1d bar is closed relative to `now`,
    // but not relative to `ltfClose`
    const now = BASE_LTF_CLOSE + 36 * 3_600_000;
    const outcomes = await scorePerpBars(
      { symbols: ['BTCUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(outcomes[0].status).toBe('scored');
    if (outcomes[0].status === 'scored') {
      // The 501st bar closed after ltfClose, so dropOpenBars(..., '1d', ltfClose) dropped it,
      // leaving exactly the 500 bars that closed at or before ltfClose.
      expect(outcomes[0].inputs.htfCandles).toBe(500);
    }
  });

  it('11. Pacing: 3 symbols with paceMs: 250 call sleep(250) twice; paceMs: 0 never calls it', async () => {
    const now = BASE_LTF_CLOSE + 60_000;

    const { deps: depsPaced, calls: callsPaced } = createMockDeps();
    await scorePerpBars(
      { symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], barT: BASE_BART, now, paceMs: 250 },
      depsPaced
    );
    expect(callsPaced.sleep).toEqual([250, 250]);

    const { deps: depsNoPace, calls: callsNoPace } = createMockDeps();
    await scorePerpBars(
      { symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], barT: BASE_BART, now, paceMs: 0 },
      depsNoPace
    );
    expect(callsNoPace.sleep).toHaveLength(0);
  });

  it('12. storedFutures receives the same rowsCache Map and candle.timestamp === barT', async () => {
    const { deps, calls } = createMockDeps();
    const now = BASE_LTF_CLOSE + 60_000;

    await scorePerpBars(
      { symbols: ['BTCUSDT', 'ETHUSDT'], barT: BASE_BART, now },
      deps
    );

    expect(calls.storedFutures).toHaveLength(2);
    expect(calls.storedFutures[0].candle.timestamp).toBe(BASE_BART);
    expect(calls.storedFutures[1].candle.timestamp).toBe(BASE_BART);
    expect(calls.storedFutures[0].rowsCache).toBe(calls.storedFutures[1].rowsCache);
    expect(calls.storedFutures[0].rowsCache instanceof Map).toBe(true);
  });

  it('13. RangeError for NaN barT, barT off 4h grid, negative paceMs, and NaN now', async () => {
    const { deps } = createMockDeps();
    const now = BASE_LTF_CLOSE + 60_000;

    await expect(
      scorePerpBars({ symbols: ['BTCUSDT'], barT: NaN, now }, deps)
    ).rejects.toThrow(RangeError);

    await expect(
      scorePerpBars({ symbols: ['BTCUSDT'], barT: BASE_BART + 1000, now }, deps)
    ).rejects.toThrow(RangeError);

    await expect(
      scorePerpBars({ symbols: ['BTCUSDT'], barT: BASE_BART, now, paceMs: -50 }, deps)
    ).rejects.toThrow(RangeError);

    await expect(
      scorePerpBars({ symbols: ['BTCUSDT'], barT: BASE_BART, now: NaN }, deps)
    ).rejects.toThrow(RangeError);
  });
});
