// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { ensureTraderIndexes, getEngineState, listAudit } from '@/lib/trader/store';
import { TraderState } from '@/lib/models/trader-state';
import { TraderSignal } from '@/lib/models/trader-signal';
import { CLOSED_SIGNALS_READ_CAP } from '@/lib/trader/signals/store';
import { scorePerpBars } from '@/lib/trader/perp-score';
import { TraderDemoStateModel } from '@/lib/models/trader-demo-state';
import { TraderSignalStateModel } from '@/lib/models/trader-signal-state';
import {
  ensureDemoIndexes,
  getDemoOrder,
  getDemoState,
  haltDemo,
  insertDemoOrder,
} from '@/lib/trader/demo/store';
import {
  ensureSignalIndexes,
  getSignalState,
  insertSignal,
  insertSignalPost,
} from '@/lib/trader/signals/store';
import { SIGNAL_POST_STATUSES, type TraderSignalPostRecord, type TraderSignalRecord } from '@/lib/trader/signals/types';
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
  await ensureSignalIndexes();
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

  it('4. An unknown via (cast) rejects with a RangeError, and no audit row and no state row exist afterwards', async () => {
    await expect(
      runTraderCommand(
        { command: { name: 'pause' }, caller: 'intruder' },
        deps,
        'browser' as unknown as TraderCallVia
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

  it('9. signals with "cli" on an empty database: the default state (muted false, mode null), every post status 0, record.closed 0, signals: [], the three reasons counts 0, and one cli_call audit row. The serialised result holds no key named token, chatId or chat_id', async () => {
    const res = (await runTraderCommand(
      { command: { name: 'signals' }, caller: 'cli-user' },
      deps,
      'cli'
    )) as {
      state: { muted: boolean; mode: string | null };
      posts: Record<string, number>;
      records: Array<{ rule: string; book: string; ruleId: string; record: { closed: number; meanGrossPct: number | null }; truncated: boolean }>;
      signals: unknown[];
      reasons: { recomputed: number; categories: number; parityFailed: number };
      note: string;
    };

    expect(res.state.muted).toBe(false);
    expect(res.state.mode).toBeNull();
    for (const status of SIGNAL_POST_STATUSES) {
      expect(res.posts[status]).toBe(0);
    }
    // One record per rule, in the order of the rules, each empty.
    expect(res.records.map((r) => [r.rule, r.book, r.ruleId, r.record.closed, r.record.meanGrossPct, r.truncated])).toEqual([
      ['CONTROL', 'control', 'control-v8-perp-4h', 0, null, false],
      ['P1-A', 'p1a', 'p1a-trend-tail-perp-4h', 0, null, false],
      ['T80-DYN', 't80d', 't80d-trend-tail-managed-perp-4h', 0, null, false],
      ['PC90-DYN', 'pc90d', 'pc90d-price4-tail-managed-perp-4h', 0, null, false],
      ['MT90-DYN', 'mt90d', 'mt90d-trend-momentum-gate-managed-perp-4h', 0, null, false],
      ['STF-DYN', 'stfd', 'stfd-supertrend-flip-managed-perp-4h', 0, null, false],
      ['T80-TRAIL', 't80t', 't80t-trend-tail-trail-perp-4h', 0, null, false],
      ['T80-EP', 't80e', 't80e-trend-tail-episode-perp-4h', 0, null, false],
      ['T80-X', 't80x', 't80x-trend-tail-trail-episode-perp-4h', 0, null, false],
      ['PC90-TP', 'pc90p', 'pc90p-price4-tail-managed-target-perp-4h', 0, null, false],
      ['T80-EP-TP', 't80ep', 't80ep-trend-tail-episode-target-perp-4h', 0, null, false],
    ]);
    expect('record' in res).toBe(false);
    expect('recordTruncated' in res).toBe(false);
    expect(res.signals).toEqual([]);
    expect(res.reasons).toEqual({ recomputed: 0, categories: 0, parityFailed: 0 });

    const audit = await listAudit();
    expect(audit).toHaveLength(1);
    expect(audit[0].kind).toBe('cli_call');
    expect(audit[0].caller).toBe('cli-user');
    expect(audit[0].detail).toEqual({ command: 'signals', args: {} });

    const serialized = JSON.stringify(res);
    expect(serialized).not.toContain('token');
    expect(serialized).not.toContain('chatId');
    expect(serialized).not.toContain('chat_id');
  });

  it('10. signals over a seeded database (through insertSignal: one open signal with reasons.source: "recomputed", one closed signal with a target touched first and reasons.parityOk: false, and through insertSignalPost one sent and one dry post): record.closed 1 and record.firstTarget 1, posts.sent 1 and posts.dry 1, reasons is { recomputed: 1, categories: 1, parityFailed: 1 }, signals newest entry first, and limit: 1 returns one signal while the record still counts the closed one', async () => {
    const baseLevels = {
      unitPct: 0.01,
      sl1Pct: 0.01,
      sl2Pct: 0.02,
      tp1Pct: 0.02,
      tp2Pct: 0.04,
      flooredOrCapped: false,
      bars: 100,
      tick: 0.01,
      tp1: 102,
      tp2: 104,
      sl1: 99,
      sl2: 98,
    };

    const openSignal: TraderSignalRecord = {
      positionId: 'pos-open',
      book: 'control',
      ruleId: 'r1',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'long',
      signalBarT: fixedNow - 600_000,
      entryT: fixedNow - 500_000,
      entryPrice: 100,
      score: 30,
      engineReason: 'rule trigger',
      timeStopAt: fixedNow + 3600_000,
      levels: baseLevels,
      managed: null,
      reasons: {
        lines: ['recomputed reason line'],
        source: 'recomputed',
        parityOk: true,
        dScore: 0,
      },
      firstSeenAt: fixedNow - 490_000,
      postable: 'normal',
      trackedUntil: fixedNow - 100_000,
      touches: {
        tp1T: null,
        tp2T: null,
        sl1T: null,
        sl2T: null,
        ambiguous: [],
      },
      closed: null,
      demo: { entryAvg: 100, exitAvg: null },
      finished: false,
      createdAt: fixedNow - 500_000,
      updatedAt: fixedNow - 100_000,
    };

    const closedSignal: TraderSignalRecord = {
      positionId: 'pos-closed',
      book: 'control',
      ruleId: 'control-v8-perp-4h',
      engineVersion: 1,
      symbol: 'ETHUSDT',
      side: 'long',
      signalBarT: fixedNow - 1_200_000,
      entryT: fixedNow - 1_000_000,
      entryPrice: 100,
      score: 25,
      engineReason: 'rule trigger',
      timeStopAt: fixedNow - 200_000,
      levels: baseLevels,
      managed: null,
      reasons: {
        lines: ['categories reason line'],
        source: 'categories',
        parityOk: false,
        dScore: null,
      },
      firstSeenAt: fixedNow - 990_000,
      postable: 'normal',
      trackedUntil: fixedNow - 200_000,
      touches: {
        tp1T: fixedNow - 400_000,
        tp2T: null,
        sl1T: null,
        sl2T: null,
        ambiguous: [],
      },
      closed: {
        exitT: fixedNow - 200_000,
        exitPrice: 102,
        exitReason: 'target',
        realisedPnl: 2,
        grossPct: 0.02,
        exitKind: null,
      },
      demo: { entryAvg: 100, exitAvg: 102 },
      finished: true,
      createdAt: fixedNow - 1_000_000,
      updatedAt: fixedNow - 200_000,
    };

    const sentPost: TraderSignalPostRecord = {
      postKey: 'pos-closed:signal',
      positionId: 'pos-closed',
      kind: 'signal',
      text: 'sent post text',
      replyToKey: null,
      status: 'sent',
      notBefore: fixedNow - 950_000,
      claimedBy: 'inst-1',
      claimedAt: fixedNow - 950_000,
      attempts: 1,
      messageId: 1001,
      sentAt: fixedNow - 950_000,
      lastError: null,
      createdAt: fixedNow - 950_000,
      updatedAt: fixedNow - 950_000,
    };

    const dryPost: TraderSignalPostRecord = {
      postKey: 'pos-open:signal',
      positionId: 'pos-open',
      kind: 'signal',
      text: 'dry post text',
      replyToKey: null,
      status: 'dry',
      notBefore: fixedNow - 450_000,
      claimedBy: null,
      claimedAt: null,
      attempts: 0,
      messageId: null,
      sentAt: null,
      lastError: null,
      createdAt: fixedNow - 450_000,
      updatedAt: fixedNow - 450_000,
    };

    await insertSignal(openSignal);
    await insertSignal(closedSignal);
    await insertSignalPost(sentPost);
    await insertSignalPost(dryPost);

    type SignalsResult = {
      records: Array<{ rule: string; record: { closed: number; firstTarget: number; firstNeither: number; meanGrossPct: number | null } }>;
      posts: { sent: number; dry: number };
      reasons: { recomputed: number; categories: number; parityFailed: number };
      signals: TraderSignalRecord[];
    };

    const fullRes = (await runTraderCommand(
      { command: { name: 'signals' }, caller: 'cli-user' },
      deps,
      'cli'
    )) as SignalsResult;

    const recordOf = (res: SignalsResult, rule: string) => res.records.find((r) => r.rule === rule)!.record;
    expect(fullRes.records.map((r) => r.rule)).toEqual(['CONTROL', 'P1-A', 'T80-DYN', 'PC90-DYN', 'MT90-DYN', 'STF-DYN', 'T80-TRAIL', 'T80-EP', 'T80-X', 'PC90-TP', 'T80-EP-TP']);
    expect(recordOf(fullRes, 'PC90-DYN').closed).toBe(0);
    expect(recordOf(fullRes, 'MT90-DYN').closed).toBe(0);
    expect(recordOf(fullRes, 'STF-DYN').closed).toBe(0);
    expect(recordOf(fullRes, 'CONTROL').closed).toBe(1);
    expect(recordOf(fullRes, 'CONTROL').firstTarget).toBe(1);
    expect(recordOf(fullRes, 'P1-A').closed).toBe(0);
    expect(recordOf(fullRes, 'T80-DYN').closed).toBe(0);
    expect(fullRes.posts.sent).toBe(1);
    expect(fullRes.posts.dry).toBe(1);
    expect(fullRes.reasons).toEqual({ recomputed: 1, categories: 1, parityFailed: 1 });
    expect(fullRes.signals).toHaveLength(2);
    // Newest entry first: pos-open (entryT -500_000) before pos-closed (entryT -1_000_000)
    expect(fullRes.signals[0].positionId).toBe('pos-open');
    expect(fullRes.signals[1].positionId).toBe('pos-closed');

    // limit: 1 returns one signal while record still counts the closed one
    const limitRes = (await runTraderCommand(
      { command: { name: 'signals', limit: 1 }, caller: 'cli-user' },
      deps,
      'cli'
    )) as SignalsResult;

    expect(limitRes.signals).toHaveLength(1);
    expect(limitRes.signals[0].positionId).toBe('pos-open');
    expect(recordOf(limitRes, 'CONTROL').closed).toBe(1);
    expect(recordOf(limitRes, 'CONTROL').firstTarget).toBe(1);

    // A signal whose reasons are not written yet, and one whose parity was never judged, count in none of the three.
    await insertSignal({ ...openSignal, positionId: 'pos-no-reasons', entryT: fixedNow - 400_000, reasons: null });
    await insertSignal({
      ...openSignal,
      positionId: 'pos-no-parity',
      entryT: fixedNow - 300_000,
      reasons: { lines: ['engine reason only'], source: 'categories', parityOk: null, dScore: null },
    });
    const moreRes = (await runTraderCommand(
      { command: { name: 'signals' }, caller: 'cli-user' },
      deps,
      'cli'
    )) as SignalsResult;
    expect(moreRes.signals).toHaveLength(4);
    expect(moreRes.reasons).toEqual({ recomputed: 1, categories: 2, parityFailed: 1 });

    // Closed signals of the trend rule count in its own record and leave the control's as it was.
    // A closed signal of a book that no rule here trades counts in neither.
    await insertSignal({
      ...closedSignal,
      positionId: 'pos-p1a-closed',
      book: 'p1a',
      ruleId: 'p1a-trend-tail-perp-4h',
      touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
      closed: { ...closedSignal.closed!, grossPct: -0.03 },
    });
    await insertSignal({ ...closedSignal, positionId: 'pos-other-closed', book: 'manual', ruleId: 'some-other-rule' });
    const twoRules = (await runTraderCommand(
      { command: { name: 'signals' }, caller: 'cli-user' },
      deps,
      'cli'
    )) as SignalsResult;
    expect(recordOf(twoRules, 'CONTROL')).toMatchObject({ closed: 1, firstTarget: 1, meanGrossPct: 0.02 });
    expect(recordOf(twoRules, 'P1-A')).toMatchObject({ closed: 1, firstTarget: 0, firstNeither: 1, meanGrossPct: -0.03 });
    expect((twoRules as unknown as { records: Array<{ truncated: boolean }> }).records.map((r) => r.truncated)).toEqual([false, false, false, false, false, false, false, false, false, false, false]);
    expect((twoRules as unknown as { note: string }).note).toContain('score is the v8 composite of its bar for every rule');

    // A record that reached the read cap says so, for its own rule only.
    await TraderSignal.insertMany(
      Array.from({ length: CLOSED_SIGNALS_READ_CAP - 1 }, (_, i) => ({
        ...closedSignal,
        positionId: `pos-cap-${i}`,
        entryT: closedSignal.entryT + 1 + i,
      }))
    );
    const capped = (await runTraderCommand(
      { command: { name: 'signals', limit: 1 }, caller: 'cli-user' },
      deps,
      'cli'
    )) as unknown as { records: Array<{ rule: string; truncated: boolean; record: { closed: number } }> };
    expect(capped.records.map((r) => [r.rule, r.record.closed, r.truncated])).toEqual([
      ['CONTROL', CLOSED_SIGNALS_READ_CAP, true],
      ['P1-A', 1, false],
      ['T80-DYN', 0, false],
      ['PC90-DYN', 0, false],
      ['MT90-DYN', 0, false],
      ['STF-DYN', 0, false],
      ['T80-TRAIL', 0, false],
      ['T80-EP', 0, false],
      ['T80-X', 0, false],
      ['PC90-TP', 0, false],
      ['T80-EP-TP', 0, false],
    ]);
  });

  it('11. signals-mute with "api": the stored state is muted with mutedBy the caller, and the audit holds an api_call row and a signals_mute row whose detail is { command: "signals-mute", args: {}, via: "api" }', async () => {
    const res = (await runTraderCommand(
      { command: { name: 'signals-mute' }, caller: 'remote-admin' },
      deps,
      'api'
    )) as { muted: boolean; mutedBy: string };

    expect(res.muted).toBe(true);
    expect(res.mutedBy).toBe('remote-admin');

    const state = await getSignalState();
    expect(state.muted).toBe(true);
    expect(state.mutedBy).toBe('remote-admin');

    const audit = await listAudit();
    expect(audit).toHaveLength(2);
    const kinds = audit.map((a) => a.kind);
    expect(kinds).toContain('api_call');
    expect(kinds).toContain('signals_mute');
    const muteRow = audit.find((a) => a.kind === 'signals_mute');
    expect(muteRow?.detail).toEqual({
      command: 'signals-mute',
      args: {},
      via: 'api',
    });
  });

  it('12. signals-unmute with "api" rejects with CliOnlyCommandError before any write: the state stays muted and the audit row count is unchanged. With "cli" it clears the mute and writes a signals_unmute row with via: "cli"', async () => {
    await runTraderCommand({ command: { name: 'signals-mute' }, caller: 'owner' }, deps, 'cli');
    const rowsAfterMute = (await listAudit()).length;

    await expect(
      runTraderCommand({ command: { name: 'signals-unmute' }, caller: 'remote-admin' }, deps, 'api')
    ).rejects.toThrow(CliOnlyCommandError);

    const stateStillMuted = await getSignalState();
    expect(stateStillMuted.muted).toBe(true);
    expect((await listAudit()).length).toBe(rowsAfterMute);

    const resUnmute = (await runTraderCommand(
      { command: { name: 'signals-unmute' }, caller: 'owner' },
      deps,
      'cli'
    )) as { muted: boolean; mutedBy: string };

    expect(resUnmute.muted).toBe(false);
    expect(resUnmute.mutedBy).toBe('owner');

    const stateAfterCliUnmute = await getSignalState();
    expect(stateAfterCliUnmute.muted).toBe(false);

    const unmuteRows = await listAudit({ kind: 'signals_unmute' });
    expect(unmuteRows).toHaveLength(1);
    expect(unmuteRows[0].detail).toEqual({ command: 'signals-unmute', args: {}, via: 'cli' });
  });

  it('13. No signal command changes the engine state row or the demo state row: after kill and demo-halt, then signals-mute, signals-unmute (cli) and signals, getEngineState().killed is still true and getDemoState().halted is still true', async () => {
    await runTraderCommand({ command: { name: 'kill' }, caller: 'killer' }, deps, 'cli');
    await runTraderCommand({ command: { name: 'demo-halt' }, caller: 'halver' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getDemoState()).halted).toBe(true);

    await runTraderCommand({ command: { name: 'signals-mute' }, caller: 'muter' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getDemoState()).halted).toBe(true);

    await runTraderCommand({ command: { name: 'signals-unmute' }, caller: 'unmuter' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getDemoState()).halted).toBe(true);

    await runTraderCommand({ command: { name: 'signals' }, caller: 'reader' }, deps, 'cli');
    expect((await getEngineState()).killed).toBe(true);
    expect((await getDemoState()).halted).toBe(true);
  });

  it('14. No signal command sends an index command: on a tradersignalstate collection without its unique index (drop the indexes, as test 13c does for the demo state), the index list is unchanged after signals-mute, signals and signals-unmute, and exactly one state row exists', async () => {
    await TraderSignalStateModel.collection.dropIndexes();
    await TraderSignalStateModel.collection.insertOne({ key: 'placeholder-so-the-collection-exists' });
    await TraderSignalStateModel.collection.deleteMany({});
    const before = (await TraderSignalStateModel.collection.indexes()).map((i) => i.name).sort();

    await runTraderCommand({ command: { name: 'signals-mute' }, caller: 'cli-user' }, deps, 'cli');
    await runTraderCommand({ command: { name: 'signals' }, caller: 'cli-user' }, deps, 'cli');
    await runTraderCommand({ command: { name: 'signals-unmute' }, caller: 'cli-user' }, deps, 'cli');

    expect(await TraderSignalStateModel.countDocuments()).toBe(1);
    expect((await TraderSignalStateModel.collection.indexes()).map((i) => i.name).sort()).toEqual(before);
    expect(before).toEqual(['_id_']);
  });
});
