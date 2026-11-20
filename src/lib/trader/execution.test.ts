import * as fs from 'node:fs';
import * as path from 'node:path';
import { describe, expect, it } from 'vitest';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type {
  ExecDeps,
  ExecStore,
} from './execution';
import {
  executeEntry,
  executeExit,
  executeLiquidation,
} from './execution';
import type { EnterIntent } from './intents';
import type { MarginConfig } from './margin';
import { realisedPnlOnClose } from './margin';
import { PaperBroker } from './paper-broker';
import type { RiskCaps, RiskOrder, RiskPosition, RiskState } from './risk';
import { buildOperatorFlatten, isOperatorFlatten } from './risk';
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

describe('execution engine', () => {
  describe('executeEntry', () => {
    it('executes long entry correctly with quote 99.9 / 100.0 at t 1000', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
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
        reason: 'trend confirmation',
      };

      const inputRiskState: RiskState = { ...baseRiskState };
      const { result, riskState: nextRiskState } = await executeEntry(
        {
          book: 'p1a',
          intent,
          riskState: inputRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: defaultFilter,
          now: 1000,
          caller: 'engine',
        },
        deps
      );

      const expectedPrice = 100.0 * 1.0002;
      const expectedQty = 0.999;
      const expectedFee = 0.0005 * expectedPrice * expectedQty;
      const expectedNotional = expectedQty * expectedPrice;

      expect(result).toEqual({
        status: 'filled',
        orderId: 'ord-1',
        positionId: 'ord-2',
        qty: expectedQty,
        price: expectedPrice,
        fee: expectedFee,
        notional: expectedNotional,
      });

      // Store calls exactly insertPosition, insertOrder, insertFill, appendAudit
      expect(fake.calls.map((c) => c.method)).toEqual([
        'insertPosition',
        'insertOrder',
        'insertFill',
        'appendAudit',
      ]);

      // Position checks
      const pos = fake.positions[0];
      expect(pos).toEqual({
        positionId: 'ord-2',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'long',
        qty: expectedQty,
        entryPrice: expectedPrice,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: 5000, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: expectedFee,
        funding: 0,
        realisedPnl: null,
      });

      // Order checks
      const ord = fake.orders[0];
      expect(ord).toEqual({
        orderId: 'ord-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'market',
        role: 'entry',
        limitPrice: null,
        qty: expectedQty,
        status: 'filled',
        positionId: 'ord-2',
        signalBarT: 900,
        replacesOrderId: null,
        reason: 'trend confirmation',
        createdAt: 1000,
        expiresAt: null,
        closedAt: 1000,
        closeReason: 'filled',
      });

      // Fill checks
      const fill = fake.fills[0];
      expect(fill).toEqual({
        fillId: 'ord-1:1',
        orderId: 'ord-1',
        book: 'p1a',
        engineVersion: 1,
        symbol: 'BTCUSDT',
        side: 'buy',
        price: expectedPrice,
        qty: expectedQty,
        fee: expectedFee,
        liquidity: 'taker',
        t: 1000,
        bid: 99.9,
        ask: 100.0,
      });

      // Audit checks
      const audit = fake.audits[0];
      expect(audit).toEqual({
        t: 1000,
        kind: 'order_filled',
        caller: 'engine',
        engineVersion: 1,
        book: 'p1a',
        symbol: 'BTCUSDT',
        detail: {
          orderId: 'ord-1',
          positionId: 'ord-2',
          role: 'entry',
          side: 'buy',
          qty: expectedQty,
          price: expectedPrice,
          fee: expectedFee,
          notional: expectedNotional,
          score: 80,
          signalBarT: 900,
        },
      });

      // Returned riskState checks
      expect(nextRiskState.openPositions).toBe(1);
      expect(nextRiskState.busySymbols).toEqual(['BTCUSDT']);
      expect(nextRiskState.openNotional).toBeCloseTo(expectedNotional, 6);
      expect(nextRiskState.equity).toBeCloseTo(1000 - expectedFee, 6);

      // Input riskState is not mutated
      expect(inputRiskState.openPositions).toBe(0);
      expect(inputRiskState.busySymbols).toEqual([]);
      expect(inputRiskState.openNotional).toBe(0);
      expect(inputRiskState.equity).toBe(1000);
    });

    it('allows long entry with maxOrderNotional 100 and filled notional is <= 100', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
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
        reason: 'trend confirmation',
      };

      const { result } = await executeEntry(
        {
          book: 'p1a',
          intent,
          riskState: baseRiskState,
          caps: { ...defaultCaps, maxOrderNotional: 100 },
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: defaultFilter,
          now: 1000,
          caller: 'engine',
        },
        deps
      );

      expect(result.status).toBe('filled');
      if (result.status === 'filled') {
        expect(result.notional).toBeLessThanOrEqual(100);
        expect(result.qty * result.price).toBeLessThanOrEqual(100);
      }
    });

    it('executes short entry with liquidationPrice close to price * 2 / 1.01', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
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
        side: 'short',
        orderType: 'market',
        signalBarT: 900,
        score: 20,
        timeStopAt: 5000,
        reason: 'short trend',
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

      const expectedPrice = 99.9 * (1 - 0.0002);
      expect(result.status).toBe('filled');
      if (result.status === 'filled') {
        expect(result.price).toBeCloseTo(expectedPrice, 6);
        expect(result.qty).toBe(1.001);
      }

      const pos = fake.positions[0];
      expect(pos.side).toBe('short');
      expect(pos.liquidationPrice).toBeCloseTo((expectedPrice * 2) / 1.01, 4);
    });

    it('blocks second entry on the same symbol with symbol_busy and returned risk state', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const intent1: EnterIntent = {
        kind: 'enter',
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 80,
        timeStopAt: 5000,
        reason: 'first entry',
      };

      const { result: firstResult, riskState: chainedRiskState } = await executeEntry(
        {
          book: 'p1a',
          intent: intent1,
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
      expect(firstResult.status).toBe('filled');

      const intent2: EnterIntent = {
        kind: 'enter',
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 80,
        timeStopAt: 5000,
        reason: 'second entry',
      };

      const { result, riskState } = await executeEntry(
        {
          book: 'p1a',
          intent: intent2,
          riskState: chainedRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: defaultFilter,
          now: 1000,
          caller: 'engine',
        },
        deps
      );

      expect(result).toEqual({
        status: 'blocked',
        reason: 'symbol_busy',
        detail: 'symbol BTCUSDT is busy',
      });
      expect(riskState).toBe(chainedRiskState);

      expect(fake.positions).toHaveLength(1);
      expect(fake.orders).toHaveLength(1);
      expect(fake.audits).toHaveLength(2);
      expect(fake.audits[1]).toEqual({
        t: 1000,
        kind: 'risk_block',
        caller: 'engine',
        engineVersion: 1,
        book: 'p1a',
        symbol: 'BTCUSDT',
        detail: {
          symbol: 'BTCUSDT',
          reason: 'symbol_busy',
          detail: 'symbol BTCUSDT is busy',
          score: 80,
          signalBarT: 900,
        },
      });
    });

    it('skips entry with no_filter when filter symbol does not match intent symbol', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const intent: EnterIntent = {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 50,
        timeStopAt: 5000,
        reason: 'reason',
      };

      const dogeFilter: ParsedVenueFilter = { ...defaultFilter, symbol: 'DOGEUSDT' };

      const { result, riskState } = await executeEntry(
        {
          book: 'p1a',
          intent,
          riskState: baseRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: defaultMargin,
          filter: dogeFilter,
          now: 1000,
          caller: 'engine',
        },
        deps
      );

      expect(result).toEqual({
        status: 'skipped',
        reason: 'no_filter',
        detail: 'venue filter missing for BTCUSDT',
      });
      expect(riskState).toBe(baseRiskState);
      expect(fake.orders).toHaveLength(0);
      expect(fake.positions).toHaveLength(0);
      expect(fake.calls.map((c) => c.method)).toEqual(['appendAudit']);
      expect(fake.audits).toHaveLength(1);
      expect(fake.audits[0].kind).toBe('entry_skipped');
      expect(fake.audits[0].detail.reason).toBe('no_filter');
    });

    it('skips entry with invalid_input when margin config fails validateMarginConfig', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const intent: EnterIntent = {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 50,
        timeStopAt: 5000,
        reason: 'reason',
      };

      const invalidMargin: MarginConfig = {
        ...defaultMargin,
        maintenanceMarginRate: 0,
      };

      const { result, riskState } = await executeEntry(
        {
          book: 'p1a',
          intent,
          riskState: baseRiskState,
          caps: defaultCaps,
          sizeFraction: 0.1,
          margin: invalidMargin,
          filter: defaultFilter,
          now: 1000,
          caller: 'engine',
        },
        deps
      );

      expect(result.status).toBe('skipped');
      if (result.status === 'skipped') {
        expect(result.reason).toBe('invalid_input');
        expect(result.detail).toContain('maintenanceMarginRate');
      }
      expect(riskState).toBe(baseRiskState);
      expect(fake.orders).toHaveLength(0);
      expect(fake.positions).toHaveLength(0);
      expect(fake.calls.map((c) => c.method)).toEqual(['appendAudit']);
      expect(fake.audits).toHaveLength(1);
      expect(fake.audits[0].kind).toBe('entry_skipped');
      expect(fake.audits[0].detail.reason).toBe('invalid_input');
    });

    it('skips unsupported_order_type, no_filter, no_quote, invalid_input, below_min_notional and writes one entry_skipped audit row', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
      const deps: ExecDeps = {
        store: makeFakeStore().store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const baseIntent: EnterIntent = {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 50,
        timeStopAt: 5000,
        reason: 'reason',
      };

      // 1. Limit intent: unsupported_order_type
      {
        const fake = makeFakeStore();
        const { result } = await executeEntry(
          {
            book: 'p1a',
            intent: { ...baseIntent, orderType: 'limit' },
            riskState: baseRiskState,
            caps: defaultCaps,
            sizeFraction: 0.1,
            margin: defaultMargin,
            filter: defaultFilter,
            now: 1000,
            caller: 'engine',
          },
          { ...deps, store: fake.store }
        );
        expect(result.status).toBe('skipped');
        if (result.status === 'skipped') {
          expect(result.reason).toBe('unsupported_order_type');
        }
        expect(fake.calls.map((c) => c.method)).toEqual(['appendAudit']);
        expect(fake.audits[0].kind).toBe('entry_skipped');
        expect(fake.audits[0].detail.reason).toBe('unsupported_order_type');
      }

      // 2. No filter: no_filter
      {
        const fake = makeFakeStore();
        const { result } = await executeEntry(
          {
            book: 'p1a',
            intent: baseIntent,
            riskState: baseRiskState,
            caps: defaultCaps,
            sizeFraction: 0.1,
            margin: defaultMargin,
            filter: undefined,
            now: 1000,
            caller: 'engine',
          },
          { ...deps, store: fake.store }
        );
        expect(result.status).toBe('skipped');
        if (result.status === 'skipped') {
          expect(result.reason).toBe('no_filter');
        }
        expect(fake.calls.map((c) => c.method)).toEqual(['appendAudit']);
        expect(fake.audits[0].kind).toBe('entry_skipped');
        expect(fake.audits[0].detail.reason).toBe('no_filter');
      }

      // 3. No quote: no_quote
      {
        const fake = makeFakeStore();
        const { result } = await executeEntry(
          {
            book: 'p1a',
            intent: { ...baseIntent, symbol: 'ETHUSDT' },
            riskState: baseRiskState,
            caps: defaultCaps,
            sizeFraction: 0.1,
            margin: defaultMargin,
            filter: { ...defaultFilter, symbol: 'ETHUSDT' },
            now: 1000,
            caller: 'engine',
          },
          { ...deps, store: fake.store }
        );
        expect(result.status).toBe('skipped');
        if (result.status === 'skipped') {
          expect(result.reason).toBe('no_quote');
        }
        expect(fake.calls.map((c) => c.method)).toEqual(['appendAudit']);
        expect(fake.audits[0].kind).toBe('entry_skipped');
        expect(fake.audits[0].detail.reason).toBe('no_quote');
      }

      // 4. Equity NaN: invalid_input
      {
        const fake = makeFakeStore();
        const { result } = await executeEntry(
          {
            book: 'p1a',
            intent: baseIntent,
            riskState: { ...baseRiskState, equity: Number.NaN },
            caps: defaultCaps,
            sizeFraction: 0.1,
            margin: defaultMargin,
            filter: defaultFilter,
            now: 1000,
            caller: 'engine',
          },
          { ...deps, store: fake.store }
        );
        expect(result.status).toBe('skipped');
        if (result.status === 'skipped') {
          expect(result.reason).toBe('invalid_input');
        }
        expect(fake.calls.map((c) => c.method)).toEqual(['appendAudit']);
        expect(fake.audits[0].kind).toBe('entry_skipped');
        expect(fake.audits[0].detail.reason).toBe('invalid_input');
      }

      // 5. Equity 30 (target 3 USDT against minNotional 5): below_min_notional
      {
        const fake = makeFakeStore();
        const { result } = await executeEntry(
          {
            book: 'p1a',
            intent: baseIntent,
            riskState: { ...baseRiskState, equity: 30 },
            caps: defaultCaps,
            sizeFraction: 0.1,
            margin: defaultMargin,
            filter: defaultFilter,
            now: 1000,
            caller: 'engine',
          },
          { ...deps, store: fake.store }
        );
        expect(result.status).toBe('skipped');
        if (result.status === 'skipped') {
          expect(result.reason).toBe('below_min_notional');
        }
        expect(fake.calls.map((c) => c.method)).toEqual(['appendAudit']);
        expect(fake.audits[0].kind).toBe('entry_skipped');
        expect(fake.audits[0].detail.reason).toBe('below_min_notional');
      }
    });

    it('blocks entry when killed or paused', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
      const baseIntent: EnterIntent = {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 50,
        timeStopAt: 5000,
        reason: 'reason',
      };

      // Killed
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const { result } = await executeEntry(
          {
            book: 'p1a',
            intent: baseIntent,
            riskState: { ...baseRiskState, killed: true },
            caps: defaultCaps,
            sizeFraction: 0.1,
            margin: defaultMargin,
            filter: defaultFilter,
            now: 1000,
            caller: 'engine',
          },
          deps
        );
        expect(result).toEqual({
          status: 'blocked',
          reason: 'killed',
          detail: 'trading is killed',
        });
      }

      // Paused
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const { result } = await executeEntry(
          {
            book: 'p1a',
            intent: baseIntent,
            riskState: { ...baseRiskState, paused: true },
            caps: defaultCaps,
            sizeFraction: 0.1,
            margin: defaultMargin,
            filter: defaultFilter,
            now: 1000,
            caller: 'engine',
          },
          deps
        );
        expect(result).toEqual({
          status: 'blocked',
          reason: 'paused',
          detail: 'trading is paused',
        });
      }
    });

    it('handles stale quote on entry: rejected with no_fresh_quote, order row status rejected, order_rejected audit row, and no position', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const intent: EnterIntent = {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 50,
        timeStopAt: 5000,
        reason: 'reason',
      };

      const { result, riskState } = await executeEntry(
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
        },
        deps
      );

      expect(result).toEqual({
        status: 'rejected',
        reason: 'no_fresh_quote',
      });
      expect(riskState).toBe(baseRiskState);

      expect(fake.positions).toHaveLength(0);
      expect(fake.orders).toHaveLength(1);
      expect(fake.orders[0]).toEqual({
        orderId: 'ord-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'market',
        role: 'entry',
        limitPrice: null,
        qty: 0.999,
        status: 'rejected',
        positionId: null,
        signalBarT: 900,
        replacesOrderId: null,
        reason: 'reason',
        createdAt: 7000,
        expiresAt: null,
        closedAt: 7000,
        closeReason: 'no_fresh_quote',
      });

      expect(fake.audits).toHaveLength(1);
      expect(fake.audits[0].kind).toBe('order_rejected');
      expect(fake.audits[0].detail.reason).toBe('no_fresh_quote');
    });

    it('handles DuplicateRecordError from insertPosition: conflict, entry_conflict audit row, no order or fill row, and rethrows other errors', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 99.9, ask: 100.0, t: 1000 }, 1000);
      const intent: EnterIntent = {
        kind: 'enter',
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: 900,
        score: 50,
        timeStopAt: 5000,
        reason: 'reason',
      };

      // DuplicateRecordError
      {
        const fake = makeFakeStore({ duplicateOnInsertPosition: true });
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const { result, riskState } = await executeEntry(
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

        expect(result.status).toBe('conflict');
        expect(riskState).toBe(baseRiskState);
        expect(fake.orders).toHaveLength(0);
        expect(fake.fills).toHaveLength(0);
        expect(fake.audits).toHaveLength(1);
        expect(fake.audits[0].kind).toBe('entry_conflict');
      }

      // Other error is rethrown
      {
        const fake = makeFakeStore({ throwOtherOnInsertPosition: true });
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        await expect(
          executeEntry(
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
          )
        ).rejects.toThrow('database connection timeout');
      }
    });
  });

  describe('executeExit', () => {
    it('executes exit of open long position correctly', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);
      const fake = makeFakeStore({ fundingAmount: 0.05 });
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const entryPrice = 100.02;
      const entryFee = 0.05001;
      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'long',
        qty: 1,
        entryPrice,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: 5000, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: entryFee,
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
          ruleId: 'time-stop',
          reason: 'time stop hit',
          now: 2000,
          caller: 'engine',
        },
        deps
      );

      const expectedExitPrice = 104.9 * (1 - 0.0002);
      const expectedExitFee = 0.0005 * expectedExitPrice * 1;
      const expectedTotalFees = entryFee + expectedExitFee;
      const expectedRealisedPnl = 1 * (expectedExitPrice - entryPrice) - expectedTotalFees - 0.05;

      expect(result).toEqual({
        status: 'closed',
        orderId: 'ord-1',
        price: expectedExitPrice,
        fee: expectedExitFee,
        realisedPnl: expectedRealisedPnl,
      });

      // Store calls exactly sumFunding, closePosition, insertOrder, insertFill, appendAudit
      expect(fake.calls.map((c) => c.method)).toEqual([
        'sumFunding',
        'closePosition',
        'insertOrder',
        'insertFill',
        'appendAudit',
      ]);

      // Assert full closePosition patch
      const closeCall = fake.calls.find((c) => c.method === 'closePosition');
      expect(closeCall?.args[0]).toBe('pos-1');
      expect(closeCall?.args[1]).toEqual({
        exitPrice: expectedExitPrice,
        exitT: 2000,
        exitReason: 'time stop hit',
        fees: expectedTotalFees,
        funding: 0.05,
        realisedPnl: expectedRealisedPnl,
      });

      // Order has role exit and ruleId
      expect(fake.orders[0]).toEqual({
        orderId: 'ord-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'time-stop',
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
        reason: 'time stop hit',
        createdAt: 2000,
        expiresAt: null,
        closedAt: 2000,
        closeReason: 'filled',
      });

      // Assert exit fill row
      expect(fake.fills).toHaveLength(1);
      const fill = fake.fills[0];
      expect(fill).toEqual({
        fillId: 'ord-1:1',
        orderId: 'ord-1',
        book: 'p1a',
        engineVersion: 1,
        symbol: 'BTCUSDT',
        side: 'sell',
        price: expectedExitPrice,
        qty: 1,
        fee: expectedExitFee,
        liquidity: 'taker',
        t: 2000,
        bid: 104.9,
        ask: 105.0,
      });
      expect(fill.fee).toBeGreaterThan(0);
      expect(fill.fee).toBeCloseTo(defaultBrokerConfig.takerFee * expectedExitPrice * 1, 9);

      // Assert audit row
      expect(fake.audits).toHaveLength(1);
      const audit = fake.audits[0];
      expect(audit.kind).toBe('position_closed');
      expect(audit.detail.fees).toBeCloseTo(expectedTotalFees, 6);
      expect(audit.detail.funding).toBe(0.05);
      expect(audit.detail.realisedPnl).toBeCloseTo(expectedRealisedPnl, 6);
      expect(audit.detail.reason).toBe('time stop hit');
      expect(audit.detail.operatorFlatten).toBe(false);
    });

    it('handles exit while killed: hand-built blocked with killed, buildOperatorFlatten closed', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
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

      // 1. Hand-built exit while killed: blocked
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const handBuiltRiskOrder: RiskOrder = {
          role: 'exit',
          symbol: 'BTCUSDT',
          side: 'sell',
          qty: 1,
          position: riskPosition,
        };

        const result = await executeExit(
          {
            position: storedPosition,
            riskOrder: handBuiltRiskOrder,
            riskState: { ...baseRiskState, killed: true, openPositions: 1 },
            caps: defaultCaps,
            filter: defaultFilter,
            ruleId: 'operator-flatten',
            reason: 'operator flatten',
            now: 2000,
            caller: 'engine',
          },
          deps
        );

        expect(result).toEqual({
          status: 'blocked',
          reason: 'killed',
          detail: 'trading is killed',
        });
        expect(fake.calls.map((c) => c.method)).toEqual(['appendAudit']);
        expect(fake.audits[0].kind).toBe('risk_block');
      }

      // 2. buildOperatorFlatten while killed: closed
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const flattenOrder = buildOperatorFlatten(riskPosition);
        expect(flattenOrder).not.toBeNull();

        const result = await executeExit(
          {
            position: storedPosition,
            riskOrder: flattenOrder!,
            riskState: { ...baseRiskState, killed: true, openPositions: 1 },
            caps: defaultCaps,
            filter: defaultFilter,
            ruleId: 'operator-flatten',
            reason: 'operator flatten',
            now: 2000,
            caller: 'engine',
          },
          deps
        );

        expect(result.status).toBe('closed');
        expect(fake.audits).toHaveLength(1);
        expect(fake.audits[0].kind).toBe('position_closed');
        expect(fake.audits[0].detail.operatorFlatten).toBe(true);
      }
    });

    it('blocks exit with a risk order on another symbol: blocked with exit_not_reducing', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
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

      const riskOrder: RiskOrder = {
        role: 'exit',
        symbol: 'ETHUSDT',
        side: 'sell',
        qty: 1,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 1,
          pendingExitQty: 0,
        },
      };

      const result = await executeExit(
        {
          position: storedPosition,
          riskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: defaultFilter,
          ruleId: 'r1',
          reason: 'mismatch symbol',
          now: 2000,
          caller: 'engine',
        },
        deps
      );

      expect(result.status).toBe('blocked');
      if (result.status === 'blocked') {
        expect(result.reason).toBe('exit_not_reducing');
      }
      expect(fake.audits).toHaveLength(1);
      expect(fake.audits[0].kind).toBe('risk_block');
      expect(fake.audits[0].detail.reason).toBe('exit_not_reducing');
    });

    it('blocks when checked order does not match position across all 7 cases', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);

      const baseStoredPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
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

      // Helper to test each mismatch
      async function testMismatch(
        storedPos: TraderPositionRecord,
        riskOrder: RiskOrder,
        riskState: RiskState = baseRiskState
      ) {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const result = await executeExit(
          {
            position: storedPos,
            riskOrder,
            riskState,
            caps: defaultCaps,
            filter: defaultFilter,
            ruleId: 'r1',
            reason: 'mismatch',
            now: 2000,
            caller: 'engine',
          },
          deps
        );
        expect(result.status).toBe('blocked');
        if (result.status === 'blocked') {
          expect(result.reason).toBe('exit_not_reducing');
        }
        expect(fake.orders).toHaveLength(0);
        expect(fake.audits).toHaveLength(1);
        expect(fake.audits[0].kind).toBe('risk_block');
        expect(fake.audits[0].detail.reason).toBe('exit_not_reducing');
      }

      // Case 1: position.symbol differs while riskOrder.symbol matches its own position (ETHUSDT vs BTCUSDT), tested while killed
      const ethFlatten = buildOperatorFlatten({
        symbol: 'ETHUSDT',
        status: 'open',
        side: 'long',
        qty: 1,
        pendingExitQty: 0,
      });
      await testMismatch(baseStoredPosition, ethFlatten!, { ...baseRiskState, killed: true });

      // Case 2: position.side differs
      await testMismatch(baseStoredPosition, {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'buy',
        qty: 1,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'short',
          qty: 1,
          pendingExitQty: 0,
        },
      });

      // Case 3: position.qty is 2 for stored qty of 1
      await testMismatch(baseStoredPosition, {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'sell',
        qty: 1,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 2,
          pendingExitQty: 0,
        },
      });

      // Case 4: qty 0.5 for stored qty of 1
      await testMismatch(baseStoredPosition, {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'sell',
        qty: 0.5,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 1,
          pendingExitQty: 0,
        },
      });

      // Case 5: position: null
      await testMismatch(baseStoredPosition, {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'sell',
        qty: 1,
        position: null,
      });

      // Case 6: entry-role risk order
      await testMismatch(baseStoredPosition, {
        role: 'entry',
        symbol: 'BTCUSDT',
        notional: 100,
      });

      // Case 7: stored position with status: 'closed'
      await testMismatch(
        { ...baseStoredPosition, status: 'closed' },
        {
          role: 'exit',
          symbol: 'BTCUSDT',
          side: 'sell',
          qty: 1,
          position: {
            symbol: 'BTCUSDT',
            status: 'open',
            side: 'long',
            qty: 1,
            pendingExitQty: 0,
          },
        }
      );
    });

    it('consumes operator flatten on closed exit, rejected exit, no filter skip, tie block, and prevents reuse', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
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

      const riskPos: RiskPosition = {
        symbol: 'BTCUSDT',
        status: 'open',
        side: 'long',
        qty: 1,
        pendingExitQty: 0,
      };

      // 1. Successful closed exit consumes operator flatten
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const flattenOrder = buildOperatorFlatten(riskPos)!;
        expect(isOperatorFlatten(flattenOrder)).toBe(true);

        const result = await executeExit(
          {
            position: storedPosition,
            riskOrder: flattenOrder,
            riskState: baseRiskState,
            caps: defaultCaps,
            filter: defaultFilter,
            ruleId: 'operator-flatten',
            reason: 'flatten',
            now: 2000,
            caller: 'engine',
          },
          deps
        );
        expect(result.status).toBe('closed');
        expect(isOperatorFlatten(flattenOrder)).toBe(false);
      }

      // 2. Rejected exit (stale quote) also consumes operator flatten
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const flattenOrder = buildOperatorFlatten(riskPos)!;
        expect(isOperatorFlatten(flattenOrder)).toBe(true);

        const result = await executeExit(
          {
            position: storedPosition,
            riskOrder: flattenOrder,
            riskState: baseRiskState,
            caps: defaultCaps,
            filter: defaultFilter,
            ruleId: 'operator-flatten',
            reason: 'flatten',
            now: 8000, // Quote was at 2000, stale at 8000
            caller: 'engine',
          },
          deps
        );
        expect(result.status).toBe('rejected');
        expect(isOperatorFlatten(flattenOrder)).toBe(false);
      }

      // 3. Skip with no filter consumes operator flatten
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const flattenOrder = buildOperatorFlatten(riskPos)!;
        expect(isOperatorFlatten(flattenOrder)).toBe(true);

        const result = await executeExit(
          {
            position: storedPosition,
            riskOrder: flattenOrder,
            riskState: baseRiskState,
            caps: defaultCaps,
            filter: undefined,
            ruleId: 'operator-flatten',
            reason: 'flatten',
            now: 2000,
            caller: 'engine',
          },
          deps
        );
        expect(result.status).toBe('skipped');
        expect(isOperatorFlatten(flattenOrder)).toBe(false);
      }

      // 4. Tie block (position mismatch) consumes operator flatten
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const riskPos2: RiskPosition = { ...riskPos, qty: 2 };
        const flattenOrder = buildOperatorFlatten(riskPos2)!;
        expect(isOperatorFlatten(flattenOrder)).toBe(true);

        const result = await executeExit(
          {
            position: storedPosition, // stored position has qty 1
            riskOrder: flattenOrder,
            riskState: baseRiskState,
            caps: defaultCaps,
            filter: defaultFilter,
            ruleId: 'operator-flatten',
            reason: 'flatten',
            now: 2000,
            caller: 'engine',
          },
          deps
        );
        expect(result.status).toBe('blocked');
        if (result.status === 'blocked') {
          expect(result.reason).toBe('exit_not_reducing');
        }
        expect(isOperatorFlatten(flattenOrder)).toBe(false);
      }

      // 5. Reviewer scenario: flatten built for pos A blocked once cannot close pos B while killed
      {
        const fake = makeFakeStore();
        const deps: ExecDeps = {
          store: fake.store,
          broker,
          newId: makeIdGen('ord'),
          engineVersion: 1,
        };
        const posA: RiskPosition = {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 1,
          pendingExitQty: 0,
        };
        const flattenOrder = buildOperatorFlatten(posA)!;
        expect(isOperatorFlatten(flattenOrder)).toBe(true);

        // Attempt 1 for position A is blocked (stored position has qty 2)
        const storedPosA: TraderPositionRecord = { ...storedPosition, qty: 2 };
        const res1 = await executeExit(
          {
            position: storedPosA,
            riskOrder: flattenOrder,
            riskState: { ...baseRiskState, killed: true, openPositions: 1 },
            caps: defaultCaps,
            filter: defaultFilter,
            ruleId: 'operator-flatten',
            reason: 'flatten',
            now: 2000,
            caller: 'engine',
          },
          deps
        );
        expect(res1.status).toBe('blocked');
        if (res1.status === 'blocked') {
          expect(res1.reason).toBe('exit_not_reducing');
        }
        expect(isOperatorFlatten(flattenOrder)).toBe(false);

        // Attempt 2 for position B with same symbol, side, qty 1, while killed
        const storedPosB: TraderPositionRecord = { ...storedPosition, positionId: 'pos-B', qty: 1 };
        const res2 = await executeExit(
          {
            position: storedPosB,
            riskOrder: flattenOrder,
            riskState: { ...baseRiskState, killed: true, openPositions: 1 },
            caps: defaultCaps,
            filter: defaultFilter,
            ruleId: 'operator-flatten',
            reason: 'flatten',
            now: 2000,
            caller: 'engine',
          },
          deps
        );
        expect(res2).toEqual({
          status: 'blocked',
          reason: 'killed',
          detail: 'trading is killed',
        });
      }
    });

    it('handles exit on a stale quote: rejected and store received no calls', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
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

      const riskOrder: RiskOrder = {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'sell',
        qty: 1,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 1,
          pendingExitQty: 0,
        },
      };

      const result = await executeExit(
        {
          position: storedPosition,
          riskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: defaultFilter,
          ruleId: 'r1',
          reason: 'stale test',
          now: 8000,
          caller: 'engine',
        },
        deps
      );

      expect(result).toEqual({
        status: 'rejected',
        reason: 'no_fresh_quote',
      });
      expect(fake.calls).toHaveLength(0);
    });

    it('handles closePosition returning false: conflict, exit_conflict audit row, no order or fill row', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);
      const fake = makeFakeStore({ closePositionResult: false });
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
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

      const riskOrder: RiskOrder = {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'sell',
        qty: 1,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 1,
          pendingExitQty: 0,
        },
      };

      const result = await executeExit(
        {
          position: storedPosition,
          riskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: defaultFilter,
          ruleId: 'r1',
          reason: 'close failure',
          now: 2000,
          caller: 'engine',
        },
        deps
      );

      expect(result.status).toBe('conflict');
      expect(fake.orders).toHaveLength(0);
      expect(fake.fills).toHaveLength(0);
      expect(fake.audits).toHaveLength(1);
      expect(fake.audits[0].kind).toBe('exit_conflict');
    });

    it('handles exit with no filter: skipped, no store call', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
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

      const riskOrder: RiskOrder = {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'sell',
        qty: 1,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 1,
          pendingExitQty: 0,
        },
      };

      const result = await executeExit(
        {
          position: storedPosition,
          riskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: undefined,
          ruleId: 'r1',
          reason: 'no filter',
          now: 2000,
          caller: 'engine',
        },
        deps
      );

      expect(result).toEqual({
        status: 'skipped',
        reason: 'no_filter',
        detail: 'venue filter missing for BTCUSDT',
      });
      expect(fake.calls).toHaveLength(0);
    });

    it('skips exit with no_filter when filter symbol does not match position symbol', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 104.9, ask: 105.0, t: 2000 }, 2000);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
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

      const riskOrder: RiskOrder = {
        role: 'exit',
        symbol: 'BTCUSDT',
        side: 'sell',
        qty: 1,
        position: {
          symbol: 'BTCUSDT',
          status: 'open',
          side: 'long',
          qty: 1,
          pendingExitQty: 0,
        },
      };

      const dogeFilter: ParsedVenueFilter = { ...defaultFilter, symbol: 'DOGEUSDT' };

      const result = await executeExit(
        {
          position: storedPosition,
          riskOrder,
          riskState: baseRiskState,
          caps: defaultCaps,
          filter: dogeFilter,
          ruleId: 'r1',
          reason: 'mismatched filter',
          now: 2000,
          caller: 'engine',
        },
        deps
      );

      expect(result).toEqual({
        status: 'skipped',
        reason: 'no_filter',
        detail: 'venue filter missing for BTCUSDT',
      });
      expect(fake.calls).toHaveLength(0);
    });
  });

  describe('executeLiquidation', () => {
    it('liquidates short position at liquidationPrice with correct fee and realisedPnl', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 197.9, ask: 198.1, t: 2000 }, 2000);
      const fake = makeFakeStore({ fundingAmount: 0 });
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'short',
        qty: 1,
        entryPrice: 100,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: 198,
        exitPlan: { timeStopAt: null, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0.05,
        funding: 0,
        realisedPnl: null,
      };

      const result = await executeLiquidation(
        {
          position: storedPosition,
          margin: defaultMargin,
          now: 2000,
        },
        deps
      );

      const expectedFee = 198 * 0.0125; // 2.475
      const expectedRealisedPnl = realisedPnlOnClose('short', 1, 100, 198, 0.05 + expectedFee, 0);

      expect(result).toMatchObject({ status: 'closed', orderId: 'ord-1', price: 198 });
      if (result.status === 'closed') {
        expect(result.fee).toBeCloseTo(expectedFee, 9);
        expect(result.realisedPnl).toBeCloseTo(expectedRealisedPnl, 9);
      }

      // Store writes in order: closePosition, insertOrder, insertFill, appendAudit
      expect(fake.calls.map((c) => c.method)).toEqual([
        'sumFunding',
        'closePosition',
        'insertOrder',
        'insertFill',
        'appendAudit',
      ]);

      const closeCall = fake.calls.find((c) => c.method === 'closePosition');
      expect(closeCall?.args[0]).toBe('pos-1');
      expect(closeCall?.args[1]).toEqual({
        exitPrice: 198,
        exitT: 2000,
        exitReason: 'liquidated',
        fees: 0.05 + expectedFee,
        funding: 0,
        realisedPnl: expectedRealisedPnl,
      });

      expect(fake.orders[0]).toEqual({
        orderId: 'ord-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'liquidation',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'market',
        role: 'exit',
        limitPrice: null,
        qty: 1,
        status: 'filled',
        positionId: 'pos-1',
        signalBarT: null,
        replacesOrderId: null,
        reason: 'mark price reached the liquidation price',
        createdAt: 2000,
        expiresAt: null,
        closedAt: 2000,
        closeReason: 'filled',
      });

      expect(fake.fills[0]).toEqual({
        fillId: 'ord-1:1',
        orderId: 'ord-1',
        book: 'p1a',
        engineVersion: 1,
        symbol: 'BTCUSDT',
        side: 'buy',
        price: 198,
        qty: 1,
        fee: expectedFee,
        liquidity: 'taker',
        t: 2000,
        bid: 197.9,
        ask: 198.1,
      });

      expect(fake.audits[0].kind).toBe('liquidation');
      expect(fake.audits[0].caller).toBe('engine');
    });

    it('liquidates position with non-zero funding total, setting funding to 0.4 and reducing realisedPnl by 0.4', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      broker.onQuote({ symbol: 'BTCUSDT', bid: 197.9, ask: 198.1, t: 2000 }, 2000);
      const fake = makeFakeStore({ fundingAmount: 0.4 });
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'trend-pullback',
        symbol: 'BTCUSDT',
        side: 'short',
        qty: 1,
        entryPrice: 100,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: 198,
        exitPlan: { timeStopAt: null, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0.05,
        funding: 0,
        realisedPnl: null,
      };

      const result = await executeLiquidation(
        {
          position: storedPosition,
          margin: defaultMargin,
          now: 2000,
        },
        deps
      );

      const expectedFee = 198 * 0.0125;
      const expectedRealisedPnl = realisedPnlOnClose('short', 1, 100, 198, 0.05 + expectedFee, 0.4);

      expect(result).toMatchObject({ status: 'closed', orderId: 'ord-1', price: 198 });
      if (result.status === 'closed') {
        expect(result.realisedPnl).toBeCloseTo(expectedRealisedPnl, 9);
      }

      const closeCall = fake.calls.find((c) => c.method === 'closePosition');
      expect(closeCall?.args[0]).toBe('pos-1');
      expect(closeCall?.args[1]).toEqual({
        exitPrice: 198,
        exitT: 2000,
        exitReason: 'liquidated',
        fees: 0.05 + expectedFee,
        funding: 0.4,
        realisedPnl: expectedRealisedPnl,
      });
    });

    it('uses liquidationPrice for bid and ask when broker has no quote', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      const fake = makeFakeStore({ fundingAmount: 0 });
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'short',
        qty: 1,
        entryPrice: 100,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: 198,
        exitPlan: { timeStopAt: null, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0.05,
        funding: 0,
        realisedPnl: null,
      };

      await executeLiquidation(
        {
          position: storedPosition,
          margin: defaultMargin,
          now: 2000,
        },
        deps
      );

      expect(fake.fills[0].bid).toBe(198);
      expect(fake.fills[0].ask).toBe(198);
    });

    it('throws RangeError when position is not open or liquidationPrice is null', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      const fake = makeFakeStore();
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const closedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        qty: 1,
        entryPrice: 100,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: 50,
        exitPlan: { timeStopAt: null, stopPrice: null },
        status: 'closed',
        exitPrice: 110,
        exitT: 2000,
        exitReason: 'manual',
        fees: 0.05,
        funding: 0,
        realisedPnl: 10,
      };

      await expect(
        executeLiquidation(
          {
            position: closedPosition,
            margin: defaultMargin,
            now: 2000,
          },
          deps
        )
      ).rejects.toThrow(RangeError);

      const noLiqPosition: TraderPositionRecord = {
        ...closedPosition,
        status: 'open',
        liquidationPrice: null,
      };

      await expect(
        executeLiquidation(
          {
            position: noLiqPosition,
            margin: defaultMargin,
            now: 2000,
          },
          deps
        )
      ).rejects.toThrow(RangeError);
    });

    it('returns conflict and writes exit_conflict audit row when closePosition returns false', async () => {
      const broker = new PaperBroker(defaultBrokerConfig);
      const fake = makeFakeStore({ closePositionResult: false });
      const deps: ExecDeps = {
        store: fake.store,
        broker,
        newId: makeIdGen('ord'),
        engineVersion: 1,
      };

      const storedPosition: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'p1a',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'short',
        qty: 1,
        entryPrice: 100,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: 198,
        exitPlan: { timeStopAt: null, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0.05,
        funding: 0,
        realisedPnl: null,
      };

      const result = await executeLiquidation(
        {
          position: storedPosition,
          margin: defaultMargin,
          now: 2000,
        },
        deps
      );

      expect(result).toEqual({
        status: 'conflict',
        detail: 'position is no longer open',
      });
      expect(fake.orders).toHaveLength(0);
      expect(fake.fills).toHaveLength(0);
      expect(fake.audits).toHaveLength(1);
      expect(fake.audits[0].kind).toBe('exit_conflict');
    });
  });

  describe('source check', () => {
    it('asserts src/lib/trader/execution.ts does not contain forbidden string', () => {
      const source = fs.readFileSync(path.join(process.cwd(), 'src/lib/trader/execution.ts'), 'utf-8');
      expect(source).not.toContain('buildOperatorFlatten');
    });
  });
});
