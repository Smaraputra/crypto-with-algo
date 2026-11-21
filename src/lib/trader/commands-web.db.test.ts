// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { ensureTraderIndexes, getEngineState, listAudit } from '@/lib/trader/store';
import { ensureDemoIndexes, getDemoState } from '@/lib/trader/demo/store';
import { ensureSignalIndexes, getSignalState } from '@/lib/trader/signals/store';
import { getLiveState } from '@/lib/trader/live/state-store';
import { scorePerpBars } from '@/lib/trader/perp-score';
import type { TraderCommand } from './cli-core';
import {
  runTraderCommand,
  WEB_READ_COMMANDS,
  WebReadOnlyError,
  type TraderCliDeps,
} from './commands';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
}, 30_000);

// Under a full parallel run the in-memory server can take longer than the 10 s default to stop.
afterAll(async () => {
  await mongoose.disconnect();
  await mongoServer.stop();
}, 30_000);

beforeEach(async () => {
  await mongoose.connection.db?.dropDatabase();
  await ensureTraderIndexes();
  await ensureDemoIndexes();
  await ensureSignalIndexes();
});

/** Every state a control could change: the engine, the demo follower, the notifier and both live venues. */
async function allState() {
  return {
    engine: await getEngineState(),
    demo: await getDemoState(),
    signals: await getSignalState(),
    liveDemo: await getLiveState('demo'),
    liveLive: await getLiveState('live'),
  };
}

const fixedNow = 1763208000000;

/** A scorer that fails the test if the web path ever reaches it. */
const deps: TraderCliDeps = {
  now: () => fixedNow,
  fetchTop: async () => {
    throw new Error('fetchTop must not be called');
  },
  scoreBars: (async () => {
    throw new Error('scoreBars must not be called');
  }) as unknown as typeof scorePerpBars,
};

/** Every command that is not a pure read: each must be refused on the web path before any read or write. */
const REFUSED: TraderCommand[] = [
  { name: 'pause' },
  { name: 'resume' },
  { name: 'kill' },
  { name: 'unkill' },
  { name: 'flatten' },
  { name: 'demo-halt' },
  { name: 'demo-flatten' },
  { name: 'demo-unhalt' },
  { name: 'live-halt' },
  { name: 'live-flatten', venue: 'demo' },
  { name: 'live-unhalt', venue: 'demo' },
  { name: 'signals-mute' },
  { name: 'signals-unmute' },
  { name: 'evaluate', symbol: 'BTCUSDT' },
  { name: 'account', book: 'p1a' },
  { name: 'account', book: 'control' },
  { name: 'performance', book: 'p1a', fromMs: 0, toMs: fixedNow },
];

describe('runTraderCommand via web', () => {
  it('1. WEB_READ_COMMANDS is exactly the pinned read list (no evaluate, no account, no performance), and holds no control name', () => {
    expect([...WEB_READ_COMMANDS].sort()).toEqual(
      ['audit', 'changes', 'demo', 'explain', 'fills', 'funding', 'live', 'orders', 'pairs', 'positions', 'scores', 'signals', 'status'].sort()
    );
    for (const command of REFUSED) {
      expect((WEB_READ_COMMANDS as readonly string[]).includes(command.name)).toBe(false);
    }
  });

  it.each(REFUSED.map((c) => [c.name, c] as const))(
    '2. %s via web rejects with WebReadOnlyError, writes no audit row and changes no state of any service',
    async (_name, command) => {
      const before = await allState();

      await expect(runTraderCommand({ command, caller: 'web' }, deps, 'web')).rejects.toThrow(WebReadOnlyError);

      expect(await listAudit()).toHaveLength(0);
      expect(await allState()).toEqual(before);
    }
  );

  it('3. status via web resolves and writes no audit row', async () => {
    const result = (await runTraderCommand({ command: { name: 'status' }, caller: 'web' }, deps, 'web')) as {
      state: unknown;
      books: unknown[];
    };

    expect(result.state).toBeDefined();
    expect(Array.isArray(result.books)).toBe(true);
    expect(await listAudit()).toHaveLength(0);
  });

  it('4. a read via web never writes an audit row, for every web read that needs no venue', async () => {
    const reads: TraderCommand[] = [
      { name: 'positions' },
      { name: 'orders' },
      { name: 'fills' },
      { name: 'funding' },
      { name: 'scores' },
      { name: 'audit' },
      { name: 'changes' },
      { name: 'demo' },
      { name: 'signals' },
      { name: 'pairs', signal: 't80' },
      { name: 'live' },
      { name: 'explain', orderId: 'no-such-order' },
    ];
    for (const command of reads) {
      await runTraderCommand({ command, caller: 'web' }, deps, 'web');
    }
    expect(await listAudit()).toHaveLength(0);
  });

  it('5. an unknown via is still refused with a RangeError', async () => {
    await expect(
      runTraderCommand({ command: { name: 'status' }, caller: 'x' }, deps, 'browser' as never)
    ).rejects.toThrow(RangeError);
  });
});
