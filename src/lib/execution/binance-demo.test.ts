// @vitest-environment node
import { describe, it, expect, vi, afterEach } from 'vitest';
import { createHmac } from 'node:crypto';
import type { DemoClientOptions } from './binance-demo';
import {
  BinanceDemoClient,
  DEMO_BASE_URL,
  DemoExecutionError,
  DemoNetworkError,
  WritesDisabledError,
  CLIENT_ORDER_ID_PATTERN,
  roundToStep,
  roundToTick,
} from './binance-demo';

const KEY = 'demo-key-aaaaaaaaaaaaaaaa';
const SECRET = 'demo-secret-bbbbbbbbbbbbbbbb';

/** A fetch stub that records calls and replies with `body`. */
function stubFetch(body: unknown, init: { ok?: boolean; status?: number } = {}) {
  const calls: Array<{ url: string; method: string; headers: Record<string, string> }> = [];
  const impl = vi.fn(async (url: string | URL | Request, options?: RequestInit) => {
    calls.push({
      url: String(url),
      method: options?.method ?? 'GET',
      headers: (options?.headers ?? {}) as Record<string, string>,
    });
    return {
      ok: init.ok ?? true,
      status: init.status ?? 200,
      text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
    } as Response;
  });
  return { impl: impl as unknown as typeof fetch, calls };
}

function client(
  over: Partial<DemoClientOptions> = {},
  body: unknown = {},
  init: { ok?: boolean; status?: number } = {}
) {
  const { impl, calls } = stubFetch(body, init);
  const c = new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, fetchImpl: impl, ...over });
  return { c, calls };
}

describe('the host allowlist', () => {
  it('accepts the demo host', () => {
    expect(() => new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET })).not.toThrow();
    expect(() => new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, baseUrl: DEMO_BASE_URL })).not.toThrow();
  });

  it('refuses the LIVE host, which is the whole point', () => {
    expect(
      () => new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, baseUrl: 'https://fapi.binance.com' })
    ).toThrow(/Refusing to build a demo client for https:\/\/fapi\.binance\.com/);
  });

  it('refuses hosts that merely look close', () => {
    for (const host of [
      'https://fapi.binance.com',
      'http://demo-fapi.binance.com',
      'https://demo-fapi.binance.com/',
      'https://demo-fapi.binance.com.evil.test',
      'https://demo-api.binance.com',
      '',
    ]) {
      expect(() => new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, baseUrl: host })).toThrow();
    }
  });

  it('refuses to build without both credentials', () => {
    expect(() => new BinanceDemoClient({ apiKey: '', apiSecret: SECRET })).toThrow(/needs both/);
    expect(() => new BinanceDemoClient({ apiKey: KEY, apiSecret: '' })).toThrow(/needs both/);
  });
});

describe('fromEnv', () => {
  const saved = { ...process.env };
  afterEach(() => {
    process.env = { ...saved };
  });

  it('returns null when either variable is missing', () => {
    delete process.env.BINANCE_DEMO_API_KEY;
    delete process.env.BINANCE_DEMO_API_SECRET;
    expect(BinanceDemoClient.fromEnv()).toBeNull();
    process.env.BINANCE_DEMO_API_KEY = KEY;
    expect(BinanceDemoClient.fromEnv()).toBeNull();
  });

  it('builds a read-only client by default', () => {
    process.env.BINANCE_DEMO_API_KEY = KEY;
    process.env.BINANCE_DEMO_API_SECRET = SECRET;
    const c = BinanceDemoClient.fromEnv();
    expect(c).not.toBeNull();
    expect(c!.writesEnabled).toBe(false);
  });
});

describe('writes are refused unless explicitly enabled', () => {
  it('throws on every ordering method while disabled, without calling fetch', async () => {
    const { c, calls } = client();
    await expect(c.marketOrder({ symbol: 'BTCUSDT', side: 'BUY', quantity: 0.001 })).rejects.toThrow(
      WritesDisabledError
    );
    await expect(
      c.conditionalOrder({ symbol: 'BTCUSDT', side: 'SELL', type: 'STOP_MARKET', triggerPrice: 1, quantity: 0.001 })
    ).rejects.toThrow(WritesDisabledError);
    await expect(c.cancelAlgoOrder('BTCUSDT', 1)).rejects.toThrow(WritesDisabledError);
    await expect(c.cancelAllOpenOrders('BTCUSDT')).rejects.toThrow(WritesDisabledError);
    await expect(c.setLeverage('BTCUSDT', 5)).rejects.toThrow(WritesDisabledError);
    await expect(c.setMarginType('BTCUSDT', 'ISOLATED')).rejects.toThrow(WritesDisabledError);
    expect(calls).toHaveLength(0);
  });

  it('allows reads while writes are disabled', async () => {
    const { c, calls } = client({}, []);
    await c.openPositions();
    expect(calls).toHaveLength(1);
  });
});

