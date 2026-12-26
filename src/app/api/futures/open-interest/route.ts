import { NextRequest, NextResponse } from 'next/server';

import { auth } from '@/lib/auth';
import { fetchOpenInterest, fetchOpenInterestHistory } from '@/lib/binance-futures';
import {
  clampLimit,
  futuresErrorResponse,
  limitFuturesUser,
  parseFuturesPeriod,
  parseFuturesSymbol,
  withFuturesBudget,
} from '@/lib/futures-request';
import { sharedCachedFetch } from '@/lib/shared-fetch';

export async function GET(req: NextRequest) {
  const session = await auth();
  if (!session?.user?.id) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  }

  const { id: userId, isAdmin } = session.user;
  const limited = await limitFuturesUser(userId);
  if (limited) return limited;

  const symbol = parseFuturesSymbol(req.nextUrl.searchParams.get('symbol'));
  if (!symbol) {
    return NextResponse.json(
      { error: 'A valid symbol parameter is required' },
      { status: 400 }
    );
  }

  const includeHistory = req.nextUrl.searchParams.get('history') === 'true';
  const period = parseFuturesPeriod(req.nextUrl.searchParams.get('period'), '5m');
  if (!period) {
    return NextResponse.json({ error: 'Invalid period' }, { status: 400 });
  }

  try {
    const current = await sharedCachedFetch(
      `futures:oi:${symbol}`,
      () => withFuturesBudget(() => fetchOpenInterest(symbol), { isAdmin }),
      60
    );

    let history = null;
    if (includeHistory) {
      const limit = clampLimit(req.nextUrl.searchParams.get('limit'), 30, 500);

      history = await sharedCachedFetch(
        `futures:oi-hist:${symbol}:${period}:${limit}`,
        () =>
          withFuturesBudget(() => fetchOpenInterestHistory(symbol, period, limit), { isAdmin }),
        300
      );
    }

    return NextResponse.json({ openInterest: current, history });
  } catch (err) {
    return futuresErrorResponse(err, 'Failed to fetch open interest');
  }
}
