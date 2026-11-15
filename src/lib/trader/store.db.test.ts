// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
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
} from './store';
import * as store from './store';
import { TraderState } from '@/lib/models/trader-state';
import { TraderAudit } from '@/lib/models/trader-audit';
import {
  DEFAULT_ENGINE_STATE,
  type OrderStatus,
  type TraderAuditRecord,
  type TraderBook,
  type TraderFillRecord,
  type TraderOrderRecord,
  type TraderPositionRecord,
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
      patchEngineState({ heartbeatAt: 7 }),
      patchEngineState({ engineVersion: 1 }),
    ]);
    expect(results).toHaveLength(3);
    const state = await getEngineState();
    expect(state).toMatchObject({ paused: true, heartbeatAt: 7, engineVersion: 1 });
    expect(await TraderState.countDocuments()).toBe(1);
  });

  it('a state patch cannot rename the row, add a field or carry a wrong type', async () => {
    await patchEngineState({ killed: true, changedBy: 'ops', changedAt: 5 });
    await expect(patchEngineState({ key: 'other' } as never)).rejects.toThrow(RangeError);
    await expect(patchEngineState({ $set: { killed: false } } as never)).rejects.toThrow(RangeError);
    await expect(patchEngineState({ killed: 'false' } as never)).rejects.toThrow(TypeError);
    await expect(patchEngineState({ heartbeatAt: Number.POSITIVE_INFINITY })).rejects.toThrow(RangeError);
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
});
