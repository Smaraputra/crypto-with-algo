// @vitest-environment node

import { describe, expect, it } from 'vitest';
import type { ExecDeps, ExecStore } from './execution';
import { PaperBroker } from './paper-broker';
import { DuplicateRecordError } from './store';
import type { MarginConfig } from './margin';
import type { BrokerEvent } from './paper-broker';
import type {
  TraderAuditRecord,
  TraderFillRecord,
  TraderOrderRecord,
  TraderPositionRecord,
} from './types';
import {
  fallbackWhy,
  settleBrokerEvents,
  type PendingEntry,
  type PendingExit,
  type SettleContext,
} from './engine-orders';

interface ExecStoreCall {
  method: string;
  args: unknown[];
}

function makeFakeStore(options?: {
  duplicateOnInsertPosition?: boolean;
  throwOnCloseOrderId?: string;
  closePositionResult?: boolean;
  fundingAmount?: number;
}) {
  const calls: ExecStoreCall[] = [];
  const positions: TraderPositionRecord[] = [];
  const orders: TraderOrderRecord[] = [];
  const fills: TraderFillRecord[] = [];
  const audits: TraderAuditRecord[] = [];

  const store: ExecStore = {
    async insertPosition(rec: TraderPositionRecord): Promise<void> {
      calls.push({ method: 'insertPosition', args: [rec] });
      if (options?.duplicateOnInsertPosition) {
        throw new DuplicateRecordError('traderpositions', `${rec.book}:${rec.symbol}`);
      }
      positions.push(rec);
    },
    async insertOrder(rec: TraderOrderRecord): Promise<void> {
      calls.push({ method: 'insertOrder', args: [rec] });
      orders.push(rec);
    },
    async insertFill(rec: TraderFillRecord): Promise<void> {
      calls.push({ method: 'insertFill', args: [rec] });
      fills.push(rec);
    },
    async closePosition(
      positionId: string,
      patch: {
        exitPrice: number;
        exitT: number;
        exitReason: string;
        fees: number;
        funding: number;
        realisedPnl: number;
      }
    ): Promise<boolean> {
      calls.push({ method: 'closePosition', args: [positionId, patch] });
      const pos = positions.find((p) => p.positionId === positionId);
      if (!pos || pos.status !== 'open') {
        return false;
      }
      if (options?.closePositionResult !== undefined) {
        return options.closePositionResult;
      }
      pos.status = 'closed';
      pos.exitPrice = patch.exitPrice;
      pos.exitT = patch.exitT;
      pos.exitReason = patch.exitReason;
      pos.fees = patch.fees;
      pos.funding = patch.funding;
      pos.realisedPnl = patch.realisedPnl;
      return true;
    },
    async sumFunding(positionId: string): Promise<number> {
      calls.push({ method: 'sumFunding', args: [positionId] });
      return options?.fundingAmount ?? 0;
    },
    async appendAudit(row: TraderAuditRecord): Promise<void> {
      calls.push({ method: 'appendAudit', args: [row] });
      audits.push(row);
    },
    async closeOrder(orderId, patch): Promise<boolean> {
      calls.push({ method: 'closeOrder', args: [orderId, patch] });
      if (options?.throwOnCloseOrderId === orderId) {
        throw new Error(`simulated closeOrder throw for ${orderId}`);
      }
      const order = orders.find((o) => o.orderId === orderId);
      if (!order || order.status !== 'resting') {
        return false;
      }
      Object.assign(order, patch);
      return true;
    },
  };

  return { store, calls, positions, orders, fills, audits };
}

function makeIdGen(prefix = 'id') {
  let counter = 0;
  return () => `${prefix}-${++counter}`;
}

const defaultBrokerConfig = {
  makerFee: 0.0002,
  takerFee: 0.0005,
  marketSlippageBps: 2,
  quoteStaleMs: 5000,
  ackLatencyMs: 100,
  maxFutureSkewMs: 100,
  maxArrivalGapMs: 3000,
};

const defaultMargin: MarginConfig = {
  leverage: 1,
  maintenanceMarginRate: 0.01,
  liquidationFeeRate: 0.0125,
};

describe('fallbackWhy helper', () => {
  it('returns formatted string for expired limit order', () => {
    expect(fallbackWhy({ kind: 'expired' }, 900000)).toBe(
      'market after the limit rested 15 min unfilled'
    );
  });

  it('returns formatted string for rejected limit order', () => {
    expect(fallbackWhy({ kind: 'rejected', reason: 'would_cross' }, 900000)).toBe(
      'market after the limit was rejected: would_cross'
    );
  });
});

