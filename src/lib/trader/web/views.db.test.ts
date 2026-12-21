// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { ensureTraderIndexes, listAudit } from '@/lib/trader/store';
import { ensureSignalIndexes } from '@/lib/trader/signals/store';
import { ensureDemoIndexes } from '@/lib/trader/demo/store';
import { TraderPosition } from '@/lib/models/trader-position';
import { TraderOrder } from '@/lib/models/trader-order';
import { TraderFill } from '@/lib/models/trader-fill';
import { TraderFunding } from '@/lib/models/trader-funding';
import { TraderAudit } from '@/lib/models/trader-audit';
import { TraderSignal } from '@/lib/models/trader-signal';
import { scorePerpBars } from '@/lib/trader/perp-score';
import { ensureLiveTradeIndexes, insertLiveTrade } from '@/lib/trader/live/trade-store';
import { TRADER_BOOKS, type TraderBook } from '@/lib/trader/types';
import { ENGINE_VERSION } from '@/lib/trader/version';
import type { BtcMinuteCache } from './btc-adjusted';
import { BOOK_CLOSED_PAGE_SIZE, CLOSED_PAGE_SIZE, TRADER_VIEWS, buildView, liveRowKind, parsePage, type BookData, type OverviewData, type PositionsData, type TrailData, type ViewDeps } from './views';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
}, 30_000);

// Under a full parallel run the in-memory server can take longer than the 10 s default to stop.
afterAll(async () => {
  await mongoose.disconnect();
  await mongoServer.stop();
}, 30_000);

const M = 60_000;
const NOW = 1795265000000;
const V7_START = 1795240000000;
/** The engine version the views judge by default, and the one before it. */
const CUR = ENGINE_VERSION;
const PREV = ENGINE_VERSION - 1;
const ENTRY_ONLY: TraderBook[] = ['p1a', 't80', 'pc90', 'mt90', 'stf'];

/**
 * Sentinels: every withheld field of an entry-only book holds a value used nowhere else. The test serialises
 * every view and fails on any sentinel, so a leak is caught by value whatever key or nesting it travels in.
 */
const SENT = {
  exitPrice: 91111.11,
  realisedPnl: 92222.22,
  fees: 93333.33,
  funding: 94444.44,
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
  auditPrice: 71111.11,
  auditPnl: 72222.22,
  auditNotional: 73333.33,
  stopPrice: 74444.44,
  liquidationPrice: 75555.55,
  qty: 61111.11,
};

const isEntryOnly = (book: TraderBook) => ENTRY_ONLY.includes(book);

