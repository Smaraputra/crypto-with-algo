// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import {
  DuplicateRecordError,
  ensureTraderIndexes,
  insertOrder,
  getOrder,
  closeOrder,
  listOrders,
  insertFill,
  listFills,
  insertPosition,
  getPosition,
  updateOpenPosition,
  closePosition,
  listPositions,
  listOpenPositionBooks,
  listPairRows,
  listClosedPositions,
  appendAudit,
  listAudit,
  listAuditForOrder,
  getEngineState,
  patchEngineState,
  normalizeLimit,
  MAX_LIST_LIMIT,
  DEFAULT_LIST_LIMIT,
  assertId,
  assertBook,
  assertSymbol,
  countOrders,
  countPositions,
  initAccount,
  getAccount,
  patchAccountDay,
  insertFunding,
  listFunding,
  sumFunding,
  applyLateFunding,
  sumRealised,
  insertScore,
  getScore,
  setScoreSpot,
  listScores,
  acquireEngineLease,
  renewEngineLease,
  releaseEngineLease,
  ENGINE_LEASE_OWNER_REGEX,
} from './store';
import * as store from './store';
import { TraderState } from '@/lib/models/trader-state';
import { TraderAudit } from '@/lib/models/trader-audit';
import {
  DEFAULT_ENGINE_STATE,
  type OrderStatus,
  type TraderAccountRecord,
  type TraderAuditRecord,
  type TraderBook,
  type TraderFillRecord,
  type TraderFundingRecord,
  type TraderOrderRecord,
  type TraderPositionRecord,
  type TraderScoreRecord,
} from './types';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
}, 30_000);

afterAll(async () => {
  await mongoose.disconnect();
  await mongoServer.stop();
});

beforeEach(async () => {
  await mongoose.connection.db?.dropDatabase();
  await ensureTraderIndexes();
});

