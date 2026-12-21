/**
 * The read-only data of the /trader pages. Every trader read goes through runTraderCommand with via 'web'
 * (read commands only, no audit row), and every row of a book passes through visibility.ts before it is
 * returned, so an entry-only book never leaves the server with a return or its inputs.
 */
import { runTraderCommand, defaultTraderDeps, type TraderCliDeps } from '@/lib/trader/commands';
import type { TraderCommand } from '@/lib/trader/cli-core';
import { PAIR_EXIT_GRACE_MS, PAIR_MIN_N, PAIR_SIGNALS, exitCategory as pairExitCategory, type ExitCategory, type PairReport, type PairSignal } from '@/lib/trader/pairs';
import type { BookRuleConfig } from '@/lib/trader/rules-tail';
import { RULE_CONFIGS } from './rule-settings';
import { describeControlRule, describeFlipRule, describeTailRule } from '@/lib/trader/signals/types';
import type { SignalRecord } from '@/lib/trader/signals/record';
import type { TraderSignalRecord, TraderSignalState } from '@/lib/trader/signals/types';
import type { TraderDemoOrderRecord, TraderDemoState } from '@/lib/trader/demo/types';
import type { DemoSummary } from '@/lib/trader/demo/plan';
import type { LiveSummary } from '@/lib/trader/live/summary';
import type { LiveTradeFigures } from '@/lib/trader/live/figures';
import type { LiveState, LiveTradeRecord, LiveOrderRecord, LiveVenue } from '@/lib/trader/live/types';
import { ENGINE_VERSION, ENGINE_CHANGES } from '@/lib/trader/version';
import {
  TRADER_BOOKS,
  type TraderAuditRecord,
  type TraderBook,
  type TraderEngineState,
  type TraderOrderRecord,
  type TraderPositionRecord,
} from '@/lib/trader/types';
import { BTC_MIN_N, btcAdjusted, type BtcAdjustedOptions, type BookBtcAdjusted } from './btc-adjusted';
import { deployWindow, type DeployWindow } from './deploy-window';
import { buildHealth, type HealthItem } from './health';
import { getMarketContext, type MarketContext } from './market-context';
import { getMarks } from './marks';
import { createPairReportCache, type PairReportCache } from './pair-cache';
import { ruleSettings } from './rule-settings';
import { versionSegments, versionWindow, type VersionWindow } from './version-window';
import {
  FULL_ACCESS_BOOKS,
  STATIC_TWIN_SIGNAL,
  accessFor,
  isStaticTwin,
  projectAudit,
  projectBtcBook,
  projectExplain,
  projectOrder,
  projectPairReport,
  projectPosition,
  projectSignal,
  projectSignalRecord,
  withheldReason,
  type BookAccess,
  type ExplainResult,
  type WithheldReason,
} from './visibility';

export const TRADER_VIEWS = ['overview', 'positions', 'book', 'demo', 'signals', 'engine', 'live', 'explain', 'trail', 'versions'] as const;
export type TraderView = (typeof TRADER_VIEWS)[number];

export function isTraderView(name: string): name is TraderView {
  return (TRADER_VIEWS as readonly string[]).includes(name);
}

/** Thrown for a malformed query parameter; the route answers 400. */
export class ViewParamError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ViewParamError';
  }
}

export interface ViewDeps {
  now: () => number;
  trader: TraderCliDeps;
  marketContext: (nowMs: number) => Promise<MarketContext | null>;
  marks: (symbols: readonly string[]) => Promise<Record<string, number | null>>;
  btc: BtcAdjustedOptions;
  /** Shared pair-report cache; without it every segment report is read fresh. */
  pairCache?: PairReportCache;
}

/** The one cache every request of this process shares, so a report read once serves every open tab. */
const sharedPairCache = createPairReportCache();

export function defaultViewDeps(): ViewDeps {
  return { now: Date.now, trader: defaultTraderDeps(), marketContext: getMarketContext, marks: getMarks, btc: {}, pairCache: sharedPairCache };
}

/** The most rows one read returns; a view that hits it says so (`truncated`). */
const ROW_CAP = 1000;
const NOISE_AUDIT_KINDS: ReadonlySet<string> = new Set(['evaluate', 'api_call', 'cli_call']);
/** Events shown on the overview at first paint, and the size of the first audit read that usually holds them. */
const EVENTS_SHOWN = 20;
/** The most events one overview build returns; the screen pages them in without another read. */
export const EVENTS_MAX = 100;
const EVENTS_FIRST_READ = 200;

/**
 * The newest audit rows for the overview's event list. Most reads need 200 rows to find 20 events that are not
 * noise; only when they hold fewer is the full window read, so the list is the same one a single read of
 * ROW_CAP rows gives.
 */
async function readRecentAudit(deps: ViewDeps): Promise<TraderAuditRecord[]> {
  const first = await read<TraderAuditRecord[]>(deps, { name: 'audit', limit: EVENTS_FIRST_READ });
  if (first.length < EVENTS_FIRST_READ) return first;
  if (first.filter((r) => !NOISE_AUDIT_KINDS.has(r.kind)).length >= EVENTS_SHOWN) return first;
  return read<TraderAuditRecord[]>(deps, { name: 'audit', limit: ROW_CAP });
}

/**
 * How many trader reads of the web views run at once, over ALL requests of this process. The views read the
 * database the trader ticks on, so their reads are run side by side only up to this number.
 */
export const WEB_READ_LANES = 8;
let lanesBusy = 0;
const laneQueue: (() => void)[] = [];

async function withLane<T>(fn: () => Promise<T>): Promise<T> {
  if (lanesBusy >= WEB_READ_LANES) {
    // The lane is handed over by the read that ends, so the count is not raised again here.
    await new Promise<void>((resolve) => laneQueue.push(resolve));
  } else {
    lanesBusy += 1;
  }
  try {
    return await fn();
  } finally {
    const next = laneQueue.shift();
    if (next) next();
    else lanesBusy -= 1;
  }
}

/** The one way a view reads the trader. `via` is fixed to 'web' here and nowhere else. */
async function read<T>(deps: ViewDeps, command: TraderCommand): Promise<T> {
  return withLane(async () => (await runTraderCommand({ command, caller: 'web' }, deps.trader, 'web')) as T);
}

/**
 * A book's figures over its own rows of the selected version (positions filtered by their engineVersion, entry
 * orders likewise). Not the engine's `performance` read: that one selects positions by exit time, so a position
 * opened under one version and closed under the next would be counted in the wrong version.
 */
export interface BookFigures {
  closedTrades: number;
  /** Closed positions with a recorded P&L, and how many of those are above 0. */
  withPnl: number;
  wins: number;
  hitRate: number | null;
  netPnl: number | null;
  fees: number | null;
  funding: number | null;
  avgHoldMs: number | null;
  entryOrders: { filled: number; expired: number; cancelled: number; rejected: number; resting: number };
}

export function bookFigures(closed: readonly TraderPositionRecord[], orders: readonly TraderOrderRecord[]): BookFigures {
  const withPnl = closed.filter((p) => typeof p.realisedPnl === 'number');
  const sum = (xs: number[]) => (xs.length === 0 ? null : xs.reduce((a, b) => a + b, 0));
  const holds = closed.filter((p) => typeof p.exitT === 'number').map((p) => (p.exitT as number) - p.entryT);
  const entryOrders = { filled: 0, expired: 0, cancelled: 0, rejected: 0, resting: 0 };
  for (const o of orders) {
    if (o.role === 'entry' && o.status in entryOrders) entryOrders[o.status as keyof typeof entryOrders] += 1;
  }
  const wins = withPnl.filter((p) => (p.realisedPnl as number) > 0).length;
  return {
    closedTrades: closed.length,
    withPnl: withPnl.length,
    wins,
    hitRate: withPnl.length === 0 ? null : wins / withPnl.length,
    netPnl: sum(withPnl.map((p) => p.realisedPnl as number)),
    fees: sum(closed.filter((p) => typeof p.fees === 'number').map((p) => p.fees)),
    funding: sum(closed.filter((p) => typeof p.funding === 'number').map((p) => p.funding)),
    avgHoldMs: holds.length === 0 ? null : holds.reduce((a, b) => a + b, 0) / holds.length,
    entryOrders,
  };
}

