/**
 * KEYLESS HOURLY PREDICTION-MARKET SNAPSHOT RECORDER.
 *
 * PURPOSE.
 * Keyless hourly snapshot of public prediction-market odds on Fed rate decisions, US CPI, and BTC
 * price levels from Polymarket and Kalshi. History for these markets cannot be rebuilt reliably,
 * so each hour not recorded is lost. It records only. No rule is judged on its data. Read-only
 * and keyless: no API key, no signing, no account.
 *
 * THE CALLS.
 * - GET https://gamma-api.polymarket.com/events?tag_slug=<tag>[&exclude_tag_id=<id>]&closed=false&order=id&ascending=true&limit=100&offset=<offset>
 * - GET https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker=<series>&status=open&limit=1000[&cursor=<cursor>]
 *
 * SCOPE.
 * Polymarket queries (`POLYMARKET_QUERIES`) select open events tagged `fed-rates`, `cpi`, and
 * `bitcoin` (excluding tag `102127`, `up-or-down`, which holds short direction markets rather than
 * price levels). Kalshi series (`KALSHI_SERIES`) select Fed rate decisions (`KXFEDDECISION`,
 * `KXFED`, `KXRATECUTCOUNT`), US CPI (`KXCPI`, `KXCPIYOY`, `KXCPICORE`, `KXCPICOREYOY`), and BTC
 * price levels (`KXBTC`, `KXBTCD`, `KXBTCY`, `KXBTCMAXY`, `KXBTCMINY`, `KXBTCMAXMON`,
 * `KXBTCMINMON`). New Kalshi series are NOT picked up automatically until `KALSHI_SERIES` changes.
 * `status=open` leaves out markets that Kalshi has paused, so a paused market is absent from the
 * snapshots of that time.
 *
 * TIME SEMANTICS.
 * `ts` is OUR clock at the start of the run. `requestedAt` and `receivedAt` are OUR clock around
 * each call, and `receivedAt` is taken after retries and after the body was parsed. A later test
 * may treat a row as known only at its call's `receivedAt`, never at `ts` and never at the time in
 * the file name: calls run one after another and a retried or paginated query can end minutes after
 * `ts`. A step of the host clock during a call is not detected.
 *
 * RAW RULE.
 * Every JSON body of a successful HTTP response is stored whole in `response`, also when it fails
 * a check below (invalid shape, invalid rows, empty, repeated cursor, or truncated). It is the
 * parsed value written out again, so numbers beyond double precision are rounded. The counts in the
 * manifest are derived and drop nothing. A call that failed at the HTTP level (status 400 or more,
 * timeout, network error) or returned non-JSON has no record: the shared client does not keep those
 * bodies, nor the bodies of attempts it retried.
 *
 * COMPLETENESS.
 * A call is ok only when its status is `'ok'`. Other statuses: an HTTP status or `'timeout'` or
 * `'network_error'` from the client, `'invalid_shape'` (unexpected top-level structure, query
 * stops), `'invalid_rows'` (at least one event or market failed its check), `'empty'` (first
 * Polymarket page returned no events, or all pages of a Kalshi series held no markets),
 * `'repeated_cursor'` (Kalshi returned a cursor already used by that series), `'page_gap'` (a
 * Polymarket page shares no event with the pages before it, so events between them may be missing),
 * `'repeated_page'` (more already seen events than the overlap, and nothing new), `'truncated'` (a
 * query reached `PM_MAX_PAGES` or `KALSHI_MAX_PAGES` with more pages remaining), and `'deadline'`
 * (the run passed `MAX_RUN_MS` and the call was not made). A file is written for every run, a
 * failed one included, so a missing file means the job did not run or could not write it.
 * Exit code: 0 when every call is ok, 2 when some are, 1 when none is. `rev` in the manifest is
 * the code revision passed by the runner (`RECORDER_REV`), or null.
 *
 * OUTPUT LAYOUT.
 * <out>/prediction-snapshots/<YYYY-MM-DD>/<YYYY-MM-DD>T<HH>-<MM>-<SS>Z.jsonl.gz (UTC).
 * Line 1 is the manifest JSON, followed by one JSON line per CallRecord in call order, gzipped.
 * A file is published with a hard link, so an existing snapshot is never replaced. A leftover
 * `<name>.<pid>.tmp` beside it is an interrupted run and is not a snapshot.
 *
 * Usage:
 *   npx tsx scripts/research/prediction-recorder.ts --out <DIR> [--dry-run]
 */

