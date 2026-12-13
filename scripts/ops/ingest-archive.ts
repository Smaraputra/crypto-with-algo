/**
 * Ingests Binance public data archive history into production Mongo.
 *
 * Why this exists: the REST endpoints in `src/lib/binance-futures.ts` serve
 * `futures/data/*` for roughly the last 30 days (`RECENT_FUTURES_LIMIT` in
 * `src/lib/snapshot-backfill.ts`, whose own header says so), so stored
 * `longShortRatio` and `openInterest` cover 11.0% of 1h bars and 6.9% of 4h
 * and 1d bars, none of it before 2026-03-03. The Phase 3 factor study
 * therefore judged those inputs on about four months under the lockbox, and
 * open interest never reached the scorer at all. The archive carries the same
 * series on a 5m grid back to 2021.
 *
 * It also brings in the perpetual price series. `Candle` holds SPOT bars
 * (`src/lib/candle-ingestion.ts` fetches through `src/lib/binance.ts`, base
 * `https://api.binance.com/api/v3`) while every backtest charges USDT-M
 * perpetual fees, slippage and funding. Perp bars land in `PerpCandle`
 * alongside, so the mismatch can be measured instead of assumed.
 *
 * Datasets, and what each one writes:
 *
 *   metrics       FuturesMetric, one document per 5m slot
 *   bookDepth     the depth fields of the same FuturesMetric documents
 *   klines        PerpCandle, series 'klines'
 *   premiumIndex  PerpCandle, series 'premiumIndex'
 *   markPrice     PerpCandle, series 'markPrice'
 *   spotKlines    Candle (spot), insert-only, never overwrites live rows
 *   fundingRate   HistoricalSnapshot.data.fundingRate (default), and/or
 *                 FundingSettlement, one document per settlement, with
 *                 --funding-target settlements|both
 *   snapshots     HistoricalSnapshot.data.longShortRatio and .openInterest,
 *                 read back out of FuturesMetric, so it can run on its own
 *                 after a metrics pass
 *
 * `bookTicker` serves UM futures files only from 2023-05-16 to 2024-03-30
 * (bucket listed 2026-10-07; the 404s of 2026-09-20 were probes outside that
 * window, and no file exists from 2024-04 on). It is not supported here.
 * Order-book work over other dates goes through `bookDepth`.
 * `aggTrades` is not supported here, at about 408 MB per
 * symbol-month: it is streamed and folded into 5-minute taker flow buckets by
 * `scripts/ops/ingest-agg-flow.ts` instead.
 *
 * Every write is an idempotent upsert on the collection's unique key, and every
 * download is cached on disk, so a re-run costs nothing and resumes cleanly.
 *
 * Usage (from the Docker seeder stage on the VPS, like backfill-history.ts):
 *   docker run --rm --network crypto_crypto-internal --env-file .env \
 *     crypto-ops:history npx tsx scripts/ops/ingest-archive.ts [flags]
 *
 *   npx tsx scripts/ops/ingest-archive.ts --datasets spotKlines --intervals 1h,4h,1d --from 2017-08-01 --to 2026-09-30
 *
 * Flags:
 *   --datasets metrics,snapshots                comma list (default shown)
 *   --symbols BTCUSDT,ETHUSDT                   default SIGNAL_SYMBOLS
 *   --intervals 5m,15m,1h,4h,1d                 for the kline-shaped datasets
 *   --snapshot-intervals 1h,4h,1d               for the snapshots backfill
 *   --from 2021-01-01                           inclusive, default 2021-01-01
 *   --to 2026-09-19                             inclusive, default yesterday
 *   --cache-dir data/archive-cache              downloaded zips
 *   --concurrency 8                             parallel downloads per job
 *   --refresh                                   re-download cached files
 *   --dry-run                                   print the job list only
 *   --funding-target snapshots|settlements|both where fundingRate rows go
 *                                               (default snapshots, unchanged):
 *                                               settlements writes one
 *                                               FundingSettlement per archive
 *                                               row and touches no snapshot
 *   --cadence daily|monthly                     archive files to read for the
 *                                               kline-shaped datasets only
 *                                               (default: monthly, ARCHIVE_CADENCE)
 *
 *   --symbols-file path.json                    an explicit contract list: a JSON
 *                                               array of { symbol, klineMonths?,
 *                                               fundingMonths?, klineDays? }, the
 *                                               exact files to fetch (see below)
 *
 * --symbols-file mode (the broad trend universe, any listed USDT-M contract):
 * only the listed months and days are fetched, with no blind enumeration, and a
 * 404 on a listed file is an ERROR for that job, not `missing`. A zero-length
 * negative-cache file for a listed file is a cache miss and is re-fetched.
 * Every symbol must match the archive-contract shape, because it ends up in
 * cache paths. --datasets, --intervals and --funding-target are required
 * (the funding target must be `settlements`, so no HistoricalSnapshot is
 * touched through funding), only klines, fundingRate and snapshots are
 * accepted, and `snapshots` is refused for any symbol not in SIGNAL_SYMBOLS.
 * Listed files are 1d, so pass `--intervals 1d`. --symbols and --cadence
 * conflict with it.
 *
 * Why --cadence exists: Binance's MONTHLY kline files can silently omit days
 * that its DAILY files carry. SOLUSDT and XRPUSDT perp klines for 2022-02-26
 * to 02-28 and 2022-04-01 to 04-02 are absent from the 2022-02, 2022-03 and
 * 2022-04 monthly files at every interval, so a monthly backfill left those
 * bars missing in production (found 2026-10-02). Re-ingesting the affected
 * days with `--cadence daily` fills them; upserts make it safe to re-run.
 */
