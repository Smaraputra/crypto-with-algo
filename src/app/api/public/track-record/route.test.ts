// @vitest-environment node
//
// What the route answers from real rows is tested in
// src/app/api/signals/track-record/track-record.db.test.ts.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest, NextResponse } from 'next/server';

vi.mock('@/lib/mongodb', () => ({ connectDB: vi.fn() }));
vi.mock('@/lib/rate-limit', () => ({
  createRateLimiter: vi.fn(() => 'mock-limiter'),
  rateLimit: vi.fn(),
}));
vi.mock('@/lib/signals/track-record/server', () => ({
  boundaryOf: vi.fn(),
  liveTrack: vi.fn(),
  loadTrackRun: vi.fn(),
}));

import { GET } from './route';
import { connectDB } from '@/lib/mongodb';
import { rateLimit } from '@/lib/rate-limit';
import { loadTrackRun } from '@/lib/signals/track-record/server';

const makeRequest = () =>
  new NextRequest('http://localhost/api/public/track-record?symbol=BTCUSDT&interval=1h&style=day_trading');

describe('GET /api/public/track-record', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(rateLimit).mockResolvedValue(null);
    vi.mocked(loadTrackRun).mockResolvedValue(null);
  });

  it('counts each visitor and refuses when the count cannot be read', async () => {
    const res = await GET(makeRequest());
    expect(await res.json()).toEqual({ available: false, reason: 'no-run' });
    expect(rateLimit).toHaveBeenCalledWith(expect.anything(), 'mock-limiter', { failClosed: true });
  });

  it('returns the rate limit response before it reads anything', async () => {
    vi.mocked(rateLimit).mockResolvedValue(NextResponse.json({ error: 'Too many requests' }, { status: 429 }));

    const res = await GET(makeRequest());
    expect(res.status).toBe(429);
    expect(connectDB).not.toHaveBeenCalled();
    expect(loadTrackRun).not.toHaveBeenCalled();
  });
});
