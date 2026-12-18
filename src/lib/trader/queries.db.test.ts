// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { TraderState } from '@/lib/models/trader-state';
import {
  appendAudit,
  closePosition,
  ensureTraderIndexes,
  insertFill,
  insertOrder,
  insertPosition,
} from './store';
import {
  DEFAULT_ENGINE_STATE,
  type TraderAuditRecord,
  type TraderFillRecord,
  type TraderOrderRecord,
  type TraderPositionRecord,
} from './types';
import { explainOrder, getPerformance, getStatus } from './queries';
import * as queries from './queries';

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

describe('trader queries integration', () => {
  it('getStatus on an empty database returns default state, null heartbeat age, zero counts, and writes no documents', async () => {
    const status = await getStatus(5000);
    expect(status.state).toEqual(DEFAULT_ENGINE_STATE);
    expect(status.heartbeatAgeMs).toBeNull();
    expect(status.books).toEqual([
      { book: 'p1a', openPositions: 0, restingOrders: 0 },
      { book: 'control', openPositions: 0, restingOrders: 0 },
      { book: 'manual', openPositions: 0, restingOrders: 0 },
      { book: 't80', openPositions: 0, restingOrders: 0 },
      { book: 't80d', openPositions: 0, restingOrders: 0 },
      { book: 'pc90', openPositions: 0, restingOrders: 0 },
      { book: 'pc90d', openPositions: 0, restingOrders: 0 },
      { book: 'mt90', openPositions: 0, restingOrders: 0 },
      { book: 'mt90d', openPositions: 0, restingOrders: 0 },
      { book: 'stf', openPositions: 0, restingOrders: 0 },
      { book: 'stfd', openPositions: 0, restingOrders: 0 },
      { book: 't80t', openPositions: 0, restingOrders: 0 },
      { book: 't80e', openPositions: 0, restingOrders: 0 },
      { book: 't80x', openPositions: 0, restingOrders: 0 },
      { book: 'pc90p', openPositions: 0, restingOrders: 0 },
      { book: 't80ep', openPositions: 0, restingOrders: 0 },
    ]);

    const collections = ['traderorders', 'traderfills', 'traderpositions', 'traderaudit', 'traderstate'];
    for (const collName of collections) {
      const count = await mongoose.connection.db?.collection(collName).countDocuments();
      expect(count).toBe(0);
    }
  });

  it('getStatus after patchEngineState, one open position in p1a and two resting orders in control', async () => {
    await TraderState.updateOne({ key: 'engine' }, { $set: { heartbeatAt: 1000 } }, { upsert: true });

    const openPos: TraderPositionRecord = {
      positionId: 'pos-p1a-1',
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
      fees: 0,
      funding: 0,
      realisedPnl: null,
    };
    await insertPosition(openPos);

    const restingOrd1: TraderOrderRecord = {
      orderId: 'ord-ctrl-1',
      book: 'control',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 49000,
      qty: 0.5,
      status: 'resting',
      positionId: null,
      signalBarT: null,
      replacesOrderId: null,
      reason: 'test',
      createdAt: 1000,
      expiresAt: null,
      closedAt: null,
      closeReason: null,
    };
    const restingOrd2: TraderOrderRecord = {
      ...restingOrd1,
      orderId: 'ord-ctrl-2',
      symbol: 'ETHUSDT',
    };
    await insertOrder(restingOrd1);
    await insertOrder(restingOrd2);

    const nowMs = 3500;
    const status = await getStatus(nowMs);
    expect(status.heartbeatAgeMs).toBe(nowMs - 1000);
    expect(status.books).toEqual([
      { book: 'p1a', openPositions: 1, restingOrders: 0 },
      { book: 'control', openPositions: 0, restingOrders: 2 },
      { book: 'manual', openPositions: 0, restingOrders: 0 },
      { book: 't80', openPositions: 0, restingOrders: 0 },
      { book: 't80d', openPositions: 0, restingOrders: 0 },
      { book: 'pc90', openPositions: 0, restingOrders: 0 },
      { book: 'pc90d', openPositions: 0, restingOrders: 0 },
      { book: 'mt90', openPositions: 0, restingOrders: 0 },
      { book: 'mt90d', openPositions: 0, restingOrders: 0 },
      { book: 'stf', openPositions: 0, restingOrders: 0 },
      { book: 'stfd', openPositions: 0, restingOrders: 0 },
      { book: 't80t', openPositions: 0, restingOrders: 0 },
      { book: 't80e', openPositions: 0, restingOrders: 0 },
      { book: 't80x', openPositions: 0, restingOrders: 0 },
      { book: 'pc90p', openPositions: 0, restingOrders: 0 },
      { book: 't80ep', openPositions: 0, restingOrders: 0 },
    ]);
  });

  it('explainOrder of unknown id is null; for entry order with fills, position and audit rows, returns all populated', async () => {
    const unknown = await explainOrder('ord-nonexistent');
    expect(unknown).toBeNull();

    const order: TraderOrderRecord = {
      orderId: 'ord-entry-1',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 50000,
      qty: 1,
      status: 'filled',
      positionId: 'pos-entry-1',
      signalBarT: 900,
      replacesOrderId: null,
      reason: 'entry signal',
      createdAt: 1000,
      expiresAt: null,
      closedAt: 1200,
      closeReason: 'filled',
    };
    await insertOrder(order);

    const fill1: TraderFillRecord = {
      fillId: 'fill-1',
      orderId: 'ord-entry-1',
      book: 'p1a',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 50000,
      qty: 0.5,
      fee: 0.05,
      liquidity: 'maker',
      t: 1100,
      bid: 49990,
      ask: 50000,
    };
    const fill2: TraderFillRecord = {
      ...fill1,
      fillId: 'fill-2',
      t: 1200,
    };
    // Insert fill2 then fill1 to ensure listFills returns newest first and explainOrder re-sorts oldest first
    await insertFill(fill1);
    await insertFill(fill2);

    const pos: TraderPositionRecord = {
      positionId: 'pos-entry-1',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 50000,
      entryT: 1100,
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
    await insertPosition(pos);

    const audit1: TraderAuditRecord = {
      t: 1000,
      kind: 'order_placed',
      caller: 'engine',
      engineVersion: 1,
      book: 'p1a',
      symbol: 'BTCUSDT',
      detail: { orderId: 'ord-entry-1' },
    };
    const audit2: TraderAuditRecord = {
      t: 1200,
      kind: 'order_filled',
      caller: 'engine',
      engineVersion: 1,
      book: 'p1a',
      symbol: 'BTCUSDT',
      detail: { orderId: 'ord-entry-1' },
    };
    const auditOther: TraderAuditRecord = {
      t: 1150,
      kind: 'order_placed',
      caller: 'engine',
      engineVersion: 1,
      book: 'p1a',
      symbol: 'BTCUSDT',
      detail: { orderId: 'ord-other' },
    };
    await appendAudit(audit1);
    await appendAudit(auditOther);
    await appendAudit(audit2);

    const explanation = await explainOrder('ord-entry-1');
    expect(explanation).not.toBeNull();
    expect(explanation?.order).toEqual(order);
    expect(explanation?.fills).toEqual([fill1, fill2]);
    expect(explanation?.position).toEqual(pos);
    expect(explanation?.audit).toEqual([audit1, audit2]);
  });

  it('getStatus(NaN) rejects with a RangeError', async () => {
    await expect(getStatus(Number.NaN)).rejects.toThrow(RangeError);
  });

  it('explainOrder({ $ne: null }) rejects with a TypeError', async () => {
    await expect(explainOrder({ $ne: null } as unknown as string)).rejects.toThrow(TypeError);
  });

  it('getPerformance rejects with RangeError if book is invalid object filter', async () => {
    await expect(
      getPerformance({ book: { $ne: null } as unknown as 'p1a', fromMs: 0, toMs: 10 })
    ).rejects.toThrow(RangeError);
  });

  it('getPerformance aggregates closed positions, orders by status, fills by liquidity', async () => {
    const fromMs = 1000;
    const toMs = 5000;

    // 3 closed positions in window for p1a
    const basePos: TraderPositionRecord = {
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
      fees: 0,
      funding: 0,
      realisedPnl: null,
    };

    // pos1: hold 1000ms, realisedPnl 5, fees 0.1, funding 0.05
    const pos1: TraderPositionRecord = { ...basePos, positionId: 'pos-1', entryT: 1000, symbol: 'BTCUSDT' };
    await insertPosition(pos1);
    await closePosition('pos-1', {
      exitPrice: 50010,
      exitT: 2000,
      exitReason: 'tp',
      fees: 0.1,
      funding: 0.05,
      realisedPnl: 5,
    });

    // pos2: hold 2000ms, realisedPnl -2, fees 0.2, funding -0.01
    const pos2: TraderPositionRecord = { ...basePos, positionId: 'pos-2', entryT: 1500, symbol: 'ETHUSDT' };
    await insertPosition(pos2);
    await closePosition('pos-2', {
      exitPrice: 49990,
      exitT: 3500,
      exitReason: 'sl',
      fees: 0.2,
      funding: -0.01,
      realisedPnl: -2,
    });

    // pos3: hold 2000ms, realisedPnl 0, fees 0.15, funding 0.02
    const pos3: TraderPositionRecord = { ...basePos, positionId: 'pos-3', entryT: 2000, symbol: 'SOLUSDT' };
    await insertPosition(pos3);
    await closePosition('pos-3', {
      exitPrice: 50000,
      exitT: 4000,
      exitReason: 'time_stop',
      fees: 0.15,
      funding: 0.02,
      realisedPnl: 0,
    });

    // Closed outside window (exitT: 6000)
    const posOutside: TraderPositionRecord = { ...basePos, positionId: 'pos-outside', entryT: 2000, symbol: 'DOGEUSDT' };
    await insertPosition(posOutside);
    await closePosition('pos-outside', {
      exitPrice: 50000,
      exitT: 6000,
      exitReason: 'tp',
      fees: 0.1,
      funding: 0,
      realisedPnl: 10,
    });

    // Open position in window
    const posOpen: TraderPositionRecord = { ...basePos, positionId: 'pos-open', entryT: 2500, symbol: 'AVAXUSDT' };
    await insertPosition(posOpen);

    // Closed position in another book
    const posCtrl: TraderPositionRecord = { ...basePos, positionId: 'pos-ctrl', book: 'control', entryT: 1500, symbol: 'BTCUSDT' };
    await insertPosition(posCtrl);
    await closePosition('pos-ctrl', {
      exitPrice: 50000,
      exitT: 3000,
      exitReason: 'tp',
      fees: 0.5,
      funding: 0,
      realisedPnl: 20,
    });

    // Entry orders in window by status
    const statuses = ['filled', 'expired', 'cancelled', 'rejected', 'resting'] as const;
    for (let i = 0; i < statuses.length; i++) {
      const ord: TraderOrderRecord = {
        orderId: `ord-entry-${statuses[i]}`,
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'limit',
        role: 'entry',
        limitPrice: 50000,
        qty: 1,
        status: statuses[i],
        positionId: null,
        signalBarT: null,
        replacesOrderId: null,
        reason: 'test',
        createdAt: 2000 + i * 100,
        expiresAt: null,
        closedAt: statuses[i] === 'resting' ? null : 2050 + i * 100,
        closeReason: statuses[i] === 'resting' ? null : 'test',
      };
      await insertOrder(ord);
    }

    // Exit order in window (must not count towards entryOrders)
    const exitOrd: TraderOrderRecord = {
      orderId: 'ord-exit-1',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'market',
      role: 'exit',
      limitPrice: null,
      qty: 1,
      status: 'filled',
      positionId: 'pos-1',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'tp',
      createdAt: 2900,
      expiresAt: null,
      closedAt: 2900,
      closeReason: 'filled',
    };
    await insertOrder(exitOrd);

    // Fills in window: 1 maker, 2 taker
    const fillBase: TraderFillRecord = {
      fillId: 'f-1',
      orderId: 'ord-entry-filled',
      book: 'p1a',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 50000,
      qty: 0.5,
      fee: 0.05,
      liquidity: 'maker',
      t: 2050,
      bid: 49990,
      ask: 50000,
    };
    await insertFill(fillBase);
    await insertFill({ ...fillBase, fillId: 'f-2', liquidity: 'taker', t: 2150 });
    await insertFill({ ...fillBase, fillId: 'f-3', liquidity: 'taker', t: 2250 });

    const perf = await getPerformance({ book: 'p1a', fromMs, toMs });

    expect(perf.book).toBe('p1a');
    expect(perf.fromMs).toBe(fromMs);
    expect(perf.toMs).toBe(toMs);
    expect(perf.closedTrades).toBe(3);
    expect(perf.wins).toBe(1);
    expect(perf.hitRate).toBeCloseTo(1 / 3, 5);
    expect(perf.netPnl).toBe(3);
    expect(perf.fees).toBeCloseTo(0.45, 5);
    expect(perf.funding).toBeCloseTo(0.06, 5);
    // Hold times: (2000-1000) + (3500-1500) + (4000-2000) = 1000 + 2000 + 2000 = 5000. Mean: 5000/3.
    expect(perf.avgHoldMs).toBeCloseTo(5000 / 3, 5);
    expect(perf.entryOrders).toEqual({
      filled: 1,
      expired: 1,
      cancelled: 1,
      rejected: 1,
      resting: 1,
    });
    expect(perf.fills).toEqual({
      maker: 1,
      taker: 2,
    });
    expect(perf.truncated).toBe(false);
  });

  it('getPerformance with no rows returns zeros and nulls', async () => {
    const perf = await getPerformance({ book: 'control', fromMs: 1000, toMs: 5000 });
    expect(perf.closedTrades).toBe(0);
    expect(perf.wins).toBe(0);
    expect(perf.hitRate).toBeNull();
    expect(perf.avgHoldMs).toBeNull();
    expect(perf.netPnl).toBe(0);
    expect(perf.fees).toBe(0);
    expect(perf.funding).toBe(0);
    expect(perf.entryOrders).toEqual({
      filled: 0,
      expired: 0,
      cancelled: 0,
      rejected: 0,
      resting: 0,
    });
    expect(perf.fills).toEqual({
      maker: 0,
      taker: 0,
    });
    expect(perf.truncated).toBe(false);
  });

  it('getPerformance throws RangeError for toMs <= fromMs and for NaN bounds', async () => {
    await expect(getPerformance({ book: 'p1a', fromMs: 2000, toMs: 1000 })).rejects.toThrow(RangeError);
    await expect(getPerformance({ book: 'p1a', fromMs: 1000, toMs: 1000 })).rejects.toThrow(RangeError);
    await expect(getPerformance({ book: 'p1a', fromMs: Number.NaN, toMs: 2000 })).rejects.toThrow(RangeError);
    await expect(getPerformance({ book: 'p1a', fromMs: 1000, toMs: Number.NaN })).rejects.toThrow(RangeError);
  });

  it('exported names contain no mutation functions', () => {
    const exportedNames = Object.keys(queries);
    const bannedPrefixes = ['insert', 'update', 'close', 'patch', 'append', 'delete'];
    for (const name of exportedNames) {
      for (const prefix of bannedPrefixes) {
        expect(name.startsWith(prefix)).toBe(false);
      }
    }
  });
});
