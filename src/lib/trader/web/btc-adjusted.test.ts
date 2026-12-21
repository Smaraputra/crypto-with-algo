// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { BinanceHttpError } from '@/lib/binance-futures';
import type { TraderPositionRecord } from '@/lib/trader/types';
import { BTC_MIN_N, MAX_BTC_FETCH_PER_READ, btcAdjusted, type BtcMinuteCache } from './btc-adjusted';

const M = 60_000;

/** An in-memory stand-in for the Redis minute cache and pause flag. */
function memoryCache(): BtcMinuteCache & { opens: Map<number, number>; paused: boolean } {
  const opens = new Map<number, number>();
  return {
    opens,
    paused: false,
    async getOpen(minute) {
      return opens.get(minute) ?? null;
    },
    async setOpen(minute, open) {
      opens.set(minute, open);
    },
    async isPaused() {
      return this.paused;
    },
    async pause() {
      this.paused = true;
    },
  };
}

function pos(i: number, over: Partial<TraderPositionRecord> = {}): TraderPositionRecord {
  return {
    positionId: `p${i}`,
    book: 'control',
    symbol: 'ETHUSDT',
    side: 'short',
    entryPrice: 100,
    entryT: (1000 + i * 10) * M + 5_000,
    exitPrice: 90,
    exitT: (1000 + i * 10 + 5) * M + 7_000,
    exitReason: 'time stop',
    engineVersion: 7,
    status: 'closed',
    ...over,
  } as TraderPositionRecord;
}

const noSleep = async () => {};

