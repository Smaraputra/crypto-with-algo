// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  DemoExecutionError,
  DemoNetworkError,
  type DemoOrderResult,
  type DemoPosition,
  type DemoUserTrade,
  type DemoVenueFilter,
} from '@/lib/execution/binance-demo';
import type { TraderAuditRecord, TraderFillRecord, TraderOrderRecord } from '../types';
import {
  DEFAULT_DEMO_STATE,
  DEMO_BOOK,
  DEMO_CONFIG_DEFAULTS,
  isFlattenPending,
  type DemoFlattenResult,
  type DemoMismatch,
  type TraderDemoOrderRecord,
  type TraderDemoState,
} from './types';
import type { DemoResultPatch } from './store';
import {
  DemoFollower,
  isDefiniteRefusal,
  type FollowerConfig,
  type FollowerDeps,
  type FollowerStore,
  type FollowerVenue,
} from './follower';

const T = Date.UTC(2026, 10, 16, 4, 1, 15);

class FakeFollowerStore implements FollowerStore {
  calls: Array<{ method: string; args?: unknown }> = [];
  paperOrders: TraderOrderRecord[] = [];
  paperFills = new Map<string, TraderFillRecord>();
  demoOrders = new Map<string, TraderDemoOrderRecord>();
  auditRows: TraderAuditRecord[] = [];
  state: TraderDemoState = { ...DEFAULT_DEMO_STATE, lastMismatches: [] };

  /** Set to override what the paper book holds. Null derives it from the paper orders. */
  paperOpenSymbols: string[] | null = null;

  throwOnMethodName: string | null = null;
  throwError: Error = new Error('simulated store failure');

  throwOn(method: string, err?: Error): void {
    this.throwOnMethodName = method;
    if (err) this.throwError = err;
  }

  private checkThrow(method: string): void {
    if (this.throwOnMethodName === method) {
      this.throwOnMethodName = null;
      throw this.throwError;
    }
  }

  async listPaperOrders(q: { fromMs: number }): Promise<TraderOrderRecord[]> {
    this.calls.push({ method: 'listPaperOrders', args: q });
    this.checkThrow('listPaperOrders');
    return this.paperOrders.filter((o) => o.createdAt >= q.fromMs);
  }

  async getPaperFill(orderId: string): Promise<TraderFillRecord | null> {
    this.calls.push({ method: 'getPaperFill', args: { orderId } });
    this.checkThrow('getPaperFill');
    return this.paperFills.get(orderId) ?? null;
  }

  /** Open in the paper book: a filled entry whose position has no filled exit. */
  async listPaperOpenSymbols(): Promise<string[]> {
    this.calls.push({ method: 'listPaperOpenSymbols' });
    this.checkThrow('listPaperOpenSymbols');
    if (this.paperOpenSymbols !== null) return [...this.paperOpenSymbols];
    const closed = new Set(this.paperOrders.filter((o) => o.role === 'exit').map((o) => o.positionId));
    const open = this.paperOrders.filter((o) => o.role === 'entry' && !closed.has(o.positionId));
    return Array.from(new Set(open.map((o) => o.symbol)));
  }

  async insertDemoOrder(rec: TraderDemoOrderRecord): Promise<boolean> {
    this.calls.push({ method: 'insertDemoOrder', args: rec });
    this.checkThrow('insertDemoOrder');
    if (this.demoOrders.has(rec.paperOrderId)) {
      return false;
    }
    for (const existing of this.demoOrders.values()) {
      if (existing.clientOrderId === rec.clientOrderId) {
        return false;
      }
    }
    this.demoOrders.set(rec.paperOrderId, { ...rec });
    return true;
  }

  async getDemoOrdersByPaperIds(paperOrderIds: readonly string[]): Promise<TraderDemoOrderRecord[]> {
    this.calls.push({ method: 'getDemoOrdersByPaperIds', args: paperOrderIds });
    this.checkThrow('getDemoOrdersByPaperIds');
    const out: TraderDemoOrderRecord[] = [];
    for (const id of paperOrderIds) {
      const row = this.demoOrders.get(id);
      if (row) out.push({ ...row });
    }
    return out;
  }

  async findDemoEntry(paperPositionId: string): Promise<TraderDemoOrderRecord | null> {
    this.calls.push({ method: 'findDemoEntry', args: { paperPositionId } });
    this.checkThrow('findDemoEntry');
    for (const row of this.demoOrders.values()) {
      if (row.paperPositionId === paperPositionId && row.role === 'entry') {
        return { ...row };
      }
    }
    return null;
  }

  async listOpenDemoOrders(): Promise<TraderDemoOrderRecord[]> {
    this.calls.push({ method: 'listOpenDemoOrders' });
    this.checkThrow('listOpenDemoOrders');
    const out = Array.from(this.demoOrders.values()).filter(
      (r) => r.status === 'pending' || r.status === 'unknown'
    );
    out.sort((a, b) => a.createdAt - b.createdAt);
    return out.map((r) => ({ ...r }));
  }

  async claimDemoSend(q: {
    paperOrderId: string;
    owner: string;
    now: number;
    claimStaleMs: number;
    expectedAttempts: number;
  }): Promise<TraderDemoOrderRecord | null> {
    this.calls.push({ method: 'claimDemoSend', args: q });
    this.checkThrow('claimDemoSend');
    const row = this.demoOrders.get(q.paperOrderId);
    if (!row) return null;
    if (row.status !== 'pending' && row.status !== 'unknown') return null;
    if (row.attempts !== q.expectedAttempts) return null;

    const staleCutoff = q.now - q.claimStaleMs;
    const canClaim =
      row.claimedBy === null ||
      row.claimedBy === q.owner ||
      (row.claimedAt !== null && row.claimedAt < staleCutoff);

    if (!canClaim) return null;

    const updated: TraderDemoOrderRecord = {
      ...row,
      claimedBy: q.owner,
      claimedAt: q.now,
      sentAt: q.now,
      updatedAt: q.now,
      attempts: row.attempts + 1,
    };
    this.demoOrders.set(q.paperOrderId, updated);
    return { ...updated };
  }

  async recordDemoResult(q: {
    paperOrderId: string;
    owner: string;
    now: number;
    patch: DemoResultPatch;
  }): Promise<boolean> {
    this.calls.push({ method: 'recordDemoResult', args: q });
    this.checkThrow('recordDemoResult');
    const p = q.patch;
    // The range checks of the real recordDemoResult.
    if (p.venueOrderId !== undefined && p.venueOrderId !== null) {
      if (!Number.isSafeInteger(p.venueOrderId) || p.venueOrderId <= 0) {
        throw new RangeError('venueOrderId must be a whole number above 0 or null');
      }
    }
    if (p.venueCode !== undefined && p.venueCode !== null && !Number.isSafeInteger(p.venueCode)) {
      throw new RangeError('venueCode must be a whole number or null');
    }
    if (p.executedQty !== undefined && p.executedQty !== null) {
      if (!Number.isFinite(p.executedQty) || p.executedQty < 0) {
        throw new RangeError('executedQty must be at least 0');
      }
    }
    for (const name of ['avgPrice', 'venueBid', 'venueAsk', 'venueT'] as const) {
      const value = p[name];
      if (value !== undefined && value !== null && !(Number.isFinite(value) && value > 0)) {
        throw new RangeError(`${name} must be above 0 or null`);
      }
    }
    if (p.status === 'filled' || p.status === 'partial') {
      if (typeof p.executedQty !== 'number' || !(p.executedQty > 0)) {
        throw new RangeError(`a ${p.status} result needs an executedQty above 0`);
      }
      if (typeof p.avgPrice !== 'number' || !(p.avgPrice > 0)) {
        throw new RangeError(`a ${p.status} result needs an avgPrice above 0`);
      }
    }

    const row = this.demoOrders.get(q.paperOrderId);
    if (!row) return false;
    if (row.status !== 'pending' && row.status !== 'unknown') return false;
    if (row.claimedBy !== q.owner) return false;

    const updated: TraderDemoOrderRecord = {
      ...row,
      ...p,
      updatedAt: q.now,
    };
    this.demoOrders.set(q.paperOrderId, updated);
    return true;
  }

  async setDemoCommission(q: {
    paperOrderId: string;
    commission: number;
    now: number;
  }): Promise<boolean> {
    this.calls.push({ method: 'setDemoCommission', args: q });
    this.checkThrow('setDemoCommission');
    const row = this.demoOrders.get(q.paperOrderId);
    if (!row) return false;
    if (row.status !== 'filled' && row.status !== 'partial') return false;
    if (row.commission !== null) return false;

    const updated: TraderDemoOrderRecord = {
      ...row,
      commission: q.commission,
      updatedAt: q.now,
    };
    this.demoOrders.set(q.paperOrderId, updated);
    return true;
  }

  async listDemoOrdersMissingCommission(q: { fromMs: number }): Promise<TraderDemoOrderRecord[]> {
    this.calls.push({ method: 'listDemoOrdersMissingCommission', args: q });
    this.checkThrow('listDemoOrdersMissingCommission');
    const out = Array.from(this.demoOrders.values()).filter(
      (r) =>
        (r.status === 'filled' || r.status === 'partial') &&
        r.commission === null &&
        r.createdAt >= q.fromMs
    );
    out.sort((a, b) => a.createdAt - b.createdAt);
    return out.slice(0, 50).map((r) => ({ ...r }));
  }

  async sumDemoPositions(): Promise<Array<{ symbol: string; qty: number }>> {
    this.calls.push({ method: 'sumDemoPositions' });
    this.checkThrow('sumDemoPositions');
    const bySymbol = new Map<string, number>();
    for (const r of this.demoOrders.values()) {
      if (r.executedQty !== null && r.executedQty > 0) {
        const sign = r.side === 'buy' ? 1 : -1;
        const cur = bySymbol.get(r.symbol) ?? 0;
        bySymbol.set(r.symbol, cur + sign * r.executedQty);
      }
    }
    const out: Array<{ symbol: string; qty: number }> = [];
    const sortedSymbols = Array.from(bySymbol.keys()).sort();
    for (const s of sortedSymbols) {
      const raw = bySymbol.get(s)!;
      const rounded = Math.round(raw * 1e8) / 1e8;
      if (rounded !== 0) {
        out.push({ symbol: s, qty: rounded });
      }
    }
    return out;
  }

  async countDemoSends(q: { fromMs: number; toMs: number }): Promise<number> {
    this.calls.push({ method: 'countDemoSends', args: q });
    this.checkThrow('countDemoSends');
    let total = 0;
    for (const r of this.demoOrders.values()) {
      if (r.sentAt !== null && r.sentAt >= q.fromMs && r.sentAt < q.toMs) {
        total += r.attempts;
      }
    }
    return total;
  }

  async getDemoState(): Promise<TraderDemoState> {
    this.calls.push({ method: 'getDemoState' });
    this.checkThrow('getDemoState');
    return { ...this.state, lastMismatches: [...this.state.lastMismatches] };
  }

  async demoHeartbeat(q: { instanceId: string; now: number; enabled: boolean }): Promise<void> {
    this.calls.push({ method: 'demoHeartbeat', args: q });
    this.checkThrow('demoHeartbeat');
    this.state.heartbeatAt = q.now;
    this.state.instanceId = q.instanceId;
    this.state.enabled = q.enabled;
  }

  async haltDemo(q: { reason: string; now: number; mismatches?: DemoMismatch[] }): Promise<boolean> {
    this.calls.push({ method: 'haltDemo', args: q });
    this.checkThrow('haltDemo');
    if (this.state.halted) return false;
    this.state.halted = true;
    this.state.haltReason = q.reason;
    this.state.haltedAt = q.now;
    if (q.mismatches !== undefined) {
      this.state.lastMismatches = [...q.mismatches];
    }
    return true;
  }

  async recordDemoReconcile(q: {
    now: number;
    ok: boolean;
    mismatches: DemoMismatch[];
  }): Promise<void> {
    this.calls.push({ method: 'recordDemoReconcile', args: q });
    this.checkThrow('recordDemoReconcile');
    this.state.lastReconcileAt = q.now;
    this.state.lastReconcileOk = q.ok;
    this.state.lastMismatches = [...q.mismatches];
  }

  async markDemoFlattenHandled(q: {
    now: number;
    result: DemoFlattenResult;
    requestedAt: number;
  }): Promise<boolean> {
    this.calls.push({ method: 'markDemoFlattenHandled', args: q });
    this.checkThrow('markDemoFlattenHandled');
    // The real rule: only the request it names, and only while that one is pending.
    if (this.state.flattenRequestedAt !== q.requestedAt || !isFlattenPending(this.state)) {
      return false;
    }
    this.state.flattenHandledAt = q.now;
    this.state.flattenResult = q.result;
    return true;
  }

  async appendAudit(row: TraderAuditRecord): Promise<void> {
    this.calls.push({ method: 'appendAudit', args: row });
    this.checkThrow('appendAudit');
    this.auditRows.push({ ...row, detail: { ...row.detail } });
  }
}

class FakeFollowerVenue implements FollowerVenue {
  calls: Array<{ method: string; args?: unknown }> = [];
  positions: DemoPosition[] = [];
  openOrdersList: DemoOrderResult[] = [];
  openAlgoOrdersList: unknown[] = [];

  marketOrderQueue: Array<DemoOrderResult | Error | ((args: unknown) => DemoOrderResult | Error)> = [];
  orderByClientIdMap = new Map<string, DemoOrderResult | Error | null>();
  orderTradesMap = new Map<number, DemoUserTrade[] | Error>();
  bookTickerQuote = { bid: 0.5122, ask: 0.5124, time: T };
  bookTickerError: Error | null = null;
  openPositionsError: Error | null = null;

  async marketOrder(args: {
    symbol: string;
    side: 'BUY' | 'SELL';
    quantity: number;
    reduceOnly?: boolean;
    newClientOrderId?: string;
  }): Promise<DemoOrderResult> {
    this.calls.push({ method: 'marketOrder', args });
    const next = this.marketOrderQueue.shift();
    if (!next) {
      return {
        orderId: 99999,
        clientOrderId: args.newClientOrderId ?? 'td-default',
        symbol: args.symbol,
        status: 'FILLED',
        side: args.side,
        origQty: args.quantity,
        executedQty: args.quantity,
        avgPrice: 0.5123,
        reduceOnly: Boolean(args.reduceOnly),
        updateTime: T + 10,
      };
    }
    const val = typeof next === 'function' ? next(args) : next;
    if (val instanceof Error) throw val;
    return val;
  }

  async orderByClientId(symbol: string, clientOrderId: string): Promise<DemoOrderResult | null> {
    this.calls.push({ method: 'orderByClientId', args: { symbol, clientOrderId } });
    const key = `${symbol}:${clientOrderId}`;
    const next = this.orderByClientIdMap.get(key);
    if (next === undefined) {
      return null;
    }
    if (next instanceof Error) throw next;
    return next;
  }

  async openOrders(): Promise<DemoOrderResult[]> {
    this.calls.push({ method: 'openOrders' });
    return [...this.openOrdersList];
  }

  async openAlgoOrders(): Promise<unknown[]> {
    this.calls.push({ method: 'openAlgoOrders' });
    return [...this.openAlgoOrdersList];
  }

  async openPositions(): Promise<DemoPosition[]> {
    this.calls.push({ method: 'openPositions' });
    if (this.openPositionsError) throw this.openPositionsError;
    return [...this.positions];
  }

  async orderTrades(symbol: string, orderId: number): Promise<DemoUserTrade[]> {
    this.calls.push({ method: 'orderTrades', args: { symbol, orderId } });
    const next = this.orderTradesMap.get(orderId);
    if (next instanceof Error) throw next;
    return next ? [...next] : [];
  }

  async bookTicker(symbol: string): Promise<{ bid: number; ask: number; time: number }> {
    this.calls.push({ method: 'bookTicker', args: { symbol } });
    if (this.bookTickerError) throw this.bookTickerError;
    return { ...this.bookTickerQuote };
  }
}

