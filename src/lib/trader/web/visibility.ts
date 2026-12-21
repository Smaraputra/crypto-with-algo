/**
 * What the read-only web pages may show of each paper book. The rules are the owner's standing ones
 * (`.claude/skills/trader-ops/`, engine.md and engine-versions.md): never a return of P1-A, and the static twins' results withheld
 * until their pair has PAIR_MIN_N closed pairs. A withheld figure's inputs are withheld too (an exit
 * fee implies the exit price), so every projection here is an ALLOW-list: a field added to a record
 * later stays hidden from an entry-only book until it is listed here on purpose.
 *
 * Runs on the server only. Nothing that leaves the server for an entry-only book bypasses these functions.
 */
import { PAIR_MIN_N, PAIR_SIGNALS, type PairReport, type PairSignal } from '@/lib/trader/pairs';
import type { SignalRecord } from '@/lib/trader/signals/record';
import type { TraderSignalRecord } from '@/lib/trader/signals/types';
import type {
  TraderAuditRecord,
  TraderBook,
  TraderFillRecord,
  TraderFundingRecord,
  TraderOrderRecord,
  TraderPositionRecord,
} from '@/lib/trader/types';

export type BookAccess = 'full' | 'entry-only';

/**
 * The books whose own record the owner already sees in full: the control's account, the operator book, and
 * every book with a Telegram rule in SIGNAL_RULES (the dynamic books, since engine version 8 the T80 variants
 * t80t, t80e and t80x, and since engine version 9 the take-profit books pc90p and t80ep, owner 2026-12-21),
 * whether or not it is still in POSTING_BOOKS since the channel was quieted on 2026-11-24, except P1-A,
 * which has a Telegram rule and is never full (the P1-A rule). Every other book, including one added later,
 * is entry-only by default: access fails closed.
 */
export const FULL_ACCESS_BOOKS: ReadonlySet<TraderBook> = new Set<TraderBook>([
  'control',
  'manual',
  't80d',
  'pc90d',
  'mt90d',
  'stfd',
  't80t',
  't80e',
  't80x',
  'pc90p',
  't80ep',
]);

/**
 * The static twin of each pair signal whose static side is NOT a full-access book: its results stay withheld
 * until the pair reaches PAIR_MIN_N closed pairs. Since engine version 8 three pairs use t80d (a full book) as
 * their static side, and those never make t80d a withheld twin.
 */
export const STATIC_TWIN_SIGNAL: Readonly<Partial<Record<TraderBook, PairSignal>>> = Object.fromEntries(
  (Object.entries(PAIR_SIGNALS) as [PairSignal, (typeof PAIR_SIGNALS)[PairSignal]][])
    .filter(([, pair]) => !FULL_ACCESS_BOOKS.has(pair.staticBook))
    .map(([signal, pair]) => [pair.staticBook, signal])
);

/** Why a figure is not shown, for the muted text on the page. */
export type WithheldReason = 'p1a-rule' | 'pairs';

export function isStaticTwin(book: TraderBook): boolean {
  return STATIC_TWIN_SIGNAL[book] !== undefined;
}

/**
 * The access of one book. `closedPairs` holds the closed pairs of each pair signal in ONE engine version
 * window (versions are not one series); a missing entry counts as zero.
 */
export function accessFor(book: TraderBook, closedPairs: Partial<Record<PairSignal, number>>): BookAccess {
  if (FULL_ACCESS_BOOKS.has(book)) return 'full';
  const signal = STATIC_TWIN_SIGNAL[book];
  if (book !== 'p1a' && signal !== undefined && (closedPairs[signal] ?? 0) >= PAIR_MIN_N) return 'full';
  return 'entry-only';
}

export function withheldReason(book: TraderBook): WithheldReason | null {
  if (FULL_ACCESS_BOOKS.has(book)) return null;
  return book === 'p1a' ? 'p1a-rule' : 'pairs';
}

function pick<T extends object, K extends keyof T>(row: T, keys: readonly K[]): Pick<T, K> {
  const out = {} as Pick<T, K>;
  for (const key of keys) {
    if (key in row) out[key] = row[key];
  }
  return out;
}

/*
 * `qty` is never kept for an entry-only book: every rule sizes a position at a fixed fraction of the book's
 * equity, so quantity times entry price gives the book's equity, which is its net record (and with a funding
 * rate it gives the funding amount). Opus review 2026-11-21, finding 1.
 */
const POSITION_KEEP = [
  'positionId',
  'book',
  'engineVersion',
  'ruleId',
  'symbol',
  'side',
  'entryPrice',
  'entryT',
  'leverage',
  'status',
  'exitT',
  'exitReason',
] as const satisfies readonly (keyof TraderPositionRecord)[];

export type EntryOnlyPosition = Pick<TraderPositionRecord, (typeof POSITION_KEEP)[number]> & {
  exitPlan: { timeStopAt: number | null };
};

export function projectPosition(
  row: TraderPositionRecord,
  access: BookAccess
): TraderPositionRecord | EntryOnlyPosition {
  if (access === 'full') return row;
  return { ...pick(row, POSITION_KEEP), exitPlan: { timeStopAt: row.exitPlan?.timeStopAt ?? null } };
}

const ORDER_KEEP = [
  'orderId',
  'book',
  'engineVersion',
  'ruleId',
  'symbol',
  'side',
  'type',
  'role',
  'status',
  'positionId',
  'signalBarT',
  'replacesOrderId',
  'reason',
  'createdAt',
  'expiresAt',
  'closedAt',
] as const satisfies readonly (keyof TraderOrderRecord)[];