// ----- Version and access -----

export interface VersionSelection {
  version: number | 'all';
  window: VersionWindow | null;
  /**
   * The spans the book access is judged on: every segment in which the judged version ran (the selected one, or
   * the current one for 'all'). Versions are not one series, so pairs of another version never count.
   */
  accessSegments: VersionWindow[];
  /** Every version that has started, newest first, for the selector. */
  versions: number[];
}

export function parseVersion(raw: string | null): number | 'all' {
  if (raw === null || raw === '') return ENGINE_VERSION;
  if (raw === 'all') return 'all';
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 1 || n > ENGINE_VERSION) throw new ViewParamError(`version must be 1 to ${ENGINE_VERSION} or all`);
  return n;
}

/** The version selection of one version from an already-read engine_start list. */
function selectionFromStarts(starts: readonly { t: number; engineVersion: number }[], version: number | 'all', nowMs: number): VersionSelection {
  const versions = [...new Set(starts.map((p) => p.engineVersion))].sort((a, b) => b - a);
  return {
    version,
    window: versionWindow(starts, version, nowMs),
    accessSegments: versionSegments(starts, version === 'all' ? ENGINE_VERSION : version, nowMs),
    versions,
  };
}

async function selectVersion(deps: ViewDeps, version: number | 'all', nowMs: number): Promise<VersionSelection> {
  const starts = await read<TraderAuditRecord[]>(deps, { name: 'audit', kind: 'engine_start', limit: ROW_CAP });
  return selectionFromStarts(
    starts.map((s) => ({ t: s.t, engineVersion: s.engineVersion })),
    version,
    nowMs
  );
}

type PairRead = { signal: PairSignal } & PairReport;

interface AccessContext {
  pairs: Record<PairSignal, PairRead | null>;
  closedPairs: Partial<Record<PairSignal, number>>;
  /** The one engine version whose pair counts are known: the selected version, or the current one for 'all'. */
  accessVersion: number;
  /**
   * The access of one ROW. The owner's rule counts 100 closed pairs within ONE engine version, so a static
   * twin's row is judged on the pair count of its own version, and only that version's count is read here:
   * a row of any other version stays entry-only (fail closed).
   */
  rowAccess: (book: TraderBook, engineVersion: number) => BookAccess;
  /**
   * The access of a book's SUMMARY over the selected rows (result, beat-BTC means, performance). Under 'all'
   * the rows mix versions, so a static twin's summary stays entry-only whatever any one version's count.
   */
  bookAccess: (book: TraderBook) => BookAccess;
  /**
   * The access of an audit row or an order trail. A static twin's detail stays entry-only even once it is open:
   * an exit order, fill or audit row carries the version of the engine that CLOSED the position, which can be a
   * newer one than the version the position was opened (and is judged) in.
   */
  detailAccess: (book: TraderBook, engineVersion: number) => BookAccess;
}

/** The access functions for one set of pair counts. Pure, exported for its tests. */
export function makeAccess(
  closedPairs: Partial<Record<PairSignal, number>>,
  accessVersion: number,
  selected: number | 'all'
): Pick<AccessContext, 'rowAccess' | 'bookAccess' | 'detailAccess'> {
  const rowAccess = (book: TraderBook, engineVersion: number): BookAccess => {
    if (FULL_ACCESS_BOOKS.has(book)) return 'full';
    if (engineVersion !== accessVersion) return 'entry-only';
    return accessFor(book, closedPairs);
  };
  const bookAccess = (book: TraderBook): BookAccess => {
    if (FULL_ACCESS_BOOKS.has(book)) return 'full';
    if (selected === 'all') return 'entry-only';
    return accessFor(book, closedPairs);
  };
  const detailAccess = (book: TraderBook, engineVersion: number): BookAccess =>
    isStaticTwin(book) ? 'entry-only' : rowAccess(book, engineVersion);
  return { rowAccess, bookAccess, detailAccess };
}

/** The closed pairs of each signal from its pair report (closed pairs, never entered ones). Pure, exported for its tests. */
export function closedPairsOf(pairs: Record<PairSignal, Pick<PairReport, 'closedPairs'> | null>): Partial<Record<PairSignal, number>> {
  const out: Partial<Record<PairSignal, number>> = {};
  for (const [signal, report] of Object.entries(pairs) as [PairSignal, Pick<PairReport, 'closedPairs'> | null][]) {
    if (report) out[signal] = report.closedPairs;
  }
  return out;
}

/**
 * The pair reports of the judged version, read per segment (pairs are keyed by entry time, so segments never
 * share a pair) and summed into the closed-pair count. The report shown is the newest segment's, with the
 * summed closed count. No segment means no pair, so every static twin stays entry-only.
 */
async function accessContext(
  deps: ViewDeps,
  sel: VersionSelection,
  nowMs: number,
  signals?: readonly PairSignal[],
): Promise<AccessContext> {
  // signals limits the pair reads to the signals that can matter for the caller; a signal not read counts as
  // no report (closedPairs 0, so its static twin stays entry-only: fail closed). Default reads every signal.
  const signalNames = signals ?? (Object.keys(PAIR_SIGNALS) as PairSignal[]);
  const perSignal = await Promise.all(
    signalNames.map((signal) =>
      Promise.all(
        sel.accessSegments.map((seg) => {
          const open = seg.toMs >= nowMs;
          // A closed segment's report is settled only once every pair in it had its exit grace to close.
          const settled = !open && seg.toMs + PAIR_EXIT_GRACE_MS <= nowMs;
          const command: TraderCommand = { name: 'pairs', signal, fromMs: seg.fromMs, toMs: seg.toMs };
          const key = `${signal}:${seg.fromMs}:${open ? 'open' : seg.toMs}`;
          return deps.pairCache
            ? deps.pairCache.get<PairRead>(key, { settled, nowMs }, () => read<PairRead>(deps, command))
            : read<PairRead>(deps, command);
        })
      )
    )
  );
  const pairs = {} as Record<PairSignal, PairRead | null>;
  (Object.keys(PAIR_SIGNALS) as PairSignal[]).forEach((signal) => {
    const i = signalNames.indexOf(signal);
    const reports = i < 0 ? [] : perSignal[i];
    const newest = reports.length > 0 ? reports[reports.length - 1] : null;
    pairs[signal] = newest ? { ...newest, closedPairs: reports.reduce((s, r) => s + r.closedPairs, 0) } : null;
  });
  const closedPairs = closedPairsOf(pairs);
  const accessVersion = sel.version === 'all' ? ENGINE_VERSION : sel.version;
  return { pairs, closedPairs, accessVersion, ...makeAccess(closedPairs, accessVersion, sel.version) };
}

/** The version selection and the access context that depends on it, as one unit a builder can run beside its other reads. */
async function selectAndAccess(deps: ViewDeps, version: number | 'all', nowMs: number): Promise<{ sel: VersionSelection; ctx: AccessContext }> {
  const sel = await selectVersion(deps, version, nowMs);
  return { sel, ctx: await accessContext(deps, sel, nowMs) };
}

function inVersion(row: { engineVersion: number }, version: number | 'all'): boolean {
  return version === 'all' || row.engineVersion === version;
}

async function readPositions(deps: ViewDeps, q: { book?: TraderBook; status?: 'open' | 'closed' }) {
  const rows = await read<TraderPositionRecord[]>(deps, { name: 'positions', ...q, limit: ROW_CAP });
  return { rows, truncated: rows.length >= ROW_CAP, truncatedBooks: rows.length >= ROW_CAP && q.book ? [q.book] : [] };
}

