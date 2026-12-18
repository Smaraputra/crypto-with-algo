// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import {
  closePosition,
  ensureTraderIndexes,
  initAccount,
  insertFill,
  insertOrder,
  insertPosition,
  insertScore,
  listAudit,
} from '@/lib/trader/store';
import { ENGINE_CHANGES, ENGINE_VERSION } from '@/lib/trader/version';
import type { ParsedCli, TraderCommand } from '@/lib/trader/cli-core';
import type { PerpScoreOutcome } from '@/lib/trader/perp-score';
import { runTraderCommand, type TraderCliDeps } from './trader';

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

describe('runTraderCommand database integration', () => {
  const fixedNow = 1763208000000;
  let topQuotes: Record<string, { bid: number; ask: number } | null> = {};
  let fakeOutcomes: PerpScoreOutcome[] = [];

  const deps: TraderCliDeps = {
    now: () => fixedNow,
    fetchTop: async (symbol: string) => topQuotes[symbol] ?? null,
    scoreBars: async () => fakeOutcomes,
  };

  beforeEach(() => {
    topQuotes = {};
    fakeOutcomes = [];
  });

  it('status on an empty database: default state, five books with zero counts, and one cli_call audit row was written', async () => {
    const parsed: ParsedCli = {
      command: { name: 'status' },
      caller: 'test-caller',
    };

    const res = (await runTraderCommand(parsed, deps, 'cli')) as {
      state: { paused: boolean; killed: boolean };
      heartbeatAgeMs: number | null;
      books: Array<{ book: string; openPositions: number; restingOrders: number }>;
      engineVersionOfCode: number;
    };

    expect(res.state.paused).toBe(false);
    expect(res.state.killed).toBe(false);
    expect(res.heartbeatAgeMs).toBeNull();
    expect(res.books).toEqual([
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
    expect(res.engineVersionOfCode).toBe(ENGINE_VERSION);

    const auditRows = await listAudit();
    expect(auditRows).toHaveLength(1);
    expect(auditRows[0]).toMatchObject({
      kind: 'cli_call',
      caller: 'test-caller',
      book: null,
      symbol: null,
      engineVersion: ENGINE_VERSION,
      t: fixedNow,
      detail: { command: 'status', args: {} },
    });
  });

  it('pause, resume, kill, unkill: each sets its flag, sets changedBy and changedAt, and writes two audit rows; kill then resume leaves killed true', async () => {
    // pause
    const p1: ParsedCli = { command: { name: 'pause' }, caller: 'op1' };
    const r1 = (await runTraderCommand(p1, deps, 'cli')) as {
      paused: boolean;
      killed: boolean;
      changedBy: string | null;
      changedAt: number | null;
    };
    expect(r1.paused).toBe(true);
    expect(r1.killed).toBe(false);
    expect(r1.changedBy).toBe('op1');
    expect(r1.changedAt).toBe(fixedNow);

    let audit = await listAudit();
    expect(audit).toHaveLength(2);
    // listAudit returns newest first
    const pauseRows = audit.map((a) => a.kind);
    expect(pauseRows).toContain('cli_call');
    expect(pauseRows).toContain('pause');

    // kill
    const p2: ParsedCli = { command: { name: 'kill' }, caller: 'op2' };
    const r2 = (await runTraderCommand(p2, deps, 'cli')) as {
      paused: boolean;
      killed: boolean;
      changedBy: string | null;
      changedAt: number | null;
    };
    expect(r2.killed).toBe(true);
    expect(r2.paused).toBe(true);
    expect(r2.changedBy).toBe('op2');
    expect(r2.changedAt).toBe(fixedNow);

    // resume (paused -> false; killed should remain true)
    const p3: ParsedCli = { command: { name: 'resume' }, caller: 'op3' };
    const r3 = (await runTraderCommand(p3, deps, 'cli')) as {
      paused: boolean;
      killed: boolean;
      changedBy: string | null;
      changedAt: number | null;
    };
    expect(r3.paused).toBe(false);
    expect(r3.killed).toBe(true);
    expect(r3.changedBy).toBe('op3');

    // unkill
    const p4: ParsedCli = { command: { name: 'unkill' }, caller: 'op4' };
    const r4 = (await runTraderCommand(p4, deps, 'cli')) as {
      paused: boolean;
      killed: boolean;
      changedBy: string | null;
      changedAt: number | null;
    };
    expect(r4.killed).toBe(false);
    expect(r4.paused).toBe(false);
    expect(r4.changedBy).toBe('op4');

    audit = await listAudit();
    expect(audit).toHaveLength(8); // 4 commands * 2 rows
  });

  it('flatten: sets paused: true and flattenRequestedAt: now, leaves killed unchanged', async () => {
    const parsed: ParsedCli = { command: { name: 'flatten' }, caller: 'desk' };
    const res = (await runTraderCommand(parsed, deps, 'cli')) as {
      paused: boolean;
      killed: boolean;
      flattenRequestedAt: number | null;
      changedBy: string | null;
      changedAt: number | null;
    };

    expect(res.paused).toBe(true);
    expect(res.flattenRequestedAt).toBe(fixedNow);
    expect(res.killed).toBe(false);
    expect(res.changedBy).toBe('desk');
    expect(res.changedAt).toBe(fixedNow);

    const audit = await listAudit();
    expect(audit).toHaveLength(2);
    const kinds = audit.map((a) => a.kind);
    expect(kinds).toContain('cli_call');
    expect(kinds).toContain('flatten');
  });

  it('account --book control: with open long, closed position and fetchTop 103.9/104.1; handles null top and missing account', async () => {
    // Missing account row returns { book: 'control', account: null }
    const pEmpty: ParsedCli = { command: { name: 'account', book: 'control' }, caller: 'test' };
    const resEmpty = (await runTraderCommand(pEmpty, deps, 'cli')) as { book: string; account: null };
    expect(resEmpty).toEqual({ book: 'control', account: null });

    // Seed account row
    await initAccount({
      book: 'control',
      startBalance: 1000,
      leverage: 1,
      dayKey: '2026-11-15',
      equityAtDayStart: 1000,
      dayLowEquity: 1000,
      updatedAt: fixedNow,
    });

    // Seed one closed position with realisedPnl: -2
    await insertPosition({
      positionId: 'pos-closed',
      book: 'control',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'ETHUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: fixedNow - 10_000,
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
    await closePosition('pos-closed', {
      exitPrice: 98,
      exitT: fixedNow - 5_000,
      exitReason: 'stop',
      fees: 0,
      funding: 0,
      realisedPnl: -2,
    });

    // Seed one open long: entry 100, qty 1, leverage 1, fees 0.05, funding 0.01
    await insertPosition({
      positionId: 'pos-open',
      book: 'control',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: fixedNow - 1_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0.01,
      realisedPnl: null,
    });

    // Top quotes for BTCUSDT: 103.9 / 104.1 (mid = 104)
    topQuotes['BTCUSDT'] = { bid: 103.9, ask: 104.1 };

    const pActive: ParsedCli = { command: { name: 'account', book: 'control' }, caller: 'test' };
    const resActive = (await runTraderCommand(pActive, deps, 'cli')) as {
      book: string;
      startBalance: number;
      leverage: number;
      dayKey: string;
      equityAtDayStart: number;
      dayLowEquity: number;
      realisedClosed: number;
      closedPositions: number;
      fundingPaidOpen: number;
      feesPaidOpen: number;
      view: {
        ok: boolean;
        account?: {
          equity: number;
          marginUsed: number;
        };
        positions?: Array<{
          markPrice: number;
          liquidationPrice: number | null;
        }>;
      };
    };

    expect(resActive.view.ok).toBe(true);
    // equity is 1000 - 2 - 0.06 + 4 = 1001.94
    expect(resActive.view.account?.equity).toBeCloseTo(1001.94, 2);
    expect(resActive.view.account?.marginUsed).toBe(100);
    expect(resActive.view.positions?.[0].markPrice).toBe(104);
    expect(resActive.view.positions?.[0].liquidationPrice).toBeNull();
    expect(resActive.realisedClosed).toBe(-2);
    expect(resActive.closedPositions).toBe(1);
    expect(resActive.fundingPaidOpen).toBeCloseTo(0.01, 4);
    expect(resActive.feesPaidOpen).toBeCloseTo(0.05, 4);

    // With fetchTop returning null the view is { ok: false, reason: 'no_mark', ... }
    topQuotes['BTCUSDT'] = null;
    const resNoMark = (await runTraderCommand(pActive, deps, 'cli')) as {
      view: { ok: boolean; reason?: string };
    };
    expect(resNoMark.view.ok).toBe(false);
    expect(resNoMark.view.reason).toBe('no_mark');
  });

  it('positions, orders, scores honour query filters', async () => {
    // Seed positions
    await insertPosition({
      positionId: 'p-1',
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
    });
    await insertPosition({
      positionId: 'p-2',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'ETHUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: 2000,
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

    const positions = (await runTraderCommand(
      { command: { name: 'positions', book: 'control', status: 'open' }, caller: 'c' },
      deps, 'cli'
    )) as Array<{ positionId: string }>;
    expect(positions).toHaveLength(1);
    expect(positions[0].positionId).toBe('p-1');

    // Seed orders
    await insertOrder({
      orderId: 'o-1',
      book: 'control',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: 1,
      status: 'filled',
      positionId: 'p-1',
      signalBarT: 500,
      replacesOrderId: null,
      reason: 'test',
      createdAt: 1000,
      expiresAt: null,
      closedAt: 1000,
      closeReason: 'filled',
    });
    await insertOrder({
      orderId: 'o-2',
      book: 'control',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: 1,
      status: 'filled',
      positionId: null,
      signalBarT: 2500,
      replacesOrderId: null,
      reason: 'test',
      createdAt: 3000,
      expiresAt: null,
      closedAt: 3000,
      closeReason: 'filled',
    });

    const orders = (await runTraderCommand(
      { command: { name: 'orders', fromMs: 500, toMs: 2000 }, caller: 'c' },
      deps, 'cli'
    )) as Array<{ orderId: string }>;
    expect(orders).toHaveLength(1);
    expect(orders[0].orderId).toBe('o-1');

    // Seed scores
    await insertScore({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT: 1000,
      engineVersion: 1,
      source: 'perp',
      score: 30,
      tier: 'tier_1',
      components: [],
      inputs: { candles: 10, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
      spotScore: null,
      createdAt: 1100,
    });
    await insertScore({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT: 2000,
      engineVersion: 1,
      source: 'perp',
      score: 40,
      tier: 'tier_1',
      components: [],
      inputs: { candles: 10, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
      spotScore: null,
      createdAt: 2100,
    });
    await insertScore({
      symbol: 'ETHUSDT',
      interval: '4h',
      barT: 2000,
      engineVersion: 1,
      source: 'perp',
      score: 10,
      tier: 'tier_3',
      components: [],
      inputs: { candles: 10, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
      spotScore: null,
      createdAt: 2100,
    });

    const scores = (await runTraderCommand(
      { command: { name: 'scores', symbol: 'BTCUSDT' }, caller: 'c' },
      deps, 'cli'
    )) as Array<{ barT: number; score: number }>;
    expect(scores).toHaveLength(2);
    expect(scores[0].barT).toBe(2000); // newest first
    expect(scores[1].barT).toBe(1000);
  });

  it('explain of an entry order returns order, fill, position and score; unknown id returns null', async () => {
    // Unknown id returns null
    const resNull = await runTraderCommand(
      { command: { name: 'explain', orderId: 'unknown' }, caller: 'c' },
      deps, 'cli'
    );
    expect(resNull).toBeNull();

    // Stored order, fill, position, score
    const barT = 1000;
    await insertScore({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      engineVersion: 1,
      source: 'perp',
      score: 35,
      tier: 'tier_1',
      components: [],
      inputs: { candles: 10, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
      spotScore: null,
      createdAt: barT + 100,
    });

    await insertPosition({
      positionId: 'pos-10',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: barT + 200,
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
    });

    await insertOrder({
      orderId: 'ord-10',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: 1,
      status: 'filled',
      positionId: 'pos-10',
      signalBarT: barT,
      replacesOrderId: null,
      reason: 'control entry',
      createdAt: barT + 150,
      expiresAt: null,
      closedAt: barT + 200,
      closeReason: 'filled',
    });

    await insertFill({
      fillId: 'fill-10',
      orderId: 'ord-10',
      book: 'control',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'buy',
      price: 100,
      qty: 1,
      fee: 0.05,
      liquidity: 'taker',
      t: barT + 200,
      bid: 99.9,
      ask: 100.1,
    });

    const exp = (await runTraderCommand(
      { command: { name: 'explain', orderId: 'ord-10' }, caller: 'c' },
      deps, 'cli'
    )) as {
      order: { orderId: string };
      fills: Array<{ fillId: string }>;
      position: { positionId: string } | null;
      score: { score: number } | null;
    };

    expect(exp).not.toBeNull();
    expect(exp.order.orderId).toBe('ord-10');
    expect(exp.fills).toHaveLength(1);
    expect(exp.fills[0].fillId).toBe('fill-10');
    expect(exp.position?.positionId).toBe('pos-10');
    expect(exp.score?.score).toBe(35);
  });

  it('evaluate BTCUSDT: with score 40 decision holds long intent and no state stored; with skipped outcome decision holds no_score skip', async () => {
    // 4h interval = 14_400_000
    // At fixedNow = 1763208000000 (which is 2026-11-15T12:00:00Z)
    // Last closed bar is Math.floor(now / barMs) * barMs - barMs = 12:00 - 4h = 08:00 UTC (1763193600000)
    const expectedBarT = Math.floor(fixedNow / 14_400_000) * 14_400_000 - 14_400_000;

    fakeOutcomes = [
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT: expectedBarT,
        score: 40,
        tier: 'tier_1',
        confidence: 0.8,
        components: [],
        inputs: { candles: 10, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
      },
    ];

    const res = (await runTraderCommand(
      { command: { name: 'evaluate', symbol: 'BTCUSDT' }, caller: 'evaluator' },
      deps, 'cli'
    )) as {
      symbol: string;
      barT: number;
      outcome: PerpScoreOutcome;
      decision: {
        intents: Array<{ symbol: string; side: string }>;
        skips: Array<{ symbol: string; reason: string }>;
      };
      note: string;
    };

    expect(res.symbol).toBe('BTCUSDT');
    expect(res.barT).toBe(expectedBarT);
    expect(res.note).toBe('dry run on perpetual bars, nothing stored');
    expect(res.decision.intents).toHaveLength(1);
    expect(res.decision.intents[0].side).toBe('long');

    // Database holds NO score row, order or position afterwards (only the audit row)
    const auditRows = await listAudit();
    expect(auditRows).toHaveLength(1);
    expect(auditRows[0].kind).toBe('cli_call');
    expect(auditRows[0].symbol).toBe('BTCUSDT');

    // Test with skipped outcome
    fakeOutcomes = [
      {
        status: 'skipped',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT: expectedBarT,
        reason: 'insufficient_candles',
        detail: 'missing',
      },
    ];

    const resSkip = (await runTraderCommand(
      { command: { name: 'evaluate', symbol: 'BTCUSDT' }, caller: 'evaluator' },
      deps, 'cli'
    )) as {
      decision: {
        intents: unknown[];
        skips: Array<{ symbol: string; reason: string }>;
      };
    };
    expect(resSkip.decision.intents).toHaveLength(0);
    expect(resSkip.decision.skips[0].reason).toBe('no_score');
  });

  it('changes returns ENGINE_CHANGES', async () => {
    const res = await runTraderCommand({ command: { name: 'changes' }, caller: 'c' }, deps, 'cli');
    expect(res).toEqual(ENGINE_CHANGES);
  });

  it('runTraderCommand with a command object that carries a bad book (cast) rejects with RangeError', async () => {
    const badCommand = {
      name: 'account',
      book: 'not-a-real-book',
    } as unknown as TraderCommand;
    await expect(
      runTraderCommand({ command: badCommand, caller: 'c' }, deps, 'cli')
    ).rejects.toThrow(RangeError);
  });
});
