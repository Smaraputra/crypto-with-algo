import { describe, expect, it } from 'vitest';
import { PAIR_MIN_N, type PairReport } from '@/lib/trader/pairs';
import { TRADER_BOOKS, type TraderAuditRecord, type TraderBook, type TraderFillRecord, type TraderFundingRecord, type TraderOrderRecord, type TraderPositionRecord } from '@/lib/trader/types';
import type { TraderSignalRecord } from '@/lib/trader/signals/types';
import {
  FULL_ACCESS_BOOKS,
  STATIC_TWIN_SIGNAL,
  accessFor,
  isStaticTwin,
  projectAudit,
  projectBtcBook,
  projectExplain,
  projectFill,
  projectFunding,
  projectOrder,
  projectPairReport,
  projectPosition,
  projectSignal,
  projectSignalRecord,
  withheldReason,
  type BookAccess,
} from './visibility';

/**
 * Sentinels: every withheld field carries a value that appears nowhere else, so a leak is found by value,
 * not by a key list that could repeat the implementation's own mistake.
 */
const S = {
  exitPrice: 91111.11,
  realisedPnl: 92222.22,
  fees: 93333.33,
  funding: 94444.44,
  liquidationPrice: 95555.55,
  stopPrice: 96666.66,
  limitPrice: 97777.77,
  fillPrice: 98888.88,
  fillFee: 99999.99,
  bid: 81111.11,
  ask: 82222.22,
  amount: 83333.33,
  markPrice: 84444.44,
  grossPct: 85555.55,
  touchT: 86666.66,
  demoAvg: 87777.77,
  meanGrossPct: 88888.88,
  auditPrice: 71111.11,
  auditPnl: 72222.22,
  auditNotional: 73333.33,
  diff: 74444.44,
  qty: 61111.11,
} as const;
const SENTINELS = Object.values(S);

function leaks(value: unknown): number[] {
  const text = JSON.stringify(value);
  return SENTINELS.filter((s) => text.includes(String(s)));
}

const position = (book: TraderBook): TraderPositionRecord =>
  ({
    positionId: `pos-${book}`,
    book,
    engineVersion: 7,
    ruleId: `rule-${book}`,
    symbol: 'ETHUSDT',
    side: 'short',
    qty: S.qty,
    entryPrice: 1651.91,
    entryT: 1795262487596,
    leverage: 1,
    liquidationPrice: S.liquidationPrice,
    exitPlan: { timeStopAt: 1795320000000, stopPrice: S.stopPrice },
    status: 'closed',
    exitPrice: S.exitPrice,
    exitT: 1795320001000,
    exitReason: 'time stop',
    fees: S.fees,
    funding: S.funding,
    realisedPnl: S.realisedPnl,
  }) as unknown as TraderPositionRecord;

const order = (book: TraderBook): TraderOrderRecord =>
  ({
    orderId: `ord-${book}`,
    book,
    engineVersion: 7,
    ruleId: `rule-${book}`,
    symbol: 'ETHUSDT',
    side: 'buy',
    type: 'limit',
    role: 'exit',
    limitPrice: S.limitPrice,
    qty: S.qty,
    status: 'filled',
    positionId: `pos-${book}`,
    signalBarT: 1795248000000,
    replacesOrderId: null,
    reason: 'time stop',
    createdAt: 1795320000000,
    expiresAt: null,
    closedAt: 1795320001000,
    closeReason: null,
  }) as unknown as TraderOrderRecord;

const fill = (book: TraderBook): TraderFillRecord =>
  ({
    fillId: `fill-${book}`,
    orderId: `ord-${book}`,
    book,
    engineVersion: 7,
    symbol: 'ETHUSDT',
    side: 'buy',
    price: S.fillPrice,
    qty: S.qty,
    fee: S.fillFee,
    liquidity: 'taker',
    t: 1795320001000,
    bid: S.bid,
    ask: S.ask,
  }) as unknown as TraderFillRecord;

const fundingRow = (book: TraderBook): TraderFundingRecord =>
  ({
    positionId: `pos-${book}`,
    book,
    symbol: 'ETHUSDT',
    fundingTime: 1795248000000,
    rate: -0.0000244,
    markPrice: S.markPrice,
    markSource: 'venue',
    side: 'short',
    qty: S.qty,
    amount: S.amount,
    recordedAt: 1795248056000,
  }) as unknown as TraderFundingRecord;

const audit = (book: TraderBook | null, kind = 'position_closed'): TraderAuditRecord => ({
  t: 1795320001000,
  kind,
  caller: 'engine',
  engineVersion: 7,
  book,
  symbol: 'ETHUSDT',
  detail: {
    positionId: `pos-${book}`,
    orderId: `ord-${book}`,
    reason: 'daily_loss_stop',
    cause: 'daily_loss_stop',
    price: S.auditPrice,
    realisedPnl: S.auditPnl,
    notional: S.auditNotional,
    qty: S.qty,
    fee: S.fillFee,
    fees: S.fees,
    funding: S.funding,
  },
});