async function seed() {
  const positions: Record<string, unknown>[] = [];
  const orders: Record<string, unknown>[] = [];
  const fills: Record<string, unknown>[] = [];
  const funding: Record<string, unknown>[] = [];
  const audit: Record<string, unknown>[] = [
    { t: V7_START - 10_000_000, kind: 'engine_start', caller: 'engine', engineVersion: PREV, book: null, symbol: null, detail: { appendReadings: true } },
    { t: V7_START, kind: 'engine_start', caller: 'engine', engineVersion: CUR, book: null, symbol: null, detail: { appendReadings: true } },
  ];
  const signals: Record<string, unknown>[] = [];

  TRADER_BOOKS.forEach((book, i) => {
    const hide = isEntryOnly(book);
    const entryT = V7_START + (i + 1) * 10 * M;
    const closedId = `pos-${book}-closed`;
    positions.push({
      positionId: closedId, book, engineVersion: CUR, ruleId: `rule-${book}`, symbol: 'ETHUSDT', side: 'short', qty: hide ? SENT.qty : 0.06,
      entryPrice: 1650, entryT, leverage: 1, liquidationPrice: hide ? SENT.liquidationPrice : 3300,
      exitPlan: { timeStopAt: entryT + 16 * 60 * M, stopPrice: hide ? SENT.stopPrice : null },
      status: 'closed', exitPrice: hide ? SENT.exitPrice : 1600, exitT: entryT + 5 * M, exitReason: 'time stop',
      fees: hide ? SENT.fees : 0.1, funding: hide ? SENT.funding : 0.01, realisedPnl: hide ? SENT.realisedPnl : 3,
    });
    positions.push({
      positionId: `pos-${book}-open`, book, engineVersion: CUR, ruleId: `rule-${book}`, symbol: 'XRPUSDT', side: 'short', qty: hide ? SENT.qty : 100,
      entryPrice: 0.89, entryT: entryT + M, leverage: 1, liquidationPrice: hide ? SENT.liquidationPrice : 1.78,
      exitPlan: { timeStopAt: entryT + 17 * 60 * M, stopPrice: hide ? SENT.stopPrice : null },
      status: 'open', exitPrice: null, exitT: null, exitReason: null, fees: hide ? SENT.fees : 0.05, funding: 0, realisedPnl: null,
    });
    orders.push({
      orderId: `ord-${book}-exit`, book, engineVersion: CUR, ruleId: `rule-${book}`, symbol: 'ETHUSDT', side: 'buy', type: 'limit', role: 'exit',
      limitPrice: hide ? SENT.limitPrice : 1600, qty: hide ? SENT.qty : 0.06, status: 'filled', positionId: closedId, signalBarT: entryT - 60 * M,
      replacesOrderId: null, reason: 'time stop', createdAt: entryT + 4 * M, expiresAt: null, closedAt: entryT + 5 * M, closeReason: null,
    });
    fills.push({
      fillId: `fill-${book}-exit`, orderId: `ord-${book}-exit`, book, engineVersion: CUR, symbol: 'ETHUSDT', side: 'buy',
      price: hide ? SENT.fillPrice : 1600, qty: hide ? SENT.qty : 0.06, fee: hide ? SENT.fillFee : 0.05, liquidity: 'taker', t: entryT + 5 * M,
      bid: hide ? SENT.bid : 1599.9, ask: hide ? SENT.ask : 1600.1,
    });
    funding.push({
      positionId: closedId, book, symbol: 'ETHUSDT', fundingTime: entryT + 2 * M, rate: -0.0000244, markPrice: hide ? SENT.markPrice : 1640,
      markSource: 'venue', side: 'short', qty: hide ? SENT.qty : 0.06, amount: hide ? SENT.amount : 0.002, recordedAt: entryT + 2 * M + 5000,
    });
    audit.push({
      t: entryT + 5 * M, kind: 'position_closed', caller: 'engine', engineVersion: CUR, book, symbol: 'ETHUSDT',
      detail: { positionId: closedId, orderId: `ord-${book}-exit`, reason: 'time stop', price: hide ? SENT.auditPrice : 1600, realisedPnl: hide ? SENT.auditPnl : 3, notional: hide ? SENT.auditNotional : 96 },
    });
    if (book === 'p1a' || book === 'control' || book === 't80d') {
      signals.push({
        positionId: closedId, book, ruleId: `rule-${book}`, engineVersion: CUR, symbol: 'ETHUSDT', side: 'short', signalBarT: entryT - 60 * M,
        entryT, entryPrice: 1650, score: -20, engineReason: 'reading below its cutoff', timeStopAt: entryT + 16 * 60 * M, levels: null,
        managed: null, reasons: null, firstSeenAt: entryT + 1000, postable: true, trackedUntil: entryT + 16 * 60 * M,
        touches: { tp1T: hide ? SENT.touchT : null, tp2T: null, sl1T: null, sl2T: null, ambiguous: false },
        closed: { exitT: entryT + 5 * M, exitPrice: hide ? SENT.exitPrice : 1600, exitReason: 'time stop', realisedPnl: hide ? SENT.realisedPnl : 3, grossPct: hide ? SENT.grossPct : 3.03, exitKind: null },
        demo: { entryAvg: hide ? SENT.demoAvg : 1650.1, exitAvg: hide ? SENT.demoAvg : 1600.1 },
        finished: true, createdAt: entryT + 1000, updatedAt: entryT + 5 * M,
      });
    }
  });

  await TraderPosition.collection.insertMany(positions);
  await TraderOrder.collection.insertMany(orders);
  await TraderFill.collection.insertMany(fills);
  await TraderFunding.collection.insertMany(funding);
  await TraderAudit.collection.insertMany(audit);
  await TraderSignal.collection.insertMany(signals);
}

function memoryCache(): BtcMinuteCache {
  return { getOpen: async () => 50000, setOpen: async () => {}, isPaused: async () => false, pause: async () => {} };
}