/**
 * The open rows are read BEFORE the closed rows, never beside them. A position that closes between the two
 * reads is then seen in both at worst; read together, or closed first, it could be in neither.
 */
async function openThenClosed<O, C>(readOpen: () => Promise<O>, readClosed: () => Promise<C>): Promise<[O, C]> {
  const open = await readOpen();
  return [open, await readClosed()];
}

/**
 * Positions of every book, one read per book so the read limit applies per book: a busy book cannot push
 * another book's rows out of the read. `truncatedBooks` names every book that reached the limit.
 */
async function readPositionsAllBooks(deps: ViewDeps, status: 'open' | 'closed') {
  const reads = await Promise.all(TRADER_BOOKS.map((book) => readPositions(deps, { book, status })));
  const rows = reads.flatMap((r) => r.rows);
  const truncatedBooks = TRADER_BOOKS.filter((_, i) => reads[i].truncated);
  return { rows, truncated: truncatedBooks.length > 0, truncatedBooks };
}

// ----- Shared pieces -----

export interface OpenPositionRow {
  position: ReturnType<typeof projectPosition>;
  access: BookAccess;
  /** Null for an entry-only book (withheld) and when the mark could not be read. */
  mark: number | null;
  unrealisedUsdt: number | null;
  unrealisedPct: number | null;
}

function sideSign(side: string): number {
  return side === 'long' ? 1 : -1;
}

async function openPositionRows(deps: ViewDeps, open: TraderPositionRecord[], accessOf: (b: TraderBook, v: number) => BookAccess): Promise<OpenPositionRow[]> {
  const fullSymbols = open.filter((p) => accessOf(p.book, p.engineVersion) === 'full').map((p) => p.symbol);
  const marks = fullSymbols.length > 0 ? await deps.marks(fullSymbols) : {};
  return open.map((p) => {
    const access = accessOf(p.book, p.engineVersion);
    if (access === 'entry-only') {
      return { position: projectPosition(p, access), access, mark: null, unrealisedUsdt: null, unrealisedPct: null };
    }
    const mark = marks[p.symbol] ?? null;
    const s = sideSign(p.side);
    return {
      position: p,
      access,
      mark,
      unrealisedUsdt: mark === null ? null : s * (mark - p.entryPrice) * p.qty,
      unrealisedPct: mark === null || p.entryPrice <= 0 ? null : s * (mark / p.entryPrice - 1) * 100,
    };
  });
}

function recentEvents(rows: TraderAuditRecord[], accessOf: (b: TraderBook, v: number) => BookAccess, limit: number): TraderAuditRecord[] {
  return rows.filter((r) => !NOISE_AUDIT_KINDS.has(r.kind)).slice(0, limit).map((r) => projectAudit(r, accessOf));
}

// ----- Overview -----

export type ResultBasis = 'net-usdt' | 'gross-pct' | 'withheld' | 'none';

export interface BookResult {
  basis: ResultBasis;
  /** net-usdt: USDT summed over closed positions; gross-pct: mean per closed trade in percent, before costs. */
  value: number | null;
  /** Closed positions the value is over. */
  n: number;
  withheld: WithheldReason | null;
}

export interface BookRow {
  book: TraderBook;
  ruleTag: string;
  access: BookAccess;
  entries: number;
  open: number;
  closed: number;
  long: number;
  short: number;
  result: BookResult;
  /** `above` is null while the book's results are withheld: how many trades beat BTC is a result too. */
  beatBtc: { above: number | null; counted: number } | null;
  pairs: { signal: PairSignal; closed: number; min: number } | null;
}

export interface OverviewData {
  nowMs: number;
  health: HealthItem[];
  deploy: DeployWindow;
  restingOrders: number;
  lastEvaluatedBarT: number | null;
  market: MarketContext | null;
  directions: { open: { long: number; short: number }; closed: { long: number; short: number } };
  selection: VersionSelection;
  openPositions: OpenPositionRow[];
  books: BookRow[];
  btc: { minutesAsked: number; minutesFound: number };
  events: TraderAuditRecord[];
  truncated: boolean;
  /** Books whose positions reached the per-book read limit: their figures cover only their newest rows. */
  truncatedBooks: TraderBook[];
}

const RULE_TAGS: Record<TraderBook, string> = {
  control: 'CONTROL',
  p1a: 'P1-A',
  manual: 'MANUAL',
  t80: 'T80',
  t80d: 'T80-DYN',
  pc90: 'PC90',
  pc90d: 'PC90-DYN',
  mt90: 'MT90',
  mt90d: 'MT90-DYN',
  stf: 'STF',
  stfd: 'STF-DYN',
  t80t: 'T80-TRAIL',
  t80e: 'T80-EP',
  t80x: 'T80-X',
  pc90p: 'PC90-TP',
  t80ep: 'T80-EP-TP',
};

/** Control and manual report net USDT, the dynamic books the mean gross per trade (as posted on Telegram), the rest are withheld. */
const NET_USDT_BOOKS: ReadonlySet<TraderBook> = new Set(['control', 'manual']);

function staticSignalOf(book: TraderBook): PairSignal | null {
  for (const [signal, pair] of Object.entries(PAIR_SIGNALS) as [PairSignal, (typeof PAIR_SIGNALS)[PairSignal]][]) {
    if (pair.staticBook === book || pair.dynamicBook === book) return signal;
  }
  return null;
}

function resultOf(book: TraderBook, access: BookAccess, closed: TraderPositionRecord[]): BookResult {
  if (access === 'entry-only') return { basis: 'withheld', value: null, n: closed.length, withheld: withheldReason(book) };
  if (closed.length === 0) return { basis: 'none', value: null, n: 0, withheld: null };
  if (NET_USDT_BOOKS.has(book)) {
    // A closed position without a recorded P&L is left out (and out of n), never counted as a zero.
    const recorded = closed.filter((p) => typeof p.realisedPnl === 'number');
    if (recorded.length === 0) return { basis: 'none', value: null, n: 0, withheld: null };
    const net = recorded.reduce((sum, p) => sum + (p.realisedPnl as number), 0);
    return { basis: 'net-usdt', value: net, n: recorded.length, withheld: null };
  }
  const gross = closed
    .filter((p) => typeof p.exitPrice === 'number' && p.entryPrice > 0)
    .map((p) => sideSign(p.side) * ((p.exitPrice as number) / p.entryPrice - 1) * 100);
  if (gross.length === 0) return { basis: 'none', value: null, n: 0, withheld: null };
  return { basis: 'gross-pct', value: gross.reduce((a, b) => a + b, 0) / gross.length, n: gross.length, withheld: null };
}