const signal = (book: TraderBook): TraderSignalRecord =>
  ({
    positionId: `pos-${book}`,
    book,
    ruleId: `rule-${book}`,
    engineVersion: 7,
    symbol: 'ETHUSDT',
    side: 'short',
    signalBarT: 1795233600000,
    entryT: 1795248986463,
    entryPrice: 1629.93,
    score: -16.9,
    engineReason: 'v8 trend on perp 4h bars -63.56 below its 180-day 20th percentile -62.16',
    timeStopAt: 1795334400000,
    levels: null,
    managed: null,
    reasons: null,
    firstSeenAt: 1795248990000,
    postable: true,
    trackedUntil: 1795334400000,
    touches: { tp1T: S.touchT, tp2T: null, sl1T: null, sl2T: null, ambiguous: false },
    closed: { exitT: 1795334401000, exitPrice: S.exitPrice, exitReason: 'time stop', realisedPnl: S.realisedPnl, grossPct: S.grossPct, exitKind: null },
    demo: { entryAvg: S.demoAvg, exitAvg: S.demoAvg },
    finished: true,
    createdAt: 1795248990000,
    updatedAt: 1795334401000,
  }) as unknown as TraderSignalRecord;

const NO_PAIRS = {};
const accessOf = (book: TraderBook): BookAccess => accessFor(book, NO_PAIRS);

describe('accessFor and withheldReason', () => {
  it('1. p1a is entry-only even with every pair past the minimum', () => {
    expect(accessFor('p1a', { t80: 1000, pc90: 1000, mt90: 1000, stf: 1000 })).toBe('entry-only');
    expect(withheldReason('p1a')).toBe('p1a-rule');
  });

  it.each(['t80', 'pc90', 'mt90', 'stf'] as const)('2. static twin %s is entry-only below PAIR_MIN_N and full from it', (book) => {
    expect(accessFor(book, {})).toBe('entry-only');
    expect(accessFor(book, { [book]: PAIR_MIN_N - 1 })).toBe('entry-only');
    expect(accessFor(book, { [book]: PAIR_MIN_N })).toBe('full');
    expect(withheldReason(book)).toBe('pairs');
  });

  it('3. a static twin is not unlocked by another pair reaching the minimum', () => {
    expect(accessFor('t80', { pc90: 500 })).toBe('entry-only');
  });

  it.each(['control', 'manual', 't80d', 'pc90d', 'mt90d', 'stfd', 't80t', 't80e', 't80x'] as const)('4. %s is full and has no withheld reason', (book) => {
    expect(accessFor(book, {})).toBe('full');
    expect(withheldReason(book)).toBeNull();
  });

  it('5b. engine version 8 pairs t80t, t80e and t80x against t80d: t80d is never a withheld twin, and the static twins are exactly the four original ones', () => {
    expect(isStaticTwin('t80d')).toBe(false);
    expect(Object.keys(STATIC_TWIN_SIGNAL).sort()).toEqual(['mt90', 'pc90', 'stf', 't80']);
  });

  it('5. access fails closed: the full books are exactly the six named ones, and a book the module does not know is entry-only', () => {
    expect([...FULL_ACCESS_BOOKS].sort()).toEqual(['control', 'manual', 'mt90d', 'pc90d', 'stfd', 't80d', 't80e', 't80t', 't80x']);
    expect(TRADER_BOOKS.filter((b) => accessFor(b, {}) === 'full').sort()).toEqual([...FULL_ACCESS_BOOKS].sort());
    expect(accessFor('xyz90' as TraderBook, { t80: 1000, pc90: 1000, mt90: 1000, stf: 1000 })).toBe('entry-only');
    expect(withheldReason('xyz90' as TraderBook)).toBe('pairs');
  });
});

