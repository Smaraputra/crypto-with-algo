import { NextRequest, NextResponse } from 'next/server';

import { auth } from '@/lib/auth';
import { fetchFundingRate } from '@/lib/binance-futures';
import {
  clampLimit,
  futuresErrorResponse,
  limitFuturesUser,
  parseFuturesSymbol,
  withFundingBudget,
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

  const limit = clampLimit(req.nextUrl.searchParams.get('limit'), 1, 100);

  try {
    const data = await sharedCachedFetch(
      `futures:funding:${symbol}:${limit}`,
      () => withFundingBudget(() => fetchFundingRate(symbol, limit), { isAdmin }),
      300
    );

    return NextResponse.json({ fundingRates: data });
  } catch (err) {
    return futuresErrorResponse(err, 'Failed to fetch funding rate');
  }
}