describe('settleBrokerEvents', () => {
  it('1. An entry fill: the order row ends filled with the new positionId, one position row (entry price and qty of the fill, exitPlan.stopPrice null when stopPct is null), one fill row with liquidity: maker, one order_filled row, entriesFilled 1, the map is empty', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 3,
    };

    const restingOrder: TraderOrderRecord = {
      orderId: 'order-entry-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 100,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 1000,
      replacesOrderId: null,
      reason: 'r1 enter',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    };
    await fake.store.insertOrder(restingOrder);

    const pendingEntry: PendingEntry = {
      orderId: 'order-entry-1',
      book: 'p1a',
      symbol: 'BTCUSDT',
      intent: {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'limit',
        signalBarT: 1000,
        score: 1.5,
        timeStopAt: 10000,
        reason: 'r1 enter',
      },
      notional: 100,
      margin: defaultMargin,
      tickSize: 0.1,
      stopPct: null,
      sizeFraction: 0.1,
      placedAt: 1000,
      restMs: 60000,
      fallbackDeadline: 20000,
      cancelCause: null,
    };

    const pendingEntries = new Map<string, PendingEntry>([['order-entry-1', pendingEntry]]);
    const pendingExits = new Map<string, PendingExit>();

    const ctx: SettleContext = {
      now: 1250,
      caller: 'engine',
      deps,
      pendingEntries,
      pendingExits,
      openPosition: async () => null,
    };

    const fillEvent: BrokerEvent = {
      kind: 'fill',
      orderId: 'order-entry-1',
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 100,
      qty: 1,
      fee: 0.02,
      liquidity: 'maker',
      t: 1200,
      bid: 99.9,
      ask: 100.1,
    };

    const res = await settleBrokerEvents([fillEvent], ctx);

    expect(res.entriesFilled).toBe(1);
    expect(res.exitsFilled).toBe(0);
    expect(res.errors).toEqual([]);
    expect(res.unmatched).toEqual([]);
    expect(res.followUps).toEqual([]);
    expect(pendingEntries.size).toBe(0);

    expect(fake.orders[0].status).toBe('filled');
    expect(fake.orders[0].closedAt).toBe(1200);
    expect(fake.orders[0].closeReason).toBe('filled');
    expect(fake.orders[0].positionId).toBe('pos-1');

    expect(fake.positions).toHaveLength(1);
    expect(fake.positions[0].positionId).toBe('pos-1');
    expect(fake.positions[0].entryPrice).toBe(100);
    expect(fake.positions[0].qty).toBe(1);
    expect(fake.positions[0].exitPlan.stopPrice).toBeNull();

    expect(fake.fills).toHaveLength(1);
    expect(fake.fills[0].liquidity).toBe('maker');
    expect(fake.fills[0].price).toBe(100);
    expect(fake.fills[0].qty).toBe(1);

    const filledAudits = fake.audits.filter((a) => a.kind === 'order_filled');
    expect(filledAudits).toHaveLength(1);
  });

  it('2. An entry fill with stopPct: 0.02 on a long at 100 (tick 0.1) stores stopPrice 98, and on a short at 100 stores 102', async () => {
    // Part A: long at 100
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 3,
      };

      await fake.store.insertOrder({
        orderId: 'order-long',
        book: 'p1a',
        engineVersion: 3,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'limit',
        role: 'entry',
        limitPrice: 100,
        qty: 1,
        status: 'resting',
        positionId: null,
        signalBarT: 1000,
        replacesOrderId: null,
        reason: 'r1 enter',
        createdAt: 1000,
        expiresAt: 5000,
        closedAt: null,
        closeReason: null,
      });

      const pendingLong: PendingEntry = {
        orderId: 'order-long',
        book: 'p1a',
        symbol: 'BTCUSDT',
        intent: {
          kind: 'enter',
          ruleId: 'r1',
          symbol: 'BTCUSDT',
          side: 'long',
          orderType: 'limit',
          signalBarT: 1000,
          score: 1.5,
          timeStopAt: 10000,
          reason: 'r1 enter',
        },
        notional: 100,
        margin: defaultMargin,
        tickSize: 0.1,
        stopPct: 0.02,
        sizeFraction: 0.1,
        placedAt: 1000,
        restMs: 60000,
        fallbackDeadline: 20000,
        cancelCause: null,
      };

      const ctx: SettleContext = {
        now: 1250,
        caller: 'engine',
        deps,
        pendingEntries: new Map([['order-long', pendingLong]]),
        pendingExits: new Map(),
        openPosition: async () => null,
      };

      const fillLong: BrokerEvent = {
        kind: 'fill',
        orderId: 'order-long',
        symbol: 'BTCUSDT',
        side: 'buy',
        price: 100,
        qty: 1,
        fee: 0.02,
        liquidity: 'maker',
        t: 1200,
        bid: 99.9,
        ask: 100.1,
      };

      await settleBrokerEvents([fillLong], ctx);
      expect(fake.positions[0].exitPlan.stopPrice).toBe(98);
    }

    // Part B: short at 100
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 3,
      };

      await fake.store.insertOrder({
        orderId: 'order-short',
        book: 'p1a',
        engineVersion: 3,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'sell',
        type: 'limit',
        role: 'entry',
        limitPrice: 100,
        qty: 1,
        status: 'resting',
        positionId: null,
        signalBarT: 1000,
        replacesOrderId: null,
        reason: 'r1 enter',
        createdAt: 1000,
        expiresAt: 5000,
        closedAt: null,
        closeReason: null,
      });

      const pendingShort: PendingEntry = {
        orderId: 'order-short',
        book: 'p1a',
        symbol: 'BTCUSDT',
        intent: {
          kind: 'enter',
          ruleId: 'r1',
          symbol: 'BTCUSDT',
          side: 'short',
          orderType: 'limit',
          signalBarT: 1000,
          score: -1.5,
          timeStopAt: 10000,
          reason: 'r1 enter',
        },
        notional: 100,
        margin: defaultMargin,
        tickSize: 0.1,
        stopPct: 0.02,
        sizeFraction: 0.1,
        placedAt: 1000,
        restMs: 60000,
        fallbackDeadline: 20000,
        cancelCause: null,
      };

      const ctx: SettleContext = {
        now: 1250,
        caller: 'engine',
        deps,
        pendingEntries: new Map([['order-short', pendingShort]]),
        pendingExits: new Map(),
        openPosition: async () => null,
      };

      const fillShort: BrokerEvent = {
        kind: 'fill',
        orderId: 'order-short',
        symbol: 'BTCUSDT',
        side: 'sell',
        price: 100,
        qty: 1,
        fee: 0.02,
        liquidity: 'maker',
        t: 1200,
        bid: 99.9,
        ask: 100.1,
      };

      await settleBrokerEvents([fillShort], ctx);
      expect(fake.positions[0].exitPlan.stopPrice).toBe(102);
    }
  });

  it('3. An entry expired before the deadline: order expired, one order_expired row, one entry_fallback follow-up with replacesOrderId and why: market after the limit rested 15 min unfilled for restMs 900000, no position', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 3,
    };

    await fake.store.insertOrder({
      orderId: 'order-entry-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 100,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 1000,
      replacesOrderId: null,
      reason: 'r1 enter',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    });

    const pendingEntry: PendingEntry = {
      orderId: 'order-entry-1',
      book: 'p1a',
      symbol: 'BTCUSDT',
      intent: {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'limit',
        signalBarT: 1000,
        score: 1.5,
        timeStopAt: 10000,
        reason: 'r1 enter',
      },
      notional: 100,
      margin: defaultMargin,
      tickSize: 0.1,
      stopPct: null,
      sizeFraction: 0.1,
      placedAt: 1000,
      restMs: 900000,
      fallbackDeadline: 2000000,
      cancelCause: null,
    };

    const ctx: SettleContext = {
      now: 1000000,
      caller: 'engine',
      deps,
      pendingEntries: new Map([['order-entry-1', pendingEntry]]),
      pendingExits: new Map(),
      openPosition: async () => null,
    };

    const event: BrokerEvent = {
      kind: 'expired',
      orderId: 'order-entry-1',
      t: 1500,
    };

    const res = await settleBrokerEvents([event], ctx);

    expect(res.entriesFilled).toBe(0);
    expect(res.followUps).toEqual([
      {
        kind: 'entry_fallback',
        pending: pendingEntry,
        replacesOrderId: 'order-entry-1',
        why: 'market after the limit rested 15 min unfilled',
      },
    ]);
    expect(fake.orders[0].status).toBe('expired');
    expect(fake.orders[0].closedAt).toBe(1500);
    expect(fake.orders[0].closeReason).toBe('expired');
    expect(fake.positions).toHaveLength(0);

    const expiredAudits = fake.audits.filter((a) => a.kind === 'order_expired');
    expect(expiredAudits).toHaveLength(1);
    expect(expiredAudits[0].t).toBe(1000000);
    expect(expiredAudits[0].caller).toBe('engine');
    expect(expiredAudits[0].engineVersion).toBe(3);
    expect(expiredAudits[0].book).toBe('p1a');
    expect(expiredAudits[0].symbol).toBe('BTCUSDT');
    expect(expiredAudits[0].detail).toEqual({
      orderId: 'order-entry-1',
      symbol: 'BTCUSDT',
      role: 'entry',
      reason: 'expired',
    });
  });

  it('4. An entry rejected with arrival_gap before the deadline: order rejected with closeReason: arrival_gap, follow-up why market after the limit was rejected: arrival_gap', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 3,
    };

    await fake.store.insertOrder({
      orderId: 'order-entry-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 100,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 1000,
      replacesOrderId: null,
      reason: 'r1 enter',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    });

    const pendingEntry: PendingEntry = {
      orderId: 'order-entry-1',
      book: 'p1a',
      symbol: 'BTCUSDT',
      intent: {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'limit',
        signalBarT: 1000,
        score: 1.5,
        timeStopAt: 10000,
        reason: 'r1 enter',
      },
      notional: 100,
      margin: defaultMargin,
      tickSize: 0.1,
      stopPct: null,
      sizeFraction: 0.1,
      placedAt: 1000,
      restMs: 30000,
      fallbackDeadline: 2000000,
      cancelCause: null,
    };

    const ctx: SettleContext = {
      now: 1000000,
      caller: 'engine',
      deps,
      pendingEntries: new Map([['order-entry-1', pendingEntry]]),
      pendingExits: new Map(),
      openPosition: async () => null,
    };

    const event: BrokerEvent = {
      kind: 'rejected',
      orderId: 'order-entry-1',
      t: 1500,
      reason: 'arrival_gap',
    };

    const res = await settleBrokerEvents([event], ctx);

    expect(fake.orders[0].status).toBe('rejected');
    expect(fake.orders[0].closedAt).toBe(1500);
    expect(fake.orders[0].closeReason).toBe('arrival_gap');

    const rejectedAudits = fake.audits.filter((a) => a.kind === 'order_rejected');
    expect(rejectedAudits).toHaveLength(1);
    expect(rejectedAudits[0].detail).toEqual({
      orderId: 'order-entry-1',
      symbol: 'BTCUSDT',
      role: 'entry',
      reason: 'arrival_gap',
    });

    expect(res.followUps).toEqual([
      {
        kind: 'entry_fallback',
        pending: pendingEntry,
        replacesOrderId: 'order-entry-1',
        why: 'market after the limit was rejected: arrival_gap',
      },
    ]);
  });

  it('5. An entry expired at or after fallbackDeadline (now equal to it): entry_lost with cause: fallback deadline passed, no follow-up', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 3,
    };

    await fake.store.insertOrder({
      orderId: 'order-entry-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 100,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 1000,
      replacesOrderId: null,
      reason: 'r1 enter',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    });

    const pendingEntry: PendingEntry = {
      orderId: 'order-entry-1',
      book: 'p1a',
      symbol: 'BTCUSDT',
      intent: {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'limit',
        signalBarT: 1000,
        score: 1.5,
        timeStopAt: 10000,
        reason: 'r1 enter',
      },
      notional: 100,
      margin: defaultMargin,
      tickSize: 0.1,
      stopPct: null,
      sizeFraction: 0.1,
      placedAt: 1000,
      restMs: 9000,
      fallbackDeadline: 10000,
      cancelCause: null,
    };

    const ctx: SettleContext = {
      now: 10000,
      caller: 'engine',
      deps,
      pendingEntries: new Map([['order-entry-1', pendingEntry]]),
      pendingExits: new Map(),
      openPosition: async () => null,
    };

    const event: BrokerEvent = {
      kind: 'expired',
      orderId: 'order-entry-1',
      t: 10000,
    };

    const res = await settleBrokerEvents([event], ctx);

    expect(res.followUps).toEqual([]);
    expect(fake.orders[0].status).toBe('expired');

    const lostAudits = fake.audits.filter((a) => a.kind === 'entry_lost');
    expect(lostAudits).toHaveLength(1);
    expect(lostAudits[0].detail).toEqual({
      orderId: 'order-entry-1',
      symbol: 'BTCUSDT',
      signalBarT: 1000,
      cause: 'fallback deadline passed',
    });
  });

  it('6. An entry cancelled with cancelCause: kill: order cancelled with closeReason: cancelled: kill, one entry_lost row with cause: kill, no follow-up. An entry expired with cancelCause: pause also ends in entry_lost with cause: pause and no follow-up', async () => {
    // Part A: entry cancelled with cancelCause: 'kill'
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 3,
      };

      await fake.store.insertOrder({
        orderId: 'order-entry-1',
        book: 'p1a',
        engineVersion: 3,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'limit',
        role: 'entry',
        limitPrice: 100,
        qty: 1,
        status: 'resting',
        positionId: null,
        signalBarT: 1000,
        replacesOrderId: null,
        reason: 'r1 enter',
        createdAt: 1000,
        expiresAt: 5000,
        closedAt: null,
        closeReason: null,
      });

      const pendingEntry: PendingEntry = {
        orderId: 'order-entry-1',
        book: 'p1a',
        symbol: 'BTCUSDT',
        intent: {
          kind: 'enter',
          ruleId: 'r1',
          symbol: 'BTCUSDT',
          side: 'long',
          orderType: 'limit',
          signalBarT: 1000,
          score: 1.5,
          timeStopAt: 10000,
          reason: 'r1 enter',
        },
        notional: 100,
        margin: defaultMargin,
        tickSize: 0.1,
        stopPct: null,
        sizeFraction: 0.1,
        placedAt: 1000,
        restMs: 60000,
        fallbackDeadline: 20000,
        cancelCause: 'kill',
      };

      const ctx: SettleContext = {
        now: 1500,
        caller: 'engine',
        deps,
        pendingEntries: new Map([['order-entry-1', pendingEntry]]),
        pendingExits: new Map(),
        openPosition: async () => null,
      };

      const event: BrokerEvent = {
        kind: 'cancelled',
        orderId: 'order-entry-1',
        t: 1500,
      };

      const res = await settleBrokerEvents([event], ctx);
      expect(fake.orders[0].status).toBe('cancelled');
      expect(fake.orders[0].closedAt).toBe(1500);
      expect(fake.orders[0].closeReason).toBe('cancelled: kill');
      expect(res.followUps).toEqual([]);

      const lostAudits = fake.audits.filter((a) => a.kind === 'entry_lost');
      expect(lostAudits).toHaveLength(1);
      expect(lostAudits[0].detail).toEqual({
        orderId: 'order-entry-1',
        symbol: 'BTCUSDT',
        signalBarT: 1000,
        cause: 'kill',
      });
    }

    // Part B: entry expired with cancelCause: 'pause'
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 3,
      };

      await fake.store.insertOrder({
        orderId: 'order-entry-2',
        book: 'p1a',
        engineVersion: 3,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'limit',
        role: 'entry',
        limitPrice: 100,
        qty: 1,
        status: 'resting',
        positionId: null,
        signalBarT: 1000,
        replacesOrderId: null,
        reason: 'r1 enter',
        createdAt: 1000,
        expiresAt: 5000,
        closedAt: null,
        closeReason: null,
      });

      const pendingEntry: PendingEntry = {
        orderId: 'order-entry-2',
        book: 'p1a',
        symbol: 'BTCUSDT',
        intent: {
          kind: 'enter',
          ruleId: 'r1',
          symbol: 'BTCUSDT',
          side: 'long',
          orderType: 'limit',
          signalBarT: 1000,
          score: 1.5,
          timeStopAt: 10000,
          reason: 'r1 enter',
        },
        notional: 100,
        margin: defaultMargin,
        tickSize: 0.1,
        stopPct: null,
        sizeFraction: 0.1,
        placedAt: 1000,
        restMs: 60000,
        fallbackDeadline: 20000,
        cancelCause: 'pause',
      };

      const ctx: SettleContext = {
        now: 1500,
        caller: 'engine',
        deps,
        pendingEntries: new Map([['order-entry-2', pendingEntry]]),
        pendingExits: new Map(),
        openPosition: async () => null,
      };

      const event: BrokerEvent = {
        kind: 'expired',
        orderId: 'order-entry-2',
        t: 1500,
      };

      const res = await settleBrokerEvents([event], ctx);
      expect(fake.orders[0].status).toBe('expired');
      expect(fake.orders[0].closeReason).toBe('expired');
      expect(res.followUps).toEqual([]);

      const lostAudits = fake.audits.filter((a) => a.kind === 'entry_lost');
      expect(lostAudits).toHaveLength(1);
      expect(lostAudits[0].detail).toEqual({
        orderId: 'order-entry-2',
        symbol: 'BTCUSDT',
        signalBarT: 1000,
        cause: 'pause',
      });
    }
  });

  it('7. An exit fill on an open long (entry 100, qty 1, fees 0.05): the position ends closed with exitReason the pending exit\'s reason, the order row filled, one fill row maker, one position_closed row, exitsFilled 1', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 3,
    };

    const position: TraderPositionRecord = {
      positionId: 'pos-1',
      book: 'p1a',
      engineVersion: 3,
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
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    };
    await fake.store.insertPosition(position);

    await fake.store.insertOrder({
      orderId: 'order-exit-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'limit',
      role: 'exit',
      limitPrice: 110,
      qty: 1,
      status: 'resting',
      positionId: 'pos-1',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'take-profit target',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    });

    const pendingExit: PendingExit = {
      orderId: 'order-exit-1',
      book: 'p1a',
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      ruleId: 'r1',
      reason: 'take-profit target',
      trigger: 'info',
      placedAt: 1000,
      restMs: 30000,
      cancelCause: null,
    };

    const ctx: SettleContext = {
      now: 1550,
      caller: 'engine',
      deps,
      pendingEntries: new Map(),
      pendingExits: new Map([['order-exit-1', pendingExit]]),
      openPosition: async (posId) => fake.positions.find((p) => p.positionId === posId && p.status === 'open') ?? null,
    };

    const fillEvent: BrokerEvent = {
      kind: 'fill',
      orderId: 'order-exit-1',
      symbol: 'BTCUSDT',
      side: 'sell',
      price: 110,
      qty: 1,
      fee: 0.02,
      liquidity: 'maker',
      t: 1500,
      bid: 109.9,
      ask: 110.1,
    };

    const res = await settleBrokerEvents([fillEvent], ctx);

    expect(res.exitsFilled).toBe(1);
    expect(res.entriesFilled).toBe(0);
    expect(res.errors).toEqual([]);
    expect(res.unmatched).toEqual([]);
    expect(res.followUps).toEqual([]);

    expect(fake.positions[0].status).toBe('closed');
    expect(fake.positions[0].exitReason).toBe('take-profit target');
    expect(fake.positions[0].exitPrice).toBe(110);
    expect(fake.positions[0].exitT).toBe(1500);

    expect(fake.orders[0].status).toBe('filled');
    expect(fake.orders[0].closedAt).toBe(1500);
    expect(fake.orders[0].closeReason).toBe('filled');

    expect(fake.fills).toHaveLength(1);
    expect(fake.fills[0].liquidity).toBe('maker');
    expect(fake.fills[0].price).toBe(110);
    expect(fake.fills[0].qty).toBe(1);

    const closedAudits = fake.audits.filter((a) => a.kind === 'position_closed');
    expect(closedAudits).toHaveLength(1);
    expect(closedAudits[0].detail.reason).toBe('take-profit target');
  });

  it('8. An exit fill whose position is no longer open (openPosition returns null): order filled with closeReason: filled: position no longer open, one exit_conflict row, no fill row, exitsFilled 0', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 3,
    };

    await fake.store.insertOrder({
      orderId: 'order-exit-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'limit',
      role: 'exit',
      limitPrice: 110,
      qty: 1,
      status: 'resting',
      positionId: 'pos-gone',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'take-profit target',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    });

    const pendingExit: PendingExit = {
      orderId: 'order-exit-1',
      book: 'p1a',
      positionId: 'pos-gone',
      symbol: 'BTCUSDT',
      ruleId: 'r1',
      reason: 'take-profit target',
      trigger: 'info',
      placedAt: 1000,
      restMs: 30000,
      cancelCause: null,
    };

    const ctx: SettleContext = {
      now: 1550,
      caller: 'engine',
      deps,
      pendingEntries: new Map(),
      pendingExits: new Map([['order-exit-1', pendingExit]]),
      openPosition: async () => null,
    };

    const fillEvent: BrokerEvent = {
      kind: 'fill',
      orderId: 'order-exit-1',
      symbol: 'BTCUSDT',
      side: 'sell',
      price: 110,
      qty: 1,
      fee: 0.02,
      liquidity: 'maker',
      t: 1500,
      bid: 109.9,
      ask: 110.1,
    };

    const res = await settleBrokerEvents([fillEvent], ctx);

    expect(res.exitsFilled).toBe(0);
    expect(res.followUps).toEqual([]);
    expect(fake.orders[0].status).toBe('filled');
    expect(fake.orders[0].closedAt).toBe(1500);
    expect(fake.orders[0].closeReason).toBe('filled: position no longer open');

    expect(fake.fills).toHaveLength(0);

    const conflictAudits = fake.audits.filter((a) => a.kind === 'exit_conflict');
    expect(conflictAudits).toHaveLength(1);
    expect(conflictAudits[0].t).toBe(1550);
    expect(conflictAudits[0].caller).toBe('engine');
    expect(conflictAudits[0].engineVersion).toBe(3);
    expect(conflictAudits[0].book).toBe('p1a');
    expect(conflictAudits[0].symbol).toBe('BTCUSDT');
    expect(conflictAudits[0].detail).toEqual({
      orderId: 'order-exit-1',
      positionId: 'pos-gone',
      symbol: 'BTCUSDT',
      detail: 'position is no longer open',
    });
  });

  it('9. An exit expired with no cancel asked: order expired, order_expired row with role: exit, one exit_fallback follow-up with replacesOrderId and the why', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 3,
    };

    await fake.store.insertOrder({
      orderId: 'order-exit-1',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'limit',
      role: 'exit',
      limitPrice: 110,
      qty: 1,
      status: 'resting',
      positionId: 'pos-1',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'take-profit target',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    });

    const pendingExit: PendingExit = {
      orderId: 'order-exit-1',
      book: 'p1a',
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      ruleId: 'r1',
      reason: 'take-profit target',
      trigger: 'info',
      placedAt: 1000,
      restMs: 900000,
      cancelCause: null,
    };

    const ctx: SettleContext = {
      now: 1000000,
      caller: 'engine',
      deps,
      pendingEntries: new Map(),
      pendingExits: new Map([['order-exit-1', pendingExit]]),
      openPosition: async () => null,
    };

    const event: BrokerEvent = {
      kind: 'expired',
      orderId: 'order-exit-1',
      t: 1500,
    };

    const res = await settleBrokerEvents([event], ctx);

    expect(fake.orders[0].status).toBe('expired');
    expect(fake.orders[0].closedAt).toBe(1500);
    expect(fake.orders[0].closeReason).toBe('expired');

    const expiredAudits = fake.audits.filter((a) => a.kind === 'order_expired');
    expect(expiredAudits).toHaveLength(1);
    expect(expiredAudits[0].detail).toEqual({
      orderId: 'order-exit-1',
      symbol: 'BTCUSDT',
      role: 'exit',
      positionId: 'pos-1',
      reason: 'expired',
    });

    expect(res.followUps).toEqual([
      {
        kind: 'exit_fallback',
        pending: pendingExit,
        replacesOrderId: 'order-exit-1',
        why: 'market after the limit rested 15 min unfilled',
      },
    ]);
  });

  it('10. An exit cancelled with cancelCause: stop gives one exit_after_cancel follow-up with cause: stop and no exit_cancelled row. The same with expired and cancelCause: flatten gives exit_after_cancel with cause: flatten and no exit_fallback', async () => {
    // Part A: cancelled with cancelCause: 'stop'
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 3,
      };

      await fake.store.insertOrder({
        orderId: 'order-exit-1',
        book: 'p1a',
        engineVersion: 3,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'sell',
        type: 'limit',
        role: 'exit',
        limitPrice: 110,
        qty: 1,
        status: 'resting',
        positionId: 'pos-1',
        signalBarT: null,
        replacesOrderId: null,
        reason: 'take-profit target',
        createdAt: 1000,
        expiresAt: 5000,
        closedAt: null,
        closeReason: null,
      });

      const pendingExit: PendingExit = {
        orderId: 'order-exit-1',
        book: 'p1a',
        positionId: 'pos-1',
        symbol: 'BTCUSDT',
        ruleId: 'r1',
        reason: 'take-profit target',
        trigger: 'info',
        placedAt: 1000,
        restMs: 30000,
        cancelCause: 'stop',
      };

      const ctx: SettleContext = {
        now: 1550,
        caller: 'engine',
        deps,
        pendingEntries: new Map(),
        pendingExits: new Map([['order-exit-1', pendingExit]]),
        openPosition: async () => null,
      };

      const event: BrokerEvent = {
        kind: 'cancelled',
        orderId: 'order-exit-1',
        t: 1500,
      };

      const res = await settleBrokerEvents([event], ctx);

      expect(fake.orders[0].status).toBe('cancelled');
      expect(fake.orders[0].closeReason).toBe('cancelled: stop');
      expect(res.followUps).toEqual([
        {
          kind: 'exit_after_cancel',
          pending: pendingExit,
          cause: 'stop',
        },
      ]);
      expect(fake.audits.filter((a) => a.kind === 'exit_cancelled')).toHaveLength(0);
    }

    // Part B: expired with cancelCause: 'flatten'
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 3,
      };

      await fake.store.insertOrder({
        orderId: 'order-exit-2',
        book: 'p1a',
        engineVersion: 3,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'sell',
        type: 'limit',
        role: 'exit',
        limitPrice: 110,
        qty: 1,
        status: 'resting',
        positionId: 'pos-2',
        signalBarT: null,
        replacesOrderId: null,
        reason: 'take-profit target',
        createdAt: 1000,
        expiresAt: 5000,
        closedAt: null,
        closeReason: null,
      });

      const pendingExit: PendingExit = {
        orderId: 'order-exit-2',
        book: 'p1a',
        positionId: 'pos-2',
        symbol: 'BTCUSDT',
        ruleId: 'r1',
        reason: 'take-profit target',
        trigger: 'info',
        placedAt: 1000,
        restMs: 30000,
        cancelCause: 'flatten',
      };

      const ctx: SettleContext = {
        now: 1550,
        caller: 'engine',
        deps,
        pendingEntries: new Map(),
        pendingExits: new Map([['order-exit-2', pendingExit]]),
        openPosition: async () => null,
      };

      const event: BrokerEvent = {
        kind: 'expired',
        orderId: 'order-exit-2',
        t: 1500,
      };

      const res = await settleBrokerEvents([event], ctx);

      expect(fake.orders[0].status).toBe('expired');
      expect(fake.orders[0].closeReason).toBe('expired');
      expect(res.followUps).toEqual([
        {
          kind: 'exit_after_cancel',
          pending: pendingExit,
          cause: 'flatten',
        },
      ]);
      expect(res.followUps.filter((f) => f.kind === 'exit_fallback')).toHaveLength(0);
    }
  });

  it('11. An exit cancelled with cancelCause: kill and trigger: info: exit_cancelled and exit_lost rows, no follow-up. With trigger: time: only exit_cancelled', async () => {
    // Part A: trigger 'info'
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 3,
      };

      await fake.store.insertOrder({
        orderId: 'order-exit-1',
        book: 'p1a',
        engineVersion: 3,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'sell',
        type: 'limit',
        role: 'exit',
        limitPrice: 110,
        qty: 1,
        status: 'resting',
        positionId: 'pos-1',
        signalBarT: null,
        replacesOrderId: null,
        reason: 'trend exit',
        createdAt: 1000,
        expiresAt: 5000,
        closedAt: null,
        closeReason: null,
      });

      const pendingExit: PendingExit = {
        orderId: 'order-exit-1',
        book: 'p1a',
        positionId: 'pos-1',
        symbol: 'BTCUSDT',
        ruleId: 'r1',
        reason: 'trend exit',
        trigger: 'info',
        placedAt: 1000,
        restMs: 30000,
        cancelCause: 'kill',
      };

      const ctx: SettleContext = {
        now: 1550,
        caller: 'engine',
        deps,
        pendingEntries: new Map(),
        pendingExits: new Map([['order-exit-1', pendingExit]]),
        openPosition: async () => null,
      };

      const event: BrokerEvent = {
        kind: 'cancelled',
        orderId: 'order-exit-1',
        t: 1500,
      };

      const res = await settleBrokerEvents([event], ctx);

      expect(res.followUps).toEqual([]);
      expect(fake.orders[0].status).toBe('cancelled');
      expect(fake.orders[0].closeReason).toBe('cancelled: kill');

      const cancelledAudits = fake.audits.filter((a) => a.kind === 'exit_cancelled');
      expect(cancelledAudits).toHaveLength(1);
      expect(cancelledAudits[0].detail).toEqual({
        orderId: 'order-exit-1',
        positionId: 'pos-1',
        cause: 'kill',
        trigger: 'info',
      });

      const lostAudits = fake.audits.filter((a) => a.kind === 'exit_lost');
      expect(lostAudits).toHaveLength(1);
      expect(lostAudits[0].detail).toEqual({
        orderId: 'order-exit-1',
        positionId: 'pos-1',
        reason: 'trend exit',
        cause: 'kill',
      });
    }

    // Part B: trigger 'time'
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 3,
      };

      await fake.store.insertOrder({
        orderId: 'order-exit-2',
        book: 'p1a',
        engineVersion: 3,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'sell',
        type: 'limit',
        role: 'exit',
        limitPrice: 110,
        qty: 1,
        status: 'resting',
        positionId: 'pos-2',
        signalBarT: null,
        replacesOrderId: null,
        reason: 'time stop exit',
        createdAt: 1000,
        expiresAt: 5000,
        closedAt: null,
        closeReason: null,
      });

      const pendingExit: PendingExit = {
        orderId: 'order-exit-2',
        book: 'p1a',
        positionId: 'pos-2',
        symbol: 'BTCUSDT',
        ruleId: 'r1',
        reason: 'time stop exit',
        trigger: 'time',
        placedAt: 1000,
        restMs: 30000,
        cancelCause: 'kill',
      };

      const ctx: SettleContext = {
        now: 1550,
        caller: 'engine',
        deps,
        pendingEntries: new Map(),
        pendingExits: new Map([['order-exit-2', pendingExit]]),
        openPosition: async () => null,
      };

      const event: BrokerEvent = {
        kind: 'cancelled',
        orderId: 'order-exit-2',
        t: 1500,
      };

      const res = await settleBrokerEvents([event], ctx);

      expect(res.followUps).toEqual([]);
      expect(fake.orders[0].status).toBe('cancelled');
      expect(fake.orders[0].closeReason).toBe('cancelled: kill');

      const cancelledAudits = fake.audits.filter((a) => a.kind === 'exit_cancelled');
      expect(cancelledAudits).toHaveLength(1);
      expect(cancelledAudits[0].detail).toEqual({
        orderId: 'order-exit-2',
        positionId: 'pos-2',
        cause: 'kill',
        trigger: 'time',
      });

      const lostAudits = fake.audits.filter((a) => a.kind === 'exit_lost');
      expect(lostAudits).toHaveLength(0);
    }
  });

  it('12. Mixed batch in one call, in order: an unknown order\'s fill, an accepted event, an entry fill, and an exit expiry whose closeOrder throws (make the fake store throw for that order id). The unknown fill and the accepted event are in unmatched in input order, the entry fill is written, the throw is in errors with its order id, and both maps are empty afterwards', async () => {
    const fake = makeFakeStore({ throwOnCloseOrderId: 'order-exit-throw' });
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 3,
    };

    // Seed resting order for entry fill
    await fake.store.insertOrder({
      orderId: 'order-entry-fill',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 100,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 1000,
      replacesOrderId: null,
      reason: 'r1 enter',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    });

    // Seed resting order for exit expiry
    await fake.store.insertOrder({
      orderId: 'order-exit-throw',
      book: 'p1a',
      engineVersion: 3,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'limit',
      role: 'exit',
      limitPrice: 110,
      qty: 1,
      status: 'resting',
      positionId: 'pos-1',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'exit reason',
      createdAt: 1000,
      expiresAt: 5000,
      closedAt: null,
      closeReason: null,
    });

    const pendingEntry: PendingEntry = {
      orderId: 'order-entry-fill',
      book: 'p1a',
      symbol: 'BTCUSDT',
      intent: {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'limit',
        signalBarT: 1000,
        score: 1.5,
        timeStopAt: 10000,
        reason: 'r1 enter',
      },
      notional: 100,
      margin: defaultMargin,
      tickSize: 0.1,
      stopPct: null,
      sizeFraction: 0.1,
      placedAt: 1000,
      restMs: 60000,
      fallbackDeadline: 20000,
      cancelCause: null,
    };

    const pendingExit: PendingExit = {
      orderId: 'order-exit-throw',
      book: 'p1a',
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      ruleId: 'r1',
      reason: 'exit reason',
      trigger: 'info',
      placedAt: 1000,
      restMs: 30000,
      cancelCause: null,
    };

    const pendingEntries = new Map<string, PendingEntry>([['order-entry-fill', pendingEntry]]);
    const pendingExits = new Map<string, PendingExit>([['order-exit-throw', pendingExit]]);

    const ctx: SettleContext = {
      now: 1550,
      caller: 'engine',
      deps,
      pendingEntries,
      pendingExits,
      openPosition: async () => null,
    };

    const unknownFill: BrokerEvent = {
      kind: 'fill',
      orderId: 'order-unknown',
      symbol: 'ETHUSDT',
      side: 'buy',
      price: 2000,
      qty: 1,
      fee: 0.4,
      liquidity: 'maker',
      t: 1100,
      bid: 1999,
      ask: 2001,
    };

    const acceptedEvent: BrokerEvent = {
      kind: 'accepted',
      orderId: 'order-accepted',
      t: 1150,
    };

    const entryFillEvent: BrokerEvent = {
      kind: 'fill',
      orderId: 'order-entry-fill',
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 100,
      qty: 1,
      fee: 0.02,
      liquidity: 'maker',
      t: 1200,
      bid: 99.9,
      ask: 100.1,
    };

    const exitExpiryEvent: BrokerEvent = {
      kind: 'expired',
      orderId: 'order-exit-throw',
      t: 1300,
    };

    const events: BrokerEvent[] = [
      unknownFill,
      acceptedEvent,
      entryFillEvent,
      exitExpiryEvent,
    ];

    const res = await settleBrokerEvents(events, ctx);

    // The unknown fill and the accepted event are in unmatched in input order
    expect(res.unmatched).toEqual([unknownFill, acceptedEvent]);

    // The entry fill is written
    expect(res.entriesFilled).toBe(1);
    const filledOrder = fake.orders.find((o) => o.orderId === 'order-entry-fill');
    expect(filledOrder?.status).toBe('filled');
    expect(fake.positions).toHaveLength(1);
    expect(fake.fills).toHaveLength(1);

    // The throw is in errors with its order id
    expect(res.errors).toHaveLength(1);
    expect(res.errors[0].orderId).toBe('order-exit-throw');
    expect(res.errors[0].error).toContain('simulated closeOrder throw for order-exit-throw');

    // Both maps are empty afterwards
    expect(pendingEntries.size).toBe(0);
    expect(pendingExits.size).toBe(0);
  });
});

