// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { VenueParam } from '@/lib/execution/binance-venue-core';
import type { VenueRequester } from '@/lib/execution/binance-venue-reads';
import { PROBE_LEVERAGE, PROBE_MAX_NOTIONAL, PROBE_VENUE, parseProbeArgs, runProbe, scrub } from './venue-probe';

interface Call {
  method: string;
  path: string;
  params?: Record<string, VenueParam>;
  options?: { signed?: boolean; write?: boolean };
}

/** A venue that answers reads from a table and records every call. */
function stubVenue(venue: 'demo' | 'live', over: Record<string, unknown> = {}) {
  const calls: Call[] = [];
  const answers: Record<string, unknown> = {
    'GET /fapi/v2/account': {
      canTrade: true,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: '5000',
      totalMarginBalance: '5000',
      availableBalance: '5000',
    },
    'GET /fapi/v3/balance': [{ accountAlias: 'SECRETALIAS', asset: 'USDT', balance: '5000', availableBalance: '5000' }],
    'GET /fapi/v1/positionSide/dual': { dualSidePosition: false },
    'GET /fapi/v1/symbolConfig': [{ symbol: 'XRPUSDT', marginType: 'ISOLATED', leverage: 5, maxNotionalValue: '250000' }],
    'GET /fapi/v1/leverageBracket': [
      { symbol: 'XRPUSDT', brackets: [{ bracket: 1, initialLeverage: 75, notionalFloor: 0, notionalCap: 10000, maintMarginRatio: 0.005, cum: 0 }] },
    ],
    'GET /fapi/v1/exchangeInfo': {
      symbols: ['XRPUSDT', 'ADAUSDT'].map((symbol) => ({
        symbol,
        status: 'TRADING',
        contractType: 'PERPETUAL',
        filters: [
          { filterType: 'LOT_SIZE', stepSize: '0.1', minQty: '0.1' },
          { filterType: 'MIN_NOTIONAL', notional: '5' },
          { filterType: 'PRICE_FILTER', tickSize: '0.0001' },
        ],
      })),
    },
    'GET /fapi/v1/ticker/bookTicker': { bidPrice: '2.0000', askPrice: '2.0001', time: 1 },
    'GET /fapi/v3/positionRisk': [],
    'GET /fapi/v1/openOrders': [],
    'GET /fapi/v1/openAlgoOrders': [],
    ...over,
  };
  const requester: VenueRequester = {
    venue,
    async request<T>(
      method: 'GET' | 'POST' | 'DELETE',
      path: string,
      params?: Record<string, VenueParam>,
      options?: { signed?: boolean; write?: boolean }
    ): Promise<T> {
      calls.push({ method, path, params, options });
      const key = `${method} ${path}`;
      if (key in answers) {
        return answers[key] as T;
      }
      throw new Error(`no answer for ${key}`);
    },
  };
  return { requester, calls };
}

function harness(venue: 'demo' | 'live', argv: string[], over: Record<string, unknown> = {}) {
  const { requester, calls } = stubVenue(venue, over);
  const lines: Array<Record<string, unknown>> = [];
  let clock = 1_000_000;
  const run = () =>
    runProbe({
      requester,
      args: parseProbeArgs(argv),
      log: (line) => lines.push(line),
      sleep: async (ms) => {
        clock += ms;
      },
      now: () => clock,
    });
  return { run, calls, lines };
}

