import { NextResponse } from 'next/server';
import { createRateLimiter, rateLimitUser } from './rate-limit';
import { FUTURES_SYMBOL } from './symbol-input';
import { createUpstreamBudget } from './upstream-budget';
import { UpstreamBusyError } from './upstream-busy-error';

/**
 * Input checks and limits of the /api/futures routes. They read Binance's
 * futures API from the server address that the trader and the recorders share,
 * and its ratio endpoints allow 1,000 requests in 5 minutes for that address.
 */

const FUTURES_PERIODS = ['5m', '15m', '30m', '1h', '2h', '4h', '6h', '12h', '1d'] as const;
export type FuturesPeriod = (typeof FUTURES_PERIODS)[number];

export function parseFuturesSymbol(raw: string | null): string | null {
  return raw !== null && FUTURES_SYMBOL.test(raw) ? raw : null;
}

/** The asked period, `fallback` when none is asked for, null when it is unknown. */
export function parseFuturesPeriod(
  raw: string | null,
  fallback: FuturesPeriod
): FuturesPeriod | null {
  if (!raw) return fallback;
  return FUTURES_PERIODS.find((period) => period === raw) ?? null;
}

export function clampLimit(raw: string | null, fallback: number, max: number): number {
  const value = parseInt(raw ?? '', 10);
  return Number.isNaN(value) ? fallback : Math.min(Math.max(value, 1), max);
}

/** A page asks 3 to 4 of these for a coin. */
export const FUTURES_REQUESTS_PER_USER = 40;
export const FUTURES_REQUESTS_TOTAL = 100;
/** Funding rates have an allowance of their own: 500 requests in 5 minutes. */
export const FUNDING_REQUESTS_TOTAL = 30;

const userLimiter = createRateLimiter('futures', FUTURES_REQUESTS_PER_USER, 60);

export function limitFuturesUser(userId: string): Promise<NextResponse | null> {
  return rateLimitUser(userId, userLimiter);
}

/** Run a Binance futures request inside the budget of the whole site. */
export const withFuturesBudget = createUpstreamBudget('futures-upstream', FUTURES_REQUESTS_TOTAL);
export const withFundingBudget = createUpstreamBudget('funding-upstream', FUNDING_REQUESTS_TOTAL);

export function futuresErrorResponse(err: unknown, fallback: string): NextResponse {
  return NextResponse.json(
    { error: err instanceof Error ? err.message : fallback },
    { status: err instanceof UpstreamBusyError ? 503 : 502 }
  );
}