import { join } from 'node:path';

import { publishGzipLines, snapshotRelPathIn } from './recorder-files';
import { VenueHttpClient } from './venue-recorder';

export const POLYMARKET_BASE = 'https://gamma-api.polymarket.com';
export const KALSHI_BASE = 'https://api.elections.kalshi.com/trade-api/v2';
export const SCHEMA_VERSION = 1;
export const SNAPSHOT_FOLDER = 'prediction-snapshots';
/** Id of the Polymarket tag `up-or-down` (checked 2026-11-30): short direction markets, not price levels. */
export const POLYMARKET_UPDOWN_TAG_ID = '102127';
export const POLYMARKET_QUERIES = [
  { tag: 'fed-rates', excludeTagId: null },
  { tag: 'cpi', excludeTagId: null },
  { tag: 'bitcoin', excludeTagId: POLYMARKET_UPDOWN_TAG_ID },
] as const;
export const KALSHI_SERIES = [
  'KXFEDDECISION', 'KXFED', 'KXRATECUTCOUNT',
  'KXCPI', 'KXCPIYOY', 'KXCPICORE', 'KXCPICOREYOY',
  'KXBTC', 'KXBTCD', 'KXBTCY', 'KXBTCMAXY', 'KXBTCMINY', 'KXBTCMAXMON', 'KXBTCMINMON',
] as const;
export const PM_PAGE_LIMIT = 100;
/** Each Polymarket page starts this many events before the end of the one before it. */
export const PM_PAGE_OVERLAP = 10;
export const PM_MAX_PAGES = 30;
export const KALSHI_PAGE_LIMIT = 1000;
export const KALSHI_MAX_PAGES = 10;
/** After this long the remaining calls are skipped, so a run cannot reach the next hourly start. */
export const MAX_RUN_MS = 10 * 60 * 1000;

export type SourceName = 'polymarket' | 'kalshi';
export type CallStatus = 'ok' | number | string;

export interface CallRecord {
  source: SourceName;
  /** Polymarket tag slug or Kalshi series ticker. */
  query: string;
  /** 0 for the first page of a query. */
  page: number;
  url: string;
  requestedAt: number;
  receivedAt: number;
  rows: number;
  /** The whole response body as parsed. */
  response: unknown;
}

export interface CallSummary {
  source: SourceName;
  query: string;
  page: number;
  ok: boolean;
  status: CallStatus;
  /** Markets in the response that passed their check. */
  rows: number;
  invalidRows: number;
  requestedAt: number;
  receivedAt: number;
}

export interface SourceCounts {
  /** Distinct valid market ids over all queries of the source. */
  markets: number;
  /** Of those, how many carried each field. */
  withBestBid: number;
  withBestAsk: number;
  withLastPrice: number;
  withVolume: number;
  withResolutionTime: number;
  byQuery: Record<string, number>;
}

export interface PredictionManifest {
  manifest: true;
  schema: number;
  source: 'prediction';
  ts: number;
  rev: string | null;
  scope: { polymarketQueries: { tag: string; excludeTagId: string | null }[]; kalshiSeries: string[] };
  counts: { polymarket: SourceCounts; kalshi: SourceCounts };
  calls: CallSummary[];
  errors: { call: string; status: CallStatus }[];
  durationMs: number;
}

export interface JsonClient {
  requestJson(url: string): Promise<{ data: unknown; error: { call: string; status: number | string } | null }>;
}

export interface MarketFields {
  id: string;
  bestBid: boolean;
  bestAsk: boolean;
  lastPrice: boolean;
  volume: boolean;
  resolutionTime: boolean;
}