import { readFileSync } from 'node:fs';

import { connectDB } from '@/lib/mongodb';
import { parseContractList, type ContractEntry } from '@/lib/contract-list';
import {
  ARCHIVE_CADENCE,
  fetchArchiveFile,
  type ArchiveCadence,
  parseBookDepthCsv,
  parseFundingCsv,
  parseKlineCsv,
  parseMetricsCsv,
  type ArchiveDataset,
} from '@/lib/external/binance-archive';
import {
  aggregateBookDepth,
  barGrid,
  buildMetricsSnapshotPatches,
  depthUpserts,
  enumerateDays,
  enumerateMonths,
  metricsUpserts,
  PERP_DATASET_SERIES,
  perpCandleUpserts,
  type UpsertOp,
} from '@/lib/archive-ingestion';
import { bulkUpsertSnapshots } from '@/lib/historical-snapshots';
import { FuturesMetric } from '@/lib/models/futures-metric';
import { bulkUpsertPerpCandles } from '@/lib/perp-candles';
import { bulkInsertSpotCandles, spotCandleInserts } from '@/lib/spot-candles';
import { VALID_INTERVALS } from '@/lib/models/candle';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { alignTimestamp } from '@/lib/historical-snapshots';
import { intervalToMs } from '@/lib/intervals';
import { FundingSettlement } from '@/lib/models/funding-settlement';
import { fundingSettlementUpserts, type FundingEvent } from '@/lib/funding-settlements';

const DAY_MS = 24 * 60 * 60 * 1000;
/** Documents per bulkWrite. 5m metrics for a year is about 105,000 rows. */
const WRITE_CHUNK = 5000;
/** A funding event settles every 8h; beyond that plus one bar it is stale. */
const FUNDING_INTERVAL_MS = 8 * 60 * 60 * 1000;

/** The `snapshots` job is ours, not an archive dataset. */
export type JobKind = ArchiveDataset | 'snapshots';

export const DATASET_KINDS: readonly JobKind[] = [
  'metrics',
  'bookDepth',
  'klines',
  'premiumIndex',
  'markPrice',
  'spotKlines',
  'fundingRate',
  'snapshots',
] as const;

