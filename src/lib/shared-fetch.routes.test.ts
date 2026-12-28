// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';

// An empty cache: every caller that is not joined to another one reaches the fetch.
vi.mock('@/lib/redis', () => ({
  ioRedisClient: null,
  redis: null,
  cachedFetch: vi.fn((_key: string, fetcher: () => Promise<unknown>) => fetcher()),
}));
vi.mock('@/lib/auth', () => ({ auth: vi.fn(async () => ({ user: { id: 'user-1' } })) }));

import { GET as funding } from '@/app/api/futures/funding/route';
import { GET as longShort } from '@/app/api/futures/long-short/route';
import { GET as openInterest } from '@/app/api/futures/open-interest/route';
import { GET as history } from '@/app/api/prices/history/route';
import { GET as prices } from '@/app/api/prices/route';
import { GET as candles } from '@/app/api/public/candles/route';
import { GET as symbols } from '@/app/api/symbols/route';
import { getSpotPrices } from './spot-prices';

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (input: unknown) => ({
    ok: true,
    status: 200,
    json: async () => (String(input).includes('exchangeInfo') ? { symbols: [] } : []),
  }));
  vi.stubGlobal('fetch', fetchMock);
});

const get = (handler: (req: NextRequest) => Promise<Response>, query: string) => () =>
  handler(new NextRequest(`http://localhost/api/x?${query}`));

describe('20 visitors who ask for the same thing at once', () => {
  it.each<[string, number, () => Promise<unknown>]>([
    ['prices', 1, get(prices, '')],
    ['symbols', 1, get(symbols, '')],
    ['public candles', 1, get(candles, 'symbol=BTCUSDT&interval=1h')],
    ['spot history', 1, get(history, 'symbol=BTCUSDT&interval=1h')],
    ['perp history', 1, get(history, 'symbol=BTCUSDT&interval=1h&market=perp')],
    ['funding', 1, get(funding, 'symbol=BTCUSDT')],
    ['long-short', 1, get(longShort, 'symbol=BTCUSDT')],
    ['open interest with history', 2, get(openInterest, 'symbol=BTCUSDT&history=true')],
    ['spot prices of the jobs', 1, () => getSpotPrices(['BTCUSDT'])],
  ])('%s: Binance is asked %i time(s)', async (_label, expected, ask) => {
    await Promise.allSettled(Array.from({ length: 20 }, ask));
    expect(fetchMock).toHaveBeenCalledTimes(expected);
  });
});
