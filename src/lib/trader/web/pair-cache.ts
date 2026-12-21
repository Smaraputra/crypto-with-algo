/**
 * A short-lived cache for pair reports, shared by every view build of this process. A cached report can only
 * be older than a fresh read, and a book's closed-pair count only grows, so a stale count withholds a book
 * longer, never shorter: the cache fails closed.
 */
export const PAIR_REPORT_TTL_MS = 60_000;
/**
 * A settled report (its segment closed and past the exit grace) is kept for six hours, not for good: a kill
 * can hold an exit past the grace, and a stale count only withholds longer, so the bound keeps such a row
 * from being frozen out.
 */
export const PAIR_SETTLED_TTL_MS = 6 * 3_600_000;

export interface PairReportCache {
  /**
   * The entry for `key`, loading it on a miss. `settled` marks a report whose segment is closed and past the
   * exit grace, which is kept for PAIR_SETTLED_TTL_MS; any other entry is a hit only within `ttlMs` of its
   * store. Concurrent gets of one key share the load's promise, and a rejected load is not kept.
   */
  get<T>(key: string, opts: { settled: boolean; nowMs: number }, load: () => Promise<T>): Promise<T>;
}

interface PairCacheEntry {
  promise: Promise<unknown>;
  storedAt: number;
  settled: boolean;
}

export function createPairReportCache(opts?: { ttlMs?: number; maxEntries?: number }): PairReportCache {
  const ttlMs = opts?.ttlMs ?? PAIR_REPORT_TTL_MS;
  const maxEntries = opts?.maxEntries ?? 1024;
  const entries = new Map<string, PairCacheEntry>();
  return {
    get<T>(key: string, { settled, nowMs }: { settled: boolean; nowMs: number }, load: () => Promise<T>): Promise<T> {
      const existing = entries.get(key);
      const maxAge = existing?.settled ? PAIR_SETTLED_TTL_MS : ttlMs;
      // A hit needs a non-negative age: an entry stored by a later request must not serve an earlier nowMs.
      const age = existing ? nowMs - existing.storedAt : -1;
      if (existing && age >= 0 && age < maxAge) {
        return existing.promise as Promise<T>;
      }
      // Delete before set so the reloaded entry takes the newest insertion spot for eviction.
      entries.delete(key);
      const entry: PairCacheEntry = { promise: Promise.resolve().then(load), storedAt: nowMs, settled };
      entries.set(key, entry);
      if (entries.size > maxEntries) {
        const oldest = entries.keys().next().value as string;
        entries.delete(oldest);
      }
      entry.promise.catch(() => {
        if (entries.get(key) === entry) entries.delete(key);
      });
      return entry.promise as Promise<T>;
    },
  };
}
