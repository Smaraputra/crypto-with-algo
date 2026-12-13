/**
 * Pinned one-time pull of Binance public archive files for the research sandbox.
 *
 * Why this exists: the research sandbox needs an offline-verifiable archive mirror of Binance spot
 * and USDT-M futures datasets (klines, funding, premium index, 5-minute metrics), including delisted
 * symbols, with pinned SHA256 checksums, row counts, and gap reports.
 *
 * RESERVED FORWARD SAMPLE. History ends at 2026-10-31 (HISTORY_END_MS = 2026-11-01T00:00:00Z
 * exclusive). No flag, argument, or environment variable moves this boundary. The guard runs on CLI
 * parsing, plan selection, and immediately before every download.
 *
 * Subcommands:
 *   plan   --dataset <id> --dir <dir> [--symbols <json file>] [--from-month YYYY-MM] [--to-month YYYY-MM]
 *   fetch  --dir <dir> [--concurrency N] [--min-free-gb N]
 *   verify --dir <dir>
 *
 * Imports no Mongoose model and opens no database connection.
 */
import { createHash } from 'node:crypto';
import {
  closeSync,
  existsSync,
  lstatSync,
  mkdirSync,
  openSync,
  readdirSync,
  readFileSync,
  readSync,
  renameSync,
  statfsSync,
  statSync,
  unlinkSync,
  writeFileSync,
  writeSync,
} from 'node:fs';
import { basename, dirname, isAbsolute, join } from 'node:path';

import {
  looksLikeHeader,
  parseArchiveTimestamp,
  readSingleZipEntry,
  streamZipFileCsvLines,
} from '@/lib/external/binance-archive';
import { listObjects, listPrefixes, type S3Object } from '@/lib/external/binance-archive-listing';

import { STABLE_OR_GOLD_ASSETS } from '../research/universe-source';

export const HISTORY_END_MS = 1_793_491_200_000; // 2026-11-01T00:00:00Z, exclusive
export const LAST_MONTH = '2026-10';
export const LAST_DAY = '2026-10-31';
export const DEFAULT_MIN_FREE_GB = 60;
export const DEFAULT_CONCURRENCY = 8;
export const MAX_CONCURRENCY = 16;
export const MAX_GAP_RANGES = 50;
/** One request, body included. A stalled connection would otherwise hold a pull for good. */
export const FETCH_TIMEOUT_MS = 120_000;
export const PROGRESS_EVERY_FILES = 500;
const MANIFEST_PROGRESS_EVERY_FILES = 200;

export const CM1_CALENDAR_DAYS = [
  '2023-06-15', '2023-07-15', '2023-08-15', '2023-09-15', '2023-10-15',
  '2023-11-15', '2023-12-15', '2024-01-15', '2024-02-15', '2024-03-15',
] as const;
// From the widest day down. Days are dropped from the END of this list.
export const CM1_STRESSED_DAYS = ['2023-10-23', '2024-03-05', '2023-08-17', '2023-10-16', '2024-02-28'] as const;
export const CM1_MAX_DROPPED = 3; // at least two stressed days stay
export const CM1_CAP_BYTES = 75_000_000_000;
export const CM1_MIN_FREE_GB = 35;
export const CM1_PROBE_SYMBOL = 'BTCUSDT';
export const CM1_PROBE_DAY = '2023-06-15';

/** The days in force when the last `dropped` stressed days are left out, in ascending order. */
export function cm1Days(dropped: number): string[] {
  if (!Number.isSafeInteger(dropped) || dropped < 0 || dropped > CM1_MAX_DROPPED) {
    throw new Error(`dropped must be a whole number from 0 to ${CM1_MAX_DROPPED}, got ${String(dropped)}`);
  }
  const keptStressed = CM1_STRESSED_DAYS.slice(0, CM1_STRESSED_DAYS.length - dropped);
  return [...CM1_CALENDAR_DAYS, ...keptStressed].sort(compareCodeUnits);
}

const CM1_ALL_DAYS: readonly string[] = cm1Days(0);

const HOUR_MS = 3_600_000;
const DAY_MS = 86_400_000;
const METRICS_STEP_MS = 300_000;
const RETRY_WAITS_MS = [1000, 2000, 4000, 8000] as const;

export type DatasetId =
  | 'spot-1d'
  | 'spot-1h'
  | 'um-1d'
  | 'um-1h'
  | 'um-5m'
  | 'um-1m'
  | 'um-premium-1h'
  | 'um-funding'
  | 'um-metrics'
  | 'um-bookdepth'
  | 'um-bookticker'
  | 'um-aggtrades'
  | 'spot-aggtrades';

export interface DatasetSpec {
  id: DatasetId;
  market: 'spot' | 'um';
  root: 'data/spot' | 'data/futures/um';
  kind: 'klines' | 'funding' | 'metrics' | 'bookdepth' | 'quotes' | 'trades';
  interval: string | null;
  intervalMs: number | null;
  monthlyFolder: string | null;
  dailyFolder: string | null;
  dayRange: { first: string; last: string } | null;
  dayList: readonly string[] | null;
  rows: RowLayout | null;
}

