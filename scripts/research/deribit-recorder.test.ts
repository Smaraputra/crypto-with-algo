// @vitest-environment node
import { mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  bookSummaryUrl,
  collectSnapshot,
  dvolUrl,
  envelopeProblem,
  exitCodeFor,
  main,
  MAX_RUN_MS,
  parseArgs,
  parseBookSummary,
  parseDvol,
  snapshotRelPath,
  summarizeBook,
  writeSnapshot,
  type CallRecord,
  type DeribitManifest,
  type JsonClient,
} from './deribit-recorder';

const optionRow = {"high": null, "low": null, "last": null, "instrument_name": "SOL_USDC-26MAR27-112-P", "bid_price": 44.08, "ask_price": 46.03, "open_interest": 0.0, "mark_price": 45.03513326, "interest_rate": 0.0, "creation_timestamp": 1795946261029, "estimated_delivery_price": 69.5515, "price_change": null, "volume": 0.0, "mark_iv": 77.43, "underlying_price": 69.6674, "underlying_index": "SOL_USDC-26MAR27", "base_currency": "SOL", "quote_currency": "USDC", "volume_usd": 0.0, "mid_price": 45.055};
const futureRow = {"high": 60015.0, "low": 58787.5, "last": 58845.0, "instrument_name": "BTC-29JAN27", "bid_price": 58957.5, "ask_price": 58980.0, "open_interest": 36306760, "mark_price": 58971.8, "creation_timestamp": 1795946262010, "estimated_delivery_price": 58575.18, "price_change": -1.749, "volume": 15.32248679, "base_currency": "BTC", "quote_currency": "USD", "volume_usd": 914320.0, "mid_price": 58968.75};
const bookEnvelope = (rows: unknown[]) => ({ jsonrpc: '2.0', result: rows, usIn: 1795946261017753, usOut: 1795946261107511, usDiff: 89758, testnet: false });
const dvolEnvelope = { jsonrpc: '2.0', result: { data: [[1795945620000, 56.05, 56.06, 56.05, 56.06], [1795945680000, 56.06, 56.08, 56.06, 56.08]], continuation: null }, usIn: 1795946262833438, usOut: 1795946262833660, usDiff: 222, testnet: false };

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
  const dir = mkdtempSync(join(tmpdir(), 'deribit-rec-'));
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

const TWO_HOURS_MS = 7_200_000;

/** A clock that returns `start`, then adds `step` on every later call. */
function steppingClock(start: number, step: number): () => number {
  let clock = start;
  return () => {
    const current = clock;
    clock += step;
    return current;
  };
}

function okHandler(url: string): FakeResponse {
  return url.includes('get_volatility_index_data')
    ? { data: dvolEnvelope, error: null }
    : { data: bookEnvelope([optionRow]), error: null };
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
  const root = join(outDir, 'deribit-snapshots');
  const files: string[] = [];
  for (const dateDir of readdirSync(root)) {
    for (const file of readdirSync(join(root, dateDir))) files.push(join(root, dateDir, file));
  }
  return files;
}

const baseManifest = (ts: number): DeribitManifest => ({
  manifest: true,
  schema: 1,
  source: 'deribit',
  ts,
  calls: [],
  errors: [],
  durationMs: 25,
});