export interface RecorderCliArgs {
  out: string | null;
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

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0;
}

function isFiniteNumber(value: unknown): boolean {
  return typeof value === 'number' && Number.isFinite(value);
}

function isFiniteNumberString(value: unknown): boolean {
  return typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value));
}

function isValidDateString(value: unknown): boolean {
  return typeof value === 'string' && Number.isFinite(Date.parse(value));
}

// ---------------------------------------------------------------------------
// URL Builders and Pure Parsers
// ---------------------------------------------------------------------------

/** Builds the Polymarket Gamma events URL for a tag slug, optional excluded tag id, and offset. */
export function polymarketEventsUrl(tag: string, excludeTagId: string | null, offset: number): string {
  const excludeParam = excludeTagId !== null && excludeTagId !== '' ? `&exclude_tag_id=${encodeURIComponent(excludeTagId)}` : '';
  return `${POLYMARKET_BASE}/events?tag_slug=${encodeURIComponent(tag)}${excludeParam}&closed=false&order=id&ascending=true&limit=${PM_PAGE_LIMIT}&offset=${offset}`;
}

/** Builds the Kalshi open markets URL for a series ticker and optional pagination cursor. */
export function kalshiMarketsUrl(series: string, cursor: string | null): string {
  const cursorParam = cursor !== null && cursor !== '' ? `&cursor=${encodeURIComponent(cursor)}` : '';
  return `${KALSHI_BASE}/markets?series_ticker=${encodeURIComponent(series)}&status=open&limit=${KALSHI_PAGE_LIMIT}${cursorParam}`;
}

/**
 * Checks a Polymarket events array and extracts event ids and valid market field presence.
 * Returns null when `json` is not an array.
 */
export function parsePolymarketPage(
  json: unknown
): { eventIds: string[]; markets: MarketFields[]; invalidRows: number } | null {
  if (!Array.isArray(json)) return null;

  const eventIds: string[] = [];
  const markets: MarketFields[] = [];
  let invalidRows = 0;

  for (const item of json) {
    const ev = asPlainObject(item);
    if (!ev || !isNonEmptyString(ev.id) || !Array.isArray(ev.markets)) {
      invalidRows++;
      continue;
    }
    eventIds.push(ev.id);

    for (const rawMarket of ev.markets) {
      const m = asPlainObject(rawMarket);
      if (!m || !isNonEmptyString(m.id) || !isNonEmptyString(m.question)) {
        invalidRows++;
        continue;
      }
      markets.push({
        id: m.id,
        bestBid: isFiniteNumber(m.bestBid),
        bestAsk: isFiniteNumber(m.bestAsk),
        lastPrice: isFiniteNumber(m.lastTradePrice),
        volume: isFiniteNumberString(m.volume) || isFiniteNumber(m.volumeNum),
        resolutionTime: isValidDateString(m.endDate),
      });
    }
  }

  return { eventIds, markets, invalidRows };
}

/**
 * Checks a Kalshi markets envelope for a series and extracts valid market field presence and cursor.
 * Returns null when `json` is not an object with an array `markets`.
 */
export function parseKalshiPage(
  json: unknown,
  series: string
): { markets: MarketFields[]; invalidRows: number; cursor: string } | null {
  const env = asPlainObject(json);
  // The venue says the end with an empty cursor, so a body without one proves nothing.
  if (!env || !Array.isArray(env.markets) || typeof env.cursor !== 'string') return null;

  const cursor = env.cursor;
  const prefix = `${series}-`;
  const markets: MarketFields[] = [];
  let invalidRows = 0;

  for (const item of env.markets) {
    const m = asPlainObject(item);
    if (
      !m ||
      typeof m.ticker !== 'string' ||
      !m.ticker.startsWith(prefix) ||
      typeof m.event_ticker !== 'string' ||
      !m.event_ticker.startsWith(prefix) ||
      !isNonEmptyString(m.status)
    ) {
      invalidRows++;
      continue;
    }
    markets.push({
      id: m.ticker,
      bestBid: isFiniteNumberString(m.yes_bid_dollars),
      bestAsk: isFiniteNumberString(m.yes_ask_dollars),
      lastPrice: isFiniteNumberString(m.last_price_dollars),
      volume: isFiniteNumberString(m.volume_fp),
      resolutionTime: isValidDateString(m.close_time),
    });
  }

  return { markets, invalidRows, cursor };
}

