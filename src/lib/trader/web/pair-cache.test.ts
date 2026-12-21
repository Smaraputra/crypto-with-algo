// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { createPairReportCache, PAIR_REPORT_TTL_MS, PAIR_SETTLED_TTL_MS } from './pair-cache';

const T = 1_795_265_000_000;

describe('pair report cache', () => {
  it('loads once for gets at t and t + 59_999, and reloads at t + 60_000', async () => {
    const cache = createPairReportCache();
    const load = vi.fn(async () => 'report');

    await cache.get('k', { settled: false, nowMs: T }, load);
    await cache.get('k', { settled: false, nowMs: T + PAIR_REPORT_TTL_MS - 1 }, load);
    expect(load).toHaveBeenCalledTimes(1);

    await cache.get('k', { settled: false, nowMs: T + PAIR_REPORT_TTL_MS }, load);
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('a get with a nowMs earlier than the store time reloads', async () => {
    const cache = createPairReportCache();
    const load = vi.fn(async () => 'report');

    await cache.get('k', { settled: false, nowMs: T + 1000 }, load);
    await cache.get('k', { settled: false, nowMs: T + 999 }, load);
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('a settled entry is a hit at +5 h and reloads at +6 h', async () => {
    const cache = createPairReportCache();
    const load = vi.fn(async () => 'report');

    await cache.get('k', { settled: true, nowMs: T }, load);
    await cache.get('k', { settled: true, nowMs: T + 5 * 3_600_000 }, load);
    expect(load).toHaveBeenCalledTimes(1);

    await cache.get('k', { settled: true, nowMs: T + PAIR_SETTLED_TTL_MS }, load);
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('two concurrent gets share one load', async () => {
    const cache = createPairReportCache();
    let resolveLoad: (v: string) => void = () => {};
    const load = vi.fn(() => new Promise<string>((resolve) => { resolveLoad = resolve; }));

    const a = cache.get('k', { settled: false, nowMs: T }, load);
    const b = cache.get('k', { settled: false, nowMs: T }, load);
    // The load runs on a microtask after the get, so the shared promise is stored first.
    await Promise.resolve();
    expect(load).toHaveBeenCalledTimes(1);
    resolveLoad('report');
    await expect(a).resolves.toBe('report');
    await expect(b).resolves.toBe('report');
  });

  it('a rejected load is not kept', async () => {
    const cache = createPairReportCache();
    const load = vi
      .fn<() => Promise<string>>()
      .mockRejectedValueOnce(new Error('read failed'))
      .mockResolvedValue('report');

    await expect(cache.get('k', { settled: false, nowMs: T }, load)).rejects.toThrow('read failed');
    await expect(cache.get('k', { settled: false, nowMs: T }, load)).resolves.toBe('report');
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('drops the oldest inserted entry above maxEntries', async () => {
    const cache = createPairReportCache({ maxEntries: 2 });
    const load = vi.fn(async (v: string) => v);

    await cache.get('a', { settled: false, nowMs: T }, () => load('a'));
    await cache.get('b', { settled: false, nowMs: T }, () => load('b'));
    await cache.get('c', { settled: false, nowMs: T }, () => load('c'));
    expect(load).toHaveBeenCalledTimes(3);

    // 'a' was evicted, so it loads again within the TTL; 'b' and 'c' are still hits.
    // (Re-inserting 'a' then evicts 'b', so read the survivors first.)
    await cache.get('b', { settled: false, nowMs: T }, () => load('b'));
    await cache.get('c', { settled: false, nowMs: T }, () => load('c'));
    await cache.get('a', { settled: false, nowMs: T }, () => load('a'));
    expect(load).toHaveBeenCalledTimes(4);
  });
});
