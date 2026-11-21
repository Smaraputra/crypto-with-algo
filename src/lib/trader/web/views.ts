/**
 * The read-only data of the /trader pages. Every trader read goes through runTraderCommand with via 'web'
 * (read commands only, no audit row), and every row of a book passes through visibility.ts before it is
 * returned, so an entry-only book never leaves the server with a return or its inputs.
 */
import { runTraderCommand, defaultTraderDeps, type TraderCliDeps } from '@/lib/trader/commands';
import type { TraderCommand } from '@/lib/trader/cli-core';
import { PAIR_MIN_N, PAIR_SIGNALS, type PairReport, type PairSignal } from '@/lib/trader/pairs';
import { BOOK_RULES, type BookRuleConfig } from '@/lib/trader/rules-tail';
import { describeControlRule, describeFlipRule, describeTailRule } from '@/lib/trader/signals/types';
import type { SignalRecord } from '@/lib/trader/signals/record';
import type { TraderSignalRecord, TraderSignalState } from '@/lib/trader/signals/types';
import type { TraderDemoOrderRecord, TraderDemoState } from '@/lib/trader/demo/types';
import type { DemoSummary } from '@/lib/trader/demo/plan';
import type { LiveSummary } from '@/lib/trader/live/summary';
import type { BookPerformance } from '@/lib/trader/queries';
import type { LiveState, LiveTradeRecord, LiveOrderRecord } from '@/lib/trader/live/types';
import { ENGINE_VERSION, ENGINE_CHANGES } from '@/lib/trader/version';
import {
  TRADER_BOOKS,
  type TraderAuditRecord,
  type TraderBook,
  type TraderEngineState,
  type TraderOrderRecord,
  type TraderPositionRecord,
} from '@/lib/trader/types';
import { btcAdjusted, type BtcAdjustedOptions } from './btc-adjusted';
import { deployWindow, type DeployWindow } from './deploy-window';
import { buildHealth, type HealthItem } from './health';
import { getMarketContext, type MarketContext } from './market-context';
import { getMarks } from './marks';
import { versionWindow, type VersionWindow } from './version-window';
import {
  accessFor,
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

export const TRADER_VIEWS = ['overview', 'positions', 'book', 'demo', 'signals', 'engine', 'live', 'explain'] as const;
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
}

export function defaultViewDeps(): ViewDeps {
  return { now: Date.now, trader: defaultTraderDeps(), marketContext: getMarketContext, marks: getMarks, btc: {} };
}

/** The most rows one read returns; a view that hits it says so (`truncated`). */
const ROW_CAP = 1000;
const NOISE_AUDIT_KINDS: ReadonlySet<string> = new Set(['evaluate', 'api_call', 'cli_call']);

/** The one way a view reads the trader. `via` is fixed to 'web' here and nowhere else. */
async function read<T>(deps: ViewDeps, command: TraderCommand): Promise<T> {
  if (command.name === 'performance') {
    throw new Error('performance is read through readPerformance, which checks the book access first');
  }
  return (await runTraderCommand({ command, caller: 'web' }, deps.trader, 'web')) as T;
}

/** A book's performance (net P&L, fees, funding): only for a full-access book, never for an entry-only one. */
async function readPerformance(deps: ViewDeps, ctx: AccessContext, book: TraderBook, window: VersionWindow | null): Promise<BookPerformance | null> {
  if (ctx.accessOf(book) !== 'full' || window === null) return null;
  return (await runTraderCommand({ command: { name: 'performance', book, fromMs: window.fromMs, toMs: window.toMs }, caller: 'web' }, deps.trader, 'web')) as BookPerformance;
}

// ----- Version and access -----

