// @vitest-environment node
import { createHash } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { crc32, deflateRawSync } from 'node:zlib';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import {
  CM1_CALENDAR_DAYS,
  CM1_CAP_BYTES,
  CM1_MAX_DROPPED,
  CM1_MIN_FREE_GB,
  CM1_PROBE_DAY,
  CM1_PROBE_SYMBOL,
  CM1_STRESSED_DAYS,
  DATASETS,
  DEFAULT_CONCURRENCY,
  DEFAULT_MIN_FREE_GB,
  FETCH_TIMEOUT_MS,
  HISTORY_END_MS,
  LAST_DAY,
  LAST_MONTH,
  MAX_CONCURRENCY,
  MAX_GAP_RANGES,
  PROGRESS_EVERY_FILES,
  STREAM_IDLE_MS,
  assertDatasetPeriodAllowed,
  assertPeriodAllowed,
  cm1Days,
  downloadZipStreamed,
  isPullSymbol,
  main,
  scanZipRows,
  sha256File,
  symbolFlags,
  type MainDeps,
  type RowLayout,
} from './sandbox-pull-binance';

const HOUR_MS = 3_600_000;
const DAY_MS = 86_400_000;
const FIVE_MIN_MS = 300_000;

function sha256(data: Buffer | string): string {
  return createHash('sha256').update(data).digest('hex');
}

function buildZipWithCrc(name: string, raw: Buffer, method: 0 | 8, crc: number): Buffer {
  const body = method === 8 ? deflateRawSync(raw) : raw;
  const nameBuf = Buffer.from(name, 'utf8');

  const local = Buffer.alloc(30);
  local.writeUInt32LE(0x04034b50, 0);
  local.writeUInt16LE(20, 4);
  local.writeUInt16LE(0, 6);
  local.writeUInt16LE(method, 8);
  local.writeUInt32LE(crc, 14);
  local.writeUInt32LE(body.length, 18);
  local.writeUInt32LE(raw.length, 22);
  local.writeUInt16LE(nameBuf.length, 26);
  local.writeUInt16LE(0, 28);

  const central = Buffer.alloc(46);
  central.writeUInt32LE(0x02014b50, 0);
  central.writeUInt16LE(20, 4);
  central.writeUInt16LE(20, 6);
  central.writeUInt16LE(0, 8);
  central.writeUInt16LE(method, 10);
  central.writeUInt32LE(crc, 16);
  central.writeUInt32LE(body.length, 20);
  central.writeUInt32LE(raw.length, 24);
  central.writeUInt16LE(nameBuf.length, 28);
  central.writeUInt32LE(0, 42);

  const centralStart = local.length + nameBuf.length + body.length;
  const centralSize = central.length + nameBuf.length;

  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(1, 8);
  eocd.writeUInt16LE(1, 10);
  eocd.writeUInt32LE(centralSize, 12);
  eocd.writeUInt32LE(centralStart, 16);

  return Buffer.concat([local, nameBuf, body, central, nameBuf, eocd]);
}

function buildZip(name: string, contents: string, opts: { method?: 0 | 8 } = {}): Buffer {
  return buildZipWithCrc(name, Buffer.from(contents, 'utf8'), opts.method ?? 8, 0x12345678);
}

function buildRealZip(name: string, contents: string): Buffer {
  const raw = Buffer.from(contents, 'utf8');
  return buildZipWithCrc(name, raw, 8, crc32(raw));
}

function checksumText(zipKey: string, zipBuf: Buffer): string {
  const fileName = zipKey.slice(zipKey.lastIndexOf('/') + 1);
  return `${sha256(zipBuf)}  ${fileName}\n`;
}

function putZip(bucket: Map<string, Buffer>, key: string, csvName: string, csvText: string): Buffer {
  const zip = buildZip(csvName, csvText);
  bucket.set(key, zip);
  bucket.set(`${key}.CHECKSUM`, Buffer.from(checksumText(key, zip), 'utf8'));
  return zip;
}

function makeFakeDeps(
  bucket: Map<string, Buffer>,
  overrides: Partial<MainDeps> & {
    fetchRequests?: string[];
    waits?: number[];
    logs?: string[];
  } = {}
): { deps: MainDeps; fetchRequests: string[]; waits: number[]; logs: string[] } {
  const fetchRequests = overrides.fetchRequests ?? [];
  const waits = overrides.waits ?? [];
  const logs = overrides.logs ?? [];

  const listPrefixes =
    overrides.listPrefixes ??
    (async (prefix: string) => {
      const seen = new Set<string>();
      for (const key of bucket.keys()) {
        if (!key.startsWith(prefix)) continue;
        const rest = key.slice(prefix.length);
        const slash = rest.indexOf('/');
        if (slash > 0) {
          seen.add(`${prefix}${rest.slice(0, slash + 1)}`);
        }
      }
      return [...seen].sort();
    });

  const listObjects =
    overrides.listObjects ??
    (async (prefix: string) => {
      const out: { key: string; size: number }[] = [];
      for (const [key, buf] of bucket.entries()) {
        if (key.startsWith(prefix)) out.push({ key, size: buf.length });
      }
      return out.sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
    });

  const fetchFn =
    overrides.fetchFn ??
    ((async (input: string | URL) => {
      const url = String(input);
      fetchRequests.push(url);
      const parsed = new URL(url);
      const key = decodeURIComponent(parsed.pathname.replace(/^\/+/, ''));
      const data = bucket.get(key);
      if (!data) {
        return new Response('Not Found', { status: 404 });
      }
      return new Response(new Uint8Array(data), { status: 200 });
    }) as typeof fetch);

  const deps: MainDeps = {
    fetchFn,
    listPrefixes,
    listObjects,
    freeBytes: overrides.freeBytes ?? (() => 500 * 1e9),
    now: overrides.now ?? (() => Date.UTC(2026, 10, 1, 0, 0, 0)),
    sleep:
      overrides.sleep ??
      (async (ms: number) => {
        waits.push(ms);
      }),
    log:
      overrides.log ??
      ((msg: string) => {
        logs.push(msg);
      }),
  };

  return { deps, fetchRequests, waits, logs };
}

function klineRow(openTime: number, close = '100.5'): string {
  return `${openTime},100,101,99,${close},10,${openTime + 3599_999},1005,5,5,502.5,0`;
}

let dir: string;
const origEnv: Record<string, string | undefined> = {};

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'sandbox-pull-'));
  origEnv.PULL_REV = process.env.PULL_REV;
  origEnv.BINANCE_ARCHIVE_URL = process.env.BINANCE_ARCHIVE_URL;
  delete process.env.PULL_REV;
  delete process.env.BINANCE_ARCHIVE_URL;
});

afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
  if (origEnv.PULL_REV === undefined) delete process.env.PULL_REV;
  else process.env.PULL_REV = origEnv.PULL_REV;
  if (origEnv.BINANCE_ARCHIVE_URL === undefined) delete process.env.BINANCE_ARCHIVE_URL;
  else process.env.BINANCE_ARCHIVE_URL = origEnv.BINANCE_ARCHIVE_URL;
});

describe('constants and datasets', () => {
  it('exports the pinned constants and all 10 datasets', () => {
    expect(HISTORY_END_MS).toBe(1_793_491_200_000);
    expect(LAST_MONTH).toBe('2026-10');
    expect(LAST_DAY).toBe('2026-10-31');
    expect(DEFAULT_MIN_FREE_GB).toBe(60);
    expect(DEFAULT_CONCURRENCY).toBe(8);
    expect(MAX_CONCURRENCY).toBe(16);
    expect(MAX_GAP_RANGES).toBe(50);
    expect(Object.keys(DATASETS).sort()).toEqual([
      'spot-1d',
      'spot-1h',
      'spot-aggtrades',
      'um-1d',
      'um-1h',
      'um-1m',
      'um-5m',
      'um-aggtrades',
      'um-bookdepth',
      'um-bookticker',
      'um-funding',
      'um-metrics',
      'um-premium-1h',
    ]);
  });
});

describe('1. isPullSymbol and symbolFlags', () => {
  it('validates pull symbols, rejecting delivery contracts and path chars while allowing non-ASCII', () => {
    expect(isPullSymbol('BTCUSDT')).toBe(true);
    expect(isPullSymbol('币安USDT')).toBe(true);
    expect(isPullSymbol('1000PEPEUSDT')).toBe(true);

    expect(isPullSymbol('BTCUSDT_210625')).toBe(false);
    expect(isPullSymbol('../BTCUSDT')).toBe(false);
    expect(isPullSymbol('BTC/USDT')).toBe(false);
    expect(isPullSymbol('BTC\\USDT')).toBe(false);
    expect(isPullSymbol('BTC.USDT')).toBe(false);
    expect(isPullSymbol('BTC USDT')).toBe(false);
    expect(isPullSymbol('USDT')).toBe(false);
  });

  it('computes symbolFlags accurately for spot and always [] for um', () => {
    const withBtcAndEth = new Set(['BTCUSDT', 'ETHUSDT', 'BTCUPUSDT', 'JUPUSDT', 'SYRUPUSDT', 'BULLUSDT', 'ETHBEARUSDT', 'FDUSDUSDT']);
    expect(symbolFlags('BTCUPUSDT', 'spot', withBtcAndEth)).toEqual(['leveraged']);
    expect(symbolFlags('BTCUPUSDT', 'spot', new Set(['BTCUPUSDT']))).toEqual([]);
    expect(symbolFlags('JUPUSDT', 'spot', withBtcAndEth)).toEqual([]);
    expect(symbolFlags('SYRUPUSDT', 'spot', withBtcAndEth)).toEqual([]);
    expect(symbolFlags('BULLUSDT', 'spot', new Set(['BULLUSDT']))).toEqual(['leveraged']);
    expect(symbolFlags('ETHBEARUSDT', 'spot', withBtcAndEth)).toEqual(['leveraged']);
    expect(symbolFlags('ETHBEARUSDT', 'spot', new Set(['ETHBEARUSDT']))).toEqual([]);
    expect(symbolFlags('FDUSDUSDT', 'spot', withBtcAndEth)).toEqual(['stableOrFiat']);
    expect(symbolFlags('AEURUSDT', 'spot', new Set(['AEURUSDT']))).toEqual(['stableOrFiat']);
    expect(symbolFlags('PAXGUSDT', 'spot', new Set(['PAXGUSDT']))).toEqual(['stableOrFiat']);

    expect(symbolFlags('BTCUPUSDT', 'um', withBtcAndEth)).toEqual([]);
    expect(symbolFlags('FDUSDUSDT', 'um', withBtcAndEth)).toEqual([]);
  });
});

describe('2. assertPeriodAllowed and CLI validation', () => {
  it('allows periods up to 2026-10 / 2026-10-31 and rejects later or malformed ones', () => {
    expect(() => assertPeriodAllowed('2026-10')).not.toThrow();
    expect(() => assertPeriodAllowed('2026-10-31')).not.toThrow();

    expect(() => assertPeriodAllowed('2026-11')).toThrow();
    expect(() => assertPeriodAllowed('2026-11-01')).toThrow();
    expect(() => assertPeriodAllowed('2027-01')).toThrow();
    expect(() => assertPeriodAllowed('2026-1')).toThrow();
    expect(() => assertPeriodAllowed('2026-02-30')).toThrow();
  });

  it('returns exit 64 for --to-month 2026-11 and invalid CLI invocations', async () => {
    const bucket = new Map<string, Buffer>();
    const { deps } = makeFakeDeps(bucket);

    expect(await main(['plan', '--dataset', 'spot-1h', '--dir', dir, '--to-month', '2026-11'], deps)).toBe(64);
    expect(await main(['unknown', '--dir', dir], deps)).toBe(64);
    expect(await main(['plan', '--dataset', 'spot-1h', '--dir', dir, '--dir', dir], deps)).toBe(64);
    expect(await main(['plan', '--dataset', 'spot-1h', '--dir'], deps)).toBe(64);
    expect(await main(['fetch', '--dir', dir, '--concurrency', '17'], deps)).toBe(64);
    expect(await main(['fetch', '--dir', dir, '--min-free-gb', '-1'], deps)).toBe(64);
    expect(await main(['verify', '--dir', dir, '--bogus', '1'], deps)).toBe(64);
  });
});

describe('3. plan for spot-1h', () => {
  it('plans interior daily holes, trailing daily month, ignores Nov & delivery, records flags/totals, and refuses second plan', async () => {
    process.env.PULL_REV = '  abc123  ';
    const bucket = new Map<string, Buffer>();

    // BTCUSDT: monthly 2026-07, 2026-09, and 2026-11 (ignored); daily fills 2026-08 hole & 2026-10 trailing
    const m07 = 'data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2026-07.zip';
    const m09 = 'data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2026-09.zip';
    const m11 = 'data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2026-11.zip';
    const d08 = 'data/spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2026-08-01.zip';
    const d10 = 'data/spot/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2026-10-01.zip';

    putZip(bucket, m07, 'BTCUSDT-1h-2026-07.csv', klineRow(Date.UTC(2026, 6, 1)));
    putZip(bucket, m09, 'BTCUSDT-1h-2026-09.csv', klineRow(Date.UTC(2026, 8, 1)));
    putZip(bucket, m11, 'BTCUSDT-1h-2026-11.csv', klineRow(Date.UTC(2026, 10, 1)));
    putZip(bucket, d08, 'BTCUSDT-1h-2026-08-01.csv', klineRow(Date.UTC(2026, 7, 1)));
    putZip(bucket, d10, 'BTCUSDT-1h-2026-10-01.csv', klineRow(Date.UTC(2026, 9, 1)));

    // BTCUPUSDT: flagged leveraged (BTCUSDT is listed)
    const up09 = 'data/spot/monthly/klines/BTCUPUSDT/1h/BTCUPUSDT-1h-2026-09.zip';
    putZip(bucket, up09, 'BTCUPUSDT-1h-2026-09.csv', klineRow(Date.UTC(2026, 8, 1)));

    // Delivery symbol ignored
    const deliv = 'data/spot/monthly/klines/BTCUSDT_210625/1h/BTCUSDT_210625-1h-2026-09.zip';
    putZip(bucket, deliv, 'BTCUSDT_210625-1h-2026-09.csv', klineRow(Date.UTC(2026, 8, 1)));

    const { deps, logs } = makeFakeDeps(bucket);
    const code = await main(['plan', '--dataset', 'spot-1h', '--dir', dir], deps);
    expect(code).toBe(0);

    const planPath = join(dir, 'plan.json');
    expect(existsSync(planPath)).toBe(true);
    const rawPlan = readFileSync(planPath, 'utf8');
    expect(rawPlan.endsWith('\n')).toBe(true);
    const plan = JSON.parse(rawPlan);

    expect(plan.schema).toBe(1);
    expect(plan.dataset).toBe('spot-1h');
    expect(plan.fromMonth).toBeNull();
    expect(plan.toMonth).toBe('2026-10');
    expect(plan.historyEnd).toBe('2026-11-01T00:00:00Z');
    expect(plan.createdAt).toBe('2026-11-01T00:00:00.000Z');
    expect(plan.rev).toBe('abc123');

    expect(plan.symbols).toEqual([
      { symbol: 'BTCUPUSDT', flags: ['leveraged'], files: 1 },
      { symbol: 'BTCUSDT', flags: [], files: 4 },
    ]);

    const expectedKeys = [d08, d10, m07, m09, up09].sort();
    expect(plan.files.map((f: { key: string }) => f.key)).toEqual(expectedKeys);
    const totalBytes = expectedKeys.reduce((acc, k) => acc + bucket.get(k)!.length, 0);
    expect(plan.totals).toEqual({ symbols: 2, files: 5, bytes: totalBytes });
    expect(logs.some((l) => l.startsWith('plan spot-1h: 2 symbols, 5 files,'))).toBe(true);

    // Refuses a second plan
    expect(await main(['plan', '--dataset', 'spot-1h', '--dir', dir], deps)).toBe(64);
  });

  it('exits 2 and writes no plan when a zip has no checksum sibling', async () => {
    const bucket = new Map<string, Buffer>();
    const m09 = 'data/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2026-09.zip';
    bucket.set(m09, buildZip('BTCUSDT-1h-2026-09.csv', klineRow(Date.UTC(2026, 8, 1))));

    const { deps, logs } = makeFakeDeps(bucket);
    const code = await main(['plan', '--dataset', 'spot-1h', '--dir', dir], deps);
    expect(code).toBe(2);
    expect(existsSync(join(dir, 'plan.json'))).toBe(false);
    expect(logs.some((l) => l.includes('CHECKSUM'))).toBe(true);
  });
});