// ---------------------------------------------------------------------------
// File Output
// ---------------------------------------------------------------------------

/** Returns the relative UTC snapshot path under the output root. */
export function snapshotRelPath(ts: number): string {
  return snapshotRelPathIn(SNAPSHOT_FOLDER, ts);
}

/**
 * Writes the gzipped manifest and call records to a new snapshot file and returns its path.
 * An existing snapshot is never replaced (see recorder-files.ts).
 */
export function writeSnapshot(outDir: string, manifest: PredictionManifest, records: CallRecord[]): string {
  const finalPath = join(outDir, snapshotRelPath(manifest.ts));
  publishGzipLines(finalPath, [JSON.stringify(manifest), ...records.map((r) => JSON.stringify(r))]);
  return finalPath;
}

// ---------------------------------------------------------------------------
// Snapshot Collection
// ---------------------------------------------------------------------------

function mergeMarket(target: Map<string, MarketFields>, market: MarketFields): void {
  const existing = target.get(market.id);
  if (!existing) {
    target.set(market.id, { ...market });
    return;
  }
  existing.bestBid = existing.bestBid || market.bestBid;
  existing.bestAsk = existing.bestAsk || market.bestAsk;
  existing.lastPrice = existing.lastPrice || market.lastPrice;
  existing.volume = existing.volume || market.volume;
  existing.resolutionTime = existing.resolutionTime || market.resolutionTime;
}

function buildSourceCounts(sourceMarkets: Map<string, MarketFields>, byQuery: Record<string, number>): SourceCounts {
  let withBestBid = 0;
  let withBestAsk = 0;
  let withLastPrice = 0;
  let withVolume = 0;
  let withResolutionTime = 0;

  for (const m of sourceMarkets.values()) {
    if (m.bestBid) withBestBid++;
    if (m.bestAsk) withBestAsk++;
    if (m.lastPrice) withLastPrice++;
    if (m.volume) withVolume++;
    if (m.resolutionTime) withResolutionTime++;
  }

  return {
    markets: sourceMarkets.size,
    withBestBid,
    withBestAsk,
    withLastPrice,
    withVolume,
    withResolutionTime,
    byQuery,
  };
}

interface CollectionState {
  ts: number;
  now: () => number;
  client: JsonClient;
  calls: CallSummary[];
  errors: { call: string; status: CallStatus }[];
  records: CallRecord[];
}

async function fetchPage(
  state: CollectionState,
  source: SourceName,
  query: string,
  page: number,
  url: string
): Promise<{ data: unknown; requestedAt: number; receivedAt: number } | null> {
  const requestedAt = state.now();
  if (requestedAt - state.ts > MAX_RUN_MS) {
    state.errors.push({ call: url, status: 'deadline' });
    state.calls.push({
      source,
      query,
      page,
      ok: false,
      status: 'deadline',
      rows: 0,
      invalidRows: 0,
      requestedAt,
      receivedAt: requestedAt,
    });
    return null;
  }

  const response = await state.client.requestJson(url);
  const receivedAt = state.now();

  if (response.error) {
    state.errors.push({ call: url, status: response.error.status });
    state.calls.push({
      source,
      query,
      page,
      ok: false,
      status: response.error.status,
      rows: 0,
      invalidRows: 0,
      requestedAt,
      receivedAt,
    });
    return null;
  }

  return { data: response.data, requestedAt, receivedAt };
}

function recordBodyResult(
  state: CollectionState,
  source: SourceName,
  query: string,
  page: number,
  url: string,
  requestedAt: number,
  receivedAt: number,
  status: CallStatus,
  rows: number,
  invalidRows: number,
  response: unknown
): void {
  state.records.push({ source, query, page, url, requestedAt, receivedAt, rows, response });
  state.calls.push({
    source,
    query,
    page,
    ok: status === 'ok',
    status,
    rows,
    invalidRows,
    requestedAt,
    receivedAt,
  });
  if (status !== 'ok') state.errors.push({ call: url, status });
}