export interface VersionSelection {
  version: number | 'all';
  window: VersionWindow | null;
  /**
   * The window the book access is judged on. Versions are not one series, so 'all' is judged on the current
   * engine version alone: pairs summed across versions never unlock a static twin.
   */
  accessWindow: VersionWindow | null;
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

async function selectVersion(deps: ViewDeps, version: number | 'all', nowMs: number): Promise<VersionSelection> {
  const starts = await read<TraderAuditRecord[]>(deps, { name: 'audit', kind: 'engine_start', limit: ROW_CAP });
  const points = starts.map((s) => ({ t: s.t, engineVersion: s.engineVersion }));
  const versions = [...new Set(points.map((p) => p.engineVersion))].sort((a, b) => b - a);
  return {
    version,
    window: versionWindow(points, version, nowMs),
    accessWindow: versionWindow(points, version === 'all' ? ENGINE_VERSION : version, nowMs),
    versions,
  };
}

type PairRead = { signal: PairSignal } & PairReport;

interface AccessContext {
  pairs: Record<PairSignal, PairRead | null>;
  closedPairs: Partial<Record<PairSignal, number>>;
  accessOf: (book: TraderBook) => BookAccess;
}

/** The pair reports of the access window. An unknown window reads no pair, so every static twin stays entry-only. */
async function accessContext(deps: ViewDeps, sel: VersionSelection): Promise<AccessContext> {
  const signals = Object.keys(PAIR_SIGNALS) as PairSignal[];
  const pairs = {} as Record<PairSignal, PairRead | null>;
  const closedPairs: Partial<Record<PairSignal, number>> = {};
  for (const signal of signals) {
    if (!sel.accessWindow) {
      pairs[signal] = null;
      continue;
    }
    const report = await read<PairRead>(deps, { name: 'pairs', signal, fromMs: sel.accessWindow.fromMs, toMs: sel.accessWindow.toMs });
    pairs[signal] = report;
    closedPairs[signal] = report.closedPairs;
  }
  return { pairs, closedPairs, accessOf: (book) => accessFor(book, closedPairs) };
}

function inVersion(row: { engineVersion: number }, version: number | 'all'): boolean {
  return version === 'all' || row.engineVersion === version;
}

async function readPositions(deps: ViewDeps, q: { book?: TraderBook; status?: 'open' | 'closed' }) {
  const rows = await read<TraderPositionRecord[]>(deps, { name: 'positions', ...q, limit: ROW_CAP });
  return { rows, truncated: rows.length >= ROW_CAP };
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

async function openPositionRows(deps: ViewDeps, open: TraderPositionRecord[], accessOf: (b: TraderBook) => BookAccess): Promise<OpenPositionRow[]> {
  const fullSymbols = open.filter((p) => accessOf(p.book) === 'full').map((p) => p.symbol);
  const marks = fullSymbols.length > 0 ? await deps.marks(fullSymbols) : {};
  return open.map((p) => {
    const access = accessOf(p.book);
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

function recentEvents(rows: TraderAuditRecord[], accessOf: (b: TraderBook) => BookAccess, limit: number): TraderAuditRecord[] {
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
  beatBtc: { above: number; counted: number } | null;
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
    const net = closed.reduce((s, p) => s + (p.realisedPnl ?? 0), 0);
    return { basis: 'net-usdt', value: net, n: closed.length, withheld: null };
  }
  const gross = closed
    .filter((p) => typeof p.exitPrice === 'number' && p.entryPrice > 0)
    .map((p) => sideSign(p.side) * ((p.exitPrice as number) / p.entryPrice - 1) * 100);
  if (gross.length === 0) return { basis: 'none', value: null, n: 0, withheld: null };
  return { basis: 'gross-pct', value: gross.reduce((a, b) => a + b, 0) / gross.length, n: gross.length, withheld: null };
}

export async function buildOverview(deps: ViewDeps, params: URLSearchParams): Promise<OverviewData> {
  const nowMs = deps.now();
  const sel = await selectVersion(deps, parseVersion(params.get('version')), nowMs);
  const ctx = await accessContext(deps, sel);

  const status = await read<{
    state: TraderEngineState;
    heartbeatAgeMs: number | null;
    books: { book: TraderBook; openPositions: number; restingOrders: number }[];
  }>(deps, { name: 'status' });
  const demo = await read<{ state: TraderDemoState }>(deps, { name: 'demo', limit: 1 });
  const signals = await read<{ state: TraderSignalState }>(deps, { name: 'signals', limit: 1 });
  const live = await read<{ venues: { venue: 'demo' | 'live'; state: LiveState }[] }>(deps, { name: 'live', limit: 1 });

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
        enabled: v.state.enabled,
        heartbeatAt: v.state.heartbeatAt,
        lastReconcileOk: v.state.lastReconcileOk,
        nakedSymbols: v.state.nakedSymbols ?? [],
      })),
    },
    nowMs
  );
  const restingOrders = status.books.reduce((s, b) => s + b.restingOrders, 0);

  const openRead = await readPositions(deps, { status: 'open' });
  const closedRead = await readPositions(deps, { status: 'closed' });
  const open = openRead.rows;
  const closedAll = closedRead.rows.filter((p) => inVersion(p, sel.version));
  const openInVersion = open.filter((p) => inVersion(p, sel.version));

  const btc = await btcAdjusted(closedAll, deps.btc);
  const btcByBook = new Map(btc.books.map((b) => [b.book, b]));

  const books: BookRow[] = TRADER_BOOKS.map((book) => {
    const access = ctx.accessOf(book);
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
      beatBtc: book === 'p1a' || book === 'manual' || !btcBook ? null : { above: btcBook.above, counted: btcBook.counted },
      pairs: signal ? { signal, closed: pair?.closedPairs ?? 0, min: PAIR_MIN_N } : null,
    };
  });

  const audit = await read<TraderAuditRecord[]>(deps, { name: 'audit', limit: 200 });

  return {
    nowMs,
    health,
    deploy: deployWindow(nowMs, restingOrders),
    restingOrders,
    lastEvaluatedBarT: status.state.lastEvaluatedBarT ?? null,
    market: await deps.marketContext(nowMs),
    directions: {
      open: { long: open.filter((p) => p.side === 'long').length, short: open.filter((p) => p.side === 'short').length },
      closed: { long: closedAll.filter((p) => p.side === 'long').length, short: closedAll.filter((p) => p.side === 'short').length },
    },
    selection: sel,
    openPositions: await openPositionRows(deps, open, ctx.accessOf),
    books,
    btc: { minutesAsked: btc.minutesAsked, minutesFound: btc.minutesFound },
    events: recentEvents(audit, ctx.accessOf, 20),
    truncated: openRead.truncated || closedRead.truncated,
  };
}