describe('venue probe', () => {
  it('1. the venue is the constant demo, and the probe limits are small', () => {
    expect(PROBE_VENUE).toBe('demo');
    expect(PROBE_LEVERAGE).toBe(5);
    expect(PROBE_MAX_NOTIONAL).toBe(60);
  });

  it('2. arguments: defaults, --execute, symbols, and everything else is refused', () => {
    expect(parseProbeArgs([])).toEqual({ execute: false, triggerOnly: false, symbol: 'XRPUSDT', other: 'ADAUSDT' });
    expect(parseProbeArgs(['--execute'])).toEqual({ execute: true, triggerOnly: false, symbol: 'XRPUSDT', other: 'ADAUSDT' });
    expect(parseProbeArgs(['--execute', '--trigger-only'])).toEqual({ execute: true, triggerOnly: true, symbol: 'XRPUSDT', other: 'ADAUSDT' });
    expect(parseProbeArgs(['--symbol', 'DOGEUSDT', '--other', 'XRPUSDT'])).toEqual({
      execute: false,
      triggerOnly: false,
      symbol: 'DOGEUSDT',
      other: 'XRPUSDT',
    });
    for (const argv of [
      ['--venue', 'live'],
      ['--live'],
      ['live'],
      ['--symbol'],
      ['--symbol', 'xrpusdt'],
      ['--symbol', 'XRP/USDT'],
      ['--symbol', 'ADAUSDT'],
      ['--execute=true'],
      ['-e'],
    ]) {
      expect(() => parseProbeArgs(argv)).toThrow(RangeError);
    }
  });

  it('3. scrub removes the account alias at any depth and changes nothing else', () => {
    expect(scrub([{ accountAlias: 'x', asset: 'USDT', nested: { accountAlias: 'y', a: [1, { accountAlias: 'z', b: 2 }] } }])).toEqual([
      { asset: 'USDT', nested: { a: [1, { b: 2 }] } },
    ]);
    expect(scrub(null)).toBeNull();
    expect(scrub('text')).toBe('text');
  });

  it('4. a requester of the live venue is refused before any request', async () => {
    const h = harness('live', ['--execute']);
    expect(await h.run()).toBe(2);
    expect(h.calls).toHaveLength(0);
  });

  it('5. without --execute the probe only reads: no POST, no DELETE, no write flag', async () => {
    const h = harness('demo', []);
    expect(await h.run()).toBe(0);
    expect(h.calls.length).toBeGreaterThan(8);
    expect(h.calls.every((c) => c.method === 'GET')).toBe(true);
    expect(h.calls.some((c) => c.options?.write === true)).toBe(false);
    // The account alias never reaches a printed line.
    expect(JSON.stringify(h.lines)).not.toContain('SECRETALIAS');
  });

  it('6. with --execute an account that holds a position, an order or an algo order gets no write at all', async () => {
    const dirty: Array<Record<string, unknown>> = [
      { 'GET /fapi/v3/positionRisk': [{ symbol: 'BTCUSDT', positionAmt: '0.01', entryPrice: '97000' }] },
      {
        'GET /fapi/v1/openOrders': [
          { orderId: 1, clientOrderId: 'x', symbol: 'BTCUSDT', status: 'NEW', side: 'BUY', type: 'LIMIT', origQty: '1', executedQty: '0' },
        ],
      },
      { 'GET /fapi/v1/openAlgoOrders': [{ algoId: 9, symbol: 'BTCUSDT', clientAlgoId: 'y', side: 'SELL', type: 'STOP_MARKET' }] },
    ];
    for (const over of dirty) {
      const h = harness('demo', ['--execute'], over);
      expect(await h.run()).toBe(3);
      expect(h.calls.every((c) => c.method === 'GET')).toBe(true);
    }
    // Hedge mode stops it too.
    const hedge = harness('demo', ['--execute'], { 'GET /fapi/v1/positionSide/dual': { dualSidePosition: true } });
    expect(await hedge.run()).toBe(3);
    expect(hedge.calls.every((c) => c.method === 'GET')).toBe(true);
  });

  it('7. with --execute on a clean account the first writes are isolated margin and leverage 5, and a refused leverage sends no order', async () => {
    // The stub has no answer for any POST: every write throws, as an unreachable venue would.
    const h = harness('demo', ['--execute']);
    expect(await h.run()).toBe(1);
    const writes = h.calls.filter((c) => c.method !== 'GET');
    expect(writes.map((c) => `${c.method} ${c.path}`)).toEqual([
      'POST /fapi/v1/marginType',
      'POST /fapi/v1/marginType',
      'POST /fapi/v1/leverage',
    ]);
    expect(writes[2].params).toEqual({ symbol: 'XRPUSDT', leverage: 5 });
    expect(writes.every((c) => c.options?.write === true)).toBe(true);
    // No order endpoint was ever called.
    expect(h.calls.some((c) => c.path === '/fapi/v1/order' && c.method === 'POST')).toBe(false);
    expect(h.calls.some((c) => c.path === '/fapi/v1/algoOrder' && c.method === 'POST')).toBe(false);
  });

  it('8. the planned quantity stays between the minimum notional and the probe limit', async () => {
    // A coin whose minimum notional alone is above the probe limit is not traded.
    const big = harness('demo', ['--execute'], {
      'GET /fapi/v1/exchangeInfo': {
        symbols: [
          {
            symbol: 'XRPUSDT',
            status: 'TRADING',
            contractType: 'PERPETUAL',
            filters: [
              { filterType: 'LOT_SIZE', stepSize: '0.1', minQty: '0.1' },
              { filterType: 'MIN_NOTIONAL', notional: '100' },
              { filterType: 'PRICE_FILTER', tickSize: '0.0001' },
            ],
          },
        ],
      },
    });
    expect(await big.run()).toBe(1);
    expect(big.calls.every((c) => c.method === 'GET')).toBe(true);
    // The normal case plans 8 USDT at an ask of 2.0001: 3.9 coins (rounded down to the step).
    const normal = harness('demo', ['--execute']);
    await normal.run();
    const plan = normal.lines.find((l) => l.step === 'plan');
    expect(plan).toMatchObject({ qty: 3.9, leverage: 5 });
  });
});
