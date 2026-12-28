// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';

const { mockEval } = vi.hoisted(() => ({
  mockEval: vi.fn(),
}));

vi.mock('./redis', () => ({
  ioRedisClient: { eval: mockEval },
}));

import { createRateLimiter, rateLimit } from './rate-limit';

beforeEach(() => {
  mockEval.mockReset();
});

function makeRequest(headers: Record<string, string> = {}): NextRequest {
  return new NextRequest('http://localhost:3000/api/test', { headers });
}

describe('createRateLimiter', () => {
  it('returns null when ioRedisClient is null', async () => {
    vi.doMock('./redis', () => ({ ioRedisClient: null }));
    vi.resetModules();
    const { createRateLimiter: create } = await import('./rate-limit');
    const limiter = create('test', 10, 10);
    expect(limiter).toBeNull();
    // Restore for subsequent tests
    vi.doMock('./redis', () => ({ ioRedisClient: { eval: mockEval } }));
    vi.resetModules();
  });

  it('returns a limiter with limit method when ioRedisClient exists', () => {
    const limiter = createRateLimiter('test', 10, 10);
    expect(limiter).not.toBeNull();
    expect(limiter).toHaveProperty('limit');
  });
});

describe('rateLimit', () => {
  it('returns null when limiter is null', async () => {
    const result = await rateLimit(makeRequest(), null);
    expect(result).toBeNull();
  });

  it('returns null when under rate limit', async () => {
    mockEval.mockResolvedValue([1, 9, Date.now() + 10000]);
    const limiter = createRateLimiter('test', 10, 10)!;
    const result = await rateLimit(makeRequest(), limiter);
    expect(result).toBeNull();
  });

  it('returns 429 response when over rate limit', async () => {
    const resetTime = Date.now() + 10000;
    mockEval.mockResolvedValue([0, 0, resetTime]);
    const limiter = createRateLimiter('test', 10, 10)!;
    const result = await rateLimit(makeRequest(), limiter);

    expect(result).not.toBeNull();
    expect(result!.status).toBe(429);
    expect(result!.headers.get('X-RateLimit-Remaining')).toBe('0');
    expect(result!.headers.get('X-RateLimit-Reset')).toBe(resetTime.toString());
    const body = await result!.json();
    expect(body.error).toBe('Too many requests. Please try again later.');
  });

  it('counts by the address our own proxy forwarded', async () => {
    mockEval.mockResolvedValue([1, 9, Date.now()]);
    const limiter = createRateLimiter('test', 10, 10)!;
    await rateLimit(makeRequest({ 'x-forwarded-for': '1.2.3.4, 5.6.7.8' }), limiter);

    // The key argument should contain the IP
    const evalArgs = mockEval.mock.calls[0];
    const key = evalArgs[2]; // KEYS[1]
    expect(key).toBe('ratelimit:test:5.6.7.8');
  });

  it('uses 127.0.0.1 as fallback IP', async () => {
    mockEval.mockResolvedValue([1, 9, Date.now()]);
    const limiter = createRateLimiter('test', 10, 10)!;
    await rateLimit(makeRequest(), limiter);

    const evalArgs = mockEval.mock.calls[0];
    const key = evalArgs[2]; // KEYS[1]
    expect(key).toBe('ratelimit:test:127.0.0.1');
  });

  it('gives two visitors behind the same Cloudflare edge separate counts', async () => {
    mockEval.mockResolvedValue([1, 9, Date.now()]);
    const limiter = createRateLimiter('login', 10, 10)!;
    const edge = { 'x-forwarded-for': '172.64.10.20' };
    await rateLimit(makeRequest({ ...edge, 'cf-connecting-ip': '203.0.113.7' }), limiter);
    await rateLimit(makeRequest({ ...edge, 'cf-connecting-ip': '203.0.113.8' }), limiter);

    expect(mockEval.mock.calls.map((c) => c[2])).toEqual([
      'ratelimit:login:203.0.113.7',
      'ratelimit:login:203.0.113.8',
    ]);
  });

  it('counts a whole IPv6 /48 together for a limiter that asks for it', async () => {
    mockEval.mockResolvedValue([1, 9, Date.now()]);
    const limiter = createRateLimiter('login-network', 30, 60)!;
    for (const ip of ['2001:db8:1:2::1', '2001:db8:1:3::1']) {
      await rateLimit(makeRequest({ 'x-forwarded-for': ip }), limiter, { ipv6Prefix: 48 });
    }
    const [first, second] = mockEval.mock.calls.map((c) => c[2]);
    expect(first).toBe(second);
  });

  it('keeps the count of one limiter out of another', async () => {
    mockEval.mockResolvedValue([1, 9, Date.now()]);
    await rateLimit(makeRequest(), createRateLimiter('prices', 30, 60)!);
    await rateLimit(makeRequest(), createRateLimiter('login', 10, 60)!);
    expect(mockEval.mock.calls[0][2]).not.toBe(mockEval.mock.calls[1][2]);
  });

  it('allows request through on eval error', async () => {
    mockEval.mockRejectedValue(new Error('Redis down'));
    const limiter = createRateLimiter('test', 10, 10)!;
    const result = await rateLimit(makeRequest(), limiter);
    expect(result).toBeNull();
  });

  describe('failClosed option', () => {
    it('returns null when limiter is null even with failClosed (no Redis configured)', async () => {
      const result = await rateLimit(makeRequest(), null, { failClosed: true });
      expect(result).toBeNull();
    });

    it('returns 503 on Redis error when failClosed is true', async () => {
      mockEval.mockRejectedValue(new Error('Redis down'));
      const limiter = createRateLimiter('test', 10, 10)!;
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      const result = await rateLimit(makeRequest(), limiter, { failClosed: true });

      expect(result).not.toBeNull();
      expect(result!.status).toBe(503);
      expect(consoleSpy).toHaveBeenCalledWith(
        'Rate limiter Redis error:',
        expect.any(Error)
      );
      consoleSpy.mockRestore();
    });

    it('allows request on Redis error when failClosed is not set', async () => {
      mockEval.mockRejectedValue(new Error('Redis down'));
      const limiter = createRateLimiter('test', 10, 10)!;
      vi.spyOn(console, 'error').mockImplementation(() => {});

      const result = await rateLimit(makeRequest(), limiter);
      expect(result).toBeNull();

      vi.restoreAllMocks();
    });

    it('logs error on Redis failure', async () => {
      mockEval.mockRejectedValue(new Error('Connection refused'));
      const limiter = createRateLimiter('test', 10, 10)!;
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      await rateLimit(makeRequest(), limiter);

      expect(consoleSpy).toHaveBeenCalledWith(
        'Rate limiter Redis error:',
        expect.objectContaining({ message: 'Connection refused' })
      );
      consoleSpy.mockRestore();
    });
  });
});

describe('limiter names', () => {
  it('are unique, because two limiters with one name share one count', () => {
    const root = path.resolve(__dirname, '..');
    const names = readdirSync(root, { recursive: true, encoding: 'utf8' })
      .filter((file) => /\.tsx?$/.test(file) && !/\.test\.tsx?$/.test(file))
      .flatMap((file) => [
        ...readFileSync(path.join(root, file), 'utf8').matchAll(
          /create(?:RateLimiter|UpstreamBudget)\(\s*'([^']+)'/g
        ),
      ])
      .map((match) => match[1]);
    expect(names.length).toBeGreaterThan(15);
    expect(names.filter((name, i) => names.indexOf(name) !== i)).toEqual([]);
  });
});
