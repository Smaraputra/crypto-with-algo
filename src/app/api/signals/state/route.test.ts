import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';

const mocks = vi.hoisted(() => ({
  auth: vi.fn(),
  connectDB: vi.fn(),
  loadRatioPoints: vi.fn(),
  getVolatilityRegime: vi.fn(),
  rateLimitUser: vi.fn(),
}));

vi.mock('@/lib/auth', () => ({
  auth: () => mocks.auth(),
}));

vi.mock('@/lib/mongodb', () => ({
  connectDB: () => mocks.connectDB(),
}));

vi.mock('@/lib/models/lab-ratio-point', () => ({
  loadRatioPoints: (...args: unknown[]) => mocks.loadRatioPoints(...args),
}));

vi.mock('@/lib/cost-check-server', () => ({
  getVolatilityRegime: (...args: unknown[]) => mocks.getVolatilityRegime(...args),
}));

vi.mock('@/lib/rate-limit', () => ({
  authenticatedLimiter: {},
  rateLimitUser: (...args: unknown[]) => mocks.rateLimitUser(...args),
}));

const H4 = 4 * 3_600_000;

function makeRequest(params: Record<string, string> = {}): NextRequest {
  const url = new URL('http://localhost:3000/api/signals/state');
  for (const [key, val] of Object.entries(params)) {
    url.searchParams.set(key, val);
  }
  return new NextRequest(url);
}

process.env.ADMIN_EMAIL = 'admin@example.com';