describe('4. plan for um-metrics and um-funding', () => {
  it('plans um-metrics (daily only) leaving out November days', async () => {
    const bucket = new Map<string, Buffer>();
    const d1 = 'data/futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-2026-10-30.zip';
    const d2 = 'data/futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-2026-10-31.zip';
    const dNov = 'data/futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-2026-11-01.zip';
    putZip(bucket, d1, 'ETHUSDT-metrics-2026-10-30.csv', '2026-10-30 00:00:00,ETHUSDT,1,1,1,1,1,1');
    putZip(bucket, d2, 'ETHUSDT-metrics-2026-10-31.csv', '2026-10-31 00:00:00,ETHUSDT,1,1,1,1,1,1');
    putZip(bucket, dNov, 'ETHUSDT-metrics-2026-11-01.csv', '2026-11-01 00:00:00,ETHUSDT,1,1,1,1,1,1');

    const { deps } = makeFakeDeps(bucket);
    const code = await main(['plan', '--dataset', 'um-metrics', '--dir', dir], deps);
    expect(code).toBe(0);
    const plan = JSON.parse(readFileSync(join(dir, 'plan.json'), 'utf8'));
    expect(plan.files.map((f: { key: string }) => f.key)).toEqual([d1, d2]);
    expect(plan.symbols).toEqual([{ symbol: 'ETHUSDT', flags: [], files: 2 }]);
  });

  it('plans um-funding (monthly only)', async () => {
    const bucket = new Map<string, Buffer>();
    const f1 = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    const fNov = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-11.zip';
    putZip(bucket, f1, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001`);
    putZip(bucket, fNov, 'BTCUSDT-fundingRate-2026-11.csv', `${Date.UTC(2026, 10, 1)},8,0.0001`);

    const { deps } = makeFakeDeps(bucket);
    const code = await main(['plan', '--dataset', 'um-funding', '--dir', dir], deps);
    expect(code).toBe(0);
    const plan = JSON.parse(readFileSync(join(dir, 'plan.json'), 'utf8'));
    expect(plan.files.map((f: { key: string }) => f.key)).toEqual([f1]);
  });
});

describe('5. fetch with daily repair, conflicts, reports, SHA256SUMS, and resume', () => {
  it('downloads planned files, repairs only deficient days that exist, keeps monthly on conflict, and skips on rerun', async () => {
    const bucket = new Map<string, Buffer>();
    const mKey = 'data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2026-09.zip';

    // Build 2026-09 (30 days):
    // - Day 15 (idx 14): completely missing in monthly; daily exists
    // - Day 16 (idx 15): missing hours 10 and 11 in monthly; daily exists with conflicting hour 0
    // - Day 17 (idx 16): missing hour 5 in monthly; NO daily file exists (stays a gap)
    const header = 'open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore';
    const monthlyLines = [header];
    const baseMs = Date.UTC(2026, 8, 1);
    for (let d = 0; d < 30; d++) {
      if (d === 14) continue;
      for (let h = 0; h < 24; h++) {
        if (d === 15 && (h === 10 || h === 11)) continue;
        if (d === 16 && h === 5) continue;
        monthlyLines.push(klineRow(baseMs + d * DAY_MS + h * HOUR_MS, '100.5'));
      }
    }
    const monthlyZip = putZip(bucket, mKey, 'BTCUSDT-1h-2026-09.csv', monthlyLines.join('\n') + '\n');

    // Full daily files for days 1..30 EXCEPT day 17 (idx 16), to verify only deficient days 15 & 16 are downloaded
    const d14Key = 'data/futures/um/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2026-09-14.zip';
    const d15Key = 'data/futures/um/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2026-09-15.zip';
    const d16Key = 'data/futures/um/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2026-09-16.zip';

    const buildDayCsv = (dayIdx: number, conflictHour0: boolean): string => {
      const lines = [header];
      for (let h = 0; h < 24; h++) {
        const close = conflictHour0 && h === 0 ? '999.9' : '100.5';
        lines.push(klineRow(baseMs + dayIdx * DAY_MS + h * HOUR_MS, close));
      }
      return lines.join('\n') + '\n';
    };

    putZip(bucket, d14Key, 'BTCUSDT-1h-2026-09-14.csv', buildDayCsv(13, false));
    const d15Zip = putZip(bucket, d15Key, 'BTCUSDT-1h-2026-09-15.csv', buildDayCsv(14, false));
    const d16Zip = putZip(bucket, d16Key, 'BTCUSDT-1h-2026-09-16.csv', buildDayCsv(15, true));

    const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-1h', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir, '--concurrency', '2'], deps)).toBe(0);

    // Byte-for-byte storage
    expect(readFileSync(join(dir, 'zips', mKey)).equals(monthlyZip)).toBe(true);
    expect(readFileSync(join(dir, 'zips', d15Key)).equals(d15Zip)).toBe(true);
    expect(readFileSync(join(dir, 'zips', d16Key)).equals(d16Zip)).toBe(true);
    expect(existsSync(join(dir, 'zips', d14Key))).toBe(false);

    // Only monthly + deficient days 15 & 16 downloaded
    const downloadedZips = fetchRequests.filter((u) => u.endsWith('.zip')).map((u) => new URL(u).pathname.slice(1));
    expect(downloadedZips.sort()).toEqual([d15Key, d16Key, mKey].sort());

    // Exact manifest.jsonl
    const manifestLines = readFileSync(join(dir, 'manifest.jsonl'), 'utf8')
      .trim()
      .split('\n')
      .map((l) => JSON.parse(l));
    expect(manifestLines.map((e) => e.key)).toEqual([d15Key, d16Key, mKey].sort());
    const mEntry = manifestLines.find((e) => e.key === mKey);
    expect(mEntry).toEqual({
      key: mKey,
      symbol: 'BTCUSDT',
      period: '2026-09',
      bytes: monthlyZip.length,
      sha256: sha256(monthlyZip),
      rows: 29 * 24 - 3,
      badRows: 0,
      firstTime: baseMs,
      lastTime: baseMs + 29 * DAY_MS + 23 * HOUR_MS,
      rowsAfterEnd: 0,
    });

    // Exact gaps.json
    const gaps = JSON.parse(readFileSync(join(dir, 'gaps.json'), 'utf8'));
    const missingTs = baseMs + 16 * DAY_MS + 5 * HOUR_MS;
    expect(gaps).toEqual({
      dataset: 'um-1h',
      symbols: [
        {
          symbol: 'BTCUSDT',
          rows: 30 * 24 - 1,
          firstTime: baseMs,
          lastTime: baseMs + 29 * DAY_MS + 23 * HOUR_MS,
          missingSteps: 1,
          gapRanges: [[missingTs, missingTs]],
          dailyFiles: ['2026-09-15', '2026-09-16'],
          conflicts: 1,
        },
      ],
    });

    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(true);
    expect(logs.some((l) => l.includes('fetched um-1h: 1 symbols, 3 files, 719 rows,'))).toBe(true);

    // Second fetch makes no download request for files already good
    fetchRequests.length = 0;
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);
    expect(fetchRequests).toEqual([]);
  });
});

describe('6. checksum failures and HTTP retry behavior', () => {
  it('exits 2, keeps no zip and writes no SHA256SUMS when checksum never matches', async () => {
    const bucket = new Map<string, Buffer>();
    const mKey = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    putZip(bucket, mKey, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);
    bucket.set(`${mKey}.CHECKSUM`, Buffer.from(`${'0'.repeat(64)}  BTCUSDT-fundingRate-2026-10.zip\n`));

    const { deps, fetchRequests } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-funding', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(2);

    // Two full attempts (2 checksums + 2 zips = 4 requests)
    expect(fetchRequests.filter((u) => u.endsWith('.zip'))).toHaveLength(2);
    expect(existsSync(join(dir, 'zips', mKey))).toBe(false);
    expect(existsSync(join(dir, 'zips', `${mKey}.CHECKSUM`))).toBe(false);
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(false);
  });

  it('recovers on second full attempt when checksum mismatches once, retries 503 with wait, and never retries 403', async () => {
    const bucket = new Map<string, Buffer>();
    const kGood = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    const kRetry = 'data/futures/um/monthly/fundingRate/ETHUSDT/ETHUSDT-fundingRate-2026-10.zip';
    const k403 = 'data/futures/um/monthly/fundingRate/SOLUSDT/SOLUSDT-fundingRate-2026-10.zip';

    const zipGood = putZip(bucket, kGood, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);
    putZip(bucket, kRetry, 'ETHUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);
    putZip(bucket, k403, 'SOLUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);

    // Part A: checksum mismatch on first attempt then good on second attempt (for kGood alone)
    {
      const { deps: planDeps } = makeFakeDeps(bucket);
      const subDir = join(dir, 'retry-checksum');
      const symsFile = join(dir, 'syms-good.json');
      writeFileSync(symsFile, JSON.stringify(['BTCUSDT']));
      expect(await main(['plan', '--dataset', 'um-funding', '--dir', subDir, '--symbols', symsFile], planDeps)).toBe(0);

      let goodZipCalls = 0;
      const { deps: fetchDeps } = makeFakeDeps(bucket, {
        fetchFn: (async (input: string | URL) => {
          const key = decodeURIComponent(new URL(String(input)).pathname.replace(/^\/+/, ''));
          if (key === kGood) {
            goodZipCalls++;
            if (goodZipCalls === 1) return new Response(new Uint8Array(Buffer.from('corrupt-bytes')), { status: 200 });
          }
          return new Response(new Uint8Array(bucket.get(key)!), { status: 200 });
        }) as typeof fetch,
      });

      expect(await main(['fetch', '--dir', subDir], fetchDeps)).toBe(0);
      expect(goodZipCalls).toBe(2);
      expect(readFileSync(join(subDir, 'zips', kGood)).equals(zipGood)).toBe(true);
    }

    // Part B: 503 then 200 retries with recorded wait, 403 is not retried
    {
      const { deps: planDeps } = makeFakeDeps(bucket);
      const subDir = join(dir, 'retry-http');
      const symsFile = join(dir, 'syms-http.json');
      writeFileSync(symsFile, JSON.stringify(['ETHUSDT', 'SOLUSDT']));
      expect(await main(['plan', '--dataset', 'um-funding', '--dir', subDir, '--symbols', symsFile], planDeps)).toBe(0);

      let eth503Count = 0;
      let sol403Calls = 0;
      const waits: number[] = [];
      const { deps: fetchDeps } = makeFakeDeps(bucket, {
        waits,
        fetchFn: (async (input: string | URL) => {
          const key = decodeURIComponent(new URL(String(input)).pathname.replace(/^\/+/, ''));
          if (key === `${kRetry}.CHECKSUM`) {
            eth503Count++;
            if (eth503Count === 1) return new Response('busy', { status: 503 });
          }
          if (key === `${k403}.CHECKSUM`) {
            sol403Calls++;
            return new Response('forbidden', { status: 403 });
          }
          return new Response(new Uint8Array(bucket.get(key)!), { status: 200 });
        }) as typeof fetch,
      });

      expect(await main(['fetch', '--dir', subDir, '--concurrency', '1'], fetchDeps)).toBe(2);
      expect(waits).toEqual([1000]);
      expect(sol403Calls).toBe(1);
      expect(existsSync(join(subDir, 'zips', kRetry))).toBe(true);
      expect(existsSync(join(subDir, 'SHA256SUMS'))).toBe(false);
    }
  });
});

describe('7. disk guard', () => {
  it('exits 2 with no request when freeBytes - remaining < minFreeGb * 1e9', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    const zip = putZip(bucket, k, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);

    const { deps, fetchRequests, logs } = makeFakeDeps(bucket, {
      freeBytes: () => 60 * 1e9 + zip.length - 1,
    });
    expect(await main(['plan', '--dataset', 'um-funding', '--dir', dir], deps)).toBe(0);
    expect(existsSync(join(dir, 'zips', k))).toBe(false);
    expect(await main(['fetch', '--dir', dir, '--min-free-gb', '60'], deps)).toBe(2);
    expect(fetchRequests).toEqual([]);
    expect(logs.some((l) => l.includes(String(zip.length)))).toBe(true);
    expect(existsSync(join(dir, 'zips'))).toBe(false);
  });
});

describe('8. fetch refuses hand-edited November key', () => {
  it('exits 64 with no request when plan.json contains a 2026-11 key', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    putZip(bucket, k, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);

    const { deps, fetchRequests } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-funding', '--dir', dir], deps)).toBe(0);

    const planPath = join(dir, 'plan.json');
    const plan = JSON.parse(readFileSync(planPath, 'utf8'));
    plan.files[0].key = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-11.zip';
    writeFileSync(planPath, JSON.stringify(plan, null, 2) + '\n');

    expect(await main(['fetch', '--dir', dir], deps)).toBe(64);
    expect(fetchRequests).toEqual([]);
  });
});

describe('9. verify', () => {
  it('passes offline and catches zip byte mutation, zip deletion, unlisted file, and tampered manifest with rehashed SHA256SUMS', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    putZip(bucket, k, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-funding', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    const offlineLogs: string[] = [];
    const offlineDeps: MainDeps = {
      ...deps,
      fetchFn: (() => {
        throw new Error('fetchFn must not be called during verify');
      }) as typeof fetch,
      log: (m) => offlineLogs.push(m),
    };
    expect(await main(['verify', '--dir', dir], offlineDeps)).toBe(0);
    expect(offlineLogs).toEqual(['verified: identical']);

    // Save original SHA256SUMS, zip, manifest
    const sumsPath = join(dir, 'SHA256SUMS');
    const origSums = readFileSync(sumsPath);
    const zipPath = join(dir, 'zips', k);
    const origZip = readFileSync(zipPath);
    const manifestPath = join(dir, 'manifest.jsonl');
    const origManifest = readFileSync(manifestPath);

    // 1. Mutate a zip byte
    const mutatedZip = Buffer.from(origZip);
    mutatedZip[mutatedZip.length - 1] ^= 0xff;
    writeFileSync(zipPath, mutatedZip);
    expect(await main(['verify', '--dir', dir], offlineDeps)).toBe(1);
    writeFileSync(zipPath, origZip);

    // 2. Delete a zip
    rmSync(zipPath);
    expect(await main(['verify', '--dir', dir], offlineDeps)).toBe(1);
    writeFileSync(zipPath, origZip);

    // 3. Add an unlisted file
    const extraPath = join(dir, 'extra.txt');
    writeFileSync(extraPath, 'unlisted');
    expect(await main(['verify', '--dir', dir], offlineDeps)).toBe(1);
    rmSync(extraPath);

    // 4. Edit manifest.jsonl and re-hash SHA256SUMS
    const tampered = origManifest.toString('utf8').replace('"rows":1', '"rows":99');
    writeFileSync(manifestPath, tampered);
    const newSums = origSums
      .toString('utf8')
      .replace(`${sha256(origManifest)}  manifest.jsonl`, `${sha256(tampered)}  manifest.jsonl`);
    writeFileSync(sumsPath, newSums);
    expect(await main(['verify', '--dir', dir], offlineDeps)).toBe(1);
  });
});

describe('10. funding and metrics gap rules and HISTORY_END_MS boundary', () => {
  it('handles funding 5ms drift, 8h->4h interval change, and HISTORY_END_MS boundary', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    const t0 = Date.UTC(2026, 9, 30, 0, 0, 0);
    // t0 (8h) -> t0+8h+5ms (8h, no gap) -> t0+12h (4h, no gap) -> t0+20h (4h, missing 1 step at t0+16h) -> HISTORY_END_MS (ignored in gaps, counted in rowsAfterEnd)
    const csv = [
      'calc_time,funding_interval_hours,last_funding_rate',
      `${t0},,0.0001`,
      `${t0 + 8 * HOUR_MS + 5},8,0.0001`,
      `${t0 + 12 * HOUR_MS},4,0.0002`,
      `${t0 + 20 * HOUR_MS},4,0.0003`,
      `${HISTORY_END_MS},8,0.0004`,
    ].join('\n');
    putZip(bucket, k, 'BTCUSDT-fundingRate-2026-10.csv', csv);

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-funding', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    const manifest = JSON.parse(readFileSync(join(dir, 'manifest.jsonl'), 'utf8').trim());
    expect(manifest.rows).toBe(5);
    expect(manifest.rowsAfterEnd).toBe(1);
    expect(manifest.lastTime).toBe(HISTORY_END_MS);

    const gaps = JSON.parse(readFileSync(join(dir, 'gaps.json'), 'utf8'));
    expect(gaps.symbols).toEqual([
      {
        symbol: 'BTCUSDT',
        rows: 4,
        firstTime: t0,
        lastTime: t0 + 20 * HOUR_MS,
        missingSteps: 1,
        gapRanges: [[t0 + 16 * HOUR_MS, t0 + 16 * HOUR_MS]],
        dailyFiles: [],
        conflicts: 0,
      },
    ]);
  });

  it('handles metrics 5m grid rounding and HISTORY_END_MS boundary', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-2026-10-31.zip';
    const t0 = Date.UTC(2026, 9, 31, 23, 40, 0);
    const csv = [
      'create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio',
      '2026-10-31 23:40:00,ETHUSDT,1,1,1,1,1,1',
      // skip 23:45 and 23:50 (2 missing steps), and 23:54:59 rounds to 23:55:00.
      // With Math.floor, 23:54:59 would land in 23:50:00 (lastTime: t0 + 2 * FIVE_MIN_MS, missingSteps: 1, gapRanges: [[t0 + FIVE_MIN_MS, t0 + FIVE_MIN_MS]]).
      '2026-10-31 23:54:59,ETHUSDT,1,1,1,1,1,1',
      '2026-11-01 00:00:00,ETHUSDT,1,1,1,1,1,1',
    ].join('\n');
    putZip(bucket, k, 'ETHUSDT-metrics-2026-10-31.csv', csv);

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-metrics', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    const manifest = JSON.parse(readFileSync(join(dir, 'manifest.jsonl'), 'utf8').trim());
    expect(manifest.rows).toBe(3);
    expect(manifest.rowsAfterEnd).toBe(1);
    expect(manifest.lastTime).toBe(HISTORY_END_MS);

    const gaps = JSON.parse(readFileSync(join(dir, 'gaps.json'), 'utf8'));
    expect(gaps.symbols).toEqual([
      {
        symbol: 'ETHUSDT',
        rows: 2,
        firstTime: t0,
        lastTime: t0 + 3 * FIVE_MIN_MS,
        missingSteps: 2,
        gapRanges: [[t0 + FIVE_MIN_MS, t0 + 2 * FIVE_MIN_MS]],
        dailyFiles: [],
        conflicts: 0,
      },
    ]);
  });
});

describe('long pulls', () => {
  it('gives every request a timeout signal and logs progress every 500 planned files', async () => {
    const bucket = new Map<string, Buffer>();
    for (let i = 0; i < PROGRESS_EVERY_FILES; i++) {
      const symbol = `S${String(i).padStart(3, '0')}USDT`;
      const key = `data/futures/um/monthly/fundingRate/${symbol}/${symbol}-fundingRate-2026-10.zip`;
      putZip(bucket, key, `${symbol}-fundingRate-2026-10.csv`, `${Date.UTC(2026, 9, 1)},8,0.0001\n`);
    }
    const inner = makeFakeDeps(bucket);
    const signals: unknown[] = [];
    const deps: MainDeps = {
      ...inner.deps,
      fetchFn: ((input: string | URL, init?: RequestInit) => {
        signals.push(init?.signal);
        return inner.deps.fetchFn!(input, init);
      }) as typeof fetch,
    };

    expect(await main(['plan', '--dataset', 'um-funding', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir, '--concurrency', '16'], deps)).toBe(0);

    expect(signals).toHaveLength(PROGRESS_EVERY_FILES * 2);
    expect(signals.every((s) => s instanceof AbortSignal)).toBe(true);
    expect(inner.logs.filter((l) => l.startsWith('progress:'))).toEqual([
      'progress: 500 of 500 planned files, 0 failed',
    ]);
    expect(FETCH_TIMEOUT_MS).toBe(120_000);
  }, 60_000); // a thousand small files on disk
});

describe('extra edge cases: 429 waits, path safety, --symbols, badRows, non-ASCII URL encoding', () => {
  it('retries 429 with 1, 2, 4, 8s waits before failing', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    putZip(bucket, k, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);

    const waits: number[] = [];
    const { deps: planDeps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-funding', '--dir', dir], planDeps)).toBe(0);

    const { deps: fetchDeps } = makeFakeDeps(bucket, {
      waits,
      fetchFn: (async () => new Response('rate limited', { status: 429 })) as typeof fetch,
    });
    expect(await main(['fetch', '--dir', dir], fetchDeps)).toBe(2);
    expect(waits).toEqual([1000, 2000, 4000, 8000]);
  });

  it('rejects .. and absolute paths in SHA256SUMS without reading them', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    putZip(bucket, k, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);
    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-funding', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    const sumsPath = join(dir, 'SHA256SUMS');
    const orig = readFileSync(sumsPath, 'utf8');
    writeFileSync(sumsPath, `${orig}${'a'.repeat(64)}  ../outside.txt\n${'b'.repeat(64)}  /etc/passwd\n`);
    const logs: string[] = [];
    expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => logs.push(m) })).toBe(1);
    expect(logs.some((l) => l.includes('../outside.txt'))).toBe(true);
    expect(logs.some((l) => l.includes('/etc/passwd'))).toBe(true);
  });

  it('validates --symbols and encodes non-ASCII keys in URLs', async () => {
    const bucket = new Map<string, Buffer>();
    const nonAsciiKey = 'data/spot/monthly/klines/币安USDT/1d/币安USDT-1d-2026-10.zip';
    putZip(
      bucket,
      nonAsciiKey,
      '币安USDT-1d-2026-10.csv',
      `open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore\nbad_ts,1,2,3,4,5,6,7,8,9,10,0\n${Date.UTC(2026, 9, 1)},1,2,3,4,5,6,7,8,9,10,0\n`
    );

    const badSyms = join(dir, 'bad-syms.json');
    writeFileSync(badSyms, JSON.stringify(['BTCUSDT_210625']));
    const { deps: d1 } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'spot-1d', '--dir', join(dir, 'p1'), '--symbols', badSyms], d1)).toBe(64);

    const unlistedSyms = join(dir, 'unlisted-syms.json');
    writeFileSync(unlistedSyms, JSON.stringify(['DOGEUSDT']));
    expect(await main(['plan', '--dataset', 'spot-1d', '--dir', join(dir, 'p2'), '--symbols', unlistedSyms], d1)).toBe(64);

    const goodDir = join(dir, 'good');
    const { deps: d2, fetchRequests } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'spot-1d', '--dir', goodDir], d2)).toBe(0);
    expect(await main(['fetch', '--dir', goodDir], d2)).toBe(0);
    expect(fetchRequests.some((u) => u.includes(encodeURIComponent('币安USDT')))).toBe(true);

    const manifest = JSON.parse(readFileSync(join(goodDir, 'manifest.jsonl'), 'utf8').trim());
    expect(manifest.badRows).toBe(1);
    expect(manifest.rows).toBe(1);
  });
});

describe('11. um-bookdepth and its day range', () => {
  const depthHeader = 'timestamp,percentage,depth,notional';
  const depthKey = (sym: string, day: string): string =>
    `data/futures/um/daily/bookDepth/${sym}/${sym}-bookDepth-${day}.zip`;
  const depthCsv = (rows: string[]): string => `${[depthHeader, ...rows].join('\n')}\n`;
  const makeRangeBucket = (): Map<string, Buffer> => {
    const bucket = new Map<string, Buffer>();
    const days = ['2022-12-31', '2023-01-01', '2024-06-15', '2024-12-30', '2024-12-31', '2025-01-01', '2026-11-01'];
    for (const day of days) {
      const key = depthKey('BTCUSDT', day);
      putZip(bucket, key, `BTCUSDT-bookDepth-${day}.csv`, depthCsv([`${day} 00:00:00,-1,10,1000`]));
    }
    bucket.delete(`${depthKey('BTCUSDT', '2024-12-31')}.CHECKSUM`);
    bucket.delete(`${depthKey('BTCUSDT', '2022-12-31')}.CHECKSUM`);
    return bucket;
  };

  it('declares the dataset and leaves every other dataset without a day range', () => {
    expect(DATASETS['um-bookdepth']).toEqual({
      id: 'um-bookdepth',
      market: 'um',
      root: 'data/futures/um',
      kind: 'bookdepth',
      interval: null,
      intervalMs: 300_000,
      monthlyFolder: null,
      dailyFolder: 'daily/bookDepth/',
      dayRange: { first: '2023-01-01', last: '2024-12-30' },
      dayList: null,
      rows: null,
    });
    for (const [id, spec] of Object.entries(DATASETS)) {
      if (id !== 'um-bookdepth') {
        expect(spec.dayRange).toBeNull();
      }
    }
  });

  it('assertDatasetPeriodAllowed applies the day range', () => {
    const depth = DATASETS['um-bookdepth'];
    expect(() => assertDatasetPeriodAllowed(depth, '2023-01-01')).not.toThrow();
    expect(() => assertDatasetPeriodAllowed(depth, '2024-02-29')).not.toThrow();
    expect(() => assertDatasetPeriodAllowed(depth, '2024-12-30')).not.toThrow();

    expect(() => assertDatasetPeriodAllowed(depth, '2022-12-31')).toThrow();
    expect(() => assertDatasetPeriodAllowed(depth, '2024-12-31')).toThrow();
    expect(() => assertDatasetPeriodAllowed(depth, '2025-01-01')).toThrow();
    expect(() => assertDatasetPeriodAllowed(depth, '2026-11-01')).toThrow();
    expect(() => assertDatasetPeriodAllowed(depth, '2024-12')).toThrow(/daily files only/);
    expect(() => assertDatasetPeriodAllowed(depth, '2023-02-30')).toThrow();
    expect(() => assertDatasetPeriodAllowed(depth, 'garbage')).toThrow();

    const metrics = DATASETS['um-metrics'];
    expect(() => assertDatasetPeriodAllowed(metrics, '2026-10-31')).not.toThrow();
    expect(() => assertDatasetPeriodAllowed(metrics, '2026-10')).not.toThrow();
    expect(() => assertDatasetPeriodAllowed(metrics, '2026-11-01')).toThrow();
  });

  it('plans only files named inside the day range', async () => {
    const bucket = makeRangeBucket();
    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(0);

    const plan = JSON.parse(readFileSync(join(dir, 'plan.json'), 'utf8'));
    expect(plan.files.map((f: { key: string }) => f.key)).toEqual([
      depthKey('BTCUSDT', '2023-01-01'),
      depthKey('BTCUSDT', '2024-06-15'),
      depthKey('BTCUSDT', '2024-12-30'),
    ]);
    expect(plan.symbols).toEqual([{ symbol: 'BTCUSDT', flags: [], files: 3 }]);
    expect(plan.dayRange).toEqual({ first: '2023-01-01', last: '2024-12-30' });
    const keys = Object.keys(plan);
    expect(keys.indexOf('dayRange')).toBe(keys.indexOf('historyEnd') + 1);
  });

  it('applies --from-month and --to-month together with the day range', async () => {
    const bucket = makeRangeBucket();
    const { deps } = makeFakeDeps(bucket);
    expect(
      await main(
        ['plan', '--dataset', 'um-bookdepth', '--dir', dir, '--from-month', '2024-01', '--to-month', '2024-11'],
        deps
      )
    ).toBe(0);

    const plan = JSON.parse(readFileSync(join(dir, 'plan.json'), 'utf8'));
    expect(plan.files.map((f: { key: string }) => f.key)).toEqual([depthKey('BTCUSDT', '2024-06-15')]);
  });

  it('writes no dayRange key for a dataset without one', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-2026-10-30.zip';
    putZip(bucket, k, 'ETHUSDT-metrics-2026-10-30.csv', '2026-10-30 00:00:00,ETHUSDT,1,1,1,1,1,1');

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-metrics', '--dir', dir], deps)).toBe(0);
    const plan = JSON.parse(readFileSync(join(dir, 'plan.json'), 'utf8'));
    expect('dayRange' in plan).toBe(false);
  });

  it('exits 2 when a file inside the range has no checksum sibling', async () => {
    const bucket = makeRangeBucket();
    bucket.delete(`${depthKey('BTCUSDT', '2024-06-15')}.CHECKSUM`);
    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(2);
    expect(existsSync(join(dir, 'plan.json'))).toBe(false);
  });

  it('fetch refuses a hand-edited key outside the day range', async () => {
    const bucket = makeRangeBucket();
    for (const badDay of ['2024-12-31', '2022-12-31']) {
      const subDir = join(dir, badDay);
      const { deps, fetchRequests } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', subDir], deps)).toBe(0);

      const planPath = join(subDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.files[0].key = depthKey('BTCUSDT', badDay);
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);

      expect(await main(['fetch', '--dir', subDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
    }
  });

  it('fetch refuses a plan whose dayRange was edited or removed', async () => {
    const bucket = makeRangeBucket();

    const editedDir = join(dir, 'edited');
    {
      const { deps, fetchRequests } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', editedDir], deps)).toBe(0);
      const planPath = join(editedDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.dayRange.last = '2024-12-31';
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);
      expect(await main(['fetch', '--dir', editedDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
    }

    const removedDir = join(dir, 'removed');
    {
      const { deps, fetchRequests } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', removedDir], deps)).toBe(0);
      const planPath = join(removedDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      delete plan.dayRange;
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);
      expect(await main(['fetch', '--dir', removedDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
    }

    const metricsDir = join(dir, 'metrics');
    {
      const metricsBucket = new Map<string, Buffer>();
      const k = 'data/futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-2026-10-30.zip';
      putZip(metricsBucket, k, 'ETHUSDT-metrics-2026-10-30.csv', '2026-10-30 00:00:00,ETHUSDT,1,1,1,1,1,1');
      const { deps, fetchRequests } = makeFakeDeps(metricsBucket);
      expect(await main(['plan', '--dataset', 'um-metrics', '--dir', metricsDir], deps)).toBe(0);
      const planPath = join(metricsDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.dayRange = { first: '2023-01-01', last: '2024-12-30' };
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);
      expect(await main(['fetch', '--dir', metricsDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
    }
  });

  it('fetches, reports 5-minute slots by floor, and verifies', async () => {
    const bucket = new Map<string, Buffer>();
    const t0 = Date.UTC(2023, 0, 1);

    putZip(
      bucket,
      depthKey('BTCUSDT', '2023-01-01'),
      'BTCUSDT-bookDepth-2023-01-01.csv',
      depthCsv([
        '2023-01-01 00:00:07,-1,10,1000',
        '2023-01-01 00:00:07,1,10,1000',
        '2023-01-01 00:04:59,-1,10,1000',
        '2023-01-01 00:04:59,1,10,1000',
        '2023-01-01 00:10:05,-1,10,1000',
        '2023-01-01 00:10:05,1,10,1000',
      ])
    );
    putZip(
      bucket,
      depthKey('BTCUSDT', '2023-01-02'),
      'BTCUSDT-bookDepth-2023-01-02.csv',
      depthCsv([
        '2023-01-02 00:00:03,-1,10,1000',
        '2023-01-02 00:00:03,1,10,1000',
      ])
    );

    const { deps, logs } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    const manifestLines = readFileSync(join(dir, 'manifest.jsonl'), 'utf8')
      .trim()
      .split('\n')
      .map((l) => JSON.parse(l));
    expect(manifestLines).toHaveLength(2);
    expect(manifestLines[0]).toMatchObject({
      rows: 6,
      badRows: 0,
      rowsAfterEnd: 0,
      firstTime: t0 + 7_000,
      lastTime: t0 + 10 * 60_000 + 5_000,
      period: '2023-01-01',
      symbol: 'BTCUSDT',
    });
    expect(manifestLines[1]).toMatchObject({ rows: 2 });

    const gaps = JSON.parse(readFileSync(join(dir, 'gaps.json'), 'utf8'));
    expect(gaps.symbols).toEqual([
      {
        symbol: 'BTCUSDT',
        rows: 3,
        firstTime: t0,
        lastTime: t0 + DAY_MS,
        missingSteps: 286,
        gapRanges: [
          [t0 + FIVE_MIN_MS, t0 + FIVE_MIN_MS],
          [t0 + 3 * FIVE_MIN_MS, t0 + DAY_MS - FIVE_MIN_MS],
        ],
        dailyFiles: [],
        conflicts: 0,
      },
    ]);

    expect(logs).toContain('um-bookdepth: files holding a row stamped at or after 2025-01-01T00:00:00.000Z: 0');
    const fetchedIdx = logs.findIndex((l) => l.startsWith('fetched um-bookdepth:'));
    expect(fetchedIdx).toBeGreaterThanOrEqual(0);
    expect(logs[fetchedIdx + 1]).toBe(
      'um-bookdepth: files holding a row stamped at or after 2025-01-01T00:00:00.000Z: 0'
    );

    const verifyLogs: string[] = [];
    expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(0);
    expect(verifyLogs).toEqual([
      'um-bookdepth: files holding a row stamped at or after 2025-01-01T00:00:00.000Z: 0',
      'verified: identical',
    ]);
  });

  it('counts a file whose rows reach 2025 in the log line without changing the exit code', async () => {
    const bucket = new Map<string, Buffer>();
    putZip(
      bucket,
      depthKey('BTCUSDT', '2024-12-30'),
      'BTCUSDT-bookDepth-2024-12-30.csv',
      depthCsv([
        '2024-12-30 23:59:40,-1,10,1000',
        '2024-12-31 00:00:10,-1,10,1000',
        '2025-01-01 00:00:00,-1,10,1000',
        '2025-01-01 00:00:00,1,10,1000',
      ])
    );

    const { deps, logs } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    expect(logs).toContain('um-bookdepth: files holding a row stamped at or after 2025-01-01T00:00:00.000Z: 1');
    const fetchedIdx = logs.findIndex((l) => l.startsWith('fetched um-bookdepth:'));
    expect(fetchedIdx).toBeGreaterThanOrEqual(0);
    expect(logs[fetchedIdx + 1]).toBe(
      'um-bookdepth: files holding a row stamped at or after 2025-01-01T00:00:00.000Z: 1'
    );
    const manifest = JSON.parse(readFileSync(join(dir, 'manifest.jsonl'), 'utf8').trim());
    expect(manifest.lastTime).toBe(Date.UTC(2025, 0, 1));

    const verifyLogs: string[] = [];
    expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(0);
    expect(verifyLogs).toEqual([
      'um-bookdepth: files holding a row stamped at or after 2025-01-01T00:00:00.000Z: 1',
      'verified: identical',
    ]);
  });

  it('refuses a zip on disk named outside the day range, by name, before any request and in verify', async () => {
    const bucket = new Map<string, Buffer>();
    putZip(
      bucket,
      depthKey('BTCUSDT', '2024-12-30'),
      'BTCUSDT-bookDepth-2024-12-30.csv',
      depthCsv(['2024-12-30 00:00:00,-1,10,1000'])
    );

    const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    writeFileSync(join(dir, 'zips', depthKey('BTCUSDT', '2024-12-31')), 'not a zip');

    const verifyLogs: string[] = [];
    expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(1);
    expect(verifyLogs.some((l) => /outside the day range/.test(l) && l.includes('2024-12-31'))).toBe(true);

    const requestsBefore = fetchRequests.length;
    const logsBefore = logs.length;
    expect(await main(['fetch', '--dir', dir], deps)).toBe(64);
    expect(fetchRequests.length).toBe(requestsBefore);
    expect(logs.slice(logsBefore).some((l) => /outside the day range/.test(l))).toBe(true);
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(true);
  });
});

describe('12. hardening', () => {
  const depthCsv = (rows: string[]): string => `${['timestamp,percentage,depth,notional', ...rows].join('\n')}\n`;
  const depthKey = (sym: string, day: string): string =>
    `data/futures/um/daily/bookDepth/${sym}/${sym}-bookDepth-${day}.zip`;

  it('fetch refuses a symbolic link under zips and leaves SHA256SUMS intact', async () => {
    const bucket = new Map<string, Buffer>();
    putZip(
      bucket,
      depthKey('BTCUSDT', '2024-12-30'),
      'BTCUSDT-bookDepth-2024-12-30.csv',
      depthCsv(['2024-12-30 00:00:00,-1,10,1000'])
    );

    const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(0);
    expect(existsSync(join(dir, 'zips', depthKey('BTCUSDT', '2024-12-30')))).toBe(false);

    const sumsPath = join(dir, 'SHA256SUMS');
    const sentinelSums = 'sentinel-sums\n';
    writeFileSync(sumsPath, sentinelSums, 'utf8');

    const linkRel = 'zips/BTCUSDT/BTCUSDT-bookDepth-2024-12-31.zip';
    const linkPath = join(dir, linkRel);
    mkdirSync(dirname(linkPath), { recursive: true });
    symlinkSync(join(dir, 'plan.json'), linkPath);

    expect(await main(['fetch', '--dir', dir], deps)).toBe(64);
    expect(fetchRequests).toEqual([]);
    expect(logs).toContain(`Not a regular file or folder under the pull folder: ${linkRel}`);
    expect(readFileSync(sumsPath, 'utf8')).toBe(sentinelSums);
  });

  it('verify refuses a symbolic link added after fetch and does not log verified', async () => {
    const bucket = new Map<string, Buffer>();
    putZip(
      bucket,
      depthKey('BTCUSDT', '2024-12-30'),
      'BTCUSDT-bookDepth-2024-12-30.csv',
      depthCsv(['2024-12-30 00:00:00,-1,10,1000'])
    );

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    const linkRel = 'zips/BTCUSDT/BTCUSDT-bookDepth-2024-12-31.zip';
    const linkPath = join(dir, linkRel);
    mkdirSync(dirname(linkPath), { recursive: true });
    symlinkSync(join(dir, 'plan.json'), linkPath);

    const verifyLogs: string[] = [];
    expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(1);
    expect(verifyLogs).toContain(`Not a regular file or folder under the pull folder: ${linkRel}`);
    expect(verifyLogs).not.toContain('verified: identical');
  });

  it('fetch refuses a symbolic link for a dataset without a day range (um-metrics)', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/daily/metrics/ETHUSDT/ETHUSDT-metrics-2026-10-30.zip';
    putZip(bucket, k, 'ETHUSDT-metrics-2026-10-30.csv', '2026-10-30 00:00:00,ETHUSDT,1,1,1,1,1,1');

    const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-metrics', '--dir', dir], deps)).toBe(0);
    expect(existsSync(join(dir, 'zips', k))).toBe(false);

    const linkRel = 'zips/ETHUSDT/ETHUSDT-metrics-2026-10-31.zip';
    const linkPath = join(dir, linkRel);
    mkdirSync(dirname(linkPath), { recursive: true });
    symlinkSync(join(dir, 'plan.json'), linkPath);

    expect(await main(['fetch', '--dir', dir], deps)).toBe(64);
    expect(fetchRequests).toEqual([]);
    expect(logs).toContain(`Not a regular file or folder under the pull folder: ${linkRel}`);
  });

  it('verify refuses a listed forbidden zip by name', async () => {
    const bucket = new Map<string, Buffer>();
    putZip(
      bucket,
      depthKey('BTCUSDT', '2024-12-30'),
      'BTCUSDT-bookDepth-2024-12-30.csv',
      depthCsv(['2024-12-30 00:00:00,-1,10,1000'])
    );

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    const badZipRel = `zips/${depthKey('BTCUSDT', '2024-12-31')}`;
    const badZipPath = join(dir, badZipRel);
    writeFileSync(badZipPath, 'not a zip');
    const sumsPath = join(dir, 'SHA256SUMS');
    writeFileSync(sumsPath, `${readFileSync(sumsPath, 'utf8')}${'a'.repeat(64)}  ${badZipRel}\n`);

    const verifyLogs: string[] = [];
    expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(1);
    expect(verifyLogs.some((l) => /outside the day range/.test(l) && l.includes('2024-12-31'))).toBe(true);
  });

  it.skipIf(process.getuid?.() === 0)(
    'verify refuses a listed mode-000 forbidden zip without opening it',
    async () => {
      const bucket = new Map<string, Buffer>();
      putZip(
        bucket,
        depthKey('BTCUSDT', '2024-12-30'),
        'BTCUSDT-bookDepth-2024-12-30.csv',
        depthCsv(['2024-12-30 00:00:00,-1,10,1000'])
      );

      const { deps } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], deps)).toBe(0);
      expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

      const badZipRel = `zips/${depthKey('BTCUSDT', '2024-12-31')}`;
      const badZipPath = join(dir, badZipRel);
      writeFileSync(badZipPath, 'not a zip');
      chmodSync(badZipPath, 0o000);
      try {
        const sumsPath = join(dir, 'SHA256SUMS');
        writeFileSync(sumsPath, `${readFileSync(sumsPath, 'utf8')}${'a'.repeat(64)}  ${badZipRel}\n`);

        const verifyLogs: string[] = [];
        expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(1);
        expect(verifyLogs.some((l) => /outside the day range/.test(l) && l.includes('2024-12-31'))).toBe(true);
        expect(verifyLogs.some((l) => l.includes('EACCES'))).toBe(false);
        expect(verifyLogs.some((l) => l.includes(`Hash mismatch for ${badZipRel}`))).toBe(false);
      } finally {
        chmodSync(badZipPath, 0o644);
      }
    }
  );

  it('fetch refuses HTTP redirects with redirect manual and no retry or wait', async () => {
    const bucket = new Map<string, Buffer>();
    const okKey = depthKey('BTCUSDT', '2024-12-30');
    const forbiddenKey = depthKey('BTCUSDT', '2024-12-31');
    putZip(bucket, okKey, 'BTCUSDT-bookDepth-2024-12-30.csv', depthCsv(['2024-12-30 00:00:00,-1,10,1000']));

    const { deps: planDeps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir], planDeps)).toBe(0);

    const okZipUrl = `https://data.binance.vision/${okKey}`;
    const forbiddenUrl = `https://data.binance.vision/${forbiddenKey}`;
    const seenRedirectOptions: (RequestRedirect | undefined)[] = [];
    const { deps: fetchDeps, fetchRequests, waits, logs } = makeFakeDeps(bucket, {
      fetchFn: (async (input: string | URL, init?: RequestInit) => {
        const url = String(input);
        fetchRequests.push(url);
        seenRedirectOptions.push(init?.redirect);
        if (url === okZipUrl) {
          return new Response(null, { status: 302, headers: { location: forbiddenUrl } });
        }
        const key = decodeURIComponent(new URL(url).pathname.replace(/^\/+/, ''));
        const data = bucket.get(key);
        return data ? new Response(new Uint8Array(data), { status: 200 }) : new Response('Not Found', { status: 404 });
      }) as typeof fetch,
    });

    expect(await main(['fetch', '--dir', dir], fetchDeps)).toBe(2);
    expect(logs.some((l) => l.includes('redirect refused'))).toBe(true);
    expect(fetchRequests.filter((u) => u === okZipUrl)).toHaveLength(1);
    expect(fetchRequests).not.toContain(forbiddenUrl);
    expect(waits).toEqual([]);
    expect(existsSync(join(dir, 'zips', okKey))).toBe(false);
    expect(existsSync(join(dir, 'zips'))).toBe(false);
    expect(seenRedirectOptions.length).toBeGreaterThan(0);
    expect(seenRedirectOptions.every((r) => r === 'manual')).toBe(true);
  });

  it('refuses a planned key outside the plan month window in fetch and verify', async () => {
    const bucket = new Map<string, Buffer>();
    const juneKey = depthKey('BTCUSDT', '2024-06-15');
    const decKey = depthKey('BTCUSDT', '2024-12-30');
    putZip(bucket, juneKey, 'BTCUSDT-bookDepth-2024-06-15.csv', depthCsv(['2024-06-15 00:00:00,-1,10,1000']));
    const decZip = putZip(
      bucket,
      decKey,
      'BTCUSDT-bookDepth-2024-12-30.csv',
      depthCsv(['2024-12-30 00:00:00,-1,10,1000'])
    );

    const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
    expect(
      await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir, '--from-month', '2024-06', '--to-month', '2024-06'], deps)
    ).toBe(0);

    const planPath = join(dir, 'plan.json');
    const plan = JSON.parse(readFileSync(planPath, 'utf8'));
    plan.files = [{ key: decKey, size: decZip.length }];
    plan.totals = { symbols: 1, files: 1, bytes: decZip.length };
    writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);

    expect(existsSync(join(dir, 'zips', decKey))).toBe(false);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(64);
    expect(fetchRequests).toEqual([]);
    expect(logs.some((l) => l.includes("Planned key is outside the plan's month window"))).toBe(true);

    const verifyLogs: string[] = [];
    expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(1);
    expect(verifyLogs.some((l) => l.includes("Planned key is outside the plan's month window"))).toBe(true);
  });

  it('fetch refuses a zip on disk outside the plan month window before any request', async () => {
    const bucket = new Map<string, Buffer>();
    const juneKey = depthKey('BTCUSDT', '2024-06-15');
    const decKey = depthKey('BTCUSDT', '2024-12-30');
    putZip(bucket, juneKey, 'BTCUSDT-bookDepth-2024-06-15.csv', depthCsv(['2024-06-15 00:00:00,-1,10,1000']));
    const decZip = putZip(
      bucket,
      decKey,
      'BTCUSDT-bookDepth-2024-12-30.csv',
      depthCsv(['2024-12-30 00:00:00,-1,10,1000'])
    );

    const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
    expect(
      await main(['plan', '--dataset', 'um-bookdepth', '--dir', dir, '--from-month', '2024-06', '--to-month', '2024-06'], deps)
    ).toBe(0);
    expect(existsSync(join(dir, 'zips', juneKey))).toBe(false);

    const decZipPath = join(dir, 'zips', decKey);
    mkdirSync(dirname(decZipPath), { recursive: true });
    writeFileSync(decZipPath, decZip);
    writeFileSync(`${decZipPath}.CHECKSUM`, bucket.get(`${decKey}.CHECKSUM`)!);

    expect(await main(['fetch', '--dir', dir], deps)).toBe(64);
    expect(fetchRequests).toEqual([]);
    expect(logs.some((l) => l.includes("Zip outside the plan's month window under zips/"))).toBe(true);
  });

  it('refuses a planned key outside the plan month window for a dataset without a day range (um-funding)', async () => {
    const bucket = new Map<string, Buffer>();
    const febKey = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-02.zip';
    const junKey = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-06.zip';
    putZip(bucket, febKey, 'BTCUSDT-fundingRate-2024-02.csv', `${Date.UTC(2024, 1, 1)},8,0.0001\n`);
    const junZip = putZip(bucket, junKey, 'BTCUSDT-fundingRate-2024-06.csv', `${Date.UTC(2024, 5, 1)},8,0.0001\n`);

    const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
    expect(
      await main(['plan', '--dataset', 'um-funding', '--dir', dir, '--from-month', '2024-01', '--to-month', '2024-03'], deps)
    ).toBe(0);

    const planPath = join(dir, 'plan.json');
    const plan = JSON.parse(readFileSync(planPath, 'utf8'));
    plan.files = [{ key: junKey, size: junZip.length }];
    plan.totals = { symbols: 1, files: 1, bytes: junZip.length };
    writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);

    expect(existsSync(join(dir, 'zips', junKey))).toBe(false);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(64);
    expect(fetchRequests).toEqual([]);
    expect(logs.some((l) => l.includes("Planned key is outside the plan's month window"))).toBe(true);
  });

  it('fetch refuses an invalid month window in plan.json', async () => {
    const bucket = new Map<string, Buffer>();
    const k = 'data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2026-10.zip';
    putZip(bucket, k, 'BTCUSDT-fundingRate-2026-10.csv', `${Date.UTC(2026, 9, 1)},8,0.0001\n`);

    // Case 1: toMonth set to 2026-11
    {
      const subDir = join(dir, 'nov');
      const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-funding', '--dir', subDir], deps)).toBe(0);
      const planPath = join(subDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.toMonth = '2026-11';
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);

      expect(existsSync(join(subDir, 'zips', k))).toBe(false);
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
      expect(logs).toContain('plan.json has an invalid month window');
    }

    // Case 2: fromMonth after toMonth
    {
      const subDir = join(dir, 'reversed');
      const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-funding', '--dir', subDir], deps)).toBe(0);
      const planPath = join(subDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.fromMonth = '2026-10';
      plan.toMonth = '2026-09';
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);

      expect(existsSync(join(subDir, 'zips', k))).toBe(false);
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
      expect(logs).toContain('plan.json has an invalid month window');
    }
  });
});