export function projectOrder(row: TraderOrderRecord, access: BookAccess) {
  return access === 'full' ? row : pick(row, ORDER_KEEP);
}

const FILL_KEEP = [
  'fillId',
  'orderId',
  'book',
  'engineVersion',
  'symbol',
  'side',
  'liquidity',
  't',
] as const satisfies readonly (keyof TraderFillRecord)[];

export function projectFill(row: TraderFillRecord, access: BookAccess) {
  return access === 'full' ? row : pick(row, FILL_KEEP);
}

const FUNDING_KEEP = [
  'positionId',
  'book',
  'symbol',
  'fundingTime',
  'rate',
  'markSource',
  'side',
  'recordedAt',
] as const satisfies readonly (keyof TraderFundingRecord)[];

export function projectFunding(row: TraderFundingRecord, access: BookAccess) {
  return access === 'full' ? row : pick(row, FUNDING_KEEP);
}

/**
 * The detail keys an audit row of an entry-only book keeps: identifiers only. No price, amount or quantity,
 * and no `reason` or `cause` either: a risk_block reason such as daily_loss_stop states that the book lost a
 * share of its equity (Opus review 2026-11-21, finding 4).
 */
export const ENTRY_ONLY_AUDIT_KEYS = ['orderId', 'positionId', 'symbol', 'role', 'side', 'type', 'status', 'replacesOrderId'] as const;

/**
 * An audit row. Rows without a book (engine_start, flatten_done, reading_mismatch, books_not_configured)
 * carry no return of a book and pass unchanged; `accessOf` decides for a row that names one.
 */
export function projectAudit(
  row: TraderAuditRecord,
  accessOf: (book: TraderBook, engineVersion: number) => BookAccess
): TraderAuditRecord {
  if (row.book === null || accessOf(row.book, row.engineVersion) === 'full') return row;
  const detail: Record<string, unknown> = {};
  for (const key of ENTRY_ONLY_AUDIT_KEYS) {
    if (key in row.detail) detail[key] = row.detail[key];
  }
  return { ...row, detail };
}

const SIGNAL_KEEP = [
  'positionId',
  'book',
  'ruleId',
  'engineVersion',
  'symbol',
  'side',
  'signalBarT',
  'entryT',
  'entryPrice',
  'score',
  'engineReason',
  'timeStopAt',
  'levels',
  'managed',
  'reasons',
  'firstSeenAt',
  'postable',
  'trackedUntil',
  'finished',
  'createdAt',
  'updatedAt',
] as const satisfies readonly (keyof TraderSignalRecord)[];

export type EntryOnlySignal = Pick<TraderSignalRecord, (typeof SIGNAL_KEEP)[number]> & {
  closed: { exitT: number; exitReason: string | null } | null;
};

/** A notifier signal row. An entry-only book loses its close prices and result, its level touches and its demo prices. */
export function projectSignal(row: TraderSignalRecord, access: BookAccess): TraderSignalRecord | EntryOnlySignal {
  if (access === 'full') return row;
  return {
    ...pick(row, SIGNAL_KEEP),
    closed: row.closed ? { exitT: row.closed.exitT, exitReason: row.closed.exitReason ?? null } : null,
  };
}

/** The notifier's running record of a rule: an entry-only book keeps only its count of closed signals. */
export function projectSignalRecord(record: SignalRecord, access: BookAccess): SignalRecord | { closed: number } {
  return access === 'full' ? record : { closed: record.closed };
}

/**
 * A pair report: its means are a return of the pair's books, so they go while either side is entry-only.
 * `reason` overrides the withheld text for the case where the count is not the cause (a side is entry-only
 * at any count).
 */
export function projectPairReport<T extends Pick<PairReport, 'means' | 'meansWithheld'>>(
  report: T,
  staticAccess: BookAccess,
  reason?: string
): T {
  if (staticAccess === 'full') return report;
  return { ...report, means: null, meansWithheld: report.meansWithheld ?? reason ?? `fewer than ${PAIR_MIN_N} closed pairs` };
}

export interface ExplainResult {
  order: TraderOrderRecord;
  fills: TraderFillRecord[];
  position: TraderPositionRecord | null;
  audit: TraderAuditRecord[];
  [extra: string]: unknown;
}

/** The trail of one order, every part projected by the access of the order's book in the order's engine version. */
export function projectExplain(result: ExplainResult, accessOf: (book: TraderBook, engineVersion: number) => BookAccess) {
  const access = accessOf(result.order.book, result.order.engineVersion);
  return {
    ...result,
    order: projectOrder(result.order, access),
    fills: result.fills.map((f) => projectFill(f, access)),
    position: result.position ? projectPosition(result.position, access) : null,
    audit: result.audit.map((a) => projectAudit(a, accessOf)),
  };
}

/**
 * The beat-BTC record of a book. An entry-only book keeps its counts of trades only: the per-trade rows, the
 * means and how many trades beat BTC are results, withheld like the others (owner 2026-11-22).
 */
export function projectBtcBook<
  T extends { book: TraderBook; closed: number; counted: number; above: number; long: number; short: number },
>(row: T, access: BookAccess): T | Pick<T, 'book' | 'closed' | 'counted' | 'long' | 'short'> {
  if (access === 'full') return row;
  return { book: row.book, closed: row.closed, counted: row.counted, long: row.long, short: row.short };
}
