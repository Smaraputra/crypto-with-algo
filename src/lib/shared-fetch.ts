import { cachedFetch } from './redis';
import { UpstreamBusyError } from './upstream-busy-error';

/** How long a failed request answers for the ones that follow it. */
const FAILURE_HOLD_MS = 5_000;
/** How long new visitors join a request that has not answered yet. */
const MAX_WAIT_MS = 10_000;

const shared = globalThis as typeof globalThis & {
  __sharedFetches?: Map<string, Promise<unknown>>;
};

/**
 * `cachedFetch` for data that any visitor can ask for. `cachedFetch` alone sends
 * one request for every visitor who arrives while the key is missing, and keeps
 * nothing when Binance refuses, so a crowd could get the server's address
 * banned. Here one request answers all of them, and a failure is not repeated
 * for a few seconds.
 *
 * All waiting callers get the same object: read it, never change it.
 */
export function sharedCachedFetch<T>(
  key: string,
  fetcher: () => Promise<T>,
  ttlSeconds: number
): Promise<T> {
  // On globalThis, because every route is built as its own bundle.
  const running = (shared.__sharedFetches ??= new Map());
  const current = running.get(key);
  if (current) return current as Promise<T>;

  const request = cachedFetch(key, fetcher, ttlSeconds);
  running.set(key, request);
  const forget = () => {
    clearTimeout(hung);
    if (running.get(key) === request) running.delete(key);
  };
  const hung = setTimeout(forget, MAX_WAIT_MS);
  hung.unref();
  request.then(forget, (error) => {
    // Our own refusal cost Binance nothing, and may not apply to the next visitor.
    if (error instanceof UpstreamBusyError) forget();
    else setTimeout(forget, FAILURE_HOLD_MS).unref();
  });
  return request;
}