export async function buildOverview(deps: ViewDeps, params: URLSearchParams): Promise<OverviewData> {
  const nowMs = deps.now();
  const version = parseVersion(params.get('version'));

  const [{ sel, ctx }, status, demo, signals, live, [openRead, closedRead], audit, market] = await Promise.all([
    selectAndAccess(deps, version, nowMs),
    read<{
      state: TraderEngineState;
      heartbeatAgeMs: number | null;
      books: { book: TraderBook; openPositions: number; restingOrders: number }[];
    }>(deps, { name: 'status' }),
    read<{ state: TraderDemoState }>(deps, { name: 'demo', limit: 1 }),
    read<{ state: TraderSignalState }>(deps, { name: 'signals', limit: 1 }),
    read<{ venues: { venue: 'demo' | 'live'; state: LiveState }[] }>(deps, { name: 'live', limit: 1 }),
    openThenClosed(() => readPositionsAllBooks(deps, 'open'), () => readPositionsAllBooks(deps, 'closed')),
    readRecentAudit(deps),
    deps.marketContext(nowMs),
  ]);

  const health = buildHealth(
    {
      engine: {
        paused: status.state.paused,
        killed: status.state.killed,
        engineVersion: status.state.engineVersion ?? null,
        heartbeatAgeMs: status.heartbeatAgeMs,
      },
      demo: demo.state,
      signals: signals.state,
      live: live.venues.map((v) => ({
        venue: v.venue,
        halted: v.state.halted,
        haltReason: v.state.haltReason,
        haltedAt: v.state.haltedAt,
        enabled: v.state.enabled,
        heartbeatAt: v.state.heartbeatAt,
        lastReconcileOk: v.state.lastReconcileOk,
        nakedSymbols: v.state.nakedSymbols ?? [],
      })),
    },
    nowMs
  );
  const restingOrders = status.books.reduce((s, b) => s + b.restingOrders, 0);

  const open = openRead.rows;
  const closedAll = closedRead.rows.filter((p) => inVersion(p, sel.version));
  const openInVersion = open.filter((p) => inVersion(p, sel.version));

  const [btc, openPositions] = await Promise.all([
    btcAdjusted(closedAll, deps.btc),
    openPositionRows(deps, open, ctx.rowAccess),
  ]);
  const btcByBook = new Map(btc.books.map((b) => [b.book, b]));

  const books: BookRow[] = TRADER_BOOKS.map((book) => {
    const access = ctx.bookAccess(book);
    const bookOpen = openInVersion.filter((p) => p.book === book);
    const bookClosed = closedAll.filter((p) => p.book === book);
    const all = [...bookOpen, ...bookClosed];
    const signal = staticSignalOf(book);
    const pair = signal ? ctx.pairs[signal] : null;
    const btcBook = btcByBook.get(book);
    return {
      book,
      ruleTag: RULE_TAGS[book],
      access,
      entries: all.length,
      open: bookOpen.length,
      closed: bookClosed.length,
      long: all.filter((p) => p.side === 'long').length,
      short: all.filter((p) => p.side === 'short').length,
      result: resultOf(book, access, bookClosed),
      beatBtc:
        book === 'p1a' || book === 'manual' || !btcBook
          ? null
          : { above: access === 'full' ? btcBook.above : null, counted: btcBook.counted },
      pairs: signal ? { signal, closed: pair?.closedPairs ?? 0, min: PAIR_MIN_N } : null,
    };
  });

  return {
    nowMs,
    health,
    deploy: deployWindow(nowMs, restingOrders),
    restingOrders,
    lastEvaluatedBarT: status.state.lastEvaluatedBarT ?? null,
    market,
    directions: {
      open: { long: open.filter((p) => p.side === 'long').length, short: open.filter((p) => p.side === 'short').length },
      closed: { long: closedAll.filter((p) => p.side === 'long').length, short: closedAll.filter((p) => p.side === 'short').length },
    },
    selection: sel,
    openPositions,
    books,
    btc: { minutesAsked: btc.minutesAsked, minutesFound: btc.minutesFound },
    events: recentEvents(audit, ctx.detailAccess, EVENTS_MAX),
    truncated: openRead.truncated || closedRead.truncated,
    truncatedBooks: [...new Set([...openRead.truncatedBooks, ...closedRead.truncatedBooks])],
  };
}

// ----- Positions -----

export interface PositionsData {
  nowMs: number;
  selection: VersionSelection;
  open: OpenPositionRow[];
  closed: { position: ReturnType<typeof projectPosition>; access: BookAccess }[];
  /** Closed rows of the filter across every page (open rows are never paged). */
  closedTotal: number;
  page: number;
  pageCount: number;
  truncated: boolean;
}

export function parseBook(raw: string | null): TraderBook | undefined {
  if (raw === null || raw === '') return undefined;
  if (!(TRADER_BOOKS as readonly string[]).includes(raw)) throw new ViewParamError('unknown book');
  return raw as TraderBook;
}

export function parsePage(raw: string | null): number {
  if (raw === null || raw === '') return 1;
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 1) throw new ViewParamError('page must be a positive integer');
  return n;
}

/** Closed positions, newest exit first; a row without an exit time sorts last. */
function byExitDesc(a: TraderPositionRecord, b: TraderPositionRecord): number {
  if (a.exitT === null && b.exitT === null) return 0;
  if (a.exitT === null) return 1;
  if (b.exitT === null) return -1;
  return b.exitT - a.exitT;
}

/** The one-based slice of `page`, clamped to the last page, with the total page count (at least 1). */
function pageSlice<T>(rows: readonly T[], page: number, size: number): { slice: T[]; page: number; pageCount: number } {
  const pageCount = Math.max(1, Math.ceil(rows.length / size));
  const clamped = Math.min(page, pageCount);
  return { slice: rows.slice((clamped - 1) * size, clamped * size), page: clamped, pageCount };
}

/** Closed rows per page on the positions view. */
export const CLOSED_PAGE_SIZE = 50;

export async function buildPositions(deps: ViewDeps, params: URLSearchParams): Promise<PositionsData> {
  const nowMs = deps.now();
  const version = parseVersion(params.get('version'));
  const book = parseBook(params.get('book'));
  const symbol = params.get('symbol') || null;
  const status = params.get('status');
  if (status !== null && status !== '' && status !== 'open' && status !== 'closed') throw new ViewParamError('status must be open or closed');
  const page = parsePage(params.get('page'));

  const none = { rows: [] as TraderPositionRecord[], truncated: false, truncatedBooks: [] as TraderBook[] };
  const readSide = (side: 'open' | 'closed') => (book ? readPositions(deps, { book, status: side }) : readPositionsAllBooks(deps, side));
  const [{ sel, ctx }, [openRead, closedRead]] = await Promise.all([
    selectAndAccess(deps, version, nowMs),
    openThenClosed(async () => (status === 'closed' ? none : readSide('open')), async () => (status === 'open' ? none : readSide('closed'))),
  ]);

  const keep = (p: TraderPositionRecord) => inVersion(p, sel.version) && (symbol === null || p.symbol === symbol);
  const closedSorted = closedRead.rows.filter(keep).sort(byExitDesc);
  const closedPage = pageSlice(closedSorted, page, CLOSED_PAGE_SIZE);
  return {
    nowMs,
    selection: sel,
    open: await openPositionRows(deps, openRead.rows.filter(keep), ctx.rowAccess),
    closed: closedPage.slice.map((p) => {
      const access = ctx.rowAccess(p.book, p.engineVersion);
      return { position: projectPosition(p, access), access };
    }),
    closedTotal: closedSorted.length,
    page: closedPage.page,
    pageCount: closedPage.pageCount,
    truncated: openRead.truncated || closedRead.truncated,
  };
}

// ----- Explain -----

export async function buildExplain(deps: ViewDeps, params: URLSearchParams) {
  const orderId = params.get('orderId');
  if (!orderId) throw new ViewParamError('orderId is required');
  if (!/^[A-Za-z0-9-]{1,64}$/.test(orderId)) throw new ViewParamError('orderId is malformed');
  const nowMs = deps.now();
  const sel = await selectVersion(deps, ENGINE_VERSION, nowMs);
  const ctx = await accessContext(deps, sel, nowMs);
  const result = await read<ExplainResult | null>(deps, { name: 'explain', orderId });
  return { nowMs, explain: result ? projectExplain(result, ctx.detailAccess) : null };
}

// ----- Trail of one position -----

export interface TrailOrder {
  order: ReturnType<typeof projectOrder>;
  fills: ReturnType<typeof projectExplain>['fills'];
  audit: TraderAuditRecord[];
}

export interface TrailData {
  nowMs: number;
  book: TraderBook;
  ruleTag: string;
  /** The position as the positions page shows it: judged on its own engine version. Null when not found. */
  position: ReturnType<typeof projectPosition> | null;
  access: BookAccess;
  withheld: WithheldReason | null;
  /** Every order of the position, oldest first, each with its fills and audit rows (a twin's detail stays entry-only). */
  orders: TrailOrder[];
  truncated: boolean;
  /** The leveraged follower's trade of this position, one entry per venue that has one. Empty: not followed. */
  follower: { venue: LiveVenue; trade: LiveTradeRecord; figures: LiveTradeFigures }[];
}