/** Datasets whose archive path carries an interval segment. */
const INTERVAL_KINDS = new Set<JobKind>(['klines', 'premiumIndex', 'markPrice', 'spotKlines']);

export interface ParsedArgs {
  datasets: JobKind[];
  symbols: string[];
  intervals: string[];
  snapshotIntervals: string[];
  fromMs: number;
  toMs: number;
  cacheDir: string;
  concurrency: number;
  refresh: boolean;
  dryRun: boolean;
  /** Where `fundingRate` rows are written. Default `snapshots`, the original behaviour. */
  fundingTarget: FundingTarget;
  /** Archive cadence override for the kline-shaped datasets; null keeps ARCHIVE_CADENCE. */
  cadence: ArchiveCadence | null;
  /** The --symbols-file path, or null in the legacy enumerated mode. */
  symbolsFile: string | null;
  /** The validated contract list from --symbols-file; null in the legacy mode. */
  contracts: ContractEntry[] | null;
}

export const FUNDING_TARGETS = ['snapshots', 'settlements', 'both'] as const;
export type FundingTarget = (typeof FUNDING_TARGETS)[number];

export interface Job {
  kind: JobKind;
  symbol: string;
  interval?: string;
  fromMs: number;
  toMs: number;
  /** Set only on kline-shaped jobs when `--cadence` overrides the default. */
  cadence?: ArchiveCadence;
  /**
   * Set only in --symbols-file mode: the exact archive file keys of this job
   * ('YYYY-MM' or 'YYYY-MM-DD'). Their presence also means a 404 is an error.
   */
  keys?: string[];
}

/** The datasets --symbols-file mode accepts; the others have no listed files. */
const SYMBOLS_FILE_DATASETS = new Set<JobKind>(['klines', 'fundingRate', 'snapshots']);

const DEFAULT_DATASETS = 'metrics,snapshots';
const DEFAULT_INTERVALS = '5m,15m,1h,4h,1d';
const DEFAULT_SNAPSHOT_INTERVALS = '1h,4h,1d';
const DEFAULT_CACHE_DIR = 'data/archive-cache';
const DEFAULT_CONCURRENCY = 8;
/** The archive's own floor: nothing under UM futures predates 2020. */
const DEFAULT_FROM = '2021-01-01';

const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

function parseIsoDay(value: string, flag: string): number {
  if (!ISO_DAY.test(value)) throw new Error(`${flag}: expected YYYY-MM-DD, got "${value}"`);
  const ms = Date.parse(`${value}T00:00:00Z`);
  if (!Number.isFinite(ms)) throw new Error(`${flag}: "${value}" is not a real date`);
  return ms;
}

function parseList(spec: string, flag: string): string[] {
  const out = spec
    .split(',')
    .map((piece) => piece.trim())
    .filter(Boolean);
  if (out.length === 0) throw new Error(`${flag} requires at least one value`);
  return out;
}

/** The value for a flag that takes one: missing, or looking like another flag, is an error. */
function nextValue(argv: string[], index: number, flag: string): string {
  const value = argv[index];
  if (value === undefined || value.startsWith('--')) {
    throw new Error(`${flag} requires a value`);
  }
  return value;
}