const deps: ViewDeps = {
  now: () => NOW,
  trader: {
    now: () => NOW,
    fetchTop: async () => {
      throw new Error('a view must not call the venue through fetchTop');
    },
    scoreBars: (async () => {
      throw new Error('a view must not score bars');
    }) as unknown as typeof scorePerpBars,
  },
  marketContext: async () => ({ btc24hPct: -1.2, btc7dPct: -13.1, asOfMs: NOW }),
  marks: async (symbols) => Object.fromEntries(symbols.map((s) => [s, s === 'XRPUSDT' ? 0.85 : 1640])),
  btc: { cache: memoryCache(), fetchOpen: async () => 50000, sleep: async () => {} },
};

function leaks(value: unknown): number[] {
  const text = JSON.stringify(value);
  return Object.values(SENT).filter((s) => text.includes(String(s)));
}

const paramsFor: Record<string, string[]> = {
  overview: ['', 'version=all', `version=${PREV}`],
  positions: ['', 'status=closed', 'status=open', 'version=all'],
  book: TRADER_BOOKS.flatMap((b) => [`book=${b}`, `book=${b}&version=all`]),
  demo: [''],
  signals: [''],
  engine: ['', 'kind=position_closed'],
  live: [''],
  explain: TRADER_BOOKS.map((b) => `orderId=ord-${b}-exit`),
  trail: TRADER_BOOKS.map((b) => `book=${b}&positionId=pos-${b}-closed`),
  versions: [''],
};