export const DATASETS: Record<DatasetId, DatasetSpec> = {
  'spot-1d': {
    id: 'spot-1d',
    market: 'spot',
    root: 'data/spot',
    kind: 'klines',
    interval: '1d',
    intervalMs: 86_400_000,
    monthlyFolder: 'monthly/klines/',
    dailyFolder: 'daily/klines/',
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'spot-1h': {
    id: 'spot-1h',
    market: 'spot',
    root: 'data/spot',
    kind: 'klines',
    interval: '1h',
    intervalMs: 3_600_000,
    monthlyFolder: 'monthly/klines/',
    dailyFolder: 'daily/klines/',
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'um-1d': {
    id: 'um-1d',
    market: 'um',
    root: 'data/futures/um',
    kind: 'klines',
    interval: '1d',
    intervalMs: 86_400_000,
    monthlyFolder: 'monthly/klines/',
    dailyFolder: 'daily/klines/',
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'um-1h': {
    id: 'um-1h',
    market: 'um',
    root: 'data/futures/um',
    kind: 'klines',
    interval: '1h',
    intervalMs: 3_600_000,
    monthlyFolder: 'monthly/klines/',
    dailyFolder: 'daily/klines/',
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'um-5m': {
    id: 'um-5m',
    market: 'um',
    root: 'data/futures/um',
    kind: 'klines',
    interval: '5m',
    intervalMs: 300_000,
    monthlyFolder: 'monthly/klines/',
    dailyFolder: 'daily/klines/',
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'um-1m': {
    id: 'um-1m',
    market: 'um',
    root: 'data/futures/um',
    kind: 'klines',
    interval: '1m',
    intervalMs: 60_000,
    monthlyFolder: 'monthly/klines/',
    dailyFolder: 'daily/klines/',
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'um-premium-1h': {
    id: 'um-premium-1h',
    market: 'um',
    root: 'data/futures/um',
    kind: 'klines',
    interval: '1h',
    intervalMs: 3_600_000,
    monthlyFolder: 'monthly/premiumIndexKlines/',
    dailyFolder: 'daily/premiumIndexKlines/',
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'um-funding': {
    id: 'um-funding',
    market: 'um',
    root: 'data/futures/um',
    kind: 'funding',
    interval: null,
    intervalMs: null,
    monthlyFolder: 'monthly/fundingRate/',
    dailyFolder: null,
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'um-metrics': {
    id: 'um-metrics',
    market: 'um',
    root: 'data/futures/um',
    kind: 'metrics',
    interval: null,
    intervalMs: 300_000,
    monthlyFolder: null,
    dailyFolder: 'daily/metrics/',
    dayRange: null,
    dayList: null,
    rows: null,
  },
  'um-bookdepth': {
    id: 'um-bookdepth',
    market: 'um',
    root: 'data/futures/um',
    kind: 'bookdepth',
    interval: null,
    intervalMs: 300_000, // Width of the gap report's slots, not the spacing of the rows
    monthlyFolder: null,
    dailyFolder: 'daily/bookDepth/',
    dayRange: { first: '2023-01-01', last: '2024-12-30' },
    dayList: null,
    rows: null,
  },
  'um-bookticker': {
    id: 'um-bookticker',
    market: 'um',
    root: 'data/futures/um',
    kind: 'quotes',
    interval: null,
    intervalMs: null,
    monthlyFolder: null,
    dailyFolder: 'daily/bookTicker/',
    dayRange: null,
    dayList: CM1_ALL_DAYS,
    rows: { timeName: 'transaction_time', timeIndex: 5, fieldCount: 7 },
  },
  'um-aggtrades': {
    id: 'um-aggtrades',
    market: 'um',
    root: 'data/futures/um',
    kind: 'trades',
    interval: null,
    intervalMs: null,
    monthlyFolder: null,
    dailyFolder: 'daily/aggTrades/',
    dayRange: null,
    dayList: CM1_ALL_DAYS,
    rows: { timeName: 'transact_time', timeIndex: 5, fieldCount: 7 },
  },
  'spot-aggtrades': {
    id: 'spot-aggtrades',
    market: 'spot',
    root: 'data/spot',
    kind: 'trades',
    interval: null,
    intervalMs: null,
    monthlyFolder: null,
    dailyFolder: 'daily/aggTrades/',
    dayRange: null,
    dayList: CM1_ALL_DAYS,
    rows: { timeName: 'transact_time', timeIndex: 5, fieldCount: 8 },
  },
};

export interface MainDeps {
  fetchFn?: typeof fetch;
  listPrefixes?: (prefix: string) => Promise<string[]>;
  listObjects?: (prefix: string) => Promise<S3Object[]>;
  freeBytes?: (dir: string) => number;
  now?: () => number | Date;
  sleep?: (ms: number) => Promise<void>;
  log?: (msg: string) => void;
}

export interface PlanSymbol {
  symbol: string;
  flags: string[];
  files: number;
}

export interface PlanFile {
  key: string;
  size: number;
}

export interface PullPlan {
  schema: 1;
  dataset: DatasetId;
  fromMonth: string | null;
  toMonth: string;
  historyEnd: '2026-11-01T00:00:00Z';
  dayRange?: { first: string; last: string };
  dayList?: string[];
  droppedStressed?: number;
  pairsFrom?: { planSha256: string; files: number };
  createdAt: string;
  rev: string | null;
  symbols: PlanSymbol[];
  files: PlanFile[];
  totals: {
    symbols: number;
    files: number;
    bytes: number;
  };
}

export interface ManifestEntry {
  key: string;
  symbol: string;
  period: string;
  bytes: number;
  sha256: string;
  rows: number;
  badRows: number;
  firstTime: number | null;
  lastTime: number | null;
  rowsAfterEnd: number;
  rowsOutsideDay?: number;
}

export interface SymbolGapEntry {
  symbol: string;
  rows: number;
  firstTime: number | null;
  lastTime: number | null;
  missingSteps: number;
  gapRanges: [number, number][];
  dailyFiles: string[];
  conflicts: number;
}

export interface GapsReport {
  dataset: DatasetId;
  symbols: SymbolGapEntry[];
}

const PULL_SYMBOL_RE = /^[^_\/\\.\s]+USDT$/u;
const MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/;
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;

const EXTRA_STABLE_OR_FIAT = new Set([
  'PAX',
  'SUSD',
  'USDS',
  'USDSB',
  'UST',
  'USTC',
  'AEUR',
  'GBP',
  'AUD',
  'XUSD',
  'BFUSD',
]);

// ---------------------------------------------------------------------------
// Symbols and period guards
// ---------------------------------------------------------------------------

/** Validates a pullable symbol folder name (excludes delivery contracts and path characters). */
export function isPullSymbol(name: string): boolean {
  return PULL_SYMBOL_RE.test(name);
}

/** Classifies spot symbols as leveraged tokens or stablecoin/fiat pairs; always [] for um. */
export function symbolFlags(symbol: string, market: 'spot' | 'um', allSymbols: ReadonlySet<string>): string[] {
  if (market === 'um') return [];
  const base = symbol.endsWith('USDT') ? symbol.slice(0, -4) : symbol;
  const flags: string[] = [];

  const isUpDown =
    (base.endsWith('UP') && base.length > 2 && allSymbols.has(`${base.slice(0, -2)}USDT`)) ||
    (base.endsWith('DOWN') && base.length > 4 && allSymbols.has(`${base.slice(0, -4)}USDT`));
  const isBullBear =
    (base.endsWith('BULL') || base.endsWith('BEAR')) &&
    (base.length === 4 || allSymbols.has(`${base.slice(0, -4)}USDT`));

  if (isUpDown || isBullBear) flags.push('leveraged');
  if (STABLE_OR_GOLD_ASSETS.has(base) || EXTRA_STABLE_OR_FIAT.has(base)) flags.push('stableOrFiat');

  return flags;
}

function isRealCalendarDay(day: string): boolean {
  if (!DAY_RE.test(day)) return false;
  const parsed = Date.parse(`${day}T00:00:00Z`);
  return Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 10) === day;
}

function isPeriodAfterEnd(period: string): boolean {
  return period.length === 7 ? period > LAST_MONTH : period > LAST_DAY;
}

/** Validates period format (YYYY-MM or YYYY-MM-DD) and enforces the 2026-10-31 history end. */
export function assertPeriodAllowed(period: string): void {
  if (MONTH_RE.test(period)) {
    if (period > LAST_MONTH) {
      throw new Error(`Period ${period} is after ${LAST_MONTH}: later data is a reserved forward sample`);
    }
    return;
  }
  if (isRealCalendarDay(period)) {
    if (period > LAST_DAY) {
      throw new Error(`Period ${period} is after ${LAST_DAY}: later data is a reserved forward sample`);
    }
    return;
  }
  throw new Error(`Period must be YYYY-MM or YYYY-MM-DD, got "${period}"`);
}

export interface PlanWindow {
  fromMonth: string | null;
  toMonth: string;
  dayList?: readonly string[];
}

/** True when `period`'s month (YYYY-MM, or YYYY-MM from YYYY-MM-DD) lies inside the plan's window. */
export function isPeriodInPlanWindow(plan: { fromMonth: string | null; toMonth: string }, period: string): boolean {
  const month = period.length === 7 ? period : period.slice(0, 7);
  return month <= plan.toMonth && (plan.fromMonth === null || month >= plan.fromMonth);
}

function isAllowedMonthString(value: unknown): value is string {
  if (typeof value !== 'string' || !MONTH_RE.test(value)) return false;
  try {
    assertPeriodAllowed(value);
    return true;
  } catch {
    return false;
  }
}

function isPeriodOutsideDayRange(dataset: DatasetSpec, period: string): boolean {
  if (dataset.dayRange === null) return false;
  if (!DAY_RE.test(period)) return true;
  return period < dataset.dayRange.first || period > dataset.dayRange.last;
}

/** `assertPeriodAllowed`, plus the dataset's own day range or fixed day list when it has one (daily files only). */
export function assertDatasetPeriodAllowed(dataset: DatasetSpec, period: string): void {
  assertPeriodAllowed(period);
  if (dataset.dayRange !== null) {
    if (MONTH_RE.test(period)) {
      throw new Error(`Dataset ${dataset.id} takes daily files only, got "${period}"`);
    }
    if (period < dataset.dayRange.first || period > dataset.dayRange.last) {
      throw new Error(
        `Period ${period} is outside ${dataset.dayRange.first} to ${dataset.dayRange.last} for dataset ${dataset.id}`
      );
    }
  }
  if (dataset.dayList !== null) {
    if (MONTH_RE.test(period)) {
      throw new Error(`Dataset ${dataset.id} takes daily files only, got "${period}"`);
    }
    if (!dataset.dayList.includes(period)) {
      throw new Error(`Period ${period} is not a sample day of dataset ${dataset.id}`);
    }
  }
}

function compareCodeUnits(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function sha256Hex(data: Buffer | string): string {
  return createHash('sha256').update(data).digest('hex');
}

const HASH_CHUNK_BYTES = 1024 * 1024;

/** Computes the lowercase SHA-256 hex digest of a file on disk using one reused 1 MiB chunk buffer. */
export function sha256File(filePath: string): string {
  const hash = createHash('sha256');
  const buf = Buffer.alloc(HASH_CHUNK_BYTES);
  const fd = openSync(filePath, 'r');
  try {
    for (;;) {
      const bytesRead = readSync(fd, buf, 0, buf.length, null);
      if (bytesRead === 0) break;
      hash.update(bytesRead === buf.length ? buf : buf.subarray(0, bytesRead));
    }
  } finally {
    closeSync(fd);
  }
  return hash.digest('hex');
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

// ---------------------------------------------------------------------------
// Dataset keys and months
// ---------------------------------------------------------------------------

interface ParsedKey {
  cadence: 'monthly' | 'daily';
  symbol: string;
  period: string;
}

const DAILY_FILE_SUFFIX: Partial<Record<DatasetSpec['kind'], string>> = {
  metrics: 'metrics',
  bookdepth: 'bookDepth',
  quotes: 'bookTicker',
  trades: 'aggTrades',
};

function dailyFileKey(dataset: DatasetSpec, symbol: string, day: string): string {
  const suffix = DAILY_FILE_SUFFIX[dataset.kind];
  if (dataset.dailyFolder === null || !suffix) {
    throw new Error(`${dataset.id} does not support flat daily file keys`);
  }
  return `${dataset.root}/${dataset.dailyFolder}${symbol}/${symbol}-${suffix}-${day}.zip`;
}

function parseDatasetKey(dataset: DatasetSpec, key: string): ParsedKey | null {
  if (dataset.monthlyFolder !== null) {
    const prefix = `${dataset.root}/${dataset.monthlyFolder}`;
    if (key.startsWith(prefix)) {
      const parts = key.slice(prefix.length).split('/');
      if (dataset.kind === 'klines' && dataset.interval !== null && parts.length === 3 && parts[1] === dataset.interval) {
        const sym = parts[0];
        if (!isPullSymbol(sym)) return null;
        const re = new RegExp(`^${escapeRegExp(sym)}-${escapeRegExp(dataset.interval)}-(\\d{4}-\\d{2})\\.zip$`);
        const m = re.exec(parts[2]);
        if (m && MONTH_RE.test(m[1])) return { cadence: 'monthly', symbol: sym, period: m[1] };
      } else if (dataset.kind === 'funding' && parts.length === 2) {
        const sym = parts[0];
        if (!isPullSymbol(sym)) return null;
        const re = new RegExp(`^${escapeRegExp(sym)}-fundingRate-(\\d{4}-\\d{2})\\.zip$`);
        const m = re.exec(parts[1]);
        if (m && MONTH_RE.test(m[1])) return { cadence: 'monthly', symbol: sym, period: m[1] };
      }
      return null;
    }
  }

  if (dataset.dailyFolder !== null) {
    const prefix = `${dataset.root}/${dataset.dailyFolder}`;
    if (key.startsWith(prefix)) {
      const parts = key.slice(prefix.length).split('/');
      if (dataset.kind === 'klines' && dataset.interval !== null && parts.length === 3 && parts[1] === dataset.interval) {
        const sym = parts[0];
        if (!isPullSymbol(sym)) return null;
        const re = new RegExp(`^${escapeRegExp(sym)}-${escapeRegExp(dataset.interval)}-(\\d{4}-\\d{2}-\\d{2})\\.zip$`);
        const m = re.exec(parts[2]);
        if (m && isRealCalendarDay(m[1])) return { cadence: 'daily', symbol: sym, period: m[1] };
      } else if (parts.length === 2) {
        const suffix = DAILY_FILE_SUFFIX[dataset.kind];
        if (suffix) {
          const sym = parts[0];
          if (!isPullSymbol(sym)) return null;
          const re = new RegExp(`^${escapeRegExp(sym)}-${suffix}-(\\d{4}-\\d{2}-\\d{2})\\.zip$`);
          const m = re.exec(parts[1]);
          if (m && isRealCalendarDay(m[1])) return { cadence: 'daily', symbol: sym, period: m[1] };
        }
      }
      return null;
    }
  }

  return null;
}

function nextMonth(month: string): string {
  const year = Number(month.slice(0, 4));
  const m = Number(month.slice(5, 7));
  return m === 12 ? `${year + 1}-01` : `${year}-${String(m + 1).padStart(2, '0')}`;
}

function monthsBetween(firstMonth: string, lastMonth: string): string[] {
  const out: string[] = [];
  for (let m = firstMonth; m <= lastMonth; m = nextMonth(m)) {
    out.push(m);
  }
  return out;
}

function monthPrefix(dataset: DatasetSpec, symbol: string): string {
  if (dataset.monthlyFolder === null) throw new Error(`${dataset.id} has no monthly folder`);
  const base = `${dataset.root}/${dataset.monthlyFolder}${symbol}/`;
  return dataset.interval !== null ? `${base}${dataset.interval}/` : base;
}

function dailyFolderPrefix(dataset: DatasetSpec, symbol: string): string {
  if (dataset.dailyFolder === null) throw new Error(`${dataset.id} has no daily folder`);
  const base = `${dataset.root}/${dataset.dailyFolder}${symbol}/`;
  return dataset.interval !== null ? `${base}${dataset.interval}/` : base;
}

function dailyMonthPrefix(dataset: DatasetSpec, symbol: string, month: string): string {
  if (dataset.dailyFolder === null || dataset.interval === null) {
    throw new Error(`${dataset.id} does not support daily month prefixes`);
  }
  return `${dataset.root}/${dataset.dailyFolder}${symbol}/${dataset.interval}/${symbol}-${dataset.interval}-${month}`;
}

// ---------------------------------------------------------------------------
// Concurrency and checksums
// ---------------------------------------------------------------------------

async function forEachWithConcurrency<T>(
  items: readonly T[],
  limit: number,
  worker: (item: T) => Promise<void>
): Promise<void> {
  let cursor = 0;
  async function run(): Promise<void> {
    for (;;) {
      const idx = cursor++;
      if (idx >= items.length) return;
      await worker(items[idx]);
    }
  }
  const count = Math.min(limit, items.length);
  if (count === 0) return;
  await Promise.all(Array.from({ length: count }, run));
}

function parseChecksumText(text: string, expectedFileName: string): string | null {
  const trimmed = text.trim();
  const match = /^([0-9a-fA-F]{64})\s+(\S+)$/.exec(trimmed);
  if (!match) return null;
  if (match[2] !== expectedFileName) return null;
  return match[1].toLowerCase();
}

// ---------------------------------------------------------------------------
// CLI parsing
// ---------------------------------------------------------------------------

type CliArgs =
  | {
      command: 'plan';
      dataset: DatasetId;
      dir: string;
      symbolsFile: string | null;
      fromMonth: string | null;
      toMonth: string;
      dropStressed: number;
      quotesPlanDir: string | null;
      tradesPlanDir: string | null;
    }
  | {
      command: 'fetch';
      dir: string;
      concurrency: number;
      minFreeGb: number;
    }
  | {
      command: 'verify';
      dir: string;
    };

function parseFlags(argv: string[], allowed: readonly string[]): Map<string, string> {
  const allowedSet = new Set(allowed);
  const flags = new Map<string, string>();
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) throw new Error(`Unexpected argument "${arg}"`);
    const name = arg.slice(2);
    if (!allowedSet.has(name)) throw new Error(`Unknown flag "${arg}"`);
    if (flags.has(name)) throw new Error(`Repeated flag "${arg}"`);
    const value = argv[i + 1];
    if (value === undefined || value.startsWith('--')) throw new Error(`Missing value for "${arg}"`);
    flags.set(name, value);
    i++;
  }
  return flags;
}

function parseWholeNumber(raw: string, flag: string, min: number, max: number): number {
  if (!/^\d+$/.test(raw)) throw new Error(`--${flag} must be a whole number from ${min} to ${max}, got "${raw}"`);
  const n = Number(raw);
  if (!Number.isSafeInteger(n) || n < min || n > max) {
    throw new Error(`--${flag} must be a whole number from ${min} to ${max}, got "${raw}"`);
  }
  return n;
}

function parseCli(argv: string[]): CliArgs {
  if (argv.length === 0) throw new Error('Missing subcommand (expected plan, fetch, or verify)');
  const [command, ...rest] = argv;

  if (command === 'plan') {
    const flags = parseFlags(rest, [
      'dataset',
      'dir',
      'symbols',
      'from-month',
      'to-month',
      'drop-stressed',
      'quotes-plan',
      'trades-plan',
    ]);
    const datasetRaw = flags.get('dataset');
    const dir = flags.get('dir');
    if (!datasetRaw) throw new Error('--dataset is required');
    if (!Object.hasOwn(DATASETS, datasetRaw)) throw new Error(`Unknown dataset "${datasetRaw}"`);
    if (!dir) throw new Error('--dir is required');

    const datasetId = datasetRaw as DatasetId;
    const spec = DATASETS[datasetId];
    const symbolsFile = flags.get('symbols') ?? null;

    if (spec.dayList !== null) {
      if (flags.has('from-month') || flags.has('to-month')) {
        throw new Error(`${datasetId} takes its days from the fixed list`);
      }
      const dropStressed = flags.has('drop-stressed')
        ? parseWholeNumber(flags.get('drop-stressed')!, 'drop-stressed', 0, CM1_MAX_DROPPED)
        : 0;
      const quotesPlanDir = flags.get('quotes-plan') ?? null;
      const tradesPlanDir = flags.get('trades-plan') ?? null;

      if (datasetId === 'um-bookticker') {
        if (quotesPlanDir !== null) throw new Error('--quotes-plan is not accepted for um-bookticker');
        if (tradesPlanDir !== null) throw new Error('--trades-plan is not accepted for um-bookticker');
      } else if (datasetId === 'um-aggtrades') {
        if (symbolsFile !== null) throw new Error('--symbols is not accepted for um-aggtrades');
        if (!quotesPlanDir) throw new Error('--quotes-plan is required for um-aggtrades');
        if (tradesPlanDir !== null) throw new Error('--trades-plan is not accepted for um-aggtrades');
      } else if (datasetId === 'spot-aggtrades') {
        if (!symbolsFile) throw new Error('--symbols is required for spot-aggtrades');
        if (!quotesPlanDir) throw new Error('--quotes-plan is required for spot-aggtrades');
        if (!tradesPlanDir) throw new Error('--trades-plan is required for spot-aggtrades');
      }

      return {
        command: 'plan',
        dataset: datasetId,
        dir,
        symbolsFile,
        fromMonth: null,
        toMonth: LAST_MONTH,
        dropStressed,
        quotesPlanDir,
        tradesPlanDir,
      };
    }

    if (flags.has('drop-stressed')) throw new Error(`--drop-stressed is not accepted for ${datasetId}`);
    if (flags.has('quotes-plan')) throw new Error(`--quotes-plan is not accepted for ${datasetId}`);
    if (flags.has('trades-plan')) throw new Error(`--trades-plan is not accepted for ${datasetId}`);

    const fromMonth = flags.get('from-month') ?? null;
    const toMonth = flags.get('to-month') ?? LAST_MONTH;
    if (fromMonth !== null) {
      if (!MONTH_RE.test(fromMonth)) throw new Error(`--from-month must be YYYY-MM, got "${fromMonth}"`);
      assertPeriodAllowed(fromMonth);
    }
    if (!MONTH_RE.test(toMonth)) throw new Error(`--to-month must be YYYY-MM, got "${toMonth}"`);
    assertPeriodAllowed(toMonth);
    if (fromMonth !== null && fromMonth > toMonth) {
      throw new Error(`--from-month ${fromMonth} is after --to-month ${toMonth}`);
    }

    return {
      command: 'plan',
      dataset: datasetId,
      dir,
      symbolsFile,
      fromMonth,
      toMonth,
      dropStressed: 0,
      quotesPlanDir: null,
      tradesPlanDir: null,
    };
  }

  if (command === 'fetch') {
    const flags = parseFlags(rest, ['dir', 'concurrency', 'min-free-gb']);
    const dir = flags.get('dir');
    if (!dir) throw new Error('--dir is required');
    const concurrency = flags.has('concurrency')
      ? parseWholeNumber(flags.get('concurrency')!, 'concurrency', 1, MAX_CONCURRENCY)
      : DEFAULT_CONCURRENCY;
    const minFreeGb = flags.has('min-free-gb')
      ? parseWholeNumber(flags.get('min-free-gb')!, 'min-free-gb', 0, 100_000)
      : DEFAULT_MIN_FREE_GB;
    return { command: 'fetch', dir, concurrency, minFreeGb };
  }

  if (command === 'verify') {
    const flags = parseFlags(rest, ['dir']);
    const dir = flags.get('dir');
    if (!dir) throw new Error('--dir is required');
    return { command: 'verify', dir };
  }

  throw new Error(`Unknown command "${command}"`);
}

// ---------------------------------------------------------------------------
// Subcommand: plan
// ---------------------------------------------------------------------------

function makeTaggedError(tag: string, message: string): Error {
  return Object.assign(new Error(message), { tag });
}

function hasErrorTag(error: unknown, tag: string): boolean {
  return error instanceof Error && (error as { tag?: string }).tag === tag;
}

function extractFolderNames(prefixes: readonly string[], parent: string): string[] {
  const names: string[] = [];
  for (const p of prefixes) {
    if (!p.startsWith(parent) || !p.endsWith('/')) continue;
    const name = p.slice(parent.length, -1);
    if (name.length > 0 && !name.includes('/')) names.push(name);
  }
  return names;
}

function selectZipsFromListing(
  objects: readonly S3Object[],
  dataset: DatasetSpec,
  symbol: string,
  expectedCadence: 'monthly' | 'daily',
  keepPeriod: (period: string) => boolean
): { key: string; size: number; period: string }[] {
  const sizeByKey = new Map<string, number>();
  for (const obj of objects) sizeByKey.set(obj.key, obj.size);

  const kept: { key: string; size: number; period: string }[] = [];
  for (const obj of objects) {
    const parsed = parseDatasetKey(dataset, obj.key);
    if (!parsed || parsed.symbol !== symbol || parsed.cadence !== expectedCadence) continue;
    if (isPeriodAfterEnd(parsed.period)) continue;
    if (isPeriodOutsideDayRange(dataset, parsed.period)) continue;
    if (!keepPeriod(parsed.period)) continue;
    assertDatasetPeriodAllowed(dataset, parsed.period);
    if (!sizeByKey.has(`${obj.key}.CHECKSUM`)) {
      throw makeTaggedError('missing-checksum', `Missing .CHECKSUM sibling for ${obj.key}`);
    }
    kept.push({ key: obj.key, size: obj.size, period: parsed.period });
  }
  return kept;
}

function readSymbolsJson(symbolsFile: string): string[] {
  const parsedJson = JSON.parse(readFileSync(symbolsFile, 'utf8')) as unknown;
  if (!Array.isArray(parsedJson) || !parsedJson.every((s): s is string => typeof s === 'string')) {
    throw new Error(`--symbols file ${symbolsFile} must be a JSON array of strings`);
  }
  for (const sym of parsedJson) {
    if (!isPullSymbol(sym)) {
      throw new Error(`Invalid symbol "${sym}" in ${symbolsFile}`);
    }
  }
  return [...new Set(parsedJson)].sort(compareCodeUnits);
}

function readCm1DepPlan(
  depDir: string,
  expectedDataset: DatasetId,
  expectedDays: readonly string[]
): { plan: PullPlan; sha256: string } {
  let validated: { plan: PullPlan; dataset: DatasetSpec };
  try {
    validated = readAndValidatePlan(depDir);
  } catch (error) {
    throw new Error(`Invalid plan in ${depDir}: ${errorMessage(error)}`);
  }
  if (validated.plan.dataset !== expectedDataset) {
    throw new Error(`Plan in ${depDir} is for ${validated.plan.dataset}, expected ${expectedDataset}`);
  }
  const dl = validated.plan.dayList;
  if (!dl || dl.length !== expectedDays.length || dl.some((d, i) => d !== expectedDays[i])) {
    throw new Error(`Plan in ${depDir} has dayList that does not match --drop-stressed`);
  }
  return {
    plan: validated.plan,
    sha256: sha256File(join(depDir, 'plan.json')),
  };
}

async function runCm1Plan(
  args: Extract<CliArgs, { command: 'plan' }>,
  dataset: DatasetSpec,
  deps: Required<MainDeps>
): Promise<number> {
  const days = cm1Days(args.dropStressed);
  const daySet = new Set(days);

  let quotesPlan: PullPlan | null = null;
  let quotesPlanSha256: string | null = null;
  let tradesPlan: PullPlan | null = null;
  try {
    if (args.quotesPlanDir !== null) {
      ({ plan: quotesPlan, sha256: quotesPlanSha256 } = readCm1DepPlan(args.quotesPlanDir, 'um-bookticker', days));
    }
    if (args.tradesPlanDir !== null) {
      ({ plan: tradesPlan } = readCm1DepPlan(args.tradesPlanDir, 'um-aggtrades', days));
    }
  } catch (error) {
    deps.log(errorMessage(error));
    return 64;
  }

  const listedSet = new Set<string>();
  if (dataset.id !== 'um-aggtrades' && dataset.dailyFolder !== null) {
    const parent = `${dataset.root}/${dataset.dailyFolder}`;
    const names = extractFolderNames(await deps.listPrefixes(parent), parent);
    for (const name of names) {
      if (isPullSymbol(name)) listedSet.add(name);
    }
  }

  const planSymbols: PlanSymbol[] = [];
  const planFiles: PlanFile[] = [];

  if (dataset.id === 'um-bookticker') {
    let selectedSymbols: string[];
    if (args.symbolsFile !== null) {
      try {
        selectedSymbols = readSymbolsJson(args.symbolsFile);
      } catch (error) {
        deps.log(error instanceof SyntaxError ? `Invalid --symbols file ${args.symbolsFile}: ${error.message}` : errorMessage(error));
        return 64;
      }
      for (const sym of selectedSymbols) {
        if (!listedSet.has(sym)) {
          deps.log(`Symbol "${sym}" is not listed under ${dataset.id}`);
          return 64;
        }
      }
    } else {
      selectedSymbols = [...listedSet].sort(compareCodeUnits);
    }

    let checksumError: string | null = null;
    await forEachWithConcurrency(selectedSymbols, DEFAULT_CONCURRENCY, async (sym) => {
      if (checksumError !== null) return;
      try {
        const dailyObjs = await deps.listObjects(dailyFolderPrefix(dataset, sym));
        const kept = selectZipsFromListing(dailyObjs, dataset, sym, 'daily', (d) => daySet.has(d));
        if (kept.length === 0) return;
        planSymbols.push({
          symbol: sym,
          flags: symbolFlags(sym, dataset.market, listedSet),
          files: kept.length,
        });
        for (const f of kept) planFiles.push({ key: f.key, size: f.size });
      } catch (error) {
        if (hasErrorTag(error, 'missing-checksum')) {
          if (checksumError === null) checksumError = errorMessage(error);
          return;
        }
        throw error;
      }
    });

    if (checksumError !== null) {
      deps.log(checksumError);
      return 2;
    }
  } else {
    const wantedBySymbol = new Map<string, string[]>();
    if (dataset.id === 'um-aggtrades') {
      for (const f of quotesPlan!.files) {
        const parsed = parseDatasetKey(DATASETS['um-bookticker'], f.key);
        if (!parsed) throw new Error(`Invalid key in quotes plan: ${f.key}`);
        const list = wantedBySymbol.get(parsed.symbol);
        if (list) list.push(parsed.period);
        else wantedBySymbol.set(parsed.symbol, [parsed.period]);
      }
      for (const list of wantedBySymbol.values()) list.sort(compareCodeUnits);
    } else {
      let selectedSymbols: string[];
      try {
        selectedSymbols = readSymbolsJson(args.symbolsFile!);
      } catch (error) {
        deps.log(error instanceof SyntaxError ? `Invalid --symbols file ${args.symbolsFile}: ${error.message}` : errorMessage(error));
        return 64;
      }
      for (const sym of selectedSymbols) {
        wantedBySymbol.set(sym, days);
      }
    }

    const wantedSymbols = [...wantedBySymbol.keys()].sort(compareCodeUnits);
    const missingPairs: { symbol: string; day: string }[] = [];
    let totalWantedPairs = 0;
    for (const list of wantedBySymbol.values()) totalWantedPairs += list.length;

    await forEachWithConcurrency(wantedSymbols, DEFAULT_CONCURRENCY, async (sym) => {
      const wantedDays = wantedBySymbol.get(sym)!;
      const dailyObjs = await deps.listObjects(dailyFolderPrefix(dataset, sym));
      const sizeByKey = new Map<string, number>();
      for (const obj of dailyObjs) sizeByKey.set(obj.key, obj.size);

      const symFiles: PlanFile[] = [];
      for (const day of wantedDays) {
        const key = dailyFileKey(dataset, sym, day);
        const size = sizeByKey.get(key);
        if (size === undefined || !sizeByKey.has(`${key}.CHECKSUM`)) {
          missingPairs.push({ symbol: sym, day });
        } else {
          symFiles.push({ key, size });
        }
      }
      if (symFiles.length > 0) {
        planSymbols.push({
          symbol: sym,
          flags: symbolFlags(sym, dataset.market, listedSet),
          files: symFiles.length,
        });
        for (const f of symFiles) planFiles.push(f);
      }
    });

    if (missingPairs.length > 0) {
      missingPairs.sort((a, b) => compareCodeUnits(a.symbol, b.symbol) || compareCodeUnits(a.day, b.day));
      for (const p of missingPairs) {
        deps.log(`missing pair: ${p.symbol} ${p.day}`);
      }
      deps.log(`${dataset.id}: ${missingPairs.length} of ${totalWantedPairs} pairs missing, no plan written`);
      return 2;
    }
  }

  planSymbols.sort((a, b) => compareCodeUnits(a.symbol, b.symbol));
  planFiles.sort((a, b) => compareCodeUnits(a.key, b.key));

  const totalBytes = planFiles.reduce((sum, f) => sum + f.size, 0);
  const sumBytes = totalBytes + (quotesPlan?.totals.bytes ?? 0) + (tradesPlan?.totals.bytes ?? 0);
  const planCount = 1 + (quotesPlan !== null ? 1 : 0) + (tradesPlan !== null ? 1 : 0);
  if (sumBytes > CM1_CAP_BYTES) {
    deps.log(`cap: ${sumBytes} bytes over ${CM1_CAP_BYTES} with ${args.dropStressed} stressed days dropped, no plan written`);
    return 2;
  }

  const probeKey = dailyFileKey(dataset, CM1_PROBE_SYMBOL, CM1_PROBE_DAY);
  if (!planFiles.some((f) => f.key === probeKey)) {
    deps.log(`probe file is not in the plan: ${probeKey}`);
    return 2;
  }

  mkdirSync(args.dir, { recursive: true });
  const probeZipPath = join(args.dir, 'zips', ...probeKey.split('/'));
  let probeBytes: number;
  let probeSha: string;
  let probeScan: RowScan;
  try {
    await downloadVerifiedFile(args.dir, dataset, probeKey, DEFAULT_MIN_FREE_GB * 1e9, deps, { diskFull: false });
    probeBytes = statSync(probeZipPath).size;
    probeSha = sha256File(probeZipPath);
    probeScan = await scanZipRows(probeZipPath, dataset.rows!, Date.parse(`${CM1_PROBE_DAY}T00:00:00Z`));
    if (probeScan.rows === 0) {
      throw new Error(`0 valid rows in ${probeKey}`);
    }
  } catch (error) {
    if (hasErrorTag(error, 'disk-full')) {
      deps.log(errorMessage(error));
    }
    deps.log(`probe failed: ${errorMessage(error)}`);
    return 2;
  }

  const rawRev = process.env.PULL_REV?.trim();
  const nowValue = deps.now();
  const createdAt = (nowValue instanceof Date ? nowValue : new Date(nowValue)).toISOString();

  const plan: PullPlan = {
    schema: 1,
    dataset: dataset.id,
    fromMonth: null,
    toMonth: LAST_MONTH,
    historyEnd: '2026-11-01T00:00:00Z',
    dayList: days,
    droppedStressed: args.dropStressed,
    ...(dataset.id === 'um-aggtrades'
      ? { pairsFrom: { planSha256: quotesPlanSha256!, files: quotesPlan!.files.length } }
      : {}),
    createdAt,
    rev: rawRev ? rawRev : null,
    symbols: planSymbols,
    files: planFiles,
    totals: {
      symbols: planSymbols.length,
      files: planFiles.length,
      bytes: totalBytes,
    },
  };

  writeFileSync(join(args.dir, 'plan.json'), `${JSON.stringify(plan, null, 2)}\n`, 'utf8');

  const dayStats = new Map<string, { files: number; bytes: number }>();
  for (const day of days) dayStats.set(day, { files: 0, bytes: 0 });
  for (const f of planFiles) {
    const day = parseDatasetKey(dataset, f.key)!.period;
    const entry = dayStats.get(day)!;
    entry.files++;
    entry.bytes += f.size;
  }
  for (const day of days) {
    const stat = dayStats.get(day)!;
    deps.log(`day ${day}: ${stat.files} files, ${stat.bytes} bytes`);
  }
  deps.log(`probe ${dataset.id}: ${probeKey} bytes=${probeBytes} sha256=${probeSha} matches CHECKSUM`);
  deps.log(
    `probe ${dataset.id}: header=${probeScan.header ?? 'none'} fields=${probeScan.firstRowFields ?? 'none'} rows=${probeScan.rows} badRows=${probeScan.badRows} rowsOutsideDay=${probeScan.rowsOutsideDay}`
  );
  deps.log(`plan ${dataset.id}: ${plan.totals.symbols} symbols, ${plan.totals.files} files, ${(totalBytes / 1e9).toFixed(2)} GB`);
  deps.log(`cap: ${sumBytes} of ${CM1_CAP_BYTES} bytes in ${planCount} plans`);
  return 0;
}

async function runPlan(
  args: Extract<CliArgs, { command: 'plan' }>,
  deps: Required<MainDeps>
): Promise<number> {
  const planPath = join(args.dir, 'plan.json');
  if (existsSync(planPath)) {
    deps.log(`Refusing to overwrite existing plan at ${planPath}`);
    return 64;
  }

  const dataset = DATASETS[args.dataset];
  if (dataset.dayList !== null) {
    return runCm1Plan(args, dataset, deps);
  }

  // List available symbols from monthly and/or daily root folders.
  const listedSet = new Set<string>();
  const prefixCalls: Promise<string[]>[] = [];
  if (dataset.monthlyFolder !== null) {
    const parent = `${dataset.root}/${dataset.monthlyFolder}`;
    prefixCalls.push(deps.listPrefixes(parent).then((ps) => extractFolderNames(ps, parent)));
  }
  if (dataset.dailyFolder !== null) {
    const parent = `${dataset.root}/${dataset.dailyFolder}`;
    prefixCalls.push(deps.listPrefixes(parent).then((ps) => extractFolderNames(ps, parent)));
  }
  for (const names of await Promise.all(prefixCalls)) {
    for (const name of names) {
      if (isPullSymbol(name)) listedSet.add(name);
    }
  }

  let selectedSymbols: string[];
  if (args.symbolsFile !== null) {
    let parsedJson: unknown;
    try {
      parsedJson = JSON.parse(readFileSync(args.symbolsFile, 'utf8'));
    } catch (error) {
      deps.log(`Invalid --symbols file ${args.symbolsFile}: ${errorMessage(error)}`);
      return 64;
    }
    if (!Array.isArray(parsedJson) || !parsedJson.every((s): s is string => typeof s === 'string')) {
      deps.log(`--symbols file ${args.symbolsFile} must be a JSON array of strings`);
      return 64;
    }
    for (const sym of parsedJson) {
      if (!isPullSymbol(sym)) {
        deps.log(`Invalid symbol "${sym}" in ${args.symbolsFile}`);
        return 64;
      }
      if (!listedSet.has(sym)) {
        deps.log(`Symbol "${sym}" is not listed under ${dataset.id}`);
        return 64;
      }
    }
    selectedSymbols = [...new Set(parsedJson)].sort(compareCodeUnits);
  } else {
    selectedSymbols = [...listedSet].sort(compareCodeUnits);
  }

  const inMonthRange = (month: string): boolean =>
    month <= args.toMonth && (args.fromMonth === null || month >= args.fromMonth);

  const planSymbols: PlanSymbol[] = [];
  const planFiles: PlanFile[] = [];
  let checksumError: string | null = null;

  await forEachWithConcurrency(selectedSymbols, DEFAULT_CONCURRENCY, async (sym) => {
    if (checksumError !== null) return;
    try {
      const symFiles: PlanFile[] = [];

      if (dataset.monthlyFolder !== null) {
        const monthlyObjects = await deps.listObjects(monthPrefix(dataset, sym));
        const allMonthlyAllowed = selectZipsFromListing(monthlyObjects, dataset, sym, 'monthly', () => true);
        const monthlyMonths = allMonthlyAllowed.map((f) => f.period).sort(compareCodeUnits);

        for (const f of allMonthlyAllowed) {
          if (inMonthRange(f.period)) symFiles.push({ key: f.key, size: f.size });
        }

        if (dataset.dailyFolder !== null) {
          if (monthlyMonths.length > 0) {
            const monthlyMonthSet = new Set(monthlyMonths);
            const firstMonthly = monthlyMonths[0];
            const lastMonthly = monthlyMonths[monthlyMonths.length - 1];

            // Interior missing months between first and last listed monthly month (within from..to)
            const spanStart = args.fromMonth !== null && args.fromMonth > firstMonthly ? args.fromMonth : firstMonthly;
            const spanEnd = args.toMonth < lastMonthly ? args.toMonth : lastMonthly;
            if (spanStart <= spanEnd) {
              for (const m of monthsBetween(spanStart, spanEnd)) {
                if (monthlyMonthSet.has(m)) continue;
                const dailyObjs = await deps.listObjects(dailyMonthPrefix(dataset, sym, m));
                for (const f of selectZipsFromListing(dailyObjs, dataset, sym, 'daily', (d) => inMonthRange(d.slice(0, 7)))) {
                  symFiles.push({ key: f.key, size: f.size });
                }
              }
            }

            // Trailing months after the last monthly month up to --to-month
            for (let m = nextMonth(lastMonthly); m <= args.toMonth; m = nextMonth(m)) {
              const dailyObjs = await deps.listObjects(dailyMonthPrefix(dataset, sym, m));
              const allMonthDaily = selectZipsFromListing(dailyObjs, dataset, sym, 'daily', () => true);
              if (allMonthDaily.length === 0) break;
              for (const f of allMonthDaily) {
                if (inMonthRange(f.period.slice(0, 7))) symFiles.push({ key: f.key, size: f.size });
              }
            }
          } else {
            // No monthly files at all: list the symbol's whole daily folder
            const dailyObjs = await deps.listObjects(dailyFolderPrefix(dataset, sym));
            for (const f of selectZipsFromListing(dailyObjs, dataset, sym, 'daily', (d) => inMonthRange(d.slice(0, 7)))) {
              symFiles.push({ key: f.key, size: f.size });
            }
          }
        }
      } else if (dataset.dailyFolder !== null) {
        const dailyObjs = await deps.listObjects(dailyFolderPrefix(dataset, sym));
        for (const f of selectZipsFromListing(dailyObjs, dataset, sym, 'daily', (d) => inMonthRange(d.slice(0, 7)))) {
          symFiles.push({ key: f.key, size: f.size });
        }
      }

      planSymbols.push({
        symbol: sym,
        flags: symbolFlags(sym, dataset.market, listedSet),
        files: symFiles.length,
      });
      for (const f of symFiles) planFiles.push(f);
    } catch (error) {
      if (hasErrorTag(error, 'missing-checksum')) {
        if (checksumError === null) checksumError = errorMessage(error);
        return;
      }
      throw error;
    }
  });

  if (checksumError !== null) {
    deps.log(checksumError);
    return 2;
  }

  planSymbols.sort((a, b) => compareCodeUnits(a.symbol, b.symbol));
  planFiles.sort((a, b) => compareCodeUnits(a.key, b.key));

  const totalBytes = planFiles.reduce((sum, f) => sum + f.size, 0);
  const rawRev = process.env.PULL_REV?.trim();
  const nowValue = deps.now();
  const createdAt = (nowValue instanceof Date ? nowValue : new Date(nowValue)).toISOString();

  const plan: PullPlan = {
    schema: 1,
    dataset: dataset.id,
    fromMonth: args.fromMonth,
    toMonth: args.toMonth,
    historyEnd: '2026-11-01T00:00:00Z',
    ...(dataset.dayRange !== null ? { dayRange: { ...dataset.dayRange } } : {}),
    createdAt,
    rev: rawRev ? rawRev : null,
    symbols: planSymbols,
    files: planFiles,
    totals: {
      symbols: planSymbols.length,
      files: planFiles.length,
      bytes: totalBytes,
    },
  };

  mkdirSync(args.dir, { recursive: true });
  writeFileSync(planPath, `${JSON.stringify(plan, null, 2)}\n`, 'utf8');
  deps.log(`plan ${dataset.id}: ${plan.totals.symbols} symbols, ${plan.totals.files} files, ${(totalBytes / 1e9).toFixed(2)} GB`);
  return 0;
}

// ---------------------------------------------------------------------------
// Plan validation & file walking
// ---------------------------------------------------------------------------

function readAndValidatePlan(dir: string): { plan: PullPlan; dataset: DatasetSpec } {
  const planPath = join(dir, 'plan.json');
  if (!existsSync(planPath)) throw new Error(`Missing plan.json in ${dir}`);
  const raw = JSON.parse(readFileSync(planPath, 'utf8')) as unknown;
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    throw new Error('plan.json must be a JSON object');
  }
  const rec = raw as Record<string, unknown>;
  if (rec.schema !== 1) throw new Error(`Unsupported plan schema: ${String(rec.schema)}`);
  if (typeof rec.dataset !== 'string' || !Object.hasOwn(DATASETS, rec.dataset)) {
    throw new Error(`Invalid dataset in plan.json: ${String(rec.dataset)}`);
  }
  const dataset = DATASETS[rec.dataset as DatasetId];
  if (dataset.dayRange !== null) {
    const dr = rec.dayRange;
    if (
      typeof dr !== 'object' ||
      dr === null ||
      Array.isArray(dr) ||
      (dr as Record<string, unknown>).first !== dataset.dayRange.first ||
      (dr as Record<string, unknown>).last !== dataset.dayRange.last
    ) {
      throw new Error(`plan.json dayRange does not match dataset ${dataset.id}`);
    }
  } else if (Object.hasOwn(rec, 'dayRange')) {
    throw new Error(`plan.json carries a dayRange that dataset ${dataset.id} does not have`);
  }
  let planDaySet: ReadonlySet<string> | null = null;
  if (dataset.dayList !== null) {
    const dropped = rec.droppedStressed;
    const dl = rec.dayList;
    if (
      typeof dropped !== 'number' ||
      !Number.isSafeInteger(dropped) ||
      dropped < 0 ||
      dropped > CM1_MAX_DROPPED ||
      !Array.isArray(dl)
    ) {
      throw new Error(`plan.json dayList does not match dataset ${dataset.id}`);
    }
    const expectedDays = cm1Days(dropped);
    if (dl.length !== expectedDays.length || dl.some((d, i) => d !== expectedDays[i])) {
      throw new Error(`plan.json dayList does not match dataset ${dataset.id}`);
    }
    if (rec.fromMonth !== null) {
      throw new Error(`plan.json dayList does not match dataset ${dataset.id}`);
    }
    if (dataset.id !== 'um-aggtrades' && Object.hasOwn(rec, 'pairsFrom')) {
      throw new Error(`plan.json carries a pairsFrom that dataset ${dataset.id} does not have`);
    }
    planDaySet = new Set(expectedDays);
  } else if (
    Object.hasOwn(rec, 'dayList') ||
    Object.hasOwn(rec, 'droppedStressed') ||
    Object.hasOwn(rec, 'pairsFrom')
  ) {
    throw new Error(`plan.json carries CM1 fields that dataset ${dataset.id} does not have`);
  }
  const rawToMonth = rec.toMonth;
  const rawFromMonth = rec.fromMonth;
  if (!isAllowedMonthString(rawToMonth)) {
    throw new Error('plan.json has an invalid month window');
  }
  if (rawFromMonth !== null && (!isAllowedMonthString(rawFromMonth) || rawFromMonth > rawToMonth)) {
    throw new Error('plan.json has an invalid month window');
  }
  const planWindow: PlanWindow = {
    fromMonth: rawFromMonth,
    toMonth: rawToMonth,
    ...(planDaySet !== null ? { dayList: [...planDaySet] } : {}),
  };
  if (!Array.isArray(rec.symbols) || !Array.isArray(rec.files)) {
    throw new Error('plan.json must contain symbols and files arrays');
  }

  for (const symEntry of rec.symbols) {
    if (typeof symEntry !== 'object' || symEntry === null) throw new Error('Invalid symbol entry in plan.json');
    const s = (symEntry as Record<string, unknown>).symbol;
    if (typeof s !== 'string' || !isPullSymbol(s)) throw new Error(`Invalid symbol in plan.json: ${String(s)}`);
  }

  for (const fileEntry of rec.files) {
    if (typeof fileEntry !== 'object' || fileEntry === null) throw new Error('Invalid file entry in plan.json');
    const f = fileEntry as Record<string, unknown>;
    if (typeof f.key !== 'string' || typeof f.size !== 'number' || !Number.isFinite(f.size) || f.size < 0) {
      throw new Error(`Invalid file entry in plan.json: ${JSON.stringify(fileEntry)}`);
    }
    const parsed = parseDatasetKey(dataset, f.key);
    if (!parsed) throw new Error(`Planned key does not match dataset ${dataset.id}: ${f.key}`);
    assertDatasetPeriodAllowed(dataset, parsed.period);
    if (planDaySet !== null && !planDaySet.has(parsed.period)) {
      throw new Error(`Planned key is outside the plan's day list: ${f.key}`);
    }
    if (!isPeriodInPlanWindow(planWindow, parsed.period)) {
      throw new Error(`Planned key is outside the plan's month window: ${f.key}`);
    }
  }

  return { plan: raw as PullPlan, dataset };
}

function walkFilesRelative(rootDir: string): string[] {
  const out: string[] = [];
  if (!existsSync(rootDir)) return out;
  const visit = (currentDir: string, relPrefix: string): void => {
    const entries = readdirSync(currentDir, { withFileTypes: true }).sort((a, b) =>
      compareCodeUnits(a.name, b.name)
    );
    for (const entry of entries) {
      const rel = relPrefix === '' ? entry.name : `${relPrefix}/${entry.name}`;
      const full = join(currentDir, entry.name);
      if (entry.isDirectory()) visit(full, rel);
      else if (entry.isFile()) out.push(rel);
      else throw new Error(`Not a regular file or folder under the pull folder: ${rel}`);
    }
  };
  visit(rootDir, '');
  return out.sort(compareCodeUnits);
}

function removeLeftoverTmpsAndSums(dir: string, allRelFiles?: readonly string[]): void {
  const sumsPath = join(dir, 'SHA256SUMS');
  if (existsSync(sumsPath)) unlinkSync(sumsPath);
  const files = allRelFiles ?? walkFilesRelative(dir);
  for (const rel of files) {
    if (rel.endsWith('.tmp')) unlinkSync(join(dir, ...rel.split('/')));
  }
}

// ---------------------------------------------------------------------------
// Downloading
// ---------------------------------------------------------------------------

function archiveObjectUrl(key: string): string {
  const baseUrl = (process.env.BINANCE_ARCHIVE_URL || 'https://data.binance.vision').replace(/\/+$/, '');
  const encodedKey = key
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/');
  return `${baseUrl}/${encodedKey}`;
}

function httpStatusError(status: number, url: string): Error {
  if (status >= 300 && status < 400) {
    return makeTaggedError('non-retryable-http', `HTTP ${status} redirect refused for ${url}`);
  }
  if (status !== 429 && status < 500) {
    return makeTaggedError('non-retryable-http', `HTTP ${status} for ${url}`);
  }
  return new Error(`HTTP ${status} for ${url}`);
}

async function withHttpRetry<T>(url: string, deps: Required<MainDeps>, attemptFn: () => Promise<T>): Promise<T> {
  let lastError: unknown = null;
  // One attempt per wait, then a last one with nothing after it.
  for (const waitMs of [...RETRY_WAITS_MS, null]) {
    try {
      return await attemptFn();
    } catch (error) {
      if (hasErrorTag(error, 'non-retryable-http')) throw error;
      lastError = error;
    }
    if (waitMs !== null) await deps.sleep(waitMs);
  }
  throw lastError instanceof Error ? lastError : new Error(`Failed to fetch ${url}`);
}

async function fetchBufferWithRetry(url: string, deps: Required<MainDeps>): Promise<Buffer> {
  return withHttpRetry(url, deps, async () => {
    const res = await deps.fetchFn(url, { signal: AbortSignal.timeout(FETCH_TIMEOUT_MS), redirect: 'manual' });
    if (res.ok) return Buffer.from(await res.arrayBuffer());
    await res.body?.cancel().catch(() => undefined);
    throw httpStatusError(res.status, url);
  });
}

export const STREAM_IDLE_MS = 60_000;

function writeAllSync(fd: number, chunk: Uint8Array): void {
  let offset = 0;
  while (offset < chunk.byteLength) {
    offset += writeSync(fd, chunk, offset, chunk.byteLength - offset);
  }
}

/** Streams `zipUrl` directly to `zipPath` via `.tmp`, verifying SHA-256 and aborting stalled attempts. */
export async function downloadZipStreamed(
  zipUrl: string,
  zipPath: string,
  expectedSha256: string,
  deps: Required<MainDeps>,
  idleMs: number = STREAM_IDLE_MS
): Promise<'ok' | 'mismatch'> {
  const tmpPath = `${zipPath}.tmp`;
  const expected = expectedSha256.toLowerCase();

  try {
    return await withHttpRetry(zipUrl, deps, async () => {
      const controller = new AbortController();
      let timer: ReturnType<typeof setTimeout> | undefined;
      const abortError = (): Error => {
        const err = new Error(`Stream idle timeout after ${idleMs}ms for ${zipUrl}`);
        err.name = 'AbortError';
        return err;
      };
      let onAbort: (() => void) | null = null;
      const abortPromise = new Promise<never>((_resolve, reject) => {
        onAbort = (): void => reject(abortError());
        controller.signal.addEventListener('abort', onAbort, { once: true });
      });
      // Prevent unhandled rejection if abort fires during cleanup.
      abortPromise.catch(() => undefined);

      const arm = (): void => {
        if (timer !== undefined) clearTimeout(timer);
        timer = setTimeout(() => controller.abort(), idleMs);
      };

      let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
      let fd: number | null = null;

      try {
        arm();
        const res = await Promise.race([
          deps.fetchFn(zipUrl, { signal: controller.signal, redirect: 'manual' }),
          abortPromise,
        ]);
        if (!res.ok) {
          await res.body?.cancel().catch(() => undefined);
          throw httpStatusError(res.status, zipUrl);
        }
        if (!res.body) {
          throw new Error(`Response returned no body for ${zipUrl}`);
        }

        mkdirSync(dirname(zipPath), { recursive: true });
        fd = openSync(tmpPath, 'w');
        const hash = createHash('sha256');
        reader = res.body.getReader();

        for (;;) {
          const { done, value } = await Promise.race([reader.read(), abortPromise]);
          if (controller.signal.aborted) throw abortError();
          if (done) break;
          if (value.byteLength > 0) {
            writeAllSync(fd, value);
            hash.update(value);
          }
          arm();
        }

        closeSync(fd);
        fd = null;

        const actual = hash.digest('hex');
        if (actual !== expected) {
          unlinkIfExists(tmpPath);
          return 'mismatch';
        }
        renameSync(tmpPath, zipPath);
        return 'ok';
      } catch (error) {
        if (reader) reader.cancel().catch(() => undefined);
        if (fd !== null) {
          try {
            closeSync(fd);
          } catch {
            // Ignore close errors while cleaning up a failed attempt.
          }
          fd = null;
        }
        unlinkIfExists(tmpPath);
        throw error;
      } finally {
        if (timer !== undefined) clearTimeout(timer);
        if (onAbort !== null) controller.signal.removeEventListener('abort', onAbort);
      }
    });
  } catch (error) {
    unlinkIfExists(tmpPath);
    throw error;
  }
}

function isZipVerifiedOnDisk(zipPath: string, checksumPath: string): boolean {
  if (!existsSync(zipPath) || !existsSync(checksumPath)) return false;
  const expected = parseChecksumText(readFileSync(checksumPath, 'utf8'), basename(zipPath));
  if (expected === null) return false;
  return sha256File(zipPath) === expected;
}

function writeAtomic(targetPath: string, data: Buffer): void {
  const tmpPath = `${targetPath}.tmp`;
  try {
    writeFileSync(tmpPath, data);
    renameSync(tmpPath, targetPath);
  } catch (error) {
    if (existsSync(tmpPath)) unlinkSync(tmpPath);
    throw error;
  }
}

function unlinkIfExists(filePath: string): void {
  if (existsSync(filePath)) unlinkSync(filePath);
}

async function downloadVerifiedFile(
  dir: string,
  dataset: DatasetSpec,
  key: string,
  minFreeBytes: number,
  deps: Required<MainDeps>,
  abortState: { diskFull: boolean }
): Promise<'skipped' | 'downloaded'> {
  const parsed = parseDatasetKey(dataset, key);
  if (!parsed) throw new Error(`Invalid dataset key: ${key}`);
  assertDatasetPeriodAllowed(dataset, parsed.period);

  const zipPath = join(dir, 'zips', ...key.split('/'));
  const checksumPath = `${zipPath}.CHECKSUM`;

  if (isZipVerifiedOnDisk(zipPath, checksumPath)) return 'skipped';

  if (abortState.diskFull) throw makeTaggedError('disk-full', 'Disk guard triggered');
  const currentFree = deps.freeBytes(dir);
  if (currentFree < minFreeBytes) {
    abortState.diskFull = true;
    throw makeTaggedError('disk-full', `disk guard: free=${currentFree} bytes below floor=${minFreeBytes} bytes`);
  }

  const zipUrl = archiveObjectUrl(key);
  const checksumUrl = `${zipUrl}.CHECKSUM`;
  const zipFileName = basename(key);

  const streamed = dataset.rows !== null;
  let lastChecksumError: Error | null = null;
  for (let fullAttempt = 0; fullAttempt < 2; fullAttempt++) {
    try {
      const checksumBuf = await fetchBufferWithRetry(checksumUrl, deps);
      const expectedSha = parseChecksumText(checksumBuf.toString('utf8'), zipFileName);
      if (expectedSha === null) {
        lastChecksumError = new Error(`Malformed .CHECKSUM for ${key}`);
        continue;
      }

      if (streamed) {
        const result = await downloadZipStreamed(zipUrl, zipPath, expectedSha, deps);
        if (result === 'mismatch') {
          lastChecksumError = new Error(`Checksum mismatch for ${key}: expected ${expectedSha}`);
          continue;
        }
        writeAtomic(checksumPath, checksumBuf);
        return 'downloaded';
      }

      const zipBuf = await fetchBufferWithRetry(zipUrl, deps);
      const actualSha = sha256Hex(zipBuf);
      if (actualSha !== expectedSha) {
        lastChecksumError = new Error(`Checksum mismatch for ${key}: expected ${expectedSha}, got ${actualSha}`);
        continue;
      }

      mkdirSync(dirname(zipPath), { recursive: true });
      writeAtomic(checksumPath, checksumBuf);
      writeAtomic(zipPath, zipBuf);
      return 'downloaded';
    } catch (error) {
      unlinkIfExists(`${checksumPath}.tmp`);
      unlinkIfExists(`${zipPath}.tmp`);
      unlinkIfExists(checksumPath);
      unlinkIfExists(zipPath);
      throw error;
    }
  }

  unlinkIfExists(`${checksumPath}.tmp`);
  unlinkIfExists(`${zipPath}.tmp`);
  unlinkIfExists(checksumPath);
  unlinkIfExists(zipPath);
  throw lastChecksumError ?? new Error(`Checksum verification failed for ${key}`);
}

// ---------------------------------------------------------------------------
// CSV reading & report generation (manifest.jsonl + gaps.json)
// ---------------------------------------------------------------------------

export interface RowLayout {
  timeName: string; // the header name of the time column
  timeIndex: number; // its 0-based position
  fieldCount: number; // the number of fields of every row
}

export interface RowScan {
  header: string | null; // the header row as it stands in the file, or null when the file has none
  firstRowFields: number | null; // the field count of the first data row, good or bad, or null when there is none
  rows: number; // data rows with the right field count and a valid time
  badRows: number; // every other data row
  firstTime: number | null; // the smallest and the largest valid time, in epoch ms
  lastTime: number | null;
  rowsAfterEnd: number; // valid rows at or after HISTORY_END_MS
  rowsOutsideDay: number; // valid rows before dayStartMs or at or after dayStartMs + 86,400,000
}

function parse13DigitMs(line: string, start: number, end: number): number | null {
  if (end - start !== 13) return null;
  let value = 0;
  for (let i = start; i < end; i++) {
    const code = line.charCodeAt(i);
    if (code < 48 || code > 57) return null;
    value = value * 10 + (code - 48);
  }
  return value;
}

/** Streams a zip CSV line-by-line and scans rows for field count, time bounds, and out-of-range counts. */
export async function scanZipRows(zipPath: string, layout: RowLayout, dayStartMs: number): Promise<RowScan> {
  const dayEndMs = dayStartMs + DAY_MS;
  let firstLine = true;
  let header: string | null = null;
  let firstRowFields: number | null = null;
  let rows = 0;
  let badRows = 0;
  let firstTime: number | null = null;
  let lastTime: number | null = null;
  let rowsAfterEnd = 0;
  let rowsOutsideDay = 0;

  await streamZipFileCsvLines(zipPath, (line: string): void => {
    if (firstLine) {
      firstLine = false;
      if (looksLikeHeader(line)) {
        const headerFields = line.split(',').map((f) => f.trim());
        if (headerFields.length !== layout.fieldCount || headerFields[layout.timeIndex] !== layout.timeName) {
          throw new Error(`Unexpected header in ${basename(zipPath)}: ${line}`);
        }
        header = line;
        return;
      }
    }

    let fieldCount = 0;
    let timeStart = -1;
    let timeEnd = -1;
    let from = 0;
    for (;;) {
      const comma = line.indexOf(',', from);
      const end = comma === -1 ? line.length : comma;
      if (fieldCount === layout.timeIndex) {
        timeStart = from;
        timeEnd = end;
      }
      fieldCount++;
      if (comma === -1) break;
      from = comma + 1;
    }

    if (firstRowFields === null) firstRowFields = fieldCount;

    const time = fieldCount === layout.fieldCount ? parse13DigitMs(line, timeStart, timeEnd) : null;
    if (time === null) {
      badRows++;
      return;
    }

    rows++;
    if (firstTime === null || time < firstTime) firstTime = time;
    if (lastTime === null || time > lastTime) lastTime = time;
    if (time >= HISTORY_END_MS) rowsAfterEnd++;
    if (time < dayStartMs || time >= dayEndMs) rowsOutsideDay++;
  });

  return {
    header,
    firstRowFields,
    rows,
    badRows,
    firstTime,
    lastTime,
    rowsAfterEnd,
    rowsOutsideDay,
  };
}

function iterateZipCsvRows(
  zipPath: string,
  onRow: (time: number, line: string, fields: string[]) => void,
  onBadRow: () => void
): void {
  const zipBuf = readFileSync(zipPath);
  const entry = readSingleZipEntry(zipBuf);
  const lines = entry.data.toString('utf8').split('\n');
  let firstNonBlank = true;
  for (const raw of lines) {
    const line = raw.trim();
    if (line === '') continue;
    if (firstNonBlank) {
      firstNonBlank = false;
      if (looksLikeHeader(line)) continue;
    }
    const fields = line.split(',');
    const time = parseArchiveTimestamp(fields[0] ?? '');
    if (!Number.isFinite(time)) {
      onBadRow();
      continue;
    }
    onRow(time, line, fields);
  }
}

function findDeficientUtcDays(zipPath: string, month: string, intervalMs: number): string[] {
  const year = Number(month.slice(0, 4));
  const m = Number(month.slice(5, 7));
  const monthStart = Date.UTC(year, m - 1, 1);
  const nextMonthStart = Date.UTC(year, m, 1);
  const dayCount = Math.round((nextMonthStart - monthStart) / DAY_MS);
  const expectedPerDay = DAY_MS / intervalMs;

  const daySets = Array.from({ length: dayCount }, () => new Set<number>());
  iterateZipCsvRows(
    zipPath,
    (time) => {
      if (time >= monthStart && time < nextMonthStart) {
        const dayIndex = Math.floor((time - monthStart) / DAY_MS);
        daySets[dayIndex].add(time);
      }
    },
    () => undefined
  );

  const deficient: string[] = [];
  for (let d = 0; d < dayCount; d++) {
    if (daySets[d].size < expectedPerDay) {
      deficient.push(new Date(monthStart + d * DAY_MS).toISOString().slice(0, 10));
    }
  }
  return deficient;
}

function computeGridGaps(sortedTimes: readonly number[], step: number): {
  missingSteps: number;
  gapRanges: [number, number][];
} {
  let missingSteps = 0;
  const gapRanges: [number, number][] = [];
  for (let i = 1; i < sortedTimes.length; i++) {
    const prev = sortedTimes[i - 1];
    const curr = sortedTimes[i];
    const steps = Math.round((curr - prev) / step);
    if (steps > 1) {
      missingSteps += steps - 1;
      if (gapRanges.length < MAX_GAP_RANGES) {
        gapRanges.push([prev + step, curr - step]);
      }
    }
  }
  return { missingSteps, gapRanges };
}

interface ZipInfo {
  key: string;
  zipPath: string;
  cadence: 'monthly' | 'daily';
  symbol: string;
  period: string;
}

function collectDiskZips(
  dir: string,
  dataset: DatasetSpec,
  window: PlanWindow,
  allRelFiles?: readonly string[]
): ZipInfo[] {
  const zipsRoot = join(dir, 'zips');
  const relFiles =
    allRelFiles !== undefined
      ? allRelFiles.filter((rel) => rel.startsWith('zips/')).map((rel) => rel.slice('zips/'.length))
      : walkFilesRelative(zipsRoot);
  const out: ZipInfo[] = [];
  for (const rel of relFiles) {
    if (!rel.endsWith('.zip')) continue;
    const parsed = parseDatasetKey(dataset, rel);
    if (!parsed) throw new Error(`Unexpected zip under zips/: ${rel}`);
    if (isPeriodOutsideDayRange(dataset, parsed.period)) {
      throw new Error(`Zip outside the day range of dataset ${dataset.id} under zips/: ${rel}`);
    }
    if (dataset.dayList !== null && (!window.dayList || !window.dayList.includes(parsed.period))) {
      throw new Error(`Zip outside the day list of dataset ${dataset.id} under zips/: ${rel}`);
    }
    if (!isPeriodInPlanWindow(window, parsed.period)) {
      throw new Error(`Zip outside the plan's month window under zips/: ${rel}`);
    }
    out.push({
      key: rel,
      zipPath: join(zipsRoot, ...rel.split('/')),
      cadence: parsed.cadence,
      symbol: parsed.symbol,
      period: parsed.period,
    });
  }
  return out.sort((a, b) => compareCodeUnits(a.key, b.key));
}

function readZipForManifestAndRows(
  zipInfo: ZipInfo,
  onValidPreEndRow: (time: number, line: string, fields: string[]) => void
): ManifestEntry {
  const zipBuf = readFileSync(zipInfo.zipPath);
  const entry = readSingleZipEntry(zipBuf);
  const lines = entry.data.toString('utf8').split('\n');

  let firstNonBlank = true;
  let rows = 0;
  let badRows = 0;
  let firstTime: number | null = null;
  let lastTime: number | null = null;
  let rowsAfterEnd = 0;

  for (const raw of lines) {
    const line = raw.trim();
    if (line === '') continue;
    if (firstNonBlank) {
      firstNonBlank = false;
      if (looksLikeHeader(line)) continue;
    }
    const fields = line.split(',');
    const time = parseArchiveTimestamp(fields[0] ?? '');
    if (!Number.isFinite(time)) {
      badRows++;
      continue;
    }
    rows++;
    if (firstTime === null || time < firstTime) firstTime = time;
    if (lastTime === null || time > lastTime) lastTime = time;
    if (time >= HISTORY_END_MS) {
      rowsAfterEnd++;
    } else {
      onValidPreEndRow(time, line, fields);
    }
  }

  return {
    key: zipInfo.key,
    symbol: zipInfo.symbol,
    period: zipInfo.period,
    bytes: zipBuf.length,
    sha256: sha256Hex(zipBuf),
    rows,
    badRows,
    firstTime,
    lastTime,
    rowsAfterEnd,
  };
}

function buildReportsFromDisk(
  dir: string,
  dataset: DatasetSpec,
  window: PlanWindow,
  allRelFiles?: readonly string[]
): {
  manifestText: string;
  gapsText: string;
  manifestEntries: ManifestEntry[];
  gapsReport: GapsReport;
} {
  const allZips = collectDiskZips(dir, dataset, window, allRelFiles);
  const bySymbol = new Map<string, ZipInfo[]>();
  for (const z of allZips) {
    const list = bySymbol.get(z.symbol);
    if (list) list.push(z);
    else bySymbol.set(z.symbol, [z]);
  }

  const manifestEntries: ManifestEntry[] = [];
  const symbolGaps: SymbolGapEntry[] = [];
  const sortedSymbols = [...bySymbol.keys()].sort(compareCodeUnits);

  // Process one symbol at a time so memory stays bounded by one symbol's open times.
  for (const sym of sortedSymbols) {
    const symZips = bySymbol.get(sym)!;
    const dailyZips = symZips.filter((z) => z.cadence === 'daily').sort((a, b) => compareCodeUnits(a.period, b.period));
    const monthlyZips = symZips.filter((z) => z.cadence === 'monthly').sort((a, b) => compareCodeUnits(a.period, b.period));

    if (dataset.kind === 'klines') {
      const step = dataset.intervalMs!;
      const seenTimes = new Set<number>();
      let conflicts = 0;

      if (monthlyZips.length > 0 && dailyZips.length > 0) {
        const dailyRows = new Map<number, string>();
        const checkedConflicts = new Set<number>();

        for (const z of dailyZips) {
          manifestEntries.push(
            readZipForManifestAndRows(z, (time, line) => {
              seenTimes.add(time);
              if (!dailyRows.has(time)) dailyRows.set(time, line);
            })
          );
        }

        for (const z of monthlyZips) {
          manifestEntries.push(
            readZipForManifestAndRows(z, (time, line) => {
              seenTimes.add(time);
              const dailyLine = dailyRows.get(time);
              if (dailyLine !== undefined && !checkedConflicts.has(time)) {
                checkedConflicts.add(time);
                if (dailyLine !== line) conflicts++;
              }
            })
          );
        }
      } else {
        for (const z of symZips) {
          manifestEntries.push(
            readZipForManifestAndRows(z, (time) => {
              seenTimes.add(time);
            })
          );
        }
      }

      const sortedTimes = [...seenTimes].sort((a, b) => a - b);
      const { missingSteps, gapRanges } = computeGridGaps(sortedTimes, step);
      symbolGaps.push({
        symbol: sym,
        rows: sortedTimes.length,
        firstTime: sortedTimes.length > 0 ? sortedTimes[0] : null,
        lastTime: sortedTimes.length > 0 ? sortedTimes[sortedTimes.length - 1] : null,
        missingSteps,
        gapRanges,
        dailyFiles: dailyZips.map((z) => z.period),
        conflicts,
      });
    } else if (dataset.kind === 'metrics' || dataset.kind === 'bookdepth') {
      const stepMs = dataset.intervalMs ?? METRICS_STEP_MS;
      const slotFn = dataset.kind === 'bookdepth' ? Math.floor : Math.round;
      const positions = new Set<number>();
      for (const z of symZips) {
        manifestEntries.push(
          readZipForManifestAndRows(z, (time) => {
            positions.add(slotFn(time / stepMs));
          })
        );
      }
      const sortedPos = [...positions].sort((a, b) => a - b);
      let missingSteps = 0;
      const gapRanges: [number, number][] = [];
      for (let i = 1; i < sortedPos.length; i++) {
        const diff = sortedPos[i] - sortedPos[i - 1];
        if (diff > 1) {
          missingSteps += diff - 1;
          if (gapRanges.length < MAX_GAP_RANGES) {
            gapRanges.push([(sortedPos[i - 1] + 1) * stepMs, (sortedPos[i] - 1) * stepMs]);
          }
        }
      }
      symbolGaps.push({
        symbol: sym,
        rows: sortedPos.length,
        firstTime: sortedPos.length > 0 ? sortedPos[0] * stepMs : null,
        lastTime: sortedPos.length > 0 ? sortedPos[sortedPos.length - 1] * stepMs : null,
        missingSteps,
        gapRanges,
        dailyFiles: [],
        conflicts: 0,
      });
    } else {
      // funding
      const hourIntervalMap = new Map<number, number>();
      for (const z of symZips) {
        manifestEntries.push(
          readZipForManifestAndRows(z, (time, _line, fields) => {
            const hourTime = Math.round(time / HOUR_MS) * HOUR_MS;
            if (!hourIntervalMap.has(hourTime)) {
              const rawH = fields[1]?.trim() ?? '';
              const parsedH = rawH === '' ? NaN : Number(rawH);
              const h = Number.isFinite(parsedH) && parsedH > 0 ? parsedH : 8;
              hourIntervalMap.set(hourTime, h);
            }
          })
        );
      }
      const sortedHours = [...hourIntervalMap.keys()].sort((a, b) => a - b);
      let missingSteps = 0;
      const gapRanges: [number, number][] = [];
      for (let i = 1; i < sortedHours.length; i++) {
        const earlier = sortedHours[i - 1];
        const later = sortedHours[i];
        const hMs = hourIntervalMap.get(later)! * HOUR_MS;
        const diff = later - earlier;
        if (diff > hMs) {
          missingSteps += Math.ceil(diff / hMs) - 1;
          if (gapRanges.length < MAX_GAP_RANGES) {
            const rangeStart = earlier + hMs;
            const rangeEnd = Math.max(rangeStart, later - hMs);
            gapRanges.push([rangeStart, rangeEnd]);
          }
        }
      }
      symbolGaps.push({
        symbol: sym,
        rows: sortedHours.length,
        firstTime: sortedHours.length > 0 ? sortedHours[0] : null,
        lastTime: sortedHours.length > 0 ? sortedHours[sortedHours.length - 1] : null,
        missingSteps,
        gapRanges,
        dailyFiles: [],
        conflicts: 0,
      });
    }
  }

  manifestEntries.sort((a, b) => compareCodeUnits(a.key, b.key));
  const manifestText = manifestEntries.map((e) => JSON.stringify(e)).join('\n') + (manifestEntries.length > 0 ? '\n' : '');
  const gapsReport: GapsReport = { dataset: dataset.id, symbols: symbolGaps };
  const gapsText = `${JSON.stringify(gapsReport, null, 2)}\n`;

  return { manifestText, gapsText, manifestEntries, gapsReport };
}

async function buildStreamedReportsFromDisk(
  dir: string,
  dataset: DatasetSpec,
  window: PlanWindow,
  allRelFiles?: readonly string[],
  log?: (msg: string) => void
): Promise<{
  manifestText: string;
  gapsText: string;
  manifestEntries: ManifestEntry[];
  gapsReport: GapsReport;
}> {
  const layout = dataset.rows;
  if (layout === null) throw new Error(`Dataset ${dataset.id} has no row layout`);
  const allZips = collectDiskZips(dir, dataset, window, allRelFiles);
  const manifestEntries: ManifestEntry[] = [];
  const bySymbol = new Map<string, ManifestEntry[]>();

  for (let i = 0; i < allZips.length; i++) {
    const z = allZips[i];
    const dayStartMs = Date.parse(`${z.period}T00:00:00Z`);
    let scan: RowScan;
    try {
      scan = await scanZipRows(z.zipPath, layout, dayStartMs);
    } catch (error) {
      throw new Error(`${z.key}: ${errorMessage(error)}`);
    }
    const entry: ManifestEntry = {
      key: z.key,
      symbol: z.symbol,
      period: z.period,
      bytes: statSync(z.zipPath).size,
      sha256: sha256File(z.zipPath),
      rows: scan.rows,
      badRows: scan.badRows,
      firstTime: scan.firstTime,
      lastTime: scan.lastTime,
      rowsAfterEnd: scan.rowsAfterEnd,
      rowsOutsideDay: scan.rowsOutsideDay,
    };
    manifestEntries.push(entry);
    const list = bySymbol.get(z.symbol);
    if (list) list.push(entry);
    else bySymbol.set(z.symbol, [entry]);

    const processed = i + 1;
    if (log && processed % MANIFEST_PROGRESS_EVERY_FILES === 0) {
      log(`manifest: ${processed} of ${allZips.length} files`);
    }
  }

  const symbolGaps: SymbolGapEntry[] = [];
  for (const sym of [...bySymbol.keys()].sort(compareCodeUnits)) {
    const entries = bySymbol.get(sym)!;
    let rows = 0;
    let firstTime: number | null = null;
    let lastTime: number | null = null;
    const dailyFiles: string[] = [];
    for (const e of entries) {
      rows += e.rows;
      if (e.firstTime !== null && (firstTime === null || e.firstTime < firstTime)) firstTime = e.firstTime;
      if (e.lastTime !== null && (lastTime === null || e.lastTime > lastTime)) lastTime = e.lastTime;
      dailyFiles.push(e.period);
    }
    dailyFiles.sort(compareCodeUnits);
    symbolGaps.push({
      symbol: sym,
      rows,
      firstTime,
      lastTime,
      missingSteps: 0,
      gapRanges: [],
      dailyFiles,
      conflicts: 0,
    });
  }

  const manifestText = manifestEntries.map((e) => JSON.stringify(e)).join('\n') + (manifestEntries.length > 0 ? '\n' : '');
  const gapsReport: GapsReport = { dataset: dataset.id, symbols: symbolGaps };
  const gapsText = `${JSON.stringify(gapsReport, null, 2)}\n`;

  return { manifestText, gapsText, manifestEntries, gapsReport };
}

// ---------------------------------------------------------------------------
// Subcommand: fetch
// ---------------------------------------------------------------------------

function logDayRangeSpillCount(
  dataset: DatasetSpec,
  manifestEntries: readonly ManifestEntry[],
  deps: Required<MainDeps>
): void {
  if (dataset.dayRange === null) return;
  const cutoffMs = Date.parse(`${dataset.dayRange.last}T00:00:00Z`) + 2 * DAY_MS;
  const cutoffIso = new Date(cutoffMs).toISOString();
  let count = 0;
  for (const entry of manifestEntries) {
    if (entry.lastTime !== null && entry.lastTime >= cutoffMs) {
      count++;
    }
  }
  deps.log(`${dataset.id}: files holding a row stamped at or after ${cutoffIso}: ${count}`);
}

function logCm1ScanCounts(
  dataset: DatasetSpec,
  manifestEntries: readonly ManifestEntry[],
  deps: Required<MainDeps>
): void {
  let outsideRows = 0;
  let outsideFiles = 0;
  let badRows = 0;
  let badFiles = 0;
  for (const entry of manifestEntries) {
    const outside = entry.rowsOutsideDay ?? 0;
    if (outside > 0) {
      outsideRows += outside;
      outsideFiles++;
    }
    if (entry.badRows > 0) {
      badRows += entry.badRows;
      badFiles++;
    }
  }
  deps.log(`${dataset.id}: rows outside their file's day: ${outsideRows} in ${outsideFiles} files`);
  deps.log(`${dataset.id}: bad rows: ${badRows} in ${badFiles} files`);
}

async function runFetch(
  args: Extract<CliArgs, { command: 'fetch' }>,
  deps: Required<MainDeps>
): Promise<number> {
  let plan: PullPlan;
  let dataset: DatasetSpec;
  let diskFiles: string[];
  try {
    ({ plan, dataset } = readAndValidatePlan(args.dir));
    diskFiles = walkFilesRelative(args.dir);
    collectDiskZips(args.dir, dataset, plan, diskFiles);
  } catch (error) {
    deps.log(errorMessage(error));
    return 64;
  }

  if (dataset.dayList !== null && args.minFreeGb < CM1_MIN_FREE_GB) {
    deps.log(`--min-free-gb below ${CM1_MIN_FREE_GB} is refused for ${dataset.id}`);
    return 64;
  }

  removeLeftoverTmpsAndSums(args.dir, diskFiles);

  const minFreeBytes = args.minFreeGb * 1e9;
  const remaining = plan.files.reduce((sum, file) => {
    const zipPath = join(args.dir, 'zips', ...file.key.split('/'));
    return existsSync(zipPath) ? sum : sum + file.size;
  }, 0);
  const freeAtStart = deps.freeBytes(args.dir);
  if (freeAtStart - remaining < minFreeBytes) {
    deps.log(`disk guard: free=${freeAtStart} bytes, remaining=${remaining} bytes, floor=${minFreeBytes} bytes`);
    return 2;
  }

  const failures: string[] = [];
  const abortState = { diskFull: false };
  let handled = 0;

  await forEachWithConcurrency(plan.files, args.concurrency, async (file) => {
    if (abortState.diskFull) return;
    try {
      await downloadVerifiedFile(args.dir, dataset, file.key, minFreeBytes, deps, abortState);
    } catch (error) {
      failures.push(`${file.key}: ${errorMessage(error)}`);
    }
    handled++;
    if (handled % PROGRESS_EVERY_FILES === 0) {
      deps.log(`progress: ${handled} of ${plan.files.length} planned files, ${failures.length} failed`);
    }
  });

  // Repair deficient days for klines and premium datasets
  if (!abortState.diskFull && dataset.kind === 'klines' && dataset.intervalMs !== null && dataset.dailyFolder !== null) {
    const plannedKeys = new Set(plan.files.map((f) => f.key));
    const monthlyFiles = plan.files
      .map((f) => ({ file: f, parsed: parseDatasetKey(dataset, f.key)! }))
      .filter((item) => item.parsed.cadence === 'monthly');

    const repairKeys: string[] = [];
    await forEachWithConcurrency(monthlyFiles, args.concurrency, async ({ file, parsed }) => {
      if (abortState.diskFull) return;
      const monthlyZipPath = join(args.dir, 'zips', ...file.key.split('/'));
      if (!existsSync(monthlyZipPath)) return;

      let deficient: string[];
      try {
        deficient = findDeficientUtcDays(monthlyZipPath, parsed.period, dataset.intervalMs!);
      } catch (error) {
        failures.push(`${file.key} repair scan: ${errorMessage(error)}`);
        return;
      }
      if (deficient.length === 0) return;

      const deficientSet = new Set(deficient);
      try {
        const objects = await deps.listObjects(dailyMonthPrefix(dataset, parsed.symbol, parsed.period));
        const selected = selectZipsFromListing(objects, dataset, parsed.symbol, 'daily', (day) => deficientSet.has(day));
        for (const item of selected) {
          if (!plannedKeys.has(item.key)) repairKeys.push(item.key);
        }
      } catch (error) {
        failures.push(`${parsed.symbol} ${parsed.period} repair listing: ${errorMessage(error)}`);
      }
    });

    repairKeys.sort(compareCodeUnits);
    await forEachWithConcurrency(repairKeys, args.concurrency, async (key) => {
      if (abortState.diskFull) return;
      try {
        await downloadVerifiedFile(args.dir, dataset, key, minFreeBytes, deps, abortState);
      } catch (error) {
        failures.push(`${key}: ${errorMessage(error)}`);
      }
    });
  }

  if (failures.length > 0 || abortState.diskFull) {
    for (const f of failures) deps.log(f);
    return 2;
  }

  let reports: ReturnType<typeof buildReportsFromDisk>;
  if (dataset.rows !== null) {
    // Only a streamed dataset turns a report error into exit 2. The other datasets keep their old path unchanged.
    try {
      reports = await buildStreamedReportsFromDisk(args.dir, dataset, plan, undefined, deps.log);
    } catch (error) {
      deps.log(errorMessage(error));
      return 2;
    }
  } else {
    reports = buildReportsFromDisk(args.dir, dataset, plan);
  }
  const { manifestText, gapsText, manifestEntries, gapsReport } = reports;
  writeFileSync(join(args.dir, 'manifest.jsonl'), manifestText, 'utf8');
  writeFileSync(join(args.dir, 'gaps.json'), gapsText, 'utf8');

  // Write SHA256SUMS covering every file under <dir> except SHA256SUMS itself
  const allRelPaths = walkFilesRelative(args.dir).filter((rel) => rel !== 'SHA256SUMS');
  const sumLines = allRelPaths.map((rel) => {
    const hash = sha256File(join(args.dir, ...rel.split('/')));
    return `${hash}  ${rel}`;
  });
  writeFileSync(join(args.dir, 'SHA256SUMS'), sumLines.join('\n') + (sumLines.length > 0 ? '\n' : ''), 'utf8');

  let totalRows = 0;
  let totalMissing = 0;
  let totalConflicts = 0;
  let minFirst: number | null = null;
  let maxLast: number | null = null;
  for (const s of gapsReport.symbols) {
    totalRows += s.rows;
    totalMissing += s.missingSteps;
    totalConflicts += s.conflicts;
    if (s.firstTime !== null && (minFirst === null || s.firstTime < minFirst)) minFirst = s.firstTime;
    if (s.lastTime !== null && (maxLast === null || s.lastTime > maxLast)) maxLast = s.lastTime;
  }
  const firstStr = minFirst !== null ? new Date(minFirst).toISOString() : 'none';
  const lastStr = maxLast !== null ? new Date(maxLast).toISOString() : 'none';

  deps.log(
    `fetched ${dataset.id}: ${gapsReport.symbols.length} symbols, ${manifestEntries.length} files, ${totalRows} rows, ${firstStr} to ${lastStr}, ${totalMissing} missing steps, ${totalConflicts} conflicts`
  );
  if (dataset.dayRange !== null) {
    logDayRangeSpillCount(dataset, manifestEntries, deps);
  }
  if (dataset.rows !== null) {
    logCm1ScanCounts(dataset, manifestEntries, deps);
  }
  return 0;
}

// ---------------------------------------------------------------------------
// Subcommand: verify (offline)
// ---------------------------------------------------------------------------

function isSafeRelativePath(relPath: string): boolean {
  if (relPath === '' || relPath === '.' || relPath === 'SHA256SUMS') return false;
  if (isAbsolute(relPath) || relPath.startsWith('/') || relPath.startsWith('\\') || /^[a-zA-Z]:/.test(relPath)) {
    return false;
  }
  if (relPath.includes('\\') || relPath.includes('..')) return false;
  const parts = relPath.split('/');
  return !parts.some((p) => p === '' || p === '.' || p === '..');
}

function isAllowedZipRelPath(dataset: DatasetSpec, relPath: string): boolean {
  if (!relPath.startsWith('zips/')) return true;
  let zipKey: string;
  if (relPath.endsWith('.zip')) {
    zipKey = relPath.slice('zips/'.length);
  } else if (relPath.endsWith('.zip.CHECKSUM')) {
    zipKey = relPath.slice('zips/'.length, -'.CHECKSUM'.length);
  } else {
    return true;
  }
  const parsed = parseDatasetKey(dataset, zipKey);
  if (!parsed) return false;
  try {
    assertDatasetPeriodAllowed(dataset, parsed.period);
    return true;
  } catch {
    return false;
  }
}

async function runVerify(args: Extract<CliArgs, { command: 'verify' }>, deps: Required<MainDeps>): Promise<number> {
  const problems: string[] = [];
  const sumsPath = join(args.dir, 'SHA256SUMS');

  // Validate plan.json and disk names before opening any other file content.
  let planInfo: { plan: PullPlan; dataset: DatasetSpec } | null = null;
  try {
    planInfo = readAndValidatePlan(args.dir);
  } catch (error) {
    problems.push(`Invalid plan.json: ${errorMessage(error)}`);
  }

  let diskFiles: string[] | null = null;
  try {
    diskFiles = walkFilesRelative(args.dir);
  } catch (error) {
    problems.push(errorMessage(error));
  }

  let diskZips: ZipInfo[] = [];
  if (planInfo && diskFiles !== null) {
    try {
      diskZips = collectDiskZips(args.dir, planInfo.dataset, planInfo.plan, diskFiles);
    } catch (error) {
      problems.push(errorMessage(error));
    }
  }

  if (planInfo && problems.length > 0) {
    for (const p of problems) deps.log(p);
    return 1;
  }

  // 1. Check SHA256SUMS
  const listedPaths = new Set<string>();
  if (!existsSync(sumsPath)) {
    problems.push('SHA256SUMS is missing');
  } else if (!lstatSync(sumsPath).isFile()) {
    problems.push('SHA256SUMS is not a regular file');
  } else {
    const rawSums = readFileSync(sumsPath, 'utf8');
    const lines = rawSums.endsWith('\n') ? rawSums.slice(0, -1).split('\n') : rawSums.split('\n');
    const nonEmpty = rawSums === '' ? [] : lines;
    for (let i = 0; i < nonEmpty.length; i++) {
      const line = nonEmpty[i];
      const match = /^([0-9a-fA-F]{64}) {2}(.+)$/.exec(line);
      if (!match) {
        problems.push(`Malformed line ${i + 1} in SHA256SUMS: ${line}`);
        continue;
      }
      const expectedSha = match[1].toLowerCase();
      const relPath = match[2];
      if (!isSafeRelativePath(relPath)) {
        problems.push(`Unsafe path in SHA256SUMS: ${relPath}`);
        continue;
      }
      if (listedPaths.has(relPath)) {
        problems.push(`Duplicate path in SHA256SUMS: ${relPath}`);
        continue;
      }
      listedPaths.add(relPath);

      if (planInfo && !isAllowedZipRelPath(planInfo.dataset, relPath)) {
        problems.push(`Forbidden path in SHA256SUMS: ${relPath}`);
        continue;
      }

      const fullPath = join(args.dir, ...relPath.split('/'));
      if (!existsSync(fullPath) || !lstatSync(fullPath).isFile()) {
        problems.push(`Listed file missing: ${relPath}`);
        continue;
      }
      if (planInfo) {
        const actualSha = sha256File(fullPath);
        if (actualSha !== expectedSha) {
          problems.push(`Hash mismatch for ${relPath}: expected ${expectedSha}, got ${actualSha}`);
        }
      }
    }

    if (diskFiles !== null) {
      for (const diskRel of diskFiles) {
        if (diskRel === 'SHA256SUMS') continue;
        if (!listedPaths.has(diskRel)) {
          problems.push(`Unlisted file on disk: ${diskRel}`);
        }
      }
    }
  }

  // 2. Check every planned zip and every zip's .CHECKSUM
  let rebuiltManifestEntries: ManifestEntry[] = [];
  if (planInfo) {
    const { plan, dataset } = planInfo;
    const checkedZips = new Set<string>();

    for (const file of plan.files) {
      checkedZips.add(file.key);
      const zipPath = join(args.dir, 'zips', ...file.key.split('/'));
      const checksumPath = `${zipPath}.CHECKSUM`;
      if (!existsSync(zipPath)) {
        problems.push(`Missing planned zip: ${file.key}`);
        continue;
      }
      if (!existsSync(checksumPath)) {
        problems.push(`Missing checksum file for planned zip: ${file.key}.CHECKSUM`);
        continue;
      }
      const expectedSha = parseChecksumText(readFileSync(checksumPath, 'utf8'), basename(zipPath));
      if (expectedSha === null) {
        problems.push(`Malformed checksum file: ${file.key}.CHECKSUM`);
        continue;
      }
      const actualSha = sha256File(zipPath);
      if (actualSha !== expectedSha) {
        problems.push(`Checksum mismatch for ${file.key}: expected ${expectedSha}, got ${actualSha}`);
      }
    }

    for (const z of diskZips) {
      if (checkedZips.has(z.key)) continue;
      const checksumPath = `${z.zipPath}.CHECKSUM`;
      if (!existsSync(checksumPath)) {
        problems.push(`Missing checksum file for zip: ${z.key}.CHECKSUM`);
        continue;
      }
      const expectedSha = parseChecksumText(readFileSync(checksumPath, 'utf8'), basename(z.zipPath));
      if (expectedSha === null) {
        problems.push(`Malformed checksum file: ${z.key}.CHECKSUM`);
        continue;
      }
      const actualSha = sha256File(z.zipPath);
      if (actualSha !== expectedSha) {
        problems.push(`Checksum mismatch for ${z.key}: expected ${expectedSha}, got ${actualSha}`);
      }
    }

    // 3. Rebuild manifest.jsonl and gaps.json in memory and compare byte for byte
    try {
      const rebuilt =
        dataset.rows !== null
          ? await buildStreamedReportsFromDisk(args.dir, dataset, plan, diskFiles ?? undefined)
          : buildReportsFromDisk(args.dir, dataset, plan, diskFiles ?? undefined);
      rebuiltManifestEntries = rebuilt.manifestEntries;
      const manifestPath = join(args.dir, 'manifest.jsonl');
      if (!existsSync(manifestPath)) {
        problems.push('manifest.jsonl is missing');
      } else if (!readFileSync(manifestPath).equals(Buffer.from(rebuilt.manifestText, 'utf8'))) {
        problems.push('manifest.jsonl does not match rebuilt report');
      }

      const gapsPath = join(args.dir, 'gaps.json');
      if (!existsSync(gapsPath)) {
        problems.push('gaps.json is missing');
      } else if (!readFileSync(gapsPath).equals(Buffer.from(rebuilt.gapsText, 'utf8'))) {
        problems.push('gaps.json does not match rebuilt report');
      }
    } catch (error) {
      problems.push(`Failed to rebuild reports: ${errorMessage(error)}`);
    }
  }

  if (problems.length > 0) {
    for (const p of problems) deps.log(p);
    return 1;
  }

  if (planInfo && planInfo.dataset.dayRange !== null) {
    logDayRangeSpillCount(planInfo.dataset, rebuiltManifestEntries, deps);
  }
  if (planInfo && planInfo.dataset.rows !== null) {
    logCm1ScanCounts(planInfo.dataset, rebuiltManifestEntries, deps);
  }

  deps.log('verified: identical');
  return 0;
}

// ---------------------------------------------------------------------------
// Entrypoint
// ---------------------------------------------------------------------------

function defaultFreeBytes(dir: string): number {
  const stats = statfsSync(dir);
  return Number(stats.bavail) * Number(stats.bsize);
}

export async function main(argv: string[] = process.argv.slice(2), deps: MainDeps = {}): Promise<number> {
  const resolved: Required<MainDeps> = {
    fetchFn: deps.fetchFn ?? globalThis.fetch,
    listPrefixes: deps.listPrefixes ?? ((prefix) => listPrefixes(prefix)),
    listObjects: deps.listObjects ?? ((prefix) => listObjects(prefix)),
    freeBytes: deps.freeBytes ?? defaultFreeBytes,
    now: deps.now ?? (() => Date.now()),
    sleep: deps.sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms))),
    log: deps.log ?? ((msg) => console.log(msg)),
  };

  let args: CliArgs;
  try {
    args = parseCli(argv);
  } catch (error) {
    resolved.log(errorMessage(error));
    return 64;
  }

  if (args.command === 'plan') return runPlan(args, resolved);
  if (args.command === 'fetch') return runFetch(args, resolved);
  return runVerify(args, resolved);
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((error) => {
      console.error(errorMessage(error));
      process.exit(1);
    });
}