// ----- Positions -----

export interface PositionsData {
  nowMs: number;
  selection: VersionSelection;
  open: OpenPositionRow[];
  closed: { position: ReturnType<typeof projectPosition>; access: BookAccess }[];
  truncated: boolean;
}

function parseBook(raw: string | null): TraderBook | undefined {
  if (raw === null || raw === '') return undefined;
  if (!(TRADER_BOOKS as readonly string[]).includes(raw)) throw new ViewParamError('unknown book');
  return raw as TraderBook;
}

export async function buildPositions(deps: ViewDeps, params: URLSearchParams): Promise<PositionsData> {
  const nowMs = deps.now();
  const sel = await selectVersion(deps, parseVersion(params.get('version')), nowMs);
  const ctx = await accessContext(deps, sel);
  const book = parseBook(params.get('book'));
  const symbol = params.get('symbol') || null;
  const status = params.get('status');
  if (status !== null && status !== '' && status !== 'open' && status !== 'closed') throw new ViewParamError('status must be open or closed');

  const keep = (p: TraderPositionRecord) => inVersion(p, sel.version) && (symbol === null || p.symbol === symbol);
  const openRead = status === 'closed' ? { rows: [], truncated: false } : await readPositions(deps, { book, status: 'open' });
  const closedRead = status === 'open' ? { rows: [], truncated: false } : await readPositions(deps, { book, status: 'closed' });
  return {
    nowMs,
    selection: sel,
    open: await openPositionRows(deps, openRead.rows.filter(keep), ctx.accessOf),
    closed: closedRead.rows.filter(keep).map((p) => {
      const access = ctx.accessOf(p.book);
      return { position: projectPosition(p, access), access };
    }),
    truncated: openRead.truncated || closedRead.truncated,
  };
}

// ----- Explain -----

export async function buildExplain(deps: ViewDeps, params: URLSearchParams) {
  const orderId = params.get('orderId');
  if (!orderId) throw new ViewParamError('orderId is required');
  const nowMs = deps.now();
  const sel = await selectVersion(deps, ENGINE_VERSION, nowMs);
  const ctx = await accessContext(deps, sel);
  const result = await read<ExplainResult | null>(deps, { name: 'explain', orderId });
  return { nowMs, explain: result ? projectExplain(result, ctx.accessOf) : null };
}

// ----- Book -----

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
  performance: BookPerformance | null;
  positions: { position: ReturnType<typeof projectPosition>; access: BookAccess }[];
  truncated: boolean;
}

function describeRule(rule: BookRuleConfig | undefined): string {
  if (!rule) return 'No rule: orders placed by an operator only.';
  if (rule.kind === 'threshold') return describeControlRule(rule);
  if (rule.kind === 'tail') return describeTailRule(rule);
  return describeFlipRule(rule);
}

function exitCategory(reason: string | null): string {
  if (!reason) return 'not recorded';
  const r = reason.toLowerCase();
  if (r.includes('time')) return 'time';
  if (r.includes('stop')) return 'stop';
  if (r.includes('liquidat')) return 'liquidation';
  if (r.includes('flatten')) return 'flatten';
  return 'information';
}

