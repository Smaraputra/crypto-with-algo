// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest, NextResponse } from 'next/server';
import type { OHLCV } from '@/types/market';

vi.mock('@/lib/auth', () => ({
  auth: vi.fn(),
}));

vi.mock('@/lib/redis', () => ({
  cachedFetch: vi.fn(),
}));

vi.mock('@/lib/binance', () => ({
  fetchKlines: vi.fn(),
}));

vi.mock('@/lib/binance-futures', () => ({
  fetchPerpKlinesOhlcv: vi.fn(),
}));

const { budget } = vi.hoisted(() => ({ budget: { left: Infinity } }));

vi.mock('@/lib/rate-limit', () => ({
  createRateLimiter: vi.fn((name: string) => ({
    name,
    limit: vi.fn(async () => ({ success: budget.left-- > 0, remaining: 0, reset: 0 })),
  })),
  rateLimit: vi.fn(() => null),
  rateLimitUser: vi.fn(async () => null),
}));

import { GET } from './route';
import { auth } from '@/lib/auth';
import { fetchKlines } from '@/lib/binance';
import { fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import { rateLimitUser } from '@/lib/rate-limit';
import { cachedFetch } from '@/lib/redis';

const mockKlines: OHLCV[] = [
  { timestamp: 1700000000000, open: 50000, high: 51000, low: 49000, close: 50500, volume: 100 },
  { timestamp: 1700003600000, open: 50500, high: 52000, low: 50000, close: 51500, volume: 120 },
];

function makeRequest(params: Record<string, string>): NextRequest {
  const url = new URL('http://localhost/api/prices/history');
  for (const [key, value] of Object.entries(params)) {
    url.searchParams.set(key, value);
  }
  return new NextRequest(url);
}

const mockSession = { user: { id: 'user-1' } };

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(auth).mockResolvedValue(mockSession as never);
  budget.left = Infinity;
});

