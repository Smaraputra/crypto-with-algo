import { NextRequest, NextResponse } from 'next/server';
import { connectDB } from '@/lib/mongodb';
import { createRateLimiter, rateLimit } from '@/lib/rate-limit';
import { sharedCachedFetch } from '@/lib/shared-fetch';
import { publicLabRecord } from '@/lib/signals/lab/public-record';

const limiter = createRateLimiter('public-lab-record', 30, 60);

/**
 * GET /api/public/lab-record
 *
 * The lab record page's figures, open to anyone. What it may carry is decided
 * in publicLabRecord. The ideas are graded once an hour, so 5 minutes is fresh.
 */
export async function GET(req: NextRequest) {
  const limited = await rateLimit(req, limiter, { failClosed: true });
  if (limited) return limited;

  try {
    const data = await sharedCachedFetch(
      'public-lab-record',
      async () => {
        await connectDB();
        return publicLabRecord();
      },
      300
    );

    return NextResponse.json(data, {
      headers: {
        'Cache-Control': 'public, s-maxage=300, stale-while-revalidate=600',
      },
    });
  } catch (error) {
    console.error(
      'Failed to fetch the public lab record:',
      error instanceof Error ? error.message : 'Unknown error'
    );
    return NextResponse.json({ error: 'The lab record is unavailable' }, { status: 502 });
  }
}