/** Pure argv parser: no I/O, so it is unit tested directly. */
export function parseArgs(
  argv: string[],
  now: Date = new Date(),
  readText: (path: string) => string = (path) => readFileSync(path, 'utf8')
): ParsedArgs {
  let datasetsSpec = DEFAULT_DATASETS;
  let symbolsSpec: string | null = null;
  let intervalsSpec = DEFAULT_INTERVALS;
  let snapshotIntervalsSpec = DEFAULT_SNAPSHOT_INTERVALS;
  let fromSpec = DEFAULT_FROM;
  let toSpec: string | null = null;
  let cacheDir = DEFAULT_CACHE_DIR;
  let concurrency = DEFAULT_CONCURRENCY;
  let refresh = false;
  let dryRun = false;
  let fundingTarget: FundingTarget = 'snapshots';
  let cadence: ArchiveCadence | null = null;
  let symbolsFile: string | null = null;
  const given = new Set<string>();

  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i];
    given.add(flag);
    switch (flag) {
      case '--symbols-file':
        symbolsFile = nextValue(argv, ++i, '--symbols-file');
        break;
      case '--datasets':
        datasetsSpec = nextValue(argv, ++i, '--datasets');
        break;
      case '--symbols':
        symbolsSpec = nextValue(argv, ++i, '--symbols');
        break;
      case '--intervals':
        intervalsSpec = nextValue(argv, ++i, '--intervals');
        break;
      case '--snapshot-intervals':
        snapshotIntervalsSpec = nextValue(argv, ++i, '--snapshot-intervals');
        break;
      case '--from':
        fromSpec = nextValue(argv, ++i, '--from');
        break;
      case '--to':
        toSpec = nextValue(argv, ++i, '--to');
        break;
      case '--cache-dir':
        cacheDir = nextValue(argv, ++i, '--cache-dir');
        break;
      case '--concurrency': {
        const raw = nextValue(argv, ++i, '--concurrency');
        if (!/^\d+$/.test(raw) || Number(raw) < 1) {
          throw new Error(`--concurrency must be a positive integer, got "${raw}"`);
        }
        concurrency = Number(raw);
        break;
      }
      case '--refresh':
        refresh = true;
        break;
      case '--dry-run':
        dryRun = true;
        break;
      case '--funding-target': {
        const raw = nextValue(argv, ++i, '--funding-target');
        if (!(FUNDING_TARGETS as readonly string[]).includes(raw)) {
          throw new Error(`--funding-target must be one of ${FUNDING_TARGETS.join(', ')}, got "${raw}"`);
        }
        fundingTarget = raw as FundingTarget;
        break;
      }
      case '--cadence': {
        const raw = nextValue(argv, ++i, '--cadence');
        if (raw !== 'daily' && raw !== 'monthly') {
          throw new Error(`--cadence must be daily or monthly, got "${raw}"`);
        }
        cadence = raw;
        break;
      }
      default:
        throw new Error(`Unknown flag "${flag}"`);
    }
  }

  const datasets = parseList(datasetsSpec, '--datasets').map((name) => {
    if (!(DATASET_KINDS as readonly string[]).includes(name)) {
      throw new Error(`--datasets: unknown dataset "${name}", expected one of ${DATASET_KINDS.join(', ')}`);
    }
    return name as JobKind;
  });

  // Only the kline-shaped datasets are published both ways; metrics and
  // bookDepth exist only daily and fundingRate only monthly, so an override
  // there would ask for files that do not exist.
  if (cadence !== null) {
    const other = datasets.filter((d) => !INTERVAL_KINDS.has(d));
    if (other.length > 0) {
      throw new Error(`--cadence applies only to klines, premiumIndex, markPrice and spotKlines, not ${other.join(', ')}`);
    }
  }

  const intervals = parseList(intervalsSpec, '--intervals').map((interval) => {
    if (!(VALID_INTERVALS as readonly string[]).includes(interval)) {
      throw new Error(`--intervals: unknown interval "${interval}"`);
    }
    return interval;
  });

  const snapshotIntervals = parseList(snapshotIntervalsSpec, '--snapshot-intervals').map((interval) => {
    if (!(VALID_INTERVALS as readonly string[]).includes(interval)) {
      throw new Error(`--snapshot-intervals: unknown interval "${interval}"`);
    }
    return interval;
  });

  const fromMs = parseIsoDay(fromSpec, '--from');
  // Default: yesterday. The archive publishes a day's file after that day ends,
  // so today's file does not exist yet and asking for it is a guaranteed 404.
  const toMs = toSpec
    ? parseIsoDay(toSpec, '--to')
    : Math.floor((now.getTime() - DAY_MS) / DAY_MS) * DAY_MS;

  if (toMs < fromMs) {
    throw new Error(`--to (${new Date(toMs).toISOString().slice(0, 10)}) is before --from`);
  }

  let contracts: ContractEntry[] | null = null;
  if (symbolsFile !== null) {
    if (symbolsSpec !== null) throw new Error('--symbols-file and --symbols are mutually exclusive');
    if (cadence !== null) throw new Error('--symbols-file lists exact files, so --cadence does not apply');
    for (const required of ['--datasets', '--intervals', '--funding-target']) {
      if (!given.has(required)) throw new Error(`--symbols-file requires ${required} to be given explicitly`);
    }
    if (fundingTarget !== 'settlements') {
      throw new Error(`--symbols-file requires --funding-target settlements, got "${fundingTarget}"`);
    }
    const unsupported = datasets.filter((d) => !SYMBOLS_FILE_DATASETS.has(d));
    if (unsupported.length > 0) {
      throw new Error(`--symbols-file supports only klines, fundingRate and snapshots, not ${unsupported.join(', ')}`);
    }
    contracts = parseContractList(JSON.parse(readText(symbolsFile)));
    if (datasets.includes('snapshots')) assertSnapshotSymbols(contracts.map((c) => c.symbol));
  }

  return {
    datasets,
    symbols: contracts
      ? contracts.map((c) => c.symbol)
      : symbolsSpec
        ? parseList(symbolsSpec, '--symbols')
        : [...SIGNAL_SYMBOLS],
    intervals,
    snapshotIntervals,
    fromMs,
    toMs,
    cacheDir,
    concurrency,
    refresh,
    dryRun,
    fundingTarget,
    cadence,
    symbolsFile,
    contracts,
  };
}

