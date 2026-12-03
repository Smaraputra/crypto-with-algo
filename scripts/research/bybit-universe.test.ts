// @vitest-environment node
import { describe, expect, it } from 'vitest';

import {
  acceptUniverse,
  BYBIT_REST_BASE,
  fetchUniverse,
  INSTRUMENTS_LIMIT,
  instrumentsUrl,
  MAX_PAGES,
  parseInstrumentsPage,
  planShards,
  type FetchFn,
} from './bybit-universe';

const entry = (symbol: string, over: Record<string, unknown> = {}) => ({
  symbol,
  contractType: 'LinearPerpetual',
  status: 'Trading',
  quoteCoin: 'USDT',
  settleCoin: 'USDT',
  ...over,
});

const page = (list: unknown[], nextPageCursor = '') =>
  JSON.stringify({
    retCode: 0,
    retMsg: 'OK',
    result: { category: 'linear', list, nextPageCursor },
    time: 1735809771618,
  });

describe('instrumentsUrl', () => {
  it('builds the base URL for null or empty cursor and preserves encoded cursors', () => {
    const base = `${BYBIT_REST_BASE}/v5/market/instruments-info?category=linear&status=Trading&limit=${INSTRUMENTS_LIMIT}`;
    expect(base).toBe('https://api.bybit.com/v5/market/instruments-info?category=linear&status=Trading&limit=1000');
    expect(instrumentsUrl(null)).toBe(base);
    expect(instrumentsUrl('')).toBe(base);
    expect(instrumentsUrl('first%3DBIOUSDT%26last%3DBIOUSDT')).toBe(
      `${base}&cursor=first%3DBIOUSDT%26last%3DBIOUSDT`
    );
    expect(instrumentsUrl('a=b&c')).toBe(`${base}&cursor=a%3Db%26c`);
  });
});

describe('parseInstrumentsPage', () => {
  it('filters entries by contractType, status, quoteCoin, settleCoin, symbol type, and symbol pattern', () => {
    const body = page(
      [
        entry('BTCUSDT'),
        entry('ETHUSDT', { contractType: 'LinearFutures' }),
        entry('SOLUSDT', { status: 'PreLaunch' }),
        entry('XRPUSDC', { quoteCoin: 'USDC' }),
        entry('ADAUSDT', { settleCoin: 'USDC' }),
        entry('DOGEUSDT', { symbol: 123 }),
        null,
        'bad-entry',
        entry('btc-usdt'),
      ],
      'next-cur'
    );

    const parsed = parseInstrumentsPage(body);
    expect(parsed).toEqual({
      symbols: ['BTCUSDT'],
      rejected: ['btc-usdt'],
      listed: 9,
      nextCursor: 'next-cur',
    });
  });

  it('returns null for malformed responses and treats missing nextPageCursor as empty string', () => {
    expect(parseInstrumentsPage('')).toBeNull();
    expect(parseInstrumentsPage('x')).toBeNull();
    expect(parseInstrumentsPage('[]')).toBeNull();
    expect(
      parseInstrumentsPage(
        JSON.stringify({ retCode: 10001, retMsg: 'ERR', result: { list: [], nextPageCursor: '' } })
      )
    ).toBeNull();
    expect(parseInstrumentsPage(JSON.stringify({ retCode: 0, retMsg: 'OK' }))).toBeNull();
    expect(
      parseInstrumentsPage(
        JSON.stringify({ retCode: 0, retMsg: 'OK', result: { list: {}, nextPageCursor: '' } })
      )
    ).toBeNull();
    expect(
      parseInstrumentsPage(
        JSON.stringify({ retCode: 0, retMsg: 'OK', result: { list: [], nextPageCursor: 5 } })
      )
    ).toBeNull();

    const missingCursor = JSON.stringify({
      retCode: 0,
      retMsg: 'OK',
      result: { category: 'linear', list: [entry('BTCUSDT')] },
      time: 1735809771618,
    });
    expect(parseInstrumentsPage(missingCursor)).toEqual({
      symbols: ['BTCUSDT'],
      rejected: [],
      listed: 1,
      nextCursor: '',
    });
  });
});