/** The trail of one position: the position and the trail of each of its orders, read only. */
export async function buildTrail(deps: ViewDeps, params: URLSearchParams): Promise<TrailData> {
  const book = parseBook(params.get('book'));
  if (!book) throw new ViewParamError('book is required');
  const positionId = params.get('positionId');
  if (!positionId) throw new ViewParamError('positionId is required');
  if (!/^[A-Za-z0-9-]{1,64}$/.test(positionId)) throw new ViewParamError('positionId is malformed');
  const nowMs = deps.now();
  const sel = await selectVersion(deps, ENGINE_VERSION, nowMs);
  const ctx = await accessContext(deps, sel, nowMs);

  const openRead = await readPositions(deps, { book, status: 'open' });
  const closedRead = await readPositions(deps, { book, status: 'closed' });
  const found = [...openRead.rows, ...closedRead.rows].find((p) => p.positionId === positionId) ?? null;
  const access: BookAccess = found ? ctx.rowAccess(book, found.engineVersion) : 'entry-only';

  const bookOrders = await read<TraderOrderRecord[]>(deps, { name: 'orders', book, limit: ROW_CAP });
  const orders = bookOrders.filter((o) => o.positionId === positionId).sort((a, b) => a.createdAt - b.createdAt);
  const trail: TrailOrder[] = [];
  for (const o of orders) {
    const result = await read<ExplainResult | null>(deps, { name: 'explain', orderId: o.orderId });
    if (!result) continue;
    const projected = projectExplain(result, ctx.detailAccess);
    trail.push({ order: projected.order, fills: projected.fills, audit: projected.audit });
  }

  return {
    nowMs,
    book,
    ruleTag: RULE_TAGS[book],
    position: found ? projectPosition(found, access) : null,
    access,
    withheld: access === 'entry-only' ? withheldReason(book) : null,
    orders: trail,
    // The orders read holds the book's newest orders only: an old position's orders may be beyond it.
    truncated: openRead.truncated || closedRead.truncated || bookOrders.length >= ROW_CAP,
    follower: await readFollowerOf(deps, book, positionId),
  };
}

/** The follower's trade of a paper position on each venue (the trade id is the position id), by a read command. */
async function readFollowerOf(deps: ViewDeps, book: TraderBook, positionId: string): Promise<TrailData['follower']> {
  const raw = await read<{
    venues: { venue: LiveVenue; trade: LiveTradeRecord | null; figures: LiveTradeFigures | null }[];
  }>(deps, { name: 'live', tradeId: positionId });
  const out: TrailData['follower'] = [];
  for (const v of raw.venues) {
    // The trade is that of this position's own book: another book's row is never shown under this one.
    if (v.trade && v.figures && v.trade.book === book) out.push({ venue: v.venue, trade: v.trade, figures: v.figures });
  }
  return out;
}

// ----- Book -----

/** One closed trade on the book's result-over-time axes. */
export interface SeriesPoint {
  positionId: string;
  exitT: number;
  coin: string;
  side: 'long' | 'short';
  grossPct: number | null;
  netUsdt: number | null;
  /** The trade's result minus BTC perp's move over the same hold, only when the version counted BTC_MIN_N trades. */
  minusBtcPct?: number;
}

export interface BookData {
  nowMs: number;
  book: TraderBook;
  ruleTag: string;
  ruleId: string | null;
  description: string;
  access: BookAccess;
  withheld: WithheldReason | null;
  selection: VersionSelection;
  counts: { entries: number; open: number; closed: number; long: number; short: number };
  exitReasons: Record<string, number>;
  orders: Record<string, number>;
  result: BookResult;
  btc: ReturnType<typeof projectBtcBook> | null;
  pair: (PairRead & { min: number }) | null;
  performance: BookFigures | null;
  /** All open rows of the version plus the selected page of closed rows, newest exit first. */
  positions: { position: ReturnType<typeof projectPosition>; access: BookAccess }[];
  /**
   * The result-over-time series: the selected version's closed trades first, then for a FULL_ACCESS_BOOKS book
   * up to two previous versions in which it had closed rows. Absent for an entry-only book and for 'all'.
   */
  series?: { version: number; points: SeriesPoint[] }[];
  /** The rmin/rmax filter that was applied to the closed table (echo of the params). */
  resultFilter?: { min: number | null; max: number | null };
  /** Closed rows of the book across every page. */
  closedTotal: number;
  page: number;
  pageCount: number;
  truncated: boolean;
}

function describeRule(rule: BookRuleConfig | undefined): string {
  if (!rule) return 'No rule: orders placed by an operator only.';
  if (rule.kind === 'threshold') return describeControlRule(rule);
  if (rule.kind === 'tail') return describeTailRule(rule);
  return describeFlipRule(rule);
}

/** The exit category of a position: the pair report's own rule, so both read the same reason the same way. */
function exitCategory(reason: string | null): string {
  return pairExitCategory(reason);
}

/** Closed rows per page on a book's view. */
export const BOOK_CLOSED_PAGE_SIZE = 25;

/**
 * The trade's gross % per trade as resultOf computes it, rounded to 6 decimals: the series and the result
 * filter use it for boundary comparisons, so a float of 13.000000000000002 does not miss rmin=13.
 */
function grossPctOf(p: TraderPositionRecord): number | null {
  if (typeof p.exitPrice !== 'number' || p.entryPrice <= 0) return null;
  return Math.round(sideSign(p.side) * ((p.exitPrice / p.entryPrice - 1) * 100) * 1e6) / 1e6;
}

/** A gross-% bound of the result filter (rmin inclusive, rmax exclusive). */
function parseResultBound(raw: string | null, name: 'rmin' | 'rmax'): number | undefined {
  if (raw === null || raw === '') return undefined;
  const n = Number(raw);
  if (!Number.isFinite(n)) throw new ViewParamError(`${name} must be a number`);
  return n;
}

