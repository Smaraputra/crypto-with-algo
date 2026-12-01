// @vitest-environment node
import { mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  collectSnapshot,
  envelopeProblem,
  exitCodeFor,
  LIQ_LOOKBACK_MS,
  LIQ_MAX_PAGES,
  liquidationUrl,
  main,
  MAX_RUN_MS,
  MIN_GAP_MS,
  parseArgs,
  parseLiquidations,
  parseStat,
  snapshotRelPath,
  STAT_MAX_AGE_MS,
  STAT_MAX_LEAD_MS,
  STAT_WIDTH,
  statUrl,
  writeSnapshot,
  type CallRecord,
  type JsonClient,
  type OkxManifest,
} from './okx-recorder';

const ratioEnvelope = { code: '0', msg: '', data: [['1795946400000', '3.19'], ['1795946100000', '3.21']] };
const takerEnvelope = { code: '0', msg: '', data: [['1795946100000', '3241443.78', '6210148.6242'], ['1795945800000', '2100000.5', '1900000.25']] };
const oiEnvelope = { code: '0', msg: '', data: [['1795946100000', '2817073408.2659', '9451592.4041']] };
const fill = (ts: number) => ({ bkLoss: '0', bkPx: '58506', ccy: '', posSide: 'long', side: 'sell', sz: '8.46', time: ts, ts: String(ts) });
const liqEnvelope = (tsList: number[]) => ({ code: '0', msg: '', data: [{ instFamily: 'BTC-USDT', instId: 'BTC-USDT-SWAP', instType: 'SWAP', totalLoss: '0', uly: 'BTC-USDT', details: tsList.map(fill) }] });
const emptyLiq = { code: '0', msg: '', data: [] };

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
  const dir = mkdtempSync(join(tmpdir(), 'okx-rec-'));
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

/** A clock that returns `start`, then adds `step` on every later call. */
function steppingClock(start: number, step: number): () => number {
  let clock = start;
  return () => {
    const current = clock;
    clock += step;
    return current;
  };
}

function statHandler(url: string): FakeResponse {
  if (url.includes('long-short-account-ratio')) return { data: ratioEnvelope, error: null };
  if (url.includes('taker-volume')) return { data: takerEnvelope, error: null };
  if (url.includes('open-interest-volume')) return { data: oiEnvelope, error: null };
  return { data: emptyLiq, error: null };
}

/** The same answers with the newest statistics row dated `newest`, so it is current for a run at that time. */
function statHandlerAt(newest: number): (url: string) => FakeResponse {
  return (url) => {
    const res = statHandler(url);
    if (url.includes('liquidation-orders')) return res;
    const body = res.data as { data: string[][] };
    return { data: { ...body, data: body.data.map((row, i) => [String(newest - i * 300_000), ...row.slice(1)]) }, error: null };
  };
}

/** For runs that use the real clock. */
const freshStatHandler = (url: string): FakeResponse => statHandlerAt(Date.now())(url);

function readSnapshot(path: string): unknown[] {
  const text = gunzipSync(readFileSync(path)).toString('utf8');
  expect(text.endsWith('\n')).toBe(true);
  return text
    .slice(0, -1)
    .split('\n')
    .map((line) => JSON.parse(line) as unknown);
}

function snapshotFiles(outDir: string): string[] {
  const root = join(outDir, 'okx-snapshots');
  const files: string[] = [];
  for (const dateDir of readdirSync(root)) {
    for (const file of readdirSync(join(root, dateDir))) files.push(join(root, dateDir, file));
  }
  return files;
}

const baseManifest = (ts: number): OkxManifest => ({
  manifest: true,
  schema: 1,
  source: 'okx',
  ts,
  rev: null,
  coins: ['BTC'],
  calls: [],
  errors: [],
  durationMs: 25,
});

function descendingRange(start: number, count: number): number[] {
  return Array.from({ length: count }, (_, i) => start - i);
}

