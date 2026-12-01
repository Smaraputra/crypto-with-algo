// @vitest-environment node
import { mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  collectSnapshot,
  exitCodeFor,
  KALSHI_MAX_PAGES,
  KALSHI_SERIES,
  kalshiMarketsUrl,
  main,
  MAX_RUN_MS,
  parseArgs,
  parseKalshiPage,
  parsePolymarketPage,
  PM_MAX_PAGES,
  POLYMARKET_QUERIES,
  POLYMARKET_UPDOWN_TAG_ID,
  polymarketEventsUrl,
  SCHEMA_VERSION,
  SNAPSHOT_FOLDER,
  snapshotRelPath,
  writeSnapshot,
  type CallRecord,
  type JsonClient,
  type PredictionManifest,
  type SourceCounts,
} from './prediction-recorder';

const pmFull = {"id":"616902","question":"Will no Fed rate cuts happen in 2026?","conditionId":"0xd4e77ba6f29fc093509d24f508631abd445ecf506bbdc9c4c80e60256a318527","slug":"will-no-fed-rate-cuts-happen-in-2026","groupItemTitle":"0 (0 bps)","bestBid":0.988,"bestAsk":0.99,"lastTradePrice":0.991,"volume":"9937353.520819","volumeNum":9937353.520819,"endDate":"2027-01-01T04:59:00Z","active":true,"closed":false,"outcomes":"[\"Yes\", \"No\"]","outcomePrices":"[\"0.989\", \"0.011\"]"};
const pmBare = {"id":"7085134","question":"Will Bitcoin be the best performing coin the week of November 30?","conditionId":"0xcb3688958cad224c06afb9501669c28f5d50389050bb6c92a6355d9bc2e4dc58","slug":"will-bitcoin-be-the-best-performing-coin-the-week-of-november-30-2026","groupItemTitle":"Bitcoin (BTC)","bestAsk":0.99,"endDate":"2026-12-07T00:00:00Z","active":true,"closed":false,"outcomes":"[\"Yes\", \"No\"]","outcomePrices":"[\"0.495\", \"0.505\"]"};
const pmEvent = {"id":"51456","slug":"how-many-fed-rate-cuts-in-2026","title":"How many Fed rate cuts in 2026?","endDate":"2027-01-01T04:59:00Z","active":true,"closed":false,"tags":[{"id":"100196","slug":"fed-rates"}],"markets":[pmFull]};
const kalshiMarket = {"ticker":"KXFEDDECISION-28JAN-H26","event_ticker":"KXFEDDECISION-28JAN","title":"Will the Federal Reserve Hike rates by >25bps at their January 2028 meeting?","yes_sub_title":"Hike >25bps","yes_bid_dollars":"0.0300","yes_ask_dollars":"0.1400","last_price_dollars":"0.0800","volume_fp":"3202.65","volume_24h_fp":"0.00","open_interest_fp":"1572.69","close_time":"2028-01-26T18:59:00Z","expected_expiration_time":"2028-01-26T19:05:00Z","status":"active","strike_type":"custom","result":""};
const kalshiBody = { markets: [kalshiMarket], cursor: '' };

type FakeResponse = { data: unknown; error: { call: string; status: number | string } | null };

function makeFakeClient(handler: (url: string) => FakeResponse): JsonClient & { urls: string[] } {
  const urls: string[] = [];
  return {
    urls,
    async requestJson(url: string): Promise<FakeResponse> {
      urls.push(url);
      return handler(url);
    },
  };
}

const tempDirs: string[] = [];

function makeTempDir(): string {
  const dir = mkdtempSync(join(tmpdir(), 'prediction-rec-'));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir) {
      rmSync(dir, { recursive: true, force: true });
    }
  }
  vi.restoreAllMocks();
});

function steppingClock(start: number, step: number): () => number {
  let clock = start;
  return () => {
    const current = clock;
    clock += step;
    return current;
  };
}

function readSnapshot(path: string): unknown[] {
  const text = gunzipSync(readFileSync(path)).toString('utf8');
  expect(text.endsWith('\n')).toBe(true);
  return text
    .slice(0, -1)
    .split('\n')
    .map((line) => JSON.parse(line) as unknown);
}

