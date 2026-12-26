// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { store } = vi.hoisted(() => ({ store: new Map<string, string>() }));
vi.mock('./redis', () => ({
  // Like the real helper: look in the cache, and store only a success.
  cachedFetch: vi.fn(async (key: string, fetcher: () => Promise<unknown>) => {
    const hit = store.get(key);
    if (hit !== undefined) return JSON.parse(hit);
    const data = await fetcher();
    store.set(key, JSON.stringify(data));
    return data;
  }),
}));

import { sharedCachedFetch } from './shared-fetch';
import { UpstreamBusyError } from './upstream-busy-error';

let key: string;
let next = 0;

beforeEach(() => {
  vi.useFakeTimers();
  store.clear();
  key = `key-${next++}`;
});

afterEach(() => {
  vi.useRealTimers();
});

describe('sharedCachedFetch', () => {
  it('sends one request for 90 visitors who miss the cache together', async () => {
    const fetcher = vi.fn(async () => 'data');
    const answers = await Promise.all(
      Array.from({ length: 90 }, () => sharedCachedFetch(key, fetcher, 30))
    );
    expect(new Set(answers)).toEqual(new Set(['data']));
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('keeps different keys apart', async () => {
    const [a, b] = await Promise.all([
      sharedCachedFetch(`${key}-a`, async () => 'a', 30),
      sharedCachedFetch(`${key}-b`, async () => 'b', 30),
    ]);
    expect([a, b]).toEqual(['a', 'b']);
  });

  it('asks again once the cached answer has expired', async () => {
    const fetcher = vi.fn(async () => 'data');
    await sharedCachedFetch(key, fetcher, 30);
    store.clear();
    await sharedCachedFetch(key, fetcher, 30);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('waits before it asks a failing Binance again', async () => {
    const fetcher = vi.fn(async () => {
      throw new Error('HTTP 418');
    });
    for (let i = 0; i < 20; i++) {
      await expect(sharedCachedFetch(key, fetcher, 30)).rejects.toThrow('HTTP 418');
    }
    expect(fetcher).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(5_001);
    await expect(sharedCachedFetch(key, fetcher, 30)).rejects.toThrow('HTTP 418');
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('does not hold a refusal by our own budget against the next visitor', async () => {
    await expect(
      sharedCachedFetch(key, () => Promise.reject(new UpstreamBusyError()), 30)
    ).rejects.toBeInstanceOf(UpstreamBusyError);
    await expect(sharedCachedFetch(key, async () => 'data', 30)).resolves.toBe('data');
  });

  it('does not tie new visitors to a request that hangs', async () => {
    let finishFirst!: (value: string) => void;
    const fetcher = vi
      .fn<() => Promise<string>>()
      .mockImplementationOnce(() => new Promise((resolve) => (finishFirst = resolve)))
      .mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValue('unexpected third request');

    const first = sharedCachedFetch(key, fetcher, 30);
    await vi.advanceTimersByTimeAsync(10_001);
    void sharedCachedFetch(key, fetcher, 30);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetcher).toHaveBeenCalledTimes(2);

    // The late answer of the first request must not end the sharing of the second.
    finishFirst('late');
    await expect(first).resolves.toBe('late');
    store.clear();
    void sharedCachedFetch(key, fetcher, 30);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});
