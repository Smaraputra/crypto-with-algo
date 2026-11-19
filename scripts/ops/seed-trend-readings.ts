/**
 * Seed of the paper trader's readings history (`traderreadings`).
 *
 * Per coin it pages closed USDT-M perpetual 4h klines, computes the readings of each of the last
 * bars with the same pure function the engine's score comes from, compares the result with the
 * stored readings and with every stored score row, and in --write mode inserts the readings that
 * are missing. A reading is written once: this script never updates one. --kind names the kinds
 * (trend, price4, momentum, supertrend; default trend): one pass scores each bar once and checks or
 * writes every kind named, with one report entry per coin and kind. For the kind trend the report
 * counts how often the rule P1-A would have signalled. COUNTS only: no price change and no return
 * is computed anywhere here.
 *
 * Run it in its own container, away from a 4h close, never inside the engine's container:
 *   docker compose -f docker-compose.server.yml run --rm --no-deps --name crypto-trader-seed trader \
 *     node_modules/.bin/tsx scripts/ops/seed-trend-readings.ts --check
 *   (then the same with --write)
 *
 * Exit codes: 0 good, 1 a coin failed or a stored value differs from the computed one, 2 usage,
 * 3 nothing differs but a coin is not ready (too few readings for the rule, no stored score row to
 * be checked against, or readings left unwritten). A SuperTrend direction is one of two values, so
 * the kind supertrend needs SEED_MIN_DIRECTION_ROWS stored score rows with the direction field, and
 * rows from before the field existed are no evidence for it (a row that has the field and holds
 * null is evidence, and differs from any computed direction). Because equal directions say little
 * about the window they were computed on, the kind supertrend also compares the TREND of the same
 * scoring pass with the trend of every stored score row: a seed that scored another window differs
 * there.
 */