export async function buildBook(deps: ViewDeps, params: URLSearchParams): Promise<BookData> {
  const book = parseBook(params.get('book'));
  if (!book) throw new ViewParamError('book is required');
  const nowMs = deps.now();
  const sel = await selectVersion(deps, parseVersion(params.get('version')), nowMs);
  const ctx = await accessContext(deps, sel);
  const access = ctx.accessOf(book);
  const rule = BOOK_RULES.find((r) => r.book === book);

  const openRead = await readPositions(deps, { book, status: 'open' });
  const closedRead = await readPositions(deps, { book, status: 'closed' });
  const open = openRead.rows.filter((p) => inVersion(p, sel.version));
  const closed = closedRead.rows.filter((p) => inVersion(p, sel.version));
  const all = [...open, ...closed];

  const orders = (await read<TraderOrderRecord[]>(deps, { name: 'orders', book, limit: ROW_CAP })).filter((o) => inVersion(o, sel.version));
  const orderCounts: Record<string, number> = {};
  for (const o of orders.map((row) => projectOrder(row, access))) {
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
  const staticAccess = signal ? ctx.accessOf(PAIR_SIGNALS[signal].staticBook) : 'full';
  const pair = pairRead ? { ...projectPairReport(pairRead, staticAccess), min: PAIR_MIN_N } : null;

  let btcBook: ReturnType<typeof projectBtcBook> | null = null;
  if (book !== 'p1a' && book !== 'manual') {
    const btc = await btcAdjusted(closed, deps.btc);
    const found = btc.books.find((b) => b.book === book);
    btcBook = found ? projectBtcBook(found, access) : null;
  }

  const performance = await readPerformance(deps, ctx, book, sel.window);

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
    positions: all.slice(0, 200).map((p) => ({ position: projectPosition(p, access), access })),
    truncated: openRead.truncated || closedRead.truncated,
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
  const sel = await selectVersion(deps, ENGINE_VERSION, nowMs);
  const ctx = await accessContext(deps, sel);
  const raw = await read<{
    state: TraderSignalState;
    posts: Record<string, number>;
    records: { rule: string; book: TraderBook; ruleId: string; record: SignalRecord; truncated: boolean }[];
    signals: TraderSignalRecord[];
    note: string;
  }>(deps, { name: 'signals', limit: 50 });
  return {
    nowMs,
    state: raw.state,
    posts: raw.posts,
    note: raw.note,
    records: raw.records.map((r) => {
      const access = ctx.accessOf(r.book);
      return { ...r, access, withheld: access === 'entry-only' ? withheldReason(r.book) : null, record: projectSignalRecord(r.record, access) };
    }),
    signals: raw.signals.map((s) => {
      // A signal row names its book as a plain string; a name the engine does not know is treated as withheld.
      const access: BookAccess = (TRADER_BOOKS as readonly string[]).includes(s.book) ? ctx.accessOf(s.book as TraderBook) : 'entry-only';
      return { signal: projectSignal(s, access), access };
    }),
  };
}

export async function buildEngine(deps: ViewDeps, params: URLSearchParams) {
  const nowMs = deps.now();
  const kind = params.get('kind') || undefined;
  if (kind !== undefined && !/^[a-z0-9_]{1,64}$/.test(kind)) throw new ViewParamError('kind is malformed');
  const sel = await selectVersion(deps, ENGINE_VERSION, nowMs);
  const ctx = await accessContext(deps, sel);
  const starts = await read<TraderAuditRecord[]>(deps, { name: 'audit', kind: 'engine_start', limit: 50 });
  const audit = await read<TraderAuditRecord[]>(deps, { name: 'audit', kind, limit: 100 });
  return {
    nowMs,
    engineVersion: ENGINE_VERSION,
    changes: ENGINE_CHANGES,
    starts: starts.map((s) => ({ t: s.t, engineVersion: s.engineVersion, appendReadings: s.detail.appendReadings ?? null })),
    audit: audit.map((r) => projectAudit(r, ctx.accessOf)),
  };
}

export type LiveRowKind = 'trade' | 'would-have-sent' | 'skipped';

export function liveRowKind(trade: Pick<LiveTradeRecord, 'phase' | 'endReason'>): LiveRowKind {
  if (trade.phase !== 'ended') return 'trade';
  return trade.endReason === 'disabled' ? 'would-have-sent' : 'skipped';
}

export async function buildLive(deps: ViewDeps) {
  const raw = await read<{
    venues: { venue: 'demo' | 'live'; state: LiveState; active: LiveTradeRecord[]; summary: LiveSummary; finished: LiveTradeRecord[]; openOrders: LiveOrderRecord[] }[];
    note: string;
  }>(deps, { name: 'live', limit: 50 });
  // The live follower trades only the dynamic books, which are full-access books.
  return {
    nowMs: deps.now(),
    note: raw.note,
    venues: raw.venues.map((v) => {
      const tag = (t: LiveTradeRecord) => ({ trade: t, kind: liveRowKind(t) });
      const finished = v.finished.map(tag);
      return {
        venue: v.venue,
        state: v.state,
        summary: v.summary,
        openOrders: v.openOrders,
        active: v.active.map(tag),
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
  }
}
