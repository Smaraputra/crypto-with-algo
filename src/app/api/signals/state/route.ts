import { NextRequest, NextResponse } from 'next/server';

import { auth } from '@/lib/auth';
import { adminApiGuard } from '@/lib/access/api-guard';
import { getVolatilityRegime } from '@/lib/cost-check-server';
import { loadRatioPoints } from '@/lib/models/lab-ratio-point';
import { connectDB } from '@/lib/mongodb';
import { authenticatedLimiter, rateLimitUser } from '@/lib/rate-limit';
import {
  L4_LAG_MS,
  L4_PERIOD,
  L4_PERIOD_MS,
  L4_POINTS,
} from '@/lib/signals/lab/candidates';
import type { RatioPoint } from '@/lib/signals/lab/factors';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { assembleMarketState } from '@/lib/signals/state/market-state';

export const dynamic = 'force-dynamic';

/**
 * GET /api/signals/state?symbol=<one of the 10 signal coins>
 *
 * The descriptive market state beside the scores: volatility (BTCUSDT's
 * regime, the same for every coin), a scheduled release window, the coin's
 * positioning stress and the session. Nothing here enters a score, and a
 * state whose inputs are missing or unreadable is null, never a default.
 */
export async function GET(req: NextRequest) {
  const denied = await adminApiGuard();
  if (denied) return denied;

  const session = await auth();
  if (!session?.user?.id) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  }
  // The regime read can reach Binance on a cache miss, so this route carries
  // the same per-user limit as /api/cost-check/regime.
  const limited = await rateLimitUser(session.user.id, authenticatedLimiter);
  if (limited) return limited;

  const symbol = req.nextUrl.searchParams.get('symbol');
  if (!symbol || !(SIGNAL_SYMBOLS as readonly string[]).includes(symbol)) {
    return NextResponse.json({ error: 'Unknown symbol' }, { status: 400 });
  }

  const nowMs = Date.now();
  // The window lab-v1's L4 job loads (job-signals.ts): the points ending at
  // the latest 4h boundary minus 4h. Read-only use of its stored points.
  const barClose = Math.floor(nowMs / L4_PERIOD_MS) * L4_PERIOD_MS;
  const cutoff = barClose - L4_LAG_MS;
  const fromTs = cutoff - (L4_POINTS + 1) * L4_PERIOD_MS;

  const [regimeResult, pointsResult] = await Promise.allSettled([
    getVolatilityRegime(nowMs),
    connectDB().then(() => loadRatioPoints(symbol, L4_PERIOD, fromTs, cutoff)),
  ]);

  let regimeHigh: boolean | null = null;
  if (regimeResult.status === 'fulfilled') {
    regimeHigh = regimeResult.value.regime ? regimeResult.value.regime.high : null;
  } else {
    console.error('[signals/state] regime read failed:', regimeResult.reason);
  }

  let points: RatioPoint[] = [];
  if (pointsResult.status === 'fulfilled') {
    points = pointsResult.value;
  } else {
    console.error('[signals/state] ratio read failed:', pointsResult.reason);
  }

  const state = assembleMarketState({ nowMs, regimeHigh, points });
  return NextResponse.json(state);
}
