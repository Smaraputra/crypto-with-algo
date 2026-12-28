import { NextRequest, NextResponse } from 'next/server';

import { connectDB } from '@/lib/mongodb';
import { createRateLimiter, rateLimit } from '@/lib/rate-limit';
import { sharedCachedFetch } from '@/lib/shared-fetch';
import { trackQuerySchema } from '@/lib/signals/track-record/schema';
import { boundaryOf, liveTrack, loadTrackRun } from '@/lib/signals/track-record/server';
import { trackRecordCell, type TrackRecordResponse } from '@/lib/signals/track-record/types';

/**
 * GET /api/public/track-record?symbol=&interval=&style=
 *
 * The track record of one symbol in one scored cell, open to anyone: the pinned
 * historical re-score's pooled verdict and this symbol's year (precomputed by
 * scripts/ops/load-rescore.ts), plus the scheduler's own resolved calls since
 * the live start, read from SignalOutcome. Totals only: the scored bars and the
 * calls still open stay behind the admin-only /api/signals/track-record/bars.
 * The live totals move once a day, at 00:30 UTC, so polling them does not
 * show each call as it closes. Where few calls close in a day (1d, 4h, a quiet
 * day at 1h), two days compared still give the side of a closed call, never of
 * an open one.
 *
 * Read only. It writes no collection and no Redis key the scheduler reads
 * (its cache keys start with `track-record:`). The re-scored half is
 * hindsight, labelled as such by the client, and never joins the live record.
 */

/** Above the 30 of the other public routes: each coin or timeframe a reader picks is one request. */
const limiter = createRateLimiter('public-track-record', 60, 60);
const DAY_MS = 86_400_000;
/** Midnight UTC is also a 4h close, when the signal and trader jobs need the database. */
const NEW_DAY_DELAY_MS = 30 * 60_000;
/** The research judges a side from this many calls. */
const MIN_CALLS_PER_SIDE = 30;

const round = (value: number | null, digits: number) =>
  value === null ? null : Math.round(value * 10 ** digits) / 10 ** digits;

const respond = (body: TrackRecordResponse) =>
  NextResponse.json(body, {
    headers: { 'Cache-Control': 'public, s-maxage=60, stale-while-revalidate=120' },
  });

export async function GET(req: NextRequest) {
  const limited = await rateLimit(req, limiter, { failClosed: true });
  if (limited) return limited;

  const params = req.nextUrl.searchParams;
  const parsed = trackQuerySchema.safeParse({
    symbol: params.get('symbol') ?? undefined,
    style: params.get('style') ?? undefined,
    interval: params.get('interval') ?? undefined,
  });
  if (!parsed.success) {
    return NextResponse.json({ error: parsed.error.issues[0].message }, { status: 400 });
  }
  const { symbol, style, interval } = parsed.data;

  if (!trackRecordCell(style, interval)) return respond({ available: false, reason: 'not-scored' });

  try {
    await connectDB();
    const run = await loadTrackRun();
    if (!run) return respond({ available: false, reason: 'no-run' });
    const cell = run.cells.find((c) => c.style === style && c.interval === interval);
    if (!cell) return respond({ available: false, reason: 'not-scored' });

    const track = cell.symbols.find((s) => s.symbol === symbol) ?? null;
    const until = Math.floor((Date.now() - NEW_DAY_DELAY_MS) / DAY_MS) * DAY_MS;
    const live = await sharedCachedFetch(
      // The load time, because the loader writes a new re-score under the same run id.
      `track-record:live:${run.runId}:${run.loadedAt}:${symbol}:${interval}:${style}:${until}`,
      () =>
        liveTrack(
          { symbol, interval, style, configVersion: run.configVersion },
          boundaryOf(track, interval),
          until,
          cell.costPercent
        ),
      DAY_MS / 1000
    );

    const { verdict, bh, bhLo, bhHi } = cell.pooled;
    return respond({
      available: true,
      cell: { costPercent: cell.costPercent, pooled: { verdict, bh, bhLo, bhHi } },
      symbol: track && {
        first: track.first,
        last: track.last,
        measures: {
          calls: track.measures.calls,
          bh: track.measures.bh,
          breakEven: track.measures.breakEven,
          net: track.measures.net,
        },
        intervals: { bh: track.intervals.bh, net: track.intervals.net },
      },
      live: {
        since: live.since,
        until,
        resolved: live.resolved,
        right: round(live.measures.right, 3),
        net: round(live.measures.net, 2),
        tooFew: live.measures.buyN < MIN_CALLS_PER_SIDE || live.measures.sellN < MIN_CALLS_PER_SIDE,
      },
    });
  } catch (error) {
    console.error('Track record failed:', error instanceof Error ? error.message : 'Unknown error');
    return NextResponse.json({ error: 'Failed to load the track record' }, { status: 500 });
  }
}
