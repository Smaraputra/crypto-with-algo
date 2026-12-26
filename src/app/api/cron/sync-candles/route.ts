import { NextRequest, NextResponse } from 'next/server';

import { syncCandles } from '@/lib/candle-ingestion';
import { Strategy } from '@/lib/models/strategy';
import { User } from '@/lib/models/user';
import { Watchlist } from '@/lib/models/watchlist';
import { VALID_INTERVALS, type CandleInterval } from '@/lib/models/candle';
import { connectDB } from '@/lib/mongodb';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';

const MAX_PAIRS_PER_RUN = 50;

/** Standard intervals synced by default (excludes HF intervals 1m/5m) */
const STANDARD_INTERVALS: CandleInterval[] = ['15m', '1h', '4h', '1d'];

import { verifyCronSecret } from '@/lib/cron-auth';
import { withJobRun } from '@/lib/job-run';

/**
 * Parse the ?intervals= query param into validated CandleInterval[].
 * Supports comma-separated values: ?intervals=1m,5m
 * Falls back to STANDARD_INTERVALS if not provided.
 */
function parseIntervals(req: NextRequest): CandleInterval[] {
  const param = req.nextUrl.searchParams.get('intervals');
  if (!param) return STANDARD_INTERVALS;

  const requested = param.split(',').map((s) => s.trim());
  const valid = requested.filter((i): i is CandleInterval =>
    (VALID_INTERVALS as readonly string[]).includes(i)
  );

  return valid.length > 0 ? valid : STANDARD_INTERVALS;
}

/**
 * The coins of the admin's active strategies and watchlist, and nobody else's.
 * A new coin starts a 24-month download that is kept for good, so any other
 * account could fill the disk. Other accounts can still own strategies from
 * before these became an admin feature. Only admin features read stored candles.
 */
async function adminSymbols(): Promise<string[]> {
  const email = process.env.ADMIN_EMAIL;
  if (!email) return [];
  const admin = await User.findOne({ email }).select('_id');
  if (!admin) return [];
  const userId = admin._id.toString();
  const strategies: Array<{ symbols: string[] }> = await Strategy.find({
    userId,
    active: true,
  }).select('symbols');
  const watchlist = await Watchlist.findOne({ userId }).select('symbols');
  return [...strategies.flatMap((s) => s.symbols), ...(watchlist?.symbols ?? [])];
}

async function handler(req: NextRequest) {
  if (!verifyCronSecret(req)) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  }

  await connectDB();

  const intervals = parseIntervals(req);

  // Signal symbols come first, in their defined order, so the per-run cap
  // can only ever drop user-only symbols and never the signal coins.
  const symbolSet = new Set<string>(SIGNAL_SYMBOLS);

  for (const sym of await adminSymbols()) {
    symbolSet.add(sym);
  }

  // Build (symbol, interval) pairs
  const pairs: Array<{ symbol: string; interval: string }> = [];
  for (const symbol of symbolSet) {
    for (const interval of intervals) {
      pairs.push({ symbol, interval });
    }
  }

  // Limit to MAX_PAIRS_PER_RUN
  const toSync = pairs.slice(0, MAX_PAIRS_PER_RUN);
  const droppedPairs = pairs.length - toSync.length;

  let synced = 0;
  let errors = 0;
  let totalInserted = 0;

  for (const { symbol, interval } of toSync) {
    try {
      const result = await syncCandles(symbol, interval);
      totalInserted += result.inserted;
      synced++;
    } catch {
      errors++;
    }
  }

  return NextResponse.json({
    synced,
    errors,
    totalInserted,
    pairs: toSync.length,
    droppedPairs,
    intervals,
  });
}

// The handler body is unchanged; the wrapper only records that the run
// happened and what it returned. A 401 writes nothing.
export const GET = withJobRun((req) => `sync-candles:${new URL(req.url).searchParams.get('intervals') ?? 'standard'}`, handler);