/** `snapshots` writes HistoricalSnapshot, which live scoring reads: only the live symbols may touch it. */
function assertSnapshotSymbols(symbols: string[]): void {
  const live = new Set<string>(SIGNAL_SYMBOLS);
  const refused = symbols.filter((symbol) => !live.has(symbol));
  if (refused.length > 0) {
    throw new Error(
      `the snapshots dataset (HistoricalSnapshot) is refused for symbols outside SIGNAL_SYMBOLS: ${refused.slice(0, 5).join(', ')}${refused.length > 5 ? ', ...' : ''}`
    );
  }
}

/** The jobs of an explicit contract list: only the listed files, never an enumerated range. */
function buildListedJobs(args: ParsedArgs, contracts: ContractEntry[], ordered: JobKind[]): Job[] {
  const jobs: Job[] = [];
  if (ordered.includes('snapshots')) assertSnapshotSymbols(contracts.map((c) => c.symbol));

  for (const kind of ordered) {
    for (const contract of contracts) {
      const { symbol } = contract;
      if (kind === 'snapshots') {
        for (const interval of args.snapshotIntervals) {
          jobs.push({ kind, symbol, interval, fromMs: args.fromMs, toMs: args.toMs });
        }
      } else if (kind === 'klines') {
        for (const interval of args.intervals) {
          if (contract.klineMonths?.length) {
            jobs.push({ kind, symbol, interval, fromMs: args.fromMs, toMs: args.toMs, cadence: 'monthly', keys: contract.klineMonths });
          }
          if (contract.klineDays?.length) {
            jobs.push({ kind, symbol, interval, fromMs: args.fromMs, toMs: args.toMs, cadence: 'daily', keys: contract.klineDays });
          }
        }
      } else if (kind === 'fundingRate') {
        if (contract.fundingMonths?.length) {
          jobs.push({ kind, symbol, fromMs: args.fromMs, toMs: args.toMs, keys: contract.fundingMonths });
        }
      } else {
        throw new Error(`Internal error: ${kind} has no listed-file job`);
      }
    }
  }
  return jobs;
}

/**
 * Ordered job list, dataset-major.
 *
 * `snapshots` is emitted last whatever order the flag gave, because it reads
 * the FuturesMetric rows a `metrics` job in the same run has just written.
 */
