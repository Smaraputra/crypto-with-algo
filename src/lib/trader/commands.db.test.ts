// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { ensureTraderIndexes, getEngineState, listAudit } from '@/lib/trader/store';
import { TraderState } from '@/lib/models/trader-state';
import { scorePerpBars } from '@/lib/trader/perp-score';
import { TraderDemoStateModel } from '@/lib/models/trader-demo-state';
import {
  ensureDemoIndexes,
  getDemoOrder,
  getDemoState,
  haltDemo,
  insertDemoOrder,
} from '@/lib/trader/demo/store';
import type { TraderDemoOrderRecord, TraderDemoState } from '@/lib/trader/demo/types';
import {
  CliOnlyCommandError,
  defaultTraderDeps,
  runTraderCommand,
  type TraderCallVia,
  type TraderCliDeps,
} from './commands';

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
  await ensureDemoIndexes();
});

describe('runTraderCommand and defaultTraderDeps', () => {
  const fixedNow = 1763208000000;
  const deps: TraderCliDeps = {
    now: () => fixedNow,
    fetchTop: async () => null,
    scoreBars: scorePerpBars,
  };

  it('1. status with "cli" writes exactly one audit row with kind cli_call', async () => {
    await runTraderCommand({ command: { name: 'status' }, caller: 'cli-user' }, deps, 'cli');

    const audit = await listAudit();
    expect(audit).toHaveLength(1);
    expect(audit[0].kind).toBe('cli_call');
    expect(audit[0].caller).toBe('cli-user');
  });

  it('2. status with "api" writes exactly one audit row with kind api_call, caller as given, detail equal to { command: "status", args: {} }', async () => {
    await runTraderCommand({ command: { name: 'status' }, caller: 'api-caller' }, deps, 'api');

    const audit = await listAudit();
    expect(audit).toHaveLength(1);
    expect(audit[0].kind).toBe('api_call');
    expect(audit[0].caller).toBe('api-caller');
    expect(audit[0].detail).toEqual({ command: 'status', args: {} });
  });

  it('3. pause with "api" writes two rows, kinds api_call and pause, and the state has paused: true, changedBy equal to the caller', async () => {
    await runTraderCommand({ command: { name: 'pause' }, caller: 'remote-admin' }, deps, 'api');

    const audit = await listAudit();
    expect(audit).toHaveLength(2);
    const kinds = audit.map((a) => a.kind);
    expect(kinds).toContain('api_call');
    expect(kinds).toContain('pause');
    const controlRow = audit.find((row) => row.kind === 'pause');
    expect(controlRow?.detail).toEqual({ command: 'pause', args: {}, via: 'api' });
    expect(controlRow?.caller).toBe('remote-admin');

    const state = await getEngineState();
    expect(state.paused).toBe(true);
    expect(state.changedBy).toBe('remote-admin');
  });

  it('4. A via of "web" (cast) rejects with a RangeError, and no audit row and no state row exist afterwards', async () => {
    await expect(
      runTraderCommand(
        { command: { name: 'pause' }, caller: 'intruder' },
        deps,
        'web' as unknown as TraderCallVia
      )
    ).rejects.toThrow(RangeError);

    const audit = await listAudit();
    expect(audit).toHaveLength(0);

    // No state row was written in database
    expect(await TraderState.countDocuments()).toBe(0);
  });

  it('4a. unkill reached with via "api" rejects with CliOnlyCommandError before any write, and the CLI can still undo the kill', async () => {
    await runTraderCommand({ command: { name: 'kill' }, caller: 'owner' }, deps, 'cli');
    const rowsAfterKill = (await listAudit()).length;

    await expect(
      runTraderCommand({ command: { name: 'unkill' }, caller: 'remote-admin' }, deps, 'api')
    ).rejects.toThrow(CliOnlyCommandError);

    expect((await getEngineState()).killed).toBe(true);
    expect((await getEngineState()).changedBy).toBe('owner');
    expect((await listAudit()).length).toBe(rowsAfterKill);

    await runTraderCommand({ command: { name: 'unkill' }, caller: 'owner' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(false);
    const unkillRows = await listAudit({ kind: 'unkill' });
    expect(unkillRows).toHaveLength(1);
    expect(unkillRows[0].detail).toEqual({ command: 'unkill', args: {}, via: 'cli' });
  });

  it('4b. a control typed in the CLI says via cli on its control row', async () => {
    await runTraderCommand({ command: { name: 'kill' }, caller: 'owner' }, deps, 'cli');

    expect(await TraderState.countDocuments()).toBe(1);
    const audit = await listAudit({ kind: 'kill' });
    expect(audit).toHaveLength(1);
    expect(audit[0].detail).toEqual({ command: 'kill', args: {}, via: 'cli' });
  });

  it('5. defaultTraderDeps() returns an object with functions now, fetchTop, scoreBars, and scoreBars is scorePerpBars', () => {
    const prodDeps = defaultTraderDeps();
    expect(typeof prodDeps.now).toBe('function');
    expect(typeof prodDeps.fetchTop).toBe('function');
    expect(typeof prodDeps.scoreBars).toBe('function');
    expect(prodDeps.scoreBars).toBe(scorePerpBars);
  });

  it('9. demo with "cli" on an empty database returns default state, empty positions/rows, truncated false, 7-day window, one cli_call audit row', async () => {
    const res = (await runTraderCommand(
      { command: { name: 'demo' }, caller: 'cli-user' },
      deps,
      'cli'
    )) as {
      state: { halted: boolean };
      positions: unknown[];
      fromMs: number;
      toMs: number;
      summary: { rows: number };
      rows: unknown[];
      truncated: boolean;
      note: string;
    };

    expect(res.state.halted).toBe(false);
    expect(res.positions).toEqual([]);
    expect(res.summary.rows).toBe(0);
    expect(res.rows).toEqual([]);
    expect(res.truncated).toBe(false);
    expect(res.toMs).toBe(fixedNow + 1);
    expect(res.fromMs).toBe(res.toMs - 7 * 86_400_000);

    const audit = await listAudit();
    expect(audit).toHaveLength(1);
    expect(audit[0].kind).toBe('cli_call');
    expect(audit[0].caller).toBe('cli-user');
    expect(audit[0].detail).toEqual({ command: 'demo', args: {} });
  });

  it('10. demo over a seeded database: default window leaves old row out, positions over all rows, rows newest first, limit returns subset while summary unchanged', async () => {
    const rowNewFilled: TraderDemoOrderRecord = {
      paperOrderId: 'ord-filled-1',
      paperPositionId: 'pos-1',
      book: 'control',
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-filled-1',
      paperQty: 195.3,
      paperPrice: 0.512,
      paperT: fixedNow - 1_000,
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
      venueBid: null,
      venueAsk: null,
      attempts: 1,
      claimedBy: null,
      claimedAt: null,
      sentAt: fixedNow - 1_000,
      venueT: fixedNow - 900,
      late: false,
      createdAt: fixedNow - 1_000,
      updatedAt: fixedNow - 1_000,
    };

    const rowNewSkipped: TraderDemoOrderRecord = {
      paperOrderId: 'ord-skipped-1',
      paperPositionId: 'pos-2',
      book: 'control',
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-skipped-1',
      paperQty: 100,
      paperPrice: 0.512,
      paperT: fixedNow - 2_000,
      qty: null,
      reduceOnly: false,
      status: 'skipped',
      reason: 'stale',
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
      createdAt: fixedNow - 2_000,
      updatedAt: fixedNow - 2_000,
    };

    const eightDaysAgo = fixedNow - 8 * 86_400_000;
    const rowOldFilled: TraderDemoOrderRecord = {
      paperOrderId: 'ord-old-1',
      paperPositionId: 'pos-old',
      book: 'control',
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-old-1',
      paperQty: 50,
      paperPrice: 0.51,
      paperT: eightDaysAgo,
      qty: 50,
      reduceOnly: false,
      status: 'filled',
      reason: null,
      venueCode: null,
      venueOrderId: 99,
      venueStatus: 'FILLED',
      executedQty: 50,
      avgPrice: 0.5105,
      commission: null,
      venueBid: null,
      venueAsk: null,
      attempts: 1,
      claimedBy: null,
      claimedAt: null,
      sentAt: eightDaysAgo,
      venueT: eightDaysAgo + 100,
      late: false,
      createdAt: eightDaysAgo,
      updatedAt: eightDaysAgo,
    };

    await insertDemoOrder(rowNewFilled);
    await insertDemoOrder(rowNewSkipped);
    await insertDemoOrder(rowOldFilled);

    const res = (await runTraderCommand(
      { command: { name: 'demo', limit: 1 }, caller: 'cli-user' },
      deps,
      'cli'
    )) as {
      positions: Array<{ symbol: string; qty: number }>;
      summary: { rows: number; byStatus: { filled: number }; skipReasons: Record<string, number> };
      rows: TraderDemoOrderRecord[];
    };

    // Default window leaves old row out
    expect(res.summary.rows).toBe(2);
    expect(res.summary.byStatus.filled).toBe(1);
    expect(res.summary.skipReasons).toEqual({ stale: 1 });

    // Positions hold XRPUSDT with 195.3 plus old row's quantity (50) = 245.3
    expect(res.positions).toHaveLength(1);
    expect(res.positions[0].symbol).toBe('XRPUSDT');
    expect(res.positions[0].qty).toBeCloseTo(245.3, 6);

    // Limit 1 returns 1 row (newest first, which is rowNewFilled)
    expect(res.rows).toHaveLength(1);
    expect(res.rows[0].paperOrderId).toBe('ord-filled-1');
  });

  it('11. demo-halt with "api": changed true, state halted with reason operator, two audit rows. Second demo-halt answers changed false keeping haltedAt', async () => {
    const res1 = (await runTraderCommand(
      { command: { name: 'demo-halt' }, caller: 'remote-admin' },
      deps,
      'api'
    )) as { changed: boolean; state: { halted: boolean; haltReason: string; haltedAt: number } };

    expect(res1.changed).toBe(true);
    expect(res1.state.halted).toBe(true);
    expect(res1.state.haltReason).toBe('operator');
    expect(res1.state.haltedAt).toBe(fixedNow);

    const audit = await listAudit();
    expect(audit).toHaveLength(2);
    const kinds = audit.map((a) => a.kind);
    expect(kinds).toContain('api_call');
    expect(kinds).toContain('demo_halt');
    const haltRow = audit.find((a) => a.kind === 'demo_halt');
    expect(haltRow?.detail).toEqual({
      command: 'demo-halt',
      args: {},
      via: 'api',
    });

    // Move clock slightly for second halt
    const depsLater: TraderCliDeps = {
      ...deps,
      now: () => fixedNow + 5000,
    };

    const res2 = (await runTraderCommand(
      { command: { name: 'demo-halt' }, caller: 'remote-admin' },
      depsLater,
      'api'
    )) as { changed: boolean; state: { halted: boolean; haltReason: string; haltedAt: number } };

    expect(res2.changed).toBe(false);
    expect(res2.state.halted).toBe(true);
    expect(res2.state.haltReason).toBe('operator');
    expect(res2.state.haltedAt).toBe(fixedNow);
  });

  it('12. demo-unhalt with "api" rejects with CliOnlyCommandError before write; with "cli" clears halt, sets changedBy and writes audit', async () => {
    await runTraderCommand({ command: { name: 'demo-halt' }, caller: 'owner' }, deps, 'cli');
    const rowsAfterHalt = (await listAudit()).length;

    await expect(
      runTraderCommand({ command: { name: 'demo-unhalt' }, caller: 'remote-admin' }, deps, 'api')
    ).rejects.toThrow(CliOnlyCommandError);

    const stateStillHalted = await getDemoState();
    expect(stateStillHalted.halted).toBe(true);
    expect((await listAudit()).length).toBe(rowsAfterHalt);

    const resUnhalt = (await runTraderCommand(
      { command: { name: 'demo-unhalt' }, caller: 'owner' },
      deps,
      'cli'
    )) as { halted: boolean; changedBy: string };

    expect(resUnhalt.halted).toBe(false);
    expect(resUnhalt.changedBy).toBe('owner');

    const unhaltRows = await listAudit({ kind: 'demo_unhalt' });
    expect(unhaltRows).toHaveLength(1);
    expect(unhaltRows[0].detail).toEqual({ command: 'demo-unhalt', args: {}, via: 'cli' });
  });

  it('13. demo-unhalt gives open rows a fresh count and nothing else', async () => {
    const pendingRow: TraderDemoOrderRecord = {
      paperOrderId: 'ord-pending-1',
      paperPositionId: 'pos-p1',
      book: 'control',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-pending-1',
      paperQty: 1,
      paperPrice: 50000,
      paperT: 1,
      qty: 1,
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
      attempts: 3,
      claimedBy: 'instance-0001',
      claimedAt: 5,
      sentAt: 5,
      venueT: null,
      late: false,
      createdAt: 1,
      updatedAt: 5,
    };

    const filledRow: TraderDemoOrderRecord = {
      paperOrderId: 'ord-filled-2',
      paperPositionId: 'pos-f1',
      book: 'control',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-filled-2',
      paperQty: 1,
      paperPrice: 50000,
      paperT: 1,
      qty: 1,
      reduceOnly: false,
      status: 'filled',
      reason: null,
      venueCode: null,
      venueOrderId: 10,
      venueStatus: 'FILLED',
      executedQty: 1,
      avgPrice: 50000,
      commission: null,
      venueBid: null,
      venueAsk: null,
      attempts: 2,
      claimedBy: null,
      claimedAt: null,
      sentAt: 1,
      venueT: 1,
      late: false,
      createdAt: 1,
      updatedAt: 1,
    };

    await insertDemoOrder(pendingRow);
    await insertDemoOrder(filledRow);

    await runTraderCommand({ command: { name: 'demo-halt' }, caller: 'owner' }, deps, 'cli');
    await runTraderCommand({ command: { name: 'demo-unhalt' }, caller: 'owner' }, deps, 'cli');

    const checkedPending = await getDemoOrder('ord-pending-1');
    expect(checkedPending?.attempts).toBe(0);
    expect(checkedPending?.claimedBy).toBe('instance-0001');
    expect(checkedPending?.claimedAt).toBe(5);
    expect(checkedPending?.sentAt).toBe(5);

    const checkedFilled = await getDemoOrder('ord-filled-2');
    expect(checkedFilled?.attempts).toBe(2);
  });

  it('13b. demo-unhalt (cli) while nothing is halted: state unchanged, pending row keeps attempts, audit holds cli_call and demo_unhalt', async () => {
    const pendingRow: TraderDemoOrderRecord = {
      paperOrderId: 'ord-pending-keep',
      paperPositionId: 'pos-keep',
      book: 'control',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'td-pending-keep',
      paperQty: 1,
      paperPrice: 50000,
      paperT: 1,
      qty: 1,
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
      attempts: 3,
      claimedBy: null,
      claimedAt: null,
      sentAt: null,
      venueT: null,
      late: false,
      createdAt: 1,
      updatedAt: 1,
    };

    await insertDemoOrder(pendingRow);

    const res = (await runTraderCommand(
      { command: { name: 'demo-unhalt' }, caller: 'cli-user' },
      deps,
      'cli'
    )) as { halted: boolean; changedBy: string | null };

    expect(res.halted).toBe(false);
    expect(res.changedBy).toBeNull();
    // No state row was created on empty database
    expect(await TraderDemoStateModel.countDocuments()).toBe(0);

    const checked = await getDemoOrder('ord-pending-keep');
    expect(checked?.attempts).toBe(3);

    const audit = await listAudit();
    const kinds = audit.map((a) => a.kind);
    expect(kinds).toContain('cli_call');
    expect(kinds).toContain('demo_unhalt');
  });

  it('13c. no demo command sends an index command: on a state collection without its index, two demo-halt calls leave one row and the index list unchanged', async () => {
    await TraderDemoStateModel.collection.dropIndexes();
    await TraderDemoStateModel.collection.insertOne({ key: 'placeholder-so-the-collection-exists' });
    await TraderDemoStateModel.collection.deleteMany({});
    const before = (await TraderDemoStateModel.collection.indexes()).map((i) => i.name).sort();

    await runTraderCommand({ command: { name: 'demo-halt' }, caller: 'cli-user' }, deps, 'cli');
    await runTraderCommand({ command: { name: 'demo-halt' }, caller: 'cli-user' }, deps, 'cli');
    await runTraderCommand({ command: { name: 'demo' }, caller: 'cli-user' }, deps, 'cli');
    await runTraderCommand({ command: { name: 'demo-unhalt' }, caller: 'cli-user' }, deps, 'cli');

    expect(await TraderDemoStateModel.countDocuments()).toBe(1);
    expect((await TraderDemoStateModel.collection.indexes()).map((i) => i.name).sort()).toEqual(before);
    expect(before).toEqual(['_id_']);
  });

  it('13d. demo-halt still halts when the state collection holds two rows and no unique index (review 2026-11-16)', async () => {
    await TraderDemoStateModel.collection.dropIndexes();
    await TraderDemoStateModel.collection.insertOne({ key: 'demo', halted: false, heartbeatAt: 5 });
    await TraderDemoStateModel.collection.insertOne({ key: 'demo', halted: false, heartbeatAt: 6 });

    for (const via of ['api', 'cli'] as const) {
      await TraderDemoStateModel.collection.updateMany({}, { $set: { halted: false } });
      const res = (await runTraderCommand({ command: { name: 'demo-halt' }, caller: 'owner' }, deps, via)) as {
        changed: boolean;
        state: { halted: boolean; haltReason: string };
      };
      expect(res.changed, via).toBe(true);
      expect(res.state.halted, via).toBe(true);
      expect((await getDemoState()).halted, via).toBe(true);
    }
    expect(await listAudit({ kind: 'demo_halt' })).toHaveLength(2);

    // And the CLI unhalt clears every row.
    const after = (await runTraderCommand({ command: { name: 'demo-unhalt' }, caller: 'owner' }, deps, 'cli')) as {
      halted: boolean;
    };
    expect(after.halted).toBe(false);
    const raw = await TraderDemoStateModel.collection.find({ key: 'demo' }).toArray();
    expect(raw).toHaveLength(2);
    expect(raw.every((r) => r.halted === false)).toBe(true);
  });

  it('13e. demo returns 50 rows by default and says truncated only when the summary read its full 1000 rows', async () => {
    const base = {
      paperPositionId: 'pos-x',
      book: 'control' as const,
      engineVersion: 1,
      symbol: 'XRPUSDT',
      side: 'buy' as const,
      role: 'entry' as const,
      paperQty: 10,
      paperPrice: 0.5,
      qty: null,
      reduceOnly: false,
      status: 'skipped' as const,
      reason: 'stale',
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
    };
    const docs = (n: number, offset: number) =>
      Array.from({ length: n }, (_, i) => ({
        ...base,
        paperOrderId: `ord-bulk-${offset + i}`,
        clientOrderId: `td-bulk-${offset + i}`,
        paperT: fixedNow - 10_000 - (offset + i),
        createdAt: fixedNow - 10_000 - (offset + i),
        updatedAt: fixedNow - 10_000 - (offset + i),
      }));
    type DemoAnswer = { rows: unknown[]; truncated: boolean; summary: { rows: number } };

    await TraderDemoStateModel.db.collection('traderdemoorders').insertMany(docs(999, 0));
    const under = (await runTraderCommand({ command: { name: 'demo' }, caller: 'cli-user' }, deps, 'cli')) as DemoAnswer;
    expect(under.rows).toHaveLength(50);
    expect(under.summary.rows).toBe(999);
    expect(under.truncated).toBe(false);

    await TraderDemoStateModel.db.collection('traderdemoorders').insertMany(docs(2, 999));
    const over = (await runTraderCommand({ command: { name: 'demo' }, caller: 'cli-user' }, deps, 'cli')) as DemoAnswer;
    expect(over.rows).toHaveLength(50);
    expect(over.summary.rows).toBe(1000);
    expect(over.truncated).toBe(true);
  });

  it('14. No demo command changes the engine state row: after kill then demo-halt, demo-unhalt (cli) and demo, getEngineState().killed is still true and changedBy is still the kills caller', async () => {
    await runTraderCommand({ command: { name: 'kill' }, caller: 'killer' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getEngineState()).changedBy).toBe('killer');

    await runTraderCommand({ command: { name: 'demo-halt' }, caller: 'halver' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getEngineState()).changedBy).toBe('killer');

    await runTraderCommand({ command: { name: 'demo-unhalt' }, caller: 'unhalver' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getEngineState()).changedBy).toBe('killer');

    await runTraderCommand({ command: { name: 'demo' }, caller: 'reader' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getEngineState()).changedBy).toBe('killer');
  });

  it('5. demo-flatten with "api" on an empty database: the result has haltChanged true, the state is halted with the reason flatten, flattenRequestedAt equals the fixed now, flattenRequestedBy equals the caller, flattenHandledAt and flattenResult are null. The audit holds an api_call row and a demo_flatten row whose detail is { command: "demo-flatten", args: {}, via: "api" }', async () => {
    const res = (await runTraderCommand(
      { command: { name: 'demo-flatten' }, caller: 'remote-admin' },
      deps,
      'api'
    )) as { haltChanged: boolean; state: TraderDemoState };

    expect(res.haltChanged).toBe(true);
    expect(res.state.halted).toBe(true);
    expect(res.state.haltReason).toBe('flatten');
    expect(res.state.haltedAt).toBe(fixedNow);
    expect(res.state.flattenRequestedAt).toBe(fixedNow);
    expect(res.state.flattenRequestedBy).toBe('remote-admin');
    expect(res.state.flattenHandledAt).toBeNull();
    expect(res.state.flattenResult).toBeNull();

    const storedState = await getDemoState();
    expect(storedState.halted).toBe(true);
    expect(storedState.haltReason).toBe('flatten');
    expect(storedState.haltedAt).toBe(fixedNow);
    expect(storedState.flattenRequestedAt).toBe(fixedNow);
    expect(storedState.flattenRequestedBy).toBe('remote-admin');
    expect(storedState.flattenHandledAt).toBeNull();
    expect(storedState.flattenResult).toBeNull();

    const audit = await listAudit();
    expect(audit).toHaveLength(2);
    const kinds = audit.map((a) => a.kind);
    expect(kinds).toContain('api_call');
    expect(kinds).toContain('demo_flatten');
    const flattenRow = audit.find((a) => a.kind === 'demo_flatten');
    expect(flattenRow?.detail).toEqual({
      command: 'demo-flatten',
      args: {},
      via: 'api',
    });
  });

  it('6. demo-flatten on a follower that is already halted with the reason position_mismatch: haltChanged false, the reason and haltedAt are unchanged, the request is recorded', async () => {
    await haltDemo({ reason: 'position_mismatch', now: fixedNow - 1000 });

    const res = (await runTraderCommand(
      { command: { name: 'demo-flatten' }, caller: 'remote-admin' },
      deps,
      'api'
    )) as { haltChanged: boolean; state: TraderDemoState };

    expect(res.haltChanged).toBe(false);
    expect(res.state.halted).toBe(true);
    expect(res.state.haltReason).toBe('position_mismatch');
    expect(res.state.haltedAt).toBe(fixedNow - 1000);
    expect(res.state.flattenRequestedAt).toBe(fixedNow);
    expect(res.state.flattenRequestedBy).toBe('remote-admin');
    expect(res.state.flattenHandledAt).toBeNull();
    expect(res.state.flattenResult).toBeNull();

    const stored = await getDemoState();
    expect(stored.halted).toBe(true);
    expect(stored.haltReason).toBe('position_mismatch');
    expect(stored.haltedAt).toBe(fixedNow - 1000);
    expect(stored.flattenRequestedAt).toBe(fixedNow);
    expect(stored.flattenRequestedBy).toBe('remote-admin');
  });

  it('7. A second demo-flatten 5 s later replaces the request time and keeps the halt', async () => {
    await runTraderCommand(
      { command: { name: 'demo-flatten' }, caller: 'first-caller' },
      deps,
      'api'
    );

    const depsLater: TraderCliDeps = {
      ...deps,
      now: () => fixedNow + 5000,
    };

    const res2 = (await runTraderCommand(
      { command: { name: 'demo-flatten' }, caller: 'second-caller' },
      depsLater,
      'api'
    )) as { haltChanged: boolean; state: TraderDemoState };

    expect(res2.haltChanged).toBe(false);
    expect(res2.state.halted).toBe(true);
    expect(res2.state.haltReason).toBe('flatten');
    expect(res2.state.haltedAt).toBe(fixedNow);
    expect(res2.state.flattenRequestedAt).toBe(fixedNow + 5000);
    expect(res2.state.flattenRequestedBy).toBe('second-caller');
    expect(res2.state.flattenHandledAt).toBeNull();
    expect(res2.state.flattenResult).toBeNull();
  });

  it('8. demo-flatten then demo-unhalt with "api": the unhalt is refused with CliOnlyCommandError and the state is still halted with the request pending. With "cli" the unhalt clears the halt and the request is STILL pending (the four flatten fields unchanged)', async () => {
    await runTraderCommand(
      { command: { name: 'demo-flatten' }, caller: 'operator' },
      deps,
      'api'
    );

    await expect(
      runTraderCommand({ command: { name: 'demo-unhalt' }, caller: 'operator' }, deps, 'api')
    ).rejects.toThrow(CliOnlyCommandError);

    const stateStillHalted = await getDemoState();
    expect(stateStillHalted.halted).toBe(true);
    expect(stateStillHalted.haltReason).toBe('flatten');
    expect(stateStillHalted.flattenRequestedAt).toBe(fixedNow);
    expect(stateStillHalted.flattenRequestedBy).toBe('operator');
    expect(stateStillHalted.flattenHandledAt).toBeNull();
    expect(stateStillHalted.flattenResult).toBeNull();

    const resUnhalt = (await runTraderCommand(
      { command: { name: 'demo-unhalt' }, caller: 'owner' },
      deps,
      'cli'
    )) as { halted: boolean; changedBy: string };

    expect(resUnhalt.halted).toBe(false);
    expect(resUnhalt.changedBy).toBe('owner');

    const stateAfterCliUnhalt = await getDemoState();
    expect(stateAfterCliUnhalt.halted).toBe(false);
    expect(stateAfterCliUnhalt.flattenRequestedAt).toBe(fixedNow);
    expect(stateAfterCliUnhalt.flattenRequestedBy).toBe('operator');
    expect(stateAfterCliUnhalt.flattenHandledAt).toBeNull();
    expect(stateAfterCliUnhalt.flattenResult).toBeNull();
  });

  it('9. demo-flatten changes nothing in the engine state row: after kill then demo-flatten, getEngineState().killed is still true and its changedBy is the kill caller', async () => {
    await runTraderCommand({ command: { name: 'kill' }, caller: 'killer' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getEngineState()).changedBy).toBe('killer');

    await runTraderCommand({ command: { name: 'demo-flatten' }, caller: 'flatten-caller' }, deps, 'api');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getEngineState()).changedBy).toBe('killer');
  });

  it('10. demo-flatten sends no index command: on a state collection without its unique index (drop the indexes, as test 13c does), the index list is unchanged after the command', async () => {
    await TraderDemoStateModel.collection.dropIndexes();
    await TraderDemoStateModel.collection.insertOne({ key: 'placeholder-so-the-collection-exists' });
    await TraderDemoStateModel.collection.deleteMany({});
    const before = (await TraderDemoStateModel.collection.indexes()).map((i) => i.name).sort();

    await runTraderCommand({ command: { name: 'demo-flatten' }, caller: 'cli-user' }, deps, 'cli');

    expect(await TraderDemoStateModel.countDocuments()).toBe(1);
    expect((await TraderDemoStateModel.collection.indexes()).map((i) => i.name).sort()).toEqual(before);
    expect(before).toEqual(['_id_']);
  });

  it('11. demo after a demo-flatten shows the four flatten fields in state', async () => {
    await runTraderCommand(
      { command: { name: 'demo-flatten' }, caller: 'operator' },
      deps,
      'api'
    );

    const res = (await runTraderCommand(
      { command: { name: 'demo' }, caller: 'reader' },
      deps,
      'cli'
    )) as { state: TraderDemoState };

    expect(res.state.flattenRequestedAt).toBe(fixedNow);
    expect(res.state.flattenRequestedBy).toBe('operator');
    expect(res.state.flattenHandledAt).toBeNull();
    expect(res.state.flattenResult).toBeNull();
  });
});