describe('13. streamed parts', () => {
  const quotesLayout: RowLayout = {
    timeName: 'transaction_time',
    timeIndex: 5,
    fieldCount: 7,
  };
  const quotesHeader = 'update_id,best_bid_price,best_bid_qty,best_ask_price,best_ask_qty,transaction_time,event_time';
  const spotTradesLayout: RowLayout = {
    timeName: 'transact_time',
    timeIndex: 5,
    fieldCount: 8,
  };
  const D = Date.UTC(2023, 5, 15);

  const quoteRow = (id: number, txTime: number | string): string =>
    `${id},25000.1,0.5,25000.2,0.4,${txTime},${txTime}`;
  const spotTradeRow = (id: number, txTime: number): string =>
    `${id},25000.1,0.5,${id},${id + 1},${txTime},true,true`;

  function makeStreamDeps(fetchImpl: typeof fetch): {
    deps: Required<MainDeps>;
    waits: number[];
  } {
    const waits: number[] = [];
    const deps: Required<MainDeps> = {
      fetchFn: fetchImpl,
      listPrefixes: async () => [],
      listObjects: async () => [],
      freeBytes: () => 500 * 1e9,
      now: () => Date.UTC(2026, 10, 1, 0, 0, 0),
      sleep: async (ms: number) => {
        waits.push(ms);
      },
      log: () => undefined,
    };
    return { deps, waits };
  }

  it('sha256File matches createHash for a 3 MiB + 17 B file and an empty file', () => {
    const large = Buffer.alloc(3 * 1024 * 1024 + 17);
    for (let i = 0; i < large.length; i++) large[i] = i % 251;
    const largePath = join(dir, 'large.bin');
    writeFileSync(largePath, large);
    expect(sha256File(largePath)).toBe(sha256(large));

    const emptyPath = join(dir, 'empty.bin');
    writeFileSync(emptyPath, Buffer.alloc(0));
    expect(sha256File(emptyPath)).toBe(sha256(Buffer.alloc(0)));
  });

  it('scanZipRows scans quotes with a header and counts day boundary rows', async () => {
    const csv = [
      quotesHeader,
      quoteRow(1, D),
      quoteRow(2, D + 1000),
      quoteRow(3, D + DAY_MS - 1),
      quoteRow(4, D - 1),
      quoteRow(5, D + DAY_MS),
    ].join('\n');
    const zipPath = join(dir, 'BTCUSDT-bookTicker-2023-06-15.zip');
    writeFileSync(zipPath, buildRealZip('BTCUSDT-bookTicker-2023-06-15.csv', csv));

    const scan = await scanZipRows(zipPath, quotesLayout, D);
    expect(scan).toEqual({
      header: quotesHeader,
      firstRowFields: 7,
      rows: 5,
      badRows: 0,
      firstTime: D - 1,
      lastTime: D + DAY_MS,
      rowsAfterEnd: 0,
      rowsOutsideDay: 2,
    });
  });

  it('scanZipRows scans spot trades without a header', async () => {
    const csv = [
      spotTradeRow(101, D + 100),
      spotTradeRow(102, D + 200),
      spotTradeRow(103, D + 300),
    ].join('\n');
    const zipPath = join(dir, 'BTCUSDT-aggTrades-2023-06-15.zip');
    writeFileSync(zipPath, buildRealZip('BTCUSDT-aggTrades-2023-06-15.csv', csv));

    const scan = await scanZipRows(zipPath, spotTradesLayout, D);
    expect(scan).toEqual({
      header: null,
      firstRowFields: 8,
      rows: 3,
      badRows: 0,
      firstTime: D + 100,
      lastTime: D + 300,
      rowsAfterEnd: 0,
      rowsOutsideDay: 0,
    });
  });

  it('scanZipRows counts malformed rows in badRows without moving firstTime or lastTime', async () => {
    const csv = [
      quotesHeader,
      quoteRow(1, D + 10),
      '2,25000.1,0.5,25000.2,0.4,1686787200000', // 6 fields
      `3,25000.1,0.5,25000.2,0.4,${D + 1},${D + 1},extra`, // 8 fields
      quoteRow(4, `${D}000`), // 16 digits
      quoteRow(5, ''), // empty time
      quoteRow(6, '-123456789012'), // minus sign (13 chars)
      quoteRow(7, '168678720000a'), // letters (13 chars)
      quoteRow(8, '168678720000'), // 12 digits
      quoteRow(9, D + 20),
    ].join('\n');
    const zipPath = join(dir, 'bad-rows.zip');
    writeFileSync(zipPath, buildRealZip('bad-rows.csv', csv));

    const scan = await scanZipRows(zipPath, quotesLayout, D);
    expect(scan).toEqual({
      header: quotesHeader,
      firstRowFields: 7,
      rows: 2,
      badRows: 7,
      firstTime: D + 10,
      lastTime: D + 20,
      rowsAfterEnd: 0,
      rowsOutsideDay: 0,
    });
  });

  it('scanZipRows rejects an unexpected header column index or field count', async () => {
    const wrongIndexHeader =
      'update_id,transaction_time,best_bid_price,best_bid_qty,best_ask_price,best_ask_qty,event_time';
    const wrongIndexPath = join(dir, 'wrong-index.zip');
    writeFileSync(wrongIndexPath, buildRealZip('wrong-index.csv', `${wrongIndexHeader}\n${quoteRow(1, D)}\n`));

    const wrongIndexErr = await scanZipRows(wrongIndexPath, quotesLayout, D).catch((e: unknown) => e);
    expect(wrongIndexErr).toBeInstanceOf(Error);
    expect((wrongIndexErr as Error).message.startsWith('Unexpected header in ')).toBe(true);

    const wrongCountHeader = `${quotesHeader},extra`;
    const wrongCountPath = join(dir, 'wrong-count.zip');
    writeFileSync(wrongCountPath, buildRealZip('wrong-count.csv', `${wrongCountHeader}\n${quoteRow(1, D)}\n`));

    const wrongCountErr = await scanZipRows(wrongCountPath, quotesLayout, D).catch((e: unknown) => e);
    expect(wrongCountErr).toBeInstanceOf(Error);
    expect((wrongCountErr as Error).message.startsWith('Unexpected header in ')).toBe(true);
  });

  it('scanZipRows treats a header-like line after the first line as a bad row', async () => {
    const csv = [quotesHeader, quoteRow(1, D + 1), quotesHeader, quoteRow(2, D + 2)].join('\n');
    const zipPath = join(dir, 'repeated-header.zip');
    writeFileSync(zipPath, buildRealZip('repeated-header.csv', csv));

    const scan = await scanZipRows(zipPath, quotesLayout, D);
    expect(scan).toEqual({
      header: quotesHeader,
      firstRowFields: 7,
      rows: 2,
      badRows: 1,
      firstTime: D + 1,
      lastTime: D + 2,
      rowsAfterEnd: 0,
      rowsOutsideDay: 0,
    });
  });

  it('scanZipRows rejects a zip with a wrong crc32', async () => {
    const zipPath = join(dir, 'wrong-crc.zip');
    writeFileSync(zipPath, buildZip('wrong-crc.csv', `${quotesHeader}\n${quoteRow(1, D)}\n`));
    await expect(scanZipRows(zipPath, quotesLayout, D)).rejects.toThrow();
  });

  it('scanZipRows counts a row at HISTORY_END_MS in both rowsAfterEnd and rowsOutsideDay', async () => {
    const csv = [quotesHeader, quoteRow(1, D + 100), quoteRow(2, HISTORY_END_MS)].join('\n');
    const zipPath = join(dir, 'history-end.zip');
    writeFileSync(zipPath, buildRealZip('history-end.csv', csv));

    const scan = await scanZipRows(zipPath, quotesLayout, D);
    expect(scan).toEqual({
      header: quotesHeader,
      firstRowFields: 7,
      rows: 2,
      badRows: 0,
      firstTime: D + 100,
      lastTime: HISTORY_END_MS,
      rowsAfterEnd: 1,
      rowsOutsideDay: 1,
    });
  });

  it('scanZipRows scans 200,000 rows across inflate chunk boundaries', async () => {
    const lines: string[] = [quotesHeader];
    for (let i = 0; i < 200_000; i++) {
      lines.push(quoteRow(i + 1, D + i));
    }
    const zipPath = join(dir, 'many-rows.zip');
    writeFileSync(zipPath, buildRealZip('many-rows.csv', lines.join('\n')));

    const scan = await scanZipRows(zipPath, quotesLayout, D);
    expect(scan).toEqual({
      header: quotesHeader,
      firstRowFields: 7,
      rows: 200_000,
      badRows: 0,
      firstTime: D,
      lastTime: D + 199_999,
      rowsAfterEnd: 0,
      rowsOutsideDay: 0,
    });
  });

  it('downloadZipStreamed writes exact bytes, leaves no .tmp, and sends redirect manual with a signal', async () => {
    expect(STREAM_IDLE_MS).toBe(60_000);
    const payload = buildRealZip('ok.csv', `${quotesHeader}\n${quoteRow(1, D)}\n`);
    const seen: { redirect: RequestRedirect | undefined; signal: AbortSignal | null | undefined }[] = [];
    const { deps } = makeStreamDeps((async (_input: string | URL, init?: RequestInit) => {
      seen.push({ redirect: init?.redirect, signal: init?.signal });
      return new Response(new Uint8Array(payload), { status: 200 });
    }) as typeof fetch);

    const zipPath = join(dir, 'nested', 'ok.zip');
    const result = await downloadZipStreamed('https://example.test/ok.zip', zipPath, sha256(payload).toUpperCase(), deps);
    expect(result).toBe('ok');
    expect(readFileSync(zipPath).equals(payload)).toBe(true);
    expect(existsSync(`${zipPath}.tmp`)).toBe(false);
    expect(seen).toHaveLength(1);
    expect(seen[0].redirect).toBe('manual');
    expect(seen[0].signal).toBeInstanceOf(AbortSignal);
  });

  it('downloadZipStreamed returns mismatch and leaves neither zipPath nor .tmp', async () => {
    const payload = buildRealZip('bad-sum.csv', `${quotesHeader}\n${quoteRow(1, D)}\n`);
    const { deps } = makeStreamDeps((async () => new Response(new Uint8Array(payload), { status: 200 })) as typeof fetch);

    const zipPath = join(dir, 'mismatch.zip');
    const result = await downloadZipStreamed('https://example.test/mismatch.zip', zipPath, '0'.repeat(64), deps);
    expect(result).toBe('mismatch');
    expect(existsSync(zipPath)).toBe(false);
    expect(existsSync(`${zipPath}.tmp`)).toBe(false);
  });

  it('downloadZipStreamed retries 503 and 429 on schedule and rejects 403 and 302 immediately', async () => {
    const payload = buildRealZip('retry.csv', `${quotesHeader}\n${quoteRow(1, D)}\n`);
    const expected = sha256(payload);

    // 503 then 200
    {
      let calls = 0;
      const { deps, waits } = makeStreamDeps((async () => {
        calls++;
        if (calls === 1) return new Response('busy', { status: 503 });
        return new Response(new Uint8Array(payload), { status: 200 });
      }) as typeof fetch);
      const zipPath = join(dir, 'retry-503.zip');
      const result = await downloadZipStreamed('https://example.test/503.zip', zipPath, expected, deps);
      expect(result).toBe('ok');
      expect(waits).toEqual([1000]);
      expect(readFileSync(zipPath).equals(payload)).toBe(true);
    }

    // 429 five times
    {
      let calls = 0;
      const { deps, waits } = makeStreamDeps((async () => {
        calls++;
        return new Response('rate limit', { status: 429 });
      }) as typeof fetch);
      const zipPath = join(dir, 'fail-429.zip');
      await expect(downloadZipStreamed('https://example.test/429.zip', zipPath, expected, deps)).rejects.toThrow();
      expect(calls).toBe(5);
      expect(waits).toEqual([1000, 2000, 4000, 8000]);
      expect(existsSync(zipPath)).toBe(false);
      expect(existsSync(`${zipPath}.tmp`)).toBe(false);
    }

    // 403
    {
      let calls = 0;
      const { deps, waits } = makeStreamDeps((async () => {
        calls++;
        return new Response('forbidden', { status: 403 });
      }) as typeof fetch);
      const zipPath = join(dir, 'fail-403.zip');
      await expect(downloadZipStreamed('https://example.test/403.zip', zipPath, expected, deps)).rejects.toThrow();
      expect(calls).toBe(1);
      expect(waits).toEqual([]);
      expect(existsSync(zipPath)).toBe(false);
      expect(existsSync(`${zipPath}.tmp`)).toBe(false);
    }

    // 302
    {
      let calls = 0;
      const { deps, waits } = makeStreamDeps((async () => {
        calls++;
        return new Response(null, { status: 302, headers: { location: 'https://other.test/a.zip' } });
      }) as typeof fetch);
      const zipPath = join(dir, 'fail-302.zip');
      await expect(downloadZipStreamed('https://example.test/302.zip', zipPath, expected, deps)).rejects.toThrow(
        /redirect refused/
      );
      expect(calls).toBe(1);
      expect(waits).toEqual([]);
      expect(existsSync(zipPath)).toBe(false);
      expect(existsSync(`${zipPath}.tmp`)).toBe(false);
    }
  });

  it('downloadZipStreamed retries cleanly when a body errors midway without appending', async () => {
    const payload = buildRealZip('midway.csv', `${quotesHeader}\n${quoteRow(1, D)}\n${quoteRow(2, D + 1)}\n`);
    const firstHalf = payload.subarray(0, Math.floor(payload.length / 2));
    let calls = 0;
    const { deps, waits } = makeStreamDeps((async () => {
      calls++;
      if (calls === 1) {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(new Uint8Array(firstHalf));
            controller.error(new Error('stream dropped'));
          },
        });
        return new Response(stream, { status: 200 });
      }
      return new Response(new Uint8Array(payload), { status: 200 });
    }) as typeof fetch);

    const zipPath = join(dir, 'midway.zip');
    const result = await downloadZipStreamed('https://example.test/midway.zip', zipPath, sha256(payload), deps);
    expect(result).toBe('ok');
    expect(calls).toBe(2);
    expect(waits).toEqual([1000]);
    expect(readFileSync(zipPath).equals(payload)).toBe(true);
    expect(existsSync(`${zipPath}.tmp`)).toBe(false);
  });

  it('downloadZipStreamed aborts and retries a stalled body stream using idleMs', async () => {
    const payload = buildRealZip('stall.csv', `${quotesHeader}\n${quoteRow(1, D)}\n`);
    const firstChunk = payload.subarray(0, Math.floor(payload.length / 2));
    let calls = 0;
    let firstSignal: AbortSignal | null | undefined;
    const { deps, waits } = makeStreamDeps((async (_input: string | URL, init?: RequestInit) => {
      calls++;
      if (calls === 1) {
        firstSignal = init?.signal;
        const stalled = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(new Uint8Array(firstChunk));
          },
        });
        return new Response(stalled, { status: 200 });
      }
      return new Response(new Uint8Array(payload), { status: 200 });
    }) as typeof fetch);

    const zipPath = join(dir, 'stalled.zip');
    const result = await downloadZipStreamed('https://example.test/stalled.zip', zipPath, sha256(payload), deps, 30);
    expect(result).toBe('ok');
    expect(calls).toBe(2);
    expect(firstSignal?.aborted).toBe(true);
    expect(waits).toEqual([1000]);
    expect(readFileSync(zipPath).equals(payload)).toBe(true);
    expect(existsSync(`${zipPath}.tmp`)).toBe(false);
  }, 2_000);

  it('downloadZipStreamed preserves an existing zipPath when a call fails', async () => {
    const zipPath = join(dir, 'existing.zip');
    const oldBytes = Buffer.from('previous-zip-bytes');
    writeFileSync(zipPath, oldBytes);

    const { deps } = makeStreamDeps((async () => new Response('forbidden', { status: 403 })) as typeof fetch);
    await expect(downloadZipStreamed('https://example.test/existing.zip', zipPath, 'a'.repeat(64), deps)).rejects.toThrow();
    expect(readFileSync(zipPath).equals(oldBytes)).toBe(true);
    expect(existsSync(`${zipPath}.tmp`)).toBe(false);
  });
});