export function buildJobs(args: ParsedArgs): Job[] {
  const jobs: Job[] = [];
  const ordered = [
    ...args.datasets.filter((d) => d !== 'snapshots'),
    ...args.datasets.filter((d) => d === 'snapshots'),
  ];

  if (args.contracts) return buildListedJobs(args, args.contracts, ordered);

  for (const kind of ordered) {
    for (const symbol of args.symbols) {
      if (kind === 'snapshots') {
        for (const interval of args.snapshotIntervals) {
          jobs.push({ kind, symbol, interval, fromMs: args.fromMs, toMs: args.toMs });
        }
      } else if (INTERVAL_KINDS.has(kind)) {
        for (const interval of args.intervals) {
          jobs.push({
            kind,
            symbol,
            interval,
            fromMs: args.fromMs,
            toMs: args.toMs,
            ...(args.cadence ? { cadence: args.cadence } : {}),
          });
        }
      } else {
        jobs.push({ kind, symbol, fromMs: args.fromMs, toMs: args.toMs });
      }
    }
  }

  return jobs;
}

/** The archive file keys one job needs, oldest first. */
export function jobFileKeys(job: Job): string[] {
  if (job.kind === 'snapshots') return [];
  if (job.keys) return job.keys;
  return (job.cadence ?? ARCHIVE_CADENCE[job.kind]) === 'daily'
    ? enumerateDays(job.fromMs, job.toMs)
    : enumerateMonths(job.fromMs, job.toMs);
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'Unknown error';
}

/**
 * Run `worker` over `items` with at most `limit` in flight, keeping no results.
 *
 * Nothing is accumulated on purpose. An earlier version collected every
 * downloaded CSV into an array and ingested afterwards, which held a whole
 * job's files in memory at once: fine for metrics (about 35 KB decompressed
 * per day) but fatal for bookDepth, where 1,723 days of roughly 2 MB each is
 * about 3.4 GB and Node's default heap is 2 GB. That is a real production
 * failure, not a theoretical one, and the fix is for each worker to download
 * and ingest one file before taking the next, so a job holds at most `limit`
 * files however many days it covers.
 */
async function forEachWithConcurrency<T>(
  items: T[],
  limit: number,
  worker: (item: T, index: number) => Promise<void>
): Promise<void> {
  let cursor = 0;

  async function run(): Promise<void> {
    for (;;) {
      const index = cursor++;
      if (index >= items.length) return;
      await worker(items[index], index);
    }
  }

  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, run));
}

/** One FundingSettlement per archive row; touches no snapshot. */
async function writeFundingSettlements(symbol: string, events: FundingEvent[]): Promise<number> {
  const ops = fundingSettlementUpserts(symbol, events);
  let written = 0;
  for (let i = 0; i < ops.length; i += WRITE_CHUNK) {
    const chunk = ops.slice(i, i + WRITE_CHUNK).map((op) => ({
      updateOne: { filter: op.filter, update: { $set: op.set }, upsert: true },
    }));
    const result = await FundingSettlement.bulkWrite(chunk, { ordered: false });
    written += (result.upsertedCount ?? 0) + (result.modifiedCount ?? 0);
  }
  return written;
}

async function writeFuturesMetrics<T extends object>(ops: UpsertOp<T>[]): Promise<number> {
  let written = 0;
  for (let i = 0; i < ops.length; i += WRITE_CHUNK) {
    const chunk = ops.slice(i, i + WRITE_CHUNK).map((op) => ({
      updateOne: { filter: op.filter, update: { $set: op.set }, upsert: true },
    }));
    const result = await FuturesMetric.bulkWrite(chunk, { ordered: false });
    written += (result.upsertedCount ?? 0) + (result.modifiedCount ?? 0);
  }
  return written;
}