async function collectPolymarketQuery(
  state: CollectionState,
  queryCfg: { tag: string; excludeTagId: string | null },
  sourceMarkets: Map<string, MarketFields>
): Promise<number> {
  const queryIds = new Set<string>();
  const seenEvents = new Set<string>();
  let offset = 0;
  let previousReturned = 0;

  for (let page = 0; page < PM_MAX_PAGES; page++) {
    const url = polymarketEventsUrl(queryCfg.tag, queryCfg.excludeTagId, offset);
    const res = await fetchPage(state, 'polymarket', queryCfg.tag, page, url);
    if (!res) break;

    const parsed = parsePolymarketPage(res.data);
    if (!parsed) {
      recordBodyResult(state, 'polymarket', queryCfg.tag, page, url, res.requestedAt, res.receivedAt, 'invalid_shape', 0, 0, res.data);
      break;
    }

    for (const m of parsed.markets) {
      queryIds.add(m.id);
      mergeMarket(sourceMarkets, m);
    }

    const returned = (res.data as unknown[]).length;
    // Pages overlap, so a later one must show an event already seen, unless the one before held only one.
    const joins = page === 0 || previousReturned <= 1 || parsed.eventIds.some((id) => seenEvents.has(id));
    previousReturned = returned;
    const fresh = parsed.eventIds.filter((id) => !seenEvents.has(id));
    for (const id of fresh) seenEvents.add(id);

    let status: CallStatus = parsed.invalidRows > 0 ? 'invalid_rows' : 'ok';
    let done = false;

    if (fresh.length === 0) {
      if (page === 0 && returned === 0) status = 'empty';
      // The last page holds the overlap at most. More known events than that means the offset was ignored.
      else if (returned > PM_PAGE_OVERLAP) status = 'repeated_page';
      else if (!joins) status = 'page_gap';
      done = true;
    } else if (page + 1 >= PM_MAX_PAGES) {
      status = 'truncated';
      done = true;
    } else if (!joins) {
      status = 'page_gap';
    }

    recordBodyResult(
      state,
      'polymarket',
      queryCfg.tag,
      page,
      url,
      res.requestedAt,
      res.receivedAt,
      status,
      parsed.markets.length,
      parsed.invalidRows,
      res.data
    );

    if (done) break;
    offset += Math.max(returned - PM_PAGE_OVERLAP, 1);
  }

  return queryIds.size;
}

async function collectKalshiSeries(
  state: CollectionState,
  series: string,
  sourceMarkets: Map<string, MarketFields>
): Promise<number> {
  const queryIds = new Set<string>();
  const usedCursors = new Set<string>();
  let cursor: string | null = null;
  let totalValidMarkets = 0;

  for (let page = 0; page < KALSHI_MAX_PAGES; page++) {
    if (cursor !== null && cursor !== '') usedCursors.add(cursor);
    const url = kalshiMarketsUrl(series, cursor);
    const res = await fetchPage(state, 'kalshi', series, page, url);
    if (!res) break;

    const parsed = parseKalshiPage(res.data, series);
    if (!parsed) {
      recordBodyResult(state, 'kalshi', series, page, url, res.requestedAt, res.receivedAt, 'invalid_shape', 0, 0, res.data);
      break;
    }

    for (const m of parsed.markets) {
      queryIds.add(m.id);
      mergeMarket(sourceMarkets, m);
    }
    totalValidMarkets += parsed.markets.length;

    let status: CallStatus = parsed.invalidRows > 0 ? 'invalid_rows' : 'ok';
    let done = false;

    if (parsed.cursor === '') {
      if (totalValidMarkets === 0 && status === 'ok') status = 'empty';
      done = true;
    } else if (usedCursors.has(parsed.cursor)) {
      status = 'repeated_cursor';
      done = true;
    } else if (page + 1 >= KALSHI_MAX_PAGES) {
      status = 'truncated';
      done = true;
    }

    recordBodyResult(
      state,
      'kalshi',
      series,
      page,
      url,
      res.requestedAt,
      res.receivedAt,
      status,
      parsed.markets.length,
      parsed.invalidRows,
      res.data
    );

    if (done) break;
    cursor = parsed.cursor;
  }

  return queryIds.size;
}