function snapshotFiles(outDir: string): string[] {
  const root = join(outDir, SNAPSHOT_FOLDER);
  const files: string[] = [];
  for (const dateDir of readdirSync(root)) {
    for (const file of readdirSync(join(root, dateDir))) files.push(join(root, dateDir, file));
  }
  return files;
}

function makePmEvent(eventId: string, marketId: string, extra: Record<string, unknown> = {}) {
  return {
    ...pmEvent,
    id: eventId,
    markets: [{ ...pmFull, id: marketId, ...extra }],
  };
}

function makeKalshiMarket(series: string, suffix: string, extra: Record<string, unknown> = {}) {
  return {
    ...kalshiMarket,
    ticker: `${series}-${suffix}`,
    event_ticker: `${series}-EVT`,
    ...extra,
  };
}

function happyHandler(url: string): FakeResponse {
  const u = new URL(url);
  if (u.hostname === 'gamma-api.polymarket.com') {
    const tag = u.searchParams.get('tag_slug') ?? '';
    const offset = Number(u.searchParams.get('offset') ?? '0');
    if (offset > 0) return { data: [], error: null };
    return { data: [makePmEvent(`ev-${tag}-1`, `mkt-${tag}-1`)], error: null };
  }
  const series = u.searchParams.get('series_ticker') ?? '';
  return { data: { markets: [makeKalshiMarket(series, 'M1')], cursor: '' }, error: null };
}

const emptyCounts = (keys: readonly string[]): SourceCounts => ({
  markets: 0,
  withBestBid: 0,
  withBestAsk: 0,
  withLastPrice: 0,
  withVolume: 0,
  withResolutionTime: 0,
  byQuery: Object.fromEntries(keys.map((k) => [k, 0])),
});

const baseManifest = (ts: number): PredictionManifest => ({
  manifest: true,
  schema: SCHEMA_VERSION,
  source: 'prediction',
  ts,
  rev: null,
  scope: {
    polymarketQueries: POLYMARKET_QUERIES.map((q) => ({ tag: q.tag, excludeTagId: q.excludeTagId })),
    kalshiSeries: [...KALSHI_SERIES],
  },
  counts: {
    polymarket: emptyCounts(POLYMARKET_QUERIES.map((q) => q.tag)),
    kalshi: emptyCounts(KALSHI_SERIES),
  },
  calls: [],
  errors: [],
  durationMs: 25,
});

