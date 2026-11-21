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
});
