// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidObjectId } from 'mongoose';
import { NextRequest } from 'next/server';

vi.mock('@/lib/mongodb', () => ({
  connectDB: vi.fn(),
}));

// withJobRun upserts a heartbeat after the handler returns. Mock the MODEL and
// not the wrapper, so the wrapper's real logic still runs here. Without this,
// mongoose buffers the write against an unconnected client and the test hangs.
vi.mock('@/lib/models/job-heartbeat', () => ({
  JobHeartbeat: { updateOne: vi.fn() },
}));

vi.mock('@/lib/models/alert', () => ({
  Alert: {
    find: vi.fn(),
    updateOne: vi.fn(),
  },
}));

vi.mock('@/lib/models/portfolio', () => ({
  Portfolio: {
    find: vi.fn(),
  },
}));

vi.mock('@/lib/redis', () => ({
  cachedFetch: vi.fn((_key: string, fetcher: () => Promise<unknown>) => fetcher()),
}));

import { GET } from './route';
import { Alert } from '@/lib/models/alert';
import { Portfolio } from '@/lib/models/portfolio';

/**
 * Binance's /ticker/price: a list that holds one unknown symbol is refused as a
 * whole with HTTP 400, and without a list every known price comes back.
 */
function mockPrices(known: Record<string, number>) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: unknown) => {
      const asked = new URL(String(input)).searchParams.get('symbols');
      const symbols = asked ? (JSON.parse(asked) as string[]) : Object.keys(known);
      if (symbols.some((s) => !(s in known))) return { ok: false, status: 400 };
      return {
        ok: true,
        json: async () => symbols.map((s) => ({ symbol: s, price: String(known[s]) })),
      };
    })
  );
}

const P1 = '64b000000000000000000001';
const PORTFOLIO_FIELDS = [
  'holdings.avgBuyPrice',
  'holdings.quantity',
  'holdings.symbol',
  'userId',
];

/** Portfolio.find by ids: like mongoose, one malformed id fails the whole query. */
function mockPortfolios(stored: Array<{ _id: { toString(): string } } & Record<string, unknown>>) {
  vi.mocked(Portfolio.find).mockImplementation(((query: { _id: { $in: string[] } }) => ({
    select: (fields: string) => ({
      lean: async () => {
        // A portfolio can hold thousands of transactions, which this job never needs.
        // Without one of these the alerts would silently never fire.
        expect(fields.split(' ').sort()).toEqual(PORTFOLIO_FIELDS);
        const ids = query._id.$in;
        if (ids.some((id) => !isValidObjectId(id))) throw new Error('Cast to ObjectId failed');
        return stored.filter((p) => ids.includes(p._id.toString()));
      },
    }),
  })) as never);
}

function makeAlert(fields: Record<string, unknown>) {
  return {
    _id: 'a1',
    userId: 'user-1',
    type: 'price_above',
    symbol: '',
    portfolioId: null,
    targetPrice: null,
    percentChange: null,
    referencePrice: null,
    status: 'active',
    recurring: false,
    lastTriggeredAt: null,
    cooldownMinutes: 60,
    ...fields,
  };
}

