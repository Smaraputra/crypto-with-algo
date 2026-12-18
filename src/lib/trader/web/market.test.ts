// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';

const fetchPerpKlinesOhlcv = vi.hoisted(() => vi.fn());
const fetchPremiumIndex = vi.hoisted(() => vi.fn());

vi.mock('@/lib/binance-futures', async () => {
  const actual = await vi.importActual<typeof import('@/lib/binance-futures')>('@/lib/binance-futures');
  return { BinanceHttpError: actual.BinanceHttpError, fetchPerpKlinesOhlcv, fetchPremiumIndex };
});

// No Redis: cachedFetch calls the fetcher straight through, as in production without REDIS_URL.
vi.mock('@/lib/redis', () => ({
  redis: null,
  cachedFetch: async <T,>(_key: string, fetcher: () => Promise<T>) => fetcher(),
}));

import { BinanceHttpError } from '@/lib/binance-futures';
import { getMarketContext } from './market-context';
import { getMarks } from './marks';

const H = 3_600_000;

function bars(closes: number[], startMs: number) {
  return closes.map((close, i) => ({ timestamp: startMs + i * H, open: close, high: close, low: close, close, volume: 1 }));
}

beforeEach(() => {
  fetchPerpKlinesOhlcv.mockReset();
  fetchPremiumIndex.mockReset();
});

describe('getMarketContext', () => {
  it('1. 24h and 7d changes use closed 1h bars only (the forming bar is left out)', async () => {
    const now = 200 * H + 10 * 60_000; // 10 minutes into bar 200
    // 170 bars ending with the forming bar 200: closes 100 everywhere, bar 199 (newest closed) 90, bar 175 (24h before) 120, bar 31 (168h before) 150.
    const closes = Array.from({ length: 170 }, () => 100);
    const start = 31 * H;
    closes[0] = 150; // bar 31
    closes[175 - 31] = 120; // bar 175
    closes[199 - 31] = 90; // bar 199
    closes[200 - 31] = 1; // forming bar 200, must be ignored
    fetchPerpKlinesOhlcv.mockResolvedValue(bars(closes, start));

    const ctx = await getMarketContext(now);

    expect(fetchPerpKlinesOhlcv).toHaveBeenCalledWith('BTCUSDT', '1h', 170);
    expect(ctx).toEqual({ btc24hPct: (90 / 120 - 1) * 100, btc7dPct: (90 / 150 - 1) * 100, asOfMs: 200 * H });
  });

  it('2. too few closed bars or a failed fetch gives null, never a zero', async () => {
    fetchPerpKlinesOhlcv.mockResolvedValue(bars([100, 101], 0));
    expect(await getMarketContext(2 * H + 1)).toBeNull();
    fetchPerpKlinesOhlcv.mockRejectedValue(new BinanceHttpError('/fapi/v1/klines', 429));
    expect(await getMarketContext(2 * H + 1)).toBeNull();
  });
});

describe('getMarks', () => {
  it('3. one mark per coin, a failed coin is null and does not stop the others', async () => {
    fetchPremiumIndex.mockImplementation(async (symbol: string) => {
      if (symbol === 'XRPUSDT') throw new Error('boom');
      return { markPrice: symbol === 'BTCUSDT' ? 58000 : 1650, lastFundingRate: 0, nextFundingTime: 0 };
    });
    expect(await getMarks(['BTCUSDT', 'ETHUSDT', 'XRPUSDT', 'BTCUSDT'])).toEqual({ BTCUSDT: 58000, ETHUSDT: 1650, XRPUSDT: null });
    expect(fetchPremiumIndex).toHaveBeenCalledTimes(3);
  });

  it('4. a mark that is not a positive number is null', async () => {
    fetchPremiumIndex.mockResolvedValue({ markPrice: 0, lastFundingRate: 0, nextFundingTime: 0 });
    expect(await getMarks(['ETHUSDT'])).toEqual({ ETHUSDT: null });
  });
});