describe('prediction-recorder', () => {
  it('1. builds polymarketEventsUrl and kalshiMarketsUrl', () => {
    expect(polymarketEventsUrl('bitcoin', POLYMARKET_UPDOWN_TAG_ID, 0)).toBe(
      'https://gamma-api.polymarket.com/events?tag_slug=bitcoin&exclude_tag_id=102127&closed=false&order=id&ascending=true&limit=100&offset=0'
    );
    expect(polymarketEventsUrl('cpi', null, 0)).toBe(
      'https://gamma-api.polymarket.com/events?tag_slug=cpi&closed=false&order=id&ascending=true&limit=100&offset=0'
    );
    expect(polymarketEventsUrl('fed-rates', null, 90)).toBe(
      'https://gamma-api.polymarket.com/events?tag_slug=fed-rates&closed=false&order=id&ascending=true&limit=100&offset=90'
    );
    expect(kalshiMarketsUrl('KXCPI', null)).toBe(
      'https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXCPI&status=open&limit=1000'
    );
    expect(kalshiMarketsUrl('KXCPI', '')).toBe(
      'https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXCPI&status=open&limit=1000'
    );
    expect(kalshiMarketsUrl('KXCPI', 'abc+def/ghi=')).toBe(
      'https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=KXCPI&status=open&limit=1000&cursor=abc%2Bdef%2Fghi%3D'
    );
  });

  it('2. parsePolymarketPage checks shapes, fields, and counts invalid rows', () => {
    expect(parsePolymarketPage([pmEvent])).toEqual({
      eventIds: ['51456'],
      markets: [
        {
          id: '616902',
          bestBid: true,
          bestAsk: true,
          lastPrice: true,
          volume: true,
          resolutionTime: true,
        },
      ],
      invalidRows: 0,
    });

    const bareParsed = parsePolymarketPage([{ ...pmEvent, id: '51457', markets: [pmBare] }]);
    expect(bareParsed).toEqual({
      eventIds: ['51457'],
      markets: [
        {
          id: '7085134',
          bestBid: false,
          bestAsk: true,
          lastPrice: false,
          volume: false,
          resolutionTime: true,
        },
      ],
      invalidRows: 0,
    });

    for (const bad of [null, {}, 'x', 42]) {
      expect(parsePolymarketPage(bad)).toBeNull();
    }

    const noVol = (vol: unknown, volumeNum?: unknown) => {
      const m: Record<string, unknown> = { id: 'm1', question: 'Q?', volume: vol };
      if (volumeNum !== undefined) m.volumeNum = volumeNum;
      return parsePolymarketPage([{ id: 'e1', markets: [m] }])!.markets[0].volume;
    };
    expect(noVol('')).toBe(false);
    expect(noVol('   ')).toBe(false);
    expect(noVol('abc')).toBe(false);
    expect(noVol('Infinity')).toBe(false);
    expect(noVol('abc', 12.5)).toBe(true);
    expect(noVol('100')).toBe(true);

    const mixed = parsePolymarketPage([
      null,
      { id: 'bad-no-markets' },
      { id: '', markets: [pmFull] },
      { id: 'e2', markets: [{ id: 'm-no-q' }, 'not-an-object', null, pmFull] },
    ]);
    expect(mixed).toEqual({
      eventIds: ['e2'],
      markets: [
        {
          id: '616902',
          bestBid: true,
          bestAsk: true,
          lastPrice: true,
          volume: true,
          resolutionTime: true,
        },
      ],
      invalidRows: 6,
    });
  });

  it('3. parseKalshiPage checks shapes, series prefix, status, and fields', () => {
    expect(parseKalshiPage(kalshiBody, 'KXFEDDECISION')).toEqual({
      markets: [
        {
          id: 'KXFEDDECISION-28JAN-H26',
          bestBid: true,
          bestAsk: true,
          lastPrice: true,
          volume: true,
          resolutionTime: true,
        },
      ],
      invalidRows: 0,
      cursor: '',
    });

    expect(parseKalshiPage(kalshiBody, 'KXFED')).toEqual({
      markets: [],
      invalidRows: 1,
      cursor: '',
    });

    expect(
      parseKalshiPage({ markets: [{ ...kalshiMarket, status: '' }, { ...kalshiMarket, status: undefined }, null], cursor: 'c1' }, 'KXFEDDECISION')
    ).toEqual({
      markets: [],
      invalidRows: 3,
      cursor: 'c1',
    });

    expect(parseKalshiPage({ markets: [], cursor: '' }, 'KXFEDDECISION')).toEqual({
      markets: [],
      invalidRows: 0,
      cursor: '',
    });

    // The end is said with an empty cursor. A page without one proves nothing.
    for (const bad of [null, [], 'x', {}, { markets: 'x' }, { markets: [] }, { markets: [kalshiMarket], cursor: 123 }]) {
      expect(parseKalshiPage(bad, 'KXFEDDECISION')).toBeNull();
    }
  });

  it('3b. reports each missing or unreadable field on its own, and needs both Kalshi tickers in the series', () => {
    const pmFlags = (change: Record<string, unknown>) => parsePolymarketPage([{ ...pmEvent, markets: [{ ...pmFull, ...change }] }])!.markets[0];
    const full = { id: '616902', bestBid: true, bestAsk: true, lastPrice: true, volume: true, resolutionTime: true };
    expect(pmFlags({ bestBid: undefined })).toEqual({ ...full, bestBid: false });
    expect(pmFlags({ bestAsk: undefined })).toEqual({ ...full, bestAsk: false });
    expect(pmFlags({ bestAsk: '0.99' })).toEqual({ ...full, bestAsk: false });
    expect(pmFlags({ lastTradePrice: undefined })).toEqual({ ...full, lastPrice: false });
    expect(pmFlags({ endDate: 'soon' })).toEqual({ ...full, resolutionTime: false });

    const kFlags = (change: Record<string, unknown>) =>
      parseKalshiPage({ markets: [{ ...kalshiMarket, ...change }], cursor: '' }, 'KXFEDDECISION')!;
    const kFull = { id: 'KXFEDDECISION-28JAN-H26', bestBid: true, bestAsk: true, lastPrice: true, volume: true, resolutionTime: true };
    const cases: [string, keyof typeof kFull][] = [
      ['yes_bid_dollars', 'bestBid'],
      ['yes_ask_dollars', 'bestAsk'],
      ['last_price_dollars', 'lastPrice'],
      ['volume_fp', 'volume'],
      ['close_time', 'resolutionTime'],
    ];
    for (const [field, flag] of cases) {
      for (const value of [undefined, '', 'x']) {
        expect(kFlags({ [field]: value }).markets, `${field}=${String(value)}`).toEqual([{ ...kFull, [flag]: false }]);
      }
    }

    for (const change of [{ ticker: 'KXCPI-1' }, { event_ticker: 'KXCPI-1' }, { ticker: 7 }, { event_ticker: undefined }]) {
      expect(kFlags(change), JSON.stringify(change)).toEqual({ markets: [], invalidRows: 1, cursor: '' });
    }
  });

  it('4. happy run executes 6 Polymarket calls then 14 Kalshi calls in order', async () => {
    const start = 1_700_000_000_000;
    const now = steppingClock(start, 10);
    const client = makeFakeClient(happyHandler);

    const { manifest, records } = await collectSnapshot(client, { now, rev: 'deadbeef' });

    const expectedUrls = [
      polymarketEventsUrl('fed-rates', null, 0),
      polymarketEventsUrl('fed-rates', null, 1),
      polymarketEventsUrl('cpi', null, 0),
      polymarketEventsUrl('cpi', null, 1),
      polymarketEventsUrl('bitcoin', POLYMARKET_UPDOWN_TAG_ID, 0),
      polymarketEventsUrl('bitcoin', POLYMARKET_UPDOWN_TAG_ID, 1),
      ...KALSHI_SERIES.map((series) => kalshiMarketsUrl(series, null)),
    ];

    expect(client.urls).toEqual(expectedUrls);
    expect(manifest.calls).toHaveLength(20);
    expect(manifest.calls.slice(0, 6).every((c) => c.source === 'polymarket' && c.ok)).toBe(true);
    expect(manifest.calls.slice(6).every((c) => c.source === 'kalshi' && c.ok)).toBe(true);
    expect(manifest.errors).toEqual([]);
    expect(manifest.rev).toBe('deadbeef');
    expect(manifest.ts).toBe(start);
    expect(records).toHaveLength(20);
    expect(exitCodeFor(manifest)).toBe(0);

    expect(manifest.counts.polymarket).toEqual({
      markets: 3,
      withBestBid: 3,
      withBestAsk: 3,
      withLastPrice: 3,
      withVolume: 3,
      withResolutionTime: 3,
      byQuery: { 'fed-rates': 1, cpi: 1, bitcoin: 1 },
    });
    expect(manifest.counts.kalshi).toEqual({
      markets: 14,
      withBestBid: 14,
      withBestAsk: 14,
      withLastPrice: 14,
      withVolume: 14,
      withResolutionTime: 14,
      byQuery: Object.fromEntries(KALSHI_SERIES.map((s) => [s, 1])),
    });
  });

  it('5. Polymarket paging with 25 events and page cap 12 collects all 25 distinct markets with overlap', async () => {
    const events25 = Array.from({ length: 25 }, (_, i) => makePmEvent(`ev-${i}`, `mkt-${i}`));
    const offsets: number[] = [];
    const client = makeFakeClient((url) => {
      const u = new URL(url);
      if (u.hostname === 'gamma-api.polymarket.com') {
        const tag = u.searchParams.get('tag_slug');
        if (tag === 'fed-rates') {
          const offset = Number(u.searchParams.get('offset') ?? '0');
          offsets.push(offset);
          return { data: events25.slice(offset, offset + 12), error: null };
        }
        const offset = Number(u.searchParams.get('offset') ?? '0');
        return { data: offset === 0 ? [makePmEvent(`ev-${tag}`, `mkt-${tag}`)] : [], error: null };
      }
      return happyHandler(url);
    });

    const { manifest } = await collectSnapshot(client, { now: () => 1_000_000 });
    expect(offsets).toEqual([0, 2, 4, 6, 8, 10, 12, 14, 15]);
    const fedCalls = manifest.calls.filter((c) => c.source === 'polymarket' && c.query === 'fed-rates');
    expect(fedCalls).toHaveLength(9);
    expect(fedCalls.at(-1)?.status).toBe('ok');
    expect(fedCalls.at(-1)?.ok).toBe(true);
    expect(manifest.counts.polymarket.byQuery['fed-rates']).toBe(25);
    expect(manifest.counts.polymarket.markets).toBe(27);
  });

  it('5b. a Polymarket page that shares no event with the ones before it, or repeats them, is not ok', async () => {
    const events = Array.from({ length: 250 }, (_, i) => makePmEvent(`ev-${i}`, `mkt-${i}`));
    const run = async (serve: (offset: number) => unknown[]) => {
      const { manifest } = await collectSnapshot(
        makeFakeClient((url) => {
          const u = new URL(url);
          if (u.searchParams.get('tag_slug') !== 'fed-rates') return happyHandler(url);
          return { data: serve(Number(u.searchParams.get('offset'))), error: null };
        }),
        { now: () => 1_000_000 }
      );
      const calls = manifest.calls.filter((c) => c.query === 'fed-rates');
      return { statuses: calls.map((c) => c.status), seen: manifest.counts.polymarket.byQuery['fed-rates'], exit: exitCodeFor(manifest) };
    };

    expect(await run((offset) => events.slice(offset, offset + 100))).toEqual({
      statuses: ['ok', 'ok', 'ok', 'ok'],
      seen: 250,
      exit: 0,
    });
    // An empty answer where events were still open.
    expect(await run((offset) => (offset === 0 ? events.slice(0, 100) : []))).toEqual({
      statuses: ['ok', 'page_gap'],
      seen: 100,
      exit: 2,
    });
    // The server ignores the offset.
    expect(await run(() => events.slice(0, 100))).toEqual({ statuses: ['ok', 'repeated_page'], seen: 100, exit: 2 });
    // Fifteen events closed after the first page, so the second starts past open ones.
    const closed = events.slice(15);
    const skipped = await run((offset) => (offset === 0 ? events : closed).slice(offset, offset + 100));
    expect(skipped.statuses[1]).toBe('page_gap');
    expect(skipped.exit).toBe(2);
  });

  it('6. Polymarket event closing between pages loses no remaining event', async () => {
    const events = Array.from({ length: 16 }, (_, i) => makePmEvent(`ev-${i}`, `mkt-${i}`));
    let fedCalls = 0;
    const client = makeFakeClient((url) => {
      const u = new URL(url);
      if (u.hostname === 'gamma-api.polymarket.com' && u.searchParams.get('tag_slug') === 'fed-rates') {
        const offset = Number(u.searchParams.get('offset') ?? '0');
        fedCalls++;
        if (fedCalls === 1) {
          return { data: events.slice(0, 12), error: null };
        }
        // Event 0 closes before page 2, so the remaining open list shrinks by one.
        const afterClose = events.slice(1);
        return { data: afterClose.slice(offset, offset + 12), error: null };
      }
      return happyHandler(url);
    });

    const { manifest } = await collectSnapshot(client, { now: () => 1_000_000 });
    expect(manifest.counts.polymarket.byQuery['fed-rates']).toBe(16);
    expect(manifest.calls.filter((c) => c.query === 'fed-rates').every((c) => c.ok)).toBe(true);
  });

  it('7. empty Polymarket first page and empty Kalshi series get status empty and exit 2', async () => {
    const client = makeFakeClient((url) => {
      const u = new URL(url);
      if (u.hostname === 'gamma-api.polymarket.com' && u.searchParams.get('tag_slug') === 'cpi') {
        return { data: [], error: null };
      }
      if (u.searchParams.get('series_ticker') === 'KXCPI') {
        return { data: { markets: [], cursor: '' }, error: null };
      }
      return happyHandler(url);
    });

    const { manifest } = await collectSnapshot(client, { now: () => 1_000_000 });
    const cpiPm = manifest.calls.filter((c) => c.source === 'polymarket' && c.query === 'cpi');
    const cpiKalshi = manifest.calls.filter((c) => c.source === 'kalshi' && c.query === 'KXCPI');
    expect(cpiPm).toHaveLength(1);
    expect(cpiPm[0]).toMatchObject({ ok: false, status: 'empty', rows: 0 });
    expect(cpiKalshi).toHaveLength(1);
    expect(cpiKalshi[0]).toMatchObject({ ok: false, status: 'empty', rows: 0 });
    expect(exitCodeFor(manifest)).toBe(2);
    expect(manifest.counts.polymarket.byQuery.cpi).toBe(0);
    expect(manifest.counts.kalshi.byQuery.KXCPI).toBe(0);
  });

  it('8. Kalshi cursor pagination, repeated_cursor, and truncated limits on both sources', async () => {
    let pmPage = 0;
    let kalshiTruncPage = 0;
    const client = makeFakeClient((url) => {
      const u = new URL(url);
      if (u.hostname === 'gamma-api.polymarket.com') {
        if (u.searchParams.get('tag_slug') === 'fed-rates') {
          const id = `fresh-${pmPage++}`;
          return { data: [makePmEvent(id, `mkt-${id}`)], error: null };
        }
        return happyHandler(url);
      }
      const series = u.searchParams.get('series_ticker');
      const cursor = u.searchParams.get('cursor');
      if (series === 'KXFEDDECISION') {
        if (!cursor) return { data: { markets: [makeKalshiMarket('KXFEDDECISION', '1')], cursor: 'p2' }, error: null };
        return { data: { markets: [makeKalshiMarket('KXFEDDECISION', '2')], cursor: '' }, error: null };
      }
      if (series === 'KXFED') {
        if (!cursor) return { data: { markets: [makeKalshiMarket('KXFED', '1')], cursor: 'same' }, error: null };
        return { data: { markets: [makeKalshiMarket('KXFED', '2')], cursor: 'same' }, error: null };
      }
      if (series === 'KXRATECUTCOUNT') {
        return {
          data: { markets: [makeKalshiMarket('KXRATECUTCOUNT', String(kalshiTruncPage))], cursor: `next-${++kalshiTruncPage}` },
          error: null,
        };
      }
      return happyHandler(url);
    });

    const { manifest } = await collectSnapshot(client, { now: () => 1_000_000 });

    const fedPm = manifest.calls.filter((c) => c.source === 'polymarket' && c.query === 'fed-rates');
    expect(fedPm).toHaveLength(PM_MAX_PAGES);
    expect(fedPm.slice(0, -1).every((c) => c.ok)).toBe(true);
    expect(fedPm.at(-1)).toMatchObject({ page: PM_MAX_PAGES - 1, ok: false, status: 'truncated' });

    const k1 = manifest.calls.filter((c) => c.source === 'kalshi' && c.query === 'KXFEDDECISION');
    expect(k1.map((c) => [c.page, c.ok, c.status])).toEqual([
      [0, true, 'ok'],
      [1, true, 'ok'],
    ]);
    expect(manifest.counts.kalshi.byQuery.KXFEDDECISION).toBe(2);

    const k2 = manifest.calls.filter((c) => c.source === 'kalshi' && c.query === 'KXFED');
    expect(k2.map((c) => [c.page, c.ok, c.status])).toEqual([
      [0, true, 'ok'],
      [1, false, 'repeated_cursor'],
    ]);

    const k3 = manifest.calls.filter((c) => c.source === 'kalshi' && c.query === 'KXRATECUTCOUNT');
    expect(k3).toHaveLength(KALSHI_MAX_PAGES);
    expect(k3.slice(0, -1).every((c) => c.ok)).toBe(true);
    expect(k3.at(-1)).toMatchObject({ page: KALSHI_MAX_PAGES - 1, ok: false, status: 'truncated' });
  });

  it('9. client errors omit records while invalid_shape and invalid_rows keep bodies and continue', async () => {
    const badShapeBody = { error: 'unexpected' };
    const invalidRowBody = [{ ...pmEvent, markets: [pmFull, { id: 'broken' }] }];

    const client = makeFakeClient((url) => {
      const u = new URL(url);
      if (u.hostname === 'gamma-api.polymarket.com') {
        const tag = u.searchParams.get('tag_slug');
        if (tag === 'fed-rates') return { data: null, error: { call: url, status: 503 } };
        if (tag === 'cpi') return { data: badShapeBody, error: null };
        const offset = Number(u.searchParams.get('offset') ?? '0');
        return { data: offset === 0 ? invalidRowBody : [], error: null };
      }
      return happyHandler(url);
    });

    const { manifest, records } = await collectSnapshot(client, { now: () => 1_000_000 });

    const fedCall = manifest.calls.find((c) => c.query === 'fed-rates');
    const cpiCall = manifest.calls.find((c) => c.query === 'cpi');
    const btcCalls = manifest.calls.filter((c) => c.query === 'bitcoin');

    expect(fedCall).toMatchObject({ ok: false, status: 503, rows: 0 });
    expect(cpiCall).toMatchObject({ ok: false, status: 'invalid_shape', rows: 0 });
    expect(btcCalls[0]).toMatchObject({ ok: false, status: 'invalid_rows', rows: 1, invalidRows: 1 });
    expect(btcCalls[1]).toMatchObject({ ok: true, status: 'ok', rows: 0, invalidRows: 0 });

    // Every call that is not ok is named in the errors with its url, a stored body or not.
    expect(manifest.errors).toEqual([
      { call: polymarketEventsUrl('fed-rates', null, 0), status: 503 },
      { call: polymarketEventsUrl('cpi', null, 0), status: 'invalid_shape' },
      { call: polymarketEventsUrl('bitcoin', POLYMARKET_UPDOWN_TAG_ID, 0), status: 'invalid_rows' },
    ]);
    expect(records.some((r) => r.query === 'fed-rates')).toBe(false);
    expect(records.find((r) => r.query === 'cpi')?.response).toBe(badShapeBody);
    expect(records.find((r) => r.query === 'bitcoin' && r.page === 0)?.response).toBe(invalidRowBody);
    expect(manifest.counts.kalshi.markets).toBe(14);
  });

  it('10. deadline stops making calls once elapsed exceeds MAX_RUN_MS', async () => {
    const start = 5_000_000_000;
    const times = [start, start, start + MAX_RUN_MS + 1];
    const now = () => (times.length > 1 ? times.shift()! : times[0]);
    const client = makeFakeClient(happyHandler);

    const { manifest, records } = await collectSnapshot(client, { now });

    expect(client.urls).toEqual([polymarketEventsUrl('fed-rates', null, 0)]);
    expect(records).toHaveLength(1);
    expect(manifest.calls[0]).toMatchObject({ query: 'fed-rates', page: 0, ok: true, status: 'ok' });
    expect(manifest.calls[1]).toMatchObject({
      source: 'polymarket',
      query: 'fed-rates',
      page: 1,
      ok: false,
      status: 'deadline',
      rows: 0,
      requestedAt: start + MAX_RUN_MS + 1,
      receivedAt: start + MAX_RUN_MS + 1,
    });
    expect(manifest.calls.slice(1).every((c) => c.status === 'deadline' && !c.ok)).toBe(true);
    expect(manifest.errors.every((e) => e.status === 'deadline')).toBe(true);
    expect(manifest.calls).toHaveLength(18);
  });

  it('10b. union counts merge field flags across pages and queries and later empty Kalshi page stays ok', async () => {
    const sharedMktPartA = { id: 'shared-1', question: 'Shared?', bestBid: 0.5 };
    const sharedMktPartB = { id: 'shared-1', question: 'Shared?', bestAsk: 0.6, volumeNum: 100 };

    const client = makeFakeClient((url) => {
      const u = new URL(url);
      if (u.hostname === 'gamma-api.polymarket.com') {
        const tag = u.searchParams.get('tag_slug');
        const offset = Number(u.searchParams.get('offset') ?? '0');
        if (offset > 0) return { data: [], error: null };
        if (tag === 'fed-rates') return { data: [{ ...pmEvent, id: 'ev-1', markets: [sharedMktPartA] }], error: null };
        if (tag === 'cpi') return { data: [{ ...pmEvent, id: 'ev-2', markets: [sharedMktPartB] }], error: null };
        return { data: [{ ...pmEvent, id: 'ev-3', markets: [pmBare] }], error: null };
      }
      const series = u.searchParams.get('series_ticker') ?? '';
      const cursor = u.searchParams.get('cursor');
      if (series === 'KXFEDDECISION') {
        if (!cursor) return { data: { markets: [makeKalshiMarket('KXFEDDECISION', '1')], cursor: 'p2' }, error: null };
        // Later empty page after an earlier page had markets must stay ok, not empty.
        return { data: { markets: [], cursor: '' }, error: null };
      }
      return happyHandler(url);
    });

    const { manifest } = await collectSnapshot(client, { now: () => 1_000_000 });
    expect(manifest.counts.polymarket).toEqual({
      markets: 2,
      withBestBid: 1,
      withBestAsk: 2,
      withLastPrice: 0,
      withVolume: 1,
      withResolutionTime: 1,
      byQuery: { 'fed-rates': 1, cpi: 1, bitcoin: 1 },
    });
    const kCalls = manifest.calls.filter((c) => c.source === 'kalshi' && c.query === 'KXFEDDECISION');
    expect(kCalls.map((c) => [c.page, c.ok, c.status])).toEqual([
      [0, true, 'ok'],
      [1, true, 'ok'],
    ]);
    expect(exitCodeFor(manifest)).toBe(0);
  });

  it('11. writeSnapshot round trip and refusal to overwrite existing snapshot', () => {
    const dir = makeTempDir();
    const ts = Date.UTC(2026, 10, 30, 12, 0, 0);
    const manifest = baseManifest(ts);
    const records: CallRecord[] = [
      {
        source: 'polymarket',
        query: 'fed-rates',
        page: 0,
        url: polymarketEventsUrl('fed-rates', null, 0),
        requestedAt: ts + 1,
        receivedAt: ts + 2,
        rows: 1,
        response: [pmEvent],
      },
      {
        source: 'kalshi',
        query: 'KXFEDDECISION',
        page: 0,
        url: kalshiMarketsUrl('KXFEDDECISION', null),
        requestedAt: ts + 3,
        receivedAt: ts + 4,
        rows: 1,
        response: kalshiBody,
      },
    ];

    const outPath = writeSnapshot(dir, manifest, records);
    expect(snapshotRelPath(ts)).toBe('prediction-snapshots/2026-11-30/2026-11-30T12-00-00Z.jsonl.gz');
    expect(outPath).toBe(join(dir, snapshotRelPath(ts)));
    expect(readSnapshot(outPath)).toEqual([manifest, records[0], records[1]]);
    expect(statSync(outPath).mode & 0o777).toBe(0o600);
    expect(statSync(dirname(outPath)).mode & 0o777).toBe(0o700);

    expect(() => writeSnapshot(dir, { ...manifest, durationMs: 99 }, [])).toThrow(/snapshot exists/);
    expect(readSnapshot(outPath)).toEqual([manifest, records[0], records[1]]);
  });

  it('12. parseArgs errors, main with --dry-run and --out, and exit codes', async () => {
    expect(parseArgs(['--out', '/tmp/pred'])).toEqual({ out: '/tmp/pred', dryRun: false });
    expect(parseArgs(['--dry-run'])).toEqual({ out: null, dryRun: true });
    expect(parseArgs(['--out', '/tmp/pred', '--dry-run'])).toEqual({ out: '/tmp/pred', dryRun: true });

    for (const bad of [
      [],
      ['--out'],
      ['--out', ''],
      ['--out', '--dry-run'],
      ['--nope', '1'],
      ['out', '/x'],
      ['--out', '/x', '--out', '/y'],
    ]) {
      expect(() => parseArgs(bad), JSON.stringify(bad)).toThrow();
    }

    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => {});
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    const dryDir = makeTempDir();
    expect(await main(['--out', dryDir, '--dry-run'], makeFakeClient(happyHandler))).toBe(0);
    expect(readdirSync(dryDir)).toEqual([]);
    expect(JSON.parse(String(logSpy.mock.calls.at(-1)?.[0]))).toMatchObject({ manifest: true, source: 'prediction' });

    const okDir = makeTempDir();
    expect(await main(['--out', okDir], makeFakeClient(happyHandler))).toBe(0);
    const files = snapshotFiles(okDir);
    expect(files).toHaveLength(1);
    expect(readSnapshot(files[0])).toHaveLength(21);
    expect(errSpy.mock.calls.at(-1)?.[0]).toContain(
      '(20 of 20 calls ok, polymarket 3 markets, kalshi 14 markets)'
    );

    const failDir = makeTempDir();
    const failClient = makeFakeClient((url) => ({ data: null, error: { call: url, status: 500 } }));
    expect(await main(['--out', failDir], failClient)).toBe(1);
    const failLines = readSnapshot(snapshotFiles(failDir)[0]);
    expect(failLines).toHaveLength(1);
  });
});
