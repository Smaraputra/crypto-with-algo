/**
 * KEYLESS HOURLY OKX POSITIONING AND LIQUIDATION SNAPSHOT RECORDER.
 *
 * PURPOSE.
 * Keyless hourly snapshot of OKX 5 minute positioning statistics and recent liquidation fills for
 * the signal coins. It records only. No rule is judged on its data until a lock names it.
 * Read-only and keyless: no API key, no signing, no account.
 *
 * THE CALLS.
 * - GET https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio?ccy=<C>&period=5m
 * - GET https://www.okx.com/api/v5/rubik/stat/taker-volume?ccy=<C>&instType=CONTRACTS&period=5m
 * - GET https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-volume?ccy=<C>&period=5m
 * - GET https://www.okx.com/api/v5/public/liquidation-orders?instType=SWAP&state=filled&instFamily=<C>-USDT&limit=100[&after=<ts>]
 *
 * TIME SEMANTICS.
 * ts is OUR clock at the start of the run. requestedAt and receivedAt are OUR clock around each
 * call, and receivedAt is taken after retries and after the body was parsed. Row timestamps inside
 * each stored response are OKX's server clock in epoch milliseconds. A later test may treat a row
 * as known only at its call's receivedAt, never at ts and never at the time in the file name: calls
 * run one after another and a retried call can end minutes after ts. A step of the host clock
 * during a call is not detected.
 *
 * RAW RULE.
 * Every JSON body of a successful HTTP response is stored whole in `response`, also when it fails a
 * check below (an error envelope with HTTP 200, an empty, invalid, stale, truncated or stuck
 * result). It is the parsed value written out again, so a number beyond double precision is
 * rounded. The counts in the manifest are derived and drop nothing. A call that failed at the HTTP
 * level (a status of 400 or more, a timeout) or answered with something that is not JSON has no
 * record: the shared client does not keep those bodies, nor the bodies of attempts it retried.
 *
 * SOURCE LIMITS.
 * (1) OKX documents the three statistics calls at 5 requests per 2 seconds per IP, and says 5m
 * data can only be queried within two days.
 * (2) The liquidation list is NOT in OKX's current REST documentation (only the WebSocket channel
 * is), OKX states that it does not represent every liquidation, and it answered with about one day
 * of history when probed on 2026-11-29.
 * (3) Paging asks for fills older than `after`. The next page is asked with the oldest time of
 * the page plus one millisecond, so fills that share that millisecond are fetched AGAIN and none
 * is skipped at a page boundary above the lookback floor (ts - LIQ_LOOKBACK_MS). Paging stops at
 * the floor, so a fill at or below the oldest millisecond of the last page can be missing there:
 * the hourly runs before this one covered it. Pages overlap: a reader drops repeated fills, and
 * cannot tell two real fills with identical fields from one fill listed twice.
 * (4) An empty liquidation list is a valid answer for a quiet coin and cannot be told apart from
 * a broken list.
 * (5) Consecutive hourly runs overlap on purpose (two days of statistics, two hours of fills).
 *
 * COMPLETENESS.
 * A call is ok only when its status is 'ok', and ok means every row passed its check. Other
 * statuses: an HTTP status, 'timeout' or 'network_error' from the client, 'invalid_shape',
 * 'api_error:<code>', 'empty' (a statistics call with no valid row), 'invalid_rows' (at least one
 * row failed its check: a statistics row is a time followed by numbers, a fill needs a time, a
 * size and a price, and a liquidation group must belong to the requested coin), 'stale' (the
 * newest statistics row was older than STAT_MAX_AGE_MS when the answer arrived), 'future' (it was
 * more than STAT_MAX_LEAD_MS ahead of our clock then), 'truncated' (liquidation paging stopped at
 * LIQ_MAX_PAGES before reaching the lookback), 'stuck' (a full liquidation page did not move the
 * cursor back, as when more than a page of fills share one millisecond, or a page held a fill at or
 * after the cursor it was asked with) and 'deadline' (the run passed MAX_RUN_MS and the call was
 * not made). A statistics call is not checked for how many rows it holds. A file is written for
 * every run, a failed one included, so a missing file means the job did not run or could not write
 * it (see the runner's log).
 * Exit code: 0 when every call is ok, 2 when some are, 1 when none is. `rev` in the manifest is
 * the code revision the runner passed (RECORDER_REV), or null.
 *
 * OUTPUT LAYOUT.
 * <out>/okx-snapshots/<YYYY-MM-DD>/<YYYY-MM-DD>T<HH>-<MM>-<SS>Z.jsonl.gz (UTC).
 * Line 1 is the manifest JSON, followed by one JSON line per CallRecord in call order, gzipped.
 * A file is published with a hard link, so an existing snapshot is never replaced. A leftover
 * `<name>.<pid>.tmp` beside it is an interrupted run and is not a snapshot.
 *
 * Usage:
 *   npx tsx scripts/research/okx-recorder.ts --out <DIR> [--coins BTC,ETH] [--dry-run]
 */