describe('signing', () => {
  it('signs the query with HMAC-SHA256 and sends the key as a header', async () => {
    const { c, calls } = client({}, []);
    await c.openPositions();

    const url = new URL(calls[0].url);
    expect(url.origin + url.pathname).toBe(`${DEMO_BASE_URL}/fapi/v3/positionRisk`);
    expect(calls[0].headers['X-MBX-APIKEY']).toBe(KEY);

    const signature = url.searchParams.get('signature')!;
    url.searchParams.delete('signature');
    const expected = createHmac('sha256', SECRET).update(url.searchParams.toString()).digest('hex');
    expect(signature).toBe(expected);
    expect(url.searchParams.get('recvWindow')).toBe('5000');
    expect(Number(url.searchParams.get('timestamp'))).toBeGreaterThan(0);
  });

  it('does not sign or key public endpoints', async () => {
    const { c, calls } = client({}, { symbols: [] });
    await c.venueFilters();
    const url = new URL(calls[0].url);
    expect(url.searchParams.get('signature')).toBeNull();
    expect(calls[0].headers['X-MBX-APIKEY']).toBeUndefined();
  });
});

describe('credentials never leak into errors', () => {
  it('redacts the key, the secret and the signature', () => {
    const { c } = client();
    const text = `boom key=${KEY} secret=${SECRET} signature=deadBEEF1234`;
    const out = c.redact(text);
    expect(out).not.toContain(KEY);
    expect(out).not.toContain(SECRET);
    expect(out).not.toMatch(/signature=[0-9a-f]+/i);
    expect(out).toContain('[redacted]');
  });

  it('redacts a signed URL echoed back in an API error', async () => {
    const { impl } = stubFetch(
      { code: -1022, msg: `Signature for this request is not valid: signature=abc123 key ${KEY}` },
      { ok: false, status: 400 }
    );
    const c = new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, fetchImpl: impl });
    const error = (await c.openPositions().catch((e) => e)) as DemoExecutionError;
    expect(error).toBeInstanceOf(DemoExecutionError);
    expect(error.code).toBe(-1022);
    expect(error.status).toBe(400);
    expect(error.message).not.toContain(KEY);
    expect(error.message).not.toMatch(/signature=[0-9a-f]+/i);
  });

  it('surfaces the -4120 code that means a conditional order went to the wrong endpoint', async () => {
    const { impl } = stubFetch({ code: -4120, msg: 'STOP_ORDER_SWITCH_ALGO' }, { ok: false, status: 400 });
    const c = new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, fetchImpl: impl, writesEnabled: true });
    const error = (await c
      .marketOrder({ symbol: 'BTCUSDT', side: 'BUY', quantity: 0.001 })
      .catch((e) => e)) as DemoExecutionError;
    expect(error.code).toBe(-4120);
  });
});

describe('order shapes', () => {
  it('sends a market order with reduceOnly as a string', async () => {
    const { c, calls } = client({ writesEnabled: true }, { orderId: 1, status: 'NEW' });
    await c.marketOrder({ symbol: 'BTCUSDT', side: 'SELL', quantity: 0.002, reduceOnly: true });
    const q = new URL(calls[0].url).searchParams;
    expect(calls[0].method).toBe('POST');
    expect(new URL(calls[0].url).pathname).toBe('/fapi/v1/order');
    expect(q.get('type')).toBe('MARKET');
    expect(q.get('side')).toBe('SELL');
    expect(q.get('quantity')).toBe('0.002');
    expect(q.get('reduceOnly')).toBe('true');
  });

  it('omits reduceOnly entirely when it is not an exit', async () => {
    const { c, calls } = client({ writesEnabled: true }, { orderId: 1, status: 'NEW' });
    await c.marketOrder({ symbol: 'BTCUSDT', side: 'BUY', quantity: 0.001 });
    expect(new URL(calls[0].url).searchParams.get('reduceOnly')).toBeNull();
  });

  it('places a stop through the algo endpoint with algoType and triggerPrice', async () => {
    const { c, calls } = client({ writesEnabled: true }, { algoId: 99 });
    await c.conditionalOrder({
      symbol: 'BTCUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      triggerPrice: 76000.1,
      quantity: 0.003,
      clientAlgoId: 'desk-1h-BTCUSDT-stop',
    });
    const url = new URL(calls[0].url);
    const q = url.searchParams;
    // The endpoint and field names are the 2025-12-09 migration's, not the old ones.
    expect(url.pathname).toBe('/fapi/v1/algoOrder');
    expect(q.get('algoType')).toBe('CONDITIONAL');
    expect(q.get('type')).toBe('STOP_MARKET');
    expect(q.get('triggerPrice')).toBe('76000.1');
    expect(q.get('stopPrice')).toBeNull();
    expect(q.get('reduceOnly')).toBe('true');
    expect(q.get('workingType')).toBe('CONTRACT_PRICE');
    expect(q.get('clientAlgoId')).toBe('desk-1h-BTCUSDT-stop');
    // reduceOnly and closePosition cannot be combined, so closePosition is never sent.
    expect(q.get('closePosition')).toBeNull();
  });

  it('cancels an algo order by algoId', async () => {
    const { c, calls } = client({ writesEnabled: true }, {});
    await c.cancelAlgoOrder('BTCUSDT', 4242);
    expect(calls[0].method).toBe('DELETE');
    expect(new URL(calls[0].url).pathname).toBe('/fapi/v1/algoOrder');
    expect(new URL(calls[0].url).searchParams.get('algoId')).toBe('4242');
  });
});

