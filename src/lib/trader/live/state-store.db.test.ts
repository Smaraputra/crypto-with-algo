// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { TraderLiveStateModel } from '@/lib/models/trader-live-state';
import {
  ensureLiveStateIndexes,
  getLiveState,
  haltLive,
  liveHeartbeat,
  markLiveFlattenHandled,
  nextLiveCloseSeq,
  recordLiveReconcile,
  requestLiveFlatten,
  setLiveNaked,
  unhaltLive,
  assertLiveStateIndexes,
} from './state-store';
import {
  defaultLiveState,
  isLiveFlattenPending,
  type LiveFinding,
} from './types';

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
  await ensureLiveStateIndexes();
});

describe('trader live state store db integration', () => {
  it('14. getLiveState without a row is the default state of that venue, and writes nothing', async () => {
    const state = await getLiveState('demo');
    expect(state).toEqual(defaultLiveState('demo'));

    const count = await TraderLiveStateModel.countDocuments();
    expect(count).toBe(0);
  });

  it('15. the heartbeat creates a complete row and later touches only its own fields', async () => {
    await liveHeartbeat({
      venue: 'demo',
      instanceId: 'follower-1',
      now: 10_000,
      enabled: true,
      clockOffsetMs: -12,
    });

    const state = await getLiveState('demo');
    const expected = defaultLiveState('demo');
    expect(state).toEqual({
      ...expected,
      heartbeatAt: 10_000,
      instanceId: 'follower-1',
      enabled: true,
      clockOffsetMs: -12,
    });

    await haltLive({
      venue: 'demo',
      reason: 'operator',
      now: 11_000,
    });

    await liveHeartbeat({
      venue: 'demo',
      instanceId: 'follower-1',
      now: 12_000,
      enabled: false,
      clockOffsetMs: -15,
    });

    const stateAfter = await getLiveState('demo');
    expect(stateAfter.halted).toBe(true);
    expect(stateAfter.haltReason).toBe('operator');
    expect(stateAfter.haltedAt).toBe(11_000);
    expect(stateAfter.heartbeatAt).toBe(12_000);
    expect(stateAfter.enabled).toBe(false);
    expect(stateAfter.clockOffsetMs).toBe(-15);
  });

  it('16. halt: the first halt wins, a second halt changes nothing and answers false', async () => {
    const firstHalt = await haltLive({
      venue: 'demo',
      reason: 'stop_refused',
      now: 100,
    });
    expect(firstHalt).toBe(true);

    const secondHalt = await haltLive({
      venue: 'demo',
      reason: 'liquidated',
      now: 200,
    });
    expect(secondHalt).toBe(false);

    const state = await getLiveState('demo');
    expect(state.haltReason).toBe('stop_refused');
    expect(state.haltedAt).toBe(100);

    await mongoose.connection.db?.dropDatabase();
    await ensureLiveStateIndexes();

    const [h1, h2] = await Promise.all([
      haltLive({ venue: 'live', reason: 'operator', now: 100 }),
      haltLive({ venue: 'live', reason: 'margin_mode', now: 100 }),
    ]);

    const trueCount = (h1 ? 1 : 0) + (h2 ? 1 : 0);
    expect(trueCount).toBe(1);

    const count = await TraderLiveStateModel.countDocuments({ key: 'live:live' });
    expect(count).toBe(1);
  });

  it('17. unhalt clears the halt and records the caller, and leaves the counter and the flatten fields alone', async () => {
    await nextLiveCloseSeq({ venue: 'demo', now: 100 });
    await requestLiveFlatten({ venue: 'demo', caller: 'operator-1', now: 150 });
    await haltLive({ venue: 'demo', reason: 'rate_banned', now: 200 });

    const stateHalted = await getLiveState('demo');
    expect(stateHalted.halted).toBe(true);
    expect(stateHalted.closeSeqCounter).toBe(1);
    expect(stateHalted.flattenRequestedAt).toBe(150);

    const stateUnhalted = await unhaltLive({
      venue: 'demo',
      caller: 'operator-2',
      now: 500,
    });

    expect(stateUnhalted.halted).toBe(false);
    expect(stateUnhalted.haltReason).toBeNull();
    expect(stateUnhalted.haltedAt).toBeNull();
    expect(stateUnhalted.changedBy).toBe('operator-2');
    expect(stateUnhalted.changedAt).toBe(500);
    expect(stateUnhalted.closeSeqCounter).toBe(1);
    expect(stateUnhalted.flattenRequestedAt).toBe(150);
    expect(stateUnhalted.flattenRequestedBy).toBe('operator-1');
  });

  it('18. the two venues have separate rows', async () => {
    await haltLive({ venue: 'demo', reason: 'operator', now: 100 });

    const liveState = await getLiveState('live');
    expect(liveState).toEqual(defaultLiveState('live'));

    const demoDoc = await TraderLiveStateModel.findOne({ key: 'live:demo' }).lean();
    const liveDoc = await TraderLiveStateModel.findOne({ key: 'live:live' }).lean();
    expect(demoDoc?.key).toBe('live:demo');
    expect(liveDoc).toBeNull();
  });

  it('19. nextLiveCloseSeq counts 1, 2, 3 from nothing, and twenty calls at once give twenty different numbers', async () => {
    const s1 = await nextLiveCloseSeq({ venue: 'demo', now: 100 });
    const s2 = await nextLiveCloseSeq({ venue: 'demo', now: 200 });
    const s3 = await nextLiveCloseSeq({ venue: 'demo', now: 300 });
    expect([s1, s2, s3]).toEqual([1, 2, 3]);

    await haltLive({ venue: 'demo', reason: 'operator', now: 350 });

    const calls = Array.from({ length: 20 }, (_, i) =>
      nextLiveCloseSeq({ venue: 'demo', now: 400 + i })
    );
    const results = await Promise.all(calls);
    const sorted = [...results].sort((a, b) => a - b);
    expect(sorted).toEqual(Array.from({ length: 20 }, (_, i) => i + 4));

    const state = await getLiveState('demo');
    expect(state.closeSeqCounter).toBe(23);
    expect(state.halted).toBe(true);
    expect(state.haltReason).toBe('operator');
  });

  it('20. recordLiveReconcile and setLiveNaked store what they are given and touch nothing else', async () => {
    await haltLive({ venue: 'demo', reason: 'operator', now: 100 });

    const findings: LiveFinding[] = [
      {
        kind: 'stop_missing',
        symbol: 'BTCUSDT',
        detail: 'x'.repeat(500),
      },
    ];

    await recordLiveReconcile({
      venue: 'demo',
      now: 200,
      ok: false,
      findings,
    });

    const stateRec = await getLiveState('demo');
    expect(stateRec.lastReconcileAt).toBe(200);
    expect(stateRec.lastReconcileOk).toBe(false);
    expect(stateRec.lastFindings).toHaveLength(1);
    expect(stateRec.lastFindings[0]?.detail).toBe('x'.repeat(300));
    expect(stateRec.halted).toBe(true);

    await setLiveNaked({
      venue: 'demo',
      symbols: ['XRPUSDT', 'BNBUSDT', 'XRPUSDT'],
      now: 300,
    });

    const stateNaked = await getLiveState('demo');
    expect(stateNaked.nakedSymbols).toEqual(['BNBUSDT', 'XRPUSDT']);
    expect(stateNaked.halted).toBe(true);
    expect(stateNaked.haltReason).toBe('operator');
    expect(stateNaked.lastReconcileAt).toBe(200);
  });

  it('21. a flatten request is pending until it is marked handled, and only the request it was made for can be marked', async () => {
    const s1 = await requestLiveFlatten({ venue: 'demo', caller: 'operator-1', now: 100 });
    expect(isLiveFlattenPending(s1)).toBe(true);

    const badMark = await markLiveFlattenHandled({
      venue: 'demo',
      requestedAt: 99,
      result: 'done',
      now: 150,
    });
    expect(badMark).toBe(false);

    const goodMark = await markLiveFlattenHandled({
      venue: 'demo',
      requestedAt: 100,
      result: 'done',
      now: 200,
    });
    expect(goodMark).toBe(true);

    const stateHandled = await getLiveState('demo');
    expect(stateHandled.flattenHandledAt).toBe(200);
    expect(stateHandled.flattenResult).toBe('done');
    expect(isLiveFlattenPending(stateHandled)).toBe(false);

    const secondMark = await markLiveFlattenHandled({
      venue: 'demo',
      requestedAt: 100,
      result: 'done',
      now: 250,
    });
    expect(secondMark).toBe(false);

    const s2 = await requestLiveFlatten({ venue: 'demo', caller: 'operator-1', now: 300 });
    expect(isLiveFlattenPending(s2)).toBe(true);
    expect(s2.flattenResult).toBeNull();
    expect(s2.flattenHandledAt).toBeNull();
  });

  it('22. arguments are checked before any write', async () => {
    const badVenues = ['invalid', '', null, undefined, 123];
    for (const v of badVenues) {
      await expect(getLiveState(v as never)).rejects.toThrow(RangeError);
      await expect(
        liveHeartbeat({ venue: v as never, instanceId: 'follower-1', now: 100, enabled: true, clockOffsetMs: null })
      ).rejects.toThrow(RangeError);
      await expect(
        haltLive({ venue: v as never, reason: 'operator', now: 100 })
      ).rejects.toThrow(RangeError);
      await expect(
        unhaltLive({ venue: v as never, caller: 'op', now: 100 })
      ).rejects.toThrow(RangeError);
      await expect(
        recordLiveReconcile({ venue: v as never, now: 100, ok: true, findings: [] })
      ).rejects.toThrow(RangeError);
      await expect(
        setLiveNaked({ venue: v as never, symbols: [], now: 100 })
      ).rejects.toThrow(RangeError);
      await expect(
        nextLiveCloseSeq({ venue: v as never, now: 100 })
      ).rejects.toThrow(RangeError);
      await expect(
        requestLiveFlatten({ venue: v as never, caller: 'op', now: 100 })
      ).rejects.toThrow(RangeError);
      await expect(
        markLiveFlattenHandled({ venue: v as never, requestedAt: 100, result: 'done', now: 200 })
      ).rejects.toThrow(RangeError);
    }

    await expect(
      haltLive({ venue: 'demo', reason: 'invalid_reason' as never, now: 100 })
    ).rejects.toThrow(RangeError);

    await expect(
      markLiveFlattenHandled({ venue: 'demo', requestedAt: 100, result: 'invalid_result' as never, now: 200 })
    ).rejects.toThrow(RangeError);

    await expect(
      unhaltLive({ venue: 'demo', caller: '', now: 100 })
    ).rejects.toThrow(RangeError);

    await expect(
      liveHeartbeat({ venue: 'demo', instanceId: 'abc', now: 100, enabled: true, clockOffsetMs: null })
    ).rejects.toThrow(RangeError);

    await expect(
      liveHeartbeat({ venue: 'demo', instanceId: 'follower-1', now: 100, enabled: 'true' as never, clockOffsetMs: null })
    ).rejects.toThrow(RangeError);

    await expect(
      recordLiveReconcile({ venue: 'demo', now: 100, ok: 1 as never, findings: [] })
    ).rejects.toThrow(RangeError);

    await expect(
      recordLiveReconcile({
        venue: 'demo',
        now: 100,
        ok: true,
        findings: [{ kind: 'unknown_finding' as never, symbol: 'BTCUSDT', detail: 'test' }],
      })
    ).rejects.toThrow(RangeError);

    await expect(
      setLiveNaked({ venue: 'demo', symbols: ['btcusdt'], now: 100 })
    ).rejects.toThrow(RangeError);

    const count = await TraderLiveStateModel.countDocuments();
    expect(count).toBe(0);
  });

  it('23. mutants: an unhalt of a follower that is not halted records nothing, and a flatten keeps the result it was given', async () => {
    await liveHeartbeat({ venue: 'demo', instanceId: 'instance-a1', now: 100, enabled: true, clockOffsetMs: 3 });
    const before = await getLiveState('demo');
    const after = await unhaltLive({ venue: 'demo', caller: 'owner', now: 200 });
    expect(after).toEqual(before);
    expect(after.changedBy).toBeNull();
    expect(after.changedAt).toBeNull();

    for (const result of ['gave_up', 'disabled', 'done'] as const) {
      const requested = await requestLiveFlatten({ venue: 'demo', caller: 'owner', now: 300 });
      expect(isLiveFlattenPending(requested)).toBe(true);
      expect(await markLiveFlattenHandled({ venue: 'demo', requestedAt: 300, result, now: 400 })).toBe(true);
      expect((await getLiveState('demo')).flattenResult).toBe(result);
    }
  });

  it('24. review: the index check of the state row', async () => {
    await expect(assertLiveStateIndexes()).resolves.toBeUndefined();
    await liveHeartbeat({ venue: 'demo', instanceId: 'instance-a1', now: 100, enabled: true, clockOffsetMs: 0 });
    await TraderLiveStateModel.collection.dropIndex('key_1');
    await expect(assertLiveStateIndexes()).rejects.toThrow(/has no unique index/);
    await ensureLiveStateIndexes();
    await expect(assertLiveStateIndexes()).resolves.toBeUndefined();
  });

  it('25. review: an unhalt clears the halt it read and no other', async () => {
    expect(await haltLive({ venue: 'demo', reason: 'operator', now: 100 })).toBe(true);
    // Between the read and the write of the unhalt a new, more serious halt is set (as the follower
    // would after the operator halt was cleared by another call).
    const original = TraderLiveStateModel.updateMany.bind(TraderLiveStateModel) as (...a: unknown[]) => unknown;
    const spy = vi.spyOn(TraderLiveStateModel, 'updateMany').mockImplementationOnce((async (...args: unknown[]) => {
      await TraderLiveStateModel.collection.updateOne(
        { key: 'live:demo' },
        { $set: { halted: true, haltReason: 'liquidated', haltedAt: 150 } }
      );
      return original(...args);
    }) as never);
    try {
      const raced = await unhaltLive({ venue: 'demo', caller: 'owner', now: 200 });
      expect(spy).toHaveBeenCalledTimes(1);
      // The halt the caller never saw stands, and the caller is not recorded as having cleared it.
      expect(raced).toMatchObject({ halted: true, haltReason: 'liquidated', haltedAt: 150 });
      expect(raced.changedBy).not.toBe('owner');
    } finally {
      spy.mockRestore();
    }
    // A second unhalt reads the new halt and clears that one.
    const after = await unhaltLive({ venue: 'demo', caller: 'owner', now: 300 });
    expect(after).toMatchObject({ halted: false, haltReason: null, haltedAt: null, changedBy: 'owner', changedAt: 300 });
  });
});