export async function buildBook(deps: ViewDeps, params: URLSearchParams): Promise<BookData> {
  const book = parseBook(params.get('book'));
  if (!book) throw new ViewParamError('book is required');
  const nowMs = deps.now();
  const version = parseVersion(params.get('version'));
  const page = parsePage(params.get('page'));
  const rmin = parseResultBound(params.get('rmin'), 'rmin');
  const rmax = parseResultBound(params.get('rmax'), 'rmax');
  if (rmin !== undefined && rmax !== undefined && rmin >= rmax) throw new ViewParamError('rmin must be below rmax');

  const [{ sel, ctx }, [openRead, closedRead], allOrders] = await Promise.all([
    selectAndAccess(deps, version, nowMs),
    openThenClosed(() => readPositions(deps, { book, status: 'open' }), () => readPositions(deps, { book, status: 'closed' })),
    read<TraderOrderRecord[]>(deps, { name: 'orders', book, limit: ROW_CAP }),
  ]);

  const access = ctx.bookAccess(book);
  const rule = RULE_CONFIGS.find((r) => r.book === book);

  // Membership in a result range would reveal results: refused for an entry-only book, a net-usdt basis and 'all'.
  const filterActive = rmin !== undefined || rmax !== undefined;
  if (filterActive && (version === 'all' || NET_USDT_BOOKS.has(book) || access === 'entry-only')) {
    throw new ViewParamError('result filter is not available for this book');
  }

  // A position that closes between the open and closed reads shows in both; the closed record wins.
  const closedIds = new Set(closedRead.rows.map((p) => p.positionId));
  const open = openRead.rows.filter((p) => !closedIds.has(p.positionId) && inVersion(p, sel.version));
  const closed = closedRead.rows.filter((p) => inVersion(p, sel.version));
  const all = [...open, ...closed];

  const orders = allOrders.filter((o) => inVersion(o, sel.version));
  const orderCounts: Record<string, number> = {};
  for (const o of orders.map((row) => projectOrder(row, ctx.rowAccess(row.book, row.engineVersion)))) {
    const key = `${o.role} ${o.type} ${o.status}`;
    orderCounts[key] = (orderCounts[key] ?? 0) + 1;
  }
  const exitReasons: Record<string, number> = {};
  for (const p of closed) {
    const key = exitCategory(p.exitReason);
    exitReasons[key] = (exitReasons[key] ?? 0) + 1;
  }

  const signal = staticSignalOf(book);
  const pairRead = signal ? ctx.pairs[signal] : null;
  // Comparative values publish only where BOTH books of the pair have full access: a visible mean plus a diff
  // would hand the withheld side's mean out (e.g. pc90d's mean plus the pc90p pair's diff gives pc90p's).
  const pairAccess: BookAccess = signal
    ? ctx.bookAccess(PAIR_SIGNALS[signal].staticBook) === 'full' && ctx.bookAccess(PAIR_SIGNALS[signal].dynamicBook) === 'full'
      ? 'full'
      : 'entry-only'
    : 'full';
  const pair = pairRead
    ? {
        ...projectPairReport(
          pairRead,
          pairAccess,
          pairRead.closedPairs >= PAIR_MIN_N ? 'one book of the pair is never shown' : undefined
        ),
        min: PAIR_MIN_N,
      }
    : null;

  let btcBook: ReturnType<typeof projectBtcBook> | null = null;
  let btcAdjustedBook: BookBtcAdjusted | null = null;
  if (book !== 'p1a' && book !== 'manual') {
    const btc = await btcAdjusted(closed, deps.btc);
    const found = btc.books.find((b) => b.book === book);
    btcAdjustedBook = found ?? null;
    btcBook = found ? projectBtcBook(found, access) : null;
  }

  const series = (() => {
    if (access !== 'full' || version === 'all') return undefined;
    // minusBtcPct: only the selected version, only once it counted BTC_MIN_N trades (previous versions never carry it).
    const minusBtc = new Map<string, number>();
    if (btcAdjustedBook !== null && btcAdjustedBook.counted >= BTC_MIN_N) {
      for (const row of btcAdjustedBook.rows) {
        if (typeof row.adjustedPct === 'number') minusBtc.set(row.positionId, row.adjustedPct);
      }
    }
    const pointsOf = (rows: readonly TraderPositionRecord[]): SeriesPoint[] =>
      rows
        .filter((p) => typeof p.exitT === 'number')
        .sort((a, b) => (a.exitT as number) - (b.exitT as number))
        .map((p) => {
          const point: SeriesPoint = {
            positionId: p.positionId,
            exitT: p.exitT as number,
            coin: p.symbol.replace(/USDT$/, ''),
            side: p.side,
            grossPct: grossPctOf(p),
            netUsdt: typeof p.realisedPnl === 'number' ? p.realisedPnl : null,
          };
          const adj = minusBtc.get(p.positionId);
          if (adj !== undefined) point.minusBtcPct = adj;
          return point;
        });
    const out = [{ version: version as number, points: pointsOf(closed) }];
    if (FULL_ACCESS_BOOKS.has(book)) {
      const previous = [
        ...new Set(closedRead.rows.filter((p) => p.book === book && p.engineVersion < (version as number)).map((p) => p.engineVersion)),
      ]
        .sort((a, b) => b - a)
        .slice(0, 2);
      for (const v of previous) {
        out.push({ version: v, points: pointsOf(closedRead.rows.filter((p) => p.book === book && p.engineVersion === v)) });
      }
    }
    return out;
  })();

  const performance = access === 'full' ? bookFigures(closed, orders) : null;
  // The filter selects the table's rows; every figure above stays over ALL closed rows of the version.
  const closedFiltered = filterActive
    ? closed.filter((p) => {
        const g = grossPctOf(p);
        return g !== null && (rmin === undefined || g >= rmin) && (rmax === undefined || g < rmax);
      })
    : closed;
  const closedPage = pageSlice([...closedFiltered].sort(byExitDesc), page, BOOK_CLOSED_PAGE_SIZE);

  return {
    nowMs,
    book,
    ruleTag: RULE_TAGS[book],
    ruleId: rule?.ruleId ?? null,
    description: describeRule(rule),
    access,
    withheld: access === 'entry-only' ? withheldReason(book) : null,
    selection: sel,
    counts: {
      entries: all.length,
      open: open.length,
      closed: closed.length,
      long: all.filter((p) => p.side === 'long').length,
      short: all.filter((p) => p.side === 'short').length,
    },
    exitReasons,
    orders: orderCounts,
    result: resultOf(book, access, closed),
    btc: btcBook,
    pair,
    performance,
    positions: [...open, ...closedPage.slice].map((p) => {
      const rowAccess = ctx.rowAccess(p.book, p.engineVersion);
      return { position: projectPosition(p, rowAccess), access: rowAccess };
    }),
    ...(series !== undefined ? { series } : {}),
    ...(filterActive ? { resultFilter: { min: rmin ?? null, max: rmax ?? null } } : {}),
    closedTotal: closedFiltered.length,
    page: closedPage.page,
    pageCount: closedPage.pageCount,
    truncated: openRead.truncated || closedRead.truncated,
  };
}

// ----- Versions -----

/** No interval or dispersion of a mean below this many trades: a sd of a handful of trades reads as certainty. */
export const STATS_MIN_N = 30;

export interface CellStats {
  /** Gross % per trade (gross-pct books) or net USDT per trade (net-usdt books), same values as resultOf. */
  mean: number;
  /** Sample sd of the same values, null when n < 2. */
  sd: number | null;
  n: number;
  /** mean +- 1.96 * sd / sqrt(n), only when n >= STATS_MIN_N. */
  interval: [number, number] | null;
  /** Share of trades with result > 0 among those with a recorded result. */
  hitRate: number | null;
  avgHoldMs: number | null;
  /** USDT, mean over trades with recorded fees. */
  feesPerTrade: number | null;
  /** Counts by exitCategory(exitReason), over every closed row of the cell. */
  exits: Partial<Record<ExitCategory, number>>;
}

export interface VersionCell {
  book: TraderBook;
  version: number;
  /** Closed positions of the book in the version. Always present. */
  closed: number;
  /** Entries by UTC day start ms, from entryT of the open and closed rows. Always present (counts only). */
  entriesPerDay: { day: number; long: number; short: number }[];
  /** Static twins only: that version's closed-pair count and the minimum for a shown result. */
  pairs?: { signal: PairSignal; closed: number; min: number };
  /** Only when that version's bookAccess(book) === 'full'. */
  result?: BookResult;
  /** Same condition. */
  stats?: CellStats;
  /** Set exactly when result/stats are absent because of access. */
  withheld?: WithheldReason;
  /** The book hit the per-book read cap: counts cover only its newest rows. */
  truncated?: true;
}

export interface PairDiff {
  signal: PairSignal;
  version: number;
  staticBook: TraderBook;
  dynamicBook: TraderBook;
  closedPairs: number;
  min: number;
  /**
   * The dynamic-minus-static mean diff and its interval, only when the version's report has means (>= min pairs).
   * A FRACTION of entry notional, net of fees and funding (PairMeans.diff): multiply by 100 for percent.
   */
  diff?: { mean: number; interval: [number, number] | null };
}

export interface RuleSettingRow {
  group: 'signal' | 'exit' | 'order' | 'weights';
  key: string;
  label: string;
  values: Partial<Record<TraderBook, { short: string; full: string }>>;
}