describe('reads', () => {
  it('parses the demo venue filters and keeps only perpetuals', async () => {
    const { c } = client({}, {
      symbols: [
        {
          symbol: 'BTCUSDT',
          status: 'TRADING',
          contractType: 'PERPETUAL',
          filters: [
            { filterType: 'LOT_SIZE', stepSize: '0.0001', minQty: '0.0001' },
            { filterType: 'MIN_NOTIONAL', notional: '50' },
            { filterType: 'PRICE_FILTER', tickSize: '0.10' },
          ],
        },
        {
          symbol: 'BTCUSDT_260327',
          status: 'TRADING',
          contractType: 'NEXT_QUARTER',
          filters: [
            { filterType: 'LOT_SIZE', stepSize: '0.001', minQty: '0.001' },
            { filterType: 'MIN_NOTIONAL', notional: '50' },
            { filterType: 'PRICE_FILTER', tickSize: '0.10' },
          ],
        },
      ],
    });
    const filters = await c.venueFilters();
    expect([...filters.keys()]).toEqual(['BTCUSDT']);
    // The demo step is finer than live's 0.001, which is why it is read at runtime.
    expect(filters.get('BTCUSDT')).toEqual({
      symbol: 'BTCUSDT',
      status: 'TRADING',
      stepSize: 0.0001,
      minQty: 0.0001,
      minNotional: 50,
      tickSize: 0.1,
    });
  });

  it('reads permissions from v2, where they actually live', async () => {
    const { c, calls } = client({}, { canTrade: true, feeTier: 0, multiAssetsMargin: false });
    expect(await c.permissions()).toEqual({ canTrade: true, feeTier: 0, multiAssetsMargin: false });
    expect(new URL(calls[0].url).pathname).toBe('/fapi/v2/account');
  });

  it('reports one-way mode from positionSide/dual', async () => {
    const oneWay = client({}, { dualSidePosition: false });
    expect(await oneWay.c.isOneWayMode()).toBe(true);
    const hedge = client({}, { dualSidePosition: true });
    expect(await hedge.c.isOneWayMode()).toBe(false);
  });

  it('drops flat rows from positionRisk and handles either unrealised spelling', async () => {
    const { c } = client({}, [
      { symbol: 'BTCUSDT', positionAmt: '0.002', entryPrice: '76000', unRealizedProfit: '1.5' },
      { symbol: 'ETHUSDT', positionAmt: '0', entryPrice: '0', unRealizedProfit: '0' },
      { symbol: 'SOLUSDT', positionAmt: '-3', entryPrice: '200', unrealizedProfit: '-2' },
    ]);
    const open = await c.openPositions();
    expect(open).toEqual([
      { symbol: 'BTCUSDT', positionAmt: 0.002, entryPrice: 76000, unrealizedProfit: 1.5 },
      { symbol: 'SOLUSDT', positionAmt: -3, entryPrice: 200, unrealizedProfit: -2 },
    ]);
  });

  it('accepts either shape the algo list can come back as', async () => {
    const asArray = client({}, [{ algoId: 1, clientAlgoId: 'a', symbol: 'BTCUSDT', side: 'SELL', type: 'STOP_MARKET', triggerPrice: '1', quantity: '2' }]);
    expect(await asArray.c.openAlgoOrders()).toHaveLength(1);
    const wrapped = client({}, { orders: [{ algoId: 2, symbol: 'ETHUSDT', side: 'BUY', type: 'TAKE_PROFIT_MARKET', triggerPrice: '3', origQty: '4' }] });
    const rows = await wrapped.c.openAlgoOrders();
    expect(rows[0]).toMatchObject({ algoId: 2, symbol: 'ETHUSDT', quantity: 4 });
  });

  it('parses fills, which is how the mirror learns what it really paid', async () => {
    const { c, calls } = client({}, [
      {
        id: '7',
        orderId: '11',
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: '76010.5',
        qty: '0.002',
        realizedPnl: '0',
        commission: '0.0760105',
        commissionAsset: 'USDT',
        time: '1790000000000',
      },
    ]);
    const fills = await c.userTrades('BTCUSDT', 1790000000000);
    expect(fills[0]).toMatchObject({ price: 76010.5, qty: 0.002, commission: 0.0760105 });
    expect(new URL(calls[0].url).searchParams.get('startTime')).toBe('1790000000000');
  });
});