function makeRequest(secret?: string): NextRequest {
  const headers: Record<string, string> = {};
  if (secret) {
    headers['authorization'] = `Bearer ${secret}`;
  }
  return new NextRequest('http://localhost/api/cron/check-alerts', {
    method: 'GET',
    headers,
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubEnv('CRON_SECRET', 'test-secret');
});

describe('GET /api/cron/check-alerts', () => {
  it('returns 401 without valid CRON_SECRET', async () => {
    const res = await GET(makeRequest());
    expect(res.status).toBe(401);
  });

  it('returns 401 with wrong secret', async () => {
    const res = await GET(makeRequest('wrong-secret'));
    expect(res.status).toBe(401);
  });

  it('returns early when no active alerts', async () => {
    vi.mocked(Alert.find).mockResolvedValue([]);

    const res = await GET(makeRequest('test-secret'));
    expect(res.status).toBe(200);
    const data = await res.json();
    expect(data.evaluated).toBe(0);
    expect(data.triggered).toBe(0);
  });

  it('triggers price_above alert when price meets target', async () => {
    vi.mocked(Alert.find).mockResolvedValue([
      {
        _id: 'a1',
        type: 'price_above',
        symbol: 'BTCUSDT',
        targetPrice: 100000,
        status: 'active',
        recurring: false,
        percentChange: null,
        referencePrice: null,
        portfolioId: null,
        lastTriggeredAt: null,
        cooldownMinutes: 60,
      },
    ]);
    mockPrices({ BTCUSDT: 105000 });
    vi.mocked(Alert.updateOne).mockResolvedValue({} as never);

    const res = await GET(makeRequest('test-secret'));
    const data = await res.json();
    expect(data.evaluated).toBe(1);
    expect(data.triggered).toBe(1);
    expect(Alert.updateOne).toHaveBeenCalledWith(
      { _id: 'a1' },
      expect.objectContaining({ status: 'triggered' })
    );
  });

  it('does not trigger price_above when price below target', async () => {
    vi.mocked(Alert.find).mockResolvedValue([
      {
        _id: 'a1',
        type: 'price_above',
        symbol: 'BTCUSDT',
        targetPrice: 100000,
        status: 'active',
        recurring: false,
        percentChange: null,
        referencePrice: null,
        portfolioId: null,
        lastTriggeredAt: null,
        cooldownMinutes: 60,
      },
    ]);
    mockPrices({ BTCUSDT: 95000 });

    const res = await GET(makeRequest('test-secret'));
    const data = await res.json();
    expect(data.triggered).toBe(0);
    expect(Alert.updateOne).not.toHaveBeenCalled();
  });

  it('triggers price_below alert correctly', async () => {
    vi.mocked(Alert.find).mockResolvedValue([
      {
        _id: 'a1',
        type: 'price_below',
        symbol: 'ETHUSDT',
        targetPrice: 3000,
        status: 'active',
        recurring: false,
        percentChange: null,
        referencePrice: null,
        portfolioId: null,
        lastTriggeredAt: null,
        cooldownMinutes: 60,
      },
    ]);
    mockPrices({ ETHUSDT: 2500 });
    vi.mocked(Alert.updateOne).mockResolvedValue({} as never);

    const res = await GET(makeRequest('test-secret'));
    const data = await res.json();
    expect(data.triggered).toBe(1);
  });

  it('triggers price_change_pct alert when threshold exceeded', async () => {
    vi.mocked(Alert.find).mockResolvedValue([
      {
        _id: 'a1',
        type: 'price_change_pct',
        symbol: 'BTCUSDT',
        targetPrice: null,
        percentChange: 5,
        referencePrice: 100000,
        status: 'active',
        recurring: false,
        portfolioId: null,
        lastTriggeredAt: null,
        cooldownMinutes: 60,
      },
    ]);
    mockPrices({ BTCUSDT: 106000 });
    vi.mocked(Alert.updateOne).mockResolvedValue({} as never);

    const res = await GET(makeRequest('test-secret'));
    const data = await res.json();
    expect(data.triggered).toBe(1);
  });

  it('skips recurring alert within cooldown', async () => {
    const recentTime = new Date(Date.now() - 30 * 60 * 1000); // 30 min ago
    vi.mocked(Alert.find).mockResolvedValue([
      {
        _id: 'a1',
        type: 'price_above',
        symbol: 'BTCUSDT',
        targetPrice: 100000,
        status: 'active',
        recurring: true,
        cooldownMinutes: 60,
        percentChange: null,
        referencePrice: null,
        portfolioId: null,
        lastTriggeredAt: recentTime,
      },
    ]);
    mockPrices({ BTCUSDT: 105000 });

    const res = await GET(makeRequest('test-secret'));
    const data = await res.json();
    expect(data.triggered).toBe(0);
    expect(Alert.updateOne).not.toHaveBeenCalled();
  });

  it('triggers recurring alert outside cooldown', async () => {
    const oldTime = new Date(Date.now() - 120 * 60 * 1000); // 2 hours ago
    vi.mocked(Alert.find).mockResolvedValue([
      {
        _id: 'a1',
        type: 'price_above',
        symbol: 'BTCUSDT',
        targetPrice: 100000,
        status: 'active',
        recurring: true,
        cooldownMinutes: 60,
        percentChange: null,
        referencePrice: null,
        portfolioId: null,
        lastTriggeredAt: oldTime,
      },
    ]);
    mockPrices({ BTCUSDT: 105000 });
    vi.mocked(Alert.updateOne).mockResolvedValue({} as never);

    const res = await GET(makeRequest('test-secret'));
    const data = await res.json();
    expect(data.triggered).toBe(1);
    expect(Alert.updateOne).toHaveBeenCalledWith(
      { _id: 'a1' },
      expect.objectContaining({ lastTriggeredAt: expect.any(Date) })
    );
  });

  it('evaluates portfolio_value_above alert', async () => {
    vi.mocked(Alert.find).mockResolvedValue([
      {
        _id: 'a1',
        type: 'portfolio_value_above',
        symbol: '',
        userId: 'user-1',
        portfolioId: P1,
        targetPrice: 50000,
        status: 'active',
        recurring: false,
        percentChange: null,
        referencePrice: null,
        lastTriggeredAt: null,
        cooldownMinutes: 60,
      },
    ]);
    mockPortfolios([
      {
        _id: { toString: () => P1 },
        userId: 'user-1',
        holdings: [
          { symbol: 'BTCUSDT', quantity: 0.5 },
          { symbol: 'ETHUSDT', quantity: 10 },
        ],
      },
    ]);
    mockPrices({
      BTCUSDT: 100000,
      ETHUSDT: 3000,
    });
    vi.mocked(Alert.updateOne).mockResolvedValue({} as never);

    // Portfolio value = 0.5*100000 + 10*3000 = 80000 > 50000
    const res = await GET(makeRequest('test-secret'));
    const data = await res.json();
    expect(data.triggered).toBe(1);
  });

  it('evaluates holding_change_pct alert', async () => {
    vi.mocked(Alert.find).mockResolvedValue([
      {
        _id: 'a1',
        type: 'holding_change_pct',
        symbol: 'BTCUSDT',
        userId: 'user-1',
        portfolioId: P1,
        targetPrice: null,
        percentChange: -10,
        referencePrice: null,
        status: 'active',
        recurring: false,
        lastTriggeredAt: null,
        cooldownMinutes: 60,
      },
    ]);
    mockPortfolios([
      {
        _id: { toString: () => P1 },
        userId: 'user-1',
        holdings: [
          { symbol: 'BTCUSDT', quantity: 0.5, avgBuyPrice: 50000 },
        ],
      },
    ]);
    mockPrices({ BTCUSDT: 40000 });
    vi.mocked(Alert.updateOne).mockResolvedValue({} as never);

    // pct change = (40000-50000)/50000 * 100 = -20% => |−20| >= |−10|
    const res = await GET(makeRequest('test-secret'));
    const data = await res.json();
    expect(data.triggered).toBe(1);
  });

  it('still checks the other alerts when one names a coin that does not exist', async () => {
    vi.mocked(Alert.find).mockResolvedValue([
      makeAlert({ _id: 'bad', userId: 'user-2', symbol: 'NOSUCHCOIN', targetPrice: 1 }),
      makeAlert({ _id: 'good', symbol: 'BTCUSDT', targetPrice: 100000 }),
    ]);
    mockPrices({ BTCUSDT: 105000 });
    vi.mocked(Alert.updateOne).mockResolvedValue({} as never);

    const res = await GET(makeRequest('test-secret'));
    expect(res.status).toBe(200);
    expect((await res.json()).triggered).toBe(1);
    expect(Alert.updateOne).toHaveBeenCalledExactlyOnceWith({ _id: 'good' }, expect.any(Object));
  });

  it('still checks the other alerts when one holds a malformed portfolio id', async () => {
    const target = { type: 'portfolio_value_above', targetPrice: 50000 };
    vi.mocked(Alert.find).mockResolvedValue([
      makeAlert({ ...target, _id: 'bad', userId: 'user-2', portfolioId: 'not-an-id' }),
      makeAlert({ ...target, _id: 'good', portfolioId: P1 }),
    ]);
    mockPortfolios([
      { _id: { toString: () => P1 }, userId: 'user-1', holdings: [{ symbol: 'BTCUSDT', quantity: 1 }] },
    ]);
    mockPrices({ BTCUSDT: 105000 });
    vi.mocked(Alert.updateOne).mockResolvedValue({} as never);

    const res = await GET(makeRequest('test-secret'));
    expect((await res.json()).triggered).toBe(1);
    expect(Alert.updateOne).toHaveBeenCalledExactlyOnceWith({ _id: 'good' }, expect.any(Object));
  });

  it.each([
    ['value', { type: 'portfolio_value_above', targetPrice: 1 }],
    ['holding', { type: 'holding_change_pct', symbol: 'BTCUSDT', percentChange: 1 }],
  ])("never evaluates a %s alert against another user's portfolio", async (_label, fields) => {
    vi.mocked(Alert.find).mockResolvedValue([
      makeAlert({ ...fields, userId: 'user-2', portfolioId: P1 }),
    ]);
    mockPortfolios([
      {
        _id: { toString: () => P1 },
        userId: 'user-1',
        holdings: [{ symbol: 'BTCUSDT', quantity: 1, avgBuyPrice: 50000 }],
      },
    ]);
    mockPrices({ BTCUSDT: 105000 });

    const res = await GET(makeRequest('test-secret'));
    expect((await res.json()).triggered).toBe(0);
    expect(Alert.updateOne).not.toHaveBeenCalled();
  });

  describe('a portfolio with a coin that has no price', () => {
    const portfolioWith = (quantity: number) =>
      mockPortfolios([
        {
          _id: { toString: () => P1 },
          userId: 'user-1',
          holdings: [
            { symbol: 'BTCUSDT', quantity: 1 },
            { symbol: 'DELISTEDUSDT', quantity },
          ],
        },
      ]);
    const run = async (type: string, targetPrice: number) => {
      vi.mocked(Alert.find).mockResolvedValue([makeAlert({ type, targetPrice, portfolioId: P1 })]);
      vi.mocked(Alert.updateOne).mockResolvedValue({} as never);
      mockPrices({ BTCUSDT: 100000 });
      return (await (await GET(makeRequest('test-secret'))).json()).triggered;
    };

    it('does not report a fall below the target, because the value is not known', async () => {
      portfolioWith(5);
      expect(await run('portfolio_value_below', 120000)).toBe(0);
    });

    it('still reports a rise above the target that the other coins reach alone', async () => {
      portfolioWith(5);
      expect(await run('portfolio_value_above', 90000)).toBe(1);
    });

    it('ignores a coin that was sold completely', async () => {
      portfolioWith(0);
      expect(await run('portfolio_value_below', 120000)).toBe(1);
    });
  });
});
