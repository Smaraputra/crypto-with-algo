// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';

const { counts, mockPost } = vi.hoisted(() => ({
  counts: new Map<string, number>(),
  mockPost: vi.fn(async () => new Response(null, { status: 200 })),
}));

vi.mock('@/lib/auth', () => ({ handlers: { GET: vi.fn(), POST: mockPost } }));
// A counter without a window in place of the Redis script (KEYS[1], ..., max is ARGV[3]).
vi.mock('@/lib/redis', () => ({
  ioRedisClient: {
    eval: vi.fn(async (_lua: string, _n: number, key: string, _now: number, _win: number, max: number) => {
      const count = (counts.get(key) ?? 0) + 1;
      counts.set(key, count);
      return [count <= max ? 1 : 0, 0, 0];
    }),
  },
}));

import { POST } from './route';

const login = async (ip: string) =>
  (
    await POST(
      new NextRequest('http://localhost/api/auth/callback/credentials', {
        method: 'POST',
        headers: { 'x-forwarded-for': ip },
      })
    )
  ).status;

beforeEach(() => {
  counts.clear();
  mockPost.mockClear();
});

describe('POST /api/auth/[...nextauth]', () => {
  it('allows 10 tries a minute from one address', async () => {
    const statuses: number[] = [];
    for (let i = 0; i < 11; i++) statuses.push(await login('198.51.100.9'));
    expect(statuses.filter((s) => s === 200)).toHaveLength(10);
    expect(statuses[10]).toBe(429);
  });

  it('does not give a guesser 10 more tries for each of its IPv6 networks', async () => {
    let allowed = 0;
    for (let network = 0; network < 100; network++) {
      if ((await login(`2001:db8:1:${network.toString(16)}::1`)) === 200) allowed++;
    }
    expect(allowed).toBe(30);
    expect(mockPost).toHaveBeenCalledTimes(30);
    expect(await login('2001:db8:2:1::1')).toBe(200);
  });
});