describe('rounding to the venue grid', () => {
  it('rounds quantity down, never up', () => {
    expect(roundToStep(0.00129, 0.0001)).toBe(0.0012);
    expect(roundToStep(12.99, 1)).toBe(12);
    expect(roundToStep(0.3, 0.1)).toBe(0.3);
  });

  it('returns 0 below one step or for nonsense input', () => {
    expect(roundToStep(0.00009, 0.0001)).toBe(0);
    expect(roundToStep(-1, 0.001)).toBe(0);
    expect(roundToStep(Number.NaN, 0.001)).toBe(0);
    expect(roundToStep(1, 0)).toBe(0);
  });

  it('rounds price to the nearest tick without binary noise', () => {
    expect(roundToTick(76000.17, 0.1)).toBe(76000.2);
    expect(roundToTick(0.123456, 0.00001)).toBe(0.12346);
    expect(roundToTick(5, 0)).toBe(5);
  });
});

describe('timeouts and network errors (Part A)', () => {
  it('1. timeoutMs of 0, -1, NaN, Infinity: constructor throws RangeError, default client builds', () => {
    for (const bad of [0, -1, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(() => new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, timeoutMs: bad })).toThrow(RangeError);
    }
    expect(() => new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET })).not.toThrow();
  });

  it('2. fetch that never resolves: timeoutMs 1000 rejects with DemoNetworkError (timedOut true, redacted)', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = vi.fn((_url: string | URL | Request, init?: RequestInit) => {
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            reject(new Error('The operation was aborted'));
          });
        });
      });
      const c = new BinanceDemoClient({
        apiKey: KEY,
        apiSecret: SECRET,
        timeoutMs: 1000,
        fetchImpl: fetchImpl as unknown as typeof fetch,
      });
      const promise = c.usdtBalance();
      const errPromise = promise.catch((e) => e);
      await vi.advanceTimersByTimeAsync(1000);
      const err = (await errPromise) as DemoNetworkError;
      expect(err).toBeInstanceOf(DemoNetworkError);
      expect(err.timedOut).toBe(true);
      expect(err.message).toContain('timed out');
      expect(err.message).not.toContain(KEY);
      expect(err.message).not.toContain(SECRET);
      expect(err.message).not.toMatch(/signature=[0-9a-f]+/i);
    } finally {
      vi.useRealTimers();
    }
  });

  it('3. fetch that rejects with TypeError: rejects with DemoNetworkError (timedOut false, redacted)', async () => {
    const fetchImpl = vi.fn().mockRejectedValue(
      new TypeError(`fetch failed: https://demo-fapi.binance.com/x?signature=abcdef0123&k=${KEY}`)
    );
    const c = new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, fetchImpl: fetchImpl as unknown as typeof fetch });
    const err = (await c.usdtBalance().catch((e) => e)) as DemoNetworkError;
    expect(err).toBeInstanceOf(DemoNetworkError);
    expect(err.timedOut).toBe(false);
    expect(err.message).not.toContain(KEY);
    expect(err.message).not.toMatch(/signature=[0-9a-f]+/i);
  });

  it('4. slow but successful fetch: resolves and timer is cleared without unhandled rejection', async () => {
    vi.useFakeTimers();
    try {
      const fetchImpl = vi.fn((_url: string | URL | Request, init?: RequestInit) => {
        return new Promise<Response>((resolve, reject) => {
          const timer = setTimeout(() => {
            resolve({
              ok: true,
              status: 200,
              text: async () => JSON.stringify([{ asset: 'USDT', balance: '100' }]),
            } as Response);
          }, 500);
          init?.signal?.addEventListener('abort', () => {
            clearTimeout(timer);
            reject(new Error('aborted'));
          });
        });
      });
      const c = new BinanceDemoClient({
        apiKey: KEY,
        apiSecret: SECRET,
        timeoutMs: 1000,
        fetchImpl: fetchImpl as unknown as typeof fetch,
      });
      const promise = c.usdtBalance();
      await vi.advanceTimersByTimeAsync(500);
      await expect(promise).resolves.toBe(100);
      await vi.advanceTimersByTimeAsync(2000);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('order results and new reads (Part B)', () => {
  it('5. marketOrder with writes on: sends type=MARKET, newOrderRespType=RESULT, newClientOrderId and returns parsed DemoOrderResult', async () => {
    const { c, calls } = client(
      { writesEnabled: true },
      {
        orderId: 77,
        clientOrderId: 'td-abc',
        symbol: 'XRPUSDT',
        status: 'FILLED',
        side: 'BUY',
        origQty: '12.5',
        executedQty: '12.5',
        avgPrice: '0.5123',
        reduceOnly: false,
        updateTime: 1700000000123,
      }
    );
    const res = await c.marketOrder({
      symbol: 'XRPUSDT',
      side: 'BUY',
      quantity: 12.5,
      newClientOrderId: 'td-abc',
    });
    const q = new URL(calls[0].url).searchParams;
    expect(q.get('type')).toBe('MARKET');
    expect(q.get('newOrderRespType')).toBe('RESULT');
    expect(q.get('newClientOrderId')).toBe('td-abc');
    expect(res).toEqual({
      orderId: 77,
      clientOrderId: 'td-abc',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 12.5,
      executedQty: 12.5,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: 1700000000123,
    });
  });

  it('6. marketOrder refuses bad quantity or client id without fetch; throws WritesDisabledError when writes off', async () => {
    const { c: offClient, calls: offCalls } = client({ writesEnabled: false });
    await expect(offClient.marketOrder({ symbol: 'XRPUSDT', side: 'BUY', quantity: Number.NaN })).rejects.toThrow(
      WritesDisabledError
    );
    expect(offCalls).toHaveLength(0);

    const { c, calls } = client({ writesEnabled: true });
    for (const badQty of [0, -1, Number.NaN, Number.POSITIVE_INFINITY]) {
      await expect(c.marketOrder({ symbol: 'XRPUSDT', side: 'BUY', quantity: badQty })).rejects.toThrow(RangeError);
    }
    expect(CLIENT_ORDER_ID_PATTERN.test('td-abc')).toBe(true);
    for (const badId of ['a'.repeat(37), 'has space', 'has#hash']) {
      expect(CLIENT_ORDER_ID_PATTERN.test(badId)).toBe(false);
      await expect(
        c.marketOrder({ symbol: 'XRPUSDT', side: 'BUY', quantity: 1, newClientOrderId: badId })
      ).rejects.toThrow(RangeError);
    }
    expect(calls).toHaveLength(0);
  });

  it('7. answer without an order id makes marketOrder reject with DemoExecutionError', async () => {
    const { c } = client({ writesEnabled: true }, { status: 'FILLED' });
    await expect(c.marketOrder({ symbol: 'XRPUSDT', side: 'BUY', quantity: 1 })).rejects.toThrow(
      DemoExecutionError
    );
  });

  it('8. parseOrder details through orderByClientId: reduceOnly string true reads true, missing fields default to 0', async () => {
    const { c } = client(
      {},
      {
        orderId: 88,
        clientOrderId: 'id-88',
        symbol: 'BTCUSDT',
        status: 'NEW',
        side: 'SELL',
        origQty: '2',
        reduceOnly: 'true',
      }
    );
    const res = await c.orderByClientId('BTCUSDT', 'id-88');
    expect(res).toEqual({
      orderId: 88,
      clientOrderId: 'id-88',
      symbol: 'BTCUSDT',
      status: 'NEW',
      side: 'SELL',
      origQty: 2,
      executedQty: 0,
      avgPrice: 0,
      reduceOnly: true,
      updateTime: 0,
    });
  });

  it('9. orderByClientId: calls signed GET /fapi/v1/order, -2013 gives null, -1021 propagates, bad id throws RangeError, works read-only', async () => {
    const { c, calls } = client({}, { orderId: 99, clientOrderId: 'order-valid', symbol: 'BTCUSDT', status: 'NEW' });
    const res = await c.orderByClientId('BTCUSDT', 'order-valid');
    expect(res?.orderId).toBe(99);
    const url = new URL(calls[0].url);
    expect(url.pathname).toBe('/fapi/v1/order');
    expect(url.searchParams.get('symbol')).toBe('BTCUSDT');
    expect(url.searchParams.get('origClientOrderId')).toBe('order-valid');
    expect(url.searchParams.get('signature')).not.toBeNull();
    expect(calls[0].headers['X-MBX-APIKEY']).toBe(KEY);

    const notFound = client({}, { code: -2013, msg: 'Order does not exist.' }, { ok: false, status: 400 });
    await expect(notFound.c.orderByClientId('BTCUSDT', 'order-valid')).resolves.toBeNull();

    const otherErr = client(
      {},
      { code: -1021, msg: 'Timestamp for this request was 1000ms ahead' },
      { ok: false, status: 400 }
    );
    const err = (await otherErr.c.orderByClientId('BTCUSDT', 'order-valid').catch((e) => e)) as DemoExecutionError;
    expect(err).toBeInstanceOf(DemoExecutionError);
    expect(err.code).toBe(-1021);

    const { c: noFetchClient, calls: noFetchCalls } = client();
    await expect(noFetchClient.orderByClientId('BTCUSDT', 'bad client id space')).rejects.toThrow(RangeError);
    expect(noFetchCalls).toHaveLength(0);
  });

  it('10. openOrders: symbol parameter optional, returns parsed list, non-array body throws DemoExecutionError', async () => {
    const { c: c1, calls: calls1 } = client({}, [
      { orderId: 1, symbol: 'BTCUSDT', status: 'NEW' },
      { orderId: 2, symbol: 'ETHUSDT', status: 'NEW' },
    ]);
    const orders1 = await c1.openOrders();
    expect(orders1).toHaveLength(2);
    expect(orders1[0].orderId).toBe(1);
    expect(orders1[1].orderId).toBe(2);
    const url1 = new URL(calls1[0].url);
    expect(url1.pathname).toBe('/fapi/v1/openOrders');
    expect(url1.searchParams.get('symbol')).toBeNull();

    const { c: c2, calls: calls2 } = client({}, [
      { orderId: 3, symbol: 'BTCUSDT', status: 'NEW' },
      { orderId: 4, symbol: 'BTCUSDT', status: 'NEW' },
    ]);
    const orders2 = await c2.openOrders('BTCUSDT');
    expect(orders2).toHaveLength(2);
    const url2 = new URL(calls2[0].url);
    expect(url2.searchParams.get('symbol')).toBe('BTCUSDT');

    const { c: c3 } = client({}, { error: 'not a list' });
    await expect(c3.openOrders()).rejects.toThrow(DemoExecutionError);
  });

  it('11. orderTrades: calls GET /fapi/v1/userTrades with orderId and limit=100, maps numbers', async () => {
    const { c, calls } = client({}, [
      {
        id: '101',
        orderId: '77',
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: '76010.5',
        qty: '0.002',
        realizedPnl: '0',
        commission: '0.0760105',
        commissionAsset: 'USDT',
        time: '1790000000000',
      },
    ]);
    const trades = await c.orderTrades('BTCUSDT', 77);
    expect(trades[0]).toEqual({
      id: 101,
      orderId: 77,
      symbol: 'BTCUSDT',
      side: 'BUY',
      price: 76010.5,
      qty: 0.002,
      realizedPnl: 0,
      commission: 0.0760105,
      commissionAsset: 'USDT',
      time: 1790000000000,
    });
    const url = new URL(calls[0].url);
    expect(url.pathname).toBe('/fapi/v1/userTrades');
    expect(url.searchParams.get('symbol')).toBe('BTCUSDT');
    expect(url.searchParams.get('orderId')).toBe('77');
    expect(url.searchParams.get('limit')).toBe('100');
  });

  it('12. bookTicker: unsigned call, returns bid/ask/time, validates bid/ask positive and bid <= ask', async () => {
    const { c, calls } = client({}, { bidPrice: '0.5120', askPrice: '0.5121', time: 5 });
    const quote = await c.bookTicker('XRPUSDT');
    expect(quote).toEqual({ bid: 0.512, ask: 0.5121, time: 5 });
    const url = new URL(calls[0].url);
    expect(url.pathname).toBe('/fapi/v1/ticker/bookTicker');
    expect(url.searchParams.get('symbol')).toBe('XRPUSDT');
    expect(url.searchParams.get('signature')).toBeNull();
    expect(calls[0].headers['X-MBX-APIKEY']).toBeUndefined();

    const { c: cZeroBid } = client({}, { bidPrice: '0', askPrice: '0.5121' });
    await expect(cZeroBid.bookTicker('XRPUSDT')).rejects.toThrow(DemoExecutionError);

    const { c: cNoAsk } = client({}, { bidPrice: '0.5120' });
    await expect(cNoAsk.bookTicker('XRPUSDT')).rejects.toThrow(DemoExecutionError);

    const { c: cCrossed } = client({}, { bidPrice: '0.5121', askPrice: '0.5120' });
    await expect(cCrossed.bookTicker('XRPUSDT')).rejects.toThrow(DemoExecutionError);
  });
});

describe('margin type (Part C)', () => {
  it('13. setMarginType: writes check, POST /fapi/v1/marginType, swallows -4046, propagates -4168', async () => {
    const { c: offClient, calls: offCalls } = client({ writesEnabled: false });
    await expect(offClient.setMarginType('BTCUSDT', 'ISOLATED')).rejects.toThrow(WritesDisabledError);
    expect(offCalls).toHaveLength(0);

    const { c, calls } = client({ writesEnabled: true }, {});
    await c.setMarginType('BTCUSDT', 'ISOLATED');
    expect(calls[0].method).toBe('POST');
    const url = new URL(calls[0].url);
    expect(url.pathname).toBe('/fapi/v1/marginType');
    expect(url.searchParams.get('symbol')).toBe('BTCUSDT');
    expect(url.searchParams.get('marginType')).toBe('ISOLATED');

    const cAlreadySet = client(
      { writesEnabled: true },
      { code: -4046, msg: 'No need to change margin type.' },
      { ok: false, status: 400 }
    );
    await expect(cAlreadySet.c.setMarginType('BTCUSDT', 'ISOLATED')).resolves.toBeUndefined();

    const cOtherError = client(
      { writesEnabled: true },
      { code: -4168, msg: 'Margin type cannot be modified with open orders' },
      { ok: false, status: 400 }
    );
    const err = (await cOtherError.c.setMarginType('BTCUSDT', 'ISOLATED').catch((e) => e)) as DemoExecutionError;
    expect(err).toBeInstanceOf(DemoExecutionError);
    expect(err.code).toBe(-4168);
  });
});

describe('answers that must never be read as a known outcome (review 2026-11-16)', () => {
  it('14. the abort timer is cleared after a success, a network error and a venue error', async () => {
    vi.useFakeTimers();
    try {
      const ok = client({}, [{ asset: 'USDT', balance: '100' }]);
      await expect(ok.c.usdtBalance()).resolves.toBe(100);
      expect(vi.getTimerCount()).toBe(0);

      const failing = vi.fn().mockRejectedValue(new TypeError('fetch failed'));
      const c2 = new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, fetchImpl: failing as unknown as typeof fetch });
      await expect(c2.usdtBalance()).rejects.toBeInstanceOf(DemoNetworkError);
      expect(vi.getTimerCount()).toBe(0);

      const refused = client({}, { code: -1021, msg: 'x' }, { ok: false, status: 400 });
      await expect(refused.c.usdtBalance()).rejects.toBeInstanceOf(DemoExecutionError);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('15. every request refuses to follow a redirect', async () => {
    const seen: RequestInit[] = [];
    const fetchImpl = vi.fn(async (_url: string | URL | Request, init?: RequestInit) => {
      seen.push(init ?? {});
      return { ok: true, status: 200, text: async () => '[]' } as Response;
    });
    const c = new BinanceDemoClient({ apiKey: KEY, apiSecret: SECRET, fetchImpl: fetchImpl as unknown as typeof fetch });
    await c.openOrders();
    expect(seen[0].redirect).toBe('error');
  });

  it('16. the client order id pattern refuses @, % and the empty string', () => {
    for (const bad of ['a@b', 'a%b', '', 'a b', 'a'.repeat(37)]) {
      expect(CLIENT_ORDER_ID_PATTERN.test(bad)).toBe(false);
    }
    expect(CLIENT_ORDER_ID_PATTERN.test('td-0123456789abcdef0123456789abcdef')).toBe(true);
  });

  it('17. a 502 page, a 504 page and an empty 400 are a DemoExecutionError with a null code, never a DemoNetworkError', async () => {
    for (const [status, body] of [
      [502, '<html>Bad Gateway</html>'],
      [504, '<html>Gateway Timeout</html>'],
      [400, ''],
    ] as const) {
      const { c } = client({ writesEnabled: true }, body, { ok: false, status });
      const err = (await c
        .marketOrder({ symbol: 'XRPUSDT', side: 'BUY', quantity: 1 })
        .catch((e) => e)) as DemoExecutionError;
      expect(err).toBeInstanceOf(DemoExecutionError);
      expect(err).not.toBeInstanceOf(DemoNetworkError);
      expect(err.status).toBe(status);
      expect(err.code).toBeNull();
    }
  });

  it('18. a venue code sent as a string is read as a number: "-2013" on a 400 gives null, "-4046" is swallowed', async () => {
    const notFound = client({}, { code: '-2013', msg: 'Order does not exist.' }, { ok: false, status: 400 });
    await expect(notFound.c.orderByClientId('BTCUSDT', 'order-valid')).resolves.toBeNull();
    const same = client({ writesEnabled: true }, { code: '-4046', msg: 'No need' }, { ok: false, status: 400 });
    await expect(same.c.setMarginType('BTCUSDT', 'ISOLATED')).resolves.toBeUndefined();
  });

  it('19. orderByClientId gives null for HTTP 400 with -2013 ONLY: every other answer rejects', async () => {
    const cases: Array<[unknown, { ok?: boolean; status?: number }]> = [
      // -2013 on another status (an overloaded gateway relaying a code).
      [{ code: -2013, msg: 'Order does not exist.' }, { ok: false, status: 503 }],
      [{ code: -2013, msg: 'Order does not exist.' }, { ok: false, status: 404 }],
      // A 400 that is not readable.
      ['<html>Bad Request</html>', { ok: false, status: 400 }],
      ['', { ok: false, status: 400 }],
      // A 200 that is not an order.
      ['', { ok: true, status: 200 }],
      ['null', { ok: true, status: 200 }],
      [[], { ok: true, status: 200 }],
      [{ code: -2013, msg: 'Order does not exist.' }, { ok: true, status: 200 }],
      [{ orderId: null, clientOrderId: 'order-valid', symbol: 'BTCUSDT', status: 'FILLED' }, {}],
      [{ orderId: '', clientOrderId: 'order-valid', symbol: 'BTCUSDT', status: 'FILLED' }, {}],
      [{ orderId: 0, clientOrderId: 'order-valid', symbol: 'BTCUSDT', status: 'FILLED' }, {}],
      [{ orderId: 1.5, clientOrderId: 'order-valid', symbol: 'BTCUSDT', status: 'FILLED' }, {}],
      // An order without a status word.
      [{ orderId: 5, clientOrderId: 'order-valid', symbol: 'BTCUSDT' }, {}],
      [{ orderId: 5, clientOrderId: 'order-valid', symbol: 'BTCUSDT', status: '' }, {}],
      // Another order than the one asked for.
      [{ orderId: 5, clientOrderId: 'other', symbol: 'BTCUSDT', status: 'FILLED' }, {}],
      [{ orderId: 5, clientOrderId: 'order-valid', symbol: 'ETHUSDT', status: 'FILLED' }, {}],
      [{ orderId: 5, symbol: 'BTCUSDT', status: 'FILLED' }, {}],
    ];
    for (const [body, init] of cases) {
      const { c } = client({}, body, init);
      const out = await c.orderByClientId('BTCUSDT', 'order-valid').then(
        (v) => ({ resolved: v }),
        (e) => ({ rejected: e })
      );
      expect(out, JSON.stringify(body)).toHaveProperty('rejected');
      expect((out as { rejected: unknown }).rejected).toBeInstanceOf(DemoExecutionError);
    }
  });

  it('20. marketOrder: an answer that is not an order rejects with a null code, a FILLED answer with avgPrice "0.00" keeps 0', async () => {
    for (const body of ['null', '', { orderId: 9 }, { orderId: 9, status: '' }, { orderId: 0, status: 'FILLED' }]) {
      const { c } = client({ writesEnabled: true }, body);
      const err = (await c
        .marketOrder({ symbol: 'XRPUSDT', side: 'BUY', quantity: 1 })
        .catch((e) => e)) as DemoExecutionError;
      expect(err, JSON.stringify(body)).toBeInstanceOf(DemoExecutionError);
      expect(err.code).toBeNull();
    }
    // The demo venue's real answer to a filled market order (verified 2026-11-16).
    const { c } = client(
      { writesEnabled: true },
      {
        orderId: 77,
        clientOrderId: 'td-abc',
        symbol: 'XRPUSDT',
        status: 'FILLED',
        side: 'BUY',
        origQty: '12.5',
        executedQty: '12.5',
        avgPrice: '0.00',
      }
    );
    const res = await c.marketOrder({ symbol: 'XRPUSDT', side: 'BUY', quantity: 12.5, newClientOrderId: 'td-abc' });
    expect(res.executedQty).toBe(12.5);
    expect(res.avgPrice).toBe(0);
  });

  it('21. orderTrades: a body that is not a list, or a fill without a usable commission, rejects', async () => {
    const notList = client({}, { code: 200, msg: 'x' });
    await expect(notList.c.orderTrades('BTCUSDT', 77)).rejects.toBeInstanceOf(DemoExecutionError);
    const noCommission = client({}, [{ id: 1, orderId: 77, symbol: 'BTCUSDT', side: 'BUY', price: '1', qty: '1' }]);
    await expect(noCommission.c.orderTrades('BTCUSDT', 77)).rejects.toBeInstanceOf(DemoExecutionError);
    const empty = client({}, []);
    await expect(empty.c.orderTrades('BTCUSDT', 77)).resolves.toEqual([]);
  });
});