describe('GET /api/signals/state', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.auth.mockResolvedValue({ user: { id: 'user-1', email: 'admin@example.com' } });
    mocks.connectDB.mockResolvedValue(undefined);
    mocks.loadRatioPoints.mockResolvedValue([]);
    mocks.rateLimitUser.mockResolvedValue(null);
    mocks.getVolatilityRegime.mockResolvedValue({
      symbol: 'BTCUSDT',
      asOf: Date.now(),
      regime: { high: false },
    });
    vi.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('returns 401 without a session and reads nothing', async () => {
    mocks.auth.mockResolvedValue(null);

    const { GET } = await import('./route');
    const res = await GET(makeRequest({ symbol: 'BTCUSDT' }));
    expect(res.status).toBe(401);
    expect(await res.json()).toEqual({ error: 'Unauthorized' });
    expect(mocks.rateLimitUser).not.toHaveBeenCalled();
    expect(mocks.getVolatilityRegime).not.toHaveBeenCalled();
    expect(mocks.loadRatioPoints).not.toHaveBeenCalled();
  });

  it('returns 401 for a session without a user id', async () => {
    mocks.auth.mockResolvedValue({ user: {} });

    const { GET } = await import('./route');
    const res = await GET(makeRequest({ symbol: 'BTCUSDT' }));
    expect(res.status).toBe(401);
    expect(mocks.loadRatioPoints).not.toHaveBeenCalled();
  });

  it('returns the limiter response and reads nothing when rate limited', async () => {
    mocks.rateLimitUser.mockResolvedValue(new Response(null, { status: 429 }));

    const { GET } = await import('./route');
    const res = await GET(makeRequest({ symbol: 'BTCUSDT' }));
    expect(res.status).toBe(429);
    expect(mocks.rateLimitUser).toHaveBeenCalledWith('user-1', expect.anything());
    expect(mocks.getVolatilityRegime).not.toHaveBeenCalled();
    expect(mocks.loadRatioPoints).not.toHaveBeenCalled();
  });

  it('returns 400 for a missing symbol', async () => {
    const { GET } = await import('./route');
    const res = await GET(makeRequest());
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({ error: 'Unknown symbol' });
  });

  it.each(['FOO', 'btcusdt', '', 'FOOUSDT', '__proto__', 'constructor', 'B'.repeat(5000)])(
    'returns 400 and reads nothing for symbol %j',
    async (symbol) => {
      const { GET } = await import('./route');
      const res = await GET(makeRequest({ symbol }));
      expect(res.status).toBe(400);
      expect(await res.json()).toEqual({ error: 'Unknown symbol' });
      expect(mocks.getVolatilityRegime).not.toHaveBeenCalled();
      expect(mocks.connectDB).not.toHaveBeenCalled();
      expect(mocks.loadRatioPoints).not.toHaveBeenCalled();
    }
  );

  it('returns 200 with the contract shape and no claim wording', async () => {
    const { GET } = await import('./route');
    const res = await GET(makeRequest({ symbol: 'BTCUSDT' }));
    expect(res.status).toBe(200);

    const body = await res.json();
    expect(Object.keys(body).sort()).toEqual(['asOf', 'positioning', 'release', 'session', 'volatility']);
    expect(typeof body.asOf).toBe('number');
    expect(body.volatility).toEqual({ state: 'normal' });
    expect(body.positioning).toEqual({ state: null, z: null, pointMs: null });
    expect(['tokyo', 'london', 'london_ny_overlap', 'new_york', 'off_hours']).toContain(body.session);

    const jsonString = JSON.stringify(body).toLowerCase();
    expect(jsonString).not.toContain('edge');
    expect(jsonString).not.toContain('profitable');
    expect(jsonString).not.toContain('pays');
  });

  it('loads the L4 window ending at the 4h boundary minus 4h and reports a stretched reading', async () => {
    const now = Date.UTC(2026, 10, 20, 9, 17, 0);
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(now);
    const barClose = Date.UTC(2026, 10, 20, 8, 0, 0);
    const cutoff = barClose - H4;
    const points = Array.from({ length: 180 }, (_, i) => ({
      timestamp: cutoff - (179 - i) * H4,
      longShortRatio: i === 179 ? 1.6 : 1 + (i % 2) * 0.02,
    }));
    mocks.loadRatioPoints.mockResolvedValue(points);
    mocks.getVolatilityRegime.mockResolvedValue({ symbol: 'BTCUSDT', asOf: now, regime: { high: true } });

    const { GET } = await import('./route');
    const res = await GET(makeRequest({ symbol: 'ETHUSDT' }));
    expect(res.status).toBe(200);

    expect(mocks.loadRatioPoints).toHaveBeenCalledTimes(1);
    expect(mocks.loadRatioPoints).toHaveBeenCalledWith('ETHUSDT', '4h', cutoff - 181 * H4, cutoff);

    const body = await res.json();
    expect(body.asOf).toBe(now);
    expect(body.volatility).toEqual({ state: 'high' });
    expect(body.positioning.state).toBe('stretched_long');
    expect(body.positioning.z).toBeGreaterThan(2);
    expect(body.positioning.pointMs).toBe(cutoff);
  });

  it('maps an unmeasurable regime to a null state', async () => {
    mocks.getVolatilityRegime.mockResolvedValue({ symbol: 'BTCUSDT', asOf: Date.now(), regime: null });

    const { GET } = await import('./route');
    const body = await (await GET(makeRequest({ symbol: 'BTCUSDT' }))).json();
    expect(body.volatility).toEqual({ state: null });
  });

  it('returns 200 with null positioning when the ratio loader throws', async () => {
    mocks.loadRatioPoints.mockRejectedValue(new Error('DB failure'));

    const { GET } = await import('./route');
    const res = await GET(makeRequest({ symbol: 'BTCUSDT' }));
    expect(res.status).toBe(200);

    const body = await res.json();
    expect(body.positioning).toEqual({ state: null, z: null, pointMs: null });
    expect(body.volatility).toEqual({ state: 'normal' });
  });

  it('returns null positioning when the database connection fails, and still reads the regime', async () => {
    mocks.connectDB.mockRejectedValue(new Error('no db'));

    const { GET } = await import('./route');
    const res = await GET(makeRequest({ symbol: 'BTCUSDT' }));
    expect(res.status).toBe(200);

    const body = await res.json();
    expect(body.positioning).toEqual({ state: null, z: null, pointMs: null });
    expect(body.volatility).toEqual({ state: 'normal' });
    expect(mocks.loadRatioPoints).not.toHaveBeenCalled();
  });

  it('returns 200 with null volatility when the regime loader throws', async () => {
    mocks.getVolatilityRegime.mockRejectedValue(new Error('Binance error'));

    const { GET } = await import('./route');
    const res = await GET(makeRequest({ symbol: 'BTCUSDT' }));
    expect(res.status).toBe(200);

    const body = await res.json();
    expect(body.volatility).toEqual({ state: null });
  });
});