describe('trader store db integration', () => {
  const sampleOrder: TraderOrderRecord = {
    orderId: 'ord-100',
    book: 'p1a',
    engineVersion: 1,
    ruleId: 'r1',
    symbol: 'BTCUSDT',
    side: 'buy',
    type: 'limit',
    role: 'entry',
    limitPrice: 60000,
    qty: 0.5,
    status: 'resting',
    positionId: null,
    signalBarT: 1000,
    replacesOrderId: null,
    reason: 'signal entry',
    createdAt: 1000,
    expiresAt: 5000,
    closedAt: null,
    closeReason: null,
  };

  const makeOrder = (over: Partial<TraderOrderRecord> = {}): TraderOrderRecord => ({ ...sampleOrder, ...over });
  const makePosition = (over: Partial<TraderPositionRecord> = {}): TraderPositionRecord => ({
    positionId: 'pos-make',
    book: 'control',
    engineVersion: 1,
    ruleId: 'r1',
    symbol: 'BTCUSDT',
    side: 'long',
    qty: 1,
    entryPrice: 100,
    entryT: 1000,
    leverage: 1,
    liquidationPrice: null,
    exitPlan: { timeStopAt: null, stopPrice: null },
    status: 'open',
    exitPrice: null,
    exitT: null,
    exitReason: null,
    fees: 0,
    funding: 0,
    realisedPnl: null,
    ...over,
  });
  const makeFill = (over: Partial<TraderFillRecord> = {}): TraderFillRecord => ({
    fillId: 'fill-make',
    orderId: 'ord-make',
    book: 'control',
    engineVersion: 1,
    symbol: 'BTCUSDT',
    side: 'buy',
    price: 100,
    qty: 1,
    fee: 0.05,
    liquidity: 'taker',
    t: 1000,
    bid: 99.9,
    ask: 100,
    ...over,
  });

  it('insertOrder then getOrder returns deeply equal record without extra keys, and null for unknown', async () => {
    await insertOrder(sampleOrder);
    const fetched = await getOrder('ord-100');
    expect(fetched).toEqual(sampleOrder);

    const unknown = await getOrder('ord-nonexistent');
    expect(unknown).toBeNull();
  });

  it('rejects duplicate orderId with DuplicateRecordError naming collection and orderId', async () => {
    await insertOrder(sampleOrder);
    await expect(insertOrder(sampleOrder)).rejects.toThrow(DuplicateRecordError);

    try {
      await insertOrder(sampleOrder);
      expect.unreachable();
    } catch (err) {
      expect(err).toBeInstanceOf(DuplicateRecordError);
      const dup = err as DuplicateRecordError;
      expect(dup.collection).toBe('traderorders');
      expect(dup.id).toBe('ord-100');
    }
  });

  it('closeOrder on resting order returns true and updates fields, second closeOrder returns false', async () => {
    await insertOrder(sampleOrder);

    const first = await closeOrder('ord-100', {
      status: 'filled',
      closedAt: 1500,
      closeReason: 'matched',
      positionId: 'pos-100',
    });
    expect(first).toBe(true);

    const updated = await getOrder('ord-100');
    expect(updated).not.toBeNull();
    expect(updated?.status).toBe('filled');
    expect(updated?.closedAt).toBe(1500);
    expect(updated?.closeReason).toBe('matched');
    expect(updated?.positionId).toBe('pos-100');

    // Second close returns false and changes nothing
    const second = await closeOrder('ord-100', {
      status: 'cancelled',
      closedAt: 2000,
      closeReason: 'manual cancel',
    });
    expect(second).toBe(false);

    const finalOrder = await getOrder('ord-100');
    expect(finalOrder?.status).toBe('filled');
    expect(finalOrder?.closedAt).toBe(1500);
  });

  it('listOrders filters by book, symbol, status and time, sorts newest first, clamps limits', async () => {
    const o1: TraderOrderRecord = { ...sampleOrder, orderId: 'o1', createdAt: 1000, status: 'resting', symbol: 'BTCUSDT', book: 'p1a' };
    const o2: TraderOrderRecord = { ...sampleOrder, orderId: 'o2', createdAt: 2000, status: 'filled', symbol: 'BTCUSDT', book: 'p1a' };
    const o3: TraderOrderRecord = { ...sampleOrder, orderId: 'o3', createdAt: 3000, status: 'resting', symbol: 'ETHUSDT', book: 'p1a' };
    const o4: TraderOrderRecord = { ...sampleOrder, orderId: 'o4', createdAt: 4000, status: 'resting', symbol: 'BTCUSDT', book: 'control' };

    await insertOrder(o1);
    await insertOrder(o2);
    await insertOrder(o3);
    await insertOrder(o4);

    // Book filter
    const p1aOrders = await listOrders({ book: 'p1a' });
    expect(p1aOrders.map((o) => o.orderId)).toEqual(['o3', 'o2', 'o1']);

    // Symbol filter
    const btcOrders = await listOrders({ symbol: 'BTCUSDT' });
    expect(btcOrders.map((o) => o.orderId)).toEqual(['o4', 'o2', 'o1']);

    // Status filter
    const restingOrders = await listOrders({ status: 'resting' });
    expect(restingOrders.map((o) => o.orderId)).toEqual(['o4', 'o3', 'o1']);

    // Time filter: fromMs inclusive, toMs exclusive on createdAt
    const timeOrders = await listOrders({ fromMs: 2000, toMs: 4000 });
    expect(timeOrders.map((o) => o.orderId)).toEqual(['o3', 'o2']);

    // Limit checks
    const limit2 = await listOrders({ limit: 2 });
    expect(limit2).toHaveLength(2);

    const limit0 = await listOrders({ limit: 0 });
    expect(limit0).toHaveLength(1);

    // limit: 5000 is clamped - with 4 rows all 4 come back
    const limit5000 = await listOrders({ limit: 5000 });
    expect(limit5000).toHaveLength(4);
    expect(normalizeLimit(5000)).toBe(MAX_LIST_LIMIT);
    expect(normalizeLimit(Number.NaN)).toBe(DEFAULT_LIST_LIMIT);
    expect(normalizeLimit(0)).toBe(1);
  });

  it('insertFill and listFills by orderId, duplicate fillId rejects with DuplicateRecordError', async () => {
    const fill1: TraderFillRecord = {
      fillId: 'fill-1',
      orderId: 'ord-100',
      book: 'p1a',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 60000,
      qty: 0.25,
      fee: 0.05,
      liquidity: 'maker',
      t: 1000,
      bid: 59990,
      ask: 60000,
    };
    const fill2: TraderFillRecord = {
      ...fill1,
      fillId: 'fill-2',
      qty: 0.25,
      t: 1100,
    };

    await insertFill(fill1);
    await insertFill(fill2);

    const orderFills = await listFills({ orderId: 'ord-100' });
    expect(orderFills).toEqual([fill2, fill1]);

    // Duplicate fillId rejects
    try {
      await insertFill(fill1);
      expect.unreachable();
    } catch (err) {
      expect(err).toBeInstanceOf(DuplicateRecordError);
      const dup = err as DuplicateRecordError;
      expect(dup.collection).toBe('traderfills');
      expect(dup.id).toBe('fill-1');
    }
  });

  it('insertPosition enforces one open position per coin per book via DuplicateRecordError', async () => {
    const pos1: TraderPositionRecord = {
      positionId: 'pos-1',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 50000,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.1,
      funding: 0,
      realisedPnl: null,
    };

    await insertPosition(pos1);

    // Second OPEN position for same book and symbol rejects with DuplicateRecordError (id p1a:BTCUSDT)
    const pos2: TraderPositionRecord = {
      ...pos1,
      positionId: 'pos-2',
      entryT: 2000,
    };
    try {
      await insertPosition(pos2);
      expect.unreachable();
    } catch (err) {
      expect(err).toBeInstanceOf(DuplicateRecordError);
      const dup = err as DuplicateRecordError;
      expect(dup.collection).toBe('traderpositions');
      expect(dup.id).toBe('p1a:BTCUSDT');
    }

    // Same symbol in another book is accepted while first is open
    const posControl: TraderPositionRecord = {
      ...pos1,
      positionId: 'pos-ctrl',
      book: 'control',
    };
    await expect(insertPosition(posControl)).resolves.toBeUndefined();

    // After closePosition on the first, a new open position for same book and symbol is accepted
    await closePosition('pos-1', {
      exitPrice: 52000,
      exitT: 3000,
      exitReason: 'take profit',
      fees: 0.2,
      funding: 0,
      realisedPnl: 1999.8,
    });

    await expect(insertPosition(pos2)).resolves.toBeUndefined();
  });

  it('closePosition returns true once, sets status: closed and patch fields, returns false second time; updateOpenPosition handles open vs closed', async () => {
    const pos: TraderPositionRecord = {
      positionId: 'pos-test',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'ETHUSDT',
      side: 'short',
      qty: 2,
      entryPrice: 3000,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: 5000, stopPrice: 3100 },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.5,
      funding: 0,
      realisedPnl: null,
    };
    await insertPosition(pos);

    // updateOpenPosition succeeds on open position
    const updateRes = await updateOpenPosition('pos-test', {
      fees: 0.6,
      funding: -0.05,
      exitPlan: { timeStopAt: 6000, stopPrice: 3050 },
    });
    expect(updateRes).toBe(true);

    const fetchedOpen = await getPosition('pos-test');
    expect(fetchedOpen?.fees).toBe(0.6);
    expect(fetchedOpen?.funding).toBe(-0.05);
    expect(fetchedOpen?.exitPlan).toEqual({ timeStopAt: 6000, stopPrice: 3050 });

    // listPositions checks
    const openPositions = await listPositions({ status: 'open', symbol: 'ETHUSDT' });
    expect(openPositions).toHaveLength(1);
    expect(openPositions[0].positionId).toBe('pos-test');

    // closePosition returns true
    const closeRes1 = await closePosition('pos-test', {
      exitPrice: 2900,
      exitT: 2000,
      exitReason: 'time stop',
      fees: 1.0,
      funding: -0.05,
      realisedPnl: 198.95,
    });
    expect(closeRes1).toBe(true);

    const fetchedClosed = await getPosition('pos-test');
    expect(fetchedClosed?.status).toBe('closed');
    expect(fetchedClosed?.exitPrice).toBe(2900);
    expect(fetchedClosed?.exitT).toBe(2000);
    expect(fetchedClosed?.exitReason).toBe('time stop');
    expect(fetchedClosed?.fees).toBe(1.0);
    expect(fetchedClosed?.funding).toBe(-0.05);
    expect(fetchedClosed?.realisedPnl).toBe(198.95);

    const closedPositions = await listPositions({ status: 'closed' });
    expect(closedPositions).toHaveLength(1);
    expect(closedPositions[0].positionId).toBe('pos-test');

    // Second closePosition returns false
    const closeRes2 = await closePosition('pos-test', {
      exitPrice: 2800,
      exitT: 3000,
      exitReason: 'again',
      fees: 1.2,
      funding: 0,
      realisedPnl: 200,
    });
    expect(closeRes2).toBe(false);

    // updateOpenPosition on closed position returns false
    const updateAfterClose = await updateOpenPosition('pos-test', { fees: 2.0 });
    expect(updateAfterClose).toBe(false);
  });

  it('appendAudit then listAudit returns row with detail intact, filtered by kind and time', async () => {
    const audit1: TraderAuditRecord = {
      t: 1000,
      kind: 'engine_start',
      caller: 'engine',
      engineVersion: 1,
      book: null,
      symbol: null,
      detail: { note: 'started up', config: { dryRun: false } },
    };
    const audit2: TraderAuditRecord = {
      t: 2000,
      kind: 'order_placed',
      caller: 'engine',
      engineVersion: 1,
      book: 'p1a',
      symbol: 'BTCUSDT',
      detail: { orderId: 'ord-1' },
    };

    await appendAudit(audit1);
    await appendAudit(audit2);

    const allAudit = await listAudit();
    expect(allAudit).toEqual([audit2, audit1]);

    const kindFiltered = await listAudit({ kind: 'order_placed' });
    expect(kindFiltered).toEqual([audit2]);

    const timeFiltered = await listAudit({ fromMs: 1000, toMs: 2000 });
    expect(timeFiltered).toEqual([audit1]);
  });

  it('listAuditForOrder returns only rows whose detail.orderId matches, oldest first, and throws TypeError for empty or non-string', async () => {
    const row1: TraderAuditRecord = {
      t: 1000,
      kind: 'order_placed',
      caller: 'engine',
      engineVersion: 1,
      book: 'p1a',
      symbol: 'BTCUSDT',
      detail: { orderId: 'ord-target' },
    };
    const row2: TraderAuditRecord = {
      t: 2000,
      kind: 'order_filled',
      caller: 'engine',
      engineVersion: 1,
      book: 'p1a',
      symbol: 'BTCUSDT',
      detail: { orderId: 'ord-target', fillId: 'fill-1' },
    };
    const rowOther: TraderAuditRecord = {
      t: 1500,
      kind: 'order_placed',
      caller: 'engine',
      engineVersion: 1,
      book: 'p1a',
      symbol: 'ETHUSDT',
      detail: { orderId: 'ord-other' },
    };
    const rowNoOrder: TraderAuditRecord = {
      t: 1600,
      kind: 'engine_start',
      caller: 'engine',
      engineVersion: 1,
      book: null,
      symbol: null,
      detail: { note: 'started' },
    };

    await appendAudit(row1);
    await appendAudit(row2);
    await appendAudit(rowOther);
    await appendAudit(rowNoOrder);

    const matches = await listAuditForOrder('ord-target');
    expect(matches).toEqual([row1, row2]);

    await expect(listAuditForOrder('')).rejects.toThrow(TypeError);
    await expect(listAuditForOrder({ $ne: null } as unknown as string)).rejects.toThrow(TypeError);
  });

  it('listOpenPositionBooks lists each book with an open position once, sorted, also a book this image does not know', async () => {
    expect(await listOpenPositionBooks()).toEqual([]);
    await insertPosition(makePosition({ positionId: 'ob-1', book: 'p1a', symbol: 'BTCUSDT' }));
    await insertPosition(makePosition({ positionId: 'ob-2', book: 'p1a', symbol: 'ETHUSDT' }));
    await insertPosition(makePosition({ positionId: 'ob-3', book: 'control', symbol: 'BTCUSDT' }));
    await closePosition('ob-3', { exitPrice: 1, exitT: 2000, exitReason: 'time stop reached', fees: 0, funding: 0, realisedPnl: 0 });
    await insertPosition(makePosition({ positionId: 'ob-4', book: 'manual', symbol: 'SOLUSDT' }));
    // A book written by a newer engine version, which this image's schema does not list.
    await mongoose.connection.collection('traderpositions').insertOne({ positionId: 'ob-5', book: 't80d', symbol: 'XRPUSDT', status: 'open' });
    expect(await listOpenPositionBooks()).toEqual(['manual', 'p1a', 't80d']);
  });

  it('listPairRows reads the twins only: entries and positions of the span, exits until the grace after it, and the audit kinds of a pair report', async () => {
    const day = 86_400_000;
    const from = 10 * day;
    const to = 20 * day;
    const grace = 2 * day;
    const entry = (orderId: string, book: 't80' | 't80d' | 'p1a', createdAt: number) =>
      makeOrder({ orderId, book, createdAt, role: 'entry', status: 'filled', type: 'market', limitPrice: null, expiresAt: null, closedAt: createdAt, closeReason: 'filled' });
    const exit = (orderId: string, createdAt: number) =>
      makeOrder({ orderId, book: 't80d', createdAt, role: 'exit', status: 'filled', type: 'market', limitPrice: null, expiresAt: null, closedAt: createdAt, closeReason: 'filled', signalBarT: null, positionId: 'p-in' });
    for (const o of [
      entry('e-in', 't80', from),
      entry('e-in-d', 't80d', to - 1),
      entry('e-before', 't80', from - 1),
      entry('e-after', 't80', to),
      entry('e-other', 'p1a', from + 1),
      exit('x-grace', to + grace - 1),
      exit('x-late', to + grace),
    ]) {
      await insertOrder(o);
    }
    await insertPosition(makePosition({ positionId: 'p-in', book: 't80d', entryT: from + 5 }));
    await insertPosition(makePosition({ positionId: 'p-out', book: 't80', symbol: 'ETHUSDT', entryT: to }));
    await insertPosition(makePosition({ positionId: 'p-other', book: 'p1a', symbol: 'SOLUSDT', entryT: from + 5 }));
    for (const [kind, book, t] of [
      ['evaluate', 't80', from],
      ['reentry_planned', 't80d', from + 1],
      ['order_filled', 't80', from + 2],
      ['entry_lost', 'p1a', from + 3],
      ['entry_lost', 't80d', to],
    ] as const) {
      await appendAudit({ t, kind, caller: 'engine', engineVersion: 3, book, symbol: null, detail: {} });
    }
    const rows = await listPairRows({ books: ['t80', 't80d'], fromMs: from, toMs: to, exitGraceMs: grace });
    expect(rows.orders.map((o) => o.orderId).sort()).toEqual(['e-in', 'e-in-d', 'x-grace']);
    expect(rows.positions.map((p) => p.positionId)).toEqual(['p-in']);
    expect(rows.audit.map((a) => a.kind)).toEqual(['evaluate', 'reentry_planned']);
  });

  it('listClosedPositions includes exitT === fromMs, excludes exitT === toMs, excludes open positions and other books, oldest first', async () => {
    const basePos: TraderPositionRecord = {
      positionId: 'pos-1',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 50000,
      entryT: 500,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.1,
      funding: 0,
      realisedPnl: null,
    };

    // p1a closed at exitT: 1000 (fromMs) -> included
    const p1: TraderPositionRecord = { ...basePos, positionId: 'p1', symbol: 'BTCUSDT' };
    // p1a closed at exitT: 2000 (between) -> included
    const p2: TraderPositionRecord = { ...basePos, positionId: 'p2', symbol: 'ETHUSDT' };
    // p1a closed at exitT: 3000 (toMs) -> excluded
    const p3: TraderPositionRecord = { ...basePos, positionId: 'p3', symbol: 'SOLUSDT' };
    // control closed at exitT: 1500 -> excluded (different book)
    const pCtrl: TraderPositionRecord = { ...basePos, positionId: 'pCtrl', book: 'control', symbol: 'BTCUSDT' };
    // p1a open position -> excluded
    const pOpen: TraderPositionRecord = { ...basePos, positionId: 'pOpen', symbol: 'DOGEUSDT' };

    await insertPosition(p1);
    await closePosition('p1', { exitPrice: 51000, exitT: 1000, exitReason: 'tp', fees: 0.1, funding: 0, realisedPnl: 1000 });

    await insertPosition(p2);
    await closePosition('p2', { exitPrice: 52000, exitT: 2000, exitReason: 'tp', fees: 0.1, funding: 0, realisedPnl: 2000 });

    await insertPosition(p3);
    await closePosition('p3', { exitPrice: 53000, exitT: 3000, exitReason: 'tp', fees: 0.1, funding: 0, realisedPnl: 3000 });

    await insertPosition(pCtrl);
    await closePosition('pCtrl', { exitPrice: 51500, exitT: 1500, exitReason: 'tp', fees: 0.1, funding: 0, realisedPnl: 1500 });

    await insertPosition(pOpen);

    const results = await listClosedPositions({ book: 'p1a', fromMs: 1000, toMs: 3000 });
    expect(results.map((p) => p.positionId)).toEqual(['p1', 'p2']);
    expect(results[0].exitT).toBe(1000);
    expect(results[1].exitT).toBe(2000);
  });

  it('getEngineState returns default copy with no write, patchEngineState updates and leaves 1 doc', async () => {
    const state0 = await getEngineState();
    expect(state0).toEqual(DEFAULT_ENGINE_STATE);
    expect(await TraderState.countDocuments()).toBe(0);

    const patched1 = await patchEngineState({ paused: true, changedBy: 'test', changedAt: 5 });
    expect(patched1).toEqual({
      ...DEFAULT_ENGINE_STATE,
      paused: true,
      changedBy: 'test',
      changedAt: 5,
    });
    expect(await TraderState.countDocuments()).toBe(1);

    const fetchedAfterPatch = await getEngineState();
    expect(fetchedAfterPatch).toEqual(patched1);

    // Second patch leaves exactly one document
    const patched2 = await patchEngineState({ killed: true });
    expect(patched2.paused).toBe(true);
    expect(patched2.killed).toBe(true);
    expect(patched2.changedBy).toBe('test');
    expect(await TraderState.countDocuments()).toBe(1);
  });

  it('refuses non-finite numbers on the update paths, which skip schema validators', async () => {
    const pos: TraderPositionRecord = {
      positionId: 'pos-guard',
      book: 'control',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'SOLUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    };
    await insertPosition(pos);
    const good = { exitPrice: 101, exitT: 2000, exitReason: 'time_stop', fees: 0.1, funding: 0, realisedPnl: 0.9 };
    await expect(closePosition('pos-guard', { ...good, exitPrice: NaN })).rejects.toThrow(/exitPrice/);
    await expect(closePosition('pos-guard', { ...good, exitPrice: 0 })).rejects.toThrow(/exitPrice/);
    await expect(closePosition('pos-guard', { ...good, realisedPnl: Infinity })).rejects.toThrow(/realisedPnl/);
    await expect(updateOpenPosition('pos-guard', { fees: NaN })).rejects.toThrow(/fees/);
    expect((await getPosition('pos-guard'))?.status).toBe('open');
    expect(await closePosition('pos-guard', good)).toBe(true);
  });

  it('reads a null or missing kill or pause flag as set (fail closed)', async () => {
    await patchEngineState({ killed: true, paused: true });
    // The store refuses a null flag, so the broken row is written past it.
    await expect(
      patchEngineState({ killed: null as unknown as boolean, paused: null as unknown as boolean })
    ).rejects.toThrow(TypeError);
    await TraderState.collection.updateOne({ key: 'engine' }, { $set: { killed: null, paused: null } });
    let state = await getEngineState();
    expect(state.killed).toBe(true);
    expect(state.paused).toBe(true);

    await TraderState.collection.updateOne({ key: 'engine' }, { $unset: { killed: '', paused: '' } });
    state = await getEngineState();
    expect(state.killed).toBe(true);
    expect(state.paused).toBe(true);

    await patchEngineState({ killed: false, paused: false });
    state = await getEngineState();
    expect(state.killed).toBe(false);
    expect(state.paused).toBe(false);
  });

  it('patchEngineState survives two first writers racing on an empty collection', async () => {
    const results = await Promise.all([
      patchEngineState({ paused: true }),
      patchEngineState({ changedAt: 7 }),
      patchEngineState({ evaluateNowRequestedAt: 1 }),
    ]);
    expect(results).toHaveLength(3);
    const state = await getEngineState();
    expect(state).toMatchObject({ paused: true, changedAt: 7, evaluateNowRequestedAt: 1 });
    expect(await TraderState.countDocuments()).toBe(1);
  });

  it('a state patch cannot rename the row, add a field or carry a wrong type', async () => {
    await patchEngineState({ killed: true, changedBy: 'ops', changedAt: 5 });
    await expect(patchEngineState({ key: 'other' } as never)).rejects.toThrow(RangeError);
    await expect(patchEngineState({ $set: { killed: false } } as never)).rejects.toThrow(RangeError);
    await expect(patchEngineState({ killed: 'false' } as never)).rejects.toThrow(TypeError);
    await expect(patchEngineState({ heartbeatAt: 1 } as never)).rejects.toThrow(RangeError);
    await expect(patchEngineState({ engineVersion: 1 } as never)).rejects.toThrow(RangeError);
    await expect(patchEngineState({ heartbeatAt: Number.POSITIVE_INFINITY } as never)).rejects.toThrow(RangeError);
    await expect(patchEngineState({ changedBy: 'not a label!' })).rejects.toThrow(RangeError);
    await expect(patchEngineState({ changedBy: { $ne: null } } as never)).rejects.toThrow(RangeError);
    await expect(patchEngineState(null as never)).rejects.toThrow(TypeError);
    // The kill survived every refused patch, and there is still exactly one row.
    const state = await getEngineState();
    expect(state.killed).toBe(true);
    expect(state.changedBy).toBe('ops');
    expect(await TraderState.countDocuments()).toBe(1);
    expect(await TraderState.countDocuments({ key: 'engine' })).toBe(1);
  });

  it('closeOrder checks its patch and updateOpenPosition checks the exit plan', async () => {
    await insertOrder(makeOrder({ orderId: 'co-1' }));
    await expect(
      closeOrder('co-1', { status: 'bogus' as never, closedAt: 10, closeReason: 'x' })
    ).rejects.toThrow(RangeError);
    await expect(
      closeOrder('co-1', { status: 'resting' as never, closedAt: 10, closeReason: 'x' })
    ).rejects.toThrow(RangeError);
    await expect(
      closeOrder('co-1', { status: 'cancelled', closedAt: Number.POSITIVE_INFINITY, closeReason: 'x' })
    ).rejects.toThrow();
    await expect(
      closeOrder('co-1', { status: 'cancelled', closedAt: 10, closeReason: { $ne: null } as never })
    ).rejects.toThrow(TypeError);
    expect((await getOrder('co-1'))?.status).toBe('resting');

    await insertPosition(makePosition({ positionId: 'xp-1', exitPlan: { timeStopAt: 500, stopPrice: 90 } }));
    for (const bad of [
      null,
      { $ne: null },
      { timeStopAt: Number.POSITIVE_INFINITY, stopPrice: null },
      { timeStopAt: 500, stopPrice: -1 },
      { timeStopAt: 500 },
      { timeStopAt: 500, stopPrice: 90, extra: 1 },
    ]) {
      await expect(updateOpenPosition('xp-1', { exitPlan: bad as never })).rejects.toThrow();
    }
    expect((await getPosition('xp-1'))?.exitPlan).toEqual({ timeStopAt: 500, stopPrice: 90 });
    expect(await updateOpenPosition('xp-1', { exitPlan: { timeStopAt: null, stopPrice: null } })).toBe(true);
  });

  it('insert functions refuse an id longer than 128 characters', async () => {
    const long = 'x'.repeat(129);
    await expect(insertOrder(makeOrder({ orderId: long }))).rejects.toThrow(TypeError);
    await expect(insertOrder(makeOrder({ orderId: 'ok-1', replacesOrderId: long }))).rejects.toThrow(TypeError);
    await expect(insertPosition(makePosition({ positionId: long }))).rejects.toThrow(TypeError);
    await expect(insertFill(makeFill({ fillId: long }))).rejects.toThrow(TypeError);
    await expect(insertFill(makeFill({ fillId: 'f-ok', orderId: long }))).rejects.toThrow(TypeError);
    expect(await listOrders({})).toEqual([]);
  });

  it('input checks: an object in place of a book is refused before any query, also with rows present', async () => {
    await insertOrder(makeOrder({ orderId: 'seed-1', book: 'control' }));
    await insertOrder(makeOrder({ orderId: 'seed-2', book: 'manual', symbol: 'ETHUSDT' }));
    await expect(countPositions({ book: { $ne: null } as never, status: 'open' })).rejects.toThrow(RangeError);
    const badBook = { $ne: null } as unknown as TraderBook;
    await expect(listOrders({ book: badBook })).rejects.toThrow(RangeError);
    await expect(listFills({ book: badBook })).rejects.toThrow(RangeError);
    await expect(listPositions({ book: badBook })).rejects.toThrow(RangeError);
    await expect(listClosedPositions({ book: badBook, fromMs: 0, toMs: 1000 })).rejects.toThrow(RangeError);
  });

  it('input checks: listOrders rejects invalid symbol, status, empty book, and NaN fromMs', async () => {
    await expect(listOrders({ symbol: { $gt: '' } as unknown as string })).rejects.toThrow(RangeError);
    await expect(listOrders({ status: 'open' as unknown as OrderStatus })).rejects.toThrow(RangeError);
    await expect(listOrders({ book: '' as unknown as TraderBook })).rejects.toThrow(RangeError);
    await expect(listOrders({ fromMs: Number.NaN })).rejects.toThrow();
  });

  it('input checks: getOrder, getPosition, listAuditForOrder, closeOrder, closePosition, updateOpenPosition reject object id with TypeError', async () => {
    const badId = { $ne: null } as unknown as string;
    await expect(getOrder(badId)).rejects.toThrow(TypeError);
    await expect(getPosition(badId)).rejects.toThrow(TypeError);
    await expect(listAuditForOrder(badId)).rejects.toThrow(TypeError);
    await expect(closePosition(badId, { exitPrice: 100, exitT: 1000, exitReason: 'tp', fees: 0, funding: 0, realisedPnl: 0 })).rejects.toThrow(TypeError);
    await expect(updateOpenPosition(badId, { fees: 1 })).rejects.toThrow(TypeError);

    // closeOrder with bad orderId writes nothing: existing resting order still rests
    await insertOrder(sampleOrder);
    await expect(closeOrder(badId, { status: 'cancelled', closedAt: 2000, closeReason: 'test' })).rejects.toThrow(TypeError);
    const orderStillResting = await getOrder('ord-100');
    expect(orderStillResting?.status).toBe('resting');

    // closeOrder with bad patch.positionId rejects with TypeError
    await expect(closeOrder('ord-100', { status: 'filled', closedAt: 2000, closeReason: 'test', positionId: badId })).rejects.toThrow(TypeError);
  });

  it('input checks: getOrder rejects id longer than 128 characters with TypeError', async () => {
    await expect(getOrder('x'.repeat(129))).rejects.toThrow(TypeError);
  });

  it('input checks: insertOrder rejects invalid book and symbol with RangeError', async () => {
    await expect(insertOrder({ ...sampleOrder, orderId: 'ord-bad-book', book: 'other' as unknown as TraderBook })).rejects.toThrow(RangeError);
    expect(await getOrder('ord-bad-book')).toBeNull();

    await expect(insertOrder({ ...sampleOrder, orderId: 'ord-bad-sym', symbol: 'btc/usdt' })).rejects.toThrow(RangeError);
    expect(await getOrder('ord-bad-sym')).toBeNull();
  });

  it('input checks: appendAudit rejects bad kind with RangeError; writes with book: null and symbol: null and valid kind', async () => {
    const badKindAudit: TraderAuditRecord = {
      t: 1000,
      kind: 'Bad Kind',
      caller: 'engine',
      engineVersion: 1,
      book: null,
      symbol: null,
      detail: {},
    };
    await expect(appendAudit(badKindAudit)).rejects.toThrow(RangeError);

    const validAudit: TraderAuditRecord = {
      t: 1000,
      kind: 'engine_start',
      caller: 'engine',
      engineVersion: 1,
      book: null,
      symbol: null,
      detail: { ok: true },
    };
    await expect(appendAudit(validAudit)).resolves.toBeUndefined();
    const rows = await listAudit({ kind: 'engine_start' });
    expect(rows).toHaveLength(1);
    expect(rows[0].book).toBeNull();
    expect(rows[0].symbol).toBeNull();
  });

  it('countOrders and countPositions return exact counts and reject object filter', async () => {
    // Insert 3 resting orders and 2 open positions in book 'control' (different symbols)
    for (let i = 1; i <= 3; i++) {
      await insertOrder({
        ...sampleOrder,
        orderId: `ctrl-ord-${i}`,
        book: 'control',
        symbol: `SYM${i}USDT`,
        status: 'resting',
      });
    }
    for (let i = 1; i <= 2; i++) {
      await insertPosition({
        positionId: `ctrl-pos-${i}`,
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: `SYM${i}USDT`,
        side: 'long',
        qty: 1,
        entryPrice: 100,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: null, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0,
        funding: 0,
        realisedPnl: null,
      });
    }

    // 1 of each in 'manual'
    await insertOrder({
      ...sampleOrder,
      orderId: 'man-ord-1',
      book: 'manual',
      symbol: 'BTCUSDT',
      status: 'resting',
    });
    await insertPosition({
      positionId: 'man-pos-1',
      book: 'manual',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    });

    const ctrlOrders = await countOrders({ book: 'control', status: 'resting' });
    const ctrlPositions = await countPositions({ book: 'control', status: 'open' });
    expect(ctrlOrders).toBe(3);
    expect(ctrlPositions).toBe(2);

    const manOrders = await countOrders({ book: 'manual', status: 'resting' });
    const manPositions = await countPositions({ book: 'manual', status: 'open' });
    expect(manOrders).toBe(1);
    expect(manPositions).toBe(1);

    await expect(countOrders({ book: { $ne: null } as unknown as TraderBook, status: 'resting' })).rejects.toThrow(RangeError);
  });

  it('ensureTraderIndexes creates sparse index on { detail.orderId: 1, t: 1 } in audit collection', async () => {
    const indexes = await TraderAudit.collection.indexes();
    const orderIndex = indexes.find(
      (idx) => idx.key && idx.key['detail.orderId'] === 1 && idx.key.t === 1
    );
    expect(orderIndex).toBeDefined();
    expect(orderIndex?.sparse).toBe(true);
  });

  it('exported guards assertId, assertBook, assertSymbol behave as specified', () => {
    expect(assertId('orderId', 'ord-123')).toBe('ord-123');
    expect(() => assertId('orderId', '')).toThrow(TypeError);
    expect(() => assertId('orderId', 'a'.repeat(129))).toThrow(TypeError);
    expect(() => assertId('orderId', { id: 1 })).toThrow(TypeError);

    expect(assertBook('p1a')).toBe('p1a');
    expect(assertBook('control')).toBe('control');
    expect(assertBook('manual')).toBe('manual');
    expect(() => assertBook('other')).toThrow(RangeError);
    expect(() => assertBook({ $ne: null })).toThrow(RangeError);

    expect(assertSymbol('BTCUSDT')).toBe('BTCUSDT');
    expect(assertSymbol('A1')).toBe('A1');
    expect(() => assertSymbol('A')).toThrow(RangeError);
    expect(() => assertSymbol('btc/usdt')).toThrow(RangeError);
    expect(() => assertSymbol({ $gt: '' })).toThrow(RangeError);
  });

  it('does not export forbidden deletion or forbidden update functions', () => {
    const exportedKeys = Object.keys(store);
    const banned = [
      'deleteOrder',
      'deleteFill',
      'deletePosition',
      'deleteAudit',
      'updateAudit',
      'updateFill',
    ];
    for (const b of banned) {
      expect(exportedKeys).not.toContain(b);
    }
  });

  // --- Futures records tests (brief 09b) ---

  it('engine state handles flattenHandledAt and lastEvaluatedBarT fields and rejects NaN', async () => {
    const state0 = await getEngineState();
    expect(state0.flattenHandledAt).toBeNull();
    expect(state0.lastEvaluatedBarT).toBeNull();

    const patched1 = await patchEngineState({ lastEvaluatedBarT: 1000, flattenHandledAt: 2000 });
    expect(patched1.lastEvaluatedBarT).toBe(1000);
    expect(patched1.flattenHandledAt).toBe(2000);

    const fetched1 = await getEngineState();
    expect(fetched1.lastEvaluatedBarT).toBe(1000);
    expect(fetched1.flattenHandledAt).toBe(2000);

    const patched2 = await patchEngineState({ paused: true });
    expect(patched2.lastEvaluatedBarT).toBe(1000);
    expect(patched2.flattenHandledAt).toBe(2000);
    expect(patched2.paused).toBe(true);

    await expect(patchEngineState({ lastEvaluatedBarT: Number.NaN })).rejects.toThrow(RangeError);
  });

  it('position leverage and liquidationPrice round-trip, rejects leverage < 1 and liquidationPrice <= 0', async () => {
    const pos1 = makePosition({
      positionId: 'pos-lev-1',
      leverage: 1,
      liquidationPrice: null,
    });
    await insertPosition(pos1);
    const fetched1 = await getPosition('pos-lev-1');
    expect(fetched1?.leverage).toBe(1);
    expect(fetched1?.liquidationPrice).toBeNull();

    const pos2 = makePosition({
      positionId: 'pos-lev-2',
      symbol: 'ETHUSDT',
      leverage: 5,
      liquidationPrice: 80.8,
    });
    await insertPosition(pos2);
    const fetched2 = await getPosition('pos-lev-2');
    expect(fetched2?.leverage).toBe(5);
    expect(fetched2?.liquidationPrice).toBe(80.8);

    const badLev = makePosition({
      positionId: 'pos-bad-lev',
      symbol: 'SOLUSDT',
      leverage: 0.5,
    });
    await expect(insertPosition(badLev)).rejects.toThrow(/leverage/);
    expect(await getPosition('pos-bad-lev')).toBeNull();

    const badLiq = makePosition({
      positionId: 'pos-bad-liq',
      symbol: 'SOLUSDT',
      leverage: 1,
      liquidationPrice: -1,
    });
    await expect(insertPosition(badLiq)).rejects.toThrow(/liquidationPrice/);
    expect(await getPosition('pos-bad-liq')).toBeNull();
  });

  it('initAccount stores and returns on first call, returns first row unchanged on second call, handles concurrent calls', async () => {
    const acc1: TraderAccountRecord = {
      book: 'p1a',
      startBalance: 10000,
      leverage: 5,
      dayKey: '2026-11-15',
      equityAtDayStart: 10000,
      dayLowEquity: 9800,
      updatedAt: 1000,
    };
    const res1 = await initAccount(acc1);
    expect(res1).toEqual(acc1);

    const acc1Different: TraderAccountRecord = {
      book: 'p1a',
      startBalance: 50000,
      leverage: 10,
      dayKey: '2026-11-16',
      equityAtDayStart: 50000,
      dayLowEquity: 49000,
      updatedAt: 2000,
    };
    const res2 = await initAccount(acc1Different);
    expect(res2).toEqual(acc1);

    // Two concurrent first calls on an uninitialized book resolve to the same stored row
    const accControlA: TraderAccountRecord = {
      book: 'control',
      startBalance: 20000,
      leverage: 3,
      dayKey: '2026-11-15',
      equityAtDayStart: 20000,
      dayLowEquity: 19500,
      updatedAt: 1000,
    };
    const accControlB: TraderAccountRecord = {
      book: 'control',
      startBalance: 30000,
      leverage: 4,
      dayKey: '2026-11-15',
      equityAtDayStart: 30000,
      dayLowEquity: 29500,
      updatedAt: 1000,
    };
    const [concurrent1, concurrent2] = await Promise.all([
      initAccount(accControlA),
      initAccount(accControlB),
    ]);
    expect(concurrent1).toEqual(concurrent2);
    const inDb = await getAccount('control');
    expect(inDb).toEqual(concurrent1);
  });

  it('getAccount of a book with no row is null, rejects invalid book with RangeError', async () => {
    const acc = await getAccount('manual');
    expect(acc).toBeNull();

    await expect(getAccount({ $ne: null } as never)).rejects.toThrow(RangeError);
  });

  it('patchAccountDay returns false for non-existent row, updates fields, rejects invalid dayKey and NaN equity', async () => {
    const noRow = await patchAccountDay('manual', {
      dayKey: '2026-11-15',
      equityAtDayStart: 1000,
      dayLowEquity: 900,
      updatedAt: 2000,
    });
    expect(noRow).toBe(false);

    await initAccount({
      book: 'manual',
      startBalance: 5000,
      leverage: 2,
      dayKey: '2026-11-15',
      equityAtDayStart: 5000,
      dayLowEquity: 4900,
      updatedAt: 1000,
    });

    const patched = await patchAccountDay('manual', {
      dayKey: '2026-11-16',
      equityAtDayStart: 5100,
      dayLowEquity: 5050,
      updatedAt: 2000,
    });
    expect(patched).toBe(true);

    const fetched = await getAccount('manual');
    expect(fetched?.dayKey).toBe('2026-11-16');
    expect(fetched?.equityAtDayStart).toBe(5100);
    expect(fetched?.dayLowEquity).toBe(5050);
    expect(fetched?.updatedAt).toBe(2000);
    expect(fetched?.startBalance).toBe(5000);
    expect(fetched?.leverage).toBe(2);

    await expect(
      patchAccountDay('manual', {
        dayKey: '2026-1-5',
        equityAtDayStart: 5100,
        dayLowEquity: 5050,
        updatedAt: 2000,
      })
    ).rejects.toThrow(RangeError);

    await expect(
      patchAccountDay('manual', {
        dayKey: '2026-11-16',
        equityAtDayStart: Number.NaN,
        dayLowEquity: 5050,
        updatedAt: 2000,
      })
    ).rejects.toThrow();
  });

  it('insertFunding writes once, rejects duplicate with false keeping first amount, rejects NaN amount', async () => {
    const fundingRow: TraderFundingRecord = {
      positionId: 'pos-f-1',
      book: 'p1a',
      symbol: 'BTCUSDT',
      fundingTime: 1000,
      rate: 0.0001,
      markPrice: 50000,
      markSource: 'venue',
      side: 'long',
      qty: 1,
      amount: 5,
      recordedAt: 1001,
    };
    const first = await insertFunding(fundingRow);
    expect(first).toBe(true);

    const second = await insertFunding({ ...fundingRow, amount: 99 });
    expect(second).toBe(false);

    const list = await listFunding({ positionId: 'pos-f-1' });
    expect(list).toHaveLength(1);
    expect(list[0].amount).toBe(5);

    await expect(insertFunding({ ...fundingRow, fundingTime: 2000, amount: Number.NaN })).rejects.toThrow();
  });

  it('listFunding by positionId returns newest first and honours fromMs and toMs; sumFunding aggregates', async () => {
    const f1: TraderFundingRecord = {
      positionId: 'pos-f-2',
      book: 'p1a',
      symbol: 'BTCUSDT',
      fundingTime: 1000,
      rate: 0.0001,
      markPrice: 50000,
      markSource: 'venue',
      side: 'long',
      qty: 1,
      amount: 0.02,
      recordedAt: 1001,
    };
    const f2: TraderFundingRecord = {
      ...f1,
      fundingTime: 2000,
      amount: -0.05,
      recordedAt: 2001,
    };
    const f3: TraderFundingRecord = {
      ...f1,
      fundingTime: 3000,
      amount: 0.01,
      recordedAt: 3001,
    };
    await insertFunding(f1);
    await insertFunding(f2);
    await insertFunding(f3);

    const list = await listFunding({ positionId: 'pos-f-2' });
    expect(list.map((r) => r.fundingTime)).toEqual([3000, 2000, 1000]);

    const bounded = await listFunding({ positionId: 'pos-f-2', fromMs: 1000, toMs: 3000 });
    expect(bounded.map((r) => r.fundingTime)).toEqual([2000, 1000]);

    const sum = await sumFunding('pos-f-2');
    expect(sum).toBeCloseTo(-0.02, 5);

    const zero = await sumFunding('unknown-pos');
    expect(zero).toBe(0);
  });

  it('applyLateFunding updates closed position and rejects open position', async () => {
    const pos = makePosition({
      positionId: 'pos-late-1',
      book: 'p1a',
      status: 'open',
      funding: 0.1,
      realisedPnl: null,
    });
    await insertPosition(pos);

    // On open position, returns false and writes nothing
    const resOpen = await applyLateFunding('pos-late-1', 0.02);
    expect(resOpen).toBe(false);

    // Close position with funding 0.1 and realisedPnl 5
    await closePosition('pos-late-1', {
      exitPrice: 100,
      exitT: 2000,
      exitReason: 'tp',
      fees: 0.05,
      funding: 0.1,
      realisedPnl: 5,
    });

    const resClosed = await applyLateFunding('pos-late-1', 0.02);
    expect(resClosed).toBe(true);

    const fetched = await getPosition('pos-late-1');
    expect(fetched?.funding).toBeCloseTo(0.12, 5);
    expect(fetched?.realisedPnl).toBeCloseTo(4.98, 5);
  });

  it('applyLateFunding honours expectedFunding parameter and rejects NaN expectedFunding', async () => {
    const pos = makePosition({
      positionId: 'pos-late-expected',
      book: 'p1a',
      status: 'open',
      funding: 0,
      realisedPnl: null,
    });
    await insertPosition(pos);

    // Close position with funding 0.1 and realisedPnl 5
    await closePosition('pos-late-expected', {
      exitPrice: 100,
      exitT: 2000,
      exitReason: 'tp',
      fees: 0.05,
      funding: 0.1,
      realisedPnl: 5,
    });

    // on a closed position with funding 0.1 and realisedPnl 5, applyLateFunding(id, 0.02, 0.1) returns true and gives 0.12 and 4.98
    const res1 = await applyLateFunding('pos-late-expected', 0.02, 0.1);
    expect(res1).toBe(true);

    const fetched1 = await getPosition('pos-late-expected');
    expect(fetched1?.funding).toBeCloseTo(0.12, 5);
    expect(fetched1?.realisedPnl).toBeCloseTo(4.98, 5);

    // a second identical call (stale expectation 0.1) returns false and changes nothing
    const res2 = await applyLateFunding('pos-late-expected', 0.02, 0.1);
    expect(res2).toBe(false);

    const fetched2 = await getPosition('pos-late-expected');
    expect(fetched2?.funding).toBeCloseTo(0.12, 5);
    expect(fetched2?.realisedPnl).toBeCloseTo(4.98, 5);

    // applyLateFunding(id, 0.02, Number.NaN) rejects
    await expect(applyLateFunding('pos-late-expected', 0.02, Number.NaN)).rejects.toThrow(/expectedFunding/);

    // and the two-argument form still works
    const resTwo = await applyLateFunding('pos-late-expected', 0.02);
    expect(resTwo).toBe(true);

    const fetched3 = await getPosition('pos-late-expected');
    expect(fetched3?.funding).toBeCloseTo(0.14, 5);
    expect(fetched3?.realisedPnl).toBeCloseTo(4.96, 5);
  });

  it('sumRealised aggregates closed positions of a book and returns count', async () => {
    // two closed positions (realisedPnl 5 and -2) and one open position in 'control'
    const p1 = makePosition({ positionId: 'p-sr-1', book: 'control', symbol: 'BTCUSDT' });
    const p2 = makePosition({ positionId: 'p-sr-2', book: 'control', symbol: 'ETHUSDT' });
    const p3Open = makePosition({ positionId: 'p-sr-3', book: 'control', symbol: 'SOLUSDT' });
    // one closed (9) in 'manual'
    const pMan = makePosition({ positionId: 'p-sr-man', book: 'manual', symbol: 'BTCUSDT' });

    await insertPosition(p1);
    await closePosition('p-sr-1', { exitPrice: 100, exitT: 2000, exitReason: 'tp', fees: 0, funding: 0, realisedPnl: 5 });

    await insertPosition(p2);
    await closePosition('p-sr-2', { exitPrice: 100, exitT: 2000, exitReason: 'sl', fees: 0, funding: 0, realisedPnl: -2 });

    await insertPosition(p3Open);

    await insertPosition(pMan);
    await closePosition('p-sr-man', { exitPrice: 100, exitT: 2000, exitReason: 'tp', fees: 0, funding: 0, realisedPnl: 9 });

    const ctrlSum = await sumRealised('control');
    expect(ctrlSum).toEqual({ realisedPnl: 3, closed: 2 });

    const p1aSum = await sumRealised('p1a');
    expect(p1aSum).toEqual({ realisedPnl: 0, closed: 0 });
  });

  it('insertScore writes once, getScore returns spotScore null, setScoreSpot updates spotScore, listScores sorts newest first, rejects invalid symbol', async () => {
    const scoreRec: TraderScoreRecord = {
      symbol: 'BTCUSDT',
      interval: '1h',
      barT: 1000,
      engineVersion: 1,
      source: 'perp',
      score: 75.5,
      tier: 'strong_long',
      components: [{ category: 'trend', score: 80, weight: 1 }],
      inputs: { candles: 100, htfCandles: 50, hasFutures: true, hasSentiment: true, hasHtf: true },
      spotScore: null,
      createdAt: 1000,
    };

    const first = await insertScore(scoreRec);
    expect(first).toBe(true);

    const dup = await insertScore({ ...scoreRec, score: 50 });
    expect(dup).toBe(false);

    const key = { symbol: 'BTCUSDT', interval: '1h', barT: 1000, engineVersion: 1 };
    const fetched = await getScore(key);
    expect(fetched).not.toBeNull();
    expect(fetched?.score).toBe(75.5);
    expect(fetched?.spotScore).toBeNull();
    expect(fetched?.source).toBe('perp');

    const spotRes = await setScoreSpot(key, 12.5);
    expect(spotRes).toBe(true);

    const fetchedAfterSpot = await getScore(key);
    expect(fetchedAfterSpot?.spotScore).toBe(12.5);

    const unknownKey = { symbol: 'ETHUSDT', interval: '1h', barT: 1000, engineVersion: 1 };
    const spotUnknown = await setScoreSpot(unknownKey, 10);
    expect(spotUnknown).toBe(false);

    // listScores({ symbol }) returns newest bar first
    const scoreRec2: TraderScoreRecord = {
      ...scoreRec,
      barT: 2000,
      createdAt: 2000,
    };
    await insertScore(scoreRec2);

    const scores = await listScores({ symbol: 'BTCUSDT' });
    expect(scores.map((s) => s.barT)).toEqual([2000, 1000]);

    await expect(insertScore({ ...scoreRec, symbol: { $ne: null } as never })).rejects.toThrow(RangeError);
  });

  it('a score row keeps its SuperTrend direction: 1 and -1 are stored and read back, an absent or null one reads null, anything else is refused before a write, and a row written before the field existed reads null', async () => {
    const rec = (barT: number, extra: Partial<TraderScoreRecord> = {}): TraderScoreRecord => ({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      engineVersion: 3,
      source: 'perp',
      score: 12.5,
      tier: 'neutral',
      components: [{ category: 'trend', score: 80, weight: 1 }],
      inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
      spotScore: null,
      createdAt: 1000,
      ...extra,
    });
    const key = (barT: number) => ({ symbol: 'BTCUSDT', interval: '4h', barT, engineVersion: 3 });

    expect(await insertScore(rec(14_400_000, { supertrendDir: 1 }))).toBe(true);
    expect(await insertScore(rec(28_800_000, { supertrendDir: -1 }))).toBe(true);
    expect(await insertScore(rec(43_200_000, { supertrendDir: null }))).toBe(true);
    expect(await insertScore(rec(57_600_000))).toBe(true);
    expect((await getScore(key(14_400_000)))?.supertrendDir).toBe(1);
    expect((await getScore(key(28_800_000)))?.supertrendDir).toBe(-1);
    expect((await getScore(key(43_200_000)))?.supertrendDir).toBeNull();
    expect((await getScore(key(57_600_000)))?.supertrendDir).toBeNull();
    expect((await listScores({ symbol: 'BTCUSDT' })).map((s) => s.supertrendDir)).toEqual([null, null, -1, 1]);

    const before = await mongoose.connection.db!.collection('traderscores').countDocuments({});
    for (const bad of [0, 2, -2, 0.5, Number.NaN, '1']) {
      await expect(insertScore(rec(72_000_000, { supertrendDir: bad as never }))).rejects.toThrow(/supertrendDir/);
    }
    expect(await mongoose.connection.db!.collection('traderscores').countDocuments({})).toBe(before);

    // A document from before the field existed, written as the older code wrote it.
    await mongoose.connection.db!.collection('traderscores').insertOne({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT: 86_400_000,
      engineVersion: 3,
      source: 'perp',
      score: 1,
      tier: 'neutral',
      components: [{ category: 'trend', score: 5, weight: 1 }],
      inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
      spotScore: null,
      createdAt: 1000,
    });
    const old = await getScore(key(86_400_000));
    expect(old?.components).toEqual([{ category: 'trend', score: 5, weight: 1 }]);
    expect(old?.supertrendDir).toBeNull();
  });

  it('ensureTraderIndexes creates unique index on traderfunding and traderscores', async () => {
    const fundingIndexes = await mongoose.connection.db?.collection('traderfunding').indexes();
    const fundingUnique = fundingIndexes?.find(
      (idx) => idx.key && idx.key.positionId === 1 && idx.key.fundingTime === 1
    );
    expect(fundingUnique).toBeDefined();
    expect(fundingUnique?.unique).toBe(true);

    const scoreIndexes = await mongoose.connection.db?.collection('traderscores').indexes();
    const scoreUnique = scoreIndexes?.find(
      (idx) =>
        idx.key &&
        idx.key.symbol === 1 &&
        idx.key.interval === 1 &&
        idx.key.barT === 1 &&
        idx.key.engineVersion === 1
    );
    expect(scoreUnique).toBeDefined();
    expect(scoreUnique?.unique).toBe(true);
  });

  describe('engine lease (brief 16)', () => {
    const OWNER_A = 'engine-aaaaaaaa';
    const OWNER_B = 'engine-bbbbbbbb';
    const STALE_MS = 180_000;

    async function writeStateRow(fields: Record<string, unknown>) {
      await TraderState.updateOne({ key: 'engine' }, { $set: fields }, { upsert: true });
    }

    it('1. Empty collection: A acquires (true). getEngineState() then reads leaseOwner A, leaseAt now, paused: false, killed: false, heartbeatAt: null', async () => {
      const now = 1_000_000;
      const ok = await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      expect(ok).toBe(true);
      const state = await getEngineState();
      expect(state.leaseOwner).toBe(OWNER_A);
      expect(state.leaseAt).toBe(now);
      expect(state.paused).toBe(false);
      expect(state.killed).toBe(false);
      expect(state.heartbeatAt).toBeNull();
    });

    it('2. A holds a fresh lease: B gets false, and the row is unchanged (compare the whole state before and after)', async () => {
      const now = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      const before = await getEngineState();

      const ok = await acquireEngineLease({ owner: OWNER_B, now: now + 1000, staleMs: STALE_MS });
      expect(ok).toBe(false);
      const after = await getEngineState();
      expect(after).toEqual(before);
    });

    it('3. A acquires again later: true, leaseAt moves', async () => {
      const now1 = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now: now1, staleMs: STALE_MS });
      const now2 = 1_010_000;
      const ok = await acquireEngineLease({ owner: OWNER_A, now: now2, staleMs: STALE_MS });
      expect(ok).toBe(true);
      const state = await getEngineState();
      expect(state.leaseOwner).toBe(OWNER_A);
      expect(state.leaseAt).toBe(now2);
    });

    it('4. As leaseAt and heartbeatAt both older than staleMs: B acquires, the row names B', async () => {
      const now1 = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now: now1, staleMs: STALE_MS });
      await renewEngineLease({ owner: OWNER_A, now: now1 + 1000, engineVersion: 1 });

      const now2 = now1 + STALE_MS + 5000;
      const ok = await acquireEngineLease({ owner: OWNER_B, now: now2, staleMs: STALE_MS });
      expect(ok).toBe(true);
      const state = await getEngineState();
      expect(state.leaseOwner).toBe(OWNER_B);
      expect(state.leaseAt).toBe(now2);
    });

    it('5. As leaseAt old but heartbeatAt fresh: B gets false. As leaseAt fresh but heartbeatAt old: B gets false', async () => {
      const now = 1_000_000;
      // Case 1: leaseAt old, heartbeatAt fresh
      await acquireEngineLease({ owner: OWNER_A, now: now - STALE_MS - 1000, staleMs: STALE_MS });
      await TraderState.collection.updateOne({ key: 'engine' }, { $set: { heartbeatAt: now - 1000 } });
      let ok = await acquireEngineLease({ owner: OWNER_B, now, staleMs: STALE_MS });
      expect(ok).toBe(false);

      // Case 2: leaseAt fresh, heartbeatAt old
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      await TraderState.collection.updateOne({ key: 'engine' }, { $set: { heartbeatAt: now - STALE_MS - 1000 } });
      ok = await acquireEngineLease({ owner: OWNER_B, now, staleMs: STALE_MS });
      expect(ok).toBe(false);
    });

    it('6. The old images row (made with patchEngineState({ heartbeatAt }), no lease fields): heartbeat 10 s old gives false, heartbeat 200 s old gives true, heartbeatAt: null gives true', async () => {
      const now = 1_000_000;
      // Heartbeat 10s old
      await writeStateRow({ heartbeatAt: now - 10_000 });
      await TraderState.collection.updateOne({ key: 'engine' }, { $unset: { leaseOwner: '', leaseAt: '' } });
      let ok = await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      expect(ok).toBe(false);

      // Heartbeat 200s old (STALE_MS is 180s)
      await TraderState.collection.updateOne({ key: 'engine' }, { $set: { heartbeatAt: now - 200_000 } });
      ok = await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      expect(ok).toBe(true);

      // Reset to old image row with heartbeatAt: null
      await TraderState.collection.updateOne({ key: 'engine' }, { $set: { heartbeatAt: null }, $unset: { leaseOwner: '', leaseAt: '' } });
      ok = await acquireEngineLease({ owner: OWNER_B, now, staleMs: STALE_MS });
      expect(ok).toBe(true);
      const state = await getEngineState();
      expect(state.leaseOwner).toBe(OWNER_B);
    });

    it('7. Boundary: a heartbeat exactly now - staleMs old with no lease owner gives false (the comparison is strict), one millisecond older gives true', async () => {
      const now = 1_000_000;
      await TraderState.collection.updateOne(
        { key: 'engine' },
        { $set: { key: 'engine', heartbeatAt: now - STALE_MS }, $unset: { leaseOwner: '', leaseAt: '' } },
        { upsert: true }
      );
      let ok = await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      expect(ok).toBe(false);

      await TraderState.collection.updateOne(
        { key: 'engine' },
        { $set: { heartbeatAt: now - STALE_MS - 1 } }
      );
      ok = await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      expect(ok).toBe(true);
    });

    it('8. Two acquires at once on an empty collection (Promise.all of A and B): exactly one true, and the row names that one', async () => {
      const now = 1_000_000;
      const [resA, resB] = await Promise.all([
        acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS }),
        acquireEngineLease({ owner: OWNER_B, now, staleMs: STALE_MS }),
      ]);
      expect(Number(resA) + Number(resB)).toBe(1);
      const winner = resA ? OWNER_A : OWNER_B;
      const state = await getEngineState();
      expect(state.leaseOwner).toBe(winner);
      expect(state.leaseAt).toBe(now);
    });

    it('9. acquireEngineLease on a row with paused: true, killed: true, lastEvaluatedBarT and flattenRequestedAt set (and a stale heartbeat) leaves all of those and heartbeatAt unchanged', async () => {
      const now = 1_000_000;
      const staleHeartbeat = now - STALE_MS - 10_000;
      await writeStateRow({
        paused: true,
        killed: true,
        lastEvaluatedBarT: 500_000,
        flattenRequestedAt: 600_000,
        heartbeatAt: staleHeartbeat,
      });

      const ok = await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      expect(ok).toBe(true);

      const state = await getEngineState();
      expect(state.leaseOwner).toBe(OWNER_A);
      expect(state.leaseAt).toBe(now);
      expect(state.paused).toBe(true);
      expect(state.killed).toBe(true);
      expect(state.lastEvaluatedBarT).toBe(500_000);
      expect(state.flattenRequestedAt).toBe(600_000);
      expect(state.heartbeatAt).toBe(staleHeartbeat);
    });

    it('10. renewEngineLease by the owner: true, and heartbeatAt, leaseAt, engineVersion are set. By another owner: false and the state is unchanged. On an empty collection: false and no row exists afterwards (TraderState.countDocuments() is 0)', async () => {
      const now1 = 1_000_000;
      const emptyRes = await renewEngineLease({ owner: OWNER_A, now: now1, engineVersion: 1 });
      expect(emptyRes).toBe(false);
      expect(await TraderState.countDocuments()).toBe(0);

      await acquireEngineLease({ owner: OWNER_A, now: now1, staleMs: STALE_MS });
      const now2 = 1_010_000;
      const renewOk = await renewEngineLease({ owner: OWNER_A, now: now2, engineVersion: 1 });
      expect(renewOk).toBe(true);
      const stateAfterRenew = await getEngineState();
      expect(stateAfterRenew.heartbeatAt).toBe(now2);
      expect(stateAfterRenew.leaseAt).toBe(now2);
      expect(stateAfterRenew.engineVersion).toBe(1);

      const now3 = 1_020_000;
      const renewOther = await renewEngineLease({ owner: OWNER_B, now: now3, engineVersion: 1 });
      expect(renewOther).toBe(false);
      const stateAfterOther = await getEngineState();
      expect(stateAfterOther).toEqual(stateAfterRenew);
    });

    it('11. patchEngineState({ leaseOwner: engine-bbbbbbbb } as never) and { leaseAt: 1 } as never each reject with a RangeError, and the stored lease is unchanged. patchEngineState({ paused: true }) keeps leaseOwner and leaseAt', async () => {
      const now = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });

      await expect(patchEngineState({ leaseOwner: OWNER_B } as never)).rejects.toThrow(RangeError);
      await expect(patchEngineState({ leaseAt: 1 } as never)).rejects.toThrow(RangeError);

      let state = await getEngineState();
      expect(state.leaseOwner).toBe(OWNER_A);
      expect(state.leaseAt).toBe(now);

      await patchEngineState({ paused: true });
      state = await getEngineState();
      expect(state.paused).toBe(true);
      expect(state.leaseOwner).toBe(OWNER_A);
      expect(state.leaseAt).toBe(now);
    });

    it('12. Bad input rejects before any write (row count stays 0): owner \'\', \'short\', \'has space in it\', \'a$b-cccccccc\', an object { $ne: null }, now NaN, staleMs 0, staleMs NaN, engineVersion NaN', async () => {
      expect(ENGINE_LEASE_OWNER_REGEX.test(OWNER_A)).toBe(true);
      expect(ENGINE_LEASE_OWNER_REGEX.test('short')).toBe(false);

      const badOwnersRange = ['', 'short', 'has space in it', 'a$b-cccccccc'];
      for (const bad of badOwnersRange) {
        await expect(acquireEngineLease({ owner: bad, now: 1000, staleMs: STALE_MS })).rejects.toThrow(RangeError);
        await expect(renewEngineLease({ owner: bad, now: 1000, engineVersion: 1 })).rejects.toThrow(RangeError);
      }

      await expect(acquireEngineLease({ owner: { $ne: null } as never, now: 1000, staleMs: STALE_MS })).rejects.toThrow(TypeError);
      await expect(renewEngineLease({ owner: { $ne: null } as never, now: 1000, engineVersion: 1 })).rejects.toThrow(TypeError);

      await expect(acquireEngineLease({ owner: OWNER_A, now: Number.NaN, staleMs: STALE_MS })).rejects.toThrow(RangeError);
      await expect(renewEngineLease({ owner: OWNER_A, now: Number.NaN, engineVersion: 1 })).rejects.toThrow(RangeError);

      await expect(acquireEngineLease({ owner: OWNER_A, now: 1000, staleMs: 0 })).rejects.toThrow(RangeError);
      await expect(acquireEngineLease({ owner: OWNER_A, now: 1000, staleMs: Number.NaN })).rejects.toThrow(RangeError);
      await expect(acquireEngineLease({ owner: OWNER_A, now: 1000, staleMs: -100 })).rejects.toThrow(RangeError);

      await expect(renewEngineLease({ owner: OWNER_A, now: 1000, engineVersion: Number.NaN })).rejects.toThrow(RangeError);

      expect(await TraderState.countDocuments()).toBe(0);
    });

    it('13. patchEngineState({ heartbeatAt: 1 } as never) and ({ engineVersion: 2 } as never) reject with a RangeError and the stored row is unchanged', async () => {
      await patchEngineState({ paused: true, changedBy: 'ops', changedAt: 5 });
      const before = await getEngineState();

      await expect(patchEngineState({ heartbeatAt: 1 } as never)).rejects.toThrow(RangeError);
      await expect(patchEngineState({ engineVersion: 2 } as never)).rejects.toThrow(RangeError);

      const after = await getEngineState();
      expect(after).toEqual(before);
    });

    it('14. releaseEngineLease by the owner: true, and the state reads leaseOwner: null, leaseAt: null, heartbeatAt: null, with engineVersion, paused, killed and lastEvaluatedBarT unchanged', async () => {
      const now = 1_000_000;
      await writeStateRow({
        paused: true,
        killed: true,
        lastEvaluatedBarT: 500_000,
        engineVersion: 1,
      });
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      await renewEngineLease({ owner: OWNER_A, now: now + 1000, engineVersion: 1 });

      const ok = await releaseEngineLease({ owner: OWNER_A, heartbeatAt: now + 1000 });
      expect(ok).toBe(true);

      const state = await getEngineState();
      expect(state.leaseOwner).toBeNull();
      expect(state.leaseAt).toBeNull();
      expect(state.heartbeatAt).toBeNull();
      expect(state.engineVersion).toBe(1);
      expect(state.paused).toBe(true);
      expect(state.killed).toBe(true);
      expect(state.lastEvaluatedBarT).toBe(500_000);
    });

    it('15. releaseEngineLease by another owner: false, state unchanged. On an empty collection: false, no row created. Bad owner (\'\', \'short\', an object): rejects before any write', async () => {
      // Empty collection
      const emptyOk = await releaseEngineLease({ owner: OWNER_A, heartbeatAt: null });
      expect(emptyOk).toBe(false);
      expect(await TraderState.countDocuments()).toBe(0);

      // Held by OWNER_A, OWNER_B calls release
      const now = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      const before = await getEngineState();

      const otherOk = await releaseEngineLease({ owner: OWNER_B, heartbeatAt: null });
      expect(otherOk).toBe(false);
      const after = await getEngineState();
      expect(after).toEqual(before);

      // Bad owners
      await expect(releaseEngineLease({ owner: '', heartbeatAt: null })).rejects.toThrow(RangeError);
      await expect(releaseEngineLease({ owner: 'short', heartbeatAt: null })).rejects.toThrow(RangeError);
      await expect(releaseEngineLease({ owner: { $ne: null } as never, heartbeatAt: null })).rejects.toThrow(TypeError);
    });

    it('16. After A releases, B acquires at once (true) although As lease and heartbeat were written one second ago', async () => {
      const now = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now: now - 1000, staleMs: STALE_MS });
      await renewEngineLease({ owner: OWNER_A, now: now - 1000, engineVersion: 1 });

      const released = await releaseEngineLease({ owner: OWNER_A, heartbeatAt: now - 1000 });
      expect(released).toBe(true);

      const bAcquired = await acquireEngineLease({ owner: OWNER_B, now, staleMs: STALE_MS });
      expect(bAcquired).toBe(true);
      const state = await getEngineState();
      expect(state.leaseOwner).toBe(OWNER_B);
      expect(state.leaseAt).toBe(now);
    });

    it('17. leaseAt boundary (surviving mutant): with a stale heartbeat and another owner whose leaseAt is exactly now - staleMs, acquire gives false. One millisecond older: true', async () => {
      const now = 1_000_000;
      await writeStateRow({
        leaseOwner: OWNER_A,
        leaseAt: now - STALE_MS,
        heartbeatAt: now - STALE_MS - 10_000,
      });

      let ok = await acquireEngineLease({ owner: OWNER_B, now, staleMs: STALE_MS });
      expect(ok).toBe(false);

      await writeStateRow({
        leaseOwner: OWNER_A,
        leaseAt: now - STALE_MS - 1,
        heartbeatAt: now - STALE_MS - 10_000,
      });

      ok = await acquireEngineLease({ owner: OWNER_B, now, staleMs: STALE_MS });
      expect(ok).toBe(true);
    });

    it('18. Non-duplicate error is rethrown by acquireEngineLease (surviving mutant)', async () => {
      const spy = vi.spyOn(TraderState, 'findOneAndUpdate').mockImplementationOnce(() => {
        throw new Error('network down');
      });
      try {
        await expect(acquireEngineLease({ owner: OWNER_A, now: 1000, staleMs: STALE_MS })).rejects.toThrow('network down');
      } finally {
        spy.mockRestore();
      }
    });

    it('1. The owner releases with the stored heartbeat: true, the three fields are null', async () => {
      const now = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      await renewEngineLease({ owner: OWNER_A, now: now + 500, engineVersion: 1 });

      const ok = await releaseEngineLease({ owner: OWNER_A, heartbeatAt: now + 500 });
      expect(ok).toBe(true);

      const state = await getEngineState();
      expect(state.leaseOwner).toBeNull();
      expect(state.leaseAt).toBeNull();
      expect(state.heartbeatAt).toBeNull();
    });

    it('2. The owner releases with ANOTHER heartbeat value than the stored one (the stored one is newer, and also one where it is older): false, and the stored leaseOwner, leaseAt and heartbeatAt are unchanged', async () => {
      const now = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      await renewEngineLease({ owner: OWNER_A, now: 5000, engineVersion: 1 });
      const before = await getEngineState();

      // Stored heartbeat is newer (5000) than call's heartbeatAt (4000)
      const olderOk = await releaseEngineLease({ owner: OWNER_A, heartbeatAt: 4000 });
      expect(olderOk).toBe(false);
      expect(await getEngineState()).toEqual(before);

      // Stored heartbeat is older (5000) than call's heartbeatAt (6000)
      const newerOk = await releaseEngineLease({ owner: OWNER_A, heartbeatAt: 6000 });
      expect(newerOk).toBe(false);
      expect(await getEngineState()).toEqual(before);
    });

    it('3. The owner releases with heartbeatAt: null while the row has no heartbeat (acquired, never renewed): true. The same call while the row carries a heartbeat: false', async () => {
      const now = 1_000_000;
      // Acquired, never renewed: row has no heartbeat (heartbeatAt: null)
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      const okAcquiredOnly = await releaseEngineLease({ owner: OWNER_A, heartbeatAt: null });
      expect(okAcquiredOnly).toBe(true);
      const state1 = await getEngineState();
      expect(state1.leaseOwner).toBeNull();

      // Acquired and renewed: row carries a heartbeat
      await acquireEngineLease({ owner: OWNER_A, now: now + 1000, staleMs: STALE_MS });
      await renewEngineLease({ owner: OWNER_A, now: now + 2000, engineVersion: 1 });
      const before = await getEngineState();
      const okWithHeartbeat = await releaseEngineLease({ owner: OWNER_A, heartbeatAt: null });
      expect(okWithHeartbeat).toBe(false);
      expect(await getEngineState()).toEqual(before);
    });

    it('4. heartbeatAt of NaN, Infinity, a string, undefined: each rejects with a RangeError and nothing is written', async () => {
      const now = 1_000_000;
      await acquireEngineLease({ owner: OWNER_A, now, staleMs: STALE_MS });
      await renewEngineLease({ owner: OWNER_A, now: now + 1000, engineVersion: 1 });
      const before = await getEngineState();

      await expect(releaseEngineLease({ owner: OWNER_A, heartbeatAt: Number.NaN })).rejects.toThrow(RangeError);
      await expect(releaseEngineLease({ owner: OWNER_A, heartbeatAt: Number.POSITIVE_INFINITY })).rejects.toThrow(RangeError);
      await expect(releaseEngineLease({ owner: OWNER_A, heartbeatAt: '123' as never })).rejects.toThrow(RangeError);
      await expect(releaseEngineLease({ owner: OWNER_A, heartbeatAt: undefined as never })).rejects.toThrow(RangeError);

      expect(await getEngineState()).toEqual(before);
    });
  });

  describe('task 78: trail in position exit plan', () => {
    const basePosition: TraderPositionRecord = {
      positionId: 'pos-trail-test',
      book: 't80t',
      engineVersion: 8,
      ruleId: 't80t-trend-tail-trail-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 50000,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: 5000, stopPrice: 48000 },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.5,
      funding: 0,
      realisedPnl: null,
    };

    it("9. a position's exit plan carries a trail through insert, read and update, and a position without one reads as before", async () => {
      // Insert a position with exitPlan: { timeStopAt, stopPrice, trail: { unit: 1.5, best: 100 } }
      const posWithTrail: TraderPositionRecord = {
        ...basePosition,
        positionId: 'pos-trail-1',
        exitPlan: { timeStopAt: 5000, stopPrice: 48000, trail: { unit: 1.5, best: 100 } },
      };
      await insertPosition(posWithTrail);

      // getPosition gives exactly that exit plan
      const fetched1 = await getPosition('pos-trail-1');
      expect(fetched1?.exitPlan).toEqual({ timeStopAt: 5000, stopPrice: 48000, trail: { unit: 1.5, best: 100 } });

      // updateOpenPosition with trail: { unit: 1.5, best: 97 } and a new stopPrice
      const updated = await updateOpenPosition('pos-trail-1', {
        exitPlan: { timeStopAt: 5000, stopPrice: 48500, trail: { unit: 1.5, best: 97 } },
      });
      expect(updated).toBe(true);

      // Read back exactly
      const fetchedUpdated = await getPosition('pos-trail-1');
      expect(fetchedUpdated?.exitPlan).toEqual({ timeStopAt: 5000, stopPrice: 48500, trail: { unit: 1.5, best: 97 } });

      // A position inserted with exitPlan: { timeStopAt, stopPrice } reads back with exactly those two keys (Object.keys has length 2)
      const posWithoutTrail: TraderPositionRecord = {
        ...basePosition,
        positionId: 'pos-no-trail',
        symbol: 'ETHUSDT',
        exitPlan: { timeStopAt: 5000, stopPrice: 48000 },
      };
      await insertPosition(posWithoutTrail);

      const fetchedNoTrail = await getPosition('pos-no-trail');
      expect(fetchedNoTrail?.exitPlan).toEqual({ timeStopAt: 5000, stopPrice: 48000 });
      expect(Object.keys(fetchedNoTrail!.exitPlan)).toEqual(['timeStopAt', 'stopPrice']);
      expect(Object.keys(fetchedNoTrail!.exitPlan)).toHaveLength(2);
    });

    it('10. a bad trail is refused before anything is written', async () => {
      const pos: TraderPositionRecord = {
        ...basePosition,
        positionId: 'pos-trail-bad',
        exitPlan: { timeStopAt: 5000, stopPrice: 48000, trail: { unit: 1.5, best: 100 } },
      };
      await insertPosition(pos);

      const countBefore = await mongoose.connection.db!.collection('traderpositions').countDocuments({});

      const badTrails = [
        { unit: 0, best: 100 },
        { unit: 1.5, best: -1 },
        { unit: Number.NaN, best: 100 },
        { unit: 1.5, best: 100, extra: 1 },
        'bad-trail-string',
      ];

      for (let i = 0; i < badTrails.length; i++) {
        const bad = badTrails[i];
        // insertPosition rejects with RangeError
        const badInsertPos: TraderPositionRecord = {
          ...basePosition,
          positionId: `pos-bad-insert-${i}`,
          exitPlan: { timeStopAt: 5000, stopPrice: 48000, trail: bad as never },
        };
        await expect(insertPosition(badInsertPos)).rejects.toThrow(RangeError);

        // updateOpenPosition rejects with RangeError
        await expect(
          updateOpenPosition('pos-trail-bad', {
            exitPlan: { timeStopAt: 5000, stopPrice: 48000, trail: bad as never },
          })
        ).rejects.toThrow(RangeError);
      }

      // The collection is unchanged
      expect(await mongoose.connection.db!.collection('traderpositions').countDocuments({})).toBe(countBefore);
    });
  });

  describe('engine version 9: take-profit in position exit plan', () => {
    const basePosition: TraderPositionRecord = {
      positionId: 'pos-target-test',
      book: 't80t',
      engineVersion: 9,
      ruleId: 't80t-trend-tail-trail-perp-4h',
      symbol: 'ETHUSDT',
      side: 'short',
      qty: 1,
      entryPrice: 3000,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: 6000, stopPrice: 3050 },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.5,
      funding: 0,
      realisedPnl: null,
    };

    it('11. a position keeps its targetPrice through insert and read, and one without a target reads back with no targetPrice key', async () => {
      await insertPosition({
        ...basePosition,
        positionId: 'pos-target-1',
        exitPlan: { timeStopAt: 6000, stopPrice: 3050, targetPrice: 2950 },
      });
      expect((await getPosition('pos-target-1'))?.exitPlan).toEqual({ timeStopAt: 6000, stopPrice: 3050, targetPrice: 2950 });

      await insertPosition({ ...basePosition, positionId: 'pos-target-none', symbol: 'BTCUSDT' });
      const plain = await getPosition('pos-target-none');
      expect(plain?.exitPlan).toEqual({ timeStopAt: 6000, stopPrice: 3050 });
      expect(Object.keys(plain!.exitPlan)).toEqual(['timeStopAt', 'stopPrice']);
    });

    it('12. a bad targetPrice and an unknown extra key in the exit plan are refused', async () => {
      await expect(
        insertPosition({
          ...basePosition,
          positionId: 'pos-target-neg',
          exitPlan: { timeStopAt: 6000, stopPrice: 3050, targetPrice: -1 },
        })
      ).rejects.toThrow(RangeError);
      await expect(
        insertPosition({
          ...basePosition,
          positionId: 'pos-target-extra',
          exitPlan: { timeStopAt: 6000, stopPrice: 3050, targetPrice: 2950, extra: 1 } as never,
        })
      ).rejects.toThrow(TypeError);
      expect(await getPosition('pos-target-neg')).toBeNull();
      expect(await getPosition('pos-target-extra')).toBeNull();
    });
  });
});
