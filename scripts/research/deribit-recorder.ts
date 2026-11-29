/**
 * KEYLESS HOURLY DERIBIT SNAPSHOT RECORDER.
 *
 * PURPOSE.
 * Keyless hourly snapshot of Deribit option and future book summaries and the last two hours of
 * the one-minute volatility index. It records only. No rule is judged on its data until a lock
 * names it. Read-only and keyless: no API key, no signing, no account.
 *
 * THE CALLS.
 * - GET https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=<C>&kind=option
 * - GET https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=<C>&kind=future
 * - GET https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=<C>&start_timestamp=<startMs>&end_timestamp=<endMs>&resolution=60
 *
 * TIME SEMANTICS.
 * ts is OUR clock at the start of the run. requestedAt and receivedAt are OUR clock around each
 * call, and receivedAt is taken after retries and after the body was parsed. usIn and usOut inside
 * each stored response are Deribit's server clock in microseconds. A later test may treat a row as
 * known only at its call's receivedAt, never at ts and never at the time in the file name: calls
 * run one after another and a retried call can end minutes after ts. A step of the host clock
 * during a call is not detected.
 *
 * RAW RULE.
 * Every response body that arrived is stored whole and unchanged in `response`, also when it fails
 * a check (an error envelope, a testnet answer, an empty or truncated result). The counts in the
 * manifest are derived and drop nothing. Only a call that returned no body has no record.
 *
 * COMPLETENESS.
 * A call is ok only when its status is 'ok'. Other statuses: an HTTP status, 'timeout' or
 * 'network_error' from the client, 'invalid_shape', 'rpc_error:<code>', 'testnet', 'empty' (no
 * valid row), 'truncated' (the volatility index answered with a continuation cursor, so the window
 * is incomplete) and 'deadline' (the run passed MAX_RUN_MS and the call was not made). A file is
 * written for every run, a failed one included, so a missing file means the job did not run.
 * Exit code: 0 when every call is ok, 2 when some are, 1 when none is.
 *
 * UNITS AS STORED, UNCHANGED.
 * mark_iv and the volatility index are percent per year. open_interest units differ by
 * instrument and are NOT verified here.
 *
 * OUTPUT LAYOUT.
 * <out>/deribit-snapshots/<YYYY-MM-DD>/<YYYY-MM-DD>T<HH>-<MM>-<SS>Z.jsonl.gz (UTC).
 * Line 1 is the manifest JSON, followed by one JSON line per CallRecord in call order, gzipped.
 * A file is published with a hard link, so an existing snapshot is never replaced. A leftover
 * `<name>.<pid>.tmp` beside it is an interrupted run and is not a snapshot.
 *
 * Usage:
 *   npx tsx scripts/research/deribit-recorder.ts --out <DIR> [--currencies BTC,ETH,USDC] [--dvol BTC,ETH] [--dry-run]
 */