describe('settleBrokerEvents, cases the numbered tests leave open', () => {
  const restingRow = (orderId: string, role: 'entry' | 'exit', positionId: string | null): TraderOrderRecord => ({
    orderId,
    book: 'p1a',
    engineVersion: 3,
    ruleId: 'r1',
    symbol: 'BTCUSDT',
    side: role === 'entry' ? 'buy' : 'sell',
    type: 'limit',
    role,
    limitPrice: 100,
    qty: 1,
    status: 'resting',
    positionId,
    signalBarT: role === 'entry' ? 1000 : null,
    replacesOrderId: null,
    reason: 'r1',
    createdAt: 1000,
    expiresAt: 5000,
    closedAt: null,
    closeReason: null,
  });
  const entry = (orderId: string): PendingEntry => ({
    orderId,
    book: 'p1a',
    symbol: 'BTCUSDT',
    intent: { kind: 'enter', ruleId: 'r1', symbol: 'BTCUSDT', side: 'long', orderType: 'market', signalBarT: 1000, score: 1, timeStopAt: 10000, reason: 'r1' },
    notional: 100,
    margin: defaultMargin,
    tickSize: 0.1,
    stopPct: null,
    sizeFraction: 0.1,
    placedAt: 1000,
    restMs: 900000,
    fallbackDeadline: 1_000_000,
    cancelCause: null,
  });
  const exit = (orderId: string, cancelCause: PendingExit['cancelCause'], trigger: 'time' | 'info' = 'time'): PendingExit => ({
    orderId,
    book: 'p1a',
    positionId: 'pos-x',
    symbol: 'BTCUSDT',
    ruleId: 'r1',
    reason: 'time stop reached',
    trigger,
    placedAt: 1000,
    restMs: 900000,
    cancelCause,
  });
  const openLong: TraderPositionRecord = {
    positionId: 'pos-x',
    book: 'p1a',
    engineVersion: 3,
    ruleId: 'r1',
    symbol: 'BTCUSDT',
    side: 'long',
    qty: 1,
    entryPrice: 100,
    entryT: 500,
    leverage: 1,
    liquidationPrice: null,
    exitPlan: { timeStopAt: 900, stopPrice: null },
    status: 'open',
    exitPrice: null,
    exitT: null,
    exitReason: null,
    fees: 0.05,
    funding: 0,
    realisedPnl: null,
  };
  const fill = (orderId: string, side: 'buy' | 'sell'): BrokerEvent => ({
    kind: 'fill', orderId, symbol: 'BTCUSDT', side, price: 100, qty: 1, fee: 0.02, liquidity: 'maker', t: 1200, bid: 99.9, ask: 100.1,
  });
  const ctxOf = (fake: ReturnType<typeof makeFakeStore>, entries: PendingEntry[], exits: PendingExit[], open: TraderPositionRecord | null): SettleContext => ({
    now: 1250,
    caller: 'engine',
    deps: { store: fake.store, broker: new PaperBroker(defaultBrokerConfig), newId: makeIdGen('pos'), engineVersion: 3 },
    pendingEntries: new Map(entries.map((e) => [e.orderId, e])),
    pendingExits: new Map(exits.map((x) => [x.orderId, x])),
    openPosition: async () => open,
  });

  it('13. A fill that ends in a conflict is not counted: an entry whose position already exists, an exit whose position the store no longer closes', async () => {
    const fakeA = makeFakeStore({ duplicateOnInsertPosition: true });
    await fakeA.store.insertOrder(restingRow('e1', 'entry', null));
    const a = await settleBrokerEvents([fill('e1', 'buy')], ctxOf(fakeA, [entry('e1')], [], null));
    expect(a.entriesFilled).toBe(0);
    expect(fakeA.audits.map((r) => r.kind)).toEqual(['entry_conflict']);

    const fakeB = makeFakeStore({ closePositionResult: false });
    await fakeB.store.insertPosition({ ...openLong });
    await fakeB.store.insertOrder(restingRow('x1', 'exit', 'pos-x'));
    const b = await settleBrokerEvents([fill('x1', 'sell')], ctxOf(fakeB, [], [exit('x1', null)], { ...openLong }));
    expect(b.exitsFilled).toBe(0);
    expect(fakeB.audits.map((r) => r.kind)).toEqual(['exit_conflict']);
  });

  it('14. An exit that expires or is rejected while a cancel is pending: stop hands over to the market stop, liquidation and kill do not fall back', async () => {
    const expired = (orderId: string): BrokerEvent => ({ kind: 'expired', orderId, t: 1200 });
    const rejected = (orderId: string): BrokerEvent => ({ kind: 'rejected', orderId, t: 1200, reason: 'arrival_gap' });

    const fake = makeFakeStore();
    for (const id of ['s1', 'l1', 'l2', 'k1']) await fake.store.insertOrder(restingRow(id, 'exit', 'pos-x'));
    const res = await settleBrokerEvents(
      [expired('s1'), rejected('l1'), expired('l2'), expired('k1')],
      ctxOf(fake, [], [exit('s1', 'stop'), exit('l1', 'liquidation', 'info'), exit('l2', 'liquidation'), exit('k1', 'kill')], null)
    );
    expect(res.followUps).toHaveLength(1);
    expect(res.followUps[0]).toMatchObject({ kind: 'exit_after_cancel', cause: 'stop', pending: { orderId: 's1' } });
    expect(fake.audits.filter((r) => r.kind === 'exit_cancelled').map((r) => [r.detail.orderId, r.detail.cause])).toEqual([
      ['l1', 'liquidation'],
      ['l2', 'liquidation'],
      ['k1', 'kill'],
    ]);
    expect(fake.audits.filter((r) => r.kind === 'exit_lost').map((r) => r.detail.orderId)).toEqual(['l1']);
  });

  it('15. An accepted event is never settled, also for an order the engine tracks: it stays pending', async () => {
    const fake = makeFakeStore();
    await fake.store.insertOrder(restingRow('e1', 'entry', null));
    const ctx = ctxOf(fake, [entry('e1')], [exit('x1', null)], null);
    const accepted: BrokerEvent[] = [
      { kind: 'accepted', orderId: 'e1', t: 1100 },
      { kind: 'accepted', orderId: 'x1', t: 1100 },
    ];
    const res = await settleBrokerEvents(accepted, ctx);
    expect(res.unmatched).toEqual(accepted);
    expect(ctx.pendingEntries.has('e1')).toBe(true);
    expect(ctx.pendingExits.has('x1')).toBe(true);
    expect(fake.calls.filter((c) => c.method !== 'insertOrder')).toEqual([]);
  });
});