import { join } from 'node:path';

import { publishGzipLines, snapshotRelPathIn } from './recorder-files';
import { VenueHttpClient } from './venue-recorder';

export const OKX_BASE = 'https://www.okx.com';
export const SCHEMA_VERSION = 1;
export const DEFAULT_COINS: readonly string[] = ['BTC', 'ETH', 'BNB', 'SOL', 'XRP', 'ADA', 'DOGE', 'AVAX', 'DOT', 'LINK'];
export const STAT_SERIES = ['long_short', 'taker_volume', 'oi_volume'] as const;
export type StatSeries = (typeof STAT_SERIES)[number];
/** Number of string fields in one row of each series. */
export const STAT_WIDTH: Record<StatSeries, number> = { long_short: 2, taker_volume: 3, oi_volume: 3 };
export const LIQ_LOOKBACK_MS = 2 * 60 * 60 * 1000;
export const LIQ_PAGE_LIMIT = 100;
export const LIQ_MAX_PAGES = 10;
/** The newest 5 minute statistics row may be this old. Older means the series stopped updating. */
export const STAT_MAX_AGE_MS = 20 * 60 * 1000;
/** A statistics time may be this far ahead of our clock. */
export const STAT_MAX_LEAD_MS = 60 * 1000;
/** Gap between requests: OKX allows 5 statistics requests per 2 seconds per IP. */
export const MIN_GAP_MS = 500;
export const MAX_RUN_MS = 20 * 60 * 1000;
export const MAX_LIST = 20;

export type CallStatus = 'ok' | number | string;

export interface CallRecord {
  call: 'stat' | 'liquidations';
  series: StatSeries | null;
  coin: string;
  page: number | null;
  requestedAt: number;
  receivedAt: number;
  rows: number;
  /** The whole response body exactly as received. */
  response: unknown;
}

export interface CallSummary {
  call: 'stat' | 'liquidations';
  series: StatSeries | null;
  coin: string;
  page: number | null;
  ok: boolean;
  status: CallStatus;
  rows: number;
  invalidRows: number;
  /** Oldest and newest row time in the response, epoch ms. */
  firstTs: number | null;
  lastTs: number | null;
  requestedAt: number;
  receivedAt: number;
}

export interface CallError { call: string; status: CallStatus }

export interface OkxManifest {
  manifest: true; schema: number; source: 'okx'; ts: number;
  /** Code revision passed by the runner, or null. */
  rev: string | null;
  coins: string[]; calls: CallSummary[]; errors: CallError[]; durationMs: number;
}

export interface JsonClient {
  requestJson(url: string): Promise<{ data: unknown; error: { call: string; status: number | string } | null }>;
}

