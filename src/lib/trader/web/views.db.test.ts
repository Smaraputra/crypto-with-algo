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
import { TRADER_BOOKS, type TraderBook } from '@/lib/trader/types';
import { ENGINE_VERSION } from '@/lib/trader/version';
import type { BtcMinuteCache } from './btc-adjusted';
import { TRADER_VIEWS, buildView, liveRowKind, type OverviewData, type ViewDeps } from './views';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
}, 30_000);

afterAll(async () => {
  await mongoose.disconnect();
  await mongoServer.stop();
});

const M = 60_000;
const NOW = 1795265000000;
const V7_START = 1795240000000;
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
    { t: V7_START - 10_000_000, kind: 'engine_start', caller: 'engine', engineVersion: 6, book: null, symbol: null, detail: { appendReadings: true } },
    { t: V7_START, kind: 'engine_start', caller: 'engine', engineVersion: 7, book: null, symbol: null, detail: { appendReadings: true } },
  ];
  const signals: Record<string, unknown>[] = [];

  TRADER_BOOKS.forEach((book, i) => {
    const hide = isEntryOnly(book);
    const entryT = V7_START + (i + 1) * 10 * M;
    const closedId = `pos-${book}-closed`;
    positions.push({
      positionId: closedId, book, engineVersion: 7, ruleId: `rule-${book}`, symbol: 'ETHUSDT', side: 'short', qty: hide ? SENT.qty : 0.06,
      entryPrice: 1650, entryT, leverage: 1, liquidationPrice: hide ? SENT.liquidationPrice : 3300,
      exitPlan: { timeStopAt: entryT + 16 * 60 * M, stopPrice: hide ? SENT.stopPrice : null },
      status: 'closed', exitPrice: hide ? SENT.exitPrice : 1600, exitT: entryT + 5 * M, exitReason: 'time stop',
      fees: hide ? SENT.fees : 0.1, funding: hide ? SENT.funding : 0.01, realisedPnl: hide ? SENT.realisedPnl : 3,
    });
    positions.push({
      positionId: `pos-${book}-open`, book, engineVersion: 7, ruleId: `rule-${book}`, symbol: 'XRPUSDT', side: 'short', qty: hide ? SENT.qty : 100,
      entryPrice: 0.89, entryT: entryT + M, leverage: 1, liquidationPrice: hide ? SENT.liquidationPrice : 1.78,
      exitPlan: { timeStopAt: entryT + 17 * 60 * M, stopPrice: hide ? SENT.stopPrice : null },
      status: 'open', exitPrice: null, exitT: null, exitReason: null, fees: hide ? SENT.fees : 0.05, funding: 0, realisedPnl: null,
    });
    orders.push({
      orderId: `ord-${book}-exit`, book, engineVersion: 7, ruleId: `rule-${book}`, symbol: 'ETHUSDT', side: 'buy', type: 'limit', role: 'exit',
      limitPrice: hide ? SENT.limitPrice : 1600, qty: hide ? SENT.qty : 0.06, status: 'filled', positionId: closedId, signalBarT: entryT - 60 * M,
      replacesOrderId: null, reason: 'time stop', createdAt: entryT + 4 * M, expiresAt: null, closedAt: entryT + 5 * M, closeReason: null,
    });
    fills.push({
      fillId: `fill-${book}-exit`, orderId: `ord-${book}-exit`, book, engineVersion: 7, symbol: 'ETHUSDT', side: 'buy',
      price: hide ? SENT.fillPrice : 1600, qty: hide ? SENT.qty : 0.06, fee: hide ? SENT.fillFee : 0.05, liquidity: 'taker', t: entryT + 5 * M,
      bid: hide ? SENT.bid : 1599.9, ask: hide ? SENT.ask : 1600.1,
    });
    funding.push({
      positionId: closedId, book, symbol: 'ETHUSDT', fundingTime: entryT + 2 * M, rate: -0.0000244, markPrice: hide ? SENT.markPrice : 1640,
      markSource: 'venue', side: 'short', qty: hide ? SENT.qty : 0.06, amount: hide ? SENT.amount : 0.002, recordedAt: entryT + 2 * M + 5000,
    });
    audit.push({
      t: entryT + 5 * M, kind: 'position_closed', caller: 'engine', engineVersion: 7, book, symbol: 'ETHUSDT',
      detail: { positionId: closedId, orderId: `ord-${book}-exit`, reason: 'time stop', price: hide ? SENT.auditPrice : 1600, realisedPnl: hide ? SENT.auditPnl : 3, notional: hide ? SENT.auditNotional : 96 },
    });
    if (book === 'p1a' || book === 'control' || book === 't80d') {
      signals.push({
        positionId: closedId, book, ruleId: `rule-${book}`, engineVersion: 7, symbol: 'ETHUSDT', side: 'short', signalBarT: entryT - 60 * M,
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
  overview: ['', 'version=all', 'version=6'],
  positions: ['', 'status=closed', 'status=open', 'version=all'],
  book: TRADER_BOOKS.flatMap((b) => [`book=${b}`, `book=${b}&version=all`]),
  demo: [''],
  signals: [''],
  engine: ['', 'kind=position_closed'],
  live: [''],
  explain: TRADER_BOOKS.map((b) => `orderId=ord-${b}-exit`),
};

describe('trader web views', () => {
  beforeEach(async () => {
    await mongoose.connection.db?.dropDatabase();
    await ensureTraderIndexes();
    await ensureSignalIndexes();
    await ensureDemoIndexes();
    await seed();
  });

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
    expect(row('t80').beatBtc).toEqual({ above: 0, counted: 1 });
    expect(row('t80').pairs).toEqual({ signal: 't80', closed: 0, min: 100 });
    expect(row('control').pairs).toBeNull();
    expect(o.directions).toEqual({ open: { long: 0, short: 11 }, closed: { long: 0, short: 11 } });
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
    const o = (await buildView('overview', new URLSearchParams('version=3'), deps)) as OverviewData;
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
    expect(o.selection.accessWindow).toEqual({ fromMs: V7_START, toMs: NOW });
  });

  it('7. live rows: a disabled end is "would have sent", any other end is "skipped", anything else is a trade', () => {
    expect(liveRowKind({ phase: 'ended', endReason: 'disabled' })).toBe('would-have-sent');
    expect(liveRowKind({ phase: 'ended', endReason: 'stale' })).toBe('skipped');
    expect(liveRowKind({ phase: 'protected', endReason: null })).toBe('trade');
  });
});
