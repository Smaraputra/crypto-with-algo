import { NextRequest, NextResponse } from 'next/server';

import { auth } from '@/lib/auth';
import { fetchGlobalLongShortRatio, fetchLongShortRatio } from '@/lib/binance-futures';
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

  const period = parseFuturesPeriod(req.nextUrl.searchParams.get('period'), '1h');
  if (!period) {
    return NextResponse.json({ error: 'Invalid period' }, { status: 400 });
  }
  const limit = clampLimit(req.nextUrl.searchParams.get('limit'), 30, 500);
  const type = req.nextUrl.searchParams.get('type') || 'top';
  if (type !== 'top' && type !== 'global') {
    return NextResponse.json({ error: 'Invalid type' }, { status: 400 });
  }

  try {
    const fetcher = type === 'global'
      ? () => fetchGlobalLongShortRatio(symbol, period, limit)
      : () => fetchLongShortRatio(symbol, period, limit);

    const data = await sharedCachedFetch(
      `futures:ls:${type}:${symbol}:${period}:${limit}`,
      () => withFuturesBudget<unknown>(fetcher, { isAdmin }),
      300
    );

    return NextResponse.json({ longShortRatio: data });
  } catch (err) {
    return futuresErrorResponse(err, 'Failed to fetch long/short ratio');
  }
}