describe('deribit-recorder', () => {
  it('1. builds bookSummaryUrl and dvolUrl', () => {
    expect(bookSummaryUrl('USDC', 'option')).toBe(
      'https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=USDC&kind=option'
    );
    expect(bookSummaryUrl('BTC', 'future')).toBe(
      'https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=BTC&kind=future'
    );
    expect(dvolUrl('BTC', 1000, 2000)).toBe(
      'https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&start_timestamp=1000&end_timestamp=2000&resolution=60'
    );
  });

  it('2. parseBookSummary preserves the result reference and counts valid rows', () => {
    const rows = [optionRow, futureRow];
    const parsed = parseBookSummary(bookEnvelope(rows));
    expect(parsed).toEqual({ result: rows, rows: 2, invalidRows: 0 });
    expect(parsed!.result).toBe(rows);
  });

  it('3. parseBookSummary counts invalid rows while keeping the full result array', () => {
    const parsed = parseBookSummary(bookEnvelope([optionRow, null, {}, { instrument_name: '' }, 'x', [1]]));
    expect(parsed!.rows).toBe(1);
    expect(parsed!.invalidRows).toBe(5);
    expect(parsed!.result).toHaveLength(6);
  });

  it('4. parseBookSummary returns null on invalid shapes and accepts an empty array', () => {
    for (const bad of [null, 'x', [], {}, { result: {} }, { result: 'x' }]) {
      expect(parseBookSummary(bad)).toBeNull();
    }
    expect(parseBookSummary({ result: [] })).toEqual({ result: [], rows: 0, invalidRows: 0 });
  });

  it('5. summarizeBook counts mark_iv and groups valid rows by base_currency', () => {
    const summary = summarizeBook([
      optionRow,
      futureRow,
      { instrument_name: 'A', mark_iv: 0 },
      { instrument_name: 'B', mark_iv: '55' },
      { instrument_name: 'C', base_currency: '', mark_iv: 12.5 },
      null,
    ]);
    expect(summary).toEqual({ withMarkIv: 2, byBase: { SOL: 1, BTC: 1, unknown: 3 } });
  });

  it('6. parseDvol counts 5-number rows, reads the continuation and rejects bad envelopes', () => {
    expect(parseDvol(dvolEnvelope)).toEqual({ rows: 2, invalidRows: 0, continuation: null });

    const mixed = parseDvol({
      result: {
        data: [[1, 2, 3, 4, 5], [1, 2, 3, 4], [1, 2, 3, 4, 'x'], [1, 2, 3, 4, Infinity], 'x', [1, 2, 3, 4, 5, 6]],
        continuation: 1623110400000,
      },
    });
    expect(mixed).toEqual({ rows: 1, invalidRows: 5, continuation: 1623110400000 });
    expect(parseDvol({ result: { data: [], continuation: 'x' } })).toEqual({ rows: 0, invalidRows: 0, continuation: null });

    for (const bad of [null, {}, { result: [] }, { result: { data: 'x' } }]) {
      expect(parseDvol(bad)).toBeNull();
    }
  });

  it('6b. envelopeProblem names error envelopes and testnet answers', () => {
    expect(envelopeProblem(bookEnvelope([optionRow]))).toBeNull();
    expect(envelopeProblem(dvolEnvelope)).toBeNull();
    expect(envelopeProblem(null)).toBe('invalid_shape');
    expect(envelopeProblem([])).toBe('invalid_shape');
    expect(envelopeProblem({ jsonrpc: '2.0', error: { code: 10028, message: 'too_many_requests' } })).toBe('rpc_error:10028');
    expect(envelopeProblem({ error: { message: 'x' } })).toBe('rpc_error:unknown');
    expect(envelopeProblem({ ...bookEnvelope([optionRow]), testnet: true })).toBe('testnet');
  });

  it('7. snapshotRelPath formats UTC dates and times', () => {
    expect(snapshotRelPath(Date.UTC(2026, 10, 29, 8, 52, 3))).toBe(
      'deribit-snapshots/2026-11-29/2026-11-29T08-52-03Z.jsonl.gz'
    );
    expect(snapshotRelPath(Date.UTC(2027, 0, 1, 0, 0, 0))).toBe(
      'deribit-snapshots/2027-01-01/2027-01-01T00-00-00Z.jsonl.gz'
    );
  });

  it('8. writeSnapshot writes gzipped jsonl with private permissions and leaves no temp file', () => {
    const dir = makeTempDir();
    const ts = Date.UTC(2026, 10, 29, 8, 52, 3);
    const manifest = baseManifest(ts);
    const records: CallRecord[] = [
      { call: 'book_summary', currency: 'BTC', kind: 'option', requestedAt: ts + 1, receivedAt: ts + 2, rows: 1, response: bookEnvelope([optionRow]) },
      { call: 'dvol', currency: 'BTC', kind: null, requestedAt: ts + 3, receivedAt: ts + 4, rows: 2, response: dvolEnvelope },
    ];

    const outPath = writeSnapshot(dir, manifest, records);
    expect(outPath).toBe(join(dir, snapshotRelPath(ts)));
    expect(readSnapshot(outPath)).toEqual([manifest, records[0], records[1]]);

    expect(statSync(outPath).mode & 0o777).toBe(0o600);
    expect(statSync(outPath).nlink).toBe(1);
    expect(statSync(dirname(outPath)).mode & 0o777).toBe(0o700);
    expect(readdirSync(dirname(outPath))).toEqual(['2026-11-29T08-52-03Z.jsonl.gz']);
  });

  it('9. writeSnapshot never replaces an existing snapshot, even with different content', () => {
    const dir = makeTempDir();
    const ts = Date.UTC(2026, 10, 29, 8, 52, 3);
    const first = baseManifest(ts);
    const outPath = writeSnapshot(dir, first, []);
    const before = readFileSync(outPath);

    const second: DeribitManifest = { ...first, durationMs: 999 };
    const record: CallRecord = { call: 'dvol', currency: 'ETH', kind: null, requestedAt: 1, receivedAt: 2, rows: 2, response: dvolEnvelope };
    expect(() => writeSnapshot(dir, second, [record])).toThrow(/snapshot exists/);

    expect(readFileSync(outPath).equals(before)).toBe(true);
    expect(readSnapshot(outPath)).toEqual([first]);
    // The refused write leaves no temp file behind.
    expect(readdirSync(dirname(outPath))).toEqual(['2026-11-29T08-52-03Z.jsonl.gz']);
  });

  it('10. collectSnapshot calls one at a time, in order, with a two hour volatility window', async () => {
    const now = steppingClock(1_000_000_000, 10);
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
        return okHandler(url);
      },
    };

    const { manifest, records } = await collectSnapshot(client, { currencies: ['BTC', 'USDC'], dvol: ['BTC'], now });

    expect(maxInFlight).toBe(1);
    expect(urls).toEqual([
      'https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=BTC&kind=option',
      'https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=BTC&kind=future',
      'https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=USDC&kind=option',
      'https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=USDC&kind=future',
      `https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&start_timestamp=${1_000_000_000 - TWO_HOURS_MS}&end_timestamp=1000000000&resolution=60`,
    ]);

    expect(manifest).toMatchObject({ manifest: true, schema: 1, source: 'deribit', ts: 1_000_000_000, errors: [], durationMs: 110 });
    expect(manifest.calls.map((c) => [c.ok, c.status])).toEqual(Array.from({ length: 5 }, () => [true, 'ok']));

    expect(records).toHaveLength(5);
    expect(records[0]).toEqual({
      call: 'book_summary',
      currency: 'BTC',
      kind: 'option',
      requestedAt: 1_000_000_010,
      receivedAt: 1_000_000_020,
      rows: 1,
      response: bookEnvelope([optionRow]),
    });
    expect(manifest.calls[0]).toEqual({
      call: 'book_summary',
      currency: 'BTC',
      kind: 'option',
      ok: true,
      status: 'ok',
      rows: 1,
      invalidRows: 0,
      withMarkIv: 1,
      byBase: { SOL: 1 },
      requestedAt: 1_000_000_010,
      receivedAt: 1_000_000_020,
    });
    expect(records[4]).toEqual({
      call: 'dvol',
      currency: 'BTC',
      kind: null,
      requestedAt: 1_000_000_090,
      receivedAt: 1_000_000_100,
      rows: 2,
      response: dvolEnvelope,
    });
    expect(manifest.calls[4]).toMatchObject({ call: 'dvol', kind: null, rows: 2, invalidRows: 0, withMarkIv: null, byBase: null });
  });

  it('11. collectSnapshot keeps every body that arrived and names each failure', async () => {
    const optionUrl = bookSummaryUrl('BTC', 'option');
    const futureUrl = bookSummaryUrl('BTC', 'future');
    const usdcOptionUrl = bookSummaryUrl('USDC', 'option');
    const usdcFutureUrl = bookSummaryUrl('USDC', 'future');
    const rpcError = { jsonrpc: '2.0', error: { code: 10028, message: 'too_many_requests' }, testnet: false };
    const truncated = { ...dvolEnvelope, result: { ...dvolEnvelope.result, continuation: 1795945000000 } };
    const dvolWithBadRow = { ...dvolEnvelope, result: { data: [[1795945620000, 56.05, 56.06, 56.05, 56.06], [1, 2, 3]], continuation: null } };

    const client = makeFakeClient((url) => {
      if (url === optionUrl) return { data: null, error: { call: url, status: 404 } };
      if (url === futureUrl) return { data: { result: 'x' }, error: null };
      if (url === usdcOptionUrl) return { data: rpcError, error: null };
      if (url === usdcFutureUrl) return { data: bookEnvelope([null, { instrument_name: '' }]), error: null };
      if (url.includes('currency=BTC')) return { data: truncated, error: null };
      return { data: dvolWithBadRow, error: null };
    });

    const { manifest, records } = await collectSnapshot(client, {
      currencies: ['BTC', 'USDC'],
      dvol: ['BTC', 'ETH'],
      now: () => 2_000_000_000,
    });

    expect(manifest.calls.map((c) => [c.ok, c.status, c.rows, c.invalidRows])).toEqual([
      [false, 404, 0, 0],
      [false, 'invalid_shape', 0, 0],
      [false, 'rpc_error:10028', 0, 0],
      [false, 'empty', 0, 2],
      [false, 'truncated', 2, 0],
      [true, 'ok', 1, 1],
    ]);
    expect(manifest.errors).toEqual([
      { call: optionUrl, status: 404 },
      { call: futureUrl, status: 'invalid_shape' },
      { call: usdcOptionUrl, status: 'rpc_error:10028' },
      { call: usdcFutureUrl, status: 'empty' },
      { call: dvolUrl('BTC', 2_000_000_000 - TWO_HOURS_MS, 2_000_000_000), status: 'truncated' },
    ]);
    expect(manifest.calls[0]).toMatchObject({ withMarkIv: null, byBase: null });
    expect(manifest.calls[3]).toMatchObject({ withMarkIv: 0, byBase: {} });

    // Only the call with no body has no record. Every other body is stored exactly as received.
    expect(records.map((r) => r.response)).toEqual([
      { result: 'x' },
      rpcError,
      bookEnvelope([null, { instrument_name: '' }]),
      truncated,
      dvolWithBadRow,
    ]);
    expect(records[4].response).toBe(dvolWithBadRow);
    expect(records.map((r) => r.rows)).toEqual([0, 0, 0, 2, 1]);
  });

  it('11b. collectSnapshot stops calling after the run deadline', async () => {
    // The clock jumps past the deadline while the first call is in flight.
    const times = [5_000_000_000, 5_000_000_000, 5_000_000_000 + MAX_RUN_MS + 1];
    const now = () => (times.length > 1 ? times.shift()! : times[0]);
    const client = makeFakeClient(okHandler);

    const { manifest, records } = await collectSnapshot(client, { currencies: ['BTC'], dvol: ['BTC'], now });

    expect(client.urls).toEqual([bookSummaryUrl('BTC', 'option')]);
    expect(records).toHaveLength(1);
    expect(manifest.calls.map((c) => c.status)).toEqual(['ok', 'deadline', 'deadline']);
    expect(manifest.calls[1]).toMatchObject({ ok: false, rows: 0, requestedAt: 5_000_000_000 + MAX_RUN_MS + 1, receivedAt: 5_000_000_000 + MAX_RUN_MS + 1 });
    expect(manifest.errors.map((e) => e.status)).toEqual(['deadline', 'deadline']);
    expect(MAX_RUN_MS).toBe(1_200_000);
  });

  it('12. main writes every record, also for a failed run, and reports 0, 2 or 1', async () => {
    vi.spyOn(console, 'log').mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    // All ok: exit 0 and the file holds the manifest plus one line per call.
    const okDir = makeTempDir();
    expect(await main(['--out', okDir, '--currencies', 'BTC', '--dvol', 'BTC'], makeFakeClient(okHandler))).toBe(0);
    const okFiles = snapshotFiles(okDir);
    expect(okFiles).toHaveLength(1);
    expect(okFiles[0].endsWith('.jsonl.gz')).toBe(true);
    const okLines = readSnapshot(okFiles[0]) as Array<Record<string, unknown>>;
    expect(okLines).toHaveLength(4);
    expect(okLines[0]).toMatchObject({ manifest: true, errors: [] });
    expect(okLines.slice(1).map((l) => [l.call, l.kind])).toEqual([
      ['book_summary', 'option'],
      ['book_summary', 'future'],
      ['dvol', null],
    ]);
    expect(okLines[1].response).toEqual(bookEnvelope([optionRow]));
    expect(okLines[3].response).toEqual(dvolEnvelope);
    expect(errorSpy.mock.calls.at(-1)?.[0]).toContain('(3 of 3 calls ok)');

    // Some calls fail: exit 2 and the file is still written.
    const partialDir = makeTempDir();
    const partialClient = makeFakeClient((url) =>
      url.includes('kind=future') ? { data: null, error: { call: url, status: 503 } } : okHandler(url)
    );
    expect(await main(['--out', partialDir, '--currencies', 'BTC', '--dvol', 'BTC'], partialClient)).toBe(2);
    expect(readSnapshot(snapshotFiles(partialDir)[0])).toHaveLength(3);
    expect(errorSpy.mock.calls.at(-1)?.[0]).toContain('(2 of 3 calls ok)');

    // Every call fails: exit 1 and the manifest is still written as evidence.
    const failDir = makeTempDir();
    const failingClient = makeFakeClient((url) => ({ data: null, error: { call: url, status: 404 } }));
    expect(await main(['--out', failDir], failingClient)).toBe(1);
    const failLines = readSnapshot(snapshotFiles(failDir)[0]) as Array<Record<string, unknown>>;
    expect(failLines).toHaveLength(1);
    expect((failLines[0].errors as unknown[]).length).toBe(8);

    // An answer with no usable row is a failure, not a success.
    const emptyDir = makeTempDir();
    const emptyClient = makeFakeClient((url) =>
      url.includes('get_volatility_index_data')
        ? { data: { ...dvolEnvelope, result: { data: [], continuation: null } }, error: null }
        : { data: bookEnvelope([]), error: null }
    );
    expect(await main(['--out', emptyDir, '--currencies', 'BTC', '--dvol', 'BTC'], emptyClient)).toBe(1);

    // A dry run writes nothing, with or without --out.
    const dryDir = makeTempDir();
    expect(await main(['--dry-run'], makeFakeClient(okHandler))).toBe(0);
    expect(await main(['--out', dryDir, '--dry-run'], makeFakeClient(okHandler))).toBe(0);
    expect(readdirSync(dryDir)).toEqual([]);
  });

  it('12b. exitCodeFor separates complete, partial and empty runs', () => {
    const call = (ok: boolean) => ({
      call: 'dvol' as const, currency: 'BTC', kind: null, ok, status: ok ? 'ok' : 500,
      rows: 0, invalidRows: 0, withMarkIv: null, byBase: null, requestedAt: 0, receivedAt: 0,
    });
    expect(exitCodeFor({ ...baseManifest(0), calls: [call(true), call(true)] })).toBe(0);
    expect(exitCodeFor({ ...baseManifest(0), calls: [call(true), call(false)] })).toBe(2);
    expect(exitCodeFor({ ...baseManifest(0), calls: [call(false), call(false)] })).toBe(1);
    expect(exitCodeFor({ ...baseManifest(0), calls: [] })).toBe(1);
  });

  it('13. parseArgs parses defaults, custom lists, dry-run, and rejects invalid arguments', () => {
    expect(parseArgs(['--out', '/x'])).toEqual({
      out: '/x',
      currencies: ['BTC', 'ETH', 'USDC'],
      dvol: ['BTC', 'ETH'],
      dryRun: false,
    });
    expect(parseArgs(['--dry-run'])).toEqual({
      out: null,
      currencies: ['BTC', 'ETH', 'USDC'],
      dvol: ['BTC', 'ETH'],
      dryRun: true,
    });
    expect(parseArgs(['--out', '/x', '--currencies', 'BTC,SOL', '--dvol', 'ETH'])).toEqual({
      out: '/x',
      currencies: ['BTC', 'SOL'],
      dvol: ['ETH'],
      dryRun: false,
    });
    expect(parseArgs(['--out', '/x', '--currencies', 'A1,B2,C3,D4,E5,F6,G7,H8']).currencies).toHaveLength(8);

    const bad: string[][] = [
      [],
      ['--out'],
      ['--out', ''],
      ['--nope', '1'],
      ['out', '/x'],
      ['--out', '/x', '--currencies', 'btc'],
      ['--out', '/x', '--currencies', ''],
      ['--out', '/x', '--dvol', 'BTC,'],
      ['--out', '/x', '--currencies', 'BTC,BTC'],
      ['--out', '/x', '--currencies', 'BTC', '--currencies', 'ETH'],
      ['--out', '/x', '--out', '/y'],
      ['--out', '/x', '--currencies', 'A1,B2,C3,D4,E5,F6,G7,H8,I9'],
    ];
    for (const argv of bad) expect(() => parseArgs(argv), JSON.stringify(argv)).toThrow();
  });
});
