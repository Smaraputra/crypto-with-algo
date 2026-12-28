import { NextRequest, NextResponse } from 'next/server';
import { z } from 'zod';
import { auth } from '@/lib/auth';
import { fetchKlines } from '@/lib/binance';
import { fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import { createRateLimiter, rateLimit, rateLimitUser } from '@/lib/rate-limit';
import { sharedCachedFetch } from '@/lib/shared-fetch';
import { futuresSymbolSchema } from '@/lib/symbol-input';
import { createUpstreamBudget } from '@/lib/upstream-budget';
import { UpstreamBusyError } from '@/lib/upstream-busy-error';

const VALID_INTERVALS = [
  '1m', '3m', '5m', '15m', '30m',
  '1h', '2h', '4h', '6h', '12h',
  '1d', '1w', '1M',
] as const;

const querySchema = z.object({
  symbol: futuresSymbolSchema, // every spot name fits it too
  interval: z.enum(VALID_INTERVALS),
  limit: z.coerce.number().int().min(1).max(1000).default(500),
  startTime: z.coerce.number().int().positive().optional(),
  endTime: z.coerce.number().int().positive().optional(),
  market: z.enum(['spot', 'perp']).default('spot'),
});

const TTL_MAP: Record<string, number> = {
  '1m': 10,
  '3m': 15,
  '5m': 30,
  '15m': 60,
  '30m': 60,
  '1h': 120,
  '2h': 180,
  '4h': 300,
  '6h': 300,
  '12h': 600,
  '1d': 600,
  '1w': 1800,
  '1M': 3600,
};

const limiter = createRateLimiter('price-history', 20, 60);
/** Per account as well: one account can use many addresses. */
const userLimiter = createRateLimiter('price-history-user', 30, 60);
/** Any `startTime` misses the cache, so misses are counted for the whole site. */
const withHistoryBudget = createUpstreamBudget('price-history-upstream', 120);

export async function GET(req: NextRequest) {
  const session = await auth();
  if (!session?.user?.id) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  }

  const { id: userId, isAdmin } = session.user;
  const limited = (await rateLimit(req, limiter)) ?? (await rateLimitUser(userId, userLimiter));
  if (limited) return limited;

  const { searchParams } = req.nextUrl;
  const parsed = querySchema.safeParse({
    symbol: searchParams.get('symbol'),
    interval: searchParams.get('interval'),
    limit: searchParams.get('limit') ?? undefined,
    startTime: searchParams.get('startTime') ?? undefined,
    endTime: searchParams.get('endTime') ?? undefined,
    market: searchParams.get('market') ?? undefined,
  });

  if (!parsed.success) {
    return NextResponse.json(
      { error: parsed.error.issues[0].message },
      { status: 400 }
    );
  }

  const { symbol, interval, limit, startTime, endTime, market } = parsed.data;
  const ttl = TTL_MAP[interval] ?? 60;

  // Never share the scheduler's `klines:*` keys. This route caches the raw REST
  // response, which always ends with the still-forming bar; the signal scheduler
  // (`fetchCandlesForTask` in compute-engine.ts) reads `klines:SYM:INT:500`, and
  // the chart asks for limit=500. A shared key let the scheduler score a frozen
  // partial bar as closed, and its duplicate guard then never re-scored it.
  // The perp cache key (`prices:perp-klines:*`) is kept separate too.
  const prefix = market === 'perp' ? 'prices:perp-klines:' : 'prices:klines:';
  const cacheKey = startTime || endTime
    ? `${prefix}${symbol}:${interval}:${limit}:${startTime ?? ''}:${endTime ?? ''}`
    : `${prefix}${symbol}:${interval}:${limit}`;

  const fetcher = market === 'perp'
    ? () => fetchPerpKlinesOhlcv(symbol, interval, limit, startTime, endTime)
    : () => fetchKlines(symbol, interval, limit, startTime, endTime);

  try {
    const data = await sharedCachedFetch(
      cacheKey,
      () => withHistoryBudget<unknown>(fetcher, { isAdmin }),
      ttl
    );

    return NextResponse.json(data, {
      headers: {
        'Cache-Control': `public, s-maxage=${ttl}, stale-while-revalidate=${ttl * 2}`,
      },
    });
  } catch (error) {
    if (error instanceof UpstreamBusyError) {
      return NextResponse.json({ error: error.message }, { status: 503 });
    }
    console.error('Failed to fetch klines:', error instanceof Error ? error.message : 'Unknown error');
    return NextResponse.json({ error: 'Failed to fetch price history' }, { status: 500 });
  }
}
