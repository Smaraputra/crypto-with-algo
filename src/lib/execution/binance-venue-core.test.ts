// @vitest-environment node
import { describe, it, expect, vi, afterEach } from 'vitest';
import { createHmac } from 'node:crypto';
import {
  VENUES,
  VENUE_HOSTS,
  VENUE_KEY_ENV,
  isVenue,
  RATE_LIMIT_DEFAULT_PAUSE_MS,
  BAN_DEFAULT_PAUSE_MS,
  MAX_PAUSE_MS,
  CLOCK_MAX_AGE_MS,
  CLOCK_MAX_OFFSET_MS,
  VenueError,
  VenueNetworkError,
  VenueWritesDisabledError,
  VenuePausedError,
  VenueConfigError,
  formatVenueNumber,
  VenueTransport,
  type Venue,
  MAX_BAN_MS,
  CLOCK_MAX_ROUND_TRIP_MS,
  OUTCOME_UNKNOWN_CODES,
  RESERVED_PARAMS,
  venueOutcome,
} from './binance-venue-core';

interface RecordedCall {
  url: string;
  method: string;
  headers: Record<string, string>;
  redirect?: RequestRedirect;
}

interface QueuedResponse {
  status: number;
  body: unknown;
  headers?: Record<string, string>;
}

function createFetchStub() {
  const calls: RecordedCall[] = [];
  const queue: QueuedResponse[] = [];

  const fetchImpl = (async (input: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    const method = init?.method || 'GET';
    const rawHeaders = init?.headers || {};
    const recordedHeaders: Record<string, string> = {};
    if (rawHeaders instanceof Headers) {
      rawHeaders.forEach((v, k) => {
        recordedHeaders[k.toLowerCase()] = v;
      });
    } else if (Array.isArray(rawHeaders)) {
      for (const [k, v] of rawHeaders) {
        recordedHeaders[k.toLowerCase()] = v;
      }
    } else {
      for (const [k, v] of Object.entries(rawHeaders)) {
        recordedHeaders[k.toLowerCase()] = String(v);
      }
    }

    calls.push({
      url,
      method,
      headers: recordedHeaders,
      redirect: init?.redirect,
    });

    const next = queue.shift();
    if (!next) {
      throw new Error(`fetchStub: unexpected call to ${method} ${url}`);
    }

    const respHeaders = next.headers;
    const headersObj = respHeaders
      ? {
          get(name: string) {
            const lower = name.toLowerCase();
            for (const [k, v] of Object.entries(respHeaders)) {
              if (k.toLowerCase() === lower) return v;
            }
            return null;
          },
        }
      : undefined;

    const bodyText =
      next.body === undefined || next.body === null
        ? ''
        : typeof next.body === 'string'
          ? next.body
          : JSON.stringify(next.body);

    return {
      status: next.status,
      headers: headersObj,
      async text() {
        return bodyText;
      },
    } as unknown as Response;
  }) as typeof fetch;

  return { calls, queue, fetchImpl };
}

function createNowStub(initial = 1_000_000) {
  let current = initial;
  const now = () => current;
  now.set = (val: number) => {
    current = val;
  };
  now.advance = (delta: number) => {
    current += delta;
  };
  return now;
}

const DEFAULT_API_KEY = 'binance-test-api-key-12345';
const DEFAULT_API_SECRET = 'binance-test-api-secret-12345';

