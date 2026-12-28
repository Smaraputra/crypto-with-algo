import { createRateLimiter } from './rate-limit';
import { UpstreamBusyError } from './upstream-busy-error';

export type UpstreamBudget = <T>(
  fetcher: () => Promise<T>,
  options?: { isAdmin?: boolean }
) => Promise<T>;

/**
 * At most `maxPerMinute` Binance requests of one kind for all visitors
 * together. Binance counts and bans by server address, and the trader and the
 * recorders use the same one, so limits per visitor alone are not enough.
 *
 * Run it inside the cache, so that only a miss counts. The admin is outside the
 * count: a few accounts that use it up must not lock the owner out. This is a
 * quota and not an access check, so the session's `isAdmin` is enough.
 */
export function createUpstreamBudget(name: string, maxPerMinute: number): UpstreamBudget {
  const limiter = createRateLimiter(name, maxPerMinute, 60);

  return async (fetcher, options) => {
    if (limiter && !options?.isAdmin) {
      let allowed = true;
      try {
        allowed = (await limiter.limit('all')).success;
      } catch (error) {
        console.error('Rate limiter Redis error:', error);
      }
      if (!allowed) throw new UpstreamBusyError();
    }
    return fetcher();
  };
}