describe('GET /api/prices/history', () => {
  it('returns 401 when unauthenticated', async () => {
    vi.mocked(auth).mockResolvedValue(null as never);
    const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h' }));
    expect(res.status).toBe(401);
  });

  it('returns OHLCV data for valid params', async () => {
    vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

    const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h' }));
    expect(res.status).toBe(200);

    const data = await res.json();
    expect(data).toEqual(mockKlines);
  });

  it('includes Cache-Control header matching interval TTL', async () => {
    vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

    const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h' }));
    // 1h TTL is 120, stale-while-revalidate is 240
    expect(res.headers.get('Cache-Control')).toBe(
      'public, s-maxage=120, stale-while-revalidate=240'
    );
  });

  it('uses short Cache-Control for 1m interval', async () => {
    vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

    const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1m' }));
    expect(res.headers.get('Cache-Control')).toBe(
      'public, s-maxage=10, stale-while-revalidate=20'
    );
  });

  it('returns 400 for missing symbol', async () => {
    const res = await GET(makeRequest({ interval: '1h' }));
    expect(res.status).toBe(400);

    const data = await res.json();
    expect(data.error).toBeDefined();
  });

  it('returns 400 for missing interval', async () => {
    const res = await GET(makeRequest({ symbol: 'BTCUSDT' }));
    expect(res.status).toBe(400);

    const data = await res.json();
    expect(data.error).toBeDefined();
  });

  it('returns 400 for invalid interval', async () => {
    const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '7m' }));
    expect(res.status).toBe(400);

    const data = await res.json();
    expect(data.error).toBeDefined();
  });

  it('returns 400 for limit below minimum', async () => {
    const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h', limit: '0' }));
    expect(res.status).toBe(400);

    const data = await res.json();
    expect(data.error).toBeDefined();
  });

  it('returns 400 for limit above maximum', async () => {
    const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h', limit: '1001' }));
    expect(res.status).toBe(400);

    const data = await res.json();
    expect(data.error).toBeDefined();
  });

  it('uses default limit of 500 when omitted', async () => {
    vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

    await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h' }));

    expect(cachedFetch).toHaveBeenCalledWith(
      'prices:klines:BTCUSDT:1h:500',
      expect.any(Function),
      120
    );
  });

  it('uses TTL of 10s for 1m interval', async () => {
    vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

    await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1m' }));

    expect(cachedFetch).toHaveBeenCalledWith(
      'prices:klines:BTCUSDT:1m:500',
      expect.any(Function),
      10
    );
  });

  it('uses TTL of 600s for 1d interval', async () => {
    vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

    await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1d' }));

    expect(cachedFetch).toHaveBeenCalledWith(
      'prices:klines:BTCUSDT:1d:500',
      expect.any(Function),
      600
    );
  });

  it('includes custom limit in cache key', async () => {
    vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

    await GET(makeRequest({ symbol: 'ETHUSDT', interval: '4h', limit: '100' }));

    expect(cachedFetch).toHaveBeenCalledWith(
      'prices:klines:ETHUSDT:4h:100',
      expect.any(Function),
      300
    );
  });

  it('returns 500 when upstream fails', async () => {
    vi.mocked(cachedFetch).mockRejectedValue(new Error('Binance down'));

    const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h' }));
    expect(res.status).toBe(500);

    const data = await res.json();
    expect(data.error).toBe('Failed to fetch price history');
  });

  describe('new intervals', () => {
    it.each([
      ['3m', 15],
      ['30m', 60],
      ['2h', 180],
      ['6h', 300],
      ['12h', 600],
      ['1w', 1800],
      ['1M', 3600],
    ])('accepts %s interval with TTL %d', async (interval, expectedTtl) => {
      vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

      const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval }));
      expect(res.status).toBe(200);

      expect(cachedFetch).toHaveBeenCalledWith(
        `prices:klines:BTCUSDT:${interval}:500`,
        expect.any(Function),
        expectedTtl
      );
    });
  });

  describe('time range parameters', () => {
    it('passes startTime and endTime to fetchKlines', async () => {
      vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

      await GET(makeRequest({
        symbol: 'BTCUSDT',
        interval: '1h',
        startTime: '1700000000000',
        endTime: '1700100000000',
      }));

      // Cache key includes time range
      expect(cachedFetch).toHaveBeenCalledWith(
        'prices:klines:BTCUSDT:1h:500:1700000000000:1700100000000',
        expect.any(Function),
        120
      );
    });

    it('passes only startTime when endTime is omitted', async () => {
      vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

      await GET(makeRequest({
        symbol: 'BTCUSDT',
        interval: '1h',
        startTime: '1700000000000',
      }));

      expect(cachedFetch).toHaveBeenCalledWith(
        'prices:klines:BTCUSDT:1h:500:1700000000000:',
        expect.any(Function),
        120
      );
    });

    it('returns 400 for non-numeric startTime', async () => {
      const res = await GET(makeRequest({
        symbol: 'BTCUSDT',
        interval: '1h',
        startTime: 'abc',
      }));
      expect(res.status).toBe(400);
    });

    it('returns 400 for negative startTime', async () => {
      const res = await GET(makeRequest({
        symbol: 'BTCUSDT',
        interval: '1h',
        startTime: '-1',
      }));
      expect(res.status).toBe(400);
    });
  });

  describe('cache key namespace isolation', () => {
    it('uses prices:klines: namespace to avoid scheduler collision', async () => {
      vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

      await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h', limit: '500' }));

      const calls = vi.mocked(cachedFetch).mock.calls;
      expect(calls).toHaveLength(1);
      const [cacheKey] = calls[0];
      expect(cacheKey).toMatch(/^prices:klines:/);
      expect(cacheKey).not.toMatch(/^klines:/);
    });
  });

  describe('market parameter', () => {
    it('calls fetchPerpKlinesOhlcv with symbol, interval, limit, startTime, and endTime and never calls fetchKlines when market=perp', async () => {
      vi.mocked(cachedFetch).mockImplementation(async (_key, fetcher) => {
        return (fetcher as () => Promise<unknown>)();
      });
      vi.mocked(fetchPerpKlinesOhlcv).mockResolvedValue(mockKlines);

      const res = await GET(
        makeRequest({
          symbol: 'BTCUSDT',
          interval: '1h',
          market: 'perp',
          limit: '200',
          startTime: '1700000000000',
          endTime: '1700100000000',
        })
      );

      expect(res.status).toBe(200);
      expect(fetchPerpKlinesOhlcv).toHaveBeenCalledWith(
        'BTCUSDT',
        '1h',
        200,
        1700000000000,
        1700100000000
      );
      expect(fetchKlines).not.toHaveBeenCalled();
    });

    it('uses prices:perp-klines: cache key prefix for perp market', async () => {
      vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

      await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h', market: 'perp' }));

      const calls = vi.mocked(cachedFetch).mock.calls;
      expect(calls).toHaveLength(1);
      const [cacheKey] = calls[0];
      expect(cacheKey).toMatch(/^prices:perp-klines:/);
      expect(cacheKey).toBe('prices:perp-klines:BTCUSDT:1h:500');
    });

    it('includes time range in prices:perp-klines: cache key', async () => {
      vi.mocked(cachedFetch).mockResolvedValue(mockKlines);

      await GET(
        makeRequest({
          symbol: 'BTCUSDT',
          interval: '1h',
          market: 'perp',
          startTime: '1700000000000',
          endTime: '1700100000000',
        })
      );

      expect(cachedFetch).toHaveBeenCalledWith(
        'prices:perp-klines:BTCUSDT:1h:500:1700000000000:1700100000000',
        expect.any(Function),
        120
      );
    });

    it('keeps calling fetchKlines with old cache key when market is omitted', async () => {
      vi.mocked(cachedFetch).mockImplementation(async (_key, fetcher) => {
        return (fetcher as () => Promise<unknown>)();
      });
      vi.mocked(fetchKlines).mockResolvedValue(mockKlines);

      await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h' }));

      expect(cachedFetch).toHaveBeenCalledWith(
        'prices:klines:BTCUSDT:1h:500',
        expect.any(Function),
        120
      );
      expect(fetchKlines).toHaveBeenCalledWith('BTCUSDT', '1h', 500, undefined, undefined);
      expect(fetchPerpKlinesOhlcv).not.toHaveBeenCalled();
    });

    it('returns 400 for market=bogus', async () => {
      const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1h', market: 'bogus' }));
      expect(res.status).toBe(400);

      const data = await res.json();
      expect(data.error).toBeDefined();
    });
  });

  describe('limits on one account', () => {
    const missEveryTime = () =>
      vi.mocked(cachedFetch).mockImplementation((async (_key: string, fetcher: () => unknown) =>
        fetcher()) as never);

    it('counts by account, so changing the address does not help', async () => {
      vi.mocked(rateLimitUser).mockResolvedValueOnce(
        NextResponse.json({ error: 'Too many requests' }, { status: 429 })
      );
      const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1m' }));
      expect(res.status).toBe(429);
      expect(rateLimitUser).toHaveBeenCalledWith('user-1', expect.anything());
      expect(cachedFetch).not.toHaveBeenCalled();
    });

    it.each(['spot', 'perp'])('stops asking Binance for %s bars once the site budget is used up', async (market) => {
      missEveryTime();
      vi.mocked(fetchKlines).mockResolvedValue(mockKlines);
      vi.mocked(fetchPerpKlinesOhlcv).mockResolvedValue(mockKlines);
      budget.left = 2;

      const statuses: number[] = [];
      for (let i = 1; i <= 5; i++) {
        const res = await GET(
          makeRequest({ symbol: 'BTCUSDT', interval: '1m', limit: '1000', market, startTime: String(i) })
        );
        statuses.push(res.status);
      }
      expect(statuses).toEqual([200, 200, 503, 503, 503]);
      const calls =
        vi.mocked(fetchKlines).mock.calls.length + vi.mocked(fetchPerpKlinesOhlcv).mock.calls.length;
      expect(calls).toBe(2);
    });

    it('still answers the admin when the site budget is used up', async () => {
      missEveryTime();
      vi.mocked(fetchKlines).mockResolvedValue(mockKlines);
      vi.mocked(auth).mockResolvedValue({ user: { id: 'admin-1', isAdmin: true } } as never);
      budget.left = 0;
      const res = await GET(makeRequest({ symbol: 'BTCUSDT', interval: '1m', startTime: '77' }));
      expect(res.status).toBe(200);
    });

    it.each(['BTC:USDT', 'btcusdt', '../ping', 'A'.repeat(31)])(
      'returns 400 for the symbol %s without asking Binance',
      async (symbol) => {
        const res = await GET(makeRequest({ symbol, interval: '1h' }));
        expect(res.status).toBe(400);
        expect(cachedFetch).not.toHaveBeenCalled();
      }
    );

    it('accepts a dated futures contract', async () => {
      vi.mocked(cachedFetch).mockResolvedValue(mockKlines);
      const res = await GET(makeRequest({ symbol: 'BTCUSDT_270326', interval: '1h', market: 'perp' }));
      expect(res.status).toBe(200);
    });
  });
});