describe('projections of an entry-only book leak no withheld value', () => {
  const entryOnly = TRADER_BOOKS.filter((b) => accessOf(b) === 'entry-only');

  it('6. the entry-only books by default are p1a, the four static twins and the two engine version 9 books (access fails closed for a book added later)', () => {
    expect([...entryOnly].sort()).toEqual(['mt90', 'p1a', 'pc90', 'pc90p', 'stf', 't80', 't80ep']);
  });

  it.each(entryOnly.map((b) => [b]))('7. %s: position, order, fill, funding, audit, signal and record carry no sentinel', (book) => {
    const projected = [
      projectPosition(position(book), 'entry-only'),
      projectOrder(order(book), 'entry-only'),
      projectFill(fill(book), 'entry-only'),
      projectFunding(fundingRow(book), 'entry-only'),
      projectAudit(audit(book), accessOf),
      projectSignal(signal(book), 'entry-only'),
      projectSignalRecord({ closed: 4, firstTarget: 1, firstStop: 2, firstNeither: 1, touched: { tp1: 1, tp2: 0, sl1: 2, sl2: 0 }, meanGrossPct: S.meanGrossPct }, 'entry-only'),
    ];
    expect(leaks(projected)).toEqual([]);
  });

  it('8. the entry-only position keeps entry, side, times, status and time stop, and never its quantity (qty x entry gives the equity)', () => {
    const p = projectPosition(position('t80'), 'entry-only');
    expect('qty' in p).toBe(false);
    expect(p).toMatchObject({
      positionId: 'pos-t80',
      side: 'short',
      entryPrice: 1651.91,
      entryT: 1795262487596,
      status: 'closed',
      exitT: 1795320001000,
      exitReason: 'time stop',
      exitPlan: { timeStopAt: 1795320000000 },
    });
    expect('exitPrice' in p).toBe(false);
    expect('realisedPnl' in p).toBe(false);
  });

  it('9. the entry-only signal keeps its close time and reason and loses touches and demo', () => {
    const s = projectSignal(signal('p1a'), 'entry-only');
    expect(s.closed).toEqual({ exitT: 1795334401000, exitReason: 'time stop' });
    expect('touches' in s).toBe(false);
    expect('demo' in s).toBe(false);
  });

  it('10. the entry-only record keeps only its count of closed signals', () => {
    const r = projectSignalRecord({ closed: 4, firstTarget: 1, firstStop: 2, firstNeither: 1, touched: { tp1: 1, tp2: 0, sl1: 2, sl2: 0 }, meanGrossPct: S.meanGrossPct }, 'entry-only');
    expect(r).toEqual({ closed: 4 });
  });

  it('11. explain of an entry-only order projects the order, fills, position and its audit trail', () => {
    const result = projectExplain(
      { order: order('pc90'), fills: [fill('pc90')], position: position('pc90'), audit: [audit('pc90', 'order_filled')], score: null },
      accessOf
    );
    expect(leaks(result)).toEqual([]);
    expect(result.audit[0].detail).toEqual({ positionId: 'pos-pc90', orderId: 'ord-pc90' });
  });

  it('12. a pair report loses its means while the static twin is entry-only, and keeps them when full', () => {
    const report = { means: { n: 120, diff: S.diff }, meansWithheld: null, closedPairs: 120 } as unknown as PairReport;
    expect(leaks(projectPairReport(report, 'entry-only'))).toEqual([]);
    expect(projectPairReport(report, 'entry-only').meansWithheld).toBe(`fewer than ${PAIR_MIN_N} closed pairs`);
    expect(projectPairReport(report, 'full')).toBe(report);
  });

  it('12b. the follower block (the owner\'s own follower money) passes through unchanged, entry-only or full', () => {
    const follower = { venue: 'demo', book: 't80x', trades: 3, withResult: 2, wins: 1, losses: 1, net: -6, meanNetPctOfMargin: -3 };
    const report = { means: { n: 120, diff: S.diff }, meansWithheld: null, closedPairs: 120, follower, followerReason: null } as unknown as PairReport;
    const hidden = projectPairReport(report, 'entry-only') as unknown as { follower: unknown; followerReason: unknown; means: unknown };
    expect(hidden.follower).toEqual(follower);
    expect(hidden.followerReason).toBeNull();
    expect(hidden.means).toBeNull();
  });
});

describe('projectBtcBook', () => {
  it('an entry-only book keeps its counts of trades but never how many beat BTC, its means or its rows', () => {
    const row = { book: 't80' as const, closed: 5, counted: 5, above: 3, long: 0, short: 5, meanTradePct: 1.2, meanAdjustedPct: 0.4, meanWithheld: null, rows: [{ adjustedPct: 0.4 }] };
    expect(projectBtcBook(row, 'entry-only')).toEqual({ book: 't80', closed: 5, counted: 5, long: 0, short: 5 });
    expect(projectBtcBook(row, 'full')).toBe(row);
  });
});

describe('projections of a full book change nothing', () => {
  it.each(['control', 'manual', 't80d', 'pc90d', 'mt90d', 'stfd', 't80t', 't80e', 't80x'] as const)('13. %s rows pass unchanged', (book) => {
    expect(projectPosition(position(book), 'full')).toEqual(position(book));
    expect(projectOrder(order(book), 'full')).toEqual(order(book));
    expect(projectFill(fill(book), 'full')).toEqual(fill(book));
    expect(projectFunding(fundingRow(book), 'full')).toEqual(fundingRow(book));
    expect(projectAudit(audit(book), accessOf)).toEqual(audit(book));
    expect(projectSignal(signal(book), 'full')).toEqual(signal(book));
  });

  it('14. an audit row without a book passes unchanged', () => {
    const row = audit(null, 'engine_start');
    expect(projectAudit(row, accessOf)).toEqual(row);
  });
});