export interface RecorderCliArgs { out: string | null; coins: string[]; dryRun: boolean }

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function asPlainObject(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function isDigitString(value: unknown): value is string {
  return typeof value === 'string' && /^\d+$/.test(value);
}

/** A string that reads as a finite number, such as "3.19" or "-0.5". */
function isNumberString(value: unknown): value is string {
  return typeof value === 'string' && /^-?\d+(\.\d+)?$/.test(value) && Number.isFinite(Number(value));
}

const STAT_PATHS: Record<StatSeries, (coin: string) => string> = {
  long_short: (coin) => `/api/v5/rubik/stat/contracts/long-short-account-ratio?ccy=${coin}&period=5m`,
  taker_volume: (coin) => `/api/v5/rubik/stat/taker-volume?ccy=${coin}&instType=CONTRACTS&period=5m`,
  oi_volume: (coin) => `/api/v5/rubik/stat/contracts/open-interest-volume?ccy=${coin}&period=5m`,
};

// ---------------------------------------------------------------------------
// URL Builders and Pure Parsers
// ---------------------------------------------------------------------------

/** Builds the OKX 5-minute positioning statistics URL for a series and coin. */
export function statUrl(series: StatSeries, coin: string): string {
  return `${OKX_BASE}${STAT_PATHS[series](coin)}`;
}

/** Builds the OKX public filled liquidation orders URL for a coin and optional `after` cursor. */
export function liquidationUrl(coin: string, after: number | null): string {
  const base = `${OKX_BASE}/api/v5/public/liquidation-orders?instType=SWAP&state=filled&instFamily=${coin}-USDT&limit=${LIQ_PAGE_LIMIT}`;
  return after !== null ? `${base}&after=${after}` : base;
}

/**
 * Checks envelope-level problems on an OKX JSON response: non-object payloads and `code !== '0'`.
 * Returns null when the envelope is valid.
 */
export function envelopeProblem(json: unknown): string | null {
  const env = asPlainObject(json);
  if (!env) return 'invalid_shape';
  if (env.code !== '0') return `api_error:${String(env.code)}`;
  return null;
}

function updateBounds(bounds: { firstTs: number | null; lastTs: number | null }, ts: number): void {
  if (bounds.firstTs === null || ts < bounds.firstTs) bounds.firstTs = ts;
  if (bounds.lastTs === null || ts > bounds.lastTs) bounds.lastTs = ts;
}

/**
 * Counts valid rows in a statistics response (an array of `width` strings: a digit-only time at
 * index 0, then numbers) and computes min/max time bounds. Returns null when `data` is not an array.
 */
export function parseStat(
  json: unknown,
  width: number
): { rows: number; invalidRows: number; firstTs: number | null; lastTs: number | null } | null {
  const env = asPlainObject(json);
  if (!env || !Array.isArray(env.data)) return null;

  let rows = 0;
  let invalidRows = 0;
  const bounds: { firstTs: number | null; lastTs: number | null } = { firstTs: null, lastTs: null };

  for (const item of env.data) {
    if (Array.isArray(item) && item.length === width && isDigitString(item[0]) && item.slice(1).every(isNumberString)) {
      rows++;
      updateBounds(bounds, Number(item[0]));
    } else {
      invalidRows++;
    }
  }
  return { rows, invalidRows, ...bounds };
}

/**
 * Counts valid fills across `data[*].details`, total `listed` fills, invalid entries, and min/max
 * time bounds. A group must be of the requested coin (`instFamily` is `<coin>-USDT` and an
 * `instId`, when present, starts with it), and a fill
 * needs a digit-only `ts`, a numeric `sz` and a numeric `bkPx`. Returns null when `data` is not an
 * array.
 */
export function parseLiquidations(
  json: unknown,
  coin: string
): { rows: number; invalidRows: number; listed: number; firstTs: number | null; lastTs: number | null } | null {
  const env = asPlainObject(json);
  if (!env || !Array.isArray(env.data)) return null;

  let rows = 0;
  let invalidRows = 0;
  let listed = 0;
  const bounds: { firstTs: number | null; lastTs: number | null } = { firstTs: null, lastTs: null };

  for (const item of env.data) {
    const entry = asPlainObject(item);
    const family = `${coin}-USDT`;
    const instrumentFits = entry?.instId === undefined || (typeof entry.instId === 'string' && entry.instId.startsWith(`${family}-`));
    if (!entry || !Array.isArray(entry.details) || entry.instFamily !== family || !instrumentFits) {
      invalidRows++;
      continue;
    }
    for (const rawFill of entry.details) {
      listed++;
      const fill = asPlainObject(rawFill);
      if (fill && isDigitString(fill.ts) && isNumberString(fill.sz) && isNumberString(fill.bkPx)) {
        rows++;
        updateBounds(bounds, Number(fill.ts));
      } else {
        invalidRows++;
      }
    }
  }
  return { rows, invalidRows, listed, ...bounds };
}

// ---------------------------------------------------------------------------
// File Output
// ---------------------------------------------------------------------------

/** Returns the relative UTC snapshot path under the output root. */
export function snapshotRelPath(ts: number): string {
  return snapshotRelPathIn('okx-snapshots', ts);
}

/**
 * Writes the gzipped manifest and call records to a new snapshot file and returns its path.
 * An existing snapshot is never replaced (see recorder-files.ts).
 */
export function writeSnapshot(outDir: string, manifest: OkxManifest, records: CallRecord[]): string {
  const finalPath = join(outDir, snapshotRelPath(manifest.ts));
  publishGzipLines(finalPath, [JSON.stringify(manifest), ...records.map((r) => JSON.stringify(r))]);
  return finalPath;
}

// ---------------------------------------------------------------------------
// Snapshot Collection
// ---------------------------------------------------------------------------

interface Judged {
  status: CallStatus; rows: number; invalidRows: number; listed: number; firstTs: number | null; lastTs: number | null;
}

const NO_ROWS = { rows: 0, invalidRows: 0, firstTs: null, lastTs: null } as const;

function judgeStat(width: number): (json: unknown, receivedAt: number) => Judged {
  return (json, receivedAt) => {
    const problem = envelopeProblem(json);
    if (problem) return { status: problem, listed: 0, ...NO_ROWS };
    const parsed = parseStat(json, width);
    if (!parsed) return { status: 'invalid_shape', listed: 0, ...NO_ROWS };
    const status = ((): CallStatus => {
      if (parsed.rows === 0) return 'empty';
      if (parsed.invalidRows > 0) return 'invalid_rows';
      if (parsed.lastTs === null || parsed.lastTs < receivedAt - STAT_MAX_AGE_MS) return 'stale';
      if (parsed.lastTs > receivedAt + STAT_MAX_LEAD_MS) return 'future';
      return 'ok';
    })();
    return { status, listed: 0, ...parsed };
  };
}

function judgeLiquidations(coin: string): (json: unknown) => Judged {
  return (json) => {
    const problem = envelopeProblem(json);
    if (problem) return { status: problem, listed: 0, ...NO_ROWS };
    const parsed = parseLiquidations(json, coin);
    if (!parsed) return { status: 'invalid_shape', listed: 0, ...NO_ROWS };
    return { status: parsed.invalidRows > 0 ? 'invalid_rows' : 'ok', ...parsed };
  };
}

/**
 * Runs the three statistics calls and paged liquidation calls sequentially for each coin,
 * returning the manifest and one record per response body that arrived.
 */
export async function collectSnapshot(
  client: JsonClient,
  opts: { coins: readonly string[]; now: () => number; rev?: string | null }
): Promise<{ manifest: OkxManifest; records: CallRecord[] }> {
  const ts = opts.now();
  const calls: CallSummary[] = [];
  const errors: CallError[] = [];
  const records: CallRecord[] = [];

  const runCall = async (
    call: 'stat' | 'liquidations',
    series: StatSeries | null,
    coin: string,
    page: number | null,
    url: string,
    judge: (json: unknown, receivedAt: number) => Judged
  ): Promise<{ summary: CallSummary; listed: number }> => {
    const requestedAt = opts.now();
    if (requestedAt - ts > MAX_RUN_MS) {
      const summary: CallSummary = { call, series, coin, page, ok: false, status: 'deadline', ...NO_ROWS, requestedAt, receivedAt: requestedAt };
      errors.push({ call: url, status: 'deadline' });
      calls.push(summary);
      return { summary, listed: 0 };
    }

    const response = await client.requestJson(url);
    const receivedAt = opts.now();

    if (response.error) {
      const summary: CallSummary = { call, series, coin, page, ok: false, status: response.error.status, ...NO_ROWS, requestedAt, receivedAt };
      errors.push({ call: url, status: response.error.status });
      calls.push(summary);
      return { summary, listed: 0 };
    }

    const { status, listed, ...counts } = judge(response.data, receivedAt);
    records.push({ call, series, coin, page, requestedAt, receivedAt, rows: counts.rows, response: response.data });
    const summary: CallSummary = { call, series, coin, page, ok: status === 'ok', status, ...counts, requestedAt, receivedAt };
    calls.push(summary);
    if (status !== 'ok') errors.push({ call: url, status });
    return { summary, listed };
  };

  for (const coin of opts.coins) {
    for (const series of STAT_SERIES) {
      await runCall('stat', series, coin, null, statUrl(series, coin), judgeStat(STAT_WIDTH[series]));
    }

    let after: number | null = null;
    let prevFirstTs: number | null = null;
    for (let page = 1; ; page++) {
      const url = liquidationUrl(coin, after);
      const { summary, listed } = await runCall('liquidations', null, coin, page, url, judgeLiquidations(coin));
      if (summary.status !== 'ok') break;

      const stop = (status: 'stuck' | 'truncated'): void => {
        summary.ok = false;
        summary.status = status;
        errors.push({ call: url, status });
      };
      // Every fill of a page must be older than the cursor it was asked with.
      if (after !== null && summary.lastTs !== null && summary.lastTs >= after) {
        stop('stuck');
        break;
      }
      // A full page whose oldest fill is still inside the lookback means older fills may remain.
      const firstTs = summary.firstTs;
      if (listed < LIQ_PAGE_LIMIT || firstTs === null || firstTs <= ts - LIQ_LOOKBACK_MS) break;

      if (prevFirstTs !== null && firstTs >= prevFirstTs) {
        stop('stuck');
        break;
      }
      if (page === LIQ_MAX_PAGES) {
        stop('truncated');
        break;
      }
      prevFirstTs = firstTs;
      // One millisecond later than the oldest fill, so fills sharing its millisecond come again.
      after = firstTs + 1;
    }
  }

  return {
    manifest: { manifest: true, schema: SCHEMA_VERSION, source: 'okx', ts, rev: opts.rev ?? null, coins: [...opts.coins], calls, errors, durationMs: opts.now() - ts },
    records,
  };
}

// ---------------------------------------------------------------------------
// CLI Arguments Parsing and Entrypoint
// ---------------------------------------------------------------------------

function parseCoinList(raw: string, flag: string): string[] {
  const tokens = raw.split(',').map((t) => t.trim());
  for (const token of tokens) {
    if (!/^[A-Z0-9]{2,10}$/.test(token)) throw new Error(`Invalid coin token "${token}" for "${flag}"`);
  }
  if (new Set(tokens).size !== tokens.length) throw new Error(`Repeated coin in "${flag}"`);
  if (tokens.length > MAX_LIST) throw new Error(`More than ${MAX_LIST} coins in "${flag}"`);
  return tokens;
}

/** Parses CLI arguments for the OKX snapshot recorder. */
export function parseArgs(argv: string[]): RecorderCliArgs {
  const flags = new Map<string, string>();
  let dryRun = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) throw new Error(`Unexpected argument "${arg}"`);
    const key = arg.slice(2);
    if (key === 'dry-run') {
      dryRun = true;
      continue;
    }
    if (key !== 'out' && key !== 'coins') throw new Error(`Unknown flag "${arg}"`);
    if (flags.has(key)) throw new Error(`Flag "${arg}" given twice`);
    const value = argv[i + 1];
    if (value === undefined || value.startsWith('--')) throw new Error(`Missing value for "${arg}"`);
    flags.set(key, value);
    i++;
  }

  const outValue = flags.get('out') ?? null;
  if (outValue === '') throw new Error('Missing value for "--out"');
  if (outValue === null && !dryRun) throw new Error('--out is required unless --dry-run is set');

  return {
    out: outValue,
    coins: flags.has('coins') ? parseCoinList(flags.get('coins')!, '--coins') : [...DEFAULT_COINS],
    dryRun,
  };
}