describe('binance venue core transport', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('1. hosts: demo and live map to exactly the two constants, and VENUE_HOSTS and VENUE_KEY_ENV are frozen', () => {
    expect(VENUES).toEqual(['demo', 'live']);
    expect(VENUE_HOSTS.demo).toBe('https://demo-fapi.binance.com');
    expect(VENUE_HOSTS.live).toBe('https://fapi.binance.com');

    expect(VENUE_KEY_ENV.demo.key).toBe('BINANCE_TRIAL_API_KEY');
    expect(VENUE_KEY_ENV.demo.secret).toBe('BINANCE_TRIAL_API_SECRET');
    expect(VENUE_KEY_ENV.live.key).toBe('BINANCE_LIVE_API_KEY');
    expect(VENUE_KEY_ENV.live.secret).toBe('BINANCE_LIVE_API_SECRET');

    expect(Object.isFrozen(VENUE_HOSTS)).toBe(true);
    expect(Object.isFrozen(VENUE_KEY_ENV)).toBe(true);
    expect(Object.isFrozen(VENUE_KEY_ENV.demo)).toBe(true);
    expect(Object.isFrozen(VENUE_KEY_ENV.live)).toBe(true);

    expect(() => {
      (VENUE_HOSTS as Record<string, string>).demo = 'https://tampered.example';
    }).toThrow();
    expect(VENUE_HOSTS.demo).toBe('https://demo-fapi.binance.com');

    expect(() => {
      (VENUE_KEY_ENV as Record<string, unknown>).demo = { key: 'a', secret: 'b' };
    }).toThrow();
    expect(VENUE_KEY_ENV.demo.key).toBe('BINANCE_TRIAL_API_KEY');

    expect(() => {
      (VENUE_KEY_ENV.demo as Record<string, string>).key = 'CHANGED';
    }).toThrow();
    expect(VENUE_KEY_ENV.demo.key).toBe('BINANCE_TRIAL_API_KEY');
  });

  it('2. isVenue is true for \'demo\' and \'live\' only', () => {
    expect(isVenue('demo')).toBe(true);
    expect(isVenue('live')).toBe(true);

    expect(isVenue('LIVE')).toBe(false);
    expect(isVenue('Live')).toBe(false);
    expect(isVenue(' live')).toBe(false);
    expect(isVenue('')).toBe(false);
    expect(isVenue('__proto__')).toBe(false);
    expect(isVenue('constructor')).toBe(false);
    expect(isVenue('toString')).toBe(false);
    expect(isVenue(null)).toBe(false);
    expect(isVenue(undefined)).toBe(false);
    expect(isVenue(1)).toBe(false);
    expect(isVenue({})).toBe(false);
  });

  it('3. the constructor refuses a venue that is not a venue, an empty key, an empty secret, and a bad timeoutMs or recvWindow', () => {
    expect(() => new VenueTransport({
      venue: 'prod' as Venue,
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
    })).toThrow(VenueConfigError);

    expect(() => new VenueTransport({
      venue: '__proto__' as Venue,
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
    })).toThrow(VenueConfigError);

    expect(() => new VenueTransport({
      venue: undefined as unknown as Venue,
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
    })).toThrow(VenueConfigError);

    expect(() => new VenueTransport({
      venue: 'demo',
      apiKey: '',
      apiSecret: DEFAULT_API_SECRET,
    })).toThrow(VenueConfigError);

    expect(() => new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: '',
    })).toThrow(VenueConfigError);

    for (const bad of [0, -1, NaN, Infinity]) {
      expect(() => new VenueTransport({
        venue: 'demo',
        apiKey: DEFAULT_API_KEY,
        apiSecret: DEFAULT_API_SECRET,
        timeoutMs: bad,
      })).toThrow(RangeError);

      expect(() => new VenueTransport({
        venue: 'demo',
        apiKey: DEFAULT_API_KEY,
        apiSecret: DEFAULT_API_SECRET,
        recvWindow: bad,
      })).toThrow(RangeError);
    }
  });

  it('4. a demo transport only ever calls the demo host and a live transport only the live host', async () => {
    const stub = createFetchStub();
    const demoTransport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
    });

    stub.queue.push({ status: 200, body: {} });
    await demoTransport.request('GET', '/fapi/v1/ping', undefined, { signed: false });

    stub.queue.push({ status: 200, body: { serverTime: 1_000_100 } });
    stub.queue.push({ status: 200, body: { positions: [] } });
    await demoTransport.request('GET', '/fapi/v1/account');

    expect(stub.calls.length).toBe(3);
    for (const call of stub.calls) {
      expect(call.url.startsWith('https://demo-fapi.binance.com/fapi/')).toBe(true);
      expect(call.url.includes('//fapi.binance.com')).toBe(false);
    }

    const liveStub = createFetchStub();
    const liveTransport = new VenueTransport({
      venue: 'live',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: liveStub.fetchImpl,
    });

    liveStub.queue.push({ status: 200, body: {} });
    await liveTransport.request('GET', '/fapi/v1/ping', undefined, { signed: false });

    liveStub.queue.push({ status: 200, body: { serverTime: 1_000_100 } });
    liveStub.queue.push({ status: 200, body: { positions: [] } });
    await liveTransport.request('GET', '/fapi/v1/account');

    expect(liveStub.calls.length).toBe(3);
    for (const call of liveStub.calls) {
      expect(call.url.startsWith('https://fapi.binance.com/fapi/')).toBe(true);
    }
  });

  it('5. the options object has no base URL: an extra baseUrl property changes nothing', async () => {
    const stub = createFetchStub();
    stub.queue.push({ status: 200, body: {} });

    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      baseUrl: 'https://evil.example',
    } as never);

    await transport.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    expect(stub.calls.length).toBe(1);
    expect(stub.calls[0].url.startsWith('https://demo-fapi.binance.com/fapi/')).toBe(true);
  });

  it('6. fromEnv reads only its own venue\'s pair', async () => {
    const stub = createFetchStub();
    const now = createNowStub();

    const envDemo = {
      BINANCE_TRIAL_API_KEY: 'trial-key-12345',
      BINANCE_TRIAL_API_SECRET: 'trial-secret-12345',
    };
    const demoTransport = VenueTransport.fromEnv('demo', envDemo, {
      fetchImpl: stub.fetchImpl,
      now,
    });
    expect(demoTransport).not.toBeNull();

    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({ status: 200, body: { success: true } });
    await demoTransport!.request('GET', '/fapi/v1/account');

    expect(stub.calls[1].headers['x-mbx-apikey']).toBe('trial-key-12345');

    const envLive = {
      BINANCE_LIVE_API_KEY: 'live-key-12345',
      BINANCE_LIVE_API_SECRET: 'live-secret-12345',
    };
    const liveTransport = VenueTransport.fromEnv('live', envLive, {
      fetchImpl: stub.fetchImpl,
      now,
    });
    expect(liveTransport).not.toBeNull();

    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({ status: 200, body: { success: true } });
    await liveTransport!.request('GET', '/fapi/v1/account');

    expect(stub.calls[3].headers['x-mbx-apikey']).toBe('live-key-12345');

    const envDemoWithExtra = {
      ...envDemo,
      BINANCE_DEMO_API_KEY: 'unused-key',
      BINANCE_DEMO_API_SECRET: 'unused-secret',
    };
    const demoWithExtra = VenueTransport.fromEnv('demo', envDemoWithExtra, {
      fetchImpl: stub.fetchImpl,
      now,
    });
    expect(demoWithExtra).not.toBeNull();
    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({ status: 200, body: {} });
    await demoWithExtra!.request('GET', '/fapi/v1/account');
    expect(stub.calls[5].headers['x-mbx-apikey']).toBe('trial-key-12345');

    const envLiveWithExtra = {
      ...envLive,
      BINANCE_DEMO_API_KEY: 'unused-key',
      BINANCE_DEMO_API_SECRET: 'unused-secret',
    };
    const liveWithExtra = VenueTransport.fromEnv('live', envLiveWithExtra, {
      fetchImpl: stub.fetchImpl,
      now,
    });
    expect(liveWithExtra).not.toBeNull();
    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({ status: 200, body: {} });
    await liveWithExtra!.request('GET', '/fapi/v1/account');
    expect(stub.calls[7].headers['x-mbx-apikey']).toBe('live-key-12345');
  });

  it('7. fromEnv returns null when its own key or secret is missing or empty', () => {
    expect(VenueTransport.fromEnv('demo', {
      BINANCE_TRIAL_API_SECRET: 'trial-secret',
    })).toBeNull();
    expect(VenueTransport.fromEnv('demo', {
      BINANCE_TRIAL_API_KEY: '',
      BINANCE_TRIAL_API_SECRET: 'trial-secret',
    })).toBeNull();
    expect(VenueTransport.fromEnv('demo', {
      BINANCE_TRIAL_API_KEY: 'trial-key',
    })).toBeNull();
    expect(VenueTransport.fromEnv('demo', {
      BINANCE_TRIAL_API_KEY: 'trial-key',
      BINANCE_TRIAL_API_SECRET: '',
    })).toBeNull();

    expect(VenueTransport.fromEnv('live', {
      BINANCE_LIVE_API_SECRET: 'live-secret',
    })).toBeNull();
    expect(VenueTransport.fromEnv('live', {
      BINANCE_LIVE_API_KEY: '',
      BINANCE_LIVE_API_SECRET: 'live-secret',
    })).toBeNull();
    expect(VenueTransport.fromEnv('live', {
      BINANCE_LIVE_API_KEY: 'live-key',
    })).toBeNull();
    expect(VenueTransport.fromEnv('live', {
      BINANCE_LIVE_API_KEY: 'live-key',
      BINANCE_LIVE_API_SECRET: '',
    })).toBeNull();
  });

  it('8. fromEnv throws when the other venue\'s key or secret is present', () => {
    const demoBase = {
      BINANCE_TRIAL_API_KEY: 'trial-key',
      BINANCE_TRIAL_API_SECRET: 'trial-secret',
    };
    expect(() => VenueTransport.fromEnv('demo', {
      ...demoBase,
      BINANCE_LIVE_API_KEY: 'live-key',
    })).toThrow(VenueConfigError);
    expect(() => VenueTransport.fromEnv('demo', {
      ...demoBase,
      BINANCE_LIVE_API_SECRET: 'live-secret',
    })).toThrow(VenueConfigError);
    expect(() => VenueTransport.fromEnv('demo', {
      ...demoBase,
      BINANCE_LIVE_API_KEY: 'live-key',
      BINANCE_LIVE_API_SECRET: 'live-secret',
    })).toThrow(VenueConfigError);
    expect(() => VenueTransport.fromEnv('demo', {
      BINANCE_LIVE_API_KEY: 'live-key',
      BINANCE_LIVE_API_SECRET: 'live-secret',
    })).toThrow(VenueConfigError);

    try {
      VenueTransport.fromEnv('demo', {
        ...demoBase,
        BINANCE_LIVE_API_KEY: 'live-key',
      });
    } catch (err) {
      expect((err as Error).message).toBe('both venue key pairs are present');
    }

    const demoWithEmptyOther = VenueTransport.fromEnv('demo', {
      ...demoBase,
      BINANCE_LIVE_API_KEY: '',
      BINANCE_LIVE_API_SECRET: '',
    });
    expect(demoWithEmptyOther).not.toBeNull();

    const liveBase = {
      BINANCE_LIVE_API_KEY: 'live-key',
      BINANCE_LIVE_API_SECRET: 'live-secret',
    };
    expect(() => VenueTransport.fromEnv('live', {
      ...liveBase,
      BINANCE_TRIAL_API_KEY: 'trial-key',
    })).toThrow(VenueConfigError);
    expect(() => VenueTransport.fromEnv('live', {
      ...liveBase,
      BINANCE_TRIAL_API_SECRET: 'trial-secret',
    })).toThrow(VenueConfigError);
    expect(() => VenueTransport.fromEnv('live', {
      ...liveBase,
      BINANCE_TRIAL_API_KEY: 'trial-key',
      BINANCE_TRIAL_API_SECRET: 'trial-secret',
    })).toThrow(VenueConfigError);
    expect(() => VenueTransport.fromEnv('live', {
      BINANCE_TRIAL_API_KEY: 'trial-key',
      BINANCE_TRIAL_API_SECRET: 'trial-secret',
    })).toThrow(VenueConfigError);

    try {
      VenueTransport.fromEnv('live', {
        ...liveBase,
        BINANCE_TRIAL_API_KEY: 'trial-key',
      });
    } catch (err) {
      expect((err as Error).message).toBe('both venue key pairs are present');
    }

    const liveWithEmptyOther = VenueTransport.fromEnv('live', {
      ...liveBase,
      BINANCE_TRIAL_API_KEY: '',
      BINANCE_TRIAL_API_SECRET: '',
    });
    expect(liveWithEmptyOther).not.toBeNull();
  });

  it('9. fromEnv builds a read-only transport by default and passes writesEnabled through', () => {
    const env = {
      BINANCE_TRIAL_API_KEY: 'trial-key',
      BINANCE_TRIAL_API_SECRET: 'trial-secret',
    };
    const defaultTransport = VenueTransport.fromEnv('demo', env);
    expect(defaultTransport?.writesEnabled).toBe(false);

    const falseTransport = VenueTransport.fromEnv('demo', env, { writesEnabled: false });
    expect(falseTransport?.writesEnabled).toBe(false);

    const trueTransport = VenueTransport.fromEnv('demo', env, { writesEnabled: true });
    expect(trueTransport?.writesEnabled).toBe(true);
  });

  it('10. a signed request: parameters in order, timestamp with the offset, recvWindow, HMAC-SHA256 signature, key header', async () => {
    const stub = createFetchStub();
    const now = createNowStub(1_000_000);
    const key = 'test-key-10';
    const secret = 'test-secret-10';

    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: key,
      apiSecret: secret,
      fetchImpl: stub.fetchImpl,
      now,
    });

    stub.queue.push({ status: 200, body: { serverTime: 1_000_250 } });
    stub.queue.push({ status: 200, body: { orderId: 123 } });

    await transport.request('GET', '/fapi/v1/order', {
      symbol: 'BTCUSDT',
      origClientOrderId: 'le-abc',
    });

    expect(stub.calls.length).toBe(2);
    const orderCall = stub.calls[1];

    const expectedQueryWithoutSig =
      'symbol=BTCUSDT&origClientOrderId=le-abc&timestamp=1000250&recvWindow=5000';
    const expectedSig = createHmac('sha256', secret)
      .update(expectedQueryWithoutSig)
      .digest('hex');

    const expectedUrl = `https://demo-fapi.binance.com/fapi/v1/order?${expectedQueryWithoutSig}&signature=${expectedSig}`;
    expect(orderCall.url).toBe(expectedUrl);
    expect(orderCall.headers['x-mbx-apikey']).toBe(key);
    expect(orderCall.redirect).toBe('error');
  });

  it('11. an unsigned request carries no key header, no timestamp, no signature, and measures no clock', async () => {
    const stub = createFetchStub();
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
    });

    stub.queue.push({ status: 200, body: { timezone: 'UTC' } });
    await transport.request('GET', '/fapi/v1/exchangeInfo', undefined, { signed: false });

    expect(stub.calls.length).toBe(1);
    expect(stub.calls[0].url).toBe('https://demo-fapi.binance.com/fapi/v1/exchangeInfo');
    expect(stub.calls[0].headers['x-mbx-apikey']).toBeUndefined();
    expect(stub.calls[0].url.includes('timestamp')).toBe(false);
    expect(stub.calls[0].url.includes('signature')).toBe(false);
    expect(transport.clockOffsetMs()).toBeNull();
  });

  it('12. formatVenueNumber writes no exponent', async () => {
    expect(formatVenueNumber(1e-7)).toBe('0.0000001');
    expect(formatVenueNumber(0.1 + 0.2)).toBe('0.3');
    expect(formatVenueNumber(-0)).toBe('0');
    expect(formatVenueNumber(123456789)).toBe('123456789');
    expect(formatVenueNumber(0.000100)).toBe('0.0001');
    expect(formatVenueNumber(30)).toBe('30');

    expect(() => formatVenueNumber(NaN)).toThrow(RangeError);
    expect(() => formatVenueNumber(Infinity)).toThrow(RangeError);
    expect(() => formatVenueNumber(-Infinity)).toThrow(RangeError);
    expect(formatVenueNumber(1e15)).toBe('1000000000000000');

    const stub = createFetchStub();
    stub.queue.push({ status: 200, body: {} });
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
    });

    await transport.request('GET', '/fapi/v1/test', {
      quantity: 1e-7,
      leverage: 30,
      reduceOnly: true,
    }, { signed: false });

    expect(stub.calls.length).toBe(1);
    expect(stub.calls[0].url).toContain('quantity=0.0000001&leverage=30&reduceOnly=true');
  });

  it('13. a write on a read-only transport throws VenueWritesDisabledError and calls fetch zero times', async () => {
    const stub = createFetchStub();
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      writesEnabled: false,
      fetchImpl: stub.fetchImpl,
    });

    await expect(transport.request('POST', '/fapi/v1/order', { symbol: 'BTCUSDT' }, { write: true }))
      .rejects.toThrow(VenueWritesDisabledError);

    expect(stub.calls.length).toBe(0);
  });

  it('14. path guard: a path outside /fapi/ or with ?, #, whitespace or .. is a RangeError with no fetch', async () => {
    const stub = createFetchStub();
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
    });

    const badPaths = [
      '/api/v3/order',
      'fapi/v1/order',
      '/fapi/v1/order?x=1',
      '/fapi/v1/../../x',
      '/fapi/v1/or der',
      '/fapi/v1/order#a',
      'https://evil.example/fapi/v1/order',
    ];

    for (const bad of badPaths) {
      await expect(transport.request('GET', bad, undefined, { signed: false })).rejects.toThrow(RangeError);
    }

    expect(stub.calls.length).toBe(0);
  });

  it('15. the clock is measured once, reused, and measured again after CLOCK_MAX_AGE_MS', async () => {
    const stub = createFetchStub();
    const now = createNowStub(1_000_000);

    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });

    stub.queue.push({ status: 200, body: { serverTime: 1_000_100 } });
    stub.queue.push({ status: 200, body: { res: 'a' } });
    await transport.request('GET', '/fapi/v1/a');

    stub.queue.push({ status: 200, body: { res: 'b' } });
    await transport.request('GET', '/fapi/v1/b');

    expect(stub.calls.length).toBe(3);
    expect(stub.calls[0].url).toContain('/fapi/v1/time');
    expect(stub.calls[1].url).toContain('/fapi/v1/a');
    expect(stub.calls[2].url).toContain('/fapi/v1/b');

    now.advance(CLOCK_MAX_AGE_MS + 1);

    stub.queue.push({ status: 200, body: { serverTime: now() + 250 } });
    stub.queue.push({ status: 200, body: { res: 'c' } });
    await transport.request('GET', '/fapi/v1/c');

    expect(stub.calls.length).toBe(5);
    expect(stub.calls[3].url).toContain('/fapi/v1/time');
    expect(stub.calls[4].url).toContain('/fapi/v1/c');
    expect(stub.calls[4].url).toContain(`timestamp=${now() + 250}`);
  });

  it('16. syncClock stores serverTime minus the midpoint of the round trip', async () => {
    const stub = createFetchStub();
    let counter = 0;
    const now = () => {
      counter += 1;
      return counter === 1 ? 1000 : 1200;
    };

    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });

    stub.queue.push({ status: 200, body: { serverTime: 5100 } });
    const offset = await transport.syncClock();
    expect(offset).toBe(4000);
    expect(transport.clockOffsetMs()).toBe(4000);

    const badBodies = [
      {},
      { serverTime: 'x' },
      { serverTime: 0 },
      'text body',
    ];

    for (const bad of badBodies) {
      const badStub = createFetchStub();
      badStub.queue.push({ status: 200, body: bad });
      const t = new VenueTransport({
        venue: 'demo',
        apiKey: DEFAULT_API_KEY,
        apiSecret: DEFAULT_API_SECRET,
        fetchImpl: badStub.fetchImpl,
      });

      await expect(t.syncClock()).rejects.toSatisfy((err: unknown) => {
        expect(err).toBeInstanceOf(VenueError);
        const ve = err as VenueError;
        expect(ve.status).toBe(200);
        expect(ve.code).toBeNull();
        expect(ve.message).toBe('GET /fapi/v1/time returned no server time');
        return true;
      });
      expect(t.clockOffsetMs()).toBeNull();
    }
  });

  it('17. a write is not sent when the clock cannot be measured, a read uses an older offset or rethrows', async () => {
    // (a) fresh transport, time answer 500: write throws VenuePausedError reason 'clock'
    const stubA = createFetchStub();
    const nowA = createNowStub(1_000_000);
    const transportA = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      writesEnabled: true,
      fetchImpl: stubA.fetchImpl,
      now: nowA,
    });

    stubA.queue.push({ status: 500, body: 'server error' });
    await expect(transportA.request('POST', '/fapi/v1/order', {}, { write: true }))
      .rejects.toSatisfy((err: unknown) => {
        expect(err).toBeInstanceOf(VenuePausedError);
        const pe = err as VenuePausedError;
        expect(pe.reason).toBe('clock');
        expect(pe.until).toBe(nowA());
        expect(pe.message).toBe('POST /fapi/v1/order not sent: clock offset unknown');
        return true;
      });
    expect(stubA.calls.length).toBe(1);
    expect(stubA.calls[0].url).toContain('/fapi/v1/time');

    // (b) fresh transport, time answer 500: read rethrows VenueError status 500
    const stubB = createFetchStub();
    const transportB = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stubB.fetchImpl,
    });

    stubB.queue.push({ status: 500, body: 'internal error' });
    await expect(transportB.request('GET', '/fapi/v1/account'))
      .rejects.toSatisfy((err: unknown) => {
        expect(err).toBeInstanceOf(VenueError);
        expect((err as VenueError).status).toBe(500);
        return true;
      });
    expect(stubB.calls.length).toBe(1);

    // (c) offset measured, then stale by age, time answer 500: read uses old offset, write throws VenuePausedError
    const stubC = createFetchStub();
    const nowC = createNowStub(1_000_000);
    const transportC = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      writesEnabled: true,
      fetchImpl: stubC.fetchImpl,
      now: nowC,
    });

    stubC.queue.push({ status: 200, body: { serverTime: 1_000_300 } });
    stubC.queue.push({ status: 200, body: { ok: true } });
    await transportC.request('GET', '/fapi/v1/account');
    expect(transportC.clockOffsetMs()).toBe(300);

    nowC.advance(CLOCK_MAX_AGE_MS + 10);

    stubC.queue.push({ status: 500, body: 'server error' });
    stubC.queue.push({ status: 200, body: { ok: true } });
    await transportC.request('GET', '/fapi/v1/account');
    expect(stubC.calls[3].url).toContain(`timestamp=${nowC() + 300}`);

    stubC.queue.push({ status: 500, body: 'server error' });
    await expect(transportC.request('POST', '/fapi/v1/order', {}, { write: true }))
      .rejects.toSatisfy((err: unknown) => {
        expect(err).toBeInstanceOf(VenuePausedError);
        expect((err as VenuePausedError).reason).toBe('clock');
        return true;
      });
  });

  it('18. a write is not sent while the offset is beyond CLOCK_MAX_OFFSET_MS, a read is', async () => {
    expect(CLOCK_MAX_OFFSET_MS).toBe(1000);

    // offset +1001
    const stubPos = createFetchStub();
    const nowPos = createNowStub(1_000_000);
    const transportPos = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      writesEnabled: true,
      fetchImpl: stubPos.fetchImpl,
      now: nowPos,
    });

    stubPos.queue.push({ status: 200, body: { serverTime: 1_001_001 } });
    await expect(transportPos.request('POST', '/fapi/v1/order', {}, { write: true }))
      .rejects.toSatisfy((err: unknown) => {
        expect(err).toBeInstanceOf(VenuePausedError);
        const pe = err as VenuePausedError;
        expect(pe.reason).toBe('clock');
        expect(pe.message).toBe('POST /fapi/v1/order not sent: clock offset 1001 ms');
        return true;
      });
    expect(stubPos.calls.length).toBe(1);

    stubPos.queue.push({ status: 200, body: { success: true } });
    await transportPos.request('GET', '/fapi/v1/account');
    expect(stubPos.calls.length).toBe(2);
    expect(stubPos.calls[1].url).toContain('timestamp=1001001');

    // offset -1001
    const stubNeg = createFetchStub();
    const nowNeg = createNowStub(1_000_000);
    const transportNeg = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      writesEnabled: true,
      fetchImpl: stubNeg.fetchImpl,
      now: nowNeg,
    });

    stubNeg.queue.push({ status: 200, body: { serverTime: 998_999 } });
    await expect(transportNeg.request('POST', '/fapi/v1/order', {}, { write: true }))
      .rejects.toSatisfy((err: unknown) => {
        expect(err).toBeInstanceOf(VenuePausedError);
        const pe = err as VenuePausedError;
        expect(pe.reason).toBe('clock');
        expect(pe.message).toBe('POST /fapi/v1/order not sent: clock offset -1001 ms');
        return true;
      });
    expect(stubNeg.calls.length).toBe(1);

    stubNeg.queue.push({ status: 200, body: { success: true } });
    await transportNeg.request('GET', '/fapi/v1/account');
    expect(stubNeg.calls.length).toBe(2);
    expect(stubNeg.calls[1].url).toContain('timestamp=998999');

    // offset exactly +1000: write is sent
    const stubExact = createFetchStub();
    const nowExact = createNowStub(1_000_000);
    const transportExact = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      writesEnabled: true,
      fetchImpl: stubExact.fetchImpl,
      now: nowExact,
    });

    stubExact.queue.push({ status: 200, body: { serverTime: 1_001_000 } });
    stubExact.queue.push({ status: 200, body: { orderId: 789 } });
    await transportExact.request('POST', '/fapi/v1/order', {}, { write: true });
    expect(stubExact.calls.length).toBe(2);
    expect(stubExact.calls[1].url).toContain('/fapi/v1/order');
  });

  it('19. -1021 marks the clock stale and is thrown unchanged, with no repeat', async () => {
    const stub = createFetchStub();
    const now = createNowStub(1_000_000);
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });

    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({
      status: 400,
      body: { code: -1021, msg: 'Timestamp for this request is outside of the recvWindow.' },
    });

    await expect(transport.request('GET', '/fapi/v1/account')).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueError);
      const ve = err as VenueError;
      expect(ve.status).toBe(400);
      expect(ve.code).toBe(-1021);
      return true;
    });

    expect(stub.calls.length).toBe(2);

    stub.queue.push({ status: 200, body: { serverTime: 1_000_050 } });
    stub.queue.push({ status: 200, body: { account: 'ok' } });
    await transport.request('GET', '/fapi/v1/account');

    expect(stub.calls.length).toBe(4);
    expect(stub.calls[2].url).toContain('/fapi/v1/time');
    expect(stub.calls[3].url).toContain('/fapi/v1/account');
  });

  it('20. 429 pauses every request for Retry-After seconds, or 60 s without the header', async () => {
    const stub = createFetchStub();
    const now = createNowStub(1_000_000);
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      writesEnabled: true,
      fetchImpl: stub.fetchImpl,
      now,
    });

    stub.queue.push({
      status: 429,
      body: { code: -1003, msg: 'Way too many requests.' },
      headers: { 'retry-after': '7' },
    });

    await expect(transport.request('GET', '/fapi/v1/account', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueError);
      expect((err as VenueError).status).toBe(429);
      return true;
    });

    expect(transport.pause()).toEqual({
      reason: 'rate_limit',
      until: 1_007_000,
    });

    const callsBefore = stub.calls.length;

    await expect(transport.request('GET', '/fapi/v1/account')).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenuePausedError);
      expect((err as VenuePausedError).reason).toBe('rate_limit');
      return true;
    });

    await expect(transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenuePausedError);
      expect((err as VenuePausedError).reason).toBe('rate_limit');
      return true;
    });

    await expect(transport.request('POST', '/fapi/v1/order', {}, { write: true })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenuePausedError);
      expect((err as VenuePausedError).reason).toBe('rate_limit');
      return true;
    });

    await expect(transport.syncClock()).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenuePausedError);
      expect((err as VenuePausedError).reason).toBe('rate_limit');
      return true;
    });

    expect(stub.calls.length).toBe(callsBefore);

    now.set(1_007_000);
    expect(transport.pause()).toBeNull();

    stub.queue.push({ status: 200, body: { ping: 'ok' } });
    await transport.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    expect(stub.calls.length).toBe(callsBefore + 1);

    // Default pauses
    // Without header
    const tNoHeader = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });
    stub.queue.push({ status: 429, body: 'rate limited' });
    await expect(tNoHeader.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(tNoHeader.pause()).toEqual({ reason: 'rate_limit', until: now() + RATE_LIMIT_DEFAULT_PAUSE_MS });

    // With retry-after: 'abc'
    const tAbc = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });
    stub.queue.push({ status: 429, body: 'rate limited', headers: { 'retry-after': 'abc' } });
    await expect(tAbc.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(tAbc.pause()).toEqual({ reason: 'rate_limit', until: now() + 60_000 });

    // With retry-after: '0'
    const tZero = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });
    stub.queue.push({ status: 429, body: 'rate limited', headers: { 'retry-after': '0' } });
    await expect(tZero.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(tZero.pause()).toEqual({ reason: 'rate_limit', until: now() + 60_000 });
  });

  it('21. 418 pauses as banned for Retry-After or 600 s, and a later 429 never replaces or shortens it', async () => {
    // (a) 418 with retry-after: 99999 -> reason 'banned', until = now + 99_999_000 (a ban is not cut to one hour)
    // 418 without header -> now + 600_000
    const stub = createFetchStub();
    const now = createNowStub(1_000_000);

    const transportA = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });

    stub.queue.push({ status: 418, body: 'banned', headers: { 'retry-after': '99999' } });
    await expect(transportA.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(transportA.pause()).toEqual({ reason: 'banned', until: now() + 99_999_000 });

    const transportNoHeader = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });
    stub.queue.push({ status: 418, body: 'banned' });
    await expect(transportNoHeader.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(transportNoHeader.pause()).toEqual({ reason: 'banned', until: now() + BAN_DEFAULT_PAUSE_MS });

    // (b) Two requests in flight at once: resolve first with 418 and retry-after: 120, then second with 429 and retry-after: 5
    // pause() is still { reason: 'banned', until: now + 120_000 }
    type Resolver = (resp: Response) => void;
    const resolvers: Resolver[] = [];
    const manualFetch = vi.fn(() => new Promise<Response>((resolve) => {
      resolvers.push(resolve);
    })) as unknown as typeof fetch;

    const transportB = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: manualFetch,
      now,
    });

    const p1 = transportB.request('GET', '/fapi/v1/a', undefined, { signed: false }).catch((e) => e);
    const p2 = transportB.request('GET', '/fapi/v1/b', undefined, { signed: false }).catch((e) => e);

    const makeResp = (status: number, retryAfter: string) => ({
      status,
      headers: {
        get(name: string) {
          return name.toLowerCase() === 'retry-after' ? retryAfter : null;
        },
      },
      async text() {
        return '';
      },
    } as unknown as Response);

    resolvers[0](makeResp(418, '120'));
    await p1;
    expect(transportB.pause()).toEqual({ reason: 'banned', until: now() + 120_000 });

    resolvers[1](makeResp(429, '5'));
    await p2;
    expect(transportB.pause()).toEqual({ reason: 'banned', until: now() + 120_000 });

    // (c) Two requests in flight: resolve first with 429 and retry-after: 100, second with 429 and retry-after: 1
    // until stays now + 100_000
    resolvers.length = 0;
    const transportC = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: manualFetch,
      now,
    });

    const p3 = transportC.request('GET', '/fapi/v1/c', undefined, { signed: false }).catch((e) => e);
    const p4 = transportC.request('GET', '/fapi/v1/d', undefined, { signed: false }).catch((e) => e);

    resolvers[0](makeResp(429, '100'));
    await p3;
    expect(transportC.pause()).toEqual({ reason: 'rate_limit', until: now() + 100_000 });

    resolvers[1](makeResp(429, '1'));
    await p4;
    expect(transportC.pause()).toEqual({ reason: 'rate_limit', until: now() + 100_000 });

    // (d) After ban has ended, 429 with retry-after: 5 gives { reason: 'rate_limit', until: now + 5000 }
    // Two transports are independent
    now.set(1_000_000);
    const transportD = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });
    stub.queue.push({ status: 418, body: 'banned', headers: { 'retry-after': '10' } });
    await expect(transportD.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(transportD.pause()).toEqual({ reason: 'banned', until: 1_010_000 });

    now.set(1_010_000);
    expect(transportD.pause()).toBeNull();

    stub.queue.push({ status: 429, body: 'rate limited', headers: { 'retry-after': '5' } });
    await expect(transportD.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(transportD.pause()).toEqual({ reason: 'rate_limit', until: 1_015_000 });

    const transportIndependent = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });
    expect(transportIndependent.pause()).toBeNull();
  });

  it('22. the used weight header is stored when present and finite', async () => {
    const stub = createFetchStub();
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
    });

    expect(transport.usedWeight1m()).toBeNull();

    stub.queue.push({
      status: 200,
      body: {},
      headers: { 'x-mbx-used-weight-1m': '137' },
    });
    await transport.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    expect(transport.usedWeight1m()).toBe(137);

    stub.queue.push({ status: 200, body: {} });
    await transport.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    expect(transport.usedWeight1m()).toBe(137);

    const noHeadersFetch = vi.fn(async () => ({
      status: 200,
      async text() {
        return '{}';
      },
    })) as unknown as typeof fetch;

    const transportNoHeaders = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: noHeadersFetch,
    });
    await transportNoHeaders.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    expect(transportNoHeaders.usedWeight1m()).toBeNull();

    stub.queue.push({
      status: 200,
      body: {},
      headers: { 'x-mbx-used-weight-1m': 'abc' },
    });
    await transport.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    expect(transport.usedWeight1m()).toBe(137);
  });

  it('23. errors: a JSON error body gives its integer code and msg, a text 502 page gives code null and its first 200 characters, an empty body gives HTTP <status>, a string code is read as a number, a non-integer code is null', async () => {
    const stub = createFetchStub();
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
    });

    // 1. JSON error body gives integer code and msg on 400
    stub.queue.push({
      status: 400,
      body: { code: -2019, msg: 'Margin is insufficient.' },
    });
    await expect(transport.request('GET', '/fapi/v1/order', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueError);
      expect(err).not.toBeInstanceOf(VenueNetworkError);
      const ve = err as VenueError;
      expect(ve.status).toBe(400);
      expect(ve.code).toBe(-2019);
      expect(ve.message).toBe('GET /fapi/v1/order failed: Margin is insufficient.');
      return true;
    });

    // 2. 300-char HTML string on 502 gives code null and first 200 chars
    const html300 = '<!DOCTYPE html><html><body>' + 'x'.repeat(300) + '</body></html>';
    stub.queue.push({
      status: 502,
      body: html300,
    });
    await expect(transport.request('GET', '/fapi/v1/order', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueError);
      expect(err).not.toBeInstanceOf(VenueNetworkError);
      const ve = err as VenueError;
      expect(ve.status).toBe(502);
      expect(ve.code).toBeNull();
      expect(ve.message).toBe(`GET /fapi/v1/order failed: ${html300.slice(0, 200)}`);
      return true;
    });

    // 3. empty body on 504 gives HTTP 504
    stub.queue.push({
      status: 504,
      body: '',
    });
    await expect(transport.request('GET', '/fapi/v1/order', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueError);
      expect(err).not.toBeInstanceOf(VenueNetworkError);
      const ve = err as VenueError;
      expect(ve.status).toBe(504);
      expect(ve.code).toBeNull();
      expect(ve.message).toBe('GET /fapi/v1/order failed: HTTP 504');
      return true;
    });

    // 4. string code is read as a number
    stub.queue.push({
      status: 400,
      body: { code: '-2013', msg: 'Order does not exist.' },
    });
    await expect(transport.request('GET', '/fapi/v1/order', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueError);
      expect(err).not.toBeInstanceOf(VenueNetworkError);
      const ve = err as VenueError;
      expect(ve.status).toBe(400);
      expect(ve.code).toBe(-2013);
      expect(ve.message).toBe('GET /fapi/v1/order failed: Order does not exist.');
      return true;
    });

    // 5. non-integer code is null
    stub.queue.push({
      status: 400,
      body: { code: 'x', msg: 'm' },
    });
    await expect(transport.request('GET', '/fapi/v1/order', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueError);
      expect(err).not.toBeInstanceOf(VenueNetworkError);
      const ve = err as VenueError;
      expect(ve.status).toBe(400);
      expect(ve.code).toBeNull();
      expect(ve.message).toBe('GET /fapi/v1/order failed: m');
      return true;
    });
  });

  it('24. nothing secret in any error: the key, the secret and a signature echoed by the venue are redacted', async () => {
    const key = 'secret-api-key-xyz';
    const secret = 'secret-api-secret-123';
    const stub = createFetchStub();

    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: key,
      apiSecret: secret,
      fetchImpl: stub.fetchImpl,
    });

    stub.queue.push({
      status: 400,
      body: {
        code: -1100,
        msg: `Invalid request with key ${key} and secret ${secret} and signature=abcdef0123`,
      },
    });

    await expect(transport.request('GET', '/fapi/v1/order', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueError);
      const msg = (err as VenueError).message;
      expect(msg.includes(key)).toBe(false);
      expect(msg.includes(secret)).toBe(false);
      expect(msg.includes('abcdef0123')).toBe(false);
      expect(msg.includes('[redacted]')).toBe(true);
      return true;
    });

    expect(transport.redact('echo SIGNATURE=ABCDEF and done')).toBe('echo signature=[redacted] and done');

    const shortKeyTransport = new VenueTransport({
      venue: 'demo',
      apiKey: 'abcd',
      apiSecret: 'secret123',
    });
    expect(shortKeyTransport.redact('key is abcd here')).toBe('key is abcd here');

    const networkFailFetch = vi.fn(async () => {
      throw new Error(`Connection failed with secret ${secret}`);
    }) as unknown as typeof fetch;

    const networkTransport = new VenueTransport({
      venue: 'demo',
      apiKey: key,
      apiSecret: secret,
      fetchImpl: networkFailFetch,
    });

    await expect(networkTransport.request('GET', '/fapi/v1/order', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueNetworkError);
      const msg = (err as VenueNetworkError).message;
      expect(msg.includes(secret)).toBe(false);
      expect(msg.includes('[redacted]')).toBe(true);
      return true;
    });
  });

  it('25. timeout and network failure: VenueNetworkError with timedOut true and false, and the timer is cleared', async () => {
    vi.useFakeTimers();

    const hangingFetch = vi.fn((_url, options) => new Promise((_resolve, reject) => {
      options?.signal?.addEventListener('abort', () => {
        reject(new Error('aborted'));
      });
    })) as unknown as typeof fetch;

    const timeoutTransport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      timeoutMs: 1000,
      fetchImpl: hangingFetch,
    });

    const pendingReq = timeoutTransport.request('GET', '/fapi/v1/exchangeInfo', undefined, { signed: false });
    const timeoutAssertion = expect(pendingReq).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueNetworkError);
      const ne = err as VenueNetworkError;
      expect(ne.timedOut).toBe(true);
      expect(ne.message).toBe('GET /fapi/v1/exchangeInfo timed out after 1000 ms');
      return true;
    });

    await vi.advanceTimersByTimeAsync(1000);
    await timeoutAssertion;

    const failingFetch = vi.fn(async () => {
      throw new TypeError('fetch failed');
    }) as unknown as typeof fetch;

    const failingTransport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      timeoutMs: 1000,
      fetchImpl: failingFetch,
    });

    await expect(failingTransport.request('GET', '/fapi/v1/exchangeInfo', undefined, { signed: false })).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueNetworkError);
      const ne = err as VenueNetworkError;
      expect(ne.timedOut).toBe(false);
      expect(ne.message).toBe('GET /fapi/v1/exchangeInfo failed: fetch failed');
      return true;
    });

    // Check timer cleanup across success, venue error, and network error
    const stub = createFetchStub();
    const cleanTransport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      timeoutMs: 5000,
      fetchImpl: stub.fetchImpl,
    });

    // Success
    stub.queue.push({ status: 200, body: {} });
    await cleanTransport.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    expect(vi.getTimerCount()).toBe(0);

    // Venue error
    stub.queue.push({ status: 500, body: 'venue error' });
    await expect(cleanTransport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(vi.getTimerCount()).toBe(0);

    // Network error
    await expect(failingTransport.request('GET', '/fapi/v1/exchangeInfo', undefined, { signed: false })).rejects.toThrow(VenueNetworkError);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('26. review additions: a number on the venue grid is written exactly as it reads, with no binary noise and no exponent', () => {
    // 97123.4.toFixed(12) is '97123.399999999994': a price like that is off the tick and refused.
    expect(formatVenueNumber(97123.4)).toBe('97123.4');
    expect(formatVenueNumber(65000.1)).toBe('65000.1');
    expect(formatVenueNumber(0.07)).toBe('0.07');
    expect(formatVenueNumber(2.8)).toBe('2.8');
    expect(formatVenueNumber(581.94)).toBe('581.94');
    expect(formatVenueNumber(0.00001234)).toBe('0.00001234');
    expect(formatVenueNumber(1.5e-7)).toBe('0.00000015');
    expect(formatVenueNumber(1.25e-9)).toBe('0.00000000125');
    expect(formatVenueNumber(-1e-7)).toBe('-0.0000001');
    expect(formatVenueNumber(-2.5)).toBe('-2.5');
    expect(formatVenueNumber(0.1 * 3)).toBe('0.3');
    expect(formatVenueNumber(999999999999999)).toBe('999999999999999');
    expect(formatVenueNumber(1e-20)).toBe('0.00000000000000000001');
    for (const value of [97123.4, 65000.1, 0.07, 2.8, 581.94, 1.5e-7, 0.00001234]) {
      const text = formatVenueNumber(value);
      expect(text).not.toMatch(/e/i);
      expect(Number(text)).toBe(value);
    }
  });

  it('27. review additions: keys and values are encoded, so a value cannot add a parameter to a signed request', async () => {
    const stub = createFetchStub();
    const now = createNowStub(1_000_000);
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
    });

    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({ status: 200, body: {} });
    await transport.request('GET', '/fapi/v1/order', { symbol: 'BTCUSDT&reduceOnly=false', note: 'a b#c' });

    const url = stub.calls[1].url;
    const query = url.slice(url.indexOf('?') + 1);
    const beforeSignature = 'symbol=BTCUSDT%26reduceOnly%3Dfalse&note=a%20b%23c&timestamp=1000000&recvWindow=5000';
    const signature = createHmac('sha256', DEFAULT_API_SECRET).update(beforeSignature).digest('hex');
    expect(query).toBe(`${beforeSignature}&signature=${signature}`);
    // The venue reads exactly five parameters: the injected one never becomes its own.
    expect([...new URLSearchParams(query).keys()]).toEqual(['symbol', 'note', 'timestamp', 'recvWindow', 'signature']);
    expect(new URLSearchParams(query).get('symbol')).toBe('BTCUSDT&reduceOnly=false');

    // A parameter without a value is left out, never sent as the word "undefined" or "null".
    stub.queue.push({ status: 200, body: {} });
    await transport.request(
      'GET',
      '/fapi/v1/openOrders',
      { symbol: 'ETHUSDT', orderId: undefined as never, limit: null as never },
      { signed: false }
    );
    expect(stub.calls[2].url).toBe('https://demo-fapi.binance.com/fapi/v1/openOrders?symbol=ETHUSDT');
  });

  it('28. review additions: a response whose body never ends is a timeout, and its timer is cleared', async () => {
    vi.useFakeTimers();

    const stalledBodyFetch = vi.fn(async (_url: unknown, options?: RequestInit) => ({
      status: 200,
      headers: undefined,
      text: () =>
        new Promise<string>((_resolve, reject) => {
          options?.signal?.addEventListener('abort', () => reject(new Error('aborted')));
        }),
    })) as unknown as typeof fetch;

    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      timeoutMs: 1000,
      fetchImpl: stalledBodyFetch,
    });

    const pending = transport.request('GET', '/fapi/v1/exchangeInfo', undefined, { signed: false });
    const assertion = expect(pending).rejects.toSatisfy((err: unknown) => {
      expect(err).toBeInstanceOf(VenueNetworkError);
      expect((err as VenueNetworkError).timedOut).toBe(true);
      expect((err as VenueNetworkError).message).toBe('GET /fapi/v1/exchangeInfo timed out after 1000 ms');
      return true;
    });
    // The headers arrived at once: the timer must still be armed while the body is read.
    await vi.advanceTimersByTimeAsync(0);
    expect(vi.getTimerCount()).toBe(1);
    await vi.advanceTimersByTimeAsync(1000);
    await assertion;
    expect(vi.getTimerCount()).toBe(0);

    // A body read that fails without a timeout is a network error, not a timeout.
    const brokenBodyFetch = vi.fn(async () => ({
      status: 200,
      headers: undefined,
      text: async () => {
        throw new Error('socket closed');
      },
    })) as unknown as typeof fetch;
    const broken = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      timeoutMs: 1000,
      fetchImpl: brokenBodyFetch,
    });
    await expect(broken.request('GET', '/fapi/v1/exchangeInfo', undefined, { signed: false })).rejects.toSatisfy(
      (err: unknown) => {
        expect(err).toBeInstanceOf(VenueNetworkError);
        expect((err as VenueNetworkError).timedOut).toBe(false);
        expect((err as VenueNetworkError).message).toBe('GET /fapi/v1/exchangeInfo failed: socket closed');
        return true;
      }
    );
    expect(vi.getTimerCount()).toBe(0);
  });

  // ---- Review of 2026-11-21 (Opus). Each test below pins one finding. ----

  function build(over: Partial<ConstructorParameters<typeof VenueTransport>[0]> = {}) {
    const stub = createFetchStub();
    const now = createNowStub(1_000_000);
    const transport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: stub.fetchImpl,
      now,
      ...over,
    });
    return { stub, now, transport };
  }

  it('29. review: every POST and DELETE is a write whatever the caller says, and a write is always signed', async () => {
    const readOnly = build();
    // No options at all, write: false and write: undefined: none of them turns a POST into a read.
    for (const options of [undefined, {}, { write: false }, { write: undefined }, { signed: true }]) {
      await expect(
        readOnly.transport.request('POST', '/fapi/v1/order', { symbol: 'BTCUSDT' }, options)
      ).rejects.toBeInstanceOf(VenueWritesDisabledError);
      await expect(
        readOnly.transport.request('DELETE', '/fapi/v1/algoOrder', { algoId: 1 }, options)
      ).rejects.toBeInstanceOf(VenueWritesDisabledError);
    }
    // A GET marked as a write is refused too.
    await expect(
      readOnly.transport.request('GET', '/fapi/v1/order', { symbol: 'BTCUSDT' }, { write: true })
    ).rejects.toBeInstanceOf(VenueWritesDisabledError);
    // Nothing was fetched, not even the clock.
    expect(readOnly.stub.calls).toHaveLength(0);

    // With writes on, a POST without the flag still passes the write-only clock check.
    const writer = build({ writesEnabled: true });
    writer.stub.queue.push({ status: 200, body: { serverTime: 1_001_500 } });
    await expect(writer.transport.request('POST', '/fapi/v1/order', { symbol: 'BTCUSDT' })).rejects.toMatchObject({
      name: 'VenuePausedError',
      reason: 'clock',
    });
    expect(writer.stub.calls.map((c) => c.url)).toEqual(['https://demo-fapi.binance.com/fapi/v1/time']);

    // A write that asks to go unsigned is refused before anything is sent.
    const unsigned = build({ writesEnabled: true });
    await expect(
      unsigned.transport.request('POST', '/fapi/v1/order', { symbol: 'BTCUSDT' }, { signed: false })
    ).rejects.toBeInstanceOf(RangeError);
    await expect(
      unsigned.transport.request('DELETE', '/fapi/v1/allOpenOrders', { symbol: 'BTCUSDT' }, { signed: false, write: true })
    ).rejects.toBeInstanceOf(RangeError);
    expect(unsigned.stub.calls).toHaveLength(0);

    // writesEnabled is on only for the boolean true.
    expect(build({ writesEnabled: 'true' as never }).transport.writesEnabled).toBe(false);
    expect(build({ writesEnabled: 1 as never }).transport.writesEnabled).toBe(false);
  });

  it('30. review: a 429 or 418 answered to the automatic clock measurement stops the read that asked for it', async () => {
    for (const status of [418, 429]) {
      const { stub, now, transport } = build();
      stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
      stub.queue.push({ status: 200, body: [] });
      await transport.request('GET', '/fapi/v3/positionRisk');
      expect(stub.calls).toHaveLength(2);

      // The offset is old now, so the next signed read measures again, and that is answered with a ban.
      now.advance(CLOCK_MAX_AGE_MS + 1);
      stub.queue.push({ status, body: { code: -1003, msg: 'Too many requests' } });
      await expect(transport.request('GET', '/fapi/v3/positionRisk')).rejects.toMatchObject({
        name: 'VenuePausedError',
        reason: status === 418 ? 'banned' : 'rate_limit',
      });
      // One more call only: the time endpoint. The read itself was never sent.
      expect(stub.calls).toHaveLength(3);
      expect(stub.calls[2].url).toBe('https://demo-fapi.binance.com/fapi/v1/time');
      expect(transport.pause()).not.toBeNull();
      // And nothing else goes out during the pause.
      await expect(transport.request('GET', '/fapi/v3/positionRisk')).rejects.toBeInstanceOf(VenuePausedError);
      expect(stub.calls).toHaveLength(3);
    }
  });

  it('31. review: a ban lasts as long as the venue says, up to three days, by the header or by the message', async () => {
    // Three days by the header: not cut to an hour.
    const a = build();
    a.stub.queue.push({ status: 418, body: { code: -1003, msg: 'banned' }, headers: { 'retry-after': '259200' } });
    await expect(a.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(a.transport.pause()).toEqual({ reason: 'banned', until: 1_000_000 + 259_200_000 });
    expect(MAX_BAN_MS).toBe(259_200_000);

    // Longer than three days is cut to three days.
    const b = build();
    b.stub.queue.push({ status: 418, body: { code: -1003, msg: 'banned' }, headers: { 'retry-after': '400000' } });
    await expect(b.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(b.transport.pause()).toEqual({ reason: 'banned', until: 1_000_000 + MAX_BAN_MS });

    // No header: the end of the ban is read from the venue's message.
    const c = build({ now: createNowStub(1_699_999_000_000) });
    c.stub.queue.push({
      status: 418,
      body: { code: -1003, msg: 'Way too many requests; IP(1.2.3.4) banned until 1700000000000. Please use the websocket.' },
    });
    await expect(c.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(c.transport.pause()).toEqual({ reason: 'banned', until: 1_700_000_000_000 });

    // Header and message disagree: the later end wins.
    const d = build({ now: createNowStub(1_699_999_000_000) });
    d.stub.queue.push({
      status: 418,
      body: { code: -1003, msg: 'banned until 1700000000000' },
      headers: { 'retry-after': '5' },
    });
    await expect(d.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(d.transport.pause()).toEqual({ reason: 'banned', until: 1_700_000_000_000 });

    // The header is the later end this time: it wins over an earlier "banned until".
    const d2 = build({ now: createNowStub(1_699_999_990_000) });
    d2.stub.queue.push({
      status: 418,
      body: { code: -1003, msg: 'banned until 1700000000000' },
      headers: { 'retry-after': '600' },
    });
    await expect(d2.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(d2.transport.pause()).toEqual({ reason: 'banned', until: 1_699_999_990_000 + 600_000 });

    // A 3xx answer (a runtime that hands a redirect back instead of failing) is an error, never a success.
    const r = build();
    r.stub.queue.push({ status: 302, body: { ok: true } });
    await expect(r.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toMatchObject({
      name: 'VenueError',
      status: 302,
      code: null,
    });
    r.stub.queue.push({ status: 199, body: {} });
    await expect(r.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toMatchObject({
      status: 199,
    });

    // A "banned until" time in the past does not shorten the default.
    const e = build({ now: createNowStub(1_700_000_500_000) });
    e.stub.queue.push({ status: 418, body: { code: -1003, msg: 'banned until 1700000000000' } });
    await expect(e.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(e.transport.pause()).toEqual({ reason: 'banned', until: 1_700_000_500_000 + BAN_DEFAULT_PAUSE_MS });

    // A 429 is still cut to one hour.
    const f = build();
    f.stub.queue.push({ status: 429, body: { code: -1003, msg: 'slow down' }, headers: { 'retry-after': '99999' } });
    await expect(f.transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toThrow(VenueError);
    expect(f.transport.pause()).toEqual({ reason: 'rate_limit', until: 1_000_000 + MAX_PAUSE_MS });

    // pause() hands out a copy: changing it changes nothing.
    const copy = f.transport.pause()!;
    copy.until = 0;
    expect(f.transport.pause()).toEqual({ reason: 'rate_limit', until: 1_000_000 + MAX_PAUSE_MS });
  });

  it('32. review: venueOutcome tells not sent, refused and unknown apart, and the venue message is kept', async () => {
    expect(venueOutcome(new VenueWritesDisabledError('x'))).toBe('not_sent');
    expect(venueOutcome(new VenuePausedError('x', 'clock', 1))).toBe('not_sent');
    expect(venueOutcome(new RangeError('x'))).toBe('not_sent');

    expect(venueOutcome(new VenueError('x', 400, -2019))).toBe('refused');
    expect(venueOutcome(new VenueError('x', 400, -2021))).toBe('refused');
    expect(venueOutcome(new VenueError('x', 400, -1021))).toBe('refused');
    expect(venueOutcome(new VenueError('x', 429, -1003))).toBe('refused');
    expect(venueOutcome(new VenueError('x', 418, -1003))).toBe('refused');

    // The venue's own "I do not know" codes, a venue timeout, every 5xx, a 3xx and an unreadable 2xx.
    expect(OUTCOME_UNKNOWN_CODES).toEqual([-1000, -1001, -1006, -1007, -1008, -4116]);
    for (const code of OUTCOME_UNKNOWN_CODES) {
      expect(venueOutcome(new VenueError('x', 400, code))).toBe('unknown');
    }
    expect(venueOutcome(new VenueError('x', 408, -1007))).toBe('unknown');
    expect(venueOutcome(new VenueError('x', 408, -2019))).toBe('unknown');
    expect(venueOutcome(new VenueError('x', 500, -2019))).toBe('unknown');
    expect(venueOutcome(new VenueError('x', 503, null))).toBe('unknown');
    expect(venueOutcome(new VenueError('x', 302, null))).toBe('unknown');
    expect(venueOutcome(new VenueError('x', 200, null))).toBe('unknown');
    // A 4xx without a whole-number code is not the venue's refusal.
    expect(venueOutcome(new VenueError('x', 400, null))).toBe('unknown');
    expect(venueOutcome(new VenueError('x', 403, null))).toBe('unknown');
    expect(venueOutcome(new VenueError('x', 400, 1.5 as never))).toBe('unknown');
    expect(venueOutcome(new VenueNetworkError('x', true))).toBe('unknown');
    expect(venueOutcome(new VenueNetworkError('x', false))).toBe('unknown');
    expect(venueOutcome(new Error('x'))).toBe('unknown');
    expect(venueOutcome('x')).toBe('unknown');
    expect(venueOutcome(null)).toBe('unknown');
    expect(Object.isFrozen(OUTCOME_UNKNOWN_CODES)).toBe(true);

    // The message of the venue travels on the error, redacted, so the three 503 kinds can be told apart.
    const { stub, transport } = build();
    stub.queue.push({ status: 503, body: { code: -1000, msg: 'Unknown error, please check your request or try again later.' } });
    await expect(transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toMatchObject({
      status: 503,
      code: -1000,
      venueMsg: 'Unknown error, please check your request or try again later.',
    });
    stub.queue.push({ status: 503, body: 'Service Unavailable.' });
    await expect(transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toMatchObject({
      status: 503,
      code: null,
      venueMsg: null,
    });
    stub.queue.push({ status: 400, body: { code: -2019, msg: `margin ${DEFAULT_API_SECRET} short` } });
    await expect(transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toMatchObject({
      venueMsg: 'margin [redacted] short',
    });
  });

  it('33. review: the venue code is a whole number or a string of digits, never an array, a boolean or another notation', async () => {
    const cases: Array<[unknown, number | null]> = [
      [-2013, -2013],
      ['-2013', -2013],
      ['200', 200],
      [[-2013], null],
      [['-2013'], null],
      [true, null],
      [-2013.5, null],
      ['0x10', null],
      ['1e3', null],
      [' -2013', null],
      ['', null],
      [null, null],
      [{ valueOf: () => -2013 }, null],
    ];
    for (const [raw, expected] of cases) {
      const { stub, transport } = build();
      stub.queue.push({ status: 400, body: { code: raw, msg: 'm' } });
      await expect(transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toMatchObject({
        status: 400,
        code: expected,
      });
    }
    // An array body with a code property-like entry is no code either.
    const { stub, transport } = build();
    stub.queue.push({ status: 400, body: [{ code: -2013 }] });
    await expect(transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toMatchObject({
      code: null,
    });
  });

  it('34. review: a secret that straddles the 200 character cut of a text body is redacted whole', async () => {
    const longKey = 'K'.repeat(8) + 'abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ01';
    const { stub, transport } = build({ apiKey: longKey });
    stub.queue.push({ status: 400, body: 'X'.repeat(180) + longKey + ' tail' });
    let message = '';
    try {
      await transport.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    } catch (err) {
      message = (err as Error).message;
    }
    expect(message).toContain('[redacted]');
    // No run of the key survives, not even the 20 characters that fell before the cut.
    for (let i = 0; i + 8 <= longKey.length; i++) {
      expect(message).not.toContain(longKey.slice(i, i + 8));
    }
    // A long venue message is bounded.
    stub.queue.push({ status: 400, body: { code: -1100, msg: 'M'.repeat(5000) } });
    await expect(transport.request('GET', '/fapi/v1/ping', undefined, { signed: false })).rejects.toSatisfy(
      (err: unknown) => (err as VenueError).message.length < 400 && (err as VenueError).venueMsg!.length === 300
    );
  });

  it('35. review: the transport sets timestamp, recvWindow and signature itself, and calls only plain /fapi/v<n>/ paths', async () => {
    const { stub, transport } = build();
    expect(RESERVED_PARAMS).toEqual(['timestamp', 'recvWindow', 'signature']);
    for (const key of ['timestamp', 'recvWindow', 'signature']) {
      await expect(transport.request('GET', '/fapi/v1/order', { symbol: 'BTCUSDT', [key]: 60000 })).rejects.toBeInstanceOf(
        RangeError
      );
    }
    for (const path of [
      '/fapi/%2e%2e/sapi/v1/x',
      '/fapi/v1/%6frder',
      '/fapi/v1/order/',
      '/fapi/v1//order',
      '/fapi/v1/',
      '/fapi/v1',
      '/fapi/vx/order',
      '/fapi/v1/order;x',
      '/fapi/v1/order@evil.example',
      '/fapi/v1/order\\x',
      '/sapi/v1/order',
    ]) {
      await expect(transport.request('GET', path, undefined, { signed: false })).rejects.toBeInstanceOf(RangeError);
    }
    await expect(transport.request('PUT' as never, '/fapi/v1/order')).rejects.toBeInstanceOf(RangeError);
    await expect(transport.request('get' as never, '/fapi/v1/order')).rejects.toBeInstanceOf(RangeError);
    expect(stub.calls).toHaveLength(0);

    // The paths the client really uses pass.
    for (const path of ['/fapi/v1/ticker/bookTicker', '/fapi/v1/positionSide/dual', '/fapi/v3/positionRisk', '/fapi/v1/algoOrder']) {
      stub.queue.push({ status: 200, body: {} });
      await transport.request('GET', path, undefined, { signed: false });
    }
    expect(stub.calls).toHaveLength(4);
  });

  it('36. review: the venue, the host and the keys of a built transport cannot be changed or read from outside', async () => {
    const { stub, transport } = build();
    expect(Object.isFrozen(transport)).toBe(true);
    expect(() => {
      (transport as unknown as { venue: string }).venue = 'live';
    }).toThrow(TypeError);
    expect(() => {
      (transport as unknown as { writesEnabled: boolean }).writesEnabled = true;
    }).toThrow(TypeError);
    expect(transport.venue).toBe('demo');
    expect(transport.writesEnabled).toBe(false);

    stub.queue.push({ status: 200, body: {} });
    await transport.request('GET', '/fapi/v1/ping', undefined, { signed: false });
    expect(stub.calls[0].url).toBe('https://demo-fapi.binance.com/fapi/v1/ping');

    // The keys are in no property a caller, a logger or a serialiser can reach.
    const bag = transport as unknown as Record<string, unknown>;
    expect(bag.apiKey).toBeUndefined();
    expect(bag.apiSecret).toBeUndefined();
    const dumped = JSON.stringify(transport) + Object.keys(transport).join(',') + String(Object.values(transport));
    expect(dumped).not.toContain(DEFAULT_API_KEY);
    expect(dumped).not.toContain(DEFAULT_API_SECRET);
  });

  it('37. review: a number that does not survive 15 significant digits is refused, a whole number is written digit for digit', () => {
    for (const value of [123456789012345.6, 0.12345678901234568, 999999999999999.9, 1234567890.5, 5e-324, 1e-101, 0.1234567890123456]) {
      expect(() => formatVenueNumber(value)).toThrow(RangeError);
    }
    // Float noise of a few units in the last place is still cleaned.
    expect(formatVenueNumber(0.1 + 0.2)).toBe('0.3');
    expect(formatVenueNumber(0.1 * 3)).toBe('0.3');
    expect(formatVenueNumber(1.1 * 3)).toBe('3.3');
    // Whole numbers: a time in ms, an order id, a leverage.
    expect(formatVenueNumber(1_700_000_000_000)).toBe('1700000000000');
    // A whole number of 16 digits is written digit for digit: the venue's ids of conditional
    // orders are that long (this one was given by the demo venue on 2026-11-21).
    expect(formatVenueNumber(1000000296245676)).toBe('1000000296245676');
    expect(formatVenueNumber(8389765543210987)).toBe('8389765543210987');
    expect(formatVenueNumber(Number.MAX_SAFE_INTEGER)).toBe('9007199254740991');
    expect(formatVenueNumber(-Number.MAX_SAFE_INTEGER)).toBe('-9007199254740991');
    // Beyond the safe range a whole number has lost digits already and is refused.
    for (const value of [Number.MAX_SAFE_INTEGER + 1, 2 ** 53 + 2, 1e16, 1e21, -1e17]) {
      expect(() => formatVenueNumber(value)).toThrow(RangeError);
    }
    expect(formatVenueNumber(999_999_999_999_999)).toBe('999999999999999');
    expect(formatVenueNumber(30)).toBe('30');
    expect(formatVenueNumber(-7)).toBe('-7');
    // A fraction just below the bound keeps its decimals.
    expect(formatVenueNumber(999999999.5)).toBe('999999999.5');
    expect(formatVenueNumber(123456.123456)).toBe('123456.123456');
  });

  it('38. review: a clock measurement with a long round trip is not stored, and a local clock that stepped back is measured again', async () => {
    // Round trip of 2001 ms: too coarse, nothing stored, so a write is not sent.
    const slow = createFetchStub();
    let t = 1_000_000;
    let step = 0;
    const slowTransport = new VenueTransport({
      venue: 'demo',
      apiKey: DEFAULT_API_KEY,
      apiSecret: DEFAULT_API_SECRET,
      fetchImpl: slow.fetchImpl,
      writesEnabled: true,
      // Each reading of the clock moves it on, so the two readings around the fetch are apart.
      now: () => {
        const value = t;
        t += step;
        return value;
      },
    });
    step = CLOCK_MAX_ROUND_TRIP_MS + 1;
    slow.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    await expect(slowTransport.syncClock()).rejects.toMatchObject({ name: 'VenueError', status: 200, code: null });
    expect(slowTransport.clockOffsetMs()).toBeNull();

    step = 0;
    slow.queue.push({ status: 200, body: { serverTime: t } });
    expect(await slowTransport.syncClock()).toBe(0);
    expect(slowTransport.clockOffsetMs()).toBe(0);

    // The local clock steps back by an hour: the stored measurement is not trusted, the next signed request measures again.
    const { stub, now, transport } = build();
    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({ status: 200, body: [] });
    await transport.request('GET', '/fapi/v3/positionRisk');
    now.set(1_000_000 - 3_600_000);
    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({ status: 200, body: [] });
    await transport.request('GET', '/fapi/v3/positionRisk');
    expect(stub.calls.map((c) => c.url.split('?')[0])).toEqual([
      'https://demo-fapi.binance.com/fapi/v1/time',
      'https://demo-fapi.binance.com/fapi/v3/positionRisk',
      'https://demo-fapi.binance.com/fapi/v1/time',
      'https://demo-fapi.binance.com/fapi/v3/positionRisk',
    ]);
    expect(transport.clockOffsetMs()).toBe(3_600_000);
  });

  it('39. probe of 2026-11-21: a conditional order id of 16 digits reaches the venue digit for digit', async () => {
    // The demo venue numbers its conditional orders around 1.0e15. A cancel must carry that id unchanged.
    const { stub, transport } = build({ writesEnabled: true });
    stub.queue.push({ status: 200, body: { serverTime: 1_000_000 } });
    stub.queue.push({ status: 200, body: { algoId: 1000000296245676, code: '200', msg: 'success' } });
    await transport.request('DELETE', '/fapi/v1/algoOrder', { symbol: 'XRPUSDT', algoId: 1000000296245676 }, { write: true });
    const url = stub.calls[1].url;
    expect(url.startsWith('https://demo-fapi.binance.com/fapi/v1/algoOrder?symbol=XRPUSDT&algoId=1000000296245676&timestamp=')).toBe(true);
    expect(stub.calls[1].method).toBe('DELETE');
  });
});