import { closeSync, fsyncSync, linkSync, mkdirSync, openSync, unlinkSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { gzipSync } from 'node:zlib';

import { VenueHttpClient } from './venue-recorder';

export const DERIBIT_BASE = 'https://www.deribit.com/api/v2/public';
export const SCHEMA_VERSION = 1;
export const DEFAULT_CURRENCIES: readonly string[] = ['BTC', 'ETH', 'USDC'];
export const DEFAULT_DVOL: readonly string[] = ['BTC', 'ETH'];
export const KINDS = ['option', 'future'] as const;
export type Kind = (typeof KINDS)[number];
export const DVOL_LOOKBACK_MS = 2 * 60 * 60 * 1000;
export const DVOL_RESOLUTION = '60';
/** After this long the remaining calls are skipped, so a run cannot reach the next hourly start. */
export const MAX_RUN_MS = 20 * 60 * 1000;
/** Longest currency list a flag accepts. */
export const MAX_LIST = 8;

export interface CallRecord {
  call: 'book_summary' | 'dvol';
  currency: string;
  kind: Kind | null;
  requestedAt: number;
  receivedAt: number;
  rows: number;
  /** The whole response body exactly as received. */
  response: unknown;
}

export type CallStatus = 'ok' | number | string;

export interface CallSummary {
  call: 'book_summary' | 'dvol';
  currency: string;
  kind: Kind | null;
  ok: boolean;
  status: CallStatus;
  rows: number;
  invalidRows: number;
  withMarkIv: number | null;
  byBase: Record<string, number> | null;
  requestedAt: number;
  receivedAt: number;
}

export interface CallError {
  call: string;
  status: CallStatus;
}

export interface DeribitManifest {
  manifest: true;
  schema: number;
  source: 'deribit';
  ts: number;
  calls: CallSummary[];
  errors: CallError[];
  durationMs: number;
}

export interface JsonClient {
  requestJson(url: string): Promise<{ data: unknown; error: { call: string; status: number | string } | null }>;
}

export interface RecorderCliArgs {
  out: string | null;
  currencies: string[];
  dvol: string[];
  dryRun: boolean;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function asPlainObject(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function finiteOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function asBookRow(value: unknown): Record<string, unknown> | null {
  const obj = asPlainObject(value);
  return obj && typeof obj.instrument_name === 'string' && obj.instrument_name.length > 0 ? obj : null;
}

function isValidDvolRow(value: unknown): value is number[] {
  return Array.isArray(value) && value.length === 5 && value.every((n) => typeof n === 'number' && Number.isFinite(n));
}

// ---------------------------------------------------------------------------
// URL Builders and Pure Parsers
// ---------------------------------------------------------------------------

/** Builds the Deribit public book summary URL for a currency and instrument kind. */
export function bookSummaryUrl(currency: string, kind: Kind): string {
  return `${DERIBIT_BASE}/get_book_summary_by_currency?currency=${currency}&kind=${kind}`;
}

/** Builds the Deribit public volatility index history URL. */
export function dvolUrl(currency: string, startMs: number, endMs: number): string {
  return `${DERIBIT_BASE}/get_volatility_index_data?currency=${currency}&start_timestamp=${startMs}&end_timestamp=${endMs}&resolution=${DVOL_RESOLUTION}`;
}

/**
 * Counts the valid rows of a book summary envelope. A row is valid when it is an object with a
 * non-empty `instrument_name`. Returns null when `result` is not an array. `result` is the array
 * as received, nothing removed.
 */
export function parseBookSummary(json: unknown): { result: unknown[]; rows: number; invalidRows: number } | null {
  const env = asPlainObject(json);
  if (!env || !Array.isArray(env.result)) return null;

  let rows = 0;
  let invalidRows = 0;
  for (const item of env.result) {
    if (asBookRow(item)) rows++;
    else invalidRows++;
  }

  return { result: env.result, rows, invalidRows };
}

/** Summarises valid book rows by base_currency and positive finite mark_iv count. */
export function summarizeBook(result: unknown[]): { withMarkIv: number; byBase: Record<string, number> } {
  let withMarkIv = 0;
  const byBase: Record<string, number> = {};

  for (const item of result) {
    const row = asBookRow(item);
    if (!row) continue;
    const base = typeof row.base_currency === 'string' && row.base_currency.length > 0 ? row.base_currency : 'unknown';
    byBase[base] = (byBase[base] ?? 0) + 1;
    if (typeof row.mark_iv === 'number' && Number.isFinite(row.mark_iv) && row.mark_iv > 0) withMarkIv++;
  }

  return { withMarkIv, byBase };
}

/**
 * Counts the valid rows of a volatility index envelope (a row is an array of exactly 5 finite
 * numbers) and reads the continuation cursor. Returns null when `result.data` is not an array.
 * It filters nothing: the stored response keeps every row.
 */
export function parseDvol(json: unknown): { rows: number; invalidRows: number; continuation: number | null } | null {
  const env = asPlainObject(json);
  if (!env) return null;
  const res = asPlainObject(env.result);
  if (!res || !Array.isArray(res.data)) return null;

  let rows = 0;
  let invalidRows = 0;
  for (const row of res.data) {
    if (isValidDvolRow(row)) rows++;
    else invalidRows++;
  }

  return { rows, invalidRows, continuation: finiteOrNull(res.continuation) };
}

/**
 * The envelope-level reasons a response is not usable, checked before its rows: an error envelope
 * (also when it came with HTTP 200) and an answer from the test network. Returns null when neither
 * applies.
 */
export function envelopeProblem(json: unknown): string | null {
  const env = asPlainObject(json);
  if (!env) return 'invalid_shape';
  const error = asPlainObject(env.error);
  if (error) return `rpc_error:${finiteOrNull(error.code) ?? 'unknown'}`;
  if (env.testnet === true) return 'testnet';
  return null;
}

// ---------------------------------------------------------------------------
// File Output
// ---------------------------------------------------------------------------

/** Returns the relative UTC snapshot path under the output root. */
export function snapshotRelPath(ts: number): string {
  const iso = new Date(ts).toISOString();
  const date = iso.slice(0, 10);
  const time = iso.slice(11, 19).replace(/:/g, '-');
  return `deribit-snapshots/${date}/${date}T${time}Z.jsonl.gz`;
}

/**
 * Writes the gzipped manifest and call records to a new snapshot file and returns its path.
 * The bytes go to a private temp file that is synced, then a hard link publishes it: a link fails
 * when the name exists, so an existing snapshot is never replaced, also when two writers race.
 */
export function writeSnapshot(outDir: string, manifest: DeribitManifest, records: CallRecord[]): string {
  const finalPath = join(outDir, snapshotRelPath(manifest.ts));
  mkdirSync(dirname(finalPath), { recursive: true, mode: 0o700 });

  const lines = [JSON.stringify(manifest), ...records.map((r) => JSON.stringify(r))];
  const compressed = gzipSync(lines.join('\n') + '\n');
  const tmpPath = `${finalPath}.${process.pid}.tmp`;

  const fd = openSync(tmpPath, 'wx', 0o600);
  try {
    try {
      writeFileSync(fd, compressed);
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    linkSync(tmpPath, finalPath);
  } catch (error: unknown) {
    unlinkSync(tmpPath);
    if ((error as NodeJS.ErrnoException).code === 'EEXIST') throw new Error('snapshot exists: ' + finalPath);
    throw error;
  }
  unlinkSync(tmpPath);
  return finalPath;
}

// ---------------------------------------------------------------------------
// Snapshot Collection
// ---------------------------------------------------------------------------

interface Judged {
  status: CallStatus;
  rows: number;
  invalidRows: number;
  withMarkIv: number | null;
  byBase: Record<string, number> | null;
}

const NO_ROWS = { rows: 0, invalidRows: 0, withMarkIv: null, byBase: null } as const;

function judgeBook(json: unknown): Judged {
  const problem = envelopeProblem(json);
  if (problem) return { status: problem, ...NO_ROWS };
  const parsed = parseBookSummary(json);
  if (!parsed) return { status: 'invalid_shape', ...NO_ROWS };
  const counts = { rows: parsed.rows, invalidRows: parsed.invalidRows, ...summarizeBook(parsed.result) };
  return { status: parsed.rows === 0 ? 'empty' : 'ok', ...counts };
}

function judgeDvol(json: unknown): Judged {
  const problem = envelopeProblem(json);
  if (problem) return { status: problem, ...NO_ROWS };
  const parsed = parseDvol(json);
  if (!parsed) return { status: 'invalid_shape', ...NO_ROWS };
  const counts = { rows: parsed.rows, invalidRows: parsed.invalidRows, withMarkIv: null, byBase: null };
  if (parsed.rows === 0) return { status: 'empty', ...counts };
  return { status: parsed.continuation !== null ? 'truncated' : 'ok', ...counts };
}

/**
 * Runs every book summary and volatility index call, one after another, and returns the manifest
 * and one record per response body that arrived.
 */
export async function collectSnapshot(
  client: JsonClient,
  opts: { currencies: readonly string[]; dvol: readonly string[]; now: () => number }
): Promise<{ manifest: DeribitManifest; records: CallRecord[] }> {
  const ts = opts.now();
  const calls: CallSummary[] = [];
  const errors: CallError[] = [];
  const records: CallRecord[] = [];

  const runCall = async (
    call: 'book_summary' | 'dvol',
    currency: string,
    kind: Kind | null,
    url: string,
    judge: (json: unknown) => Judged
  ): Promise<void> => {
    const requestedAt = opts.now();
    if (requestedAt - ts > MAX_RUN_MS) {
      errors.push({ call: url, status: 'deadline' });
      calls.push({ call, currency, kind, ok: false, status: 'deadline', ...NO_ROWS, requestedAt, receivedAt: requestedAt });
      return;
    }

    const response = await client.requestJson(url);
    const receivedAt = opts.now();

    if (response.error) {
      errors.push({ call: url, status: response.error.status });
      calls.push({ call, currency, kind, ok: false, status: response.error.status, ...NO_ROWS, requestedAt, receivedAt });
      return;
    }

    const { status, ...counts } = judge(response.data);
    records.push({ call, currency, kind, requestedAt, receivedAt, rows: counts.rows, response: response.data });
    calls.push({ call, currency, kind, ok: status === 'ok', status, ...counts, requestedAt, receivedAt });
    if (status !== 'ok') errors.push({ call: url, status });
  };

  for (const currency of opts.currencies) {
    for (const kind of KINDS) {
      await runCall('book_summary', currency, kind, bookSummaryUrl(currency, kind), judgeBook);
    }
  }

  for (const currency of opts.dvol) {
    await runCall('dvol', currency, null, dvolUrl(currency, ts - DVOL_LOOKBACK_MS, ts), judgeDvol);
  }

  return {
    manifest: { manifest: true, schema: SCHEMA_VERSION, source: 'deribit', ts, calls, errors, durationMs: opts.now() - ts },
    records,
  };
}

// ---------------------------------------------------------------------------
// CLI Arguments Parsing and Entrypoint
// ---------------------------------------------------------------------------

function parseCurrencyList(raw: string, flag: string): string[] {
  const tokens = raw.split(',').map((t) => t.trim());
  for (const token of tokens) {
    if (!/^[A-Z0-9]{2,10}$/.test(token)) throw new Error(`Invalid currency token "${token}" for "${flag}"`);
  }
  if (new Set(tokens).size !== tokens.length) throw new Error(`Repeated currency in "${flag}"`);
  if (tokens.length > MAX_LIST) throw new Error(`More than ${MAX_LIST} currencies in "${flag}"`);
  return tokens;
}

/** Parses CLI arguments for the Deribit snapshot recorder. */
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
    if (key !== 'out' && key !== 'currencies' && key !== 'dvol') throw new Error(`Unknown flag "${arg}"`);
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
    currencies: flags.has('currencies') ? parseCurrencyList(flags.get('currencies')!, '--currencies') : [...DEFAULT_CURRENCIES],
    dvol: flags.has('dvol') ? parseCurrencyList(flags.get('dvol')!, '--dvol') : [...DEFAULT_DVOL],
    dryRun,
  };
}

/** 0 when every call is ok, 2 when some are, 1 when none is. */
export function exitCodeFor(manifest: DeribitManifest): number {
  const ok = manifest.calls.filter((c) => c.ok).length;
  if (ok === manifest.calls.length && ok > 0) return 0;
  return ok === 0 ? 1 : 2;
}

/** Runs one Deribit snapshot collection and writes or prints the result. */
export async function main(
  argv: string[] = process.argv.slice(2),
  client: JsonClient = new VenueHttpClient()
): Promise<number> {
  const args = parseArgs(argv);
  const { manifest, records } = await collectSnapshot(client, {
    currencies: args.currencies,
    dvol: args.dvol,
    now: Date.now,
  });
  const code = exitCodeFor(manifest);

  if (args.dryRun) {
    console.log(JSON.stringify(manifest));
    return code;
  }
  if (!args.out) throw new Error('--out is required');

  // A failed run is written too: the manifest is the evidence of what failed and when.
  const written = writeSnapshot(args.out, manifest, records);
  const okCount = manifest.calls.filter((c) => c.ok).length;
  console.error(`deribit-recorder: snapshot written to ${written} (${okCount} of ${manifest.calls.length} calls ok)`);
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