/** 0 when every call is ok, 2 when some are, 1 when none is. */
export function exitCodeFor(manifest: OkxManifest): number {
  const ok = manifest.calls.filter((c) => c.ok).length;
  if (ok === manifest.calls.length && ok > 0) return 0;
  return ok === 0 ? 1 : 2;
}

/** Runs one OKX snapshot collection and writes or prints the result. */
export async function main(
  argv: string[] = process.argv.slice(2),
  client: JsonClient = new VenueHttpClient(fetch, MIN_GAP_MS)
): Promise<number> {
  const args = parseArgs(argv);
  const { manifest, records } = await collectSnapshot(client, { coins: args.coins, now: Date.now, rev: process.env.RECORDER_REV?.trim() || null });
  const code = exitCodeFor(manifest);

  if (args.dryRun) {
    console.log(JSON.stringify(manifest));
    return code;
  }
  if (!args.out) throw new Error('--out is required');

  // A failed run is written too: the manifest is the evidence of what failed and when.
  const written = writeSnapshot(args.out, manifest, records);
  const okCount = manifest.calls.filter((c) => c.ok).length;
  console.error(`okx-recorder: snapshot written to ${written} (${okCount} of ${manifest.calls.length} calls ok)`);
  return code;
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((error) => {
      console.error(error instanceof Error ? error.message : String(error));
      process.exit(1);
    });
}
