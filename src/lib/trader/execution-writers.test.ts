// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type {
  BrokerFill,
  ExecDeps,
  ExecStore,
} from './execution';
import {
  executeEntry,
  executeExit,
  stopPriceOf,
  targetPriceOf,
  writeEntryFill,
  writeExitFill,
} from './execution';
import type { EnterIntent } from './intents';
import type { MarginConfig } from './margin';
import { realisedPnlOnClose } from './margin';
import { PaperBroker } from './paper-broker';
import type { RiskCaps, RiskOrder, RiskPosition, RiskState } from './risk';
import { DuplicateRecordError } from './store';
import type {
  TraderAuditRecord,
  TraderFillRecord,
  TraderOrderRecord,
  TraderPositionRecord,
} from './types';

interface ExecStoreCall {
  method: string;
  args: unknown[];
}

function makeFakeStore(options?: {
  duplicateOnInsertPosition?: boolean;
  throwOtherOnInsertPosition?: boolean;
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
      if (options?.throwOtherOnInsertPosition) {
        throw new Error('database connection timeout');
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
      if (options?.closePositionResult !== undefined) {
        return options.closePositionResult;
      }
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

const defaultFilter: ParsedVenueFilter = {
  symbol: 'BTCUSDT',
  status: 'TRADING',
  stepSize: 0.001,
  minQty: 0.001,
  minNotional: 5,
  tickSize: 0.1,
};

const baseRiskState: RiskState = {
  equity: 1000,
  equityAtDayStart: 1000,
  dayLowEquity: 1000,
  openNotional: 0,
  pendingEntryNotional: 0,
  openPositions: 0,
  pendingEntries: 0,
  paused: false,
  killed: false,
  busySymbols: [],
};

const defaultCaps: RiskCaps = {
  maxGrossExposure: 1,
  maxOrderNotional: 200,
  maxOpenPositions: 10,
  dailyLossStop: 0.05,
};

describe('execution shared fill writers and stopPriceOf', () => {
  it('1. stopPriceOf: long 100 with 0.02 and tick 0.1 gives 98, short gives 102, long 0.5 with 0.03 and tick 0.0001 gives 0.485, null stop gives null. It throws a RangeError for a stop of 0, a stop of 1, a price of 0 and a tick of NaN', () => {
    // Long 100 with 0.02: 100 * (1 - 0.02) = 100 * 0.98 = 98. Nearest tick 0.1 is 98.
    expect(stopPriceOf('long', 100, 0.02, 0.1)).toBe(98);

    // Short 100 with 0.02: 100 * (1 + 0.02) = 100 * 1.02 = 102. Nearest tick 0.1 is 102.
    expect(stopPriceOf('short', 100, 0.02, 0.1)).toBe(102);

    // Long 0.5 with 0.03: 0.5 * (1 - 0.03) = 0.5 * 0.97 = 0.485. Nearest tick 0.0001 is 0.485.
    expect(stopPriceOf('long', 0.5, 0.03, 0.0001)).toBe(0.485);

    // Null stop gives null
    expect(stopPriceOf('long', 100, null, 0.1)).toBeNull();

    // RangeError validations
    expect(() => stopPriceOf('long', 100, 0, 0.1)).toThrow(RangeError);
    expect(() => stopPriceOf('long', 100, 1, 0.1)).toThrow(RangeError);
    expect(() => stopPriceOf('long', 0, 0.02, 0.1)).toThrow(RangeError);
    expect(() => stopPriceOf('long', 100, 0.02, Number.NaN)).toThrow(RangeError);
  });

  it('2. writeEntryFill with order kind close on a seeded resting limit row (status: resting, type: limit, limitPrice 99.9): the writes happen in the order insertPosition, closeOrder, insertFill, appendAudit (assert the store\'s call list), the order row ends status: filled, closedAt the fill\'s t, closeReason: filled, positionId the new position\'s id, and its createdAt, limitPrice and type unchanged. No insertOrder call', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 1,
    };

    const seededOrder: TraderOrderRecord = {
      orderId: 'limit-ord-2',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 99.9,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 900,
      replacesOrderId: null,
      reason: 'limit entry',
      createdAt: 500,
      expiresAt: null,
      closedAt: null,
      closeReason: null,
    };
    fake.orders.push(seededOrder);

    // Hand-built fill event
    // Arithmetic: 99.9 * 1 * 0.0002 maker fee = 0.01998
    const fill: BrokerFill = {
      kind: 'fill',
      orderId: 'limit-ord-2',
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 99.9,
      qty: 1,
      fee: 0.01998,
      liquidity: 'maker',
      t: 1000,
      bid: 99.9,
      ask: 100.0,
    };

    const intent: EnterIntent = {
      kind: 'enter',
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'long',
      orderType: 'market',
      signalBarT: 900,
      score: 80,
      timeStopAt: 5000,
      reason: 'limit entry',
    };

    const result = await writeEntryFill(
      {
        book: 'p1a',
        intent,
        orderId: 'limit-ord-2',
        fill,
        margin: defaultMargin,
        placedAt: 500,
        now: 1000,
        caller: 'engine',
        stopPct: null,
        tickSize: 0.1,
        order: { kind: 'close' },
      },
      deps
    );

    expect(result.status).toBe('filled');
    if (result.status !== 'filled') return;

    // Writes happen in order insertPosition, closeOrder, insertFill, appendAudit
    expect(fake.calls.map((c) => c.method)).toEqual([
      'insertPosition',
      'closeOrder',
      'insertFill',
      'appendAudit',
    ]);

    // No insertOrder call
    expect(fake.calls.some((c) => c.method === 'insertOrder')).toBe(false);

    // Seeded order row ends status: 'filled', closedAt: fill.t, closeReason: 'filled', positionId: new positionId
    expect(seededOrder.status).toBe('filled');
    expect(seededOrder.closedAt).toBe(1000);
    expect(seededOrder.closeReason).toBe('filled');
    expect(seededOrder.positionId).toBe(result.positionId);

    // createdAt, limitPrice and type unchanged
    expect(seededOrder.createdAt).toBe(500);
    expect(seededOrder.limitPrice).toBe(99.9);
    expect(seededOrder.type).toBe('limit');
  });

  it('3. writeEntryFill with kind close and stopPct 0.02 on a long maker fill at 99.9 (tick 0.1): the position has exitPlan { timeStopAt: <the intent\'s>, stopPrice: 97.9 } (99.9 times 0.98 is 97.902, nearest tick 97.9), the order_filled audit detail has liquidity: maker and stopPrice: 97.9, the fill row has liquidity: maker and the fill\'s fee', async () => {
    const fake = makeFakeStore();
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 1,
    };

    const seededOrder: TraderOrderRecord = {
      orderId: 'limit-ord-3',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 99.9,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 900,
      replacesOrderId: null,
      reason: 'limit entry',
      createdAt: 500,
      expiresAt: null,
      closedAt: null,
      closeReason: null,
    };
    fake.orders.push(seededOrder);

    // Hand-built fill event
    // Arithmetic: 99.9 * 1 * 0.0002 maker fee = 0.01998
    const fillFee = 0.01998;
    const fill: BrokerFill = {
      kind: 'fill',
      orderId: 'limit-ord-3',
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 99.9,
      qty: 1,
      fee: fillFee,
      liquidity: 'maker',
      t: 1000,
      bid: 99.9,
      ask: 100.0,
    };

    const intent: EnterIntent = {
      kind: 'enter',
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'long',
      orderType: 'market',
      signalBarT: 900,
      score: 80,
      timeStopAt: 5000,
      reason: 'limit entry',
    };

    // Arithmetic:
    // 99.9 * (1 - 0.02) = 99.9 * 0.98 = 97.902
    // Nearest tick (tickSize 0.1): roundPrice(97.902, 0.1) = 97.9
    const expectedStopPrice = 97.9;

    const result = await writeEntryFill(
      {
        book: 'p1a',
        intent,
        orderId: 'limit-ord-3',
        fill,
        margin: defaultMargin,
        placedAt: 500,
        now: 1000,
        caller: 'engine',
        stopPct: 0.02,
        tickSize: 0.1,
        order: { kind: 'close' },
      },
      deps
    );

    expect(result.status).toBe('filled');

    // Position exitPlan has timeStopAt from intent and stopPrice: 97.9
    const pos = fake.positions[0];
    expect(pos.exitPlan).toEqual({
      timeStopAt: 5000,
      stopPrice: expectedStopPrice,
    });

    // The order_filled audit detail has liquidity: 'maker' and stopPrice: 97.9
    const audit = fake.audits[0];
    expect(audit.kind).toBe('order_filled');
    expect(audit.detail.liquidity).toBe('maker');
    expect(audit.detail.stopPrice).toBe(expectedStopPrice);

    // The fill row has liquidity: 'maker' and the fill's fee
    const fillRec = fake.fills[0];
    expect(fillRec.liquidity).toBe('maker');
    expect(fillRec.fee).toBe(fillFee);
  });

  it('4. writeEntryFill with kind insert and replacesOrderId: limit-1: the inserted order row has replacesOrderId: limit-1, type: market, createdAt the placedAt argument, and the audit detail has replacesOrderId: limit-1. With replacesOrderId: null and stopPct: null the audit detail has exactly the keys orderId, positionId, role, side, qty, price, fee, notional, score, signalBarT (no liquidity, replacesOrderId or stopPrice key)', async () => {
    // Part A: with replacesOrderId: 'limit-1'
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 1,
      };

      const fill: BrokerFill = {
        kind: 'fill',
        orderId: 'ord-market-1',
        symbol: 'BTCUSDT',
        side: 'buy',
        price: 100.0,
        qty: 1,
        fee: 0.05,
        liquidity: 'taker',
        t: 1000,
        bid: 99.9,
        ask: 100.0,
      };

      const intent: EnterIntent = {
        kind: 'enter',
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 80,
        timeStopAt: 5000,
        reason: 'market fallback',
      };

      const result = await writeEntryFill(
        {
          book: 'p1a',
          intent,
          orderId: 'ord-market-1',
          fill,
          margin: defaultMargin,
          placedAt: 600,
          now: 1000,
          caller: 'engine',
          stopPct: null,
          tickSize: 0.1,
          order: { kind: 'insert', replacesOrderId: 'limit-1' },
        },
        deps
      );

      expect(result.status).toBe('filled');

      // Inserted order row checks
      const ord = fake.orders[0];
      expect(ord.replacesOrderId).toBe('limit-1');
      expect(ord.type).toBe('market');
      expect(ord.createdAt).toBe(600);

      // Audit detail checks
      const audit = fake.audits[0];
      expect(audit.detail.replacesOrderId).toBe('limit-1');
    }

    // Part B: with replacesOrderId: null and stopPct: null
    {
      const fake = makeFakeStore();
      const broker = new PaperBroker(defaultBrokerConfig);
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('pos'),
        engineVersion: 1,
      };

      const fill: BrokerFill = {
        kind: 'fill',
        orderId: 'ord-market-2',
        symbol: 'BTCUSDT',
        side: 'buy',
        price: 100.0,
        qty: 1,
        fee: 0.05,
        liquidity: 'taker',
        t: 1000,
        bid: 99.9,
        ask: 100.0,
      };

      const intent: EnterIntent = {
        kind: 'enter',
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 80,
        timeStopAt: 5000,
        reason: 'standard market',
      };

      const result = await writeEntryFill(
        {
          book: 'p1a',
          intent,
          orderId: 'ord-market-2',
          fill,
          margin: defaultMargin,
          placedAt: 700,
          now: 1000,
          caller: 'engine',
          stopPct: null,
          tickSize: 0.1,
          order: { kind: 'insert', replacesOrderId: null },
        },
        deps
      );

      expect(result.status).toBe('filled');

      const audit = fake.audits[0];
      const detailKeys = Object.keys(audit.detail).sort();
      const expectedKeys = [
        'orderId',
        'positionId',
        'role',
        'side',
        'qty',
        'price',
        'fee',
        'notional',
        'score',
        'signalBarT',
      ].sort();

      expect(detailKeys).toEqual(expectedKeys);
      expect('liquidity' in audit.detail).toBe(false);
      expect('replacesOrderId' in audit.detail).toBe(false);
      expect('stopPrice' in audit.detail).toBe(false);
    }
  });

  it('5. writeEntryFill conflict with kind close (the store throws DuplicateRecordError on insertPosition): result { status: conflict }, the order row ends filled with closeReason: filled: position conflict and NO positionId, one entry_conflict row, no fill row', async () => {
    const fake = makeFakeStore({ duplicateOnInsertPosition: true });
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('pos'),
      engineVersion: 1,
    };

    const seededOrder: TraderOrderRecord = {
      orderId: 'limit-ord-5',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 99.9,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 900,
      replacesOrderId: null,
      reason: 'limit entry',
      createdAt: 500,
      expiresAt: null,
      closedAt: null,
      closeReason: null,
    };
    fake.orders.push(seededOrder);

    const fill: BrokerFill = {
      kind: 'fill',
      orderId: 'limit-ord-5',
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 99.9,
      qty: 1,
      fee: 0.01998,
      liquidity: 'maker',
      t: 1000,
      bid: 99.9,
      ask: 100.0,
    };

    const intent: EnterIntent = {
      kind: 'enter',
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'long',
      orderType: 'market',
      signalBarT: 900,
      score: 80,
      timeStopAt: 5000,
      reason: 'limit entry',
    };

    const result = await writeEntryFill(
      {
        book: 'p1a',
        intent,
        orderId: 'limit-ord-5',
        fill,
        margin: defaultMargin,
        placedAt: 500,
        now: 1000,
        caller: 'engine',
        stopPct: null,
        tickSize: 0.1,
        order: { kind: 'close' },
      },
      deps
    );

    expect(result.status).toBe('conflict');

    // Order row ends status: 'filled', closeReason: 'filled: position conflict', positionId: null (no positionId)
    expect(seededOrder.status).toBe('filled');
    expect(seededOrder.closeReason).toBe('filled: position conflict');
    expect(seededOrder.positionId).toBeNull();

    // Exactly one entry_conflict audit row
    expect(fake.audits).toHaveLength(1);
    expect(fake.audits[0].kind).toBe('entry_conflict');

    // No fill row
    expect(fake.fills).toHaveLength(0);
  });

  it('6. writeExitFill with kind close on an open long (entry 100, qty 1, fees 0.05, a resting sell limit row at 101): with a maker fill at 101 fee 0.0202 and funding 0.01 from sumFunding, the position is closed with exitPrice 101, fees 0.0702, funding 0.01 and realisedPnl equal to realisedPnlOnClose(\'long\', 1, 100, 101, 0.0702, 0.01) (also write the number by hand). The order row ends filled, no insertOrder call, the position_closed detail has liquidity: maker and operatorFlatten: false', async () => {
    // Arithmetic:
    // entryPrice = 100, exitPrice = 101, qty = 1
    // initial fees = 0.05, exit fee = 0.0202
    // total fees = 0.05 + 0.0202 = 0.0702
    // funding = 0.01
    // price profit = 1 * (101 - 100) = 1.0
    // realisedPnl = 1.0 - 0.0702 - 0.01 = 0.9198
    const expectedExitPrice = 101;
    const expectedFees = 0.0702;
    const expectedFunding = 0.01;
    const expectedRealisedPnl = 0.9198;

    const fake = makeFakeStore({ fundingAmount: expectedFunding });
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('ord'),
      engineVersion: 1,
    };

    const storedPosition: TraderPositionRecord = {
      positionId: 'pos-6',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: 5000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    };

    const seededOrder: TraderOrderRecord = {
      orderId: 'limit-exit-6',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'take-profit',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'limit',
      role: 'exit',
      limitPrice: 101,
      qty: 1,
      status: 'resting',
      positionId: 'pos-6',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'take profit',
      createdAt: 1500,
      expiresAt: null,
      closedAt: null,
      closeReason: null,
    };
    fake.orders.push(seededOrder);

    const fill: BrokerFill = {
      kind: 'fill',
      orderId: 'limit-exit-6',
      symbol: 'BTCUSDT',
      side: 'sell',
      price: 101,
      qty: 1,
      fee: 0.0202,
      liquidity: 'maker',
      t: 2000,
      bid: 100.9,
      ask: 101.0,
    };

    const result = await writeExitFill(
      {
        position: storedPosition,
        orderId: 'limit-exit-6',
        fill,
        ruleId: 'take-profit',
        reason: 'take profit hit',
        placedAt: 1500,
        now: 2000,
        caller: 'engine',
        operatorFlatten: false,
        order: { kind: 'close' },
      },
      deps
    );

    expect(result.status).toBe('closed');

    // closePosition checks
    const closeCall = fake.calls.find((c) => c.method === 'closePosition');
    expect(closeCall).toBeDefined();
    expect(closeCall?.args[0]).toBe('pos-6');
    expect(closeCall?.args[1]).toEqual({
      exitPrice: expectedExitPrice,
      exitT: 2000,
      exitReason: 'take profit hit',
      fees: expectedFees,
      funding: expectedFunding,
      realisedPnl: expectedRealisedPnl,
    });
    // Check match with realisedPnlOnClose
    expect((closeCall?.args[1] as { realisedPnl: number }).realisedPnl).toBe(
      realisedPnlOnClose('long', 1, 100, 101, 0.0702, 0.01)
    );

    // Order row ends status: 'filled', closedAt: 2000, closeReason: 'filled'
    expect(seededOrder.status).toBe('filled');
    expect(seededOrder.closedAt).toBe(2000);
    expect(seededOrder.closeReason).toBe('filled');

    // No insertOrder call
    expect(fake.calls.some((c) => c.method === 'insertOrder')).toBe(false);

    // Audit detail checks
    expect(fake.audits).toHaveLength(1);
    const audit = fake.audits[0];
    expect(audit.kind).toBe('position_closed');
    expect(audit.detail.liquidity).toBe('maker');
    expect(audit.detail.operatorFlatten).toBe(false);
  });

  it('7. writeExitFill conflict with kind close (closePosition returns false): the order row ends filled with closeReason: filled: position no longer open, one exit_conflict row, no fill row, result { status: conflict }', async () => {
    const fake = makeFakeStore({ closePositionResult: false });
    const broker = new PaperBroker(defaultBrokerConfig);
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('ord'),
      engineVersion: 1,
    };

    const storedPosition: TraderPositionRecord = {
      positionId: 'pos-7',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: 5000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    };

    const seededOrder: TraderOrderRecord = {
      orderId: 'limit-exit-7',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'take-profit',
      symbol: 'BTCUSDT',
      side: 'sell',
      type: 'limit',
      role: 'exit',
      limitPrice: 101,
      qty: 1,
      status: 'resting',
      positionId: 'pos-7',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'take profit',
      createdAt: 1500,
      expiresAt: null,
      closedAt: null,
      closeReason: null,
    };
    fake.orders.push(seededOrder);

    const fill: BrokerFill = {
      kind: 'fill',
      orderId: 'limit-exit-7',
      symbol: 'BTCUSDT',
      side: 'sell',
      price: 101,
      qty: 1,
      fee: 0.0202,
      liquidity: 'maker',
      t: 2000,
      bid: 100.9,
      ask: 101.0,
    };

    const result = await writeExitFill(
      {
        position: storedPosition,
        orderId: 'limit-exit-7',
        fill,
        ruleId: 'take-profit',
        reason: 'take profit hit',
        placedAt: 1500,
        now: 2000,
        caller: 'engine',
        operatorFlatten: false,
        order: { kind: 'close' },
      },
      deps
    );

    expect(result).toEqual({ status: 'conflict', detail: 'position is no longer open' });

    // The order row ends filled with closeReason: 'filled: position no longer open'
    expect(seededOrder.status).toBe('filled');
    expect(seededOrder.closeReason).toBe('filled: position no longer open');

    // One exit_conflict row
    expect(fake.audits).toHaveLength(1);
    expect(fake.audits[0].kind).toBe('exit_conflict');

    // No fill row
    expect(fake.fills).toHaveLength(0);
  });

  it('8. executeEntry with replacesOrderId: limit-7 and stopPct: 0.02 (a market long on a quote bid 100.0 ask 100.1, slippage 2 bps): the inserted order row has replacesOrderId: limit-7, the position\'s stopPrice is the fill price times 0.98 rounded to the tick (work out the fill price: 100.1 times 1.0002), and a broker rejection (stale quote) writes the rejected order row with replacesOrderId: limit-7', async () => {
    // Arithmetic:
    // Ask = 100.1, slippage 2 bps = 0.0002.
    // Fill price = 100.1 * (1 + 0.0002) = 100.1 * 1.0002 = 100.12002.
    // Stop price before rounding = 100.12002 * (1 - 0.02) = 100.12002 * 0.98 = 98.1176196.
    // Nearest tick (tickSize 0.1): roundPrice(98.1176196, 0.1) = 98.1.
    const expectedFillPrice = 100.1 * 1.0002;
    const expectedStopPrice = 98.1;

    // Subcase 1: Successful fill
    {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: 1000 }, 1000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const intent: EnterIntent = {
        kind: 'enter',
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 80,
        timeStopAt: 5000,
        reason: 'market fallback',
      };

      const { result } = await executeEntry(
        {
          book: 'p1a',
          intent,
          riskState: baseRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: defaultFilter,
          now: 1000,
          caller: 'engine',
          replacesOrderId: 'limit-7',
          stopPct: 0.02,
        },
        deps
      );

      expect(result.status).toBe('filled');
      if (result.status === 'filled') {
        expect(result.price).toBeCloseTo(expectedFillPrice, 6);
      }

      // Inserted order row has replacesOrderId: 'limit-7'
      const ord = fake.orders[0];
      expect(ord.replacesOrderId).toBe('limit-7');

      // Position stopPrice is fill price * 0.98 rounded to tick
      const pos = fake.positions[0];
      expect(pos.exitPlan.stopPrice).toBe(expectedStopPrice);
    }

    // Subcase 2: Broker rejection on stale quote
    {
      const broker = new PaperBroker(defaultBrokerConfig);
      // Quote arrives at t 1000
      broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: 1000 }, 1000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const intent: EnterIntent = {
        kind: 'enter',
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 80,
        timeStopAt: 5000,
        reason: 'market fallback',
      };

      // Quote is 6000ms old at t 7000 (> quoteStaleMs 5000ms), triggering broker rejection
      const { result } = await executeEntry(
        {
          book: 'p1a',
          intent,
          riskState: baseRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: defaultFilter,
          now: 7000,
          caller: 'engine',
          replacesOrderId: 'limit-7',
          stopPct: 0.02,
        },
        deps
      );

      expect(result.status).toBe('rejected');
      if (result.status === 'rejected') {
        expect(result.reason).toBe('no_fresh_quote');
      }

      // Rejected order row has replacesOrderId: 'limit-7'
      const ord = fake.orders[0];
      expect(ord.status).toBe('rejected');
      expect(ord.replacesOrderId).toBe('limit-7');
      expect(ord.closeReason).toBe('no_fresh_quote');
    }
  });

  it('9. executeEntry without the two new arguments writes replacesOrderId: null and stopPrice: null (today\'s rows)', async () => {
    const broker = new PaperBroker(defaultBrokerConfig);
    broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.1, t: 1000 }, 1000);
    const fake = makeFakeStore();
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('ord'),
      engineVersion: 1,
    };

    const intent: EnterIntent = {
      kind: 'enter',
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'long',
      orderType: 'market',
      signalBarT: 900,
      score: 80,
      timeStopAt: 5000,
      reason: 'standard entry',
    };

    const { result } = await executeEntry(
      {
        book: 'p1a',
        intent,
        riskState: baseRiskState,
        caps: defaultCaps,
        sizeFraction: 0.1,
        margin: defaultMargin,
        filter: defaultFilter,
        now: 1000,
        caller: 'engine',
      },
      deps
    );

    expect(result.status).toBe('filled');

    // Inserted order row has replacesOrderId: null
    const ord = fake.orders[0];
    expect(ord.replacesOrderId).toBeNull();

    // Inserted position has stopPrice: null
    const pos = fake.positions[0];
    expect(pos.exitPlan.stopPrice).toBeNull();

    // Audit detail has neither replacesOrderId nor stopPrice
    const audit = fake.audits[0];
    expect('replacesOrderId' in audit.detail).toBe(false);
    expect('stopPrice' in audit.detail).toBe(false);
  });

  it('10. executeExit with replacesOrderId: limit-9 (a market exit of an open long): the inserted order row has replacesOrderId: limit-9 and the position_closed detail has replacesOrderId: limit-9 and no liquidity key', async () => {
    const broker = new PaperBroker(defaultBrokerConfig);
    broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);
    const fake = makeFakeStore({ fundingAmount: 0.05 });
    const deps: ExecDeps = {
      store: fake.store,
      broker,
      newId: makeIdGen('ord'),
      engineVersion: 1,
    };

    const storedPosition: TraderPositionRecord = {
      positionId: 'pos-10',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: 1000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: 5000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    };

    const riskPosition: RiskPosition = {
      symbol: 'BTCUSDT',
      status: 'open',
      side: 'long',
      qty: 1,
      pendingExitQty: 0,
    };

    const riskOrder: RiskOrder = {
      role: 'exit',
      symbol: 'BTCUSDT',
      side: 'sell',
      qty: 1,
      position: riskPosition,
    };

    const result = await executeExit(
      {
        position: storedPosition,
        riskOrder,
        riskState: { ...baseRiskState, openPositions: 1, openNotional: 100 },
        caps: defaultCaps,
        filter: defaultFilter,
        ruleId: 'take-profit',
        reason: 'target reached',
        now: 2000,
        caller: 'engine',
        replacesOrderId: 'limit-9',
      },
      deps
    );

    expect(result.status).toBe('closed');

    // The inserted order row has replacesOrderId: 'limit-9'
    const ord = fake.orders[0];
    expect(ord.replacesOrderId).toBe('limit-9');
    expect(ord.type).toBe('market');
    expect(ord.role).toBe('exit');

    // The position_closed detail has replacesOrderId: 'limit-9' and no liquidity key
    const audit = fake.audits[0];
    expect(audit.kind).toBe('position_closed');
    expect(audit.detail.replacesOrderId).toBe('limit-9');
    expect('liquidity' in audit.detail).toBe(false);
  });

  it('11. targetPriceOf: long 100 with 0.02 and tick 0.1 gives 102, short gives 98, null stop gives null. It throws a RangeError for a stop of 0, a stop of 1, a price of 0 and a tick of NaN', () => {
    // Long 100 with 0.02: 100 * 1.02 = 102. Short: 100 * 0.98 = 98.
    expect(targetPriceOf('long', 100, 0.02, 0.1)).toBe(102);
    expect(targetPriceOf('short', 100, 0.02, 0.1)).toBe(98);
    expect(targetPriceOf('long', 100, null, 0.1)).toBeNull();
    expect(() => targetPriceOf('long', 100, 0, 0.1)).toThrow(RangeError);
    expect(() => targetPriceOf('long', 100, 1, 0.1)).toThrow(RangeError);
    expect(() => targetPriceOf('long', 0, 0.02, 0.1)).toThrow(RangeError);
    expect(() => targetPriceOf('long', 100, 0.02, Number.NaN)).toThrow(RangeError);
  });

  async function entryPlanWithTargetIds(targetRuleIds: ReadonlySet<string> | undefined) {
    const fake = makeFakeStore();
    const deps: ExecDeps = {
      store: fake.store,
      broker: new PaperBroker(defaultBrokerConfig),
      newId: makeIdGen('pos'),
      engineVersion: 1,
      ...(targetRuleIds ? { targetRuleIds } : {}),
    };
    const seededOrder: TraderOrderRecord = {
      orderId: 'limit-ord-t',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 99.9,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: 900,
      replacesOrderId: null,
      reason: 'limit entry',
      createdAt: 500,
      expiresAt: null,
      closedAt: null,
      closeReason: null,
    };
    fake.orders.push(seededOrder);
    const fill: BrokerFill = {
      kind: 'fill',
      orderId: 'limit-ord-t',
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 99.9,
      qty: 1,
      fee: 0.01998,
      liquidity: 'maker',
      t: 1000,
      bid: 99.9,
      ask: 100.0,
    };
    const intent: EnterIntent = {
      kind: 'enter',
      ruleId: 'trend-pullback',
      symbol: 'BTCUSDT',
      side: 'long',
      orderType: 'market',
      signalBarT: 900,
      score: 80,
      timeStopAt: 5000,
      reason: 'limit entry',
    };
    const result = await writeEntryFill(
      {
        book: 'p1a',
        intent,
        orderId: 'limit-ord-t',
        fill,
        margin: defaultMargin,
        placedAt: 500,
        now: 1000,
        caller: 'engine',
        stopPct: 0.02,
        tickSize: 0.1,
        order: { kind: 'close' },
      },
      deps
    );
    expect(result.status).toBe('filled');
    return fake;
  }

  it('12. writeEntryFill with deps.targetRuleIds holding the intent ruleId, stopPct 0.02 and a long maker fill at 99.9 (tick 0.1): exitPlan is { timeStopAt, stopPrice: 97.9, targetPrice: 101.9 } (99.9 times 1.02 is 101.898), and the order_filled audit detail carries targetPrice 101.9', async () => {
    const fake = await entryPlanWithTargetIds(new Set(['trend-pullback']));
    expect(fake.positions[0].exitPlan).toEqual({ timeStopAt: 5000, stopPrice: 97.9, targetPrice: 101.9 });
    expect(fake.audits[0].detail.stopPrice).toBe(97.9);
    expect(fake.audits[0].detail.targetPrice).toBe(101.9);
  });

  it('13. writeEntryFill with a targetRuleIds set that lacks the ruleId, or none: exitPlan has no targetPrice key and the audit detail has none', async () => {
    for (const ids of [new Set(['other-rule']), undefined]) {
      const fake = await entryPlanWithTargetIds(ids);
      const plan = fake.positions[0].exitPlan;
      expect(Object.keys(plan)).toEqual(['timeStopAt', 'stopPrice']);
      expect('targetPrice' in fake.audits[0].detail).toBe(false);
    }
  });
});
