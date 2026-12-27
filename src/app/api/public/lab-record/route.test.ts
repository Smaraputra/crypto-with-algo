// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest, NextResponse } from 'next/server';

vi.mock('@/lib/mongodb', () => ({
  connectDB: vi.fn().mockResolvedValue(undefined),
}));

vi.mock('@/lib/redis', () => ({
  cachedFetch: vi.fn(),
}));

vi.mock('@/lib/rate-limit', () => ({
  createRateLimiter: vi.fn(() => 'mock-limiter'),
  rateLimit: vi.fn(() => null),
}));

vi.mock('@/lib/signals/lab/public-record', () => ({
  publicLabRecord: vi.fn(),
}));

import { GET } from './route';
import { connectDB } from '@/lib/mongodb';
import { cachedFetch } from '@/lib/redis';
import { rateLimit } from '@/lib/rate-limit';
import { publicLabRecord } from '@/lib/signals/lab/public-record';

const makeRequest = () => new NextRequest('http://localhost/api/public/lab-record');
const RECORD = { hypotheses: [], rejectedRule: null };

describe('GET /api/public/lab-record', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(rateLimit).mockResolvedValue(null);
  });

  it('answers without a session, from the shared cache, with a public Cache-Control', async () => {
    vi.mocked(cachedFetch).mockImplementation(async (_key, fn) => fn());
    vi.mocked(publicLabRecord).mockResolvedValue(RECORD);

    const res = await GET(makeRequest());
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual(RECORD);
    expect(res.headers.get('Cache-Control')).toBe('public, s-maxage=300, stale-while-revalidate=600');
    expect(cachedFetch).toHaveBeenCalledWith('public-lab-record', expect.any(Function), 300);
    expect(connectDB).toHaveBeenCalledTimes(1);
    expect(rateLimit).toHaveBeenCalledWith(expect.anything(), 'mock-limiter', { failClosed: true });
  });

  it('reads the database once for visitors who arrive together', async () => {
    vi.mocked(cachedFetch).mockImplementation(async (_key, fn) => fn());
    vi.mocked(publicLabRecord).mockResolvedValue(RECORD);

    const answers = await Promise.all(Array.from({ length: 20 }, () => GET(makeRequest())));
    expect(answers.map((res) => res.status)).toEqual(Array(20).fill(200));
    expect(await answers[19].json()).toEqual(RECORD);
    expect(publicLabRecord).toHaveBeenCalledTimes(1);
  });

  it('returns the rate limit response before it reads anything', async () => {
    vi.mocked(rateLimit).mockResolvedValue(
      NextResponse.json({ error: 'Too many requests' }, { status: 429 })
    );

    const res = await GET(makeRequest());
    expect(res.status).toBe(429);
    expect(cachedFetch).not.toHaveBeenCalled();
  });

  it('answers 502 without the cause and logs the message only', async () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.mocked(cachedFetch).mockRejectedValue(new Error('Database timed out'));

    const res = await GET(makeRequest());
    expect(res.status).toBe(502);
    expect(await res.json()).toEqual({ error: 'The lab record is unavailable' });
    expect(errorSpy).toHaveBeenCalledWith('Failed to fetch the public lab record:', 'Database timed out');
  });
});