/**
 * Runs every Polymarket query and Kalshi series one after another, and returns the manifest and
 * one record per response body that arrived.
 */
export async function collectSnapshot(
  client: JsonClient,
  opts: { now: () => number; rev?: string | null }
): Promise<{ manifest: PredictionManifest; records: CallRecord[] }> {
  const ts = opts.now();
  const state: CollectionState = {
    ts,
    now: opts.now,
    client,
    calls: [],
    errors: [],
    records: [],
  };

  const pmMarkets = new Map<string, MarketFields>();
  const pmByQuery: Record<string, number> = {};
  for (const q of POLYMARKET_QUERIES) {
    pmByQuery[q.tag] = await collectPolymarketQuery(state, q, pmMarkets);
  }

  const kalshiMarkets = new Map<string, MarketFields>();
  const kalshiByQuery: Record<string, number> = {};
  for (const series of KALSHI_SERIES) {
    kalshiByQuery[series] = await collectKalshiSeries(state, series, kalshiMarkets);
  }

  return {
    manifest: {
      manifest: true,
      schema: SCHEMA_VERSION,
      source: 'prediction',
      ts,
      rev: opts.rev ?? null,
      scope: {
        polymarketQueries: POLYMARKET_QUERIES.map((q) => ({ tag: q.tag, excludeTagId: q.excludeTagId })),
        kalshiSeries: [...KALSHI_SERIES],
      },
      counts: {
        polymarket: buildSourceCounts(pmMarkets, pmByQuery),
        kalshi: buildSourceCounts(kalshiMarkets, kalshiByQuery),
      },
      calls: state.calls,
      errors: state.errors,
      durationMs: opts.now() - ts,
    },
    records: state.records,
  };
}

// ---------------------------------------------------------------------------
// CLI Arguments Parsing and Entrypoint
// ---------------------------------------------------------------------------

/** Parses CLI arguments for the prediction snapshot recorder. */
export function parseArgs(argv: string[]): RecorderCliArgs {
  let out: string | null = null;
  let dryRun = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) throw new Error(`Unexpected argument "${arg}"`);
    const key = arg.slice(2);
    if (key === 'dry-run') {
      dryRun = true;
      continue;
    }
    if (key !== 'out') throw new Error(`Unknown flag "${arg}"`);
    if (out !== null) throw new Error(`Flag "${arg}" given twice`);
    const value = argv[i + 1];
    if (value === undefined || value.startsWith('--')) throw new Error(`Missing value for "${arg}"`);
    if (value === '') throw new Error('Missing value for "--out"');
    out = value;
    i++;
  }

  if (out === null && !dryRun) throw new Error('--out is required unless --dry-run is set');

  return { out, dryRun };
}

/** 0 when every call is ok, 2 when some are, 1 when none is. */
export function exitCodeFor(manifest: PredictionManifest): number {
  const ok = manifest.calls.filter((c) => c.ok).length;
  if (ok === manifest.calls.length && ok > 0) return 0;
  return ok === 0 ? 1 : 2;
}

/** Runs one prediction snapshot collection and writes or prints the result. */
export async function main(
  argv: string[] = process.argv.slice(2),
  client: JsonClient = new VenueHttpClient()
): Promise<number> {
  const args = parseArgs(argv);
  const { manifest, records } = await collectSnapshot(client, {
    now: Date.now,
    rev: process.env.RECORDER_REV?.trim() || null,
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
  console.error(
    `prediction-recorder: snapshot written to ${written} (${okCount} of ${manifest.calls.length} calls ok, polymarket ${manifest.counts.polymarket.markets} markets, kalshi ${manifest.counts.kalshi.markets} markets)`
  );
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
