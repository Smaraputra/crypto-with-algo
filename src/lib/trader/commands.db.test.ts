// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { ensureTraderIndexes, getEngineState, listAudit } from '@/lib/trader/store';
import { TraderState } from '@/lib/models/trader-state';
import { scorePerpBars } from '@/lib/trader/perp-score';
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
});