describe('btcAdjusted', () => {
  let fetchOpen: ReturnType<typeof vi.fn<(minute: number) => Promise<number | null>>>;
  let cache: ReturnType<typeof memoryCache>;

  beforeEach(() => {
    cache = memoryCache();
    // BTC opens: 200 at every entry minute, 190 at every exit minute, so BTC fell 5%.
    fetchOpen = vi.fn<(minute: number) => Promise<number | null>>(async (minute: number) => (((minute / M) % 10) === 0 ? 200 : 190));
  });

  it('1. a short that fell 10% while BTC fell 5% is +10% traded and +5% adjusted, priced at the open of the minute holding the time', async () => {
    const out = await btcAdjusted([pos(0)], { cache, fetchOpen, sleep: noSleep });
    const row = out.books[0].rows[0];
    expect(fetchOpen).toHaveBeenCalledWith(1000 * M);
    expect(fetchOpen).toHaveBeenCalledWith(1005 * M);
    expect(row).toMatchObject({ coin: 'ETH', side: 'short', tradePct: 10, coinPct: -10, btcPct: -5, adjustedPct: 5, isBtc: false });
    expect(out.books[0]).toMatchObject({ book: 'control', closed: 1, counted: 1, above: 1, short: 1, long: 0 });
  });

  it('2. p1a and manual are never read, even when passed in', async () => {
    const out = await btcAdjusted([pos(0, { book: 'p1a' }), pos(1, { book: 'manual' }), pos(2, { book: 't80' })], { cache, fetchOpen, sleep: noSleep });
    expect(out.books.map((b) => b.book)).toEqual(['t80']);
  });

  it('3. a BTC trade is listed and marked but never counted', async () => {
    const out = await btcAdjusted([pos(0, { symbol: 'BTCUSDT' }), pos(1)], { cache, fetchOpen, sleep: noSleep });
    expect(out.books[0]).toMatchObject({ closed: 2, onBtcItself: 1, counted: 1 });
    expect(out.books[0].rows.find((r) => r.isBtc)).toBeDefined();
  });

  it('4. means are withheld below BTC_MIN_N counted trades and given from it', async () => {
    expect(BTC_MIN_N).toBe(100);
    const few = await btcAdjusted([pos(0), pos(1)], { cache, fetchOpen, sleep: noSleep });
    expect(few.books[0]).toMatchObject({ meanTradePct: null, meanAdjustedPct: null, meanWithheld: 'fewer than 100 counted closed trades' });

    // Pre-fill the cache so 100 trades need no fetch.
    for (let i = 0; i < 100; i++) {
      cache.opens.set((1000 + i * 10) * M, 200);
      cache.opens.set((1000 + i * 10 + 5) * M, 190);
    }
    const many = await btcAdjusted(Array.from({ length: 100 }, (_, i) => pos(i)), { cache, fetchOpen, sleep: noSleep });
    expect(many.books[0]).toMatchObject({ counted: 100, meanTradePct: 10, meanAdjustedPct: 5, meanWithheld: null });
  });

  it('5. a cached minute is never fetched again', async () => {
    cache.opens.set(1000 * M, 200);
    cache.opens.set(1005 * M, 190);
    await btcAdjusted([pos(0)], { cache, fetchOpen, sleep: noSleep });
    expect(fetchOpen).not.toHaveBeenCalled();
  });

  it('6. at most MAX_BTC_FETCH_PER_READ minutes are fetched per read; the rest count as not found', async () => {
    const trades = Array.from({ length: 30 }, (_, i) => pos(i)); // 60 distinct minutes
    const out = await btcAdjusted(trades, { cache, fetchOpen, sleep: noSleep });
    expect(fetchOpen).toHaveBeenCalledTimes(MAX_BTC_FETCH_PER_READ);
    expect(out.minutesAsked).toBe(60);
    expect(out.minutesFound).toBe(MAX_BTC_FETCH_PER_READ);
    expect(out.books[0].withoutBtcPrice).toBe(30 - MAX_BTC_FETCH_PER_READ / 2);
  });

  it.each([418, 429])('7. a %i stops every further fetch and sets the pause; a paused read fetches nothing', async (status) => {
    fetchOpen.mockImplementationOnce(async () => {
      throw new BinanceHttpError('/fapi/v1/klines', status);
    });
    const out = await btcAdjusted([pos(0), pos(1)], { cache, fetchOpen, sleep: noSleep });
    expect(fetchOpen).toHaveBeenCalledTimes(1);
    expect(cache.paused).toBe(true);
    expect(out.minutesFound).toBe(0);

    fetchOpen.mockClear();
    await btcAdjusted([pos(0)], { cache, fetchOpen, sleep: noSleep });
    expect(fetchOpen).not.toHaveBeenCalled();
  });

  it('8. another fetch error leaves that minute missing and goes on', async () => {
    fetchOpen.mockImplementationOnce(async () => {
      throw new Error('timeout');
    });
    const out = await btcAdjusted([pos(0)], { cache, fetchOpen, sleep: noSleep });
    expect(fetchOpen).toHaveBeenCalledTimes(2);
    expect(cache.paused).toBe(false);
    expect(out.books[0].withoutBtcPrice).toBe(1);
  });

  it('9. an open position or a bad price is not counted', async () => {
    const out = await btcAdjusted([pos(0, { exitPrice: null, exitT: null, status: 'open' }), pos(1, { entryPrice: 0 })], { cache, fetchOpen, sleep: noSleep });
    expect(out.books[0]?.counted ?? 0).toBe(0);
  });

  it('10. the cache is read for all minutes at once', async () => {
    const trades = Array.from({ length: 20 }, (_, i) => pos(i));
    for (let i = 0; i < 20; i++) {
      cache.opens.set((1000 + i * 10) * M, 200);
      cache.opens.set((1000 + i * 10 + 5) * M, 190);
    }
    let inFlight = 0;
    let maxInFlight = 0;
    const baseGetOpen = cache.getOpen.bind(cache);
    const slowCache: BtcMinuteCache = {
      ...cache,
      async getOpen(minute) {
        inFlight += 1;
        maxInFlight = Math.max(maxInFlight, inFlight);
        try {
          await new Promise<void>((r) => setTimeout(r, 1));
          return await baseGetOpen(minute);
        } finally {
          inFlight -= 1;
        }
      },
    };
    const out = await btcAdjusted(trades, { cache: slowCache, fetchOpen, sleep: noSleep });
    expect(maxInFlight).toBeGreaterThan(1);
    expect(fetchOpen).not.toHaveBeenCalled();
    expect(out.minutesFound).toBe(out.minutesAsked);
  });

  it('11. misses are still fetched in ascending minute order, 40 at most per read', async () => {
    const trades = Array.from({ length: 30 }, (_, i) => pos(i)); // 60 distinct minutes
    const recorded: number[] = [];
    const recordingFetch = vi.fn(async (minute: number) => {
      recorded.push(minute);
      return (((minute / M) % 10) === 0 ? 200 : 190);
    });
    await btcAdjusted(trades, { cache, fetchOpen: recordingFetch, sleep: noSleep });
    expect(recordingFetch).toHaveBeenCalledTimes(MAX_BTC_FETCH_PER_READ);
    const expectedMinutes = Array.from({ length: 30 }, (_, i) => [(1000 + i * 10) * M, (1000 + i * 10 + 5) * M])
      .flat()
      .sort((a, b) => a - b)
      .slice(0, MAX_BTC_FETCH_PER_READ);
    expect(recorded).toEqual(expectedMinutes);
    for (let i = 1; i < recorded.length; i++) {
      expect(recorded[i]).toBeGreaterThan(recorded[i - 1]);
    }
  });

  it('12. a minute cached by another read during the fetches is found', async () => {
    const trades = Array.from({ length: 21 }, (_, i) => pos(i)); // 42 distinct minutes
    const largestEntryMinute = (1000 + 20 * 10) * M;
    const largestExitMinute = (1000 + 20 * 10 + 5) * M;
    let calls = 0;
    const racingFetch = vi.fn(async (minute: number) => {
      calls += 1;
      if (calls === 1) {
        await cache.setOpen(largestEntryMinute, 200);
        await cache.setOpen(largestExitMinute, 190);
      }
      return (((minute / M) % 10) === 0 ? 200 : 190);
    });

    const out = await btcAdjusted(trades, { cache, fetchOpen: racingFetch, sleep: noSleep });
    expect(racingFetch).toHaveBeenCalledTimes(MAX_BTC_FETCH_PER_READ);
    expect(out.minutesFound).toBe(42);
  });

  it('14. a minute cached by another read is not fetched again', async () => {
    const trades = Array.from({ length: 21 }, (_, i) => pos(i)); // 42 distinct minutes
    const allMinutes = trades.flatMap((_, i) => [(1000 + i * 10) * M, (1000 + i * 10 + 5) * M]).sort((a, b) => a - b);
    const secondMinute = allMinutes[1];
    let calls = 0;
    const racingFetch = vi.fn(async (minute: number) => {
      calls += 1;
      if (calls === 1) await cache.setOpen(secondMinute, 190);
      return (((minute / M) % 10) === 0 ? 200 : 190);
    });

    const out = await btcAdjusted(trades, { cache, fetchOpen: racingFetch, sleep: noSleep });
    expect(racingFetch).not.toHaveBeenCalledWith(secondMinute);
    expect(racingFetch).toHaveBeenCalledTimes(MAX_BTC_FETCH_PER_READ);
    expect(out.minutesFound).toBe(41);
  });

  it('15. misses are fetched in ascending minute order whatever order the positions come in', async () => {
    // Reversed input, and position 0 exits after positions 1 to 4 have entered.
    const trades = Array.from({ length: 30 }, (_, i) => (i === 0 ? pos(i, { exitT: (1000 + 27) * M + 7_000 }) : pos(i))).reverse();
    const allMinutes = [...new Set(trades.flatMap((t) => [Math.floor(t.entryT / M) * M, Math.floor((t.exitT as number) / M) * M]))].sort((a, b) => a - b);
    const recorded: number[] = [];
    const recordingFetch = vi.fn(async (minute: number) => {
      recorded.push(minute);
      return 200;
    });
    await btcAdjusted(trades, { cache, fetchOpen: recordingFetch, sleep: noSleep });
    expect(recorded).toHaveLength(MAX_BTC_FETCH_PER_READ);
    for (let i = 1; i < recorded.length; i++) {
      expect(recorded[i]).toBeGreaterThan(recorded[i - 1]);
    }
    expect(recorded).toEqual(allMinutes.slice(0, MAX_BTC_FETCH_PER_READ));
  });

  it('16. the gap between fetches is kept', async () => {
    const sleeps: number[] = [];
    const recordingSleep = vi.fn(async (ms: number) => {
      sleeps.push(ms);
    });
    await btcAdjusted(Array.from({ length: 5 }, (_, i) => pos(i)), { cache, fetchOpen, sleep: recordingSleep }); // 10 distinct minutes
    expect(fetchOpen).toHaveBeenCalledTimes(10);
    expect(recordingSleep).toHaveBeenCalledTimes(9);
    expect(sleeps).toEqual(Array.from({ length: 9 }, () => 120));
  });

  it('13. cache reads are issued in chunks', async () => {
    const trades = Array.from({ length: 150 }, (_, i) => pos(i)); // 300 distinct minutes
    for (let i = 0; i < 150; i++) {
      cache.opens.set((1000 + i * 10) * M, 200);
      cache.opens.set((1000 + i * 10 + 5) * M, 190);
    }
    let inFlight = 0;
    let maxInFlight = 0;
    const baseGetOpen = cache.getOpen.bind(cache);
    const slowCache: BtcMinuteCache = {
      ...cache,
      async getOpen(minute) {
        inFlight += 1;
        maxInFlight = Math.max(maxInFlight, inFlight);
        try {
          await new Promise<void>((r) => setTimeout(r, 1));
          return await baseGetOpen(minute);
        } finally {
          inFlight -= 1;
        }
      },
    };
    const out = await btcAdjusted(trades, { cache: slowCache, fetchOpen, sleep: noSleep });
    expect(maxInFlight).toBeGreaterThan(1);
    expect(maxInFlight).toBeLessThanOrEqual(100);
    expect(fetchOpen).not.toHaveBeenCalled();
    expect(out.minutesFound).toBe(out.minutesAsked);
  });
});
