// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./redis', () => ({
  cachedFetch: vi.fn((_key: string, fetcher: () => Promise<unknown>) => fetcher()),
}));

import { getSpotPrices } from './spot-prices';
import { cachedFetch } from './redis';

const fetchMock = vi.fn();

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal('fetch', fetchMock);
  fetchMock.mockResolvedValue({
    ok: true,
    json: async () => [
      { symbol: 'BTCUSDT', price: '100000.5' },
      { symbol: 'ETHUSDT', price: '3000' },
    ],
  });
});

describe('getSpotPrices', () => {
  it('returns the prices of the known coins and leaves an unknown one out', async () => {
    const prices = await getSpotPrices(['BTCUSDT', 'NOSUCHCOIN']);
    expect(prices).toEqual({ BTCUSDT: 100000.5 });
  });

  it('never sends a user-supplied symbol to Binance or into the cache key', async () => {
    await getSpotPrices(['NOSUCHCOIN']);
    expect(String(fetchMock.mock.calls[0][0])).not.toContain('NOSUCHCOIN');
    expect(vi.mocked(cachedFetch).mock.calls[0][0]).not.toContain('NOSUCHCOIN');
  });

  it('has no price for a name that exists on every object', async () => {
    const prices = await getSpotPrices(['constructor', '__proto__']);
    expect(prices['constructor']).toBeUndefined();
    expect(prices['__proto__']).toBeUndefined();
  });

  it('asks for nothing when no symbol is needed', async () => {
    expect(await getSpotPrices([])).toEqual({});
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('fails when Binance fails, so a run is never recorded as a clean one', async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 503 });
    await expect(getSpotPrices(['BTCUSDT'])).rejects.toThrow('HTTP 503');
  });
});