import mongoose from 'mongoose';
import { connectDB } from '@/lib/mongodb';
import type { OHLCV } from '@/types/market';
import { intervalToMs } from '@/lib/intervals';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { PERP_SCORE_INTERVAL, PERP_SCORE_STYLE } from '@/lib/trader/perp-score';
import { getStyleConfig } from '@/lib/indicators/style-configs';
import { fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import { TraderScore } from '@/lib/models/trader-score';
import {
  ensureReadingIndexes,
  insertReading,
  listReadingWindow,
} from '@/lib/trader/readings-store';
import {
  kindReadingOf,
  readingRowSeries,
  trendOfComponents,
  trendReadingSeries,
  type TrendReading,
} from '@/lib/trader/trend-readings';
import { readingOf } from '@/lib/trader/reading-kinds';
import { READING_KINDS, type ReadingKind } from '@/lib/trader/types';
import type { TailParams } from '@/lib/trader/tail';
import {
  barsNeeded,
  compareReadings,
  countTailSignals,
  mergePages,
  newestSeedBarT,
  P1A_TAIL_PARAMS,
  type TailCount,
} from '@/lib/trader/seed-plan';

export const SEED_TOLERANCE = 1e-6;
export const SEED_PAGE_LIMIT = 1500;
export const SEED_MAX_PAGES = 4;
export const SEED_PAGE_PAUSE_MS = 500;
export const SEED_USAGE =
  'Usage: seed-trend-readings.ts --check | --write [--bars N] [--symbols A,B] [--kind K1,K2]';
/** Stored score rows with a SuperTrend direction a coin needs before its supertrend readings count as checked. */
export const SEED_MIN_DIRECTION_ROWS = 3;

export const SEED_EXIT_OK = 0;
export const SEED_EXIT_FAILED = 1;
export const SEED_EXIT_USAGE = 2;
export const SEED_EXIT_NOT_READY = 3;

/** The error text of a coin that was not asked for because the venue answered a rate limit before it. */
export const SEED_NOT_ASKED = 'not asked: the venue answered a rate limit';

export interface SeedOptions {
  mode: 'check' | 'write';
  symbols: readonly string[];
  /** Readings per coin, ending at the newest seed bar. */
  bars: number;
  /** Of those, how many of the newest are judged for the signal count. */
  countBars: number;
  /** The rule the readings are for. Default: P1A_TAIL_PARAMS. */
  tail?: TailParams & { holdBars: number };
  /** The kinds to check or write, each once. Default: ['trend']. */
  kinds?: readonly ReadingKind[];
}

/** --check or --write (exactly one), optional --bars N (1080 to 4000, default 2160), optional --symbols A,B (coins of SIGNAL_SYMBOLS, each once, default all of them), optional --kind K1,K2 (kinds of READING_KINDS, each once, default trend). countBars is always 1080. Anything else throws a RangeError whose message is the usage line. */
export function parseSeedArgs(argv: readonly string[]): SeedOptions {
  let mode: 'check' | 'write' | null = null;
  let bars = 2160;
  let symbols: readonly string[] = SIGNAL_SYMBOLS;
  let kinds: readonly ReadingKind[] = ['trend'];
  let seenBars = false;
  let seenSymbols = false;
  let seenKinds = false;

  let i = 0;
  while (i < argv.length) {
    const arg = argv[i];
    if (arg === '--check' || arg === '--write') {
      if (mode !== null) {
        throw new RangeError(SEED_USAGE);
      }
      mode = arg === '--check' ? 'check' : 'write';
      i++;
    } else if (arg === '--bars') {
      if (seenBars || i + 1 >= argv.length) {
        throw new RangeError(SEED_USAGE);
      }
      seenBars = true;
      const val = argv[i + 1];
      if (!/^\d+$/.test(val)) {
        throw new RangeError(SEED_USAGE);
      }
      const n = Number(val);
      if (!Number.isInteger(n) || n < 1080 || n > 4000) {
        throw new RangeError(SEED_USAGE);
      }
      bars = n;
      i += 2;
    } else if (arg === '--symbols') {
      if (seenSymbols || i + 1 >= argv.length) {
        throw new RangeError(SEED_USAGE);
      }
      seenSymbols = true;
      const parts = argv[i + 1].split(',');
      // Only the coins the engine scores (their score rows are the check of a seed), each once.
      for (const p of parts) {
        if (!(SIGNAL_SYMBOLS as readonly string[]).includes(p)) {
          throw new RangeError(SEED_USAGE);
        }
      }
      if (new Set(parts).size !== parts.length) {
        throw new RangeError(SEED_USAGE);
      }
      symbols = parts;
      i += 2;
    } else if (arg === '--kind') {
      if (seenKinds || i + 1 >= argv.length) {
        throw new RangeError(SEED_USAGE);
      }
      seenKinds = true;
      const parts = argv[i + 1].split(',');
      for (const p of parts) {
        if (!(READING_KINDS as readonly string[]).includes(p)) {
          throw new RangeError(SEED_USAGE);
        }
      }
      if (new Set(parts).size !== parts.length) {
        throw new RangeError(SEED_USAGE);
      }
      kinds = parts as ReadingKind[];
      i += 2;
    } else {
      throw new RangeError(SEED_USAGE);
    }
  }

  if (mode === null) {
    throw new RangeError(SEED_USAGE);
  }

  return { mode, symbols, bars, countBars: 1080, kinds };
}

export interface ScoreRowLite {
  barT: number;
  engineVersion: number;
  components: ReadonlyArray<{ category: string; score: number }>;
  candles: number;
  /** The row's SuperTrend direction. Undefined: the row was written before the field existed. Null: the row has the field and holds no direction. */
  supertrendDir?: number | null;
}

export interface SeedDeps {
  fetchOhlcv: (
    symbol: string,
    interval: string,
    limit: number,
    startTime?: number,
    endTime?: number
  ) => Promise<OHLCV[]>;
  /** The readings of a bar range. Production: trendReadingSeries. */
  readings: (
    bars: readonly OHLCV[],
    fromBarT: number,
    toBarT: number,
    symbol: string
  ) => TrendReading[];
  /**
   * The readings of a bar range for every kind asked, from ONE scoring of each bar. Production:
   * readingRowSeries and kindReadingOf. When absent only the kind trend can be run, through `readings`.
   */
  kindReadings?: (
    bars: readonly OHLCV[],
    fromBarT: number,
    toBarT: number,
    symbol: string,
    kinds: readonly ReadingKind[]
  ) => Partial<Record<ReadingKind, TrendReading[]>>;
  /** How many closed bars one reading scores. Production: 500. */
  window: number;
  listReadingWindow: typeof import('@/lib/trader/readings-store').listReadingWindow;
  insertReading: typeof import('@/lib/trader/readings-store').insertReading;
  /** Every stored score row of the coin and interval with fromBarT <= barT <= toBarT, any engine version. */
  listScoreRows: (q: {
    symbol: string;
    interval: string;
    fromBarT: number;
    toBarT: number;
  }) => Promise<ScoreRowLite[]>;
  now: () => number;
  sleep: (ms: number) => Promise<void>;
  /** One line of progress (stderr in production). */
  progress: (line: string) => void;
}

export interface ReadingsCheck {
  equal: number;
  different: Array<{ barT: number; stored: number; computed: number | null }>;
  maxAbsDiff: number;
  toWrite: number;
}

export interface SymbolSeedReport {
  symbol: string;
  /** The kind of reading this entry is about. One entry per coin and kind. */
  kind: ReadingKind;
  /** Set when the coin could not be finished. The fields reached before the failure are kept. */
  error?: string;
  fromBarT?: number;
  lastBarT?: number;
  /** Venue requests made for this coin. */
  venueCalls?: number;
  barsFetched?: number;
  /** Open time of the oldest bar fetched, or null when none came back. */
  oldestBarT?: number | null;
  /** Computed readings: finite ones, and the others by reason with their bar times. */
  computed?: { finite: number; missing: Array<{ barT: number; reason: string; detail: string }> };
  /** Against the stored readings before any write. */
  before?: ReadingsCheck;
  /** Against the same reading of every stored score row in the range (for the kind supertrend: of every row that carries a direction). Read BEFORE any write: it is the evidence that the seed computes what the engine computed. */
  scoreRows?: {
    rows: number;
    equal: number;
    maxAbsDiff: number;
    different: Array<{
      barT: number;
      engineVersion: number;
      stored: number | null;
      computed: number | null;
      /** Set to 'trend' when the difference is in the window check of the kind supertrend, not in the kind itself. */
      reading?: ReadingKind;
    }>;
    candlesNotWindow: Array<{ barT: number; engineVersion: number; candles: number }>;
    /** The kind supertrend only: stored score rows whose trend was compared with the trend of the same pass (the window check). */
    trendRows?: number;
  };
  /** Write mode only. */
  written?: { inserted: number; existed: number };
  /** Write mode only: why nothing was written for this coin. */
  writeSkipped?: string;
  /** Against the stored readings after the writes (write mode), else equal to before. */
  after?: ReadingsCheck;
  /** How often the rule would have signalled over the newest countBars bars. Counts only. The kind trend only. */
  count?: TailCount;
  /** Finite computed readings in the window the rule's NEXT decision reads (the newest lookbackBars bars). */
  nextWindowFinite?: number;
  /** True when the coin's history is good for the rule. */
  ready?: boolean;
  notReady?: string[];
}

export interface SeedReport {
  mode: 'check' | 'write';
  interval: string;
  scorerVersion: number;
  bars: number;
  countBars: number;
  /** The kinds of this run, in the order of each coin's entries. */
  kinds: ReadingKind[];
  window: number;
  nowIso: string;
  fromBarIso: string;
  lastBarIso: string;
  /** True when the venue answered HTTP 418 or 429 and the run stopped asking it. */
  rateLimited: boolean;
  symbols: SymbolSeedReport[];
  /** Sums over the entries. An entry is a coin and a kind, so with several kinds coinsFailed and coinsNotReady count coin and kind pairs. */
  totals: {
    longSignals: number;
    shortSignals: number;
    longEntries: number;
    shortEntries: number;
    entriesPerDay: number;
    coinsFailed: number;
    coinsNotReady: number;
    mismatches: number;
  };
}

function toCheck(cmp: ReturnType<typeof compareReadings>): ReadingsCheck {
  return {
    equal: cmp.equal,
    different: cmp.different,
    maxAbsDiff: cmp.maxAbsDiff,
    toWrite: cmp.toWrite.length,
  };
}

/** A list of at least one kind of READING_KINDS, each once. */
function isKindList(value: unknown): boolean {
  return (
    Array.isArray(value) &&
    value.length > 0 &&
    new Set(value).size === value.length &&
    value.every((k) => (READING_KINDS as readonly unknown[]).includes(k))
  );
}

/** The whole run, one report entry per coin and kind. exitCode 0: every entry done, nothing differs, every entry ready. 1: an entry failed or a mismatch was found. 3: an entry is not ready. */
export async function runSeed(
  options: SeedOptions,
  deps: SeedDeps
): Promise<{ exitCode: number; report: SeedReport }> {
  const interval = PERP_SCORE_INTERVAL;
  const barMs = intervalToMs(interval);
  const scorerVersion = SCORER_CONFIG_VERSION;
  const tail = options.tail ?? P1A_TAIL_PARAMS;

  const kinds: readonly ReadingKind[] = options.kinds ?? ['trend'];

  if (
    !Number.isInteger(options.bars) ||
    options.bars < 1 ||
    !Number.isInteger(options.countBars) ||
    options.countBars < 1 ||
    options.countBars > options.bars ||
    !Array.isArray(options.symbols) ||
    options.symbols.length === 0 ||
    !isKindList(kinds)
  ) {
    throw new RangeError('Invalid seed options');
  }
  const trendOnly = kinds.length === 1 && kinds[0] === 'trend';
  if (!deps.kindReadings && !trendOnly) {
    throw new RangeError('Invalid seed options: these kinds need the kindReadings dependency');
  }

  const now = deps.now();
  const lastBarT = newestSeedBarT(now, barMs);
  const fromBarT = lastBarT - (options.bars - 1) * barMs;

  const symbolReports: SymbolSeedReport[] = [];
  let rateLimited = false;

  for (let s = 0; s < options.symbols.length; s++) {
    const symbol = options.symbols[s];
    // What every kind of this coin shares: the fetch.
    const shared: Omit<SymbolSeedReport, 'kind'> = { symbol };
    // The entry of the kind in work, kept when it fails.
    let partial: SymbolSeedReport | null = null;
    let kindsDone = 0;
    try {
      // 1. Fetch, newest page first. A page is asked for by its end time alone, so the venue's
      // answer is the newest bars up to it. The paging ends when there are enough bars, when a
      // page is empty or adds no new bar (the coin's listing was reached), or at the page limit.
      const needed = barsNeeded(options.bars, deps.window);
      const pages: OHLCV[][] = [];
      let merged: OHLCV[] = [];
      let endTime = lastBarT + barMs - 1;
      let venueCalls = 0;

      for (;;) {
        const page = await deps.fetchOhlcv(symbol, interval, SEED_PAGE_LIMIT, undefined, endTime);
        venueCalls++;
        shared.venueCalls = venueCalls;
        const had = merged.length;
        pages.push(page);
        merged = mergePages(pages, lastBarT, barMs);
        // A page that adds no bar (an empty one included) is the start of the coin's history.
        if (merged.length >= needed || merged.length === had || pages.length >= SEED_MAX_PAGES) {
          break;
        }
        endTime = merged[0].timestamp - 1;
        await deps.sleep(SEED_PAGE_PAUSE_MS);
      }
      deps.progress(`[${symbol}] fetched ${merged.length} bars in ${venueCalls} requests`);
      shared.fromBarT = fromBarT;
      shared.lastBarT = lastBarT;
      shared.barsFetched = merged.length;
      shared.oldestBarT = merged.length > 0 ? merged[0].timestamp : null;

      // 2. Compute: each bar is scored once, and every kind is read from that one score.
      // The kind supertrend is checked through the trend of the same pass too, so the trend is
      // computed with it also when it was not asked for (it is then compared, never written).
      const passKinds: readonly ReadingKind[] =
        kinds.includes('supertrend') && !kinds.includes('trend') ? [...kinds, 'trend'] : kinds;
      const seriesByKind: Partial<Record<ReadingKind, TrendReading[]>> = deps.kindReadings
        ? deps.kindReadings(merged, fromBarT, lastBarT, symbol, passKinds)
        : { trend: deps.readings(merged, fromBarT, lastBarT, symbol) };

      // The stored score rows, read once and BEFORE anything is written: a reading is written once,
      // so the evidence is looked at first.
      let scoreRowsList: ScoreRowLite[] | null = null;

      for (const kind of kinds) {
        partial = { ...shared, kind };
        const series = seriesByKind[kind];
        if (!Array.isArray(series)) {
          throw new Error(`no computed readings of the kind ${kind}`);
        }
        const computedRows = series.map((r) => ({ barT: r.barT, value: r.ok ? r.value : null }));
        const computedByBarT = new Map<number, number | null>();
        const readingByBarT = new Map<number, TrendReading>();
        const missing: Array<{ barT: number; reason: string; detail: string }> = [];
        let finite = 0;
        for (const r of series) {
          readingByBarT.set(r.barT, r);
          computedByBarT.set(r.barT, r.ok ? r.value : null);
          if (r.ok) {
            finite++;
          } else {
            missing.push({ barT: r.barT, reason: r.reason, detail: r.detail.slice(0, 200) });
          }
        }
        partial.computed = { finite, missing };

        // 3. Compare with the stored readings
        const key = { symbol, interval, kind, scorerVersion };
        const stored = await deps.listReadingWindow({ ...key, fromBarT, toBarT: lastBarT });
        const cmp = compareReadings(computedRows, stored, SEED_TOLERANCE);
        const before = toCheck(cmp);
        partial.before = before;

        // 4. Compare with the stored score rows.
        if (scoreRowsList === null) {
          scoreRowsList = await deps.listScoreRows({ symbol, interval, fromBarT, toBarT: lastBarT });
        }
        let evidenceRows = 0;
        let scoreEqual = 0;
        let scoreMaxAbsDiff = 0;
        const scoreDifferent: NonNullable<SymbolSeedReport['scoreRows']>['different'] = [];
        const candlesNotWindow: NonNullable<SymbolSeedReport['scoreRows']>['candlesNotWindow'] = [];
        for (const row of scoreRowsList) {
          if (kind === 'supertrend' && row.supertrendDir === undefined) {
            // A row from before the direction was stored says nothing about it. (A row that has the
            // field and holds null is evidence: it differs from any computed direction.)
            continue;
          }
          const storedVal = kind === 'trend' ? trendOfComponents(row.components) : readingOf(kind, row);
          evidenceRows++;
          const compVal = computedByBarT.get(row.barT) ?? null;
          if (storedVal !== null && compVal !== null) {
            const diff = Math.abs(storedVal - compVal);
            if (diff > scoreMaxAbsDiff) {
              scoreMaxAbsDiff = diff;
            }
            if (diff > SEED_TOLERANCE) {
              scoreDifferent.push({ barT: row.barT, engineVersion: row.engineVersion, stored: storedVal, computed: compVal });
            } else {
              scoreEqual++;
            }
          } else {
            scoreDifferent.push({ barT: row.barT, engineVersion: row.engineVersion, stored: storedVal, computed: compVal });
          }
          if (row.candles !== deps.window) {
            candlesNotWindow.push({ barT: row.barT, engineVersion: row.engineVersion, candles: row.candles });
          }
        }
        const scoreRows: NonNullable<SymbolSeedReport['scoreRows']> = {
          rows: evidenceRows,
          equal: scoreEqual,
          maxAbsDiff: scoreMaxAbsDiff,
          different: scoreDifferent,
          candlesNotWindow,
        };
        if (kind === 'supertrend') {
          // The window check: the trend of this pass against the trend of EVERY stored score row,
          // with or without a direction. Equal directions cannot show that the right window was
          // scored, an equal trend can.
          const trendSeries = seriesByKind.trend;
          if (!Array.isArray(trendSeries)) {
            throw new Error('no computed trend readings to check the window of the kind supertrend');
          }
          const trendByBarT = new Map<number, number | null>();
          for (const r of trendSeries) {
            trendByBarT.set(r.barT, r.ok ? r.value : null);
          }
          for (const row of scoreRowsList) {
            const storedTrend = trendOfComponents(row.components);
            const computedTrend = trendByBarT.get(row.barT) ?? null;
            if (
              storedTrend === null ||
              computedTrend === null ||
              Math.abs(storedTrend - computedTrend) > SEED_TOLERANCE
            ) {
              scoreDifferent.push({
                barT: row.barT,
                engineVersion: row.engineVersion,
                stored: storedTrend,
                computed: computedTrend,
                reading: 'trend',
              });
            }
          }
          scoreRows.trendRows = scoreRowsList.length;
        }
        partial.scoreRows = scoreRows;
        const minEvidence = kind === 'supertrend' ? SEED_MIN_DIRECTION_ROWS : 1;
        const tooLittleEvidence = scoreRows.rows < minEvidence;

        // 5. Write (mode 'write' only), and only for a coin whose evidence is clean
        let after = before;
        if (options.mode === 'write') {
          const skip =
            before.different.length > 0
              ? 'stored readings differ from the computed ones'
              : scoreRows.different.length > 0
                ? 'stored score rows differ from the computed readings'
                : tooLittleEvidence
                  ? kind === 'supertrend'
                    ? `${scoreRows.rows} stored score rows carry a SuperTrend direction, ${minEvidence} needed to check the computed readings against`
                    : 'no stored score row to check the computed readings against'
                  : null;
          const written = { inserted: 0, existed: 0 };
          partial.written = written;
          if (skip !== null) {
            partial.writeSkipped = skip;
          } else {
            for (const barT of cmp.toWrite) {
              const reading = readingByBarT.get(barT);
              if (!reading || !reading.ok) {
                continue;
              }
              const ok = await deps.insertReading({
                ...key,
                barT,
                value: reading.value,
                source: 'seed',
                candles: reading.candles,
                createdAt: now,
              });
              if (ok) {
                written.inserted++;
              } else {
                written.existed++;
              }
            }
            const storedAfter = await deps.listReadingWindow({ ...key, fromBarT, toBarT: lastBarT });
            after = toCheck(compareReadings(computedRows, storedAfter, SEED_TOLERANCE));
          }
        }
        partial.after = after;

        // 6. Count (the rule P1-A ranks the trend reading: the other kinds have no count here)
        if (kind === 'trend') {
          partial.count = countTailSignals(computedRows, {
            lastBarT,
            barMs,
            countBars: options.countBars,
            ...tail,
          });
        }

        // 7. Ready for a rule?
        const nextWindowFrom = lastBarT - (tail.lookbackBars - 1) * barMs;
        let nextWindowFinite = 0;
        for (const row of computedRows) {
          if (row.value !== null && row.barT >= nextWindowFrom && row.barT <= lastBarT) {
            nextWindowFinite++;
          }
        }
        partial.nextWindowFinite = nextWindowFinite;
        const notReady: string[] = [];
        if (nextWindowFinite < tail.minReadings) {
          notReady.push(`${nextWindowFinite} readings in the next window, ${tail.minReadings} needed`);
        }
        if (tooLittleEvidence) {
          notReady.push(
            kind === 'supertrend'
              ? `${scoreRows.rows} stored score rows carry a SuperTrend direction, ${minEvidence} needed`
              : 'no stored score row to check against'
          );
        }
        if (after.different.length > 0 || scoreRows.different.length > 0) {
          notReady.push('stored values differ from the computed ones');
        }
        if (options.mode === 'write' && after.toWrite > 0) {
          notReady.push(`${after.toWrite} readings not written`);
        }
        partial.ready = notReady.length === 0;
        if (notReady.length > 0) {
          partial.notReady = notReady;
        }

        symbolReports.push(partial);
        partial = null;
        kindsDone++;
      }
    } catch (err) {
      const message = (err instanceof Error ? err.message : String(err)).slice(0, 300);
      // The kind in work keeps what it had reached. The kinds after it were not begun.
      for (let k = kindsDone; k < kinds.length; k++) {
        const reached: SymbolSeedReport = k === kindsDone && partial !== null ? partial : { ...shared, kind: kinds[k] };
        symbolReports.push({ ...reached, error: message });
      }
      // A rate limit or ban answer ends the venue calls of this run: asking on is how a limit
      // becomes a ban, and this server shares its address with production jobs.
      const status = (err as { status?: unknown } | null)?.status;
      if (status === 418 || status === 429) {
        rateLimited = true;
        for (let rest = s + 1; rest < options.symbols.length; rest++) {
          for (const kind of kinds) {
            symbolReports.push({ symbol: options.symbols[rest], kind, error: SEED_NOT_ASKED });
          }
        }
        break;
      }
    }
  }

  let longSignals = 0;
  let shortSignals = 0;
  let longEntries = 0;
  let shortEntries = 0;
  let coinsFailed = 0;
  let coinsNotReady = 0;
  let mismatches = 0;

  for (const r of symbolReports) {
    if (r.error !== undefined) {
      coinsFailed++;
      continue;
    }
    if (r.count) {
      longSignals += r.count.longSignals;
      shortSignals += r.count.shortSignals;
      longEntries += r.count.longEntries;
      shortEntries += r.count.shortEntries;
    }
    if (r.ready !== true) {
      coinsNotReady++;
    }
    mismatches += (r.after?.different.length ?? 0) + (r.scoreRows?.different.length ?? 0);
  }

  const days = (options.countBars * barMs) / 86_400_000;
  const entriesPerDay = (longEntries + shortEntries) / days;

  const exitCode =
    coinsFailed > 0 || mismatches > 0
      ? SEED_EXIT_FAILED
      : coinsNotReady > 0
        ? SEED_EXIT_NOT_READY
        : SEED_EXIT_OK;

  const report: SeedReport = {
    mode: options.mode,
    interval,
    scorerVersion,
    bars: options.bars,
    countBars: options.countBars,
    kinds: [...kinds],
    window: deps.window,
    nowIso: new Date(now).toISOString(),
    fromBarIso: new Date(fromBarT).toISOString(),
    lastBarIso: new Date(lastBarT).toISOString(),
    rateLimited,
    symbols: symbolReports,
    totals: {
      longSignals,
      shortSignals,
      longEntries,
      shortEntries,
      entriesPerDay,
      coinsFailed,
      coinsNotReady,
      mismatches,
    },
  };

  return { exitCode, report };
}

export function productionSeedDeps(): SeedDeps {
  return {
    fetchOhlcv: fetchPerpKlinesOhlcv,
    readings: trendReadingSeries,
    kindReadings: (bars, fromBarT, toBarT, symbol, kinds) => {
      const rows = readingRowSeries(bars, fromBarT, toBarT, symbol);
      const out: Partial<Record<ReadingKind, TrendReading[]>> = {};
      for (const kind of kinds) {
        out[kind] = rows.map((row) => kindReadingOf(kind, row));
      }
      return out;
    },
    window: getStyleConfig(PERP_SCORE_STYLE).recommendedCandles,
    listReadingWindow,
    insertReading,
    listScoreRows: async (q) => {
      const docs = await TraderScore.find({
        symbol: q.symbol,
        interval: q.interval,
        barT: { $gte: q.fromBarT, $lte: q.toBarT },
      })
        .sort({ barT: 1, engineVersion: 1 })
        .lean();
      return docs.map((d) => ({
        barT: d.barT,
        engineVersion: d.engineVersion,
        components: d.components.map((c) => ({ category: c.category, score: c.score })),
        candles: d.inputs.candles,
        // Undefined when the document has no such field (lean() applies no default): a row from
        // before the direction was stored. Null stays null.
        supertrendDir: d.supertrendDir,
      }));
    },
    now: () => Date.now(),
    sleep: (ms: number) => new Promise((resolve) => setTimeout(resolve, ms)),
    progress: (line: string) => {
      process.stderr.write(`${line}\n`);
    },
  };
}

/** Everything `runMain` touches outside the run itself. */
export interface SeedMainIo {
  connect(): Promise<void>;
  disconnect(): Promise<void>;
  /** Builds the readings collection's unique index. Write-once depends on it. */
  ensureIndexes(): Promise<void>;
  deps(): SeedDeps;
  /** stdout. The report, and nothing else, goes here. */
  out(text: string): void;
  /** stderr. */
  err(text: string): void;
}

/**
 * Arguments, connection, the index, the run, the report. In --write mode the unique index is built
 * BEFORE anything is read or written, and a failure of that ends the run: without the index a
 * reading could be written twice. --check sends no index command.
 */
export async function runMain(argv: readonly string[], io: SeedMainIo): Promise<number> {
  let options: SeedOptions;
  try {
    options = parseSeedArgs(argv);
  } catch (err) {
    io.err(err instanceof Error ? err.message : String(err));
    return SEED_EXIT_USAGE;
  }

  let connected = false;
  try {
    await io.connect();
    connected = true;
    if (options.mode === 'write') {
      await io.ensureIndexes();
    }
    const { exitCode, report } = await runSeed(options, io.deps());
    io.out(JSON.stringify(report, null, 2));
    return exitCode;
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    io.err(JSON.stringify({ error: message.slice(0, 300) }));
    return SEED_EXIT_FAILED;
  } finally {
    if (connected) {
      try {
        await io.disconnect();
      } catch {
        // A failed disconnect changes nothing about the result.
      }
    }
  }
}

export function productionMainIo(): SeedMainIo {
  return {
    connect: async () => {
      // No index or collection command of its own accord: the one index this script needs is built
      // explicitly, in --write mode only.
      mongoose.set('autoIndex', false);
      mongoose.set('autoCreate', false);
      await connectDB();
    },
    disconnect: async () => {
      await mongoose.disconnect();
    },
    ensureIndexes: ensureReadingIndexes,
    deps: productionSeedDeps,
    out: (text: string) => {
      process.stdout.write(`${text}\n`);
    },
    err: (text: string) => {
      process.stderr.write(`${text}\n`);
    },
  };
}

export async function main(argv: readonly string[] = process.argv.slice(2)): Promise<number> {
  return runMain(argv, productionMainIo());
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((err) => {
      const message = (err instanceof Error ? err.message : String(err)).slice(0, 300);
      process.stderr.write(`${JSON.stringify({ error: message })}\n`);
      process.exit(SEED_EXIT_FAILED);
    });
}