describe('fetchUniverse', () => {
  it('fetches paginated pages, keeps cursor unchanged, records raw pages, and sorts/deduplicates symbols', async () => {
    const cursor = 'first%3DBIOUSDT%26last%3DBIOUSDT';
    const body1 = page([entry('ETHUSDT'), entry('BTCUSDT')], cursor);
    const body2 = page([entry('SOLUSDT'), entry('BTCUSDT')], '');
    const seenCalls: Array<{ url: string; signal: AbortSignal }> = [];
    const responses = [
      { status: 200, text: async () => body1 },
      { status: 200, text: async () => body2 },
    ];

    const fakeFetch: FetchFn = async (url, init) => {
      seenCalls.push({ url, signal: init.signal });
      const next = responses.shift();
      if (!next) throw new Error('unexpected call');
      return next;
    };

    let tick = 1000;
    const result = await fetchUniverse(fakeFetch, () => {
      tick += 500;
      return tick;
    });

    const url1 = instrumentsUrl(null);
    const url2 = `${url1}&cursor=${cursor}`;
    expect(seenCalls.map((c) => c.url)).toEqual([url1, url2]);
    for (const call of seenCalls) {
      expect(call.signal).toBeInstanceOf(AbortSignal);
    }

    expect(result).toEqual({
      ok: true,
      symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'],
      rejected: [],
      pages: [
        { t: 1500, url: url1, status: 200, body: body1 },
        { t: 2000, url: url2, status: 200, body: body2 },
      ],
    });
  });

  it('fails with http 403 and 1 page when page 1 returns status 403', async () => {
    const fakeFetch: FetchFn = async () => ({
      status: 403,
      text: async () => 'forbidden',
    });

    const result = await fetchUniverse(fakeFetch, () => 100);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.error).toBe('http 403');
      expect(result.pages).toHaveLength(1);
    }
  });

  it('fails with network: boom and 1 page when page 2 throws', async () => {
    let call = 0;
    const fakeFetch: FetchFn = async () => {
      call += 1;
      if (call === 1) {
        return { status: 200, text: async () => page([entry('BTCUSDT')], 'cur1') };
      }
      throw new Error('boom');
    };

    const result = await fetchUniverse(fakeFetch, () => 100);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.error).toBe('network: boom');
      expect(result.pages).toHaveLength(1);
    }
  });

  it('fails with invalid page and 1 page when body is invalid', async () => {
    const fakeFetch: FetchFn = async () => ({
      status: 200,
      text: async () => 'not-json',
    });

    const result = await fetchUniverse(fakeFetch, () => 100);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.error).toBe('invalid page');
      expect(result.pages).toHaveLength(1);
    }
  });

  it('fails with repeated cursor and 2 pages when a cursor repeats', async () => {
    let call = 0;
    const fakeFetch: FetchFn = async () => {
      call += 1;
      return {
        status: 200,
        text: async () => page([entry(`SYM${call}USDT`)], 'same-cursor'),
      };
    };

    const result = await fetchUniverse(fakeFetch, () => 100);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.error).toBe('repeated cursor');
      expect(result.pages).toHaveLength(2);
    }
  });

  it('fails with too many pages and 20 pages when cursors never end', async () => {
    let call = 0;
    const fakeFetch: FetchFn = async () => {
      call += 1;
      return {
        status: 200,
        text: async () => page([entry(`SYM${call}USDT`)], `cursor-${call}`),
      };
    };

    const result = await fetchUniverse(fakeFetch, () => 100);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.error).toBe('too many pages');
      expect(result.pages).toHaveLength(MAX_PAGES);
      expect(result.pages).toHaveLength(20);
    }
  });

  it('fails with empty list when no symbol is selected across all pages', async () => {
    const fakeFetch: FetchFn = async () => ({
      status: 200,
      text: async () => page([entry('ETHUSDT', { contractType: 'LinearFutures' })], ''),
    });

    const result = await fetchUniverse(fakeFetch, () => 100);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.error).toBe('empty list');
      expect(result.pages).toHaveLength(1);
    }
  });
});

describe('acceptUniverse', () => {
  it('enforces non-empty list and minimum kept share', () => {
    expect(acceptUniverse([], [])).toEqual({ accepted: false, reason: 'empty list' });
    expect(acceptUniverse([], ['A'])).toEqual({ accepted: true });

    const prev10 = ['S1', 'S2', 'S3', 'S4', 'S5', 'S6', 'S7', 'S8', 'S9', 'S10'];
    expect(acceptUniverse(prev10, ['S1', 'S2', 'S3', 'S4', 'S5'])).toEqual({ accepted: true });
    expect(acceptUniverse(prev10, ['S1', 'S2', 'S3', 'S4'])).toEqual({
      accepted: false,
      reason: 'list shrank from 10 to 4',
    });
  });
});

describe('planShards', () => {
  it('builds initial shards of maxPerShard in sorted order from empty existing shards', () => {
    const plan = planShards(['G', 'B', 'E', 'A', 'F', 'D', 'C'], [], 3);
    expect(plan).toEqual({
      shards: [
        ['A', 'B', 'C'],
        ['D', 'E', 'F'],
        ['G'],
      ],
      added: ['A', 'B', 'C', 'D', 'E', 'F', 'G'],
      removed: [],
    });
  });

  it('keeps surviving symbols in place, fills lowest shard with room first, and appends new shards when full', () => {
    const existing = [
      ['B', 'C', 'D'],
      ['E', 'F', 'G'],
    ];
    const symbols = ['B', 'D', 'E', 'F', 'G', 'Z', 'A', 'H'];
    const plan = planShards(symbols, existing, 3);
    expect(plan).toEqual({
      shards: [
        ['B', 'D', 'A'],
        ['E', 'F', 'G'],
        ['H', 'Z'],
      ],
      added: ['A', 'H', 'Z'],
      removed: ['C'],
    });
  });

  it('leaves an empty array at the shard index when all its symbols are removed', () => {
    const existing = [['A', 'B'], ['C', 'D'], ['E']];
    const plan = planShards(['A', 'B', 'E'], existing, 2);
    expect(plan).toEqual({
      shards: [['A', 'B'], [], ['E']],
      added: [],
      removed: ['C', 'D'],
    });
  });

  it('keeps a duplicate symbol across two existing shards only in the first', () => {
    const existing = [['A', 'B'], ['B', 'C']];
    const plan = planShards(['A', 'B', 'C'], existing, 3);
    expect(plan).toEqual({
      shards: [['A', 'B'], ['C']],
      added: [],
      removed: [],
    });
  });

  it('does not mutate input arrays', () => {
    const symbols = ['C', 'A', 'B'];
    const existing = [['B', 'D'], ['E']];
    const symbolsCopy = [...symbols];
    const existingCopy = existing.map((s) => [...s]);

    planShards(symbols, existing, 2);

    expect(symbols).toEqual(symbolsCopy);
    expect(existing).toEqual(existingCopy);
  });

  it('throws when maxPerShard is not a positive whole number', () => {
    expect(() => planShards(['A'], [], 0)).toThrow('maxPerShard must be a positive whole number');
    expect(() => planShards(['A'], [], 1.5)).toThrow('maxPerShard must be a positive whole number');
  });
});