describe('trader web views', () => {
  beforeEach(async () => {
    await mongoose.connection.db?.dropDatabase();
    await ensureTraderIndexes();
    await ensureSignalIndexes();
    await ensureDemoIndexes();
    await seed();
  }, 30_000);

  it('1. LEAK WALK: no view, with any parameter set, carries a withheld value of p1a or a static twin', async () => {
    for (const view of TRADER_VIEWS) {
      for (const q of paramsFor[view]) {
        const out = await buildView(view, new URLSearchParams(q), deps);
        expect({ view, q, leaks: leaks(out) }).toEqual({ view, q, leaks: [] });
      }
    }
  });

  it('2. no view writes an audit row (the web reads leave no trace)', async () => {
    const before = (await listAudit({ limit: 1000 })).length;
    for (const view of TRADER_VIEWS) {
      await buildView(view, new URLSearchParams(paramsFor[view][0]), deps);
    }
    expect((await listAudit({ limit: 1000 })).length).toBe(before);
  });

  it('3. overview: results by basis, withheld books named, beat-BTC never for p1a and manual, pair counts present', async () => {
    const o = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    const row = (b: TraderBook) => o.books.find((x) => x.book === b)!;
    expect(o.selection.version).toBe(ENGINE_VERSION);
    expect(row('control').result).toEqual({ basis: 'net-usdt', value: 3, n: 1, withheld: null });
    expect(row('t80d').result.basis).toBe('gross-pct');
    expect(row('t80d').result.value).toBeCloseTo((1 - 1600 / 1650) * 100, 6);
    expect(row('p1a').result).toEqual({ basis: 'withheld', value: null, n: 1, withheld: 'p1a-rule' });
    expect(row('t80').result).toEqual({ basis: 'withheld', value: null, n: 1, withheld: 'pairs' });
    expect(row('p1a').beatBtc).toBeNull();
    expect(row('manual').beatBtc).toBeNull();
    expect(row('t80').beatBtc).toEqual({ above: null, counted: 1 });
    expect(row('t80').pairs).toEqual({ signal: 't80', closed: 0, min: 100 });
    expect(row('control').pairs).toBeNull();
    expect(o.directions).toEqual({ open: { long: 0, short: TRADER_BOOKS.length }, closed: { long: 0, short: TRADER_BOOKS.length } });
    expect(o.market).toEqual({ btc24hPct: -1.2, btc7dPct: -13.1, asOfMs: NOW });
  });

  it('4. overview: open positions show mark and unrealised for a full book and nothing for an entry-only book', async () => {
    const o = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    const control = o.openPositions.find((r) => r.position.book === 'control')!;
    const p1a = o.openPositions.find((r) => r.position.book === 'p1a')!;
    expect(control.mark).toBe(0.85);
    expect(control.unrealisedUsdt).toBeCloseTo((0.89 - 0.85) * 100, 9);
    expect(p1a).toMatchObject({ access: 'entry-only', mark: null, unrealisedUsdt: null, unrealisedPct: null });
  });

  it('5. a version without an engine_start has no window, and every static twin stays withheld', async () => {
    const o = (await buildView('overview', new URLSearchParams('version=2'), deps)) as OverviewData;
    expect(o.selection.window).toBeNull();
    expect(o.books.find((b) => b.book === 'pc90')!.access).toBe('entry-only');
  });

  it('6. book: the description comes from the rule, manual has none, and an unknown book is refused', async () => {
    const control = (await buildView('book', new URLSearchParams('book=control'), deps)) as { description: string; performance: unknown };
    expect(control.description.length).toBeGreaterThan(20);
    expect(control.performance).not.toBeNull();
    const t80 = (await buildView('book', new URLSearchParams('book=t80'), deps)) as { performance: unknown; withheld: string };
    expect(t80.performance).toBeNull();
    expect(t80.withheld).toBe('pairs');
    const manual = (await buildView('book', new URLSearchParams('book=manual'), deps)) as { description: string };
    expect(manual.description).toBe('No rule: orders placed by an operator only.');
    await expect(buildView('book', new URLSearchParams('book=nope'), deps)).rejects.toThrow('unknown book');
    await expect(buildView('overview', new URLSearchParams('version=99'), deps)).rejects.toThrow('version must be');
  });

  it('8. "all versions" judges access on the current engine version window alone', async () => {
    const o = (await buildView('overview', new URLSearchParams('version=all'), deps)) as OverviewData;
    expect(o.selection.window).toEqual({ fromMs: 0, toMs: NOW });
    expect(o.selection.accessSegments).toEqual([{ fromMs: V7_START, toMs: NOW }]);
  });

  it('9. results: a long loser counts with its own sign, rows of another version are left out of v7, manual reports net USDT, a missing P&L is not a zero', async () => {
    const base = { ruleId: 'r', leverage: 1, liquidationPrice: null, exitPlan: { timeStopAt: null, stopPrice: null }, status: 'closed', fees: 0.1, funding: 0, exitReason: 'time stop' };
    await TraderPosition.collection.insertMany([
      { ...base, positionId: 'c-long-loser', book: 'control', engineVersion: CUR, symbol: 'SOLUSDT', side: 'long', qty: 1, entryPrice: 100, entryT: V7_START + 200 * M, exitPrice: 90, exitT: V7_START + 205 * M, realisedPnl: -10.2 },
      { ...base, positionId: 'c-no-pnl', book: 'control', engineVersion: CUR, symbol: 'DOTUSDT', side: 'short', qty: 1, entryPrice: 5, entryT: V7_START + 210 * M, exitPrice: 4, exitT: V7_START + 215 * M, realisedPnl: null },
      { ...base, positionId: 'c-v6', book: 'control', engineVersion: PREV, symbol: 'BNBUSDT', side: 'short', qty: 1, entryPrice: 600, entryT: V7_START - 500 * M, exitPrice: 550, exitT: V7_START - 400 * M, realisedPnl: 50 },
      { ...base, positionId: 'd-long-loser', book: 't80d', engineVersion: CUR, symbol: 'SOLUSDT', side: 'long', qty: 1, entryPrice: 100, entryT: V7_START + 220 * M, exitPrice: 90, exitT: V7_START + 225 * M, realisedPnl: -10.2 },
      { ...base, positionId: 'm-1', book: 'manual', engineVersion: CUR, symbol: 'ADAUSDT', side: 'short', qty: 1, entryPrice: 1, entryT: V7_START + 230 * M, exitPrice: 0.9, exitT: V7_START + 235 * M, realisedPnl: 2 },
    ]);

    const v7 = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    const row = (o: OverviewData, b: TraderBook) => o.books.find((x) => x.book === b)!;
    // control v7: 3 (seed short) - 10.2 (long loser); the null P&L row is out of both value and n; the v6 row is out of v7.
    expect(row(v7, 'control').result).toEqual({ basis: 'net-usdt', value: 3 - 10.2, n: 2, withheld: null });
    expect(row(v7, 'control').closed).toBe(3);
    expect(row(v7, 'manual').result).toMatchObject({ basis: 'net-usdt', value: 3 + 2, n: 2 });
    // t80d: mean of +3.0303% (short 1650 to 1600) and -10% (long 100 to 90)
    expect(row(v7, 't80d').result.value).toBeCloseTo(((1 - 1600 / 1650) * 100 + -10) / 2, 6);
    expect(v7.directions.closed).toEqual({ long: 2, short: TRADER_BOOKS.length + 2 });

    const all = (await buildView('overview', new URLSearchParams('version=all'), deps)) as OverviewData;
    expect(row(all, 'control').result).toEqual({ basis: 'net-usdt', value: 3 - 10.2 + 50, n: 3, withheld: null });
  });

  it('10. a malformed order id is a parameter error (400), not a server error', async () => {
    await expect(buildView('explain', new URLSearchParams('orderId=bad id!'), deps)).rejects.toThrow('orderId is malformed');
  });

  /** Seeds `n` closed t80 and t80d pairs in one version: matching filled entries (same bar and coin) and closed positions. */
  async function seedPairs(n: number, version: number, from: number, exitPrice: number) {
    const orders: Record<string, unknown>[] = [];
    const positions: Record<string, unknown>[] = [];
    for (let i = 0; i < n; i++) {
      const t = from + i * M;
      for (const book of ['t80', 't80d'] as const) {
        const id = `pair-${version}-${book}-${i}`;
        orders.push({
          orderId: `ord-${id}`, book, engineVersion: version, ruleId: `rule-${book}`, symbol: 'LINKUSDT', side: 'sell', type: 'market', role: 'entry',
          limitPrice: null, qty: 1, status: 'filled', positionId: id, signalBarT: t - 60 * M, replacesOrderId: null, reason: 'reading below its cutoff',
          createdAt: t, expiresAt: null, closedAt: t + 1000, closeReason: null,
        });
        positions.push({
          positionId: id, book, engineVersion: version, ruleId: `rule-${book}`, symbol: 'LINKUSDT', side: 'short', qty: 1, entryPrice: 10, entryT: t,
          leverage: 1, liquidationPrice: 20, exitPlan: { timeStopAt: t + 16 * 60 * M, stopPrice: null }, status: 'closed', exitPrice, exitT: t + 30 * M,
          exitReason: 'time stop reached', fees: 0.01, funding: 0, realisedPnl: (10 - exitPrice) * 1,
        });
      }
    }
    await TraderOrder.collection.insertMany(orders);
    await TraderPosition.collection.insertMany(positions);
  }

  it('11. a static twin opens at 100 closed pairs in ITS OWN version only: v6 rows, "all" summaries and audit or order detail stay withheld', async () => {
    await seedPairs(100, CUR, V7_START + 250 * M, 9.5);
    await seedPairs(3, PREV, V7_START - 9_000_000, 77.777);
    // An exit of a v6 t80 position made by the v7 engine: its audit row says v7, its position says v6.
    await TraderAudit.collection.insertOne({
      t: V7_START + 1000, kind: 'position_closed', caller: 'engine', engineVersion: CUR, book: 't80', symbol: 'LINKUSDT',
      detail: { positionId: `pair-${PREV}-t80-0`, price: 66.666, realisedPnl: 55.555 },
    });

    const v7 = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    const t80 = v7.books.find((b) => b.book === 't80')!;
    expect(t80.pairs).toEqual({ signal: 't80', closed: 100, min: 100 });
    expect(t80.access).toBe('full');
    expect(t80.result.basis).toBe('gross-pct');

    // Closed rows page at 50, so the oldest of the 103 rows sit on the last pages.
    const mid = (await buildView('positions', new URLSearchParams('status=closed&book=t80&version=all&page=2'), deps)) as PositionsData;
    const last = (await buildView('positions', new URLSearchParams('status=closed&book=t80&version=all&page=99'), deps)) as PositionsData;
    const byId = new Map([...mid.closed, ...last.closed].map((r) => [r.position.positionId, r]));
    expect(byId.get(`pair-${CUR}-t80-0`)!.access).toBe('full');
    expect('exitPrice' in byId.get(`pair-${CUR}-t80-0`)!.position).toBe(true);
    expect(byId.get(`pair-${PREV}-t80-0`)!.access).toBe('entry-only');
    expect('exitPrice' in byId.get(`pair-${PREV}-t80-0`)!.position).toBe(false);

    const all = (await buildView('overview', new URLSearchParams('version=all'), deps)) as OverviewData;
    expect(all.books.find((b) => b.book === 't80')!.result).toMatchObject({ basis: 'withheld', withheld: 'pairs' });
    const v6 = (await buildView('overview', new URLSearchParams(`version=${PREV}`), deps)) as OverviewData;
    expect(v6.books.find((b) => b.book === 't80')!.result).toMatchObject({ basis: 'withheld' });

    for (const view of ['overview', 'engine'] as const) {
      const out = JSON.stringify(await buildView(view, new URLSearchParams(view === 'engine' ? 'kind=position_closed' : ''), deps));
      expect({ view, leak: ['66.666', '55.555', '77.777'].filter((x) => out.includes(x)) }).toEqual({ view, leak: [] });
    }
    const trail = JSON.stringify(await buildView('explain', new URLSearchParams(`orderId=ord-pair-${CUR}-t80-0`), deps));
    expect(trail).not.toContain('"exitPrice"');
    expect(trail).not.toContain('"realisedPnl"');

    // The trail of an opened v-current twin position shows the position in full, but its orders, fills and audit
    // rows stay entry-only (an exit order carries the closing engine's version).
    await TraderOrder.collection.insertOne({
      orderId: 'ord-x-exit', book: 't80', engineVersion: CUR, ruleId: 'rule-t80', symbol: 'LINKUSDT', side: 'buy', type: 'limit', role: 'exit',
      limitPrice: 44.444, qty: 1, status: 'filled', positionId: `pair-${CUR}-t80-0`, signalBarT: null, replacesOrderId: null, reason: 'time stop',
      createdAt: V7_START + 260 * M, expiresAt: null, closedAt: V7_START + 261 * M, closeReason: null,
    });
    await TraderFill.collection.insertOne({
      fillId: 'fill-x', orderId: 'ord-x-exit', book: 't80', engineVersion: CUR, symbol: 'LINKUSDT', side: 'buy', price: 33.333, qty: 1, fee: 22.222,
      liquidity: 'taker', t: V7_START + 261 * M, bid: 33.3, ask: 33.4,
    });
    const tr = (await buildView('trail', new URLSearchParams(`book=t80&positionId=pair-${CUR}-t80-0`), deps)) as TrailData;
    expect(tr.access).toBe('full');
    expect(tr.position).toMatchObject({ exitPrice: 9.5 });
    const trText = JSON.stringify(tr.orders);
    expect(trText).not.toMatch(/44\.444|33\.333|22\.222/);
    expect(trText).not.toContain('"limitPrice"');
    expect(trText).not.toContain('"fee"');

    // The book page of a twin never sends how many trades beat BTC while it is withheld (version=all).
    const bookAll = (await buildView('book', new URLSearchParams('book=t80&version=all'), deps)) as { btc: Record<string, unknown> | null };
    expect(bookAll.btc).not.toBeNull();
    expect('above' in (bookAll.btc ?? {})).toBe(false);

    const book7 = (await buildView('book', new URLSearchParams('book=t80'), deps)) as { performance: { closedTrades: number; netPnl: number | null } | null; exitReasons: Record<string, number> };
    // v7 figures cover v7 rows only (100 pairs plus the seeded v7 position), never the v6 rows closed later.
    expect(book7.performance!.closedTrades).toBe(101);
    expect(book7.exitReasons.time_stop).toBe(100);
  });

  it('12. the read limit applies per book: a book with 1,000 closed rows is named, and the other books keep all their rows', async () => {
    const rows = Array.from({ length: 1000 }, (_, i) => ({
      positionId: `bulk-${i}`, book: 't80d', engineVersion: CUR, ruleId: 'r', symbol: 'ADAUSDT', side: 'short', qty: 1, entryPrice: 1, entryT: V7_START + i * 1000,
      leverage: 1, liquidationPrice: 2, exitPlan: { timeStopAt: null, stopPrice: null }, status: 'closed', exitPrice: 0.99, exitT: V7_START + i * 1000 + 500,
      exitReason: 'protective stop', fees: 0, funding: 0, realisedPnl: 0.01,
    }));
    await TraderPosition.collection.insertMany(rows);
    const o = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    expect(o.truncated).toBe(true);
    expect(o.truncatedBooks).toEqual(['t80d']);
    expect(o.books.find((b) => b.book === 'control')!.result).toEqual({ basis: 'net-usdt', value: 3, n: 1, withheld: null });
  });

  it('14. trail: the follower panel holds the trade of that position and book on each venue, and is empty when not followed', async () => {
    const positionId = '0b6f3a54-7a1c-4a52-9a43-0d2b6a3c9e11';
    await TraderPosition.collection.insertOne({
      positionId, book: 't80x', engineVersion: CUR, ruleId: 'r', symbol: 'ETHUSDT', side: 'short', qty: 1, entryPrice: 2000, entryT: V7_START + 300 * M,
      leverage: 1, liquidationPrice: 4000, exitPlan: { timeStopAt: null, stopPrice: null }, status: 'closed', exitPrice: 1990, exitT: V7_START + 305 * M,
      exitReason: 'time stop', fees: 0.1, funding: 0, realisedPnl: 10,
    });
    await ensureLiveTradeIndexes();
    const row = {
      venue: 'demo' as const, tradeId: positionId, book: 't80x' as const, ruleId: 'r', engineVersion: CUR, symbol: 'ETHUSDT', side: 'short' as const,
      paper: { entryPrice: 2000, entryT: V7_START + 300 * M, qty: 1, stopPrice: 2100, signalBarT: null, reason: null },
      active: true, phase: 'planned' as const, endReason: null,
      plan: { touch: 2000, stopPrice: 2100, stopDistance: 100, buffer: 1, required: 10, mmr: 0.05, bracketMaxLeverage: 20, bracketNotionalCap: 50000,
        leverage: 20, availableBalance: 100, marginInUse: 0, sizingBalance: 100, baseMargin: 10, recoveryNotional: 0, margin: 10, capped: false, notional: 200, qty: 0.1 },
      recovery: null, leverageConfirmed: null, leverageConfirmedAt: null, entry: null, stop: null, venueLiqPrice: null, closeCause: null, closeStartedAt: null,
      flatAt: null, closeSeq: null, result: null, createdAt: V7_START + 300 * M, updatedAt: V7_START + 300 * M,
    };
    expect(await insertLiveTrade(row)).toBe('inserted');

    const followed = (await buildView('trail', new URLSearchParams(`book=t80x&positionId=${positionId}`), deps)) as TrailData;
    expect(followed.follower).toHaveLength(1);
    expect(followed.follower[0]).toMatchObject({ venue: 'demo', trade: { tradeId: positionId, book: 't80x' }, figures: { leverage: 20, margin: 10, marginBasis: 'sized' } });

    // Another book's page never shows the row, and a position nobody followed has an empty panel.
    const otherBook = (await buildView('trail', new URLSearchParams(`book=control&positionId=${positionId}`), deps)) as TrailData;
    expect(otherBook.follower).toEqual([]);
    const notFollowed = (await buildView('trail', new URLSearchParams('book=control&positionId=pos-control-closed'), deps)) as TrailData;
    expect(notFollowed.follower).toEqual([]);
  });

  it('13. trail: a full book shows its position and order prices, an unknown position reads null, and malformed input is refused', async () => {
    const control = (await buildView('trail', new URLSearchParams('book=control&positionId=pos-control-closed'), deps)) as TrailData;
    expect(control.access).toBe('full');
    expect(control.position).toMatchObject({ positionId: 'pos-control-closed', exitPrice: 1600, realisedPnl: 3 });
    expect(control.orders.map((o) => o.order.orderId)).toEqual(['ord-control-exit']);
    expect(control.orders[0].fills[0]).toMatchObject({ price: 1600 });

    const p1a = (await buildView('trail', new URLSearchParams('book=p1a&positionId=pos-p1a-closed'), deps)) as TrailData;
    expect(p1a.access).toBe('entry-only');
    expect(p1a.withheld).toBe('p1a-rule');
    expect('exitPrice' in (p1a.position ?? {})).toBe(false);

    const missing = (await buildView('trail', new URLSearchParams('book=control&positionId=nope'), deps)) as TrailData;
    expect(missing.position).toBeNull();
    expect(missing.orders).toEqual([]);
    await expect(buildView('trail', new URLSearchParams('book=control&positionId=bad id!'), deps)).rejects.toThrow('positionId is malformed');
    await expect(buildView('trail', new URLSearchParams('positionId=x'), deps)).rejects.toThrow('book is required');
  });

  it('15. closed rows page on the server: newest exit first, page clamps to the last, withheld rows stay entry-only', async () => {
    const base = { ruleId: 'r', leverage: 1, liquidationPrice: null, exitPlan: { timeStopAt: null, stopPrice: null }, status: 'closed', fees: 0.1, funding: 0, exitReason: 'time stop' };
    const rows: Record<string, unknown>[] = [];
    for (const book of ['control', 't80'] as const) {
      for (let i = 0; i < 55; i++) {
        rows.push({
          ...base, positionId: `page-${book}-${i}`, book, engineVersion: CUR, symbol: 'ADAUSDT', side: 'short', qty: 1, entryPrice: 1,
          entryT: V7_START + (400 + i) * M, exitPrice: 0.9, exitT: V7_START + (400 + i) * M + 1000, realisedPnl: 0.1,
        });
      }
    }
    await TraderPosition.collection.insertMany(rows);

    const p1 = (await buildView('positions', new URLSearchParams('status=closed&book=control'), deps)) as PositionsData;
    expect(p1.closed).toHaveLength(CLOSED_PAGE_SIZE);
    expect(p1.closedTotal).toBe(56);
    expect(p1.page).toBe(1);
    expect(p1.pageCount).toBe(2);
    // Newest exit first, and the seeded row (exitT before the 55 new ones) is last.
    expect(p1.closed[0].position.positionId).toBe('page-control-54');
    expect(p1.closed[CLOSED_PAGE_SIZE - 1].position.positionId).toBe('page-control-5');

    const p2 = (await buildView('positions', new URLSearchParams('status=closed&book=control&page=2'), deps)) as PositionsData;
    expect(p2.closed).toHaveLength(6);
    expect(p2.page).toBe(2);
    expect(p2.closed[5].position.positionId).toBe('pos-control-closed');

    // A page above the last clamps to the last page.
    const p9 = (await buildView('positions', new URLSearchParams('status=closed&book=control&page=9'), deps)) as PositionsData;
    expect(p9.page).toBe(2);
    expect(p9.closed).toHaveLength(6);

    // Entry-only rows on page 2 stay projected entry-only.
    const t2 = (await buildView('positions', new URLSearchParams('status=closed&book=t80&page=2'), deps)) as PositionsData;
    expect(t2.closed).toHaveLength(6);
    for (const r of t2.closed) {
      expect(r.access).toBe('entry-only');
      expect('exitPrice' in r.position).toBe(false);
    }

    // The book view holds every open row plus one page of closed rows.
    const b1 = (await buildView('book', new URLSearchParams('book=control'), deps)) as BookData;
    expect(b1.closedTotal).toBe(56);
    expect(b1.page).toBe(1);
    expect(b1.pageCount).toBe(3);
    const b1closed = b1.positions.filter((p) => p.position.status === 'closed');
    const b1open = b1.positions.filter((p) => p.position.status === 'open');
    expect(b1closed).toHaveLength(BOOK_CLOSED_PAGE_SIZE);
    expect(b1closed[0].position.positionId).toBe('page-control-54');
    const b2 = (await buildView('book', new URLSearchParams('book=control&page=2'), deps)) as BookData;
    const b2closed = b2.positions.filter((p) => p.position.status === 'closed');
    expect(b2closed).toHaveLength(BOOK_CLOSED_PAGE_SIZE);
    expect(b2.page).toBe(2);
    expect(b2closed[0].position.positionId).toBe('page-control-29');
    // Counts and the result still cover every closed row, paged or not.
    expect(b1.counts.closed).toBe(56);
    expect(b1.result.n).toBe(56);
    void b1open;
  });

  it('16. parsePage: empty is 1, and 0, -1, 1.5 and "x" are parameter errors', async () => {
    expect(parsePage(null)).toBe(1);
    expect(parsePage('')).toBe(1);
    expect(parsePage('3')).toBe(3);
    for (const bad of ['0', '-1', '1.5', 'x']) {
      await expect(buildView('positions', new URLSearchParams(`page=${bad}`), deps)).rejects.toThrow('page must be');
    }
  });

  it('7. live rows: a disabled end is "would have sent", any other end is "skipped", anything else is a trade', () => {
    expect(liveRowKind({ phase: 'ended', endReason: 'disabled' })).toBe('would-have-sent');
    expect(liveRowKind({ phase: 'ended', endReason: 'stale' })).toBe('skipped');
    expect(liveRowKind({ phase: 'protected', endReason: null })).toBe('trade');
  });
});