describe('okx-recorder', () => {
  it('1. builds statUrl and liquidationUrl', () => {
    expect(statUrl('long_short', 'SOL')).toBe(
      'https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio?ccy=SOL&period=5m'
    );
    expect(statUrl('taker_volume', 'SOL')).toBe(
      'https://www.okx.com/api/v5/rubik/stat/taker-volume?ccy=SOL&instType=CONTRACTS&period=5m'
    );
    expect(statUrl('oi_volume', 'SOL')).toBe(
      'https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-volume?ccy=SOL&period=5m'
    );
    expect(liquidationUrl('SOL', null)).toBe(
      'https://www.okx.com/api/v5/public/liquidation-orders?instType=SWAP&state=filled&instFamily=SOL-USDT&limit=100'
    );
    expect(liquidationUrl('SOL', 123)).toBe(
      'https://www.okx.com/api/v5/public/liquidation-orders?instType=SWAP&state=filled&instFamily=SOL-USDT&limit=100&after=123'
    );
  });

  it('2. envelopeProblem flags invalid shapes and non-zero code strings', () => {
    expect(envelopeProblem(ratioEnvelope)).toBeNull();
    expect(envelopeProblem(null)).toBe('invalid_shape');
    expect(envelopeProblem([])).toBe('invalid_shape');
    expect(envelopeProblem({ code: '50011', msg: 'busy', data: [] })).toBe('api_error:50011');
    expect(envelopeProblem({})).toBe('api_error:undefined');
    expect(envelopeProblem({ code: 0 })).toBe('api_error:0');
  });

  it('3. parseStat validates row widths, counts invalid rows, and tracks min/max ts', () => {
    expect(parseStat(ratioEnvelope, 2)).toEqual({
      rows: 2,
      invalidRows: 0,
      firstTs: 1795946100000,
      lastTs: 1795946400000,
    });
    expect(parseStat(takerEnvelope, 3)?.rows).toBe(2);
    expect(parseStat(takerEnvelope, 2)).toEqual({
      rows: 0,
      invalidRows: 2,
      firstTs: null,
      lastTs: null,
    });
    expect(parseStat({ data: [['1', '2'], ['x', '2'], ['1'], [1, '2'], 'x', ['3', '2', '9']] }, 2)).toEqual({
      rows: 1,
      invalidRows: 5,
      firstTs: 1,
      lastTs: 1,
    });
    for (const bad of [null, {}, { data: 'x' }]) {
      expect(parseStat(bad, 2)).toBeNull();
    }
  });

  it('4. parseLiquidations counts valid fills, listed fills, invalid rows, and tracks min/max ts', () => {
    expect(parseLiquidations(liqEnvelope([300, 100, 200]), 'BTC')).toEqual({ rows: 3, invalidRows: 0, listed: 3, firstTs: 100, lastTs: 300 });
    expect(parseLiquidations(emptyLiq, 'BTC')).toEqual({ rows: 0, invalidRows: 0, listed: 0, firstTs: null, lastTs: null });
    expect(
      parseLiquidations({ data: [{ instFamily: 'BTC-USDT', details: [fill(5), { ts: 'x' }, null, { ts: 7 }] }, 'x', { instFamily: 'BTC-USDT', details: 'y' }] }, 'BTC')
    ).toEqual({ rows: 1, invalidRows: 5, listed: 4, firstTs: 5, lastTs: 5 });
    for (const bad of [null, {}, { data: {} }]) {
      expect(parseLiquidations(bad, 'BTC')).toBeNull();
    }

    // A group of another coin is not counted, whatever it holds.
    expect(parseLiquidations(liqEnvelope([300, 100]), 'ETH')).toEqual({ rows: 0, invalidRows: 1, listed: 0, firstTs: null, lastTs: null });
    expect(parseLiquidations({ data: [{ details: [fill(5)] }] }, 'BTC')).toMatchObject({ rows: 0, invalidRows: 1, listed: 0 });
    // A fill needs a time, a size and a price.
    const group = (details: unknown[]) => ({ data: [{ instFamily: 'BTC-USDT', details }] });
    const bad = [{ ...fill(5), sz: '' }, { ...fill(5), sz: 'n/a' }, { ...fill(5), bkPx: undefined }, { ...fill(5), bkPx: 58506 }, { ts: '5' }];
    expect(parseLiquidations(group([fill(9), ...bad]), 'BTC')).toEqual({ rows: 1, invalidRows: 5, listed: 6, firstTs: 9, lastTs: 9 });
    expect(parseLiquidations(group([{ ...fill(9), sz: '-0.5', bkPx: '0.007831' }]), 'BTC')).toMatchObject({ rows: 1, invalidRows: 0 });
  });

  it('5. snapshotRelPath and writeSnapshot round-trip gzipped jsonl with 0o600 mode', () => {
    const ts = Date.UTC(2026, 10, 29, 8, 52, 3);
    expect(snapshotRelPath(ts)).toBe('okx-snapshots/2026-11-29/2026-11-29T08-52-03Z.jsonl.gz');

    const dir = makeTempDir();
    const manifest = baseManifest(ts);
    const records: CallRecord[] = [
      {
        call: 'stat',
        series: 'long_short',
        coin: 'BTC',
        page: null,
        requestedAt: ts + 1,
        receivedAt: ts + 2,
        rows: 2,
        response: ratioEnvelope,
      },
      {
        call: 'liquidations',
        series: null,
        coin: 'BTC',
        page: 1,
        requestedAt: ts + 3,
        receivedAt: ts + 4,
        rows: 0,
        response: emptyLiq,
      },
    ];

    const outPath = writeSnapshot(dir, manifest, records);
    expect(outPath).toBe(join(dir, snapshotRelPath(ts)));
    expect(readSnapshot(outPath)).toEqual([manifest, records[0], records[1]]);
    expect(statSync(outPath).mode & 0o777).toBe(0o600);
    expect(statSync(dirname(outPath)).mode & 0o777).toBe(0o700);
    expect(readdirSync(dirname(outPath))).toEqual(['2026-11-29T08-52-03Z.jsonl.gz']);
  });

  it('6. collectSnapshot calls one at a time, in order, for BTC and ETH', async () => {
    const now = steppingClock(1_795_946_400_000, 10);
    const urls: string[] = [];
    let inFlight = 0;
    let maxInFlight = 0;
    const client: JsonClient = {
      async requestJson(url: string): Promise<FakeResponse> {
        urls.push(url);
        inFlight++;
        maxInFlight = Math.max(maxInFlight, inFlight);
        await new Promise((resolve) => setTimeout(resolve, 2));
        inFlight--;
        return statHandler(url);
      },
    };

    const { manifest, records } = await collectSnapshot(client, { coins: ['BTC', 'ETH'], now });

    expect(maxInFlight).toBe(1);
    expect(urls).toEqual([
      statUrl('long_short', 'BTC'),
      statUrl('taker_volume', 'BTC'),
      statUrl('oi_volume', 'BTC'),
      liquidationUrl('BTC', null),
      statUrl('long_short', 'ETH'),
      statUrl('taker_volume', 'ETH'),
      statUrl('oi_volume', 'ETH'),
      liquidationUrl('ETH', null),
    ]);

    expect(manifest).toMatchObject({
      manifest: true,
      schema: 1,
      source: 'okx',
      ts: 1_795_946_400_000,
      coins: ['BTC', 'ETH'],
      errors: [],
      durationMs: 170,
    });
    expect(manifest.calls.map((c) => [c.ok, c.status])).toEqual(Array.from({ length: 8 }, () => [true, 'ok']));
    expect(manifest.calls.map((c) => [c.call, c.series, c.coin, c.page])).toEqual([
      ['stat', 'long_short', 'BTC', null],
      ['stat', 'taker_volume', 'BTC', null],
      ['stat', 'oi_volume', 'BTC', null],
      ['liquidations', null, 'BTC', 1],
      ['stat', 'long_short', 'ETH', null],
      ['stat', 'taker_volume', 'ETH', null],
      ['stat', 'oi_volume', 'ETH', null],
      ['liquidations', null, 'ETH', 1],
    ]);

    expect(records[0]).toEqual({
      call: 'stat',
      series: 'long_short',
      coin: 'BTC',
      page: null,
      requestedAt: 1_795_946_400_010,
      receivedAt: 1_795_946_400_020,
      rows: 2,
      response: ratioEnvelope,
    });
    expect(manifest.calls[0]).toEqual({
      call: 'stat',
      series: 'long_short',
      coin: 'BTC',
      page: null,
      ok: true,
      status: 'ok',
      rows: 2,
      invalidRows: 0,
      firstTs: 1795946100000,
      lastTs: 1795946400000,
      requestedAt: 1_795_946_400_010,
      receivedAt: 1_795_946_400_020,
    });
    expect(manifest.calls[3]).toMatchObject({
      rows: 0,
      firstTs: null,
      lastTs: null,
      ok: true,
    });
  });

  it('7. collectSnapshot pages liquidations one millisecond past the oldest fill until a short page', async () => {
    // Each next page starts again at the boundary millisecond, so nothing sharing it is skipped.
    const page1 = liqEnvelope(descendingRange(9_999_999_000, 100));
    const page2 = liqEnvelope(descendingRange(9_999_998_901, 100));
    const page3 = liqEnvelope(descendingRange(9_999_998_802, 40));

    const client = makeFakeClient((url) => {
      if (url === liquidationUrl('BTC', null)) return { data: page1, error: null };
      if (url === liquidationUrl('BTC', 9_999_998_902)) return { data: page2, error: null };
      if (url === liquidationUrl('BTC', 9_999_998_803)) return { data: page3, error: null };
      return statHandlerAt(10_000_000_000)(url);
    });

    const { manifest, records } = await collectSnapshot(client, {
      coins: ['BTC'],
      now: () => 10_000_000_000,
    });

    const liqUrls = client.urls.filter((u) => u.includes('liquidation-orders'));
    expect(liqUrls).toEqual([
      liquidationUrl('BTC', null),
      liquidationUrl('BTC', 9_999_998_902),
      liquidationUrl('BTC', 9_999_998_803),
    ]);

    const liqCalls = manifest.calls.filter((c) => c.call === 'liquidations');
    expect(liqCalls.map((c) => c.page)).toEqual([1, 2, 3]);
    expect(liqCalls.map((c) => c.rows)).toEqual([100, 100, 40]);
    expect(liqCalls.every((c) => c.ok)).toBe(true);
    expect(manifest.errors).toEqual([]);

    const liqRecords = records.filter((r) => r.call === 'liquidations');
    expect(liqRecords).toHaveLength(3);
    expect(liqRecords.map((r) => r.response)).toEqual([page1, page2, page3]);
  });

  it('7b. two fills in the millisecond of a page boundary are both stored', async () => {
    // A venue that answers "fills older than after", newest first, 100 a page.
    const T = 9_999_990_000;
    const all = [...descendingRange(T + 99, 99), T, T].map((ts, i) => ({ ...fill(ts), sz: String(i + 1) }));
    const client = makeFakeClient((url) => {
      if (!url.includes('liquidation-orders')) return statHandler(url);
      const after = /[?&]after=(\d+)/.exec(url);
      const older = all.filter((f) => after === null || Number(f.ts) < Number(after[1]));
      return { data: { code: '0', msg: '', data: [{ instFamily: 'BTC-USDT', details: older.slice(0, 100) }] }, error: null };
    });

    const { manifest, records } = await collectSnapshot(client, { coins: ['BTC'], now: () => 10_000_000_000 });

    expect(client.urls.filter((u) => u.includes('liquidation-orders'))).toEqual([liquidationUrl('BTC', null), liquidationUrl('BTC', T + 1)]);
    expect(manifest.calls.filter((c) => c.call === 'liquidations').map((c) => [c.status, c.rows])).toEqual([['ok', 100], ['ok', 2]]);
    const stored = new Set(
      records
        .filter((r) => r.call === 'liquidations')
        .flatMap((r) => (r.response as { data: Array<{ details: Array<{ sz: string }> }> }).data[0].details.map((f) => f.sz))
    );
    expect(stored.size).toBe(101);
  });

  it('8. liquidation paging stops when the oldest fill is before the lookback', async () => {
    const oldest = 10_000_000_000 - 7_200_000 - 1;
    const page1 = liqEnvelope(descendingRange(oldest + 99, 100));
    const client = makeFakeClient((url) =>
      url.includes('liquidation-orders') ? { data: page1, error: null } : statHandler(url)
    );

    const { manifest } = await collectSnapshot(client, {
      coins: ['BTC'],
      now: () => 10_000_000_000,
    });

    const liqUrls = client.urls.filter((u) => u.includes('liquidation-orders'));
    expect(liqUrls).toEqual([liquidationUrl('BTC', null)]);
    const liqCalls = manifest.calls.filter((c) => c.call === 'liquidations');
    expect(liqCalls).toHaveLength(1);
    expect(liqCalls[0].ok).toBe(true);
  });

  it('9. liquidation paging stops with truncated at LIQ_MAX_PAGES and keeps all records', async () => {
    expect(LIQ_MAX_PAGES).toBe(10);
    const client = makeFakeClient((url) => {
      if (!url.includes('liquidation-orders')) return statHandlerAt(10_000_000_000)(url);
      const match = /[?&]after=(\d+)/.exec(url);
      const top = match ? Number(match[1]) - 1 : 9_999_999_000;
      return { data: liqEnvelope(descendingRange(top, 100)), error: null };
    });

    const { manifest, records } = await collectSnapshot(client, {
      coins: ['BTC'],
      now: () => 10_000_000_000,
    });

    const liqUrls = client.urls.filter((u) => u.includes('liquidation-orders'));
    expect(liqUrls).toHaveLength(LIQ_MAX_PAGES);

    const liqCalls = manifest.calls.filter((c) => c.call === 'liquidations');
    expect(liqCalls).toHaveLength(LIQ_MAX_PAGES);
    expect(liqCalls.slice(0, 9).every((c) => c.ok && c.status === 'ok')).toBe(true);
    expect(liqCalls[9]).toMatchObject({ ok: false, status: 'truncated', rows: 100 });
    expect(manifest.errors).toEqual([{ call: liqUrls[9], status: 'truncated' }]);

    const liqRecords = records.filter((r) => r.call === 'liquidations');
    expect(liqRecords).toHaveLength(10);
  });

  it('10. liquidation paging stops with stuck when the cursor does not move back', async () => {
    const page = liqEnvelope(descendingRange(9_999_999_099, 100));
    const client = makeFakeClient((url) =>
      url.includes('liquidation-orders') ? { data: page, error: null } : statHandlerAt(10_000_000_000)(url)
    );

    const { manifest } = await collectSnapshot(client, {
      coins: ['BTC'],
      now: () => 10_000_000_000,
    });

    const liqUrls = client.urls.filter((u) => u.includes('liquidation-orders'));
    expect(liqUrls).toHaveLength(2);
    const liqCalls = manifest.calls.filter((c) => c.call === 'liquidations');
    expect(liqCalls[1]).toMatchObject({ ok: false, status: 'stuck' });
    expect(manifest.errors).toEqual([{ call: liqUrls[1], status: 'stuck' }]);
  });

  it('11. collectSnapshot records failures and keeps every arrived body', async () => {
    const ratioUrl = statUrl('long_short', 'BTC');
    const takerUrl = statUrl('taker_volume', 'BTC');
    const oiUrl = statUrl('oi_volume', 'BTC');
    const liqUrl = liquidationUrl('BTC', null);

    const takerBody = { code: '50011', msg: 'busy', data: [] };
    const oiBody = { code: '0', data: [] };
    const liqBody = { code: '0', data: 'x' };

    const client = makeFakeClient((url) => {
      if (url === ratioUrl) return { data: null, error: { call: url, status: 429 } };
      if (url === takerUrl) return { data: takerBody, error: null };
      if (url === oiUrl) return { data: oiBody, error: null };
      return { data: liqBody, error: null };
    });

    const { manifest, records } = await collectSnapshot(client, {
      coins: ['BTC'],
      now: () => 2_000_000_000,
    });

    expect(manifest.calls.map((c) => [c.ok, c.status, c.rows])).toEqual([
      [false, 429, 0],
      [false, 'api_error:50011', 0],
      [false, 'empty', 0],
      [false, 'invalid_shape', 0],
    ]);
    expect(manifest.errors).toEqual([
      { call: ratioUrl, status: 429 },
      { call: takerUrl, status: 'api_error:50011' },
      { call: oiUrl, status: 'empty' },
      { call: liqUrl, status: 'invalid_shape' },
    ]);
    expect(records.map((r) => r.response)).toEqual([takerBody, oiBody, liqBody]);
  });

  it('11b. a call is ok only when every row is usable and the series is current', async () => {
    const ts = 3_000_000_000_000;
    const statusesFor = async (handler: (url: string) => FakeResponse): Promise<Array<[boolean, unknown, number, number]>> => {
      const { manifest, records } = await collectSnapshot(makeFakeClient(handler), { coins: ['BTC'], now: () => ts });
      expect(records).toHaveLength(4);
      return manifest.calls.map((c) => [c.ok, c.status, c.rows, c.invalidRows]);
    };
    const stat = (rows: unknown[]) => ({ code: '0', msg: '', data: rows });
    const fresh = String(ts - 60_000);
    const one = (url: string, rows2: unknown[], rows3: unknown[]): FakeResponse => {
      if (url.includes('liquidation-orders')) return { data: emptyLiq, error: null };
      return { data: stat(url.includes('long-short-account-ratio') ? rows2 : rows3), error: null };
    };

    // Current and clean.
    expect(await statusesFor((url) => one(url, [[fresh, '3.19']], [[fresh, '1', '2']]))).toEqual([
      [true, 'ok', 1, 0],
      [true, 'ok', 1, 0],
      [true, 'ok', 1, 0],
      [true, 'ok', 0, 0],
    ]);
    // A value that is not a number makes the call unusable, though the row is still stored.
    expect((await statusesFor((url) => one(url, [[fresh, '3.19'], [fresh, 'n/a']], [[fresh, '1', '']])))).toEqual([
      [false, 'invalid_rows', 1, 1],
      [false, 'empty', 0, 1],
      [false, 'empty', 0, 1],
      [true, 'ok', 0, 0],
    ]);
    // The newest row may be 20 minutes old, not more.
    const edge = String(ts - STAT_MAX_AGE_MS);
    const old = String(ts - STAT_MAX_AGE_MS - 1);
    expect((await statusesFor((url) => one(url, [[edge, '1']], [[old, '1', '2']]))).map((c) => c[1])).toEqual(['ok', 'stale', 'stale', 'ok']);
    expect(STAT_MAX_AGE_MS).toBe(1_200_000);

    // A liquidation page that cannot be read is not a quiet coin.
    const unreadable = { code: '0', msg: '', data: [{ instFamily: 'BTC-USDT', details: Array.from({ length: 100 }, () => ({ ts: 'x', sz: '1', bkPx: '1' })) }] };
    const wrongCoin = liqEnvelope([ts - 1000]);
    const liq = (body: unknown) => (url: string): FakeResponse =>
      url.includes('liquidation-orders') ? { data: body, error: null } : one(url, [[fresh, '1']], [[fresh, '1', '2']]);
    expect((await statusesFor(liq(unreadable)))[3]).toEqual([false, 'invalid_rows', 0, 100]);
    const eth = await collectSnapshot(makeFakeClient(liq(wrongCoin)), { coins: ['ETH'], now: () => ts });
    expect(eth.manifest.calls[3]).toMatchObject({ ok: false, status: 'invalid_rows', rows: 0, invalidRows: 1 });
    expect(eth.manifest.errors).toEqual([{ call: liquidationUrl('ETH', null), status: 'invalid_rows' }]);
    expect(eth.records[3].response).toBe(wrongCoin);
    // A page with a bad row ends the paging of that coin, although it is full and recent.
    const fullWithBadRow = { code: '0', msg: '', data: [{ instFamily: 'BTC-USDT', details: [...descendingRange(ts - 1000, 99).map(fill), { ts: 'x' }] }] };
    const paged = makeFakeClient(liq(fullWithBadRow));
    const stopped = await collectSnapshot(paged, { coins: ['BTC'], now: () => ts });
    expect(paged.urls.filter((u) => u.includes('liquidation-orders'))).toEqual([liquidationUrl('BTC', null)]);
    expect(stopped.manifest.calls[3]).toMatchObject({ status: 'invalid_rows', rows: 99, invalidRows: 1 });
    // The time of a statistics row is digits only.
    expect(parseStat({ data: [['-100', '1'], ['1.5', '1'], ['100', '1']] }, 2)).toEqual({ rows: 1, invalidRows: 2, firstTs: 100, lastTs: 100 });

    // The revision the runner passes is written into the manifest, null without one.
    expect(eth.manifest.rev).toBeNull();
    const withRev = await collectSnapshot(makeFakeClient(liq(emptyLiq)), { coins: ['BTC'], now: () => ts, rev: 'abc1234' });
    expect(withRev.manifest.rev).toBe('abc1234');
  });

  it('12. collectSnapshot stops calling after MAX_RUN_MS deadline', async () => {
    expect(MAX_RUN_MS).toBe(1_200_000);
    const times = [5_000_000_000, 5_000_000_000, 5_000_000_000 + MAX_RUN_MS + 1];
    const now = () => (times.length > 1 ? times.shift()! : times[0]);
    const client = makeFakeClient(statHandlerAt(5_000_000_000 + MAX_RUN_MS));

    const { manifest } = await collectSnapshot(client, { coins: ['BTC'], now });

    expect(client.urls).toEqual([statUrl('long_short', 'BTC')]);
    expect(manifest.calls.map((c) => c.status)).toEqual(['ok', 'deadline', 'deadline', 'deadline']);
  });

  it('12b. a skipped call is listed as an error, and row bounds do not depend on row order', async () => {
    const times = [5_000_000_000, 5_000_000_000, 5_000_000_000 + MAX_RUN_MS + 1];
    const now = () => (times.length > 1 ? times.shift()! : times[0]);
    const { manifest } = await collectSnapshot(makeFakeClient(statHandlerAt(5_000_000_000 + MAX_RUN_MS)), { coins: ['BTC'], now });
    expect(manifest.errors).toEqual([
      { call: statUrl('taker_volume', 'BTC'), status: 'deadline' },
      { call: statUrl('oi_volume', 'BTC'), status: 'deadline' },
      { call: liquidationUrl('BTC', null), status: 'deadline' },
    ]);

    // Rows listed oldest first give the same bounds as rows listed newest first.
    expect(parseStat({ data: [['100', '1'], ['300', '2.5'], ['200', '-3']] }, 2)).toEqual({ rows: 3, invalidRows: 0, firstTs: 100, lastTs: 300 });
    expect(parseLiquidations(liqEnvelope([100, 300, 200]), 'BTC')).toMatchObject({ firstTs: 100, lastTs: 300 });
    // Every field after the time must be a number written as a string.
    expect(parseStat({ data: [['100', 2], ['200', null], ['300', '1.5'], ['400', 'n/a'], ['500', ''], ['600', '1e5']] }, 2)).toEqual({ rows: 1, invalidRows: 5, firstTs: 300, lastTs: 300 });
  });

  it('12c. liquidation paging stops at the lookback floor and continues one millisecond inside it', async () => {
    const floor = 10_000_000_000 - LIQ_LOOKBACK_MS;
    const run = async (oldest: number): Promise<string[]> => {
      const page1 = liqEnvelope(descendingRange(oldest + 99, 100));
      const client = makeFakeClient((url) => {
        if (!url.includes('liquidation-orders')) return statHandlerAt(10_000_000_000)(url);
        return url.includes('after=') ? { data: emptyLiq, error: null } : { data: page1, error: null };
      });
      const { manifest } = await collectSnapshot(client, { coins: ['BTC'], now: () => 10_000_000_000 });
      expect(manifest.errors).toEqual([]);
      return client.urls.filter((u) => u.includes('liquidation-orders'));
    };
    expect(await run(floor)).toEqual([liquidationUrl('BTC', null)]);
    expect(await run(floor + 1)).toEqual([liquidationUrl('BTC', null), liquidationUrl('BTC', floor + 2)]);
  });

  describe('second review', () => {
    const RUN = 10_000_000_000;
    const group = (tsList: number[], extra: Record<string, unknown> = {}) => ({
      code: '0', msg: '', data: [{ instFamily: 'BTC-USDT', instId: 'BTC-USDT-SWAP', details: tsList.map(fill), ...extra }],
    });
    const stat = (rows: unknown[]) => ({ code: '0', msg: '', data: rows });
    const fresh = (url: string, at: number): FakeResponse =>
      url.includes('liquidation-orders')
        ? { data: emptyLiq, error: null }
        : { data: stat([url.includes('long-short-account-ratio') ? [String(at), '1'] : [String(at), '1', '2']]), error: null };
    const liquidations = async (pages: (url: string) => unknown) => {
      const client = makeFakeClient((url) => (url.includes('liquidation-orders') ? { data: pages(url), error: null } : fresh(url, RUN - 60_000)));
      const { manifest } = await collectSnapshot(client, { coins: ['BTC'], now: () => RUN });
      return {
        requests: client.urls.filter((u) => u.includes('liquidation-orders')).length,
        calls: manifest.calls.filter((c) => c.call === 'liquidations').map((c) => [c.page, c.status]),
      };
    };

    it('stops as stuck on a page that holds a fill at or after its cursor', async () => {
      const first = descendingRange(RUN - 1000, 100);
      const oldest = first[99];
      // The cursor is oldest + 1, so a fill 40 ms newer was not asked for: the cursor was ignored.
      for (const second of [[oldest + 40], [oldest + 1], [...first.slice(1), oldest - 5]]) {
        expect(await liquidations((url) => group(url.includes('after=') ? second : first))).toEqual({
          requests: 2, calls: [[1, 'ok'], [2, 'stuck']],
        });
      }
      expect(await liquidations((url) => group(url.includes('after=') ? [oldest, oldest - 5] : first))).toEqual({
        requests: 2, calls: [[1, 'ok'], [2, 'ok']],
      });
    });

    it('keeps paging after a page with more fills than the limit', async () => {
      const first = descendingRange(RUN - 1000, 101);
      expect(await liquidations((url) => group(url.includes('after=') ? [] : first))).toEqual({ requests: 2, calls: [[1, 'ok'], [2, 'ok']] });
    });

    it('refuses a group of another instrument and a number too large to read', async () => {
      expect(parseLiquidations(group([5], { instId: 'ETH-USDT-SWAP' }), 'BTC')).toMatchObject({ rows: 0, invalidRows: 1 });
      expect(parseLiquidations(group([5], { instId: 7 }), 'BTC')).toMatchObject({ rows: 0, invalidRows: 1 });
      // The same coin against another quote currency is another family.
      expect(parseLiquidations(group([5], { instId: 'BTC-USD-SWAP' }), 'BTC')).toMatchObject({ rows: 0, invalidRows: 1 });
      expect(parseLiquidations(group([5]), 'BTC')).toMatchObject({ rows: 1, invalidRows: 0 });
      const huge = '9'.repeat(310);
      expect(parseStat({ data: [['100', huge]] }, 2)).toMatchObject({ rows: 0, invalidRows: 1 });
      expect(parseLiquidations({ data: [{ instFamily: 'BTC-USDT', details: [{ ...fill(5), sz: huge }] }] }, 'BTC')).toMatchObject({ rows: 0, invalidRows: 1 });
    });

    it('judges the age of a series when its answer arrived, and refuses a time ahead of it', async () => {
      const statusAt = async (rowTime: number, receivedAfter: number): Promise<unknown> => {
        // The run starts at RUN, every later clock reading is receivedAfter later.
        let reads = 0;
        const now = () => (reads++ === 0 ? RUN : RUN + receivedAfter);
        const { manifest } = await collectSnapshot(makeFakeClient((url) => fresh(url, rowTime)), { coins: ['BTC'], now });
        return manifest.calls[0].status;
      };
      const NINETEEN = 19 * 60_000;
      expect(await statusAt(RUN - 5 * 60_000, NINETEEN)).toBe('stale');
      expect(await statusAt(RUN + NINETEEN - STAT_MAX_AGE_MS, NINETEEN)).toBe('ok');
      expect(await statusAt(RUN + STAT_MAX_LEAD_MS, 0)).toBe('ok');
      expect(await statusAt(RUN + STAT_MAX_LEAD_MS + 1, 0)).toBe('future');
      // Microseconds sent as milliseconds.
      expect(await statusAt(RUN * 1000, 0)).toBe('future');
      expect(STAT_MAX_LEAD_MS).toBe(60_000);
    });
  });

  it('13. main writes snapshots on 0/2/1 exits and skips writing on dry-run', async () => {
    vi.spyOn(console, 'log').mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    const okDir = makeTempDir();
    expect(await main(['--out', okDir, '--coins', 'BTC'], makeFakeClient(freshStatHandler))).toBe(0);
    const okFiles = snapshotFiles(okDir);
    expect(okFiles).toHaveLength(1);
    expect(readSnapshot(okFiles[0])).toHaveLength(5);
    expect(errorSpy.mock.calls.at(-1)?.[0]).toContain('(4 of 4 calls ok)');

    const partialDir = makeTempDir();
    const partialClient = makeFakeClient((url) =>
      url.includes('open-interest-volume') ? { data: null, error: { call: url, status: 503 } } : freshStatHandler(url)
    );
    expect(await main(['--out', partialDir, '--coins', 'BTC'], partialClient)).toBe(2);
    expect(errorSpy.mock.calls.at(-1)?.[0]).toContain('(3 of 4 calls ok)');

    const failDir = makeTempDir();
    const failClient = makeFakeClient((url) => ({ data: null, error: { call: url, status: 404 } }));
    expect(await main(['--out', failDir, '--coins', 'BTC'], failClient)).toBe(1);
    expect(readSnapshot(snapshotFiles(failDir)[0])).toHaveLength(1);

    const dryDir = makeTempDir();
    expect(await main(['--dry-run'], makeFakeClient(freshStatHandler))).toBe(0);
    expect(await main(['--out', dryDir, '--dry-run'], makeFakeClient(freshStatHandler))).toBe(0);
    expect(readdirSync(dryDir)).toEqual([]);
  });

  it('14. exitCodeFor separates complete, partial and empty runs', () => {
    const call = (ok: boolean) => ({
      call: 'stat' as const,
      series: 'long_short' as const,
      coin: 'BTC',
      page: null,
      ok,
      status: ok ? 'ok' : 500,
      rows: 0,
      invalidRows: 0,
      firstTs: null,
      lastTs: null,
      requestedAt: 0,
      receivedAt: 0,
    });
    expect(exitCodeFor({ ...baseManifest(0), calls: [call(true), call(true)] })).toBe(0);
    expect(exitCodeFor({ ...baseManifest(0), calls: [call(true), call(false)] })).toBe(2);
    expect(exitCodeFor({ ...baseManifest(0), calls: [call(false), call(false)] })).toBe(1);
    expect(exitCodeFor({ ...baseManifest(0), calls: [] })).toBe(1);
  });

  it('15. parseArgs parses defaults, custom coins, dry-run, and rejects invalid arguments', () => {
    expect(parseArgs(['--out', '/x'])).toEqual({
      out: '/x',
      coins: ['BTC', 'ETH', 'BNB', 'SOL', 'XRP', 'ADA', 'DOGE', 'AVAX', 'DOT', 'LINK'],
      dryRun: false,
    });
    expect(parseArgs(['--dry-run'])).toEqual({
      out: null,
      coins: ['BTC', 'ETH', 'BNB', 'SOL', 'XRP', 'ADA', 'DOGE', 'AVAX', 'DOT', 'LINK'],
      dryRun: true,
    });
    expect(parseArgs(['--out', '/x', '--coins', 'BTC,SOL'])).toEqual({
      out: '/x',
      coins: ['BTC', 'SOL'],
      dryRun: false,
    });

    const twentyCoins = Array.from({ length: 20 }, (_, i) => `C${String(i + 1).padStart(2, '0')}`).join(',');
    expect(parseArgs(['--out', '/x', '--coins', twentyCoins]).coins).toHaveLength(20);

    const twentyOneCoins = Array.from({ length: 21 }, (_, i) => `C${String(i + 1).padStart(2, '0')}`).join(',');
    const bad: string[][] = [
      [],
      ['--out'],
      ['--out', ''],
      ['--nope', '1'],
      ['out', '/x'],
      ['--out', '/x', '--coins', 'btc'],
      ['--out', '/x', '--coins', ''],
      ['--out', '/x', '--coins', 'BTC,'],
      ['--out', '/x', '--coins', 'BTC,BTC'],
      ['--out', '/x', '--coins', 'BTC', '--coins', 'ETH'],
      ['--out', '/x', '--out', '/y'],
      ['--out', '/x', '--coins', twentyOneCoins],
    ];
    for (const argv of bad) expect(() => parseArgs(argv), JSON.stringify(argv)).toThrow();
  });

  it('16. exports expected rate-limit, lookback, and series width constants', () => {
    expect(MIN_GAP_MS).toBe(500);
    expect(LIQ_LOOKBACK_MS).toBe(7_200_000);
    expect(STAT_WIDTH).toEqual({ long_short: 2, taker_volume: 3, oi_volume: 3 });
  });
});