describe('DemoFollower', () => {
  const allLogs: Array<{ event: string; data?: Record<string, unknown> }> = [];

  const defaultFilters = new Map<string, DemoVenueFilter>([
    [
      'XRPUSDT',
      {
        symbol: 'XRPUSDT',
        status: 'TRADING',
        stepSize: 0.1,
        minQty: 0.1,
        minNotional: 5,
        tickSize: 0.0001,
      },
    ],
    [
      'BTCUSDT',
      {
        symbol: 'BTCUSDT',
        status: 'TRADING',
        stepSize: 0.001,
        minQty: 0.001,
        minNotional: 5,
        tickSize: 0.1,
      },
    ],
    [
      'DOGEUSDT',
      {
        symbol: 'DOGEUSDT',
        status: 'TRADING',
        stepSize: 1,
        minQty: 1,
        minNotional: 5,
        tickSize: 0.00001,
      },
    ],
  ]);

  let store: FakeFollowerStore;
  let venue: FakeFollowerVenue;
  let config: FollowerConfig;
  let deps: FollowerDeps;
  /** The monotonic clock the follower ages a tick with. A test moves it to make a tick slow. */
  let mono = 0;
  let nextIdCount = 0;

  function testNewId(): string {
    nextIdCount += 1;
    const suffix = String(nextIdCount).padStart(12, '0');
    return `00000000-0000-4000-9000-${suffix}`;
  }

  const basePaperOrder: TraderOrderRecord = {
    orderId: '11111111-1111-4111-8111-111111111111',
    book: 'control',
    engineVersion: 1,
    ruleId: 'control-rule',
    symbol: 'XRPUSDT',
    side: 'buy',
    type: 'market',
    role: 'entry',
    limitPrice: null,
    qty: 195.3,
    status: 'filled',
    positionId: '22222222-2222-4222-8222-222222222222',
    signalBarT: T - 60_000,
    replacesOrderId: null,
    reason: 'signal',
    createdAt: T,
    expiresAt: null,
    closedAt: T,
    closeReason: 'filled',
  };

  const basePaperFill: TraderFillRecord = {
    fillId: 'fill-001',
    orderId: '11111111-1111-4111-8111-111111111111',
    book: 'control',
    engineVersion: 1,
    symbol: 'XRPUSDT',
    side: 'buy',
    price: 0.512,
    qty: 195.3,
    fee: 0.04,
    liquidity: 'taker',
    t: T,
    bid: 0.5119,
    ask: 0.5121,
  };

  beforeEach(() => {
    store = new FakeFollowerStore();
    venue = new FakeFollowerVenue();
    config = {
      ...DEMO_CONFIG_DEFAULTS,
      allowedSymbols: ['XRPUSDT', 'BTCUSDT'],
      enabled: true,
      claimStaleMs: 60_000,
      settleMs: 5_000,
      maxSendDelayMs: 5_000,
      orphanHaltMs: 600_000,
    };
    mono = 0;
    nextIdCount = 0;
    deps = {
      venue,
      store,
      filters: () => defaultFilters,
      instanceId: 'inst-test-01',
      engineVersion: 1,
      monotonicMs: () => mono,
      newId: testNewId,
      log: (event, data) => {
        allLogs.push({ event, data });
      },
    };
  });

  afterEach(() => {
    for (const call of allLogs) {
      if (call.data) {
        for (const key of Object.keys(call.data)) {
          expect(key).not.toBe('apiKey');
          expect(key).not.toBe('secret');
          expect(key).not.toBe('signature');
        }
      }
    }
  });

  it('1. The happy entry', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    venue.marketOrderQueue.push({
      orderId: 101,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 1005,
    });

    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);

    const callNames = store.calls.map((c) => c.method);
    expect(callNames[0]).toBe('demoHeartbeat');
    expect(callNames[1]).toBe('getDemoState');
    expect(callNames).toContain('recordDemoReconcile');
    expect(callNames).toContain('insertDemoOrder');
    expect(callNames).toContain('claimDemoSend');

    const marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(1);
    expect(marketCalls[0].args).toEqual({
      symbol: 'XRPUSDT',
      side: 'BUY',
      quantity: 195.3,
      newClientOrderId: 'td-11111111111141118111111111111111',
    });
    expect(marketCalls[0].args).not.toHaveProperty('reduceOnly');

    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row).toBeDefined();
    expect(row.status).toBe('filled');
    expect(row.executedQty).toBe(195.3);
    expect(row.avgPrice).toBe(0.5123);
    expect(row.venueOrderId).toBe(101);
    expect(row.venueT).toBe(T + 1005);
    expect(row.venueBid).toBe(venue.bookTickerQuote.bid);
    expect(row.venueAsk).toBe(venue.bookTickerQuote.ask);

    const audit = store.auditRows.filter((a) => a.kind === 'demo_order');
    expect(audit.length).toBe(1);
    expect(audit[0].caller).toBe('demo');
    expect(audit[0].symbol).toBe('XRPUSDT');
  });

  it('2. The happy exit', async () => {
    // Setup state after test 1
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push({
      orderId: 101,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 1005,
    });
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);

    // Now paper exit
    const exitT = T + 57_600_000;
    const exitOrder: TraderOrderRecord = {
      orderId: '33333333-3333-4333-8333-333333333333',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-rule',
      symbol: 'XRPUSDT',
      side: 'sell',
      type: 'market',
      role: 'exit',
      limitPrice: null,
      qty: 195.3,
      status: 'filled',
      positionId: '22222222-2222-4222-8222-222222222222',
      signalBarT: exitT - 60_000,
      replacesOrderId: null,
      reason: 'exit_signal',
      createdAt: exitT,
      expiresAt: null,
      closedAt: exitT,
      closeReason: 'filled',
    };
    const exitFill: TraderFillRecord = {
      fillId: 'fill-002',
      orderId: exitOrder.orderId,
      book: 'control',
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'sell',
      price: 0.52,
      qty: 195.3,
      fee: 0.04,
      liquidity: 'taker',
      t: exitT,
      bid: 0.5199,
      ask: 0.5201,
    };
    store.paperOrders.push(exitOrder);
    store.paperFills.set(exitOrder.orderId, exitFill);

    venue.marketOrderQueue.push({
      orderId: 102,
      clientOrderId: 'td-33333333333343338333333333333333',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'SELL',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5205,
      reduceOnly: true,
      updateTime: exitT + 1005,
    });

    await follower.tick(exitT + 1_000);

    const marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(2);
    expect(marketCalls[1].args).toEqual({
      symbol: 'XRPUSDT',
      side: 'SELL',
      quantity: 195.3,
      reduceOnly: true,
      newClientOrderId: 'td-33333333333343338333333333333333',
    });

    const exitRow = store.demoOrders.get(exitOrder.orderId)!;
    expect(exitRow.status).toBe('filled');
    const positions = await store.sumDemoPositions();
    expect(positions).toEqual([]);
  });

  it('3. Not enabled', async () => {
    config.enabled = false;
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    // Mismatching venue
    venue.positions = [{ symbol: 'BTCUSDT', positionAmt: 1, entryPrice: 50000, unrealizedProfit: 0 }];

    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);

    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('skipped');
    expect(row.reason).toBe('disabled');

    expect(venue.calls.some((c) => c.method === 'marketOrder')).toBe(false);
    expect(venue.calls.some((c) => c.method === 'bookTicker')).toBe(false);
    expect(store.calls.some((c) => c.method === 'claimDemoSend')).toBe(false);

    const state = await store.getDemoState();
    expect(state.lastReconcileOk).toBe(false);
    expect(state.halted).toBe(false);
  });

  it('4. Halted', async () => {
    store.state.halted = true;
    store.state.haltReason = 'position_mismatch';

    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);

    const storeMethods = store.calls.map((c) => c.method);
    expect(storeMethods).toContain('demoHeartbeat');
    expect(storeMethods).toContain('recordDemoReconcile');
    expect(storeMethods).not.toContain('listOpenDemoOrders');
    expect(storeMethods).not.toContain('listPaperOrders');
    expect(storeMethods).not.toContain('insertDemoOrder');

    const venueMethods = venue.calls.map((c) => c.method);
    expect(venueMethods).not.toContain('marketOrder');
    expect(venueMethods).not.toContain('orderByClientId');
  });

  it('5. The first-reconcile gate', async () => {
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    const follower = new DemoFollower(config, deps);

    // First tick at T
    await follower.tick(T);
    expect(store.demoOrders.size).toBe(0);
    expect(venue.calls.some((c) => c.method === 'marketOrder')).toBe(false);
    expect(store.state.halted).toBe(false);

    // Tick at T + 2_000 (before recheck)
    await follower.tick(T + 2_000);
    expect(store.state.halted).toBe(false);

    // Tick at T + 5_000 (recheck due)
    await follower.tick(T + 5_000);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('position_mismatch');
    expect(store.state.lastMismatches).toEqual([
      { symbol: 'DOGEUSDT', expected: 0, actual: 50 },
    ]);
    const halts = store.auditRows.filter((a) => a.kind === 'demo_halt');
    expect(halts.length).toBe(1);
  });

  it('6. The gate when the venue is down', async () => {
    venue.openPositionsError = new Error('venue down');
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(store.demoOrders.size).toBe(0);
    expect(venue.calls.some((c) => c.method === 'marketOrder')).toBe(false);
    expect(store.state.halted).toBe(false);
    expect(allLogs.some((l) => l.event === 'demo_venue_error')).toBe(true);

    // Next tick with healthy venue
    venue.openPositionsError = null;
    venue.marketOrderQueue.push({
      orderId: 101,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 1010,
    });

    // A failed venue read is not repeated inside the settle time (5 s).
    const readsBefore = venue.calls.filter((c) => c.method === 'openPositions').length;
    await follower.tick(T + 1_000);
    expect(venue.calls.filter((c) => c.method === 'openPositions').length).toBe(readsBefore);
    expect(venue.calls.some((c) => c.method === 'marketOrder')).toBe(false);

    await follower.tick(T + 5_000);
    expect(venue.calls.some((c) => c.method === 'marketOrder')).toBe(true);
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('filled');
  });

  it('7. A mismatch that clears', async () => {
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    const follower = new DemoFollower(config, deps);

    await follower.tick(T);
    expect(store.state.halted).toBe(false);

    // Venue clears 5 s later
    venue.positions = [];
    await follower.tick(T + 5_000);
    expect(store.state.halted).toBe(false);

    // A later mismatch needs two passes again
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    await follower.tick(T + 65_000);
    expect(store.state.halted).toBe(false);
    await follower.tick(T + 70_000);
    expect(store.state.halted).toBe(true);
  });

  it('8. An open order on the venue (positions equal)', async () => {
    venue.openOrdersList = [
      {
        orderId: 888,
        clientOrderId: 'algo-1',
        symbol: 'XRPUSDT',
        status: 'NEW',
        side: 'BUY',
        origQty: 10,
        executedQty: 0,
        avgPrice: 0,
        reduceOnly: false,
        updateTime: T,
      },
    ];
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    expect(store.state.halted).toBe(false);

    await follower.tick(T + 5_000);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('open_order_on_venue');
  });

  it('9. Unknown outcome, then found', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push(new DemoNetworkError('timeout', true));

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('unknown');
    expect(store.auditRows.length).toBe(0);
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);

    // Tick at +1_000: no query yet
    await follower.tick(T + 1_000);
    expect(venue.calls.filter((c) => c.method === 'orderByClientId').length).toBe(0);

    // Tick at +2_000: query answers FILLED
    venue.orderByClientIdMap.set(
      `XRPUSDT:${row.clientOrderId}`,
      {
        orderId: 555,
        clientOrderId: row.clientOrderId,
        symbol: 'XRPUSDT',
        status: 'FILLED',
        side: 'BUY',
        origQty: 195.3,
        executedQty: 195.3,
        avgPrice: 0.5125,
        reduceOnly: false,
        updateTime: T + 20,
      }
    );
    await follower.tick(T + 2_000);

    const updatedRow = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(updatedRow.status).toBe('filled');
    expect(store.auditRows.filter((a) => a.kind === 'demo_order').length).toBe(1);
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);
  });

  it('10. Unknown outcome, never placed, entry still fresh', async () => {
    config.maxEntryLagMs = 120_000;
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push(new DemoNetworkError('timeout', true));

    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);

    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('unknown');

    // Query answers null
    venue.orderByClientIdMap.set(`XRPUSDT:${row.clientOrderId}`, null);

    // Tick at +2_000 (now - sentAt = 1_000 < retryBackoffMs): no re-send
    await follower.tick(T + 2_000);
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);

    // At +31_000 (now - sentAt = 30_000 >= retryBackoffMs): re-sends
    venue.marketOrderQueue.push({
      orderId: 777,
      clientOrderId: row.clientOrderId,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.513,
      reduceOnly: false,
      updateTime: T + 31_010,
    });

    await follower.tick(T + 31_000);
    const marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(2);
    expect(marketCalls[1].args).toEqual(expect.objectContaining({
      newClientOrderId: row.clientOrderId,
    }));
  });

  it('11. Unknown outcome, never placed, entry stale', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push(new DemoNetworkError('timeout', true));

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    venue.orderByClientIdMap.set(`XRPUSDT:${row.clientOrderId}`, null);

    // Tick at T + 31_000: backoff (30 s) passed, lag (30 s) passed
    await follower.tick(T + 31_000);

    const updatedRow = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(updatedRow.status).toBe('rejected');
    expect(updatedRow.reason).toBe('not_placed');
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);
  });

  it('11b. A null that is too early is not trusted', async () => {
    // Run 1: entry paper fill at T - 29_000, sent at T, query null at +2_000 -> stays unknown, at +30_000 query FILLED
    const order1: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: '44444444-4444-4444-8444-444444444444',
      createdAt: T - 29_000,
    };
    const fill1: TraderFillRecord = {
      ...basePaperFill,
      orderId: order1.orderId,
      t: T - 29_000,
    };
    store.paperOrders.push(order1);
    store.paperFills.set(order1.orderId, fill1);
    venue.marketOrderQueue.push(new DemoNetworkError('timeout', true));

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row1 = store.demoOrders.get(order1.orderId)!;
    expect(row1.status).toBe('unknown');

    // At T + 2_000, query answers null
    venue.orderByClientIdMap.set(`XRPUSDT:${row1.clientOrderId}`, null);
    await follower.tick(T + 2_000);
    expect(store.demoOrders.get(order1.orderId)!.status).toBe('unknown');

    // At T + 30_000, query answers FILLED
    venue.orderByClientIdMap.set(`XRPUSDT:${row1.clientOrderId}`, {
      orderId: 901,
      clientOrderId: row1.clientOrderId,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });
    await follower.tick(T + 30_000);
    expect(store.demoOrders.get(order1.orderId)!.status).toBe('filled');
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);

    // Run 2: second run where query at T + 30_000 answers null -> rejected not_placed
    const store2 = new FakeFollowerStore();
    const venue2 = new FakeFollowerVenue();
    const follower2 = new DemoFollower(config, { ...deps, store: store2, venue: venue2 });
    store2.paperOrders.push(order1);
    store2.paperFills.set(order1.orderId, fill1);
    venue2.marketOrderQueue.push(new DemoNetworkError('timeout', true));
    await follower2.tick(T);

    const row2 = store2.demoOrders.get(order1.orderId)!;
    venue2.orderByClientIdMap.set(`XRPUSDT:${row2.clientOrderId}`, null);
    await follower2.tick(T + 2_000);
    expect(store2.demoOrders.get(order1.orderId)!.status).toBe('unknown');

    await follower2.tick(T + 30_000);
    expect(store2.demoOrders.get(order1.orderId)!.status).toBe('rejected');
    expect(store2.demoOrders.get(order1.orderId)!.reason).toBe('not_placed');
    expect(venue2.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);
  });

  it('12. Unknown outcome while new paper orders wait', async () => {
    const btcOrder: TraderOrderRecord = {
      orderId: '55555555-5555-4555-8555-555555555555',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-rule',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: 0.005,
      status: 'filled',
      positionId: '66666666-6666-4666-8666-666666666666',
      signalBarT: T - 60_000,
      replacesOrderId: null,
      reason: 'signal',
      createdAt: T + 10,
      expiresAt: null,
      closedAt: T + 10,
      closeReason: 'filled',
    };
    const btcFill: TraderFillRecord = {
      fillId: 'fill-btc',
      orderId: btcOrder.orderId,
      book: 'control',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 60000,
      qty: 0.005,
      fee: 0.04,
      liquidity: 'taker',
      t: T + 10,
      bid: 59990,
      ask: 60010,
    };

    store.paperOrders.push(basePaperOrder, btcOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    store.paperFills.set(btcOrder.orderId, btcFill);

    venue.marketOrderQueue.push(new DemoNetworkError('timeout', true));

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    // First row is unknown; BTC order should NOT have been inserted
    expect(store.demoOrders.has(btcOrder.orderId)).toBe(false);

    // After first resolves (at T + 35_000, past BTC lag limit of 30_000)
    const xrpRow = store.demoOrders.get(basePaperOrder.orderId)!;
    venue.orderByClientIdMap.set(`XRPUSDT:${xrpRow.clientOrderId}`, {
      orderId: 901,
      clientOrderId: xrpRow.clientOrderId,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });

    await follower.tick(T + 35_000);
    // XRP is now filled, BTC is planned and skipped as stale
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('filled');
    const btcRow = store.demoOrders.get(btcOrder.orderId)!;
    expect(btcRow).toBeDefined();
    expect(btcRow.status).toBe('skipped');
    expect(btcRow.reason).toBe('stale');
  });

  it('13. A 5xx, DemoExecutionError error codes, isDefiniteRefusal', async () => {
    expect(isDefiniteRefusal(new DemoExecutionError('insufficient', 400, -2019))).toBe(true);
    expect(isDefiniteRefusal(new DemoExecutionError('reduce only rejected', 400, -2022))).toBe(true);

    expect(isDefiniteRefusal(new DemoExecutionError('x', 502, null))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('err', 500, -1000))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('err', 408, -1007))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('err', 400, -1007))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('err', 400, -1000))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('err', 400, -1001))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('err', 400, -1006))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('err', 400, -1008))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('err', 400, null))).toBe(false);
    expect(isDefiniteRefusal(new DemoNetworkError('net', false))).toBe(false);
    expect(isDefiniteRefusal(new Error('plain error'))).toBe(false);

    // Each non-definite error treated as unknown
    const testErrors = [
      new DemoExecutionError('x', 502, null),
      new DemoExecutionError('err', 500, -1000),
      new DemoExecutionError('err', 408, -1007),
      new DemoExecutionError('err', 400, -1007),
    ];

    for (let i = 0; i < testErrors.length; i++) {
      const s = new FakeFollowerStore();
      const v = new FakeFollowerVenue();
      const f = new DemoFollower(config, { ...deps, store: s, venue: v });
      s.paperOrders.push(basePaperOrder);
      s.paperFills.set(basePaperOrder.orderId, basePaperFill);
      v.marketOrderQueue.push(testErrors[i]);

      await f.tick(T);
      const row = s.demoOrders.get(basePaperOrder.orderId)!;
      expect(row.status).toBe('unknown');
    }
  });

  it('14. A venue refusal of an entry', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push(new DemoExecutionError('Margin is insufficient.', 400, -2019));

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('rejected');
    expect(row.reason).toBe('venue_refused');
    expect(row.venueCode).toBe(-2019);

    const audit = store.auditRows.filter((a) => a.kind === 'demo_order');
    expect(audit.length).toBe(1);

    // No retry on later ticks
    await follower.tick(T + 35_000);
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);
  });

  it('15. A venue refusal of an exit (-2022)', async () => {
    // Setup test 1 fill first
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push({
      orderId: 101,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    // Now exit order
    const exitT = T + 1_000;
    const exitOrder: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: '77777777-7777-4777-8777-777777777777',
      role: 'exit',
      side: 'sell',
      createdAt: exitT,
    };
    const exitFill: TraderFillRecord = {
      ...basePaperFill,
      orderId: exitOrder.orderId,
      side: 'sell',
      t: exitT,
    };
    store.paperOrders.push(exitOrder);
    store.paperFills.set(exitOrder.orderId, exitFill);

    // Send fails with -2022
    venue.marketOrderQueue.push(new DemoExecutionError('ReduceOnly rejected', 400, -2022));
    await follower.tick(exitT);

    const exitRow = store.demoOrders.get(exitOrder.orderId)!;
    expect(exitRow.status).toBe('pending');
    expect(exitRow.venueCode).toBe(-2022);
    expect(exitRow.attempts).toBe(1);

    // No send before +30_000
    await follower.tick(exitT + 10_000);
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(2); // 1 entry + 1 exit

    // At +30_000: query answers null, sent again (attempts 2)
    venue.orderByClientIdMap.set(`XRPUSDT:${exitRow.clientOrderId}`, null);
    venue.marketOrderQueue.push(new DemoExecutionError('ReduceOnly rejected', 400, -2022));
    await follower.tick(exitT + 30_000);
    expect(store.demoOrders.get(exitOrder.orderId)!.attempts).toBe(2);

    // At +60_000: query answers null, sent again (attempts 3)
    venue.marketOrderQueue.push(new DemoExecutionError('ReduceOnly rejected', 400, -2022));
    await follower.tick(exitT + 60_000);
    expect(store.demoOrders.get(exitOrder.orderId)!.attempts).toBe(3);

    // At +90_000: with maxAttempts: 3, nothing is sent and follower halts with exit_failed
    await follower.tick(exitT + 90_000);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('exit_failed');
  });

  it('16. A partial exit', async () => {
    // Setup entry
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push({
      orderId: 101,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    // Exit partially filled: EXPIRED with 100 executed
    const exitT = T + 10_000;
    const exitOrder: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: '88888888-8888-4888-8888-888888888888',
      role: 'exit',
      side: 'sell',
      createdAt: exitT,
    };
    const exitFill: TraderFillRecord = {
      ...basePaperFill,
      orderId: exitOrder.orderId,
      side: 'sell',
      t: exitT,
    };
    store.paperOrders.push(exitOrder);
    store.paperFills.set(exitOrder.orderId, exitFill);

    venue.marketOrderQueue.push({
      orderId: 102,
      clientOrderId: 'td-88888888888848888888888888888888',
      symbol: 'XRPUSDT',
      status: 'EXPIRED',
      side: 'SELL',
      origQty: 195.3,
      executedQty: 100,
      avgPrice: 0.515,
      reduceOnly: true,
      updateTime: exitT + 10,
    });

    await follower.tick(exitT);
    const exitRow = store.demoOrders.get(exitOrder.orderId)!;
    expect(exitRow.status).toBe('partial');
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('exit_partial');

    const held = await store.sumDemoPositions();
    expect(held).toEqual([{ symbol: 'XRPUSDT', qty: 95.3 }]);
  });

  it('16b. The venue\'s real answer', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    // marketOrder answers FILLED with avgPrice: 0
    venue.marketOrderQueue.push({
      orderId: 201,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: T + 10,
    });
    // orderByClientId in same tick answers with avgPrice: 0.5123
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', {
      orderId: 201,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('filled');
    expect(row.avgPrice).toBe(0.5123);
    expect(store.auditRows.filter((a) => a.kind === 'demo_order').length).toBe(1);

    // Now test failure/null branch: query fails
    const store2 = new FakeFollowerStore();
    const venue2 = new FakeFollowerVenue();
    const follower2 = new DemoFollower(config, { ...deps, store: store2, venue: venue2 });
    store2.paperOrders.push(basePaperOrder);
    store2.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue2.marketOrderQueue.push({
      orderId: 202,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: T + 10,
    });
    // orderByClientId fails
    venue2.orderByClientIdMap.set(
      'XRPUSDT:td-11111111111141118111111111111111',
      new DemoNetworkError('timeout', true)
    );

    await follower2.tick(T);
    const row2 = store2.demoOrders.get(basePaperOrder.orderId)!;
    expect(row2.status).toBe('unknown');

    // 2 s later, next query finishes it
    venue2.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', {
      orderId: 202,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });
    await follower2.tick(T + 2_000);
    expect(store2.demoOrders.get(basePaperOrder.orderId)!.status).toBe('filled');
    expect(venue2.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);
  });

  it('17. An order still working', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    venue.marketOrderQueue.push({
      orderId: 301,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'NEW',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 0,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: T,
    });

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('unknown');
    expect(row.venueOrderId).toBe(301);

    // 2 s later: query answers PARTIALLY_FILLED
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', {
      orderId: 301,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'PARTIALLY_FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 50,
      avgPrice: 0.512,
      reduceOnly: false,
      updateTime: T + 2000,
    });
    await follower.tick(T + 2_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('unknown');

    // Later: query answers FILLED
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', {
      orderId: 301,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5125,
      reduceOnly: false,
      updateTime: T + 5000,
    });
    await follower.tick(T + 5_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('filled');
  });

  it('17b. A fill the query reports without a price', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    venue.marketOrderQueue.push(new DemoNetworkError('timeout', true));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    // Query answers FILLED with avgPrice: 0
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', {
      orderId: 302,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: T + 2000,
    });

    // tick does not reject, row stays unknown
    await expect(follower.tick(T + 2_000)).resolves.toBeUndefined();
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('unknown');

    // Later query with avgPrice finishes it
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', {
      orderId: 302,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 4000,
    });
    await follower.tick(T + 4_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('filled');
  });

  it('18. Give up on age', async () => {
    const row: TraderDemoOrderRecord = {
      paperOrderId: basePaperOrder.orderId,
      paperPositionId: basePaperOrder.positionId!,
      book: DEMO_BOOK,
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-11111111111141118111111111111111',
      paperQty: 195.3,
      paperPrice: 0.512,
      paperT: T - 121_000,
      qty: 195.3,
      reduceOnly: false,
      status: 'unknown',
      reason: null,
      venueCode: null,
      venueOrderId: null,
      venueStatus: null,
      executedQty: null,
      avgPrice: null,
      commission: null,
      venueBid: null,
      venueAsk: null,
      attempts: 1,
      claimedBy: deps.instanceId,
      claimedAt: T - 121_000,
      sentAt: T - 121_000,
      venueT: null,
      late: false,
      createdAt: T - 121_000,
      updatedAt: T - 121_000,
    };
    store.demoOrders.set(row.paperOrderId, row);
    venue.orderByClientIdMap.set(`XRPUSDT:${row.clientOrderId}`, new Error('venue error'));

    // Row created 121s ago, unresolvedHaltMs = 120_000 -> halts unresolved_order
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('unresolved_order');

    // Reset and test 119s: does not halt
    store.state.halted = false;
    store.state.haltReason = null;
    row.createdAt = T - 119_000;
    row.sentAt = T - 119_000;
    const follower2 = new DemoFollower(config, deps);
    await follower2.tick(T);
    expect(store.state.halted).toBe(false);

    // 121s old row with changedAt 10s ago (unhalt): does not halt
    row.createdAt = T - 121_000;
    row.sentAt = T - 121_000;
    store.state.changedAt = T - 10_000;
    await follower2.tick(T);
    expect(store.state.halted).toBe(false);

    // Halts 121s after changedAt
    await follower2.tick(T - 10_000 + 121_000);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('unresolved_order');
  });

  it('19. A crash between the insert and the send', async () => {
    // Stale claimed row (61s ago, attempts: 0, sentAt: null)
    const deadInstance = 'inst-dead-99';
    const exitRow: TraderDemoOrderRecord = {
      paperOrderId: '99999999-9999-4999-8999-999999999999',
      paperPositionId: 'pos-1',
      book: DEMO_BOOK,
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'sell',
      role: 'exit',
      clientOrderId: 'td-99999999999949998999999999999999',
      paperQty: 195.3,
      paperPrice: 0.512,
      paperT: T - 61_000,
      qty: 195.3,
      reduceOnly: true,
      status: 'pending',
      reason: null,
      venueCode: null,
      venueOrderId: null,
      venueStatus: null,
      executedQty: null,
      avgPrice: null,
      commission: null,
      venueBid: null,
      venueAsk: null,
      attempts: 0,
      claimedBy: deadInstance,
      claimedAt: T - 61_000,
      sentAt: null,
      venueT: null,
      late: false,
      createdAt: T - 61_000,
      updatedAt: T - 61_000,
    };
    store.demoOrders.set(exitRow.paperOrderId, { ...exitRow });

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    // Exit is claimed and sent
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);
    expect(venue.calls.filter((c) => c.method === 'orderByClientId').length).toBe(0);

    // Entry row older than lag: claimed and recorded rejected not_placed
    const entryRow: TraderDemoOrderRecord = {
      ...exitRow,
      paperOrderId: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      role: 'entry',
      side: 'buy',
      paperT: T - 61_000,
      clientOrderId: 'td-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
      status: 'pending',
      attempts: 0,
      sentAt: null,
      claimedBy: deadInstance,
      claimedAt: T - 61_000,
    };
    const store2 = new FakeFollowerStore();
    const venue2 = new FakeFollowerVenue();
    store2.demoOrders.set(entryRow.paperOrderId, { ...entryRow });

    const follower2 = new DemoFollower(config, { ...deps, store: store2, venue: venue2 });
    await follower2.tick(T);

    expect(venue2.calls.filter((c) => c.method === 'marketOrder').length).toBe(0);
    const updatedEntry = store2.demoOrders.get(entryRow.paperOrderId)!;
    expect(updatedEntry.status).toBe('rejected');
    expect(updatedEntry.reason).toBe('not_placed');

    // Rows claimed only 10s ago are left alone
    entryRow.claimedAt = T - 10_000;
    entryRow.status = 'pending';
    const store3 = new FakeFollowerStore();
    const venue3 = new FakeFollowerVenue();
    store3.demoOrders.set(entryRow.paperOrderId, { ...entryRow });
    const follower3 = new DemoFollower(config, { ...deps, store: store3, venue: venue3 });
    await follower3.tick(T);
    expect(venue3.calls.filter((c) => c.method === 'marketOrder').length).toBe(0);
    expect(store3.demoOrders.get(entryRow.paperOrderId)!.status).toBe('pending');
  });

  it('19b. After an operator\'s unhalt (THE test of the sentAt rule)', async () => {
    // Store holds unknown entry row with attempts: 0, sentAt 300s ago, paper fill 300s ago, state.changedAt 1s ago
    const entryRow: TraderDemoOrderRecord = {
      paperOrderId: basePaperOrder.orderId,
      paperPositionId: basePaperOrder.positionId!,
      book: DEMO_BOOK,
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-11111111111141118111111111111111',
      paperQty: 195.3,
      paperPrice: 0.512,
      paperT: T - 300_000,
      qty: 195.3,
      reduceOnly: false,
      status: 'unknown',
      reason: null,
      venueCode: null,
      venueOrderId: null,
      venueStatus: null,
      executedQty: null,
      avgPrice: null,
      commission: null,
      venueBid: null,
      venueAsk: null,
      attempts: 0,
      claimedBy: null,
      claimedAt: null,
      sentAt: T - 300_000,
      venueT: null,
      late: false,
      createdAt: T - 300_000,
      updatedAt: T - 300_000,
    };
    store.demoOrders.set(entryRow.paperOrderId, { ...entryRow });
    store.state.changedAt = T - 1_000;

    // Run 1: venue knows it as FILLED
    venue.orderByClientIdMap.set(`XRPUSDT:${entryRow.clientOrderId}`, {
      orderId: 444,
      clientOrderId: entryRow.clientOrderId,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T - 299_000,
    });
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(venue.calls.filter((c) => c.method === 'orderByClientId').length).toBe(1);
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(0);
    expect(store.demoOrders.get(entryRow.paperOrderId)!.status).toBe('filled');

    // Run 2: query answers null -> past lag -> rejected with not_placed, no marketOrder
    const store2 = new FakeFollowerStore();
    const venue2 = new FakeFollowerVenue();
    store2.demoOrders.set(entryRow.paperOrderId, { ...entryRow });
    store2.state.changedAt = T - 1_000;
    venue2.orderByClientIdMap.set(`XRPUSDT:${entryRow.clientOrderId}`, null);

    const follower2 = new DemoFollower(config, { ...deps, store: store2, venue: venue2 });
    await follower2.tick(T);
    expect(venue2.calls.filter((c) => c.method === 'marketOrder').length).toBe(0);
    expect(store2.demoOrders.get(entryRow.paperOrderId)!.status).toBe('rejected');
    expect(store2.demoOrders.get(entryRow.paperOrderId)!.reason).toBe('not_placed');

    // Run 3: row is an EXIT and query answers null -> sent once with SAME client order id
    const store3 = new FakeFollowerStore();
    const venue3 = new FakeFollowerVenue();
    const exitRow: TraderDemoOrderRecord = {
      ...entryRow,
      role: 'exit',
      side: 'sell',
      reduceOnly: true,
      status: 'unknown',
    };
    store3.demoOrders.set(exitRow.paperOrderId, { ...exitRow });
    store3.state.changedAt = T - 1_000;
    venue3.orderByClientIdMap.set(`XRPUSDT:${exitRow.clientOrderId}`, null);
    venue3.marketOrderQueue.push({
      orderId: 555,
      clientOrderId: exitRow.clientOrderId,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'SELL',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: true,
      updateTime: T,
    });

    const follower3 = new DemoFollower(config, { ...deps, store: store3, venue: venue3 });
    await follower3.tick(T);
    const mCalls = venue3.calls.filter((c) => c.method === 'marketOrder');
    expect(mCalls.length).toBe(1);
    expect(mCalls[0].args).toEqual(expect.objectContaining({
      newClientOrderId: exitRow.clientOrderId,
    }));
  });

  it('20. A claim held by a live other instance', async () => {
    const row: TraderDemoOrderRecord = {
      paperOrderId: basePaperOrder.orderId,
      paperPositionId: basePaperOrder.positionId!,
      book: DEMO_BOOK,
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-11111111111141118111111111111111',
      paperQty: 195.3,
      paperPrice: 0.512,
      paperT: T - 10_000,
      qty: 195.3,
      reduceOnly: false,
      status: 'pending',
      reason: null,
      venueCode: null,
      venueOrderId: null,
      venueStatus: null,
      executedQty: null,
      avgPrice: null,
      commission: null,
      venueBid: null,
      venueAsk: null,
      attempts: 1,
      claimedBy: 'inst-other-live',
      claimedAt: T - 10_000,
      sentAt: T - 10_000,
      venueT: null,
      late: false,
      createdAt: T - 10_000,
      updatedAt: T - 10_000,
    };
    store.demoOrders.set(row.paperOrderId, row);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    // Live other instance (claimed 10s ago < claimStaleMs: 60s): not queried and not sent
    expect(venue.calls.filter((c) => c.method === 'orderByClientId').length).toBe(0);
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(0);

    // 61s after claim: queried, taken over with claimDemoSend, recorded filled without marketOrder
    venue.orderByClientIdMap.set(`XRPUSDT:${row.clientOrderId}`, {
      orderId: 601,
      clientOrderId: row.clientOrderId,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 50_000,
    });

    await follower.tick(T + 51_000);
    expect(venue.calls.filter((c) => c.method === 'orderByClientId').length).toBe(1);
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(0);
    const updated = store.demoOrders.get(row.paperOrderId)!;
    expect(updated.status).toBe('filled');
    expect(updated.claimedBy).toBe(deps.instanceId);
  });

  it('21. Two followers, one store, one venue, interleaved', async () => {
    // Run 20 times
    for (let i = 0; i < 20; i++) {
      const sharedStore = new FakeFollowerStore();
      const sharedVenue = new FakeFollowerVenue();
      const pOrder: TraderOrderRecord = {
        ...basePaperOrder,
        orderId: `bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbb${i.toString().padStart(4, '0')}`,
      };
      const pFill: TraderFillRecord = {
        ...basePaperFill,
        orderId: pOrder.orderId,
      };
      sharedStore.paperOrders.push(pOrder);
      sharedStore.paperFills.set(pOrder.orderId, pFill);

      const f1 = new DemoFollower(config, {
        ...deps,
        instanceId: 'inst-worker-1',
        store: sharedStore,
        venue: sharedVenue,
      });
      const f2 = new DemoFollower(config, {
        ...deps,
        instanceId: 'inst-worker-2',
        store: sharedStore,
        venue: sharedVenue,
      });

      await Promise.all([f1.tick(T), f2.tick(T)]);

      const marketCalls = sharedVenue.calls.filter((c) => c.method === 'marketOrder');
      expect(marketCalls.length).toBe(1);
      expect(sharedStore.demoOrders.size).toBe(1);
    }
  });

  it('22. recordDemoResult throws once after a FILLED answer', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    venue.marketOrderQueue.push({
      orderId: 888,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });

    store.throwOn('recordDemoResult', new Error('db failure'));

    const follower = new DemoFollower(config, deps);
    await expect(follower.tick(T)).rejects.toThrow('db failure');

    // On next tick after backoff: row still pending, attempts 1, queried by client order id, found FILLED and recorded
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', {
      orderId: 888,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });

    await follower.tick(T + 30_000);
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('filled');
    expect(venue.calls.filter((c) => c.method === 'marketOrder').length).toBe(1);
  });

  it('23. The plan reads', async () => {
    // Skipped entry: below min notional
    const smallOrder: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
      qty: 1, // 1 * 0.512 = 0.512 < minNotional 5
    };
    const smallFill: TraderFillRecord = {
      ...basePaperFill,
      orderId: smallOrder.orderId,
      qty: 1,
    };
    store.paperOrders.push(smallOrder);
    store.paperFills.set(smallOrder.orderId, smallFill);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row = store.demoOrders.get(smallOrder.orderId)!;
    expect(row.status).toBe('skipped');
    expect(row.reason).toBe('below_min_notional');
    expect(row.claimedBy).toBeNull();
    expect(store.auditRows.length).toBe(0);

    // Missing fill: gets NO row, logged once as demo_skip, not logged again on next tick
    const noFillOrder: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd',
    };
    store.paperOrders.push(noFillOrder);

    await follower.tick(T + 1_000);
    expect(store.demoOrders.has(noFillOrder.orderId)).toBe(false);
    const skipLogs1 = allLogs.filter((l) => l.event === 'demo_skip' && l.data?.paperOrderId === noFillOrder.orderId);
    expect(skipLogs1.length).toBe(1);

    await follower.tick(T + 2_000);
    const skipLogs2 = allLogs.filter((l) => l.event === 'demo_skip' && l.data?.paperOrderId === noFillOrder.orderId);
    expect(skipLogs2.length).toBe(1);
  });

  it('23b. An exit that cannot be planned', async () => {
    // After test 1's state: venue holds 195.3 XRPUSDT
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push({
      orderId: 101,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    // Paper exit whose fill is missing
    const exitOrder: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',
      role: 'exit',
      side: 'sell',
      createdAt: T + 1_000,
    };
    store.paperOrders.push(exitOrder);

    await follower.tick(T + 2_000);
    expect(store.demoOrders.has(exitOrder.orderId)).toBe(false);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('exit_not_planned');
    const haltAudit = store.auditRows.filter((a) => a.kind === 'demo_halt');
    expect(haltAudit.length).toBe(1);

    // The same exit when entry row is rejected (nothing held): no halt, logged once
    const store2 = new FakeFollowerStore();
    const venue2 = new FakeFollowerVenue();
    const rejEntry: TraderDemoOrderRecord = {
      ...store.demoOrders.get(basePaperOrder.orderId)!,
      status: 'rejected',
      executedQty: null,
    };
    store2.demoOrders.set(rejEntry.paperOrderId, rejEntry);
    store2.paperOrders.push(exitOrder);

    const follower2 = new DemoFollower(config, { ...deps, store: store2, venue: venue2 });
    await follower2.tick(T + 2_000);
    expect(store2.state.halted).toBe(false);
    expect(allLogs.some((l) => l.event === 'demo_skip' && l.data?.paperOrderId === exitOrder.orderId)).toBe(true);
  });

  it('23c. A dry run over a held position', async () => {
    // Store holds test 1 filled entry row
    const entryRow: TraderDemoOrderRecord = {
      paperOrderId: basePaperOrder.orderId,
      paperPositionId: basePaperOrder.positionId!,
      book: DEMO_BOOK,
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-11111111111141118111111111111111',
      paperQty: 195.3,
      paperPrice: 0.512,
      paperT: T,
      qty: 195.3,
      reduceOnly: false,
      status: 'filled',
      reason: null,
      venueCode: null,
      venueOrderId: 101,
      venueStatus: 'FILLED',
      executedQty: 195.3,
      avgPrice: 0.5123,
      commission: null,
      venueBid: 0.512,
      venueAsk: 0.5124,
      attempts: 1,
      claimedBy: deps.instanceId,
      claimedAt: T,
      sentAt: T,
      venueT: T + 10,
      late: false,
      createdAt: T,
      updatedAt: T,
    };
    store.demoOrders.set(entryRow.paperOrderId, entryRow);

    // Follower built with enabled: false
    const followerDry = new DemoFollower({ ...config, enabled: false }, deps);
    const exitOrder: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: 'ffffffff-ffff-4fff-8fff-ffffffffffff',
      role: 'exit',
      side: 'sell',
      createdAt: T + 10_000,
    };
    const exitFill: TraderFillRecord = {
      ...basePaperFill,
      orderId: exitOrder.orderId,
      side: 'sell',
      t: T + 10_000,
    };
    store.paperOrders.push(exitOrder);
    store.paperFills.set(exitOrder.orderId, exitFill);

    await followerDry.tick(T + 10_000);
    expect(store.demoOrders.has(exitOrder.orderId)).toBe(false);
    const skipCount1 = allLogs.filter((l) => l.event === 'demo_skip' && l.data?.paperOrderId === exitOrder.orderId).length;
    expect(skipCount1).toBe(1);

    await followerDry.tick(T + 11_000);
    const skipCount2 = allLogs.filter((l) => l.event === 'demo_skip' && l.data?.paperOrderId === exitOrder.orderId).length;
    expect(skipCount2).toBe(1);

    // Second follower with enabled: true sends exit, marked late if lag passed
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: 195.3, entryPrice: 0.5123, unrealizedProfit: 0 }];
    const followerLive = new DemoFollower({ ...config, enabled: true }, { ...deps, instanceId: 'inst-live-2' });
    venue.marketOrderQueue.push({
      orderId: 902,
      clientOrderId: 'td-ffffffffffff4fff8fffffffffffffff',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'SELL',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.513,
      reduceOnly: true,
      updateTime: T + 50_000,
    });

    // Tick at T + 50_000: now - fill.t = 40_000 > maxEntryLagMs (30_000) -> late: true
    await followerLive.tick(T + 50_000);
    const sentRow = store.demoOrders.get(exitOrder.orderId)!;
    expect(sentRow).toBeDefined();
    expect(sentRow.reduceOnly).toBe(true);
    expect(sentRow.qty).toBe(195.3);
    expect(sentRow.late).toBe(true);
  });

  it('24. Order of new rows', async () => {
    const oOlder: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: '00000000-0000-4000-8000-000000000001',
      createdAt: T - 10,
    };
    const fOlder: TraderFillRecord = {
      ...basePaperFill,
      orderId: oOlder.orderId,
      t: T - 10,
    };
    const oNewer: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: '00000000-0000-4000-8000-000000000002',
      createdAt: T,
    };
    const fNewer: TraderFillRecord = {
      ...basePaperFill,
      orderId: oNewer.orderId,
      t: T,
    };

    // Paper orders delivered in reverse order
    store.paperOrders.push(oNewer, oOlder);
    store.paperFills.set(oOlder.orderId, fOlder);
    store.paperFills.set(oNewer.orderId, fNewer);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const insertCalls = store.calls.filter((c) => c.method === 'insertDemoOrder');
    expect((insertCalls[0].args as TraderDemoOrderRecord).paperOrderId).toBe(oOlder.orderId);
  });

  it('25. The settle time', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    venue.marketOrderQueue.push({
      orderId: 101,
      clientOrderId: 'td-11111111111141118111111111111111',
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5123,
      reduceOnly: false,
      updateTime: T + 10,
    });

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    // After send at T, reconcile due at T + 1_000 does not run
    const reconcilesBefore = store.calls.filter((c) => c.method === 'recordDemoReconcile').length;
    await follower.tick(T + 1_000);
    const reconcilesMid = store.calls.filter((c) => c.method === 'recordDemoReconcile').length;
    expect(reconcilesMid).toBe(reconcilesBefore);

    // Runs at T + 5_000 (settleMs: 5_000)
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: 195.3, entryPrice: 0.5123, unrealizedProfit: 0 }];
    follower['lastReconcileAt'] = 0; // ensure interval passed
    await follower.tick(T + 5_000);
    const reconcilesAfter = store.calls.filter((c) => c.method === 'recordDemoReconcile').length;
    expect(reconcilesAfter).toBe(reconcilesBefore + 1);
  });

  it('26. Commissions', async () => {
    const row1: TraderDemoOrderRecord = {
      paperOrderId: '11111111-1111-4111-8111-111111111111',
      paperPositionId: 'p-1',
      book: DEMO_BOOK,
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-1',
      paperQty: 100,
      paperPrice: 0.5,
      paperT: T,
      qty: 100,
      reduceOnly: false,
      status: 'filled',
      reason: null,
      venueCode: null,
      venueOrderId: 1001,
      venueStatus: 'FILLED',
      executedQty: 100,
      avgPrice: 0.5,
      commission: null,
      venueBid: null,
      venueAsk: null,
      attempts: 1,
      claimedBy: null,
      claimedAt: null,
      sentAt: T,
      venueT: T,
      late: false,
      createdAt: T,
      updatedAt: T,
    };
    store.demoOrders.set(row1.paperOrderId, { ...row1 });
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: 100, entryPrice: 0.5, unrealizedProfit: 0 }];

    venue.orderTradesMap.set(1001, [
      {
        id: 1,
        orderId: 1001,
        symbol: 'XRPUSDT',
        side: 'BUY',
        price: 0.5,
        qty: 50,
        realizedPnl: 0,
        commission: 0.05,
        commissionAsset: 'USDT',
        time: T,
      },
      {
        id: 2,
        orderId: 1001,
        symbol: 'XRPUSDT',
        side: 'BUY',
        price: 0.5,
        qty: 50,
        realizedPnl: 0,
        commission: 0.01,
        commissionAsset: 'USDT',
        time: T,
      },
    ]);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(store.demoOrders.get(row1.paperOrderId)!.commission).toBeCloseTo(0.06);

    // BNB trades: nothing stored
    const row2: TraderDemoOrderRecord = {
      ...row1,
      paperOrderId: '22222222-2222-4222-8222-222222222222',
      venueOrderId: 1002,
    };
    store.demoOrders.set(row2.paperOrderId, { ...row2 });
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: 200, entryPrice: 0.5, unrealizedProfit: 0 }];
    venue.orderTradesMap.set(1002, [
      {
        id: 3,
        orderId: 1002,
        symbol: 'XRPUSDT',
        side: 'BUY',
        price: 0.5,
        qty: 50,
        realizedPnl: 0,
        commission: 0.001,
        commissionAsset: 'BNB',
        time: T,
      },
    ]);
    await follower.tick(T);
    expect(store.demoOrders.get(row2.paperOrderId)!.commission).toBeNull();

    // At most 2 orderTrades calls per tick with five rows waiting
    const store5 = new FakeFollowerStore();
    const venue5 = new FakeFollowerVenue();
    venue5.positions = [{ symbol: 'XRPUSDT', positionAmt: 500, entryPrice: 0.5, unrealizedProfit: 0 }];
    for (let i = 1; i <= 5; i++) {
      const r: TraderDemoOrderRecord = {
        ...row1,
        paperOrderId: `00000000-0000-4000-8000-${i.toString().padStart(12, '0')}`,
        venueOrderId: 2000 + i,
      };
      store5.demoOrders.set(r.paperOrderId, { ...r });
    }
    const follower5 = new DemoFollower(config, { ...deps, store: store5, venue: venue5 });
    await follower5.tick(T);
    expect(venue5.calls.filter((c) => c.method === 'orderTrades').length).toBe(2);
  });

  it('27. tick(NaN) and constructor validation', async () => {
    const follower = new DemoFollower(config, deps);
    await expect(follower.tick(NaN)).rejects.toThrow(RangeError);
    expect(store.calls.length).toBe(0);

    expect(() => new DemoFollower({ ...config, claimStaleMs: 0 }, deps)).toThrow(RangeError);
    expect(() => new DemoFollower({ ...config, maxAttempts: 0 }, deps)).toThrow(RangeError);
    expect(() => new DemoFollower({ ...config, maxAttempts: 1.5 }, deps)).toThrow(RangeError);
    expect(() => new DemoFollower(config, { ...deps, instanceId: 'abc' })).toThrow(RangeError);
  });

  it('28. No log call ever receives apiKey, secret or signature', () => {
    // Verified by afterEach over every log in the suite
    expect(allLogs.length).toBeGreaterThan(0);
  });

  // Main session review 2026-11-16.

  it('29. A venue code that is not a whole number is not a refusal: the outcome is unknown', async () => {
    expect(isDefiniteRefusal(new DemoExecutionError('odd', 400, Number.NaN))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('odd', 400, -2019.5))).toBe(false);
    expect(isDefiniteRefusal(new DemoExecutionError('odd', 400, undefined as unknown as null))).toBe(false);
    for (const status of [400, 401, 403, 418, 429, 499]) {
      expect(isDefiniteRefusal(new DemoExecutionError('refused', status, -2019)), String(status)).toBe(true);
    }
    for (const status of [200, 399, 408, 500, 503]) {
      expect(isDefiniteRefusal(new DemoExecutionError('other', status, -2019)), String(status)).toBe(false);
    }

    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push(new DemoExecutionError('odd', 400, Number.NaN));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('unknown');
    expect(row.venueCode).toBeNull();
    expect(venue.calls.filter((c) => c.method === 'marketOrder')).toHaveLength(1);
  });

  it('30. A halt closes the gate again: after an unhalt nothing is planned before a fresh reconcile passes', async () => {
    const follower = new DemoFollower(config, deps);
    // The gate passes on a flat venue.
    await follower.tick(T);
    expect(store.state.lastReconcileOk).toBe(true);

    // An operator halts. Meanwhile the venue gets a position nobody expects.
    store.state.halted = true;
    store.state.haltReason = 'operator';
    store.state.haltedAt = T + 1_000;
    await follower.tick(T + 2_000);
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];

    // The operator unhalts, and a fresh paper entry is waiting.
    store.state.halted = false;
    store.state.haltReason = null;
    store.state.haltedAt = null;
    store.state.changedAt = T + 10_000;
    const freshOrder = { ...basePaperOrder, createdAt: T + 10_000, closedAt: T + 10_000 };
    store.paperOrders.push(freshOrder);
    store.paperFills.set(freshOrder.orderId, { ...basePaperFill, t: T + 10_000 });

    // First tick after the unhalt, well before the next minute's reconcile would be due: the gate
    // runs a reconcile at once, sees the mismatch, and plans nothing.
    await follower.tick(T + 10_500);
    expect(store.demoOrders.size).toBe(0);
    expect(venue.calls.filter((c) => c.method === 'marketOrder')).toHaveLength(0);
    expect(store.state.lastReconcileOk).toBe(false);
    expect(store.state.halted).toBe(false);

    // The recheck one settle time later halts.
    await follower.tick(T + 15_500);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('position_mismatch');
    expect(store.demoOrders.size).toBe(0);
    expect(venue.calls.filter((c) => c.method === 'marketOrder')).toHaveLength(0);
  });

  it('30b. After an unhalt over a matching venue the gate passes and the waiting entry is sent', async () => {
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    store.state.halted = true;
    await follower.tick(T + 2_000);
    store.state.halted = false;
    store.state.changedAt = T + 10_000;
    const freshOrder = { ...basePaperOrder, createdAt: T + 10_000, closedAt: T + 10_000 };
    store.paperOrders.push(freshOrder);
    store.paperFills.set(freshOrder.orderId, { ...basePaperFill, t: T + 10_000 });

    await follower.tick(T + 10_500);
    expect(venue.calls.filter((c) => c.method === 'marketOrder')).toHaveLength(1);
    expect(store.demoOrders.get(freshOrder.orderId)!.status).toBe('filled');
  });

  it('31. A store error while saving a commission rejects the tick, a venue error there does not', async () => {
    const follower = new DemoFollower(config, deps);
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: 195.3, entryPrice: 0.5123, unrealizedProfit: 0 }];
    venue.orderTradesMap.set(99999, new Error('venue down'));
    // The gate needs a flat venue first, so the position appears with the fill.
    venue.positions = [];
    await follower.tick(T + 1_000);
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('filled');
    expect(row.commission).toBeNull();
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: 195.3, entryPrice: 0.5123, unrealizedProfit: 0 }];

    // A venue error: logged, the tick resolves.
    await expect(follower.tick(T + 10_000)).resolves.toBeUndefined();
    expect(store.demoOrders.get(basePaperOrder.orderId)!.commission).toBeNull();

    // A store error: the tick rejects.
    venue.orderTradesMap.set(99999, [
      {
        id: 1,
        orderId: 99999,
        symbol: 'XRPUSDT',
        side: 'BUY',
        price: 0.5123,
        qty: 195.3,
        realizedPnl: 0,
        commission: 0.04,
        commissionAsset: 'USDT',
        time: T,
      },
    ]);
    store.throwOn('setDemoCommission');
    await expect(follower.tick(T + 11_000)).rejects.toThrow('simulated store failure');
    // And the next tick stores it.
    await follower.tick(T + 12_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.commission).toBeCloseTo(0.04, 10);
  });

  /** A demo row of the base paper entry, as the follower would have stored it. */
  function openRow(over: Partial<TraderDemoOrderRecord> = {}): TraderDemoOrderRecord {
    return {
      paperOrderId: basePaperOrder.orderId,
      paperPositionId: basePaperOrder.positionId!,
      book: DEMO_BOOK,
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-11111111111141118111111111111111',
      paperQty: 195.3,
      paperPrice: 0.512,
      paperT: T,
      qty: 195.3,
      reduceOnly: false,
      status: 'pending',
      reason: null,
      venueCode: null,
      venueOrderId: null,
      venueStatus: null,
      executedQty: null,
      avgPrice: null,
      commission: null,
      venueBid: null,
      venueAsk: null,
      attempts: 0,
      claimedBy: null,
      claimedAt: null,
      sentAt: null,
      venueT: null,
      late: false,
      createdAt: T,
      updatedAt: T,
      ...over,
    };
  }

  const venueCalls = (v: FakeFollowerVenue, method: string) => v.calls.filter((c) => c.method === method).length;
  const storeCalls = (s: FakeFollowerStore, method: string) => s.calls.filter((c) => c.method === method).length;

  it('32. A row whose backoff has passed is left alone while another instance holds a live claim', async () => {
    // Sent 40 s ago (the 30 s backoff is over), claimed 10 s ago by another instance.
    store.demoOrders.set(
      basePaperOrder.orderId,
      openRow({ role: 'exit', side: 'sell', reduceOnly: true, attempts: 1, sentAt: T - 40_000, claimedBy: 'inst-other-9', claimedAt: T - 10_000 })
    );
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    expect(venueCalls(venue, 'orderByClientId')).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(storeCalls(store, 'claimDemoSend')).toBe(0);

    // The same for an unknown row that would otherwise be queried after 2 s.
    const store2 = new FakeFollowerStore();
    const venue2 = new FakeFollowerVenue();
    store2.demoOrders.set(
      basePaperOrder.orderId,
      openRow({ status: 'unknown', attempts: 1, sentAt: T - 10_000, claimedBy: 'inst-other-9', claimedAt: T - 10_000 })
    );
    await new DemoFollower(config, { ...deps, store: store2, venue: venue2 }).tick(T);
    expect(venueCalls(venue2, 'orderByClientId')).toBe(0);
    expect(venueCalls(venue2, 'marketOrder')).toBe(0);
  });

  it('33. No new row is planned while an earlier row is open', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push(new DemoNetworkError('timed out', true));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('unknown');

    // A second, fresh paper entry on another coin arrives while the first is unknown.
    const second: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: '33333333-3333-4333-8333-333333333333',
      positionId: '44444444-4444-4444-8444-444444444444',
      symbol: 'BTCUSDT',
      qty: 0.002,
      createdAt: T + 1_200,
      closedAt: T + 1_200,
    };
    store.paperOrders.push(second);
    store.paperFills.set(second.orderId, {
      ...basePaperFill,
      fillId: 'fill-002',
      orderId: second.orderId,
      symbol: 'BTCUSDT',
      price: 76_000,
      qty: 0.002,
      t: T + 1_200,
    });
    // 500 ms later: the first row is not even queried yet (2 s), and the second must wait.
    await follower.tick(T + 1_500);
    expect(store.demoOrders.has(second.orderId)).toBe(false);
    expect(storeCalls(store, 'listPaperOrders')).toBe(1);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('34. A dry run never halts on a mismatch, however often it is seen', async () => {
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    const follower = new DemoFollower({ ...config, enabled: false }, deps);
    for (const dt of [0, 5_000, 60_000, 65_000, 120_000, 125_000]) {
      await follower.tick(T + dt);
    }
    expect(storeCalls(store, 'haltDemo')).toBe(0);
    expect(store.state.halted).toBe(false);
    expect(store.state.lastReconcileOk).toBe(false);
    expect(storeCalls(store, 'recordDemoReconcile')).toBeGreaterThanOrEqual(3);
  });

  it('35. A dry run sends no open row, not even one that was never sent', async () => {
    store.demoOrders.set(basePaperOrder.orderId, openRow({ role: 'exit', side: 'sell', reduceOnly: true }));
    const follower = new DemoFollower({ ...config, enabled: false }, deps);
    await follower.tick(T + 1_000);
    await follower.tick(T + 61_000);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(storeCalls(store, 'claimDemoSend')).toBe(0);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('pending');
  });

  it('36. A new row whose claim is refused is not sent', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    const realClaim = store.claimDemoSend.bind(store);
    let refused = 0;
    store.claimDemoSend = async (q) => {
      if (refused === 0) {
        refused += 1;
        store.calls.push({ method: 'claimDemoSend', args: q });
        return null;
      }
      return realClaim(q);
    };
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('pending');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(venueCalls(venue, 'bookTicker')).toBe(0);
  });

  it('37. No reconcile inside the settle time after a send, even when the minute is up', async () => {
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    expect(venueCalls(venue, 'openPositions')).toBe(1);

    // A paper entry is sent 59 s later, one second before the next reconcile is due.
    const order = { ...basePaperOrder, createdAt: T + 58_500, closedAt: T + 58_500 };
    store.paperOrders.push(order);
    store.paperFills.set(order.orderId, { ...basePaperFill, t: T + 58_500 });
    await follower.tick(T + 59_000);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: 195.3, entryPrice: 0.5123, unrealizedProfit: 0 }];

    // The minute is up, the send is 1 s old: no reconcile.
    await follower.tick(T + 60_000);
    expect(venueCalls(venue, 'openPositions')).toBe(1);
    await follower.tick(T + 63_999);
    expect(venueCalls(venue, 'openPositions')).toBe(1);
    // 5 s after the send it runs.
    await follower.tick(T + 64_000);
    expect(venueCalls(venue, 'openPositions')).toBe(2);
    expect(store.state.lastReconcileOk).toBe(true);
  });

  it('38. A row that was never sent is not halted for its age', async () => {
    // Inserted 10 minutes ago, never sent, held by a live claim of another instance.
    store.demoOrders.set(
      basePaperOrder.orderId,
      openRow({
        role: 'exit',
        side: 'sell',
        reduceOnly: true,
        createdAt: T - 600_000,
        claimedBy: 'inst-other-9',
        claimedAt: T - 10_000,
      })
    );
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    expect(storeCalls(store, 'haltDemo')).toBe(0);
    expect(store.state.halted).toBe(false);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  // Opus review of the loop, 2026-11-16.

  const EXIT_ID = '55555555-5555-4555-8555-555555555555';
  const EXIT_CLIENT_ID = 'td-55555555555545558555555555555555';
  const XRP_HELD: DemoPosition = { symbol: 'XRPUSDT', positionAmt: 195.3, entryPrice: 0.5123, unrealizedProfit: 0 };

  /** The follower's rows and the venue both hold 195.3 XRPUSDT from the base paper entry. */
  function seedHeldEntry(s: FakeFollowerStore = store, v: FakeFollowerVenue = venue): void {
    s.paperOrders.push(basePaperOrder);
    s.paperFills.set(basePaperOrder.orderId, basePaperFill);
    s.demoOrders.set(
      basePaperOrder.orderId,
      openRow({
        status: 'filled',
        attempts: 1,
        claimedBy: 'inst-test-01',
        claimedAt: T,
        sentAt: T,
        venueOrderId: 99999,
        venueStatus: 'FILLED',
        executedQty: 195.3,
        avgPrice: 0.5123,
        commission: 0.04,
      })
    );
    v.positions = [XRP_HELD];
  }

  /** The paper exit of the base position, filled at `t`. */
  function addPaperExit(t: number, s: FakeFollowerStore = store): void {
    s.paperOrders.push({ ...basePaperOrder, orderId: EXIT_ID, role: 'exit', side: 'sell', createdAt: t, closedAt: t });
    s.paperFills.set(EXIT_ID, { ...basePaperFill, fillId: 'fill-exit', orderId: EXIT_ID, side: 'sell', t });
  }

  function exitRow(over: Partial<TraderDemoOrderRecord> = {}): TraderDemoOrderRecord {
    return openRow({
      paperOrderId: EXIT_ID,
      clientOrderId: EXIT_CLIENT_ID,
      role: 'exit',
      side: 'sell',
      reduceOnly: true,
      claimedBy: 'inst-test-01',
      ...over,
    });
  }

  function venueOrder(over: Partial<DemoOrderResult> = {}): DemoOrderResult {
    return {
      orderId: 777,
      clientOrderId: EXIT_CLIENT_ID,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      side: 'SELL',
      origQty: 195.3,
      executedQty: 195.3,
      avgPrice: 0.5125,
      reduceOnly: true,
      updateTime: T,
      ...over,
    };
  }

  const secondEntry: TraderOrderRecord = {
    ...basePaperOrder,
    orderId: '33333333-3333-4333-8333-333333333333',
    positionId: '44444444-4444-4444-8444-444444444444',
    symbol: 'BTCUSDT',
    qty: 0.002,
  };
  function addSecondEntry(t: number, s: FakeFollowerStore = store): void {
    s.paperOrders.push({ ...secondEntry, createdAt: t, closedAt: t });
    s.paperFills.set(secondEntry.orderId, {
      ...basePaperFill,
      fillId: 'fill-btc',
      orderId: secondEntry.orderId,
      symbol: 'BTCUSDT',
      price: 76_000,
      qty: 0.002,
      t,
    });
  }

  function requestFlatten(t: number, s: FakeFollowerStore = store): void {
    s.state.halted = true;
    s.state.haltReason = 'flatten';
    s.state.flattenRequestedAt = t;
    s.state.flattenRequestedBy = 'owner';
    s.state.flattenHandledAt = null;
    s.state.flattenResult = null;
  }

  it('39. An exit the venue accepted and ended without a fill is never sent again: the row ends and the follower halts', async () => {
    seedHeldEntry();
    addPaperExit(T + 57_600_000);
    venue.marketOrderQueue.push(venueOrder({ status: 'EXPIRED', executedQty: 0, avgPrice: 0 }));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 57_601_000);

    const row = store.demoOrders.get(EXIT_ID)!;
    expect(row.status).toBe('rejected');
    expect(row.reason).toBe('no_fill');
    expect(row.venueOrderId).toBe(777);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('exit_failed');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);

    // An unhalt does not bring a second order under the same client order id.
    store.state.halted = false;
    store.state.changedAt = T + 57_700_000;
    await follower.tick(T + 57_700_000);
    await follower.tick(T + 57_760_000);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('40. An exit the query reports as ended without a fill is not sent again, inside the backoff or after it', async () => {
    for (const [status, sentAgo] of [
      ['pending', 40_000],
      ['unknown', 5_000],
      ['unknown', 40_000],
    ] as const) {
      const s = new FakeFollowerStore();
      const v = new FakeFollowerVenue();
      seedHeldEntry(s, v);
      addPaperExit(T + 100_000, s);
      s.demoOrders.set(EXIT_ID, exitRow({ status, attempts: 1, sentAt: T + 100_000, createdAt: T + 100_000, claimedAt: T + 100_000 }));
      v.orderByClientIdMap.set(`XRPUSDT:${EXIT_CLIENT_ID}`, venueOrder({ status: 'EXPIRED', executedQty: 0, avgPrice: 0 }));
      const f = new DemoFollower(config, { ...deps, store: s, venue: v });
      await f.tick(T + 100_000 + sentAgo);
      expect(venueCalls(v, 'orderByClientId'), `${status} ${sentAgo}`).toBe(1);
      expect(venueCalls(v, 'marketOrder'), `${status} ${sentAgo}`).toBe(0);
      expect(s.demoOrders.get(EXIT_ID)!.status, `${status} ${sentAgo}`).toBe('rejected');
      expect(s.state.haltReason, `${status} ${sentAgo}`).toBe('exit_failed');
    }
  });

  it('41. An exit the query reports as still working is neither sent nor ended', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    store.demoOrders.set(EXIT_ID, exitRow({ status: 'unknown', attempts: 1, sentAt: T + 100_000, createdAt: T + 100_000, claimedAt: T + 100_000 }));
    venue.orderByClientIdMap.set(`XRPUSDT:${EXIT_CLIENT_ID}`, venueOrder({ status: 'NEW', executedQty: 0, avgPrice: 0 }));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 140_000);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('unknown');
    expect(store.state.halted).toBe(false);
    // Nothing is written for an order that is still working.
    expect(storeCalls(store, 'recordDemoResult')).toBe(0);
    expect(storeCalls(store, 'claimDemoSend')).toBe(0);
  });

  it('42. The confirm query after a fill must be THIS order and carry a price, else the row waits as unknown', async () => {
    const cases: Array<[string, DemoOrderResult]> = [
      ['another order id', venueOrder({ orderId: 111, status: 'EXPIRED', executedQty: 0, avgPrice: 0 })],
      ['another filled order id', venueOrder({ orderId: 111 })],
      ['a fill without a price', venueOrder({ avgPrice: 0 })],
    ];
    for (const [label, confirm] of cases) {
      const s = new FakeFollowerStore();
      const v = new FakeFollowerVenue();
      seedHeldEntry(s, v);
      addPaperExit(T + 100_000, s);
      v.marketOrderQueue.push(venueOrder({ avgPrice: 0 }));
      v.orderByClientIdMap.set(`XRPUSDT:${EXIT_CLIENT_ID}`, confirm);
      const f = new DemoFollower(config, { ...deps, store: s, venue: v });
      await expect(f.tick(T + 101_000), label).resolves.toBeUndefined();
      const row = s.demoOrders.get(EXIT_ID)!;
      expect(row.status, label).toBe('unknown');
      expect(row.venueOrderId, label).toBe(777);
      expect(row.avgPrice, label).toBeNull();
      expect(venueCalls(v, 'marketOrder'), label).toBe(1);
    }
  });

  it('43. A "client order id already in use" answer (-4116) is not a refusal: an order with that id is on the venue', async () => {
    expect(isDefiniteRefusal(new DemoExecutionError('duplicate', 400, -4116))).toBe(false);
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push(new DemoExecutionError('ClientOrderId is duplicated.', 400, -4116));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('unknown');
    expect(row.reason).toBeNull();
  });

  it('44. A halt and an unhalt that both land between two ticks still close the gate for entries, and an exit still goes', async () => {
    seedHeldEntry();
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(store.state.lastReconcileOk).toBe(true);

    // Between two ticks: halted, unhalted (changedAt moves), and the venue gets a position nobody expects.
    store.state.changedAt = T + 5_000;
    venue.positions = [XRP_HELD, { symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    addSecondEntry(T + 6_000);
    addPaperExit(T + 6_000);

    await follower.tick(T + 6_500);
    // The entry waits behind the gate, the reduce-only exit is sent.
    expect(store.demoOrders.has(secondEntry.orderId)).toBe(false);
    const sent = venue.calls.filter((c) => c.method === 'marketOrder').map((c) => c.args as { symbol: string; reduceOnly?: boolean });
    expect(sent).toHaveLength(1);
    expect(sent[0]).toEqual(expect.objectContaining({ symbol: 'XRPUSDT', side: 'SELL', reduceOnly: true }));
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('filled');
  });

  it('45. While the venue cannot be read the gate holds entries back and lets an exit through', async () => {
    seedHeldEntry();
    venue.openPositionsError = new Error('venue down');
    addSecondEntry(T + 1_000);
    addPaperExit(T + 1_000);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_500);
    expect(store.demoOrders.has(secondEntry.orderId)).toBe(false);
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('filled');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
    expect(store.state.halted).toBe(false);
  });

  it('46. A tick that has grown old sends nothing', async () => {
    // Slow before the plan (the gate's venue reads took 6 s): no row is written at all.
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    const realOpenPositions = venue.openPositions.bind(venue);
    venue.openPositions = async () => {
      mono += 6_000;
      return realOpenPositions();
    };
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(store.demoOrders.size).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);

    // Slow between the claim and the send (the touch read took 6 s): the row is claimed, not sent.
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    s.paperOrders.push(basePaperOrder);
    s.paperFills.set(basePaperOrder.orderId, basePaperFill);
    const realTicker = v.bookTicker.bind(v);
    v.bookTicker = async (symbol: string) => {
      mono += 6_000;
      return realTicker(symbol);
    };
    const f = new DemoFollower(config, { ...deps, store: s, venue: v });
    await f.tick(T + 1_000);
    const row = s.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('pending');
    expect(row.sentAt).toBe(T + 1_000);
    expect(row.attempts).toBe(1);
    expect(venueCalls(v, 'marketOrder')).toBe(0);
    expect(allLogs.some((l) => l.event === 'demo_send_abandoned')).toBe(true);
    // After the backoff the venue is asked, knows nothing, and the entry (now stale) ends unplaced.
    await f.tick(T + 31_000);
    expect(venueCalls(v, 'orderByClientId')).toBe(1);
    expect(venueCalls(v, 'marketOrder')).toBe(0);
    expect(s.demoOrders.get(basePaperOrder.orderId)!.reason).toBe('not_placed');
  });

  it('47. A halt written after the tick read the state still stops that tick from sending', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    const realState = store.getDemoState.bind(store);
    let reads = 0;
    store.getDemoState = async () => {
      reads += 1;
      if (reads === 2) {
        store.state.halted = true;
        store.state.haltReason = 'operator';
      }
      return realState();
    };
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(reads).toBe(2);
    expect(store.demoOrders.size).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);

    // The same for an open row that is about to be sent.
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    seedHeldEntry(s, v);
    addPaperExit(T + 100_000, s);
    s.demoOrders.set(EXIT_ID, exitRow({ createdAt: T + 100_000, claimedAt: T + 100_000 }));
    const realState2 = s.getDemoState.bind(s);
    let reads2 = 0;
    s.getDemoState = async () => {
      reads2 += 1;
      if (reads2 === 2) s.state.halted = true;
      return realState2();
    };
    await new DemoFollower(config, { ...deps, store: s, venue: v }).tick(T + 101_000);
    expect(venueCalls(v, 'marketOrder')).toBe(0);
    expect(storeCalls(s, 'claimDemoSend')).toBe(0);
  });

  it('48. A position the rows hold while the paper book holds none halts after the grace time (a lost exit)', async () => {
    // The rows and the venue agree (the reconcile is ok), but the paper position is closed and its
    // exit is nowhere in the lookback.
    seedHeldEntry();
    store.paperOrders.length = 0;
    store.paperOpenSymbols = [];
    const follower = new DemoFollower(config, deps);
    for (const dt of [0, 60_000, 300_000, 540_000]) {
      await follower.tick(T + dt);
      expect(store.state.halted, String(dt)).toBe(false);
      expect(store.state.lastReconcileOk, String(dt)).toBe(true);
    }
    await follower.tick(T + 600_000);
    expect(store.state.halted).toBe(true);
    expect(store.state.haltReason).toBe('orphan_position');
    expect(store.state.lastMismatches).toEqual([{ symbol: 'XRPUSDT', expected: 0, actual: 195.3 }]);
    expect(store.auditRows.filter((r) => r.kind === 'demo_halt')).toHaveLength(1);
  });

  it('48b. No orphan halt while the paper book holds the coin, when it clears in time, or in a dry run', async () => {
    // The paper book holds it.
    seedHeldEntry();
    const follower = new DemoFollower(config, deps);
    for (const dt of [0, 300_000, 600_000, 900_000]) await follower.tick(T + dt);
    expect(store.state.halted).toBe(false);

    // Orphaned for 5 minutes, then the paper book holds the coin again: the clock starts over.
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    seedHeldEntry(s, v);
    s.paperOpenSymbols = [];
    const f = new DemoFollower(config, { ...deps, store: s, venue: v });
    await f.tick(T);
    await f.tick(T + 300_000);
    s.paperOpenSymbols = ['XRPUSDT'];
    await f.tick(T + 360_000);
    s.paperOpenSymbols = [];
    await f.tick(T + 420_000);
    await f.tick(T + 900_000);
    expect(s.state.halted).toBe(false);
    await f.tick(T + 1_020_000);
    expect(s.state.haltReason).toBe('orphan_position');

    // A dry run logs it and never halts.
    const s2 = new FakeFollowerStore();
    const v2 = new FakeFollowerVenue();
    seedHeldEntry(s2, v2);
    s2.paperOrders.length = 0;
    s2.paperOpenSymbols = [];
    const f2 = new DemoFollower({ ...config, enabled: false }, { ...deps, store: s2, venue: v2 });
    allLogs.length = 0;
    for (const dt of [0, 300_000, 600_000, 660_000]) await f2.tick(T + dt);
    expect(s2.state.halted).toBe(false);
    expect(allLogs.some((l) => l.event === 'demo_orphan')).toBe(true);
  });

  it('49. A halt during the new rows stops the tick: nothing after a partial exit is planned', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    // Created after the exit, with a paper fill that is long stale: it would only become a skipped row.
    addSecondEntry(T + 100_001);
    store.paperFills.set(secondEntry.orderId, { ...store.paperFills.get(secondEntry.orderId)!, t: T });
    venue.marketOrderQueue.push(venueOrder({ status: 'EXPIRED', executedQty: 100, avgPrice: 0.5125 }));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('partial');
    expect(store.state.haltReason).toBe('exit_partial');
    // Not even a skipped row for the order behind the halt.
    expect(store.demoOrders.has(secondEntry.orderId)).toBe(false);
    expect(storeCalls(store, 'getPaperFill')).toBe(1);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('50. A halt while the open rows are resolved stops the tick: the next open row is not touched', async () => {
    // An unknown entry sent 121 s ago (halts for its age) and a never-sent exit created after it.
    store.demoOrders.set(
      basePaperOrder.orderId,
      openRow({ status: 'unknown', attempts: 1, sentAt: T, claimedBy: 'inst-test-01', claimedAt: T })
    );
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', new Error('venue down'));
    // The second row was sent 10 s ago and is unknown: it would be asked about were the loop to go on.
    store.demoOrders.set(
      EXIT_ID,
      exitRow({ status: 'unknown', attempts: 1, sentAt: T + 111_000, createdAt: T + 111_000, claimedAt: T + 111_000 })
    );
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 121_000);
    expect(store.state.haltReason).toBe('unresolved_order');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(venueCalls(venue, 'orderByClientId')).toBe(0);
    expect(store.demoOrders.get(EXIT_ID)!.attempts).toBe(1);
  });

  it('51. No reconcile runs while a row is open, so a fill the rows do not know yet cannot halt', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.marketOrderQueue.push(new DemoNetworkError('timed out', true));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('unknown');
    const reconciles = storeCalls(store, 'recordDemoReconcile');

    // The order did fill, the query keeps failing: the venue holds what the rows do not know.
    venue.positions = [XRP_HELD];
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', new Error('venue down'));
    await follower.tick(T + 61_000);
    await follower.tick(T + 66_000);
    expect(storeCalls(store, 'recordDemoReconcile')).toBe(reconciles);
    expect(store.state.halted).toBe(false);
  });

  it('52. A failing touch read does not stop the send', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    venue.bookTickerError = new Error('no quote');
    const follower = new DemoFollower(config, deps);
    await expect(follower.tick(T + 1_000)).resolves.toBeUndefined();
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('filled');
    expect(row.venueBid).toBeNull();
    expect(row.venueAsk).toBeNull();
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('53. A new row another instance inserted first ends the planning of this tick', async () => {
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    addSecondEntry(T + 500);
    const realInsert = store.insertDemoOrder.bind(store);
    let inserts = 0;
    store.insertDemoOrder = async (rec) => {
      inserts += 1;
      if (inserts === 1) {
        // The other instance's row, open and claimed by it.
        await realInsert({ ...rec, claimedBy: 'inst-other-9' });
        return false;
      }
      return realInsert(rec);
    };
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(inserts).toBe(1);
    expect(store.demoOrders.has(secondEntry.orderId)).toBe(false);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  it('54. An exit row without a usable quantity ends and halts, an entry row only ends', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    store.demoOrders.set(EXIT_ID, exitRow({ qty: null, createdAt: T + 100_000, claimedAt: T + 100_000 }));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    expect(store.demoOrders.get(EXIT_ID)!.reason).toBe('gave_up');
    expect(store.state.haltReason).toBe('exit_failed');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);

    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    s.demoOrders.set(basePaperOrder.orderId, openRow({ qty: null, paperT: T + 100_000, createdAt: T + 100_000, claimedBy: 'inst-test-01', claimedAt: T + 100_000 }));
    await new DemoFollower(config, { ...deps, store: s, venue: v }).tick(T + 101_000);
    expect(s.demoOrders.get(basePaperOrder.orderId)!.reason).toBe('gave_up');
    expect(s.state.halted).toBe(false);
  });

  it('55. Without an ok reconcile for five periods the gate closes: entries wait until the venue is read again', async () => {
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    venue.openPositionsError = new Error('venue down');

    // Two minutes of failed reads: the gate is still open and an entry goes.
    addSecondEntry(T + 120_000);
    await follower.tick(T + 120_500);
    expect(store.demoOrders.get(secondEntry.orderId)!.status).toBe('filled');

    // Five minutes after the last ok reconcile: closed.
    store.paperOrders.push({ ...basePaperOrder, createdAt: T + 301_000, closedAt: T + 301_000 });
    store.paperFills.set(basePaperOrder.orderId, { ...basePaperFill, t: T + 301_000 });
    allLogs.length = 0;
    await follower.tick(T + 301_500);
    expect(store.demoOrders.has(basePaperOrder.orderId)).toBe(false);
    expect(allLogs.some((l) => l.event === 'demo_gate_closed')).toBe(true);
    expect(store.state.halted).toBe(false);

    // The venue is back and matches: the entry, still fresh, is sent.
    venue.openPositionsError = null;
    venue.positions = [{ symbol: 'BTCUSDT', positionAmt: 0.002, entryPrice: 76_000, unrealizedProfit: 0 }];
    await follower.tick(T + 310_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('filled');
  });

  it('57. Each way a halt is seen closes the gate by itself, also when the halt is cleared by hand without an unhalt', async () => {
    // (a) The follower halts itself, and the state row is cleared by hand before the next tick
    // (changedAt does not move, no tick ever reads "halted").
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    venue.positions = [];
    // The mismatch clears on the recheck: the gate is open.
    await follower.tick(T + 5_000);
    expect(store.state.lastReconcileOk).toBe(true);
    // A minute later a real mismatch is seen twice and halts.
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    await follower.tick(T + 65_000);
    await follower.tick(T + 70_000);
    expect(store.state.haltReason).toBe('position_mismatch');
    store.state.halted = false;
    store.state.haltReason = null;
    store.paperOrders.push({ ...basePaperOrder, createdAt: T + 71_000, closedAt: T + 71_000 });
    store.paperFills.set(basePaperOrder.orderId, { ...basePaperFill, t: T + 71_000 });
    await follower.tick(T + 71_500);
    expect(store.demoOrders.size).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);

    // (b) A halt a tick reads, cleared by hand (changedAt does not move).
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    const f = new DemoFollower(config, { ...deps, store: s, venue: v });
    await f.tick(T);
    expect(s.state.lastReconcileOk).toBe(true);
    s.state.halted = true;
    await f.tick(T + 2_000);
    s.state.halted = false;
    v.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    s.paperOrders.push({ ...basePaperOrder, createdAt: T + 3_000, closedAt: T + 3_000 });
    s.paperFills.set(basePaperOrder.orderId, { ...basePaperFill, t: T + 3_000 });
    await f.tick(T + 3_500);
    expect(s.demoOrders.size).toBe(0);
    expect(venueCalls(v, 'marketOrder')).toBe(0);
  });

  // Second Opus review of the loop, 2026-11-16.

  it('58. An entry row that is out of attempts is given up without a send and without a halt', async () => {
    store.demoOrders.set(
      basePaperOrder.orderId,
      openRow({ attempts: 3, paperT: T + 100_000, createdAt: T + 100_000, claimedBy: 'inst-test-01', claimedAt: T + 100_000 })
    );
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('rejected');
    expect(row.reason).toBe('gave_up');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.halted).toBe(false);
  });

  it('59. The orphan check reads the paper book once a reconcile period, not every tick', async () => {
    seedHeldEntry();
    const follower = new DemoFollower(config, deps);
    for (const dt of [0, 1_000, 2_000, 30_000, 59_000]) await follower.tick(T + dt);
    expect(storeCalls(store, 'listPaperOpenSymbols')).toBe(1);
    await follower.tick(T + 60_000);
    expect(storeCalls(store, 'listPaperOpenSymbols')).toBe(2);
  });

  it('60. A new entry in a coin the rows already hold is skipped as symbol_already_open', async () => {
    seedHeldEntry();
    const again: TraderOrderRecord = {
      ...basePaperOrder,
      orderId: '66666666-6666-4666-8666-666666666666',
      positionId: '77777777-7777-4777-8777-777777777777',
      createdAt: T + 100_000,
      closedAt: T + 100_000,
    };
    store.paperOrders.push(again);
    store.paperFills.set(again.orderId, { ...basePaperFill, fillId: 'fill-again', orderId: again.orderId, t: T + 100_000 });
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    const row = store.demoOrders.get(again.orderId)!;
    expect(row.status).toBe('skipped');
    expect(row.reason).toBe('symbol_already_open');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  it('61. The daily cap counts the sends since 00:00 UTC, not since now', async () => {
    // One send an hour ago, today (T is 04:01 UTC), and a cap of one a day.
    store.demoOrders.set(
      '88888888-8888-4888-8888-888888888888',
      openRow({
        paperOrderId: '88888888-8888-4888-8888-888888888888',
        clientOrderId: 'td-88888888888848888888888888888888',
        symbol: 'BTCUSDT',
        status: 'rejected',
        reason: 'venue_refused',
        attempts: 1,
        sentAt: T - 3_600_000,
        createdAt: T - 3_600_000,
      })
    );
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);
    const follower = new DemoFollower({ ...config, maxOrdersPerDay: 1 }, deps);
    await follower.tick(T + 1_000);
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('skipped');
    expect(row.reason).toBe('over_daily_order_cap');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  it('62. A commission is stored only when every fill was charged in USDT, and a commission of 0 is stored', async () => {
    const trade = (commission: number, commissionAsset: string): DemoUserTrade => ({
      id: 1,
      orderId: 99999,
      symbol: 'XRPUSDT',
      side: 'BUY',
      price: 0.5123,
      qty: 100,
      realizedPnl: 0,
      commission,
      commissionAsset,
      time: T,
    });
    seedHeldEntry();
    store.demoOrders.get(basePaperOrder.orderId)!.commission = null;
    store.demoOrders.get(basePaperOrder.orderId)!.createdAt = T;
    venue.orderTradesMap.set(99999, [trade(0.02, 'USDT'), trade(0.0001, 'BNB')]);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.commission).toBeNull();

    venue.orderTradesMap.set(99999, [trade(0, 'USDT')]);
    await follower.tick(T + 2_000);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.commission).toBe(0);
  });

  it('63. A venue answer with a price of 0 and a time of 0 is stored as null, never as 0', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    venue.marketOrderQueue.push(venueOrder({ status: 'EXPIRED', executedQty: 0, avgPrice: 0, updateTime: 0 }));
    const follower = new DemoFollower(config, deps);
    await expect(follower.tick(T + 101_000)).resolves.toBeUndefined();
    const row = store.demoOrders.get(EXIT_ID)!;
    expect(row.status).toBe('rejected');
    expect(row.avgPrice).toBeNull();
    expect(row.venueT).toBeNull();
    expect(row.executedQty).toBe(0);
    expect(store.state.haltReason).toBe('exit_failed');
  });

  it('64. An exit row with a quantity of 0 is not sent and halts', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    store.demoOrders.set(EXIT_ID, exitRow({ qty: 0, createdAt: T + 100_000, claimedAt: T + 100_000 }));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.demoOrders.get(EXIT_ID)!.reason).toBe('gave_up');
    expect(store.state.haltReason).toBe('exit_failed');
  });

  it('65. A halt by the gate reconcile ends the tick: nothing is planned in it', async () => {
    seedHeldEntry();
    venue.positions = [XRP_HELD, { symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);
    expect(storeCalls(store, 'listPaperOrders')).toBe(1);
    addPaperExit(T + 5_000);
    await follower.tick(T + 6_000);
    expect(store.state.haltReason).toBe('position_mismatch');
    expect(storeCalls(store, 'listPaperOrders')).toBe(1);
    expect(store.demoOrders.has(EXIT_ID)).toBe(false);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  it('66. The age of an unresolved row counts from its creation, not from its last send', async () => {
    store.demoOrders.set(
      basePaperOrder.orderId,
      openRow({ status: 'unknown', attempts: 2, createdAt: T - 200_000, sentAt: T - 10_000, claimedBy: 'inst-test-01', claimedAt: T - 10_000 })
    );
    venue.orderByClientIdMap.set('XRPUSDT:td-11111111111141118111111111111111', new Error('venue down'));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    expect(store.state.haltReason).toBe('unresolved_order');
  });

  it('67. An exit fill without a price is confirmed by a query in the same tick', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    venue.marketOrderQueue.push(venueOrder({ avgPrice: 0 }));
    venue.orderByClientIdMap.set(`XRPUSDT:${EXIT_CLIENT_ID}`, venueOrder({ avgPrice: 0.5125 }));
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    const row = store.demoOrders.get(EXIT_ID)!;
    expect(row.status).toBe('filled');
    expect(row.avgPrice).toBe(0.5125);
    expect(venueCalls(venue, 'orderByClientId')).toBe(1);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('68. "No such order" about an order the venue once gave an id to is not believed: nothing is sent again', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    // The send was answered FILLED with order id 777 and no price, the confirm failed: unknown.
    store.demoOrders.set(
      EXIT_ID,
      exitRow({ status: 'unknown', attempts: 1, venueOrderId: 777, venueStatus: 'FILLED', sentAt: T + 100_000, createdAt: T + 100_000, claimedAt: T + 100_000 })
    );
    venue.orderByClientIdMap.set(`XRPUSDT:${EXIT_CLIENT_ID}`, null);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 140_000);
    await follower.tick(T + 200_000);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('unknown');
    expect(store.state.halted).toBe(false);
    // It halts for its age instead.
    await follower.tick(T + 221_000);
    expect(store.state.haltReason).toBe('unresolved_order');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);

    // The same for an entry: it is not ended as "not placed".
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    s.demoOrders.set(
      basePaperOrder.orderId,
      openRow({ status: 'unknown', attempts: 1, venueOrderId: 101, venueStatus: 'FILLED', sentAt: T, claimedBy: 'inst-test-01', claimedAt: T })
    );
    await new DemoFollower(config, { ...deps, store: s, venue: v }).tick(T + 40_000);
    expect(s.demoOrders.get(basePaperOrder.orderId)!.status).toBe('unknown');
    expect(venueCalls(v, 'marketOrder')).toBe(0);
  });

  it('69. A query that returns another venue order id than the one the send was answered with halts', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    store.demoOrders.set(
      EXIT_ID,
      exitRow({ status: 'unknown', attempts: 1, venueOrderId: 777, venueStatus: 'FILLED', sentAt: T + 100_000, createdAt: T + 100_000, claimedAt: T + 100_000 })
    );
    venue.orderByClientIdMap.set(
      `XRPUSDT:${EXIT_CLIENT_ID}`,
      venueOrder({ orderId: 111, status: 'EXPIRED', executedQty: 0, avgPrice: 0 })
    );
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 102_000);
    expect(store.state.haltReason).toBe('order_id_conflict');
    const row = store.demoOrders.get(EXIT_ID)!;
    expect(row.status).toBe('unknown');
    expect(row.venueOrderId).toBe(777);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(storeCalls(store, 'recordDemoResult')).toBe(0);
  });

  it('70. An entry that waited behind the gate while its paper position closed again is never opened', async () => {
    venue.openPositionsError = new Error('venue down');
    store.paperOrders.push({ ...basePaperOrder, createdAt: T + 1_000, closedAt: T + 1_000 });
    store.paperFills.set(basePaperOrder.orderId, { ...basePaperFill, t: T + 1_000 });
    addPaperExit(T + 2_000);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 3_000);
    // The entry waits (no row), its exit has nothing to close.
    expect(store.demoOrders.has(basePaperOrder.orderId)).toBe(false);
    expect(store.demoOrders.get(EXIT_ID)!.reason).toBe('no_demo_position');

    // The venue is back and the entry is still fresh: it is skipped, not sent.
    venue.openPositionsError = null;
    await follower.tick(T + 9_000);
    const row = store.demoOrders.get(basePaperOrder.orderId)!;
    expect(row.status).toBe('skipped');
    expect(row.reason).toBe('stale');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  it('71. The orphan clock starts over with a halt and an unhalt', async () => {
    seedHeldEntry();
    store.paperOrders.length = 0;
    store.paperOpenSymbols = [];
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    await follower.tick(T + 300_000);
    // Halted for 15 minutes by an operator, then unhalted.
    store.state.halted = true;
    await follower.tick(T + 360_000);
    store.state.halted = false;
    store.state.changedAt = T + 1_260_000;
    await follower.tick(T + 1_260_000);
    expect(store.state.halted).toBe(false);
    await follower.tick(T + 1_260_000 + 540_000);
    expect(store.state.halted).toBe(false);
    await follower.tick(T + 1_260_000 + 600_000);
    expect(store.state.haltReason).toBe('orphan_position');
  });

  it('71b. Each of the two resets of the orphan clock works alone', async () => {
    // (a) A halt a tick reads, cleared by hand: changedAt does not move.
    seedHeldEntry();
    store.paperOrders.length = 0;
    store.paperOpenSymbols = [];
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    await follower.tick(T + 300_000);
    store.state.halted = true;
    await follower.tick(T + 360_000);
    store.state.halted = false;
    await follower.tick(T + 900_000);
    expect(store.state.halted).toBe(false);
    await follower.tick(T + 900_000 + 600_000);
    expect(store.state.haltReason).toBe('orphan_position');

    // (b) An unhalt no tick saw the halt of: only changedAt moves.
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    seedHeldEntry(s, v);
    s.paperOrders.length = 0;
    s.paperOpenSymbols = [];
    const f = new DemoFollower(config, { ...deps, store: s, venue: v });
    await f.tick(T);
    await f.tick(T + 300_000);
    s.state.changedAt = T + 800_000;
    await f.tick(T + 900_000);
    expect(s.state.halted).toBe(false);
    await f.tick(T + 900_000 + 600_000);
    expect(s.state.haltReason).toBe('orphan_position');
  });

  it('72. A reconcile that fails for any reason is not repeated inside the settle time', async () => {
    // (a) The venue reports a position without a usable quantity: a failed read, nothing is stored.
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: Number.NaN, entryPrice: 0, unrealizedProfit: 0 }];
    const follower = new DemoFollower(config, deps);
    await expect(follower.tick(T)).resolves.toBeUndefined();
    expect(storeCalls(store, 'recordDemoReconcile')).toBe(0);
    expect(allLogs.some((l) => l.event === 'demo_venue_error')).toBe(true);
    await follower.tick(T + 1_000);
    expect(venueCalls(venue, 'openPositions')).toBe(1);
    await follower.tick(T + 5_000);
    expect(venueCalls(venue, 'openPositions')).toBe(2);
    expect(store.state.halted).toBe(false);

    // (b) The store refuses the reconcile record: the tick rejects, and the venue is not read
    // again on the next tick.
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    const f = new DemoFollower(config, { ...deps, store: s, venue: v });
    s.throwOn('recordDemoReconcile');
    await expect(f.tick(T)).rejects.toThrow('simulated store failure');
    expect(venueCalls(v, 'openPositions')).toBe(1);
    await f.tick(T + 1_000);
    expect(venueCalls(v, 'openPositions')).toBe(1);
    await f.tick(T + 5_000);
    expect(venueCalls(v, 'openPositions')).toBe(2);
    expect(s.state.lastReconcileOk).toBe(true);
  });

  it('73. Entries wait from the first sight of a mismatch, and go once the recheck is clean', async () => {
    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    expect(store.state.lastReconcileOk).toBe(true);

    // The minute's reconcile sees a position nobody expects.
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    await follower.tick(T + 60_000);
    expect(store.state.lastReconcileOk).toBe(false);

    // A fresh entry arrives before the recheck: it waits.
    store.paperOrders.push({ ...basePaperOrder, createdAt: T + 61_000, closedAt: T + 61_000 });
    store.paperFills.set(basePaperOrder.orderId, { ...basePaperFill, t: T + 61_000 });
    await follower.tick(T + 62_000);
    expect(store.demoOrders.has(basePaperOrder.orderId)).toBe(false);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);

    // The venue was only a moment behind: the recheck is clean and the entry goes.
    venue.positions = [];
    await follower.tick(T + 65_000);
    expect(store.state.halted).toBe(false);
    expect(store.demoOrders.get(basePaperOrder.orderId)!.status).toBe('filled');
  });

  it('56. The constructor needs the two new limits and the monotonic clock', () => {
    expect(() => new DemoFollower({ ...config, maxSendDelayMs: 0 }, deps)).toThrow(RangeError);
    expect(() => new DemoFollower({ ...config, orphanHaltMs: Number.NaN }, deps)).toThrow(RangeError);
    expect(
      () => new DemoFollower(config, { ...deps, monotonicMs: undefined as unknown as () => number })
    ).toThrow(RangeError);
  });

  it('74. A flat venue and empty rows', async () => {
    requestFlatten(T);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);

    expect(store.state.flattenHandledAt).toBe(T + 1_000);
    expect(store.state.flattenResult).toBe('done');
    expect(store.state.halted).toBe(true);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);

    const flattens = store.auditRows.filter((a) => a.kind === 'demo_flatten_result');
    expect(flattens.length).toBe(1);
    expect(flattens[0].caller).toBe('demo');
    expect(flattens[0].book).toBe('control');
    expect(flattens[0].symbol).toBeNull();
    expect(flattens[0].detail).toEqual({ result: 'done', sends: 0, requestedBy: 'owner' });
  });

  it('75. One held position, the happy path', async () => {
    seedHeldEntry();
    requestFlatten(T + 10_000);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 10_000);

    const marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(1);
    expect(marketCalls[0].args).toEqual({
      symbol: 'XRPUSDT',
      side: 'SELL',
      quantity: 195.3,
      reduceOnly: true,
      newClientOrderId: 'td-00000000000040009000000000000001',
    });

    const flattenRow = store.demoOrders.get('00000000-0000-4000-9000-000000000001')!;
    expect(flattenRow).toBeDefined();
    expect(flattenRow.paperPositionId).toBe('flatten');
    expect(flattenRow.late).toBe(true);
    expect(flattenRow.status).toBe('filled');

    // The test then sets venue.positions = []
    venue.positions = [];

    // A tick inside the settle time (1 s later) reads no venue position
    const openPosBefore = venueCalls(venue, 'openPositions');
    await follower.tick(T + 11_000);
    expect(venueCalls(venue, 'openPositions')).toBe(openPosBefore);

    // A tick 5 s later ends done with sends: 1, sumDemoPositions is empty, and NO adjustment row was written
    await follower.tick(T + 16_000);
    expect(store.state.flattenResult).toBe('done');

    const flattens = store.auditRows.filter((a) => a.kind === 'demo_flatten_result');
    expect(flattens.length).toBe(1);
    expect(flattens[0].detail.sends).toBe(1);

    const held = await store.sumDemoPositions();
    expect(held).toEqual([]);

    expect(store.auditRows.some((a) => a.kind === 'demo_adjust')).toBe(false);
    expect(Array.from(store.demoOrders.values()).some((r) => r.paperPositionId === 'adjustment')).toBe(false);
  });

  it('76. A short position is closed with a BUY', async () => {
    store.demoOrders.set(
      'entry-short-btc',
      openRow({
        paperOrderId: 'entry-short-btc',
        symbol: 'BTCUSDT',
        side: 'sell',
        role: 'entry',
        status: 'filled',
        executedQty: 0.002,
        avgPrice: 60_000,
      })
    );
    venue.positions = [{ symbol: 'BTCUSDT', positionAmt: -0.002, entryPrice: 60_000, unrealizedProfit: 0 }];
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(1);
    expect(marketCalls[0].args).toEqual({
      symbol: 'BTCUSDT',
      side: 'BUY',
      quantity: 0.002,
      reduceOnly: true,
      newClientOrderId: 'td-00000000000040009000000000000001',
    });
  });

  it('77. The venue holds what the rows do not know', async () => {
    venue.positions = [{ symbol: 'DOGEUSDT', positionAmt: 50, entryPrice: 0.1, unrealizedProfit: 0 }];
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(1);
    expect(marketCalls[0].args).toEqual({
      symbol: 'DOGEUSDT',
      side: 'SELL',
      quantity: 50,
      reduceOnly: true,
      newClientOrderId: 'td-00000000000040009000000000000001',
    });

    venue.positions = [];
    await follower.tick(T + 6_000);
    // The first flat read rewrites nothing.
    expect(Array.from(store.demoOrders.values()).filter((r) => r.paperPositionId === 'adjustment')).toHaveLength(0);
    expect(store.state.flattenResult).toBeNull();
    await follower.tick(T + 11_000);

    const adjustRows = Array.from(store.demoOrders.values()).filter(
      (r) => r.paperPositionId === 'adjustment'
    );
    expect(adjustRows.length).toBe(1);
    const adj = adjustRows[0];
    // A buy is priced at the ask.
    expect(adj.paperPrice).toBe(0.5124);
    expect(adj.status).toBe('filled');
    expect(adj.reason).toBe('adjustment');
    expect(adj.side).toBe('buy');
    expect(adj.executedQty).toBe(50);
    expect(adj.avgPrice).toBeNull();
    expect(adj.venueOrderId).toBeNull();
    expect(adj.commission).toBe(0);

    const adjustAudits = store.auditRows.filter((a) => a.kind === 'demo_adjust');
    expect(adjustAudits.length).toBe(1);
    expect(adjustAudits[0].symbol).toBe('DOGEUSDT');
    expect(adjustAudits[0].detail).toEqual({
      paperOrderId: adj.paperOrderId,
      symbol: 'DOGEUSDT',
      qty: -50,
    });

    expect(store.state.flattenResult).toBe('done');
    expect(await store.sumDemoPositions()).toEqual([]);
  });

  it('78. The rows hold what the venue does not', async () => {
    seedHeldEntry();
    venue.positions = [];
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    expect(Array.from(store.demoOrders.values()).filter((r) => r.paperPositionId === 'adjustment')).toHaveLength(0);
    await follower.tick(T + 4_999);
    expect(Array.from(store.demoOrders.values()).filter((r) => r.paperPositionId === 'adjustment')).toHaveLength(0);
    await follower.tick(T + 5_000);

    expect(venueCalls(venue, 'marketOrder')).toBe(0);

    const adjustRows = Array.from(store.demoOrders.values()).filter(
      (r) => r.paperPositionId === 'adjustment'
    );
    expect(adjustRows.length).toBe(1);
    expect(adjustRows[0].side).toBe('sell');
    expect(adjustRows[0].executedQty).toBe(195.3);
    // A sell is priced at the bid.
    expect(adjustRows[0].paperPrice).toBe(0.5122);

    expect(await store.sumDemoPositions()).toEqual([]);
    expect(store.state.flattenResult).toBe('done');
  });

  it('79. Two positions take two ticks', async () => {
    venue.positions = [
      { symbol: 'XRPUSDT', positionAmt: 195.3, entryPrice: 0.5123, unrealizedProfit: 0 },
      { symbol: 'BTCUSDT', positionAmt: -0.002, entryPrice: 60_000, unrealizedProfit: 0 },
    ];
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    let marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(1);
    expect(marketCalls[0].args).toEqual({
      symbol: 'BTCUSDT',
      side: 'BUY',
      quantity: 0.002,
      reduceOnly: true,
      newClientOrderId: 'td-00000000000040009000000000000001',
    });

    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: 195.3, entryPrice: 0.5123, unrealizedProfit: 0 }];

    await follower.tick(T + 6_000);

    marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(2);
    expect(marketCalls[1].args).toEqual({
      symbol: 'XRPUSDT',
      side: 'SELL',
      quantity: 195.3,
      reduceOnly: true,
      newClientOrderId: 'td-00000000000040009000000000000002',
    });
  });

  it('80. A dry run', async () => {
    config.enabled = false;
    venue.positions = [XRP_HELD];
    requestFlatten(T);
    store.state.halted = false;

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(store.state.flattenResult).toBe('disabled');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(storeCalls(store, 'haltDemo')).toBe(0);
    expect(store.demoOrders.size).toBe(0);
  });

  it('81. Not halted yet', async () => {
    seedHeldEntry();
    store.state.halted = false;
    store.state.haltReason = null;
    store.state.flattenRequestedAt = T;
    store.state.flattenRequestedBy = 'owner';
    store.state.flattenHandledAt = null;
    store.state.flattenResult = null;

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(storeCalls(store, 'haltDemo')).toBe(1);
    expect(store.state.haltReason).toBe('flatten');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('82. An open row that never went to the venue', async () => {
    const unplacedExit = exitRow({
      sentAt: null,
      status: 'pending',
    });
    store.demoOrders.set(unplacedExit.paperOrderId, unplacedExit);
    venue.positions = [XRP_HELD];
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(store.demoOrders.get(unplacedExit.paperOrderId)!.status).toBe('rejected');
    expect(store.demoOrders.get(unplacedExit.paperOrderId)!.reason).toBe('flattened');
    expect(venueCalls(venue, 'orderByClientId')).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('83. An open row that may be on the venue', async () => {
    // (a) The query answers FILLED with a price: the row is filled, and the venue (which the test sets flat) needs no order: done.
    const sA = new FakeFollowerStore();
    const vA = new FakeFollowerVenue();
    const rowA = exitRow({ sentAt: T - 40_000, createdAt: T - 40_000, status: 'unknown' });
    sA.demoOrders.set(rowA.paperOrderId, rowA);
    vA.orderByClientIdMap.set(`${rowA.symbol}:${rowA.clientOrderId}`, venueOrder({
      orderId: 101,
      status: 'FILLED',
      executedQty: 195.3,
      avgPrice: 0.5123,
    }));
    vA.positions = [];
    requestFlatten(T, sA);
    const fA = new DemoFollower(config, { ...deps, store: sA, venue: vA });
    await fA.tick(T);
    expect(sA.demoOrders.get(rowA.paperOrderId)!.status).toBe('filled');
    expect(venueCalls(vA, 'marketOrder')).toBe(0);
    // The fill left the rows short against a flat venue: they are set right after a second flat read.
    expect(sA.state.flattenResult).toBeNull();
    await fA.tick(T + 5_000);
    expect(sA.state.flattenResult).toBe('done');
    expect(await sA.sumDemoPositions()).toEqual([]);

    // (b) The query answers NEW: nothing is sent and the request stays pending.
    const sB = new FakeFollowerStore();
    const vB = new FakeFollowerVenue();
    const rowB = exitRow({ sentAt: T - 40_000, createdAt: T - 40_000, status: 'unknown' });
    sB.demoOrders.set(rowB.paperOrderId, rowB);
    vB.orderByClientIdMap.set(`${rowB.symbol}:${rowB.clientOrderId}`, venueOrder({
      orderId: 102,
      status: 'NEW',
      executedQty: 0,
    }));
    vB.positions = [XRP_HELD];
    requestFlatten(T, sB);
    const fB = new DemoFollower(config, { ...deps, store: sB, venue: vB });
    await fB.tick(T);
    expect(venueCalls(vB, 'marketOrder')).toBe(0);
    expect(sB.state.flattenHandledAt).toBeNull();

    // (c) The query answers null: the row is rejected with not_placed and the flatten goes on.
    const sC = new FakeFollowerStore();
    const vC = new FakeFollowerVenue();
    const rowC = exitRow({ sentAt: T - 40_000, createdAt: T - 40_000, status: 'unknown', venueOrderId: null });
    sC.demoOrders.set(rowC.paperOrderId, rowC);
    vC.orderByClientIdMap.set(`${rowC.symbol}:${rowC.clientOrderId}`, null);
    vC.positions = [XRP_HELD];
    requestFlatten(T, sC);
    const fC = new DemoFollower(config, { ...deps, store: sC, venue: vC });
    await fC.tick(T);
    expect(sC.demoOrders.get(rowC.paperOrderId)!.status).toBe('rejected');
    expect(sC.demoOrders.get(rowC.paperOrderId)!.reason).toBe('not_placed');
    expect(venueCalls(vC, 'marketOrder')).toBe(1);

    // (d) The query answers null but the row holds venueOrderId: 777: the row stays open and the request stays pending.
    const sD = new FakeFollowerStore();
    const vD = new FakeFollowerVenue();
    const rowD = exitRow({ sentAt: T - 40_000, createdAt: T - 40_000, status: 'unknown', venueOrderId: 777 });
    sD.demoOrders.set(rowD.paperOrderId, rowD);
    vD.orderByClientIdMap.set(`${rowD.symbol}:${rowD.clientOrderId}`, null);
    vD.positions = [XRP_HELD];
    requestFlatten(T, sD);
    const fD = new DemoFollower(config, { ...deps, store: sD, venue: vD });
    await fD.tick(T);
    expect(sD.demoOrders.get(rowD.paperOrderId)!.status).toBe('unknown');
    expect(sD.state.flattenHandledAt).toBeNull();
    expect(venueCalls(vD, 'marketOrder')).toBe(0);

    // (e) The query answers another order id than the row's venueOrderId: the request ends gave_up.
    const sE = new FakeFollowerStore();
    const vE = new FakeFollowerVenue();
    const rowE = exitRow({ sentAt: T - 40_000, createdAt: T - 40_000, status: 'unknown', venueOrderId: 777 });
    sE.demoOrders.set(rowE.paperOrderId, rowE);
    vE.orderByClientIdMap.set(`${rowE.symbol}:${rowE.clientOrderId}`, venueOrder({
      orderId: 999,
      status: 'FILLED',
      executedQty: 195.3,
      avgPrice: 0.5123,
    }));
    requestFlatten(T, sE);
    const fE = new DemoFollower(config, { ...deps, store: sE, venue: vE });
    await fE.tick(T);
    expect(sE.state.flattenResult).toBe('gave_up');

    // (f) The row was sent 1 s ago: no query.
    const sF = new FakeFollowerStore();
    const vF = new FakeFollowerVenue();
    const rowF = exitRow({ sentAt: T - 1_000, createdAt: T - 1_000, status: 'unknown' });
    sF.demoOrders.set(rowF.paperOrderId, rowF);
    requestFlatten(T, sF);
    const fF = new DemoFollower(config, { ...deps, store: sF, venue: vF });
    await fF.tick(T);
    expect(venueCalls(vF, 'orderByClientId')).toBe(0);
  });

  it('84. A row claimed by a live other instance stops the flatten for this tick', async () => {
    const row = exitRow({
      claimedBy: 'inst-other-99',
      claimedAt: T - 10_000,
      sentAt: T - 10_000,
      status: 'unknown',
    });
    store.demoOrders.set(row.paperOrderId, row);
    venue.positions = [XRP_HELD];
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(venueCalls(venue, 'orderByClientId')).toBe(0);
    expect(venueCalls(venue, 'openPositions')).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.flattenHandledAt).toBeNull();
  });

  it('85. A resting order on the venue', async () => {
    venue.openOrdersList = [venueOrder({ status: 'NEW' })];
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(store.state.flattenResult).toBe('open_order_on_venue');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  it('86. A venue that cannot be read', async () => {
    venue.openPositionsError = new Error('simulated network drop');
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await expect(follower.tick(T)).resolves.toBeUndefined();

    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.flattenHandledAt).toBeNull();
    expect(allLogs.some((l) => l.event === 'demo_venue_error')).toBe(true);
  });

  it('87. The deadline', async () => {
    // At exactly 300,000 ms it is still worked on
    const s1 = new FakeFollowerStore();
    const v1 = new FakeFollowerVenue();
    v1.positions = [XRP_HELD];
    requestFlatten(T, s1);
    const f1 = new DemoFollower(config, { ...deps, store: s1, venue: v1 });
    await f1.tick(T + 300_000);
    expect(venueCalls(v1, 'openPositions')).toBe(1);
    expect(venueCalls(v1, 'marketOrder')).toBe(1);

    // A pending request 300,001 ms old ends gave_up without a venue call
    const s2 = new FakeFollowerStore();
    const v2 = new FakeFollowerVenue();
    v2.positions = [XRP_HELD];
    requestFlatten(T, s2);
    const f2 = new DemoFollower(config, { ...deps, store: s2, venue: v2 });
    await f2.tick(T + 300_001);
    expect(s2.state.flattenResult).toBe('gave_up');
    expect(venueCalls(v2, 'openPositions')).toBe(0);
    expect(venueCalls(v2, 'marketOrder')).toBe(0);
  });

  it('88. The order limit of one coin', async () => {
    // The venue keeps holding the position whatever is sent.
    venue.positions = [XRP_HELD];
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    for (let i = 0; i <= 6; i++) {
      await follower.tick(T + i * 6_000);
    }

    const sent = venue.calls.filter((c) => c.method === 'marketOrder').map((c) => (c.args as { newClientOrderId: string }).newClientOrderId);
    expect(sent).toHaveLength(3);
    expect(new Set(sent).size).toBe(3);
    expect(store.state.flattenResult).toBe('gave_up');
  });

  it('89. A flatten order the venue refuses for certain', async () => {
    venue.positions = [XRP_HELD];
    requestFlatten(T);

    venue.marketOrderQueue.push(
      new DemoExecutionError('ReduceOnly Order is rejected.', 400, -2022)
    );

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row1 = store.demoOrders.get('00000000-0000-4000-9000-000000000001')!;
    expect(row1).toBeDefined();
    expect(row1.status).toBe('pending');
    expect(row1.venueCode).toBe(-2022);

    await follower.tick(T + 10_000);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);

    await follower.tick(T + 35_000);

    expect(store.demoOrders.get('00000000-0000-4000-9000-000000000001')!.status).toBe('rejected');
    expect(store.demoOrders.get('00000000-0000-4000-9000-000000000001')!.reason).toBe('not_placed');

    const marketCalls = venue.calls.filter((c) => c.method === 'marketOrder');
    expect(marketCalls.length).toBe(2);
    expect(marketCalls[1].args).toEqual({
      symbol: 'XRPUSDT',
      side: 'SELL',
      quantity: 195.3,
      reduceOnly: true,
      newClientOrderId: 'td-00000000000040009000000000000002',
    });
  });

  it('90. A flatten order with an unknown outcome', async () => {
    venue.positions = [XRP_HELD];
    requestFlatten(T);

    venue.marketOrderQueue.push(new DemoNetworkError('timeout', true));

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    const row = store.demoOrders.get('00000000-0000-4000-9000-000000000001')!;
    expect(row.status).toBe('unknown');

    venue.orderByClientIdMap.set(
      `XRPUSDT:td-00000000000040009000000000000001`,
      venueOrder({
        orderId: 555,
        clientOrderId: 'td-00000000000040009000000000000001',
        status: 'FILLED',
        executedQty: 195.3,
        avgPrice: 0.5123,
      })
    );
    venue.positions = [];

    await follower.tick(T + 2_500);

    // The row is settled by the query. The venue is not read yet: an order of unknown outcome
    // counts as a send, and the settle time runs from it.
    expect(store.demoOrders.get('00000000-0000-4000-9000-000000000001')!.status).toBe('filled');
    expect(store.state.flattenResult).toBeNull();
    expect(venueCalls(venue, 'openPositions')).toBe(1);

    // The fill left the rows short against a flat venue: two flat reads a settle time apart.
    await follower.tick(T + 5_000);
    expect(store.state.flattenResult).toBeNull();
    await follower.tick(T + 10_000);
    expect(store.state.flattenResult).toBe('done');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('91. An old tick sends nothing', async () => {
    venue.positions = [XRP_HELD];
    requestFlatten(T);

    const origOpenPositions = venue.openPositions.bind(venue);
    venue.openPositions = async () => {
      mono += 6_000;
      return origOpenPositions();
    };

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(store.demoOrders.size).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  it('92. Nothing else runs while a flatten is pending', async () => {
    requestFlatten(T);
    store.paperOrders.push(basePaperOrder);
    store.paperFills.set(basePaperOrder.orderId, basePaperFill);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(store.state.flattenResult).toBe('done');
    expect(storeCalls(store, 'listPaperOrders')).toBe(0);
    expect(store.demoOrders.has(basePaperOrder.orderId)).toBe(false);

    expect(store.state.halted).toBe(true);
    await follower.tick(T + 1_000);
    expect(storeCalls(store, 'listPaperOrders')).toBe(0);
    expect(store.demoOrders.has(basePaperOrder.orderId)).toBe(false);
  });

  it('93. The count starts over with a new request', async () => {
    seedHeldEntry();
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    venue.positions = [];
    await follower.tick(T + 6_000);
    expect(store.state.flattenResult).toBe('done');

    const firstAudit = store.auditRows.find((a) => a.kind === 'demo_flatten_result')!;
    expect(firstAudit.detail.sends).toBe(1);

    requestFlatten(T + 100_000);
    await follower.tick(T + 100_000);

    const audits = store.auditRows.filter((a) => a.kind === 'demo_flatten_result');
    expect(audits.length).toBe(2);
    expect(audits[1].detail.sends).toBe(0);
    expect(store.state.flattenResult).toBe('done');
  });

  it('94. Part C, an exit after a flatten', async () => {
    seedHeldEntry();
    requestFlatten(T);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);
    venue.positions = [];
    await follower.tick(T + 6_000);
    expect(store.state.flattenResult).toBe('done');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);

    store.state.halted = false;
    store.state.changedAt = T + 10_000;

    addPaperExit(T + 11_000);
    await follower.tick(T + 11_000);

    const exitRecord = store.demoOrders.get(EXIT_ID)!;
    expect(exitRecord).toBeDefined();
    expect(exitRecord.status).toBe('skipped');
    expect(exitRecord.reason).toBe('no_demo_position');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
    expect(store.state.halted).toBe(false);
  });

  it('95. Part C does not touch a normal exit', async () => {
    seedHeldEntry();
    addPaperExit(T + 1_000);

    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 1_000);

    const exitRecord = store.demoOrders.get(EXIT_ID)!;
    expect(exitRecord).toBeDefined();
    expect(exitRecord.status).toBe('filled');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('96. The constructor refuses a missing newId with a RangeError', () => {
    expect(
      () => new DemoFollower(config, { ...deps, newId: undefined as unknown as () => string })
    ).toThrow(RangeError);
    expect(
      () => new DemoFollower(config, { ...deps, newId: 'not-a-fn' as unknown as () => string })
    ).toThrow(RangeError);
  });

  it('97. finish runs once', async () => {
    requestFlatten(T);
    store.markDemoFlattenHandled = async () => false;

    const follower = new DemoFollower(config, deps);
    await follower.tick(T);

    expect(store.auditRows.some((a) => a.kind === 'demo_flatten_result')).toBe(false);
  });

  // Main session review of the flatten, 2026-11-16.

  it('98. A working order found during a flatten writes nothing and keeps the request pending', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    store.demoOrders.set(
      EXIT_ID,
      exitRow({ status: 'unknown', attempts: 1, sentAt: T + 100_000, createdAt: T + 100_000, claimedAt: T + 100_000 })
    );
    venue.orderByClientIdMap.set(`XRPUSDT:${EXIT_CLIENT_ID}`, venueOrder({ status: 'NEW', executedQty: 0, avgPrice: 0 }));
    requestFlatten(T + 130_000);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 140_000);
    expect(storeCalls(store, 'recordDemoResult')).toBe(0);
    expect(venueCalls(venue, 'openPositions')).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.flattenResult).toBeNull();
  });

  it('99. A row that cannot be ended (its claim is lost) stops the flatten before the venue is read', async () => {
    seedHeldEntry();
    addPaperExit(T + 100_000);
    // Sent 40 s ago by another instance whose claim is stale: the outcome needs a claim to be written.
    store.demoOrders.set(
      EXIT_ID,
      exitRow({
        status: 'unknown',
        attempts: 1,
        sentAt: T + 60_000,
        createdAt: T + 60_000,
        claimedBy: 'inst-other-9',
        claimedAt: T + 60_000,
      })
    );
    venue.orderByClientIdMap.set(`XRPUSDT:${EXIT_CLIENT_ID}`, venueOrder());
    store.claimDemoSend = async (q) => {
      store.calls.push({ method: 'claimDemoSend', args: q });
      return null;
    };
    requestFlatten(T + 130_000);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 140_000);
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('unknown');
    expect(venueCalls(venue, 'openPositions')).toBe(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.flattenResult).toBeNull();
  });

  it('100. A flatten row whose claim is refused is not sent', async () => {
    seedHeldEntry();
    requestFlatten(T + 100_000);
    store.claimDemoSend = async (q) => {
      store.calls.push({ method: 'claimDemoSend', args: q });
      return null;
    };
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    expect(storeCalls(store, 'claimDemoSend')).toBe(1);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.flattenResult).toBeNull();
  });

  it('101. When the rows cannot be brought to zero the request ends gave_up, never done', async () => {
    // The rows hold a position the venue does not, and the bookkeeping row cannot be written.
    seedHeldEntry();
    venue.positions = [];
    requestFlatten(T + 100_000);
    const realInsert = store.insertDemoOrder.bind(store);
    store.insertDemoOrder = async (rec) => {
      if (rec.paperPositionId === 'adjustment') {
        store.calls.push({ method: 'insertDemoOrder', args: rec });
        return false;
      }
      return realInsert(rec);
    };
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    await follower.tick(T + 106_000);
    expect(store.state.flattenResult).toBe('gave_up');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.halted).toBe(true);
    // A row that was not written is not audited as written.
    expect(store.auditRows.filter((a) => a.kind === 'demo_adjust')).toHaveLength(0);
  });

  // Opus review of the flatten, 2026-11-16.

  const BTC_HELD: DemoPosition = { symbol: 'BTCUSDT', positionAmt: 0.002, entryPrice: 76_000, unrealizedProfit: 0 };
  const adjustments = (s: FakeFollowerStore = store) =>
    Array.from(s.demoOrders.values()).filter((r) => r.paperPositionId === 'adjustment');
  const flattenRows = (s: FakeFollowerStore = store) =>
    Array.from(s.demoOrders.values()).filter((r) => r.paperPositionId === 'flatten');

  it('102. Every coin gets its turn: one the venue will not fill does not keep another from being closed', async () => {
    seedHeldEntry();
    venue.positions = [BTC_HELD, XRP_HELD];
    requestFlatten(T + 100_000);
    // Each BTC order expires unfilled, each XRP order fills.
    const answer = (args: unknown): DemoOrderResult => {
      const a = args as { symbol: string; newClientOrderId: string; quantity: number };
      if (a.symbol === 'BTCUSDT') {
        return venueOrder({ orderId: 900 + venue.calls.length, clientOrderId: a.newClientOrderId, symbol: 'BTCUSDT', status: 'EXPIRED', origQty: a.quantity, executedQty: 0, avgPrice: 0 });
      }
      venue.positions = venue.positions.filter((p) => p.symbol !== 'XRPUSDT');
      return venueOrder({ orderId: 900 + venue.calls.length, clientOrderId: a.newClientOrderId, executedQty: a.quantity });
    };
    for (let i = 0; i < 8; i++) venue.marketOrderQueue.push(answer);
    const follower = new DemoFollower(config, deps);
    for (let i = 0; i < 8; i++) await follower.tick(T + 101_000 + i * 6_000);

    const symbols = venue.calls.filter((c) => c.method === 'marketOrder').map((c) => (c.args as { symbol: string }).symbol);
    // BTC first (alphabetical tie), then XRP, then BTC twice more: its limit of three.
    expect(symbols).toEqual(['BTCUSDT', 'XRPUSDT', 'BTCUSDT', 'BTCUSDT']);
    expect(flattenRows().find((r) => r.symbol === 'XRPUSDT')!.status).toBe('filled');
    expect(store.state.flattenResult).toBe('gave_up');
  });

  it('103. The flatten order carries the venue quantity, not the rows quantity', async () => {
    seedHeldEntry();
    store.demoOrders.get(basePaperOrder.orderId)!.executedQty = 100;
    venue.positions = [XRP_HELD];
    requestFlatten(T + 100_000);
    await new DemoFollower(config, deps).tick(T + 101_000);
    const order = venue.calls.find((c) => c.method === 'marketOrder')!.args as { quantity: number };
    expect(order.quantity).toBe(195.3);
  });

  it('104. A position the venue reports without a usable number stops the flatten and is not read again at once', async () => {
    seedHeldEntry();
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: Number.NaN, entryPrice: 0.5, unrealizedProfit: 0 }];
    requestFlatten(T + 100_000);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    await follower.tick(T + 102_000);
    expect(venueCalls(venue, 'openPositions')).toBe(1);
    await follower.tick(T + 106_000);
    expect(venueCalls(venue, 'openPositions')).toBe(2);
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(adjustments()).toHaveLength(0);
    expect(store.state.flattenResult).toBeNull();
  });

  it('105. A venue that cannot be read is asked again only after the settle time', async () => {
    seedHeldEntry();
    venue.openPositionsError = new Error('429');
    requestFlatten(T + 100_000);
    const follower = new DemoFollower(config, deps);
    for (const dt of [0, 1_000, 2_000, 3_000, 4_000]) await follower.tick(T + 101_000 + dt);
    expect(venueCalls(venue, 'openPositions')).toBe(1);
    await follower.tick(T + 106_000);
    expect(venueCalls(venue, 'openPositions')).toBe(2);
  });

  it('106. A resting conditional order also ends the request open_order_on_venue', async () => {
    seedHeldEntry();
    venue.openAlgoOrdersList = [{ algoId: 1 }];
    requestFlatten(T + 100_000);
    await new DemoFollower(config, deps).tick(T + 101_000);
    expect(store.state.flattenResult).toBe('open_order_on_venue');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
  });

  it('107. The flatten row is priced at the touch (bid for a sell, ask for a buy), or at the entry price when the touch fails', async () => {
    seedHeldEntry();
    requestFlatten(T + 100_000);
    await new DemoFollower(config, deps).tick(T + 101_000);
    expect(flattenRows()[0].side).toBe('sell');
    expect(flattenRows()[0].paperPrice).toBe(0.5122);

    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    v.positions = [{ symbol: 'XRPUSDT', positionAmt: -195.3, entryPrice: 0.5123, unrealizedProfit: 0 }];
    requestFlatten(T + 100_000, s);
    await new DemoFollower(config, { ...deps, store: s, venue: v }).tick(T + 101_000);
    expect(flattenRows(s)[0].side).toBe('buy');
    expect(flattenRows(s)[0].paperPrice).toBe(0.5124);

    const s2 = new FakeFollowerStore();
    const v2 = new FakeFollowerVenue();
    v2.positions = [XRP_HELD];
    v2.bookTickerError = new Error('no quote');
    requestFlatten(T + 100_000, s2);
    await new DemoFollower(config, { ...deps, store: s2, venue: v2 }).tick(T + 101_000);
    expect(venueCalls(v2, 'marketOrder')).toBe(1);
    expect(flattenRows(s2)[0].paperPrice).toBe(0.5123);
  });

  it('108. An open row found ended without a fill is closed in the records and the flatten goes on in the same tick', async () => {
    seedHeldEntry();
    addPaperExit(T + 50_000);
    store.demoOrders.set(EXIT_ID, exitRow({ status: 'unknown', attempts: 1, sentAt: T + 60_000, createdAt: T + 60_000, claimedAt: T + 60_000 }));
    venue.orderByClientIdMap.set(`XRPUSDT:${EXIT_CLIENT_ID}`, venueOrder({ status: 'EXPIRED', executedQty: 0, avgPrice: 0 }));
    requestFlatten(T + 100_000);
    await new DemoFollower(config, deps).tick(T + 101_000);
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('rejected');
    expect(store.demoOrders.get(EXIT_ID)!.reason).toBe('no_fill');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
  });

  it('109. Open rows of a dead instance are taken over and ended, then the flatten goes on', async () => {
    // Never sent, claimed 120 s ago by another instance.
    seedHeldEntry();
    addPaperExit(T + 50_000);
    store.demoOrders.set(EXIT_ID, exitRow({ claimedBy: 'inst-other-9', claimedAt: T - 19_000, createdAt: T - 19_000 }));
    requestFlatten(T + 100_000);
    await new DemoFollower(config, deps).tick(T + 101_000);
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('rejected');
    expect(store.demoOrders.get(EXIT_ID)!.reason).toBe('flattened');
    expect(store.demoOrders.get(EXIT_ID)!.claimedBy).toBe('inst-test-01');
    expect(venueCalls(venue, 'marketOrder')).toBe(1);

    // Sent 120 s ago by another instance, the venue does not know it.
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    seedHeldEntry(s, v);
    addPaperExit(T + 50_000, s);
    s.demoOrders.set(EXIT_ID, exitRow({ status: 'unknown', attempts: 1, sentAt: T - 19_000, claimedBy: 'inst-other-9', claimedAt: T - 19_000, createdAt: T - 19_000 }));
    requestFlatten(T + 100_000, s);
    await new DemoFollower(config, { ...deps, store: s, venue: v }).tick(T + 101_000);
    expect(s.demoOrders.get(EXIT_ID)!.status).toBe('rejected');
    expect(s.demoOrders.get(EXIT_ID)!.reason).toBe('not_placed');
    expect(s.demoOrders.get(EXIT_ID)!.claimedBy).toBe('inst-test-01');
    expect(venueCalls(v, 'marketOrder')).toBe(1);
  });

  it('110. Without a quote no bookkeeping row is written, and with two coins both are set right', async () => {
    seedHeldEntry();
    venue.positions = [];
    venue.bookTickerError = new Error('no quote');
    requestFlatten(T + 100_000);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    await follower.tick(T + 106_000);
    expect(adjustments()).toHaveLength(0);
    expect(store.state.flattenResult).toBeNull();
    // Not tried again at once.
    const quotes = venueCalls(venue, 'bookTicker');
    await follower.tick(T + 107_000);
    expect(venueCalls(venue, 'bookTicker')).toBe(quotes);

    // Two coins in the rows, the venue flat.
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    seedHeldEntry(s, v);
    s.demoOrders.set(
      '99999999-9999-4999-8999-999999999999',
      openRow({
        paperOrderId: '99999999-9999-4999-8999-999999999999',
        clientOrderId: 'td-99999999999949998999999999999999',
        symbol: 'BTCUSDT',
        side: 'sell',
        status: 'filled',
        attempts: 1,
        sentAt: T,
        executedQty: 0.002,
        avgPrice: 76_000,
        commission: 0.01,
      })
    );
    v.positions = [];
    requestFlatten(T + 100_000, s);
    const f = new DemoFollower(config, { ...deps, store: s, venue: v });
    await f.tick(T + 101_000);
    await f.tick(T + 106_000);
    expect(adjustments(s).map((r) => `${r.symbol}:${r.side}:${r.executedQty}`).sort()).toEqual([
      'BTCUSDT:buy:0.002',
      'XRPUSDT:sell:195.3',
    ]);
    expect(s.state.flattenResult).toBe('done');
    expect(s.auditRows.filter((a) => a.kind === 'demo_adjust')).toHaveLength(2);
  });

  it('111. One wrongly empty answer of the venue does not rewrite the rows', async () => {
    seedHeldEntry();
    requestFlatten(T + 100_000);
    const follower = new DemoFollower(config, deps);
    // The venue answers "no positions" once, although it holds one.
    venue.positions = [];
    await follower.tick(T + 101_000);
    expect(adjustments()).toHaveLength(0);
    venue.positions = [XRP_HELD];
    await follower.tick(T + 106_000);
    expect(adjustments()).toHaveLength(0);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
    // The order filled, so the rows and the flat venue agree: done, with no bookkeeping row at all.
    venue.positions = [];
    await follower.tick(T + 112_000);
    expect(adjustments()).toHaveLength(0);
    expect(store.state.flattenResult).toBe('done');
    expect(await store.sumDemoPositions()).toEqual([]);
  });

  it('111b. The two flat reads must be a settle time apart, and a position seen in between starts the count over', async () => {
    // The rows hold XRP, the venue does not (closed by hand).
    seedHeldEntry();
    venue.positions = [];
    requestFlatten(T + 100_000);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    // A position shows up in another coin and is closed by the flatten.
    venue.positions = [BTC_HELD];
    venue.marketOrderQueue.push((args: unknown) => {
      const a = args as { newClientOrderId: string; quantity: number };
      venue.positions = [];
      return venueOrder({ orderId: 801, clientOrderId: a.newClientOrderId, symbol: 'BTCUSDT', origQty: a.quantity, executedQty: a.quantity, avgPrice: 76_000 });
    });
    await follower.tick(T + 106_000);
    expect(venueCalls(venue, 'marketOrder')).toBe(1);
    expect(adjustments()).toHaveLength(0);
    // Flat again: this is the FIRST flat read of a new count, so nothing is rewritten yet.
    await follower.tick(T + 112_000);
    expect(adjustments()).toHaveLength(0);
    expect(store.state.flattenResult).toBeNull();
    await follower.tick(T + 117_000);
    expect(store.state.flattenResult).toBe('done');
    expect(adjustments().map((r) => r.symbol).sort()).toEqual(['BTCUSDT', 'XRPUSDT']);
  });

  it('112. A halt that cannot be written rejects the tick before anything is sent', async () => {
    seedHeldEntry();
    store.state.flattenRequestedAt = T + 100_000;
    store.state.flattenRequestedBy = 'owner';
    store.throwOn('haltDemo');
    const follower = new DemoFollower(config, deps);
    await expect(follower.tick(T + 101_000)).rejects.toThrow('simulated store failure');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(venueCalls(venue, 'openPositions')).toBe(0);
  });

  it('113. A flatten row left open by a request that is over is settled, never sent again, and halts nothing', async () => {
    const leftover = (over: Partial<TraderDemoOrderRecord>): TraderDemoOrderRecord =>
      openRow({
        paperOrderId: '00000000-0000-4000-9000-0000000000aa',
        clientOrderId: 'td-0000000000004000900000000000 00aa'.replace(' ', ''),
        paperPositionId: 'flatten',
        role: 'exit',
        side: 'sell',
        reduceOnly: true,
        late: true,
        claimedBy: 'inst-test-01',
        claimedAt: T,
        ...over,
      });
    const key = 'XRPUSDT:td-000000000000400090000000000000aa';
    // (a) Sent, unknown, and the venue does not know it: ended, not sent.
    seedHeldEntry();
    store.demoOrders.set('00000000-0000-4000-9000-0000000000aa', leftover({ status: 'unknown', attempts: 1, sentAt: T }));
    venue.orderByClientIdMap.set(key, null);
    await new DemoFollower(config, deps).tick(T + 40_000);
    expect(store.demoOrders.get('00000000-0000-4000-9000-0000000000aa')!.reason).toBe('flatten_ended');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.halted).toBe(false);

    // (b) The venue knows it as ended without a fill: recorded, and nothing halts.
    const s = new FakeFollowerStore();
    const v = new FakeFollowerVenue();
    seedHeldEntry(s, v);
    s.demoOrders.set('00000000-0000-4000-9000-0000000000aa', leftover({ status: 'unknown', attempts: 1, sentAt: T }));
    v.orderByClientIdMap.set(key, venueOrder({ clientOrderId: 'td-000000000000400090000000000000aa', status: 'EXPIRED', executedQty: 0, avgPrice: 0 }));
    await new DemoFollower(config, { ...deps, store: s, venue: v }).tick(T + 40_000);
    expect(s.demoOrders.get('00000000-0000-4000-9000-0000000000aa')!.status).toBe('rejected');
    expect(s.demoOrders.get('00000000-0000-4000-9000-0000000000aa')!.reason).toBe('no_fill');
    expect(s.state.halted).toBe(false);
    expect(venueCalls(v, 'marketOrder')).toBe(0);

    // (c) Never sent: ended, also in a dry run.
    const s2 = new FakeFollowerStore();
    const v2 = new FakeFollowerVenue();
    s2.demoOrders.set('00000000-0000-4000-9000-0000000000aa', leftover({}));
    await new DemoFollower({ ...config, enabled: false }, { ...deps, store: s2, venue: v2 }).tick(T + 40_000);
    expect(s2.demoOrders.get('00000000-0000-4000-9000-0000000000aa')!.reason).toBe('flatten_ended');
    expect(venueCalls(v2, 'marketOrder')).toBe(0);
  });

  it('114. A request that is replaced while the follower works is not marked handled by the old run', async () => {
    requestFlatten(T + 100_000);
    const realSum = store.sumDemoPositions.bind(store);
    store.sumDemoPositions = async () => {
      // A second request lands during this tick.
      store.state.flattenRequestedAt = T + 100_500;
      return realSum();
    };
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    expect(store.state.flattenHandledAt).toBeNull();
    expect(store.auditRows.filter((a) => a.kind === 'demo_flatten_result')).toHaveLength(0);
    // The new request gets its own run.
    store.sumDemoPositions = realSum;
    await follower.tick(T + 107_000);
    expect(store.state.flattenResult).toBe('done');
    expect(store.auditRows.filter((a) => a.kind === 'demo_flatten_result')).toHaveLength(1);
  });

  it('116. The limit of orders in all: eleven coins that never close end the request after thirty orders', async () => {
    venue.positions = Array.from({ length: 11 }, (_, i) => ({
      symbol: `C${String(i).padStart(2, '0')}USDT`,
      positionAmt: 10,
      entryPrice: 1,
      unrealizedProfit: 0,
    }));
    requestFlatten(T + 100_000);
    const follower = new DemoFollower(config, deps);
    // 36 ticks 6 s apart are 216 s, inside the deadline.
    for (let i = 0; i < 36; i++) await follower.tick(T + 101_000 + i * 6_000);
    const symbols = venue.calls.filter((c) => c.method === 'marketOrder').map((c) => (c.args as { symbol: string }).symbol);
    expect(symbols).toHaveLength(30);
    // Round robin: after 30 orders eight coins had three, three coins had two.
    const counts = new Map<string, number>();
    for (const sym of symbols) counts.set(sym, (counts.get(sym) ?? 0) + 1);
    expect(Math.max(...counts.values())).toBe(3);
    expect(Math.min(...counts.values())).toBe(2);
    expect(counts.size).toBe(11);
    expect(store.state.flattenResult).toBe('gave_up');
  });

  it('115. An exit of a position the rows hold the other way round is skipped, not sent', async () => {
    // The entry row is a filled buy, but the rows net short in that coin.
    seedHeldEntry();
    store.demoOrders.set(
      '99999999-9999-4999-8999-999999999999',
      openRow({
        paperOrderId: '99999999-9999-4999-8999-999999999999',
        clientOrderId: 'td-99999999999949998999999999999999',
        paperPositionId: 'adjustment',
        role: 'exit',
        side: 'sell',
        status: 'filled',
        executedQty: 300,
        commission: 0,
        late: true,
      })
    );
    venue.positions = [{ symbol: 'XRPUSDT', positionAmt: -104.7, entryPrice: 0.5, unrealizedProfit: 0 }];
    addPaperExit(T + 100_000);
    const follower = new DemoFollower(config, deps);
    await follower.tick(T + 101_000);
    expect(store.demoOrders.get(EXIT_ID)!.status).toBe('skipped');
    expect(store.demoOrders.get(EXIT_ID)!.reason).toBe('no_demo_position');
    expect(venueCalls(venue, 'marketOrder')).toBe(0);
    expect(store.state.halted).toBe(false);
  });
});