describe('14. CM1 datasets', () => {
  const quotesHeader = 'update_id,best_bid_price,best_bid_qty,best_ask_price,best_ask_qty,transaction_time,event_time';
  const umTradesHeader = 'agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker';
  const quotesKey = (sym: string, day: string): string =>
    `data/futures/um/daily/bookTicker/${sym}/${sym}-bookTicker-${day}.zip`;
  const umTradesKey = (sym: string, day: string): string =>
    `data/futures/um/daily/aggTrades/${sym}/${sym}-aggTrades-${day}.zip`;
  const spotTradesKey = (sym: string, day: string): string =>
    `data/spot/daily/aggTrades/${sym}/${sym}-aggTrades-${day}.zip`;
  const quoteRow = (id: number, txTime: number): string =>
    `${id},25000.1,0.5,25000.2,0.4,${txTime},${txTime}`;
  const umTradeRow = (id: number, txTime: number): string =>
    `${id},25000.1,0.5,${id},${id},${txTime},true`;
  const spotTradeRow = (id: number, txTime: number): string =>
    `${id},25000.1,0.5,${id},${id + 1},${txTime},true,true`;

  const putRealZip = (bucket: Map<string, Buffer>, key: string, csvName: string, csvText: string): Buffer => {
    const zip = buildRealZip(csvName, csvText);
    bucket.set(key, zip);
    bucket.set(`${key}.CHECKSUM`, Buffer.from(checksumText(key, zip), 'utf8'));
    return zip;
  };

  const dayMs = (day: string): number => Date.parse(`${day}T00:00:00Z`);

  const seedQuotesAndUmTrades = (
    bucket: Map<string, Buffer>,
    symbols: readonly string[],
    days: readonly string[]
  ): void => {
    for (const sym of symbols) {
      for (const day of days) {
        const t = dayMs(day);
        putRealZip(
          bucket,
          quotesKey(sym, day),
          `${sym}-bookTicker-${day}.csv`,
          `${quotesHeader}\n${quoteRow(1, t + 100)}\n`
        );
        putRealZip(
          bucket,
          umTradesKey(sym, day),
          `${sym}-aggTrades-${day}.csv`,
          `${umTradesHeader}\n${umTradeRow(1, t + 200)}\n`
        );
      }
    }
  };

  it('1. declares all 13 datasets, CM1 constants, and cm1Days behavior', () => {
    expect(Object.keys(DATASETS)).toHaveLength(13);
    const all15 = [...CM1_CALENDAR_DAYS, ...CM1_STRESSED_DAYS].sort();

    expect(DATASETS['um-bookticker']).toEqual({
      id: 'um-bookticker',
      market: 'um',
      root: 'data/futures/um',
      kind: 'quotes',
      interval: null,
      intervalMs: null,
      monthlyFolder: null,
      dailyFolder: 'daily/bookTicker/',
      dayRange: null,
      dayList: all15,
      rows: { timeName: 'transaction_time', timeIndex: 5, fieldCount: 7 },
    });
    expect(DATASETS['um-aggtrades']).toEqual({
      id: 'um-aggtrades',
      market: 'um',
      root: 'data/futures/um',
      kind: 'trades',
      interval: null,
      intervalMs: null,
      monthlyFolder: null,
      dailyFolder: 'daily/aggTrades/',
      dayRange: null,
      dayList: all15,
      rows: { timeName: 'transact_time', timeIndex: 5, fieldCount: 7 },
    });
    expect(DATASETS['spot-aggtrades']).toEqual({
      id: 'spot-aggtrades',
      market: 'spot',
      root: 'data/spot',
      kind: 'trades',
      interval: null,
      intervalMs: null,
      monthlyFolder: null,
      dailyFolder: 'daily/aggTrades/',
      dayRange: null,
      dayList: all15,
      rows: { timeName: 'transact_time', timeIndex: 5, fieldCount: 8 },
    });

    expect(CM1_MAX_DROPPED).toBe(3);
    expect(CM1_CAP_BYTES).toBe(75_000_000_000);
    expect(CM1_MIN_FREE_GB).toBe(35);
    expect(CM1_PROBE_SYMBOL).toBe('BTCUSDT');
    expect(CM1_PROBE_DAY).toBe('2023-06-15');

    const d0 = cm1Days(0);
    expect(d0).toHaveLength(15);
    expect(d0).toEqual(all15);
    for (const day of CM1_CALENDAR_DAYS) expect(d0).toContain(day);
    for (const day of CM1_STRESSED_DAYS) expect(d0).toContain(day);

    const d1 = cm1Days(1);
    expect(d1).toHaveLength(14);
    expect(d1).not.toContain('2024-02-28');

    const d3 = cm1Days(3);
    expect(d3).toHaveLength(12);
    expect(d3).not.toContain('2024-02-28');
    expect(d3).not.toContain('2023-10-16');
    expect(d3).not.toContain('2023-08-17');

    expect(() => cm1Days(4)).toThrow();
    expect(() => cm1Days(-1)).toThrow();
    expect(() => cm1Days(1.5)).toThrow();
  });

  it('2. assertDatasetPeriodAllowed permits only the 15 sample days for the three CM1 datasets', () => {
    for (const id of ['um-bookticker', 'um-aggtrades', 'spot-aggtrades'] as const) {
      const spec = DATASETS[id];
      expect(() => assertDatasetPeriodAllowed(spec, '2023-06-15')).not.toThrow();
      expect(() => assertDatasetPeriodAllowed(spec, '2024-02-28')).not.toThrow();

      expect(() => assertDatasetPeriodAllowed(spec, '2023-06-16')).toThrow(/sample day/);
      expect(() => assertDatasetPeriodAllowed(spec, '2024-03-30')).toThrow(/sample day/);
      expect(() => assertDatasetPeriodAllowed(spec, '2025-01-15')).toThrow(/sample day/);
      expect(() => assertDatasetPeriodAllowed(spec, '2023-06')).toThrow(/daily files only/);
    }
  });

  it('3. plans um-bookticker for sample days only, drops empty symbols, and logs day/probe/cap lines', async () => {
    const bucket = new Map<string, Buffer>();
    const days = cm1Days(0);
    for (const day of days) {
      putRealZip(
        bucket,
        quotesKey('BTCUSDT', day),
        `BTCUSDT-bookTicker-${day}.csv`,
        `${quotesHeader}\n${quoteRow(1, dayMs(day) + 100)}\n`
      );
    }
    putRealZip(
      bucket,
      quotesKey('ETHUSDT', '2023-06-15'),
      'ETHUSDT-bookTicker-2023-06-15.csv',
      `${quotesHeader}\n${quoteRow(1, dayMs('2023-06-15') + 100)}\n`
    );
    // Non-sample days and a symbol with no sample day at all
    for (const extraDay of ['2023-05-15', '2023-06-16', '2024-03-30', '2025-01-15']) {
      putRealZip(
        bucket,
        quotesKey('BTCUSDT', extraDay),
        `BTCUSDT-bookTicker-${extraDay}.csv`,
        `${quotesHeader}\n${quoteRow(1, dayMs(extraDay) + 100)}\n`
      );
    }
    putRealZip(
      bucket,
      quotesKey('XRPUSDT', '2023-06-16'),
      'XRPUSDT-bookTicker-2023-06-16.csv',
      `${quotesHeader}\n${quoteRow(1, dayMs('2023-06-16') + 100)}\n`
    );

    const { deps, logs } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', dir], deps)).toBe(0);

    const plan = JSON.parse(readFileSync(join(dir, 'plan.json'), 'utf8'));
    expect(plan.fromMonth).toBeNull();
    expect(plan.toMonth).toBe(LAST_MONTH);
    expect(plan.dayList).toEqual(days);
    expect(plan.droppedStressed).toBe(0);
    expect(plan.symbols).toEqual([
      { symbol: 'BTCUSDT', flags: [], files: 15 },
      { symbol: 'ETHUSDT', flags: [], files: 1 },
    ]);
    expect(plan.files).toHaveLength(16);
    expect(plan.files.every((f: { key: string }) => days.some((d) => f.key.endsWith(`-${d}.zip`)))).toBe(true);

    const btcSize = bucket.get(quotesKey('BTCUSDT', '2023-06-15'))!.length;
    const ethSize = bucket.get(quotesKey('ETHUSDT', '2023-06-15'))!.length;
    expect(logs[0]).toBe(`day 2023-06-15: 2 files, ${btcSize + ethSize} bytes`);
    expect(logs[14]).toBe(`day 2024-03-15: 1 files, ${bucket.get(quotesKey('BTCUSDT', '2024-03-15'))!.length} bytes`);
    expect(logs[15]).toMatch(/^probe um-bookticker: /);
    expect(logs[16]).toMatch(/^probe um-bookticker: header=/);
    expect(logs[17]).toMatch(/^plan um-bookticker: 2 symbols, 16 files,/);
    expect(logs[18]).toBe(`cap: ${plan.totals.bytes} of ${CM1_CAP_BYTES} bytes in 1 plans`);
  });

  it('4. enforces CM1 plan CLI flag rules with exit 64', async () => {
    const bucket = new Map<string, Buffer>();
    const symsFile = join(dir, 'syms.json');
    writeFileSync(symsFile, JSON.stringify(['BTCUSDT']));
    const qDir = join(dir, 'q-dummy');
    const tDir = join(dir, 't-dummy');
    const { deps } = makeFakeDeps(bucket);

    for (const id of ['um-bookticker', 'um-aggtrades', 'spot-aggtrades'] as const) {
      expect(await main(['plan', '--dataset', id, '--dir', join(dir, `${id}-fm`), '--from-month', '2023-06'], deps)).toBe(64);
      expect(await main(['plan', '--dataset', id, '--dir', join(dir, `${id}-tm`), '--to-month', '2024-03'], deps)).toBe(64);
    }

    expect(await main(['plan', '--dataset', 'um-1h', '--dir', join(dir, 'um1h-ds'), '--drop-stressed', '0'], deps)).toBe(64);
    for (const bad of ['4', '-1', 'x']) {
      expect(
        await main(['plan', '--dataset', 'um-bookticker', '--dir', join(dir, `ds-${bad}`), '--drop-stressed', bad], deps)
      ).toBe(64);
    }

    expect(
      await main(['plan', '--dataset', 'um-bookticker', '--dir', join(dir, 'bt-qp'), '--quotes-plan', qDir], deps)
    ).toBe(64);

    expect(await main(['plan', '--dataset', 'um-aggtrades', '--dir', join(dir, 'ua-noqp')], deps)).toBe(64);
    expect(
      await main(['plan', '--dataset', 'um-aggtrades', '--dir', join(dir, 'ua-syms'), '--quotes-plan', qDir, '--symbols', symsFile], deps)
    ).toBe(64);

    expect(
      await main(['plan', '--dataset', 'spot-aggtrades', '--dir', join(dir, 'sa-nosyms'), '--quotes-plan', qDir, '--trades-plan', tDir], deps)
    ).toBe(64);
    expect(
      await main(['plan', '--dataset', 'spot-aggtrades', '--dir', join(dir, 'sa-noqp'), '--symbols', symsFile, '--trades-plan', tDir], deps)
    ).toBe(64);
    expect(
      await main(['plan', '--dataset', 'spot-aggtrades', '--dir', join(dir, 'sa-notp'), '--symbols', symsFile, '--quotes-plan', qDir], deps)
    ).toBe(64);
  });

  it('5. excludes dropped stressed days when --drop-stressed 2 is passed', async () => {
    const bucket = new Map<string, Buffer>();
    seedQuotesAndUmTrades(bucket, ['BTCUSDT'], cm1Days(0));

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', dir, '--drop-stressed', '2'], deps)).toBe(0);

    const plan = JSON.parse(readFileSync(join(dir, 'plan.json'), 'utf8'));
    expect(plan.droppedStressed).toBe(2);
    expect(plan.dayList).toHaveLength(13);
    expect(plan.dayList).toEqual(cm1Days(2));
    expect(plan.files).toHaveLength(13);
    expect(plan.files.some((f: { key: string }) => f.key.includes('2024-02-28') || f.key.includes('2023-10-16'))).toBe(false);
  });

  it('6. plans um-aggtrades with exact pairs from quotes plan and records pairsFrom.planSha256', async () => {
    const bucket = new Map<string, Buffer>();
    const days = cm1Days(0);
    for (const day of days) {
      putRealZip(
        bucket,
        quotesKey('BTCUSDT', day),
        `BTCUSDT-bookTicker-${day}.csv`,
        `${quotesHeader}\n${quoteRow(1, dayMs(day) + 100)}\n`
      );
      putRealZip(
        bucket,
        umTradesKey('BTCUSDT', day),
        `BTCUSDT-aggTrades-${day}.csv`,
        `${umTradesHeader}\n${umTradeRow(1, dayMs(day) + 200)}\n`
      );
    }
    // ETHUSDT only has 2023-06-15 in quotes, but both 2023-06-15 and 2023-07-15 in trades, plus SOLUSDT in trades only
    putRealZip(
      bucket,
      quotesKey('ETHUSDT', '2023-06-15'),
      'ETHUSDT-bookTicker-2023-06-15.csv',
      `${quotesHeader}\n${quoteRow(1, dayMs('2023-06-15') + 100)}\n`
    );
    putRealZip(
      bucket,
      umTradesKey('ETHUSDT', '2023-06-15'),
      'ETHUSDT-aggTrades-2023-06-15.csv',
      `${umTradesHeader}\n${umTradeRow(1, dayMs('2023-06-15') + 200)}\n`
    );
    putRealZip(
      bucket,
      umTradesKey('ETHUSDT', '2023-07-15'),
      'ETHUSDT-aggTrades-2023-07-15.csv',
      `${umTradesHeader}\n${umTradeRow(1, dayMs('2023-07-15') + 200)}\n`
    );
    putRealZip(
      bucket,
      umTradesKey('SOLUSDT', '2023-06-15'),
      'SOLUSDT-aggTrades-2023-06-15.csv',
      `${umTradesHeader}\n${umTradeRow(1, dayMs('2023-06-15') + 200)}\n`
    );

    const qDir = join(dir, 'quotes');
    const tDir = join(dir, 'trades');
    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', qDir], deps)).toBe(0);
    expect(await main(['plan', '--dataset', 'um-aggtrades', '--dir', tDir, '--quotes-plan', qDir], deps)).toBe(0);

    const quotesPlanBytes = readFileSync(join(qDir, 'plan.json'));
    const quotesPlan = JSON.parse(quotesPlanBytes.toString('utf8'));
    const tradesPlan = JSON.parse(readFileSync(join(tDir, 'plan.json'), 'utf8'));

    expect(tradesPlan.pairsFrom).toEqual({
      planSha256: sha256(quotesPlanBytes),
      files: quotesPlan.files.length,
    });
    expect(tradesPlan.files.map((f: { key: string }) => f.key)).toEqual(
      [...days.map((d) => umTradesKey('BTCUSDT', d)), umTradesKey('ETHUSDT', '2023-06-15')].sort()
    );
  });

  it('7. exits 2 and writes no plan when um-aggtrades or spot-aggtrades has missing pairs', async () => {
    const bucket = new Map<string, Buffer>();
    const days = cm1Days(0);
    seedQuotesAndUmTrades(bucket, ['BTCUSDT', 'ETHUSDT'], days);
    // Remove 2 um-aggtrades zips and 1 .CHECKSUM
    bucket.delete(umTradesKey('BTCUSDT', '2023-08-15'));
    bucket.delete(`${umTradesKey('BTCUSDT', '2023-08-15')}.CHECKSUM`);
    bucket.delete(umTradesKey('ETHUSDT', '2023-07-15'));
    bucket.delete(`${umTradesKey('ETHUSDT', '2023-07-15')}.CHECKSUM`);
    bucket.delete(`${umTradesKey('ETHUSDT', '2023-06-15')}.CHECKSUM`);

    const qDir = join(dir, 'quotes');
    const tDir = join(dir, 'um-trades');
    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', qDir], deps)).toBe(0);

    const umLogs: string[] = [];
    expect(
      await main(['plan', '--dataset', 'um-aggtrades', '--dir', tDir, '--quotes-plan', qDir], {
        ...deps,
        log: (m) => umLogs.push(m),
      })
    ).toBe(2);
    expect(existsSync(join(tDir, 'plan.json'))).toBe(false);
    expect(umLogs).toEqual([
      'missing pair: BTCUSDT 2023-08-15',
      'missing pair: ETHUSDT 2023-06-15',
      'missing pair: ETHUSDT 2023-07-15',
      'um-aggtrades: 3 of 30 pairs missing, no plan written',
    ]);

    // Now fix um-aggtrades and test spot-aggtrades with 1 missing pair
    const bucket2 = new Map<string, Buffer>();
    seedQuotesAndUmTrades(bucket2, ['BTCUSDT'], days);
    for (const day of days) {
      putRealZip(
        bucket2,
        spotTradesKey('BTCUSDT', day),
        `BTCUSDT-aggTrades-${day}.csv`,
        `${spotTradeRow(1, dayMs(day) + 300)}\n`
      );
    }
    bucket2.delete(spotTradesKey('BTCUSDT', '2023-09-15'));
    bucket2.delete(`${spotTradesKey('BTCUSDT', '2023-09-15')}.CHECKSUM`);

    const qDir2 = join(dir, 'quotes2');
    const tDir2 = join(dir, 'um-trades2');
    const sDir = join(dir, 'spot-trades');
    const symsFile = join(dir, 'spot-syms.json');
    writeFileSync(symsFile, JSON.stringify(['BTCUSDT']));
    const { deps: deps2 } = makeFakeDeps(bucket2);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', qDir2], deps2)).toBe(0);
    expect(await main(['plan', '--dataset', 'um-aggtrades', '--dir', tDir2, '--quotes-plan', qDir2], deps2)).toBe(0);

    const spotLogs: string[] = [];
    expect(
      await main(
        [
          'plan',
          '--dataset',
          'spot-aggtrades',
          '--dir',
          sDir,
          '--symbols',
          symsFile,
          '--quotes-plan',
          qDir2,
          '--trades-plan',
          tDir2,
        ],
        { ...deps2, log: (m) => spotLogs.push(m) }
      )
    ).toBe(2);
    expect(existsSync(join(sDir, 'plan.json'))).toBe(false);
    expect(spotLogs).toEqual([
      'missing pair: BTCUSDT 2023-09-15',
      'spot-aggtrades: 1 of 15 pairs missing, no plan written',
    ]);
  });

  it('8. refuses exit 64 when --quotes-plan dayList does not match --drop-stressed', async () => {
    const bucket = new Map<string, Buffer>();
    seedQuotesAndUmTrades(bucket, ['BTCUSDT'], cm1Days(0));

    const qDir = join(dir, 'quotes-ds1');
    const tDir = join(dir, 'trades-ds0');
    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', qDir, '--drop-stressed', '1'], deps)).toBe(0);
    expect(await main(['plan', '--dataset', 'um-aggtrades', '--dir', tDir, '--quotes-plan', qDir], deps)).toBe(64);
    expect(existsSync(join(tDir, 'plan.json'))).toBe(false);
  });

  it('9. enforces CM1_CAP_BYTES across all three plans without probing when over cap', async () => {
    const bucket = new Map<string, Buffer>();
    const days = cm1Days(0);
    seedQuotesAndUmTrades(bucket, ['BTCUSDT'], days);
    for (const day of days) {
      putRealZip(
        bucket,
        spotTradesKey('BTCUSDT', day),
        `BTCUSDT-aggTrades-${day}.csv`,
        `${spotTradeRow(1, dayMs(day) + 300)}\n`
      );
    }

    const symsFile = join(dir, 'syms.json');
    writeFileSync(symsFile, JSON.stringify(['BTCUSDT']));

    let bumpOneByte = false;
    const base = makeFakeDeps(bucket);
    const listObjectsWithSizes = async (prefix: string): Promise<{ key: string; size: number }[]> => {
      const objs = await base.deps.listObjects!(prefix);
      return objs.map((o) => {
        if (!o.key.endsWith('.zip')) return o;
        if (o.key.includes('/bookTicker/')) return { key: o.key, size: 3_000_000_000 };
        if (o.key.includes('/futures/um/daily/aggTrades/')) return { key: o.key, size: 1_000_000_000 };
        if (bumpOneByte && o.key === spotTradesKey('BTCUSDT', '2023-07-15')) {
          return { key: o.key, size: 1_000_000_001 };
        }
        return { key: o.key, size: 1_000_000_000 };
      });
    };

    const qDir = join(dir, 'cap-q');
    const tDir = join(dir, 'cap-t');
    const sOkDir = join(dir, 'cap-s-ok');
    const sOverDir = join(dir, 'cap-s-over');
    const capDeps: MainDeps = { ...base.deps, listObjects: listObjectsWithSizes };

    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', qDir], capDeps)).toBe(0);
    expect(await main(['plan', '--dataset', 'um-aggtrades', '--dir', tDir, '--quotes-plan', qDir], capDeps)).toBe(0);
    expect(
      await main(
        [
          'plan',
          '--dataset',
          'spot-aggtrades',
          '--dir',
          sOkDir,
          '--symbols',
          symsFile,
          '--quotes-plan',
          qDir,
          '--trades-plan',
          tDir,
        ],
        capDeps
      )
    ).toBe(0);
    expect(existsSync(join(sOkDir, 'plan.json'))).toBe(true);

    bumpOneByte = true;
    base.fetchRequests.length = 0;
    base.logs.length = 0;
    expect(
      await main(
        [
          'plan',
          '--dataset',
          'spot-aggtrades',
          '--dir',
          sOverDir,
          '--symbols',
          symsFile,
          '--quotes-plan',
          qDir,
          '--trades-plan',
          tDir,
        ],
        capDeps
      )
    ).toBe(2);
    expect(existsSync(join(sOverDir, 'plan.json'))).toBe(false);
    expect(base.fetchRequests).toEqual([]);
    expect(base.logs).toContain(`cap: ${CM1_CAP_BYTES + 1} bytes over ${CM1_CAP_BYTES} with 0 stressed days dropped, no plan written`);
  });

  it('10. logs probe counts, keeps verified probe zip for fetch, and fails on bad header, 404, or missing probe key', async () => {
    const D = dayMs(CM1_PROBE_DAY);

    // Good probe with header, 1 bad row, 1 row outside day, 1 row inside day
    {
      const bucket = new Map<string, Buffer>();
      const probeKey = quotesKey(CM1_PROBE_SYMBOL, CM1_PROBE_DAY);
      const probeZip = putRealZip(
        bucket,
        probeKey,
        `${CM1_PROBE_SYMBOL}-bookTicker-${CM1_PROBE_DAY}.csv`,
        [
          quotesHeader,
          quoteRow(1, D + 1000),
          quoteRow(2, D - 1),
          '3,25000.1,0.5,25000.2,0.4,bad_time,1686787200000',
        ].join('\n')
      );

      const subDir = join(dir, 'probe-ok');
      const { deps, fetchRequests, logs } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', subDir], deps)).toBe(0);
      expect(logs).toContain(`probe um-bookticker: ${probeKey} bytes=${probeZip.length} sha256=${sha256(probeZip)} matches CHECKSUM`);
      expect(logs).toContain(
        `probe um-bookticker: header=${quotesHeader} fields=7 rows=2 badRows=1 rowsOutsideDay=1`
      );
      expect(existsSync(join(subDir, 'zips', probeKey))).toBe(true);

      fetchRequests.length = 0;
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(0);
      expect(fetchRequests).toEqual([]);
    }

    // Wrong header column index
    {
      const bucket = new Map<string, Buffer>();
      const badHeader = 'update_id,best_bid_price,best_bid_qty,best_ask_price,best_ask_qty,event_time,transaction_time';
      putRealZip(
        bucket,
        quotesKey(CM1_PROBE_SYMBOL, CM1_PROBE_DAY),
        `${CM1_PROBE_SYMBOL}-bookTicker-${CM1_PROBE_DAY}.csv`,
        `${badHeader}\n${quoteRow(1, D + 100)}\n`
      );
      const subDir = join(dir, 'probe-bad-header');
      const { deps, logs } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', subDir], deps)).toBe(2);
      expect(existsSync(join(subDir, 'plan.json'))).toBe(false);
      expect(logs.some((l) => l.startsWith('probe failed:'))).toBe(true);
    }

    // Probe 404
    {
      const bucket = new Map<string, Buffer>();
      const probeKey = quotesKey(CM1_PROBE_SYMBOL, CM1_PROBE_DAY);
      putRealZip(
        bucket,
        probeKey,
        `${CM1_PROBE_SYMBOL}-bookTicker-${CM1_PROBE_DAY}.csv`,
        `${quotesHeader}\n${quoteRow(1, D + 100)}\n`
      );
      const subDir = join(dir, 'probe-404');
      const { deps, logs } = makeFakeDeps(bucket, {
        fetchFn: (async () => new Response('Not Found', { status: 404 })) as typeof fetch,
      });
      expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', subDir], deps)).toBe(2);
      expect(existsSync(join(subDir, 'plan.json'))).toBe(false);
      expect(logs.some((l) => l.startsWith('probe failed:'))).toBe(true);
    }

    // Bucket without the probe key
    {
      const bucket = new Map<string, Buffer>();
      putRealZip(
        bucket,
        quotesKey('ETHUSDT', CM1_PROBE_DAY),
        `ETHUSDT-bookTicker-${CM1_PROBE_DAY}.csv`,
        `${quotesHeader}\n${quoteRow(1, D + 100)}\n`
      );
      const subDir = join(dir, 'probe-missing');
      const { deps, logs } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', subDir], deps)).toBe(2);
      expect(existsSync(join(subDir, 'plan.json'))).toBe(false);
      expect(logs.some((l) => l.startsWith('probe file is not in the plan:'))).toBe(true);
    }
  });

  it('11. fetches and verifies um-bookticker and spot-aggtrades (no header, 8 fields) with streamed reports', async () => {
    const D1 = dayMs('2023-06-15');
    const D2 = dayMs('2023-07-15');

    // Part A: um-bookticker
    {
      const bucket = new Map<string, Buffer>();
      const kBtc = quotesKey('BTCUSDT', '2023-06-15');
      const kEth1 = quotesKey('ETHUSDT', '2023-06-15');
      const kEth2 = quotesKey('ETHUSDT', '2023-07-15');

      const zBtc = putRealZip(
        bucket,
        kBtc,
        'BTCUSDT-bookTicker-2023-06-15.csv',
        `${quotesHeader}\n${quoteRow(1, D1 + 100)}\n`
      );
      const zEth1 = putRealZip(
        bucket,
        kEth1,
        'ETHUSDT-bookTicker-2023-06-15.csv',
        `${quotesHeader}\n${quoteRow(1, D1 + 200)}\n${quoteRow(2, D1 - 500)}\n`
      );
      const zEth2 = putRealZip(
        bucket,
        kEth2,
        'ETHUSDT-bookTicker-2023-07-15.csv',
        `${quotesHeader}\n${quoteRow(1, D2 + 300)}\n1,25000.1,0.5,25000.2,0.4,bad_ts,1\n`
      );

      const subDir = join(dir, 'bt-fv');
      const inner = makeFakeDeps(bucket);
      const zipRedirects: (RequestRedirect | undefined)[] = [];
      const deps: MainDeps = {
        ...inner.deps,
        fetchFn: ((input: string | URL, init?: RequestInit) => {
          if (String(input).endsWith('.zip')) zipRedirects.push(init?.redirect);
          return inner.deps.fetchFn!(input, init);
        }) as typeof fetch,
      };

      expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', subDir], deps)).toBe(0);
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(0);

      for (const k of [kBtc, kEth1, kEth2]) {
        expect(existsSync(join(subDir, 'zips', k))).toBe(true);
        expect(existsSync(join(subDir, 'zips', `${k}.CHECKSUM`))).toBe(true);
      }
      expect(zipRedirects.length).toBeGreaterThan(0);
      expect(zipRedirects.every((r) => r === 'manual')).toBe(true);

      const manifestLines = readFileSync(join(subDir, 'manifest.jsonl'), 'utf8')
        .trim()
        .split('\n')
        .map((l) => JSON.parse(l));
      expect(manifestLines.map((e) => e.key)).toEqual([kBtc, kEth1, kEth2].sort());
      for (const entry of manifestLines) {
        expect(Object.keys(entry).at(-1)).toBe('rowsOutsideDay');
      }
      expect(manifestLines.find((e) => e.key === kBtc)).toEqual({
        key: kBtc,
        symbol: 'BTCUSDT',
        period: '2023-06-15',
        bytes: zBtc.length,
        sha256: sha256(zBtc),
        rows: 1,
        badRows: 0,
        firstTime: D1 + 100,
        lastTime: D1 + 100,
        rowsAfterEnd: 0,
        rowsOutsideDay: 0,
      });
      expect(manifestLines.find((e) => e.key === kEth1)).toEqual({
        key: kEth1,
        symbol: 'ETHUSDT',
        period: '2023-06-15',
        bytes: zEth1.length,
        sha256: sha256(zEth1),
        rows: 2,
        badRows: 0,
        firstTime: D1 - 500,
        lastTime: D1 + 200,
        rowsAfterEnd: 0,
        rowsOutsideDay: 1,
      });
      expect(manifestLines.find((e) => e.key === kEth2)).toEqual({
        key: kEth2,
        symbol: 'ETHUSDT',
        period: '2023-07-15',
        bytes: zEth2.length,
        sha256: sha256(zEth2),
        rows: 1,
        badRows: 1,
        firstTime: D2 + 300,
        lastTime: D2 + 300,
        rowsAfterEnd: 0,
        rowsOutsideDay: 0,
      });

      expect(JSON.parse(readFileSync(join(subDir, 'gaps.json'), 'utf8'))).toEqual({
        dataset: 'um-bookticker',
        symbols: [
          {
            symbol: 'BTCUSDT',
            rows: 1,
            firstTime: D1 + 100,
            lastTime: D1 + 100,
            missingSteps: 0,
            gapRanges: [],
            dailyFiles: ['2023-06-15'],
            conflicts: 0,
          },
          {
            symbol: 'ETHUSDT',
            rows: 3,
            firstTime: D1 - 500,
            lastTime: D2 + 300,
            missingSteps: 0,
            gapRanges: [],
            dailyFiles: ['2023-06-15', '2023-07-15'],
            conflicts: 0,
          },
        ],
      });

      const fetchedIdx = inner.logs.findIndex((l) => l.startsWith('fetched um-bookticker:'));
      expect(fetchedIdx).toBeGreaterThanOrEqual(0);
      expect(inner.logs.slice(fetchedIdx + 1, fetchedIdx + 3)).toEqual([
        "um-bookticker: rows outside their file's day: 1 in 1 files",
        'um-bookticker: bad rows: 1 in 1 files',
      ]);

      inner.fetchRequests.length = 0;
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(0);
      expect(inner.fetchRequests).toEqual([]);

      const verifyLogs: string[] = [];
      expect(await main(['verify', '--dir', subDir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(0);
      expect(verifyLogs).toEqual([
        "um-bookticker: rows outside their file's day: 1 in 1 files",
        'um-bookticker: bad rows: 1 in 1 files',
        'verified: identical',
      ]);
    }

    // Part B: spot-aggtrades (no header, 8 fields)
    {
      const bucket = new Map<string, Buffer>();
      const twoDays = ['2023-06-15', '2023-07-15'];
      seedQuotesAndUmTrades(bucket, ['BTCUSDT'], twoDays);

      const spotDays = cm1Days(0);
      for (const day of spotDays) {
        const t = dayMs(day);
        const csv =
          day === '2023-07-15'
            ? `${spotTradeRow(1, t + 400)}\n${spotTradeRow(2, t + DAY_MS + 1)}\n1,25000.1,0.5,1,2,${t},true\n`
            : `${spotTradeRow(1, t + 300)}\n`;
        putRealZip(bucket, spotTradesKey('BTCUSDT', day), `BTCUSDT-aggTrades-${day}.csv`, csv);
      }

      const qDir = join(dir, 'sa-q');
      const tDir = join(dir, 'sa-t');
      const sDir = join(dir, 'sa-s');
      const symsFile = join(dir, 'sa-syms.json');
      writeFileSync(symsFile, JSON.stringify(['BTCUSDT']));

      const inner = makeFakeDeps(bucket);
      const zipRedirects: (RequestRedirect | undefined)[] = [];
      const deps: MainDeps = {
        ...inner.deps,
        fetchFn: ((input: string | URL, init?: RequestInit) => {
          if (String(input).endsWith('.zip')) zipRedirects.push(init?.redirect);
          return inner.deps.fetchFn!(input, init);
        }) as typeof fetch,
      };

      expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', qDir], deps)).toBe(0);
      expect(await main(['plan', '--dataset', 'um-aggtrades', '--dir', tDir, '--quotes-plan', qDir], deps)).toBe(0);
      expect(
        await main(
          [
            'plan',
            '--dataset',
            'spot-aggtrades',
            '--dir',
            sDir,
            '--symbols',
            symsFile,
            '--quotes-plan',
            qDir,
            '--trades-plan',
            tDir,
          ],
          deps
        )
      ).toBe(0);
      expect(await main(['fetch', '--dir', sDir], deps)).toBe(0);

      for (const day of spotDays) {
        const k = spotTradesKey('BTCUSDT', day);
        expect(existsSync(join(sDir, 'zips', k))).toBe(true);
        expect(existsSync(join(sDir, 'zips', `${k}.CHECKSUM`))).toBe(true);
      }
      expect(zipRedirects.length).toBeGreaterThan(0);
      expect(zipRedirects.every((r) => r === 'manual')).toBe(true);

      const manifestLines = readFileSync(join(sDir, 'manifest.jsonl'), 'utf8')
        .trim()
        .split('\n')
        .map((l) => JSON.parse(l));
      expect(manifestLines).toHaveLength(15);
      for (const entry of manifestLines) {
        expect(Object.keys(entry).at(-1)).toBe('rowsOutsideDay');
      }
      const julyEntry = manifestLines.find((e) => e.key === spotTradesKey('BTCUSDT', '2023-07-15'));
      expect(julyEntry).toMatchObject({
        rows: 2,
        badRows: 1,
        firstTime: D2 + 400,
        lastTime: D2 + DAY_MS + 1,
        rowsOutsideDay: 1,
      });

      const gaps = JSON.parse(readFileSync(join(sDir, 'gaps.json'), 'utf8'));
      expect(gaps).toEqual({
        dataset: 'spot-aggtrades',
        symbols: [
          {
            symbol: 'BTCUSDT',
            rows: 16,
            firstTime: D1 + 300,
            lastTime: dayMs('2024-03-15') + 300,
            missingSteps: 0,
            gapRanges: [],
            dailyFiles: spotDays,
            conflicts: 0,
          },
        ],
      });

      const fetchedIdx = inner.logs.findIndex((l) => l.startsWith('fetched spot-aggtrades:'));
      expect(fetchedIdx).toBeGreaterThanOrEqual(0);
      expect(inner.logs.slice(fetchedIdx + 1, fetchedIdx + 3)).toEqual([
        "spot-aggtrades: rows outside their file's day: 1 in 1 files",
        'spot-aggtrades: bad rows: 1 in 1 files',
      ]);

      inner.fetchRequests.length = 0;
      expect(await main(['fetch', '--dir', sDir], deps)).toBe(0);
      expect(inner.fetchRequests).toEqual([]);

      const verifyLogs: string[] = [];
      expect(await main(['verify', '--dir', sDir], { ...deps, log: (m) => verifyLogs.push(m) })).toBe(0);
      expect(verifyLogs).toEqual([
        "spot-aggtrades: rows outside their file's day: 1 in 1 files",
        'spot-aggtrades: bad rows: 1 in 1 files',
        'verified: identical',
      ]);
    }
  });

  it('12. leaves no zip, .tmp, .CHECKSUM, or SHA256SUMS when checksum never matches for a streamed file', async () => {
    const bucket = new Map<string, Buffer>();
    const kProbe = quotesKey('BTCUSDT', CM1_PROBE_DAY);
    const kBad = quotesKey('ETHUSDT', CM1_PROBE_DAY);
    putRealZip(
      bucket,
      kProbe,
      'BTCUSDT-bookTicker-2023-06-15.csv',
      `${quotesHeader}\n${quoteRow(1, dayMs(CM1_PROBE_DAY) + 100)}\n`
    );
    putRealZip(
      bucket,
      kBad,
      'ETHUSDT-bookTicker-2023-06-15.csv',
      `${quotesHeader}\n${quoteRow(1, dayMs(CM1_PROBE_DAY) + 100)}\n`
    );

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', dir], deps)).toBe(0);

    // Corrupt ETHUSDT's checksum after plan so fetch fails checksum twice
    bucket.set(`${kBad}.CHECKSUM`, Buffer.from(`${'0'.repeat(64)}  ETHUSDT-bookTicker-2023-06-15.zip\n`, 'utf8'));
    expect(await main(['fetch', '--dir', dir], deps)).toBe(2);

    expect(existsSync(join(dir, 'zips', kBad))).toBe(false);
    expect(existsSync(join(dir, 'zips', `${kBad}.tmp`))).toBe(false);
    expect(existsSync(join(dir, 'zips', `${kBad}.CHECKSUM`))).toBe(false);
    expect(existsSync(join(dir, 'zips', `${kBad}.CHECKSUM.tmp`))).toBe(false);
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(false);
  });

  it('13. exits 2 with Unexpected header line and writes no manifest.jsonl when a file has a wrong header', async () => {
    const bucket = new Map<string, Buffer>();
    const kProbe = quotesKey('BTCUSDT', CM1_PROBE_DAY);
    const kBad = quotesKey('ETHUSDT', CM1_PROBE_DAY);
    putRealZip(
      bucket,
      kProbe,
      'BTCUSDT-bookTicker-2023-06-15.csv',
      `${quotesHeader}\n${quoteRow(1, dayMs(CM1_PROBE_DAY) + 100)}\n`
    );
    const wrongHeader = 'update_id,best_bid_price,best_bid_qty,best_ask_price,best_ask_qty,event_time,transaction_time';
    putRealZip(
      bucket,
      kBad,
      'ETHUSDT-bookTicker-2023-06-15.csv',
      `${wrongHeader}\n${quoteRow(1, dayMs(CM1_PROBE_DAY) + 100)}\n`
    );

    const { deps, logs } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(2);
    expect(logs.some((l) => l.includes('Unexpected header in'))).toBe(true);
    expect(existsSync(join(dir, 'manifest.jsonl'))).toBe(false);
    expect(existsSync(join(dir, 'SHA256SUMS'))).toBe(false);
  });

  it('14. refuses tampered dayList, non-sample key, droppedStressed 4, forbidden zip on disk, and dayList on um-1h', async () => {
    const bucket = new Map<string, Buffer>();
    const twoDays = ['2023-06-15', '2023-07-15'];
    for (const day of twoDays) {
      putRealZip(
        bucket,
        quotesKey('BTCUSDT', day),
        `BTCUSDT-bookTicker-${day}.csv`,
        `${quotesHeader}\n${quoteRow(1, dayMs(day) + 100)}\n`
      );
    }

    const setupCm1Plan = async (name: string): Promise<{ subDir: string; deps: MainDeps; fetchRequests: string[] }> => {
      const subDir = join(dir, name);
      const { deps, fetchRequests } = makeFakeDeps(bucket);
      expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', subDir], deps)).toBe(0);
      expect(existsSync(join(subDir, 'zips', quotesKey('BTCUSDT', '2023-07-15')))).toBe(false);
      fetchRequests.length = 0;
      return { subDir, deps, fetchRequests };
    };

    // Case 1: dayList has one day replaced
    {
      const { subDir, deps, fetchRequests } = await setupCm1Plan('bad-daylist');
      const planPath = join(subDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.dayList[0] = '2023-06-16';
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
      expect(await main(['verify', '--dir', subDir], deps)).toBe(1);
    }

    // Case 2: planned key of 2023-06-16
    {
      const { subDir, deps, fetchRequests } = await setupCm1Plan('bad-key');
      const planPath = join(subDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.files[1].key = quotesKey('BTCUSDT', '2023-06-16');
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
      expect(await main(['verify', '--dir', subDir], deps)).toBe(1);
    }

    // Case 3: droppedStressed: 4
    {
      const { subDir, deps, fetchRequests } = await setupCm1Plan('bad-dropped');
      const planPath = join(subDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.droppedStressed = 4;
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
      expect(await main(['verify', '--dir', subDir], deps)).toBe(1);
    }

    // Case 4: zip of 2023-06-16 put under zips/
    {
      const { subDir, deps, fetchRequests } = await setupCm1Plan('bad-disk-zip');
      const badZipPath = join(subDir, 'zips', quotesKey('BTCUSDT', '2023-06-16'));
      mkdirSync(dirname(badZipPath), { recursive: true });
      writeFileSync(badZipPath, 'not a zip');
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
      expect(await main(['verify', '--dir', subDir], deps)).toBe(1);
    }

    // Case 5: plan of um-1h that carries a dayList key
    {
      const um1hBucket = new Map<string, Buffer>();
      const k = 'data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2026-10.zip';
      putZip(um1hBucket, k, 'BTCUSDT-1h-2026-10.csv', klineRow(Date.UTC(2026, 9, 1)));
      const subDir = join(dir, 'um1h-daylist');
      const { deps, fetchRequests } = makeFakeDeps(um1hBucket);
      expect(await main(['plan', '--dataset', 'um-1h', '--dir', subDir], deps)).toBe(0);
      const planPath = join(subDir, 'plan.json');
      const plan = JSON.parse(readFileSync(planPath, 'utf8'));
      plan.dayList = cm1Days(0);
      writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`);
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
    }
  });

  it('15. refuses --min-free-gb 34 with exit 64 and zero requests, and accepts --min-free-gb 35', async () => {
    const bucket = new Map<string, Buffer>();
    const twoDays = ['2023-06-15', '2023-07-15'];
    seedQuotesAndUmTrades(bucket, ['BTCUSDT'], twoDays);
    const spotDays = cm1Days(0);
    for (const day of spotDays) {
      putRealZip(
        bucket,
        spotTradesKey('BTCUSDT', day),
        `BTCUSDT-aggTrades-${day}.csv`,
        `${spotTradeRow(1, dayMs(day) + 300)}\n`
      );
    }

    const qDir = join(dir, 'floor-q');
    const tDir = join(dir, 'floor-t');
    const sDir = join(dir, 'floor-s');
    const symsFile = join(dir, 'floor-syms.json');
    writeFileSync(symsFile, JSON.stringify(['BTCUSDT']));

    // The plan step downloads its probe file under the default floor of 60 GB, so the three plans are made with
    // 100 GB free. The fetches then run with 40 GB free: under the default floor, above the CM1 floor of 35 GB.
    let freeGb = 100;
    const { deps, fetchRequests } = makeFakeDeps(bucket, {
      freeBytes: () => freeGb * 1e9,
    });

    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', qDir], deps)).toBe(0);
    expect(await main(['plan', '--dataset', 'um-aggtrades', '--dir', tDir, '--quotes-plan', qDir], deps)).toBe(0);
    expect(
      await main(
        [
          'plan',
          '--dataset',
          'spot-aggtrades',
          '--dir',
          sDir,
          '--symbols',
          symsFile,
          '--quotes-plan',
          qDir,
          '--trades-plan',
          tDir,
        ],
        deps
      )
    ).toBe(0);

    freeGb = 40;
    for (const subDir of [qDir, tDir, sDir]) {
      fetchRequests.length = 0;
      expect(await main(['fetch', '--dir', subDir, '--min-free-gb', '34'], deps)).toBe(64);
      expect(fetchRequests).toEqual([]);
      // Without the flag the default floor of 60 GB stops the fetch at 40 GB free, before any request.
      expect(await main(['fetch', '--dir', subDir], deps)).toBe(2);
      expect(fetchRequests).toEqual([]);
      expect(await main(['fetch', '--dir', subDir, '--min-free-gb', '35'], deps)).toBe(0);
    }
  });

  it('16. verify catches a 1-byte zip mutation and a tampered manifest even with rehashed SHA256SUMS', async () => {
    const bucket = new Map<string, Buffer>();
    const k = quotesKey('BTCUSDT', CM1_PROBE_DAY);
    putRealZip(
      bucket,
      k,
      'BTCUSDT-bookTicker-2023-06-15.csv',
      `${quotesHeader}\n${quoteRow(1, dayMs(CM1_PROBE_DAY) + 100)}\n`
    );

    const { deps } = makeFakeDeps(bucket);
    expect(await main(['plan', '--dataset', 'um-bookticker', '--dir', dir], deps)).toBe(0);
    expect(await main(['fetch', '--dir', dir], deps)).toBe(0);

    const sumsPath = join(dir, 'SHA256SUMS');
    const origSums = readFileSync(sumsPath);
    const zipPath = join(dir, 'zips', k);
    const origZip = readFileSync(zipPath);
    const manifestPath = join(dir, 'manifest.jsonl');
    const origManifest = readFileSync(manifestPath);

    // 1. Mutate 1 byte of the zip
    const mutatedZip = Buffer.from(origZip);
    mutatedZip[mutatedZip.length - 1] ^= 0xff;
    writeFileSync(zipPath, mutatedZip);
    const mutLogs: string[] = [];
    expect(await main(['verify', '--dir', dir], { ...deps, log: (m) => mutLogs.push(m) })).toBe(1);
    expect(mutLogs.some((l) => l.includes('mismatch'))).toBe(true);
    writeFileSync(zipPath, origZip);

    // 2. Edit a manifest line and rehash SHA256SUMS
    const tampered = origManifest.toString('utf8').replace('"rows":1', '"rows":99');
    writeFileSync(manifestPath, tampered);
    writeFileSync(
      sumsPath,
      origSums.toString('utf8').replace(`${sha256(origManifest)}  manifest.jsonl`, `${sha256(tampered)}  manifest.jsonl`)
    );
    expect(await main(['verify', '--dir', dir], deps)).toBe(1);
  });
});