export interface VersionsData {
  nowMs: number;
  /** Descending, every version that has started. */
  versions: number[];
  /** ENGINE_VERSION. */
  current: number;
  /**
   * One per (rule book, version) where the book existed in that version: it has at least one position (open or
   * closed) with that engineVersion, or a later one. Cells before a book's first version are omitted.
   */
  cells: VersionCell[];
  pairDiffs: PairDiff[];
  /** Settings of the current code config (labelled by the caller "engine version <engineVersion> (current)"). */
  ruleSettings: { engineVersion: number; twins: Partial<Record<TraderBook, TraderBook>>; rows: RuleSettingRow[] };
  truncatedBooks: TraderBook[];
}

/** The values a cell's mean is over: realised P&L for net-usdt books, gross % per trade for the rest (as resultOf). */
function cellResultValues(book: TraderBook, closed: readonly TraderPositionRecord[]): number[] {
  if (NET_USDT_BOOKS.has(book)) {
    return closed.filter((p) => typeof p.realisedPnl === 'number').map((p) => p.realisedPnl as number);
  }
  return closed
    .filter((p) => typeof p.exitPrice === 'number' && p.entryPrice > 0)
    .map((p) => sideSign(p.side) * ((p.exitPrice as number) / p.entryPrice - 1) * 100);
}

function cellStats(book: TraderBook, closed: readonly TraderPositionRecord[]): CellStats | null {
  const values = cellResultValues(book, closed);
  if (values.length === 0) return null;
  const n = values.length;
  const mean = values.reduce((a, b) => a + b, 0) / n;
  const sd = n < 2 ? null : Math.sqrt(values.reduce((s, v) => s + (v - mean) * (v - mean), 0) / (n - 1));
  const half = sd === null ? null : (1.96 * sd) / Math.sqrt(n);
  const holds = closed.filter((p) => typeof p.exitT === 'number').map((p) => (p.exitT as number) - p.entryT);
  const fees = closed.filter((p) => typeof p.fees === 'number').map((p) => p.fees);
  const exits: Partial<Record<ExitCategory, number>> = {};
  for (const p of closed) {
    const key = pairExitCategory(p.exitReason);
    exits[key] = (exits[key] ?? 0) + 1;
  }
  return {
    mean,
    sd,
    n,
    interval: n >= STATS_MIN_N && half !== null ? [mean - half, mean + half] : null,
    hitRate: values.filter((v) => v > 0).length / n,
    avgHoldMs: holds.length === 0 ? null : holds.reduce((a, b) => a + b, 0) / holds.length,
    feesPerTrade: fees.length === 0 ? null : fees.reduce((a, b) => a + b, 0) / fees.length,
    exits,
  };
}

const DAY_MS = 86_400_000;

function entriesPerDayOf(rows: readonly TraderPositionRecord[]): { day: number; long: number; short: number }[] {
  const days = new Map<number, { day: number; long: number; short: number }>();
  for (const p of rows) {
    const day = Math.floor(p.entryT / DAY_MS) * DAY_MS;
    const slot = days.get(day) ?? { day, long: 0, short: 0 };
    if (p.side === 'long') slot.long += 1;
    else if (p.side === 'short') slot.short += 1;
    days.set(day, slot);
  }
  return [...days.values()].sort((a, b) => a.day - b.day);
}

/**
 * Every rule book by every engine version it ran in: counts always, a result and its statistics only where that
 * version's own access is full (a static twin opens only in a version whose pair reached PAIR_MIN_N, and a
 * withheld cell carries no result keys at all). Read-only; the same access rules as every other view.
 */
export async function buildVersions(deps: ViewDeps): Promise<VersionsData> {
  const nowMs = deps.now();
  const starts = await read<TraderAuditRecord[]>(deps, { name: 'audit', kind: 'engine_start', limit: ROW_CAP });
  const points = starts.map((s) => ({ t: s.t, engineVersion: s.engineVersion }));
  const base = selectionFromStarts(points, ENGINE_VERSION, nowMs);

  // Open rows are read before closed rows (openThenClosed). A position that closes between the two reads
  // shows in both; the closed record wins.
  const [openRead, closedRead] = await openThenClosed(
    () => readPositionsAllBooks(deps, 'open'),
    () => readPositionsAllBooks(deps, 'closed'),
  );
  const closedIds = new Set(closedRead.rows.map((p) => p.positionId));
  const openRows = openRead.rows.filter((p) => !closedIds.has(p.positionId));

  const books = TRADER_BOOKS.filter((b) => b !== 'manual');
  const byBookVersion = new Map<string, { open: TraderPositionRecord[]; closed: TraderPositionRecord[] }>();
  for (const [list, status] of [
    [openRows, 'open'],
    [closedRead.rows, 'closed'],
  ] as const) {
    for (const p of list) {
      const key = `${p.book}|${p.engineVersion}`;
      const slot = byBookVersion.get(key) ?? { open: [], closed: [] };
      slot[status].push(p);
      byBookVersion.set(key, slot);
    }
  }

  // A pair is read only where it can matter: for a version, the signals whose both books have a position in
  // it. A signal not read counts as no report (closedPairs 0), so its static twin stays entry-only.
  const hasRows = (book: TraderBook, v: number) => {
    const rows = byBookVersion.get(`${book}|${v}`);
    return (rows?.open.length ?? 0) + (rows?.closed.length ?? 0) > 0;
  };
  const signalsFor = (v: number): PairSignal[] =>
    (Object.keys(PAIR_SIGNALS) as PairSignal[]).filter(
      (signal) => hasRows(PAIR_SIGNALS[signal].staticBook, v) && hasRows(PAIR_SIGNALS[signal].dynamicBook, v),
    );

  // The versions are few: run their access contexts in parallel; the pair cache keeps repeated reads cheap.
  const contexts = await Promise.all(
    base.versions.map(async (v) => {
      const sel = selectionFromStarts(points, v, nowMs);
      const signals = signalsFor(v);
      return { version: v, sel, signals, ctx: await accessContext(deps, sel, nowMs, signals) };
    }),
  );

  const truncatedSet = new Set([...openRead.truncatedBooks, ...closedRead.truncatedBooks]);
  const ctxByVersion = new Map(contexts.map((c) => [c.version, c]));

  const cells: VersionCell[] = [];
  for (const book of books) {
    // The book existed from the first version in which it has any position.
    let firstVersion: number | null = null;
    for (const p of [...openRows, ...closedRead.rows]) {
      if (p.book === book && (firstVersion === null || p.engineVersion < firstVersion)) firstVersion = p.engineVersion;
    }
    if (firstVersion === null) continue;
    for (const v of base.versions) {
      if (v < firstVersion) continue;
      const entry = ctxByVersion.get(v);
      if (!entry) continue;
      const rows = byBookVersion.get(`${book}|${v}`) ?? { open: [], closed: [] };
      const cell: VersionCell = {
        book,
        version: v,
        closed: rows.closed.length,
        entriesPerDay: entriesPerDayOf([...rows.open, ...rows.closed]),
      };
      // The pair count is reported only when the pair was actually read for the version: a signal filtered
      // out (a book of the pair has no row in it) is unknown, not zero.
      const signal = isStaticTwin(book) ? (STATIC_TWIN_SIGNAL[book] ?? null) : null;
      if (signal !== null && entry.signals.includes(signal)) {
        cell.pairs = { signal, closed: entry.ctx.pairs[signal]?.closedPairs ?? 0, min: PAIR_MIN_N };
      }
      const access = entry.ctx.bookAccess(book);
      if (access === 'full') {
        cell.result = resultOf(book, access, rows.closed);
        const stats = cellStats(book, rows.closed);
        if (stats !== null) cell.stats = stats;
      } else {
        cell.withheld = withheldReason(book) ?? 'pairs';
      }
      if (truncatedSet.has(book)) cell.truncated = true;
      cells.push(cell);
    }
  }

  const pairDiffs: PairDiff[] = [];
  for (const { version, sel, ctx } of contexts) {
    for (const [signal, pair] of Object.entries(PAIR_SIGNALS) as [PairSignal, (typeof PAIR_SIGNALS)[PairSignal]][]) {
      // Only where both books existed in the version.
      if (!byBookVersion.has(`${pair.staticBook}|${version}`) || !byBookVersion.has(`${pair.dynamicBook}|${version}`)) continue;
      const report = ctx.pairs[signal];
      const diff: PairDiff = {
        signal,
        version,
        staticBook: pair.staticBook,
        dynamicBook: pair.dynamicBook,
        closedPairs: report?.closedPairs ?? 0,
        min: PAIR_MIN_N,
      };
      // Comparative values publish only where BOTH books have full access in the version: a visible static
      // mean plus a diff would hand the withheld dynamic's mean out. means is the newest segment's report:
      // with more than one segment it covers only part of the version, so a diff is given only when the
      // version ran in one segment.
      const means = report?.means ?? null;
      const bothFull = ctx.bookAccess(pair.staticBook) === 'full' && ctx.bookAccess(pair.dynamicBook) === 'full';
      if (means !== null && bothFull && sel.accessSegments.length === 1) {
        const half =
          means.n >= STATS_MIN_N && means.diffSd !== null ? (1.96 * means.diffSd) / Math.sqrt(means.n) : null;
        diff.diff = { mean: means.diff, interval: half === null ? null : [means.diff - half, means.diff + half] };
      }
      pairDiffs.push(diff);
    }
  }

  return {
    nowMs,
    versions: base.versions,
    current: ENGINE_VERSION,
    cells,
    pairDiffs,
    ruleSettings: ruleSettings(),
    truncatedBooks: [...truncatedSet],
  };
}