export async function main(): Promise<number> {
  const args = parseArgs(process.argv.slice(2));
  const jobs = buildJobs(args);

  if (args.dryRun) {
    for (const job of jobs) {
      console.log(JSON.stringify({ ...job, files: jobFileKeys(job).length }));
    }
    return 0;
  }

  await connectDB();

  let hasError = false;
  const fetchOptions = { cacheDir: args.cacheDir, refresh: args.refresh };
  // A file a listing names must exist: its remembered 404 is stale, and a new 404 is an error.
  const listedFetchOptions = { ...fetchOptions, ignoreNegativeCache: true };

  for (const job of jobs) {
    const started = Date.now();
    try {
      if (job.kind === 'snapshots') {
        const summary = await runSnapshotJob(job);
        console.log(JSON.stringify({ kind: job.kind, symbol: job.symbol, interval: job.interval, ...summary, ms: Date.now() - started }));
        continue;
      }

      const keys = jobFileKeys(job);
      const listed = job.keys !== undefined;
      const notFound: string[] = [];
      let missing = 0;
      let rows = 0;
      let written = 0;

      // Each worker downloads one file, ingests it, then takes the next, so a
      // job's memory is bounded by the concurrency rather than by how many
      // days it covers. Counters are incremented from several workers, which
      // is safe: every await point hands control back to the event loop, and
      // these are plain additions on a single thread.
      await forEachWithConcurrency(keys, args.concurrency, async (date) => {
        const csv = await fetchArchiveFile(
          { dataset: job.kind as ArchiveDataset, symbol: job.symbol, interval: job.interval, date, cadence: job.cadence },
          listed ? listedFetchOptions : fetchOptions
        );
        if (csv === null) {
          if (listed) notFound.push(date);
          else missing++;
          return;
        }
        const result = await ingestCsv(job, csv, args.fundingTarget);
        rows += result.rows;
        written += result.written;
      });

      if (notFound.length > 0) {
        notFound.sort();
        throw new Error(
          `${notFound.length} listed archive file(s) returned 404: ${notFound.slice(0, 5).join(', ')}${notFound.length > 5 ? ', ...' : ''}`
        );
      }

      console.log(JSON.stringify({
        kind: job.kind,
        symbol: job.symbol,
        interval: job.interval,
        files: keys.length,
        missing,
        rows,
        written,
        from: keys[0] ?? null,
        to: keys[keys.length - 1] ?? null,
        ms: Date.now() - started,
      }));
    } catch (error) {
      hasError = true;
      console.log(JSON.stringify({
        kind: job.kind,
        symbol: job.symbol,
        interval: job.interval,
        error: errorMessage(error),
      }));
    }
  }

  return hasError ? 1 : 0;
}

async function ingestCsv(
  job: Job,
  csv: string,
  fundingTarget: FundingTarget
): Promise<{ rows: number; written: number }> {
  switch (job.kind) {
    case 'metrics': {
      const parsed = parseMetricsCsv(csv);
      const ops = metricsUpserts(job.symbol, parsed);
      return { rows: parsed.length, written: await writeFuturesMetrics(ops) };
    }
    case 'bookDepth': {
      const parsed = parseBookDepthCsv(csv);
      const ops = depthUpserts(job.symbol, aggregateBookDepth(parsed));
      return { rows: parsed.length, written: await writeFuturesMetrics(ops) };
    }
    case 'klines':
    case 'premiumIndex':
    case 'markPrice': {
      // The pairing comes from the shared list so the CLI and the cron route
      // cannot disagree about which series a dataset writes.
      const pair = PERP_DATASET_SERIES.find((candidate) => candidate.dataset === job.kind);
      if (!pair || !job.interval) {
        throw new Error(`Internal error: ${job.kind} job has no series or interval`);
      }
      const parsed = parseKlineCsv(csv);
      const ops = perpCandleUpserts(job.symbol, job.interval, pair.series, parsed);
      return { rows: parsed.length, written: await bulkUpsertPerpCandles(ops) };
    }
    case 'spotKlines': {
      if (!job.interval) throw new Error('Internal error: spotKlines job has no interval');
      const parsed = parseKlineCsv(csv);
      const ops = spotCandleInserts(job.symbol, job.interval, parsed);
      return { rows: parsed.length, written: await bulkInsertSpotCandles(ops) };
    }
    case 'fundingRate': {
      const parsed = parseFundingCsv(csv);
      let written = 0;
      if (fundingTarget !== 'settlements') written += await writeFundingSnapshots(job.symbol, parsed);
      if (fundingTarget !== 'snapshots') written += await writeFundingSettlements(job.symbol, parsed);
      return { rows: parsed.length, written };
    }
    default:
      throw new Error(`Internal error: no ingest path for ${job.kind}`);
  }
}

/**
 * Funding events onto every snapshot interval's bar grid.
 *
 * Funding settles every 8h, so one event stands for the bars until the next
 * one; beyond 8h plus one bar it is stale, the same cap `snapshot-backfill.ts`
 * applies. Only `data.fundingRate` is written, so live-captured news and Fear
 * and Greed on those bars survive (`bulkUpsertSnapshots` merges field by field).
 */
async function writeFundingSnapshots(
  symbol: string,
  events: Array<{ timestamp: number; rate: number }>
): Promise<number> {
  if (events.length === 0) return 0;

  let written = 0;
  for (const interval of ['1h', '4h', '1d']) {
    const intervalMs = intervalToMs(interval);
    const first = alignTimestamp(events[0].timestamp, interval);
    const last = alignTimestamp(events[events.length - 1].timestamp, interval);
    const bars = barGrid(first, last, interval);
    const maxStaleness = FUNDING_INTERVAL_MS + intervalMs;

    const patches: Array<{ symbol: string; interval: string; timestamp: number; data: { fundingRate: { rate: number } } }> = [];
    let cursor = 0;
    let latest: { timestamp: number; rate: number } | null = null;
    for (const bar of bars) {
      while (cursor < events.length && events[cursor].timestamp <= bar) {
        latest = events[cursor];
        cursor++;
      }
      if (latest && bar - latest.timestamp <= maxStaleness) {
        patches.push({ symbol, interval, timestamp: bar, data: { fundingRate: { rate: latest.rate } } });
      }
    }

    for (let i = 0; i < patches.length; i += WRITE_CHUNK) {
      await bulkUpsertSnapshots(patches.slice(i, i + WRITE_CHUNK));
    }
    written += patches.length;
  }
  return written;
}

/**
 * Fill `longShortRatio` and `openInterest` on stored snapshots from the
 * FuturesMetric rows a metrics pass has already written.
 *
 * Reading them back out of Mongo rather than off disk means this job can run on
 * its own, long after the download, and that it patches exactly the history
 * that was actually stored.
 */
async function runSnapshotJob(job: Job): Promise<{ metrics: number; bars: number; patched: number }> {
  if (!job.interval) throw new Error('Internal error: snapshots job has no interval');

  const metrics = await FuturesMetric.find(
    { symbol: job.symbol, timestamp: { $gte: job.fromMs, $lte: job.toMs + DAY_MS } },
    {
      timestamp: 1,
      openInterest: 1,
      openInterestValue: 1,
      topTraderPositionRatio: 1,
      _id: 0,
    }
  )
    .sort({ timestamp: 1 })
    .lean();

  if (metrics.length === 0) return { metrics: 0, bars: 0, patched: 0 };

  const bars = barGrid(metrics[0].timestamp, metrics[metrics.length - 1].timestamp, job.interval);
  const patches = buildMetricsSnapshotPatches({
    symbol: job.symbol,
    interval: job.interval,
    bars,
    metrics,
  });

  for (let i = 0; i < patches.length; i += WRITE_CHUNK) {
    await bulkUpsertSnapshots(patches.slice(i, i + WRITE_CHUNK));
  }

  return { metrics: metrics.length, bars: bars.length, patched: patches.length };
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((error) => {
      console.error(errorMessage(error));
      process.exit(1);
    });
}