// ----- Demo, signals, engine, live -----

export interface DemoRead {
  state: TraderDemoState;
  positions: { symbol: string; qty: number }[];
  fromMs: number;
  toMs: number;
  summary: DemoSummary;
  truncated: boolean;
  rows: TraderDemoOrderRecord[];
  note: string;
}

export interface DemoData {
  nowMs: number;
  demo: DemoRead;
}

export async function buildDemo(deps: ViewDeps): Promise<DemoData> {
  // The demo follower repeats the control book only, which is a full-access book.
  return { nowMs: deps.now(), demo: await read<DemoRead>(deps, { name: 'demo', limit: 50 }) };
}

export async function buildSignals(deps: ViewDeps) {
  const nowMs = deps.now();
  const [{ ctx }, raw] = await Promise.all([
    selectAndAccess(deps, ENGINE_VERSION, nowMs),
    read<{
      state: TraderSignalState;
      posts: Record<string, number>;
      records: { rule: string; book: TraderBook; ruleId: string; record: SignalRecord; truncated: boolean }[];
      signals: TraderSignalRecord[];
      note: string;
    }>(deps, { name: 'signals', limit: 50 }),
  ]);
  return {
    nowMs,
    state: raw.state,
    posts: raw.posts,
    note: raw.note,
    records: raw.records.map((r) => {
      // A record spans every version (the notifier's newest closed signals), so only a full-access book shows it.
      const access: BookAccess = FULL_ACCESS_BOOKS.has(r.book) ? 'full' : 'entry-only';
      return { ...r, access, withheld: access === 'entry-only' ? withheldReason(r.book) : null, record: projectSignalRecord(r.record, access) };
    }),
    signals: raw.signals.map((s) => {
      // A signal row names its book as a plain string; a name the engine does not know is treated as withheld.
      const access: BookAccess = (TRADER_BOOKS as readonly string[]).includes(s.book) ? ctx.rowAccess(s.book as TraderBook, s.engineVersion) : 'entry-only';
      return { signal: projectSignal(s, access), access };
    }),
  };
}

export async function buildEngine(deps: ViewDeps, params: URLSearchParams) {
  const nowMs = deps.now();
  const kind = params.get('kind') || undefined;
  if (kind !== undefined && !/^[a-z0-9_]{1,64}$/.test(kind)) throw new ViewParamError('kind is malformed');
  const [{ ctx }, starts, audit] = await Promise.all([
    selectAndAccess(deps, ENGINE_VERSION, nowMs),
    read<TraderAuditRecord[]>(deps, { name: 'audit', kind: 'engine_start', limit: 50 }),
    read<TraderAuditRecord[]>(deps, { name: 'audit', kind, limit: 100 }),
  ]);
  return {
    nowMs,
    engineVersion: ENGINE_VERSION,
    changes: ENGINE_CHANGES,
    starts: starts.map((s) => ({ t: s.t, engineVersion: s.engineVersion, appendReadings: s.detail.appendReadings ?? null })),
    audit: audit.map((r) => projectAudit(r, ctx.detailAccess)),
  };
}

export type LiveRowKind = 'trade' | 'would-have-sent' | 'skipped';

export function liveRowKind(trade: Pick<LiveTradeRecord, 'phase' | 'endReason'>): LiveRowKind {
  if (trade.phase !== 'ended') return 'trade';
  return trade.endReason === 'disabled' ? 'would-have-sent' : 'skipped';
}

export async function buildLive(deps: ViewDeps) {
  const raw = await read<{
    venues: {
      venue: 'demo' | 'live';
      state: LiveState;
      active: LiveTradeRecord[];
      summary: LiveSummary;
      finished: LiveTradeRecord[];
      openOrders: LiveOrderRecord[];
      activeFigures?: Record<string, LiveTradeFigures>;
      finishedFigures?: Record<string, LiveTradeFigures>;
      summaryWindow?: { finishedRead: number; cap: number };
    }[];
    note: string;
  }>(deps, { name: 'live', limit: 50 });
  // The live follower trades only the dynamic books, which are full-access books.
  return {
    nowMs: deps.now(),
    note: raw.note,
    venues: raw.venues.map((v) => {
      // A row without figures (an older reader of the command) carries null, never a figure made up here.
      const tag = (figures: Record<string, LiveTradeFigures> | undefined) => (t: LiveTradeRecord) => ({
        trade: t,
        kind: liveRowKind(t),
        figures: figures?.[t.tradeId] ?? null,
      });
      const finished = v.finished.map(tag(v.finishedFigures));
      return {
        venue: v.venue,
        state: v.state,
        summary: v.summary,
        summaryWindow: v.summaryWindow ?? null,
        openOrders: v.openOrders,
        active: v.active.map(tag(v.activeFigures)),
        finished,
        counts: {
          trades: finished.filter((f) => f.kind === 'trade').length + v.active.length,
          wouldHaveSent: finished.filter((f) => f.kind === 'would-have-sent').length,
          skipped: finished.filter((f) => f.kind === 'skipped').length,
        },
        neverUsed: v.state.heartbeatAt === null && v.state.enabled === null && v.active.length === 0 && v.finished.length === 0,
      };
    }),
  };
}

export type ExplainData = Awaited<ReturnType<typeof buildExplain>>;
export type SignalsData = Awaited<ReturnType<typeof buildSignals>>;
export type EngineData = Awaited<ReturnType<typeof buildEngine>>;
export type LiveData = Awaited<ReturnType<typeof buildLive>>;

export async function buildView(view: TraderView, params: URLSearchParams, deps: ViewDeps = defaultViewDeps()): Promise<unknown> {
  switch (view) {
    case 'overview':
      return buildOverview(deps, params);
    case 'positions':
      return buildPositions(deps, params);
    case 'book':
      return buildBook(deps, params);
    case 'demo':
      return buildDemo(deps);
    case 'signals':
      return buildSignals(deps);
    case 'engine':
      return buildEngine(deps, params);
    case 'live':
      return buildLive(deps);
    case 'explain':
      return buildExplain(deps, params);
    case 'trail':
      return buildTrail(deps, params);
    case 'versions':
      return buildVersions(deps);
  }
}
