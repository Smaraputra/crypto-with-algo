// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { TraderSignal } from '@/lib/models/trader-signal';
import { TraderSignalPost } from '@/lib/models/trader-signal-post';
import { TraderSignalStateModel } from '@/lib/models/trader-signal-state';
import {
  ensureSignalIndexes,
  insertSignal,
  getSignal,
  getSignalsByPositionIds,
  listSignals,
  listUnfinishedSignals,
  listClosedSignals,
  CLOSED_SIGNALS_READ_CAP,
  setSignalLevels,
  setSignalReasons,
  recordSignalTouches,
  setSignalDemoFill,
  closeSignal,
  finishSignal,
  insertSignalPost,
  getSignalPost,
  listSignalPosts,
  listDueSignalPosts,
  claimSignalPost,
  recordSignalPostSent,
  recordSignalPostOutcome,
  releaseStaleSignalPosts,
  skipSignalPost,
  countSignalPosts,
  getSignalState,
  signalHeartbeat,
  ensureSignalSince,
  setSignalMuted,
  setSignalLegendMessageId,
  recordSignalSendOk,
  recordSignalError,
} from './store';
import {
  DEFAULT_SIGNAL_STATE,
  EMPTY_SIGNAL_TOUCHES,
  SIGNAL_POST_STATUSES,
  type SignalClose,
  type SignalLevels,
  type SignalMode,
  type SignalPostStatus,
  type SignalPostable,
  type SignalReasons,
  type SignalSide,
  type TraderSignalPostRecord,
  type TraderSignalRecord,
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
  await ensureSignalIndexes();
});

function signal(overrides: Partial<TraderSignalRecord> = {}): TraderSignalRecord {
  const positionId = overrides.positionId ?? `pos-${Math.random().toString(36).slice(2, 10)}`;
  return {
    positionId,
    book: overrides.book ?? 'control',
    ruleId: overrides.ruleId ?? 'rule-1',
    engineVersion: overrides.engineVersion ?? 1,
    symbol: overrides.symbol ?? 'BTCUSDT',
    side: overrides.side ?? 'long',
    signalBarT: overrides.signalBarT ?? 1_000_000,
    entryT: overrides.entryT ?? 1_000_000,
    entryPrice: overrides.entryPrice ?? 50000,
    score: overrides.score !== undefined ? overrides.score : null,
    engineReason: overrides.engineReason !== undefined ? overrides.engineReason : null,
    timeStopAt: overrides.timeStopAt !== undefined ? overrides.timeStopAt : null,
    levels: overrides.levels !== undefined ? overrides.levels : null,
    managed: overrides.managed !== undefined ? overrides.managed : null,
    reasons: overrides.reasons !== undefined ? overrides.reasons : null,
    firstSeenAt: overrides.firstSeenAt ?? 1_000_000,
    postable: overrides.postable ?? 'normal',
    trackedUntil: overrides.trackedUntil ?? 1_000_000,
    touches: overrides.touches ? { ...overrides.touches } : { ...EMPTY_SIGNAL_TOUCHES },
    closed: overrides.closed !== undefined ? overrides.closed : null,
    demo: overrides.demo ?? { entryAvg: null, exitAvg: null },
    finished: overrides.finished ?? false,
    createdAt: overrides.createdAt ?? 1_000_000,
    updatedAt: overrides.updatedAt ?? 1_000_000,
  };
}

function post(overrides: Partial<TraderSignalPostRecord> = {}): TraderSignalPostRecord {
  const postKey = overrides.postKey ?? `pk-${Math.random().toString(36).slice(2, 10)}`;
  return {
    postKey,
    positionId: overrides.positionId !== undefined ? overrides.positionId : 'pos-1',
    kind: overrides.kind ?? 'signal',
    text: overrides.text ?? 'sample signal post text',
    replyToKey: overrides.replyToKey !== undefined ? overrides.replyToKey : null,
    status: overrides.status ?? 'pending',
    notBefore: overrides.notBefore ?? 1_000_000,
    claimedBy: overrides.claimedBy !== undefined ? overrides.claimedBy : null,
    claimedAt: overrides.claimedAt !== undefined ? overrides.claimedAt : null,
    attempts: overrides.attempts ?? 0,
    messageId: overrides.messageId !== undefined ? overrides.messageId : null,
    sentAt: overrides.sentAt !== undefined ? overrides.sentAt : null,
    lastError: overrides.lastError !== undefined ? overrides.lastError : null,
    createdAt: overrides.createdAt ?? 1_000_000,
    updatedAt: overrides.updatedAt ?? 1_000_000,
  };
}

const sampleLevels: SignalLevels = {
  unitPct: 0.02,
  sl1Pct: 0.02,
  sl2Pct: 0.04,
  tp1Pct: 0.04,
  tp2Pct: 0.08,
  flooredOrCapped: false,
  bars: 1001,
  tick: 0.1,
  tp1: 52000,
  tp2: 54000,
  sl1: 49000,
  sl2: 48000,
};

const sampleReasons: SignalReasons = {
  lines: ['breakout above resistance', 'volume expansion', 'trend aligned'],
  source: 'recomputed',
  parityOk: true,
  dScore: 0,
};

const sampleClose: SignalClose = {
  exitT: 1_050_000,
  exitPrice: 52000,
  exitReason: 'tp1 touched',
  realisedPnl: 200,
  grossPct: 0.04,
  exitKind: null,
};

describe('trader signals store db integration', () => {
  it('1. insertSignal then getSignal returns it deeply equal. A second insert for the same positionId answers false and changes nothing. Ten inserts at once for one position: exactly one true.', async () => {
    const s1 = signal({ positionId: 'pos-alpha-1' });
    const inserted = await insertSignal(s1);
    expect(inserted).toBe(true);

    const fetched = await getSignal('pos-alpha-1');
    expect(fetched).toEqual(s1);
    expect((fetched as unknown as Record<string, unknown>)._id).toBeUndefined();
    expect((fetched as unknown as Record<string, unknown>).__v).toBeUndefined();

    const second = await insertSignal(signal({ positionId: 'pos-alpha-1', entryPrice: 60000 }));
    expect(second).toBe(false);
    const unchanged = await getSignal('pos-alpha-1');
    expect(unchanged?.entryPrice).toBe(50000);

    const racePositionId = 'pos-race-1';
    const raceResults = await Promise.all(
      Array.from({ length: 10 }, () => insertSignal(signal({ positionId: racePositionId })))
    );
    const trueCount = raceResults.filter(Boolean).length;
    expect(trueCount).toBe(1);
    expect(await TraderSignal.countDocuments({ positionId: racePositionId })).toBe(1);
  });

  it('2. The model refuses an entryPrice of 0, a side of buy, a postable outside the list.', async () => {
    await expect(insertSignal(signal({ entryPrice: 0 }))).rejects.toThrow();
    await expect(insertSignal(signal({ side: 'buy' as unknown as SignalSide }))).rejects.toThrow();
    await expect(insertSignal(signal({ postable: 'invalid_postable' as unknown as SignalPostable }))).rejects.toThrow();

    await expect(new TraderSignal(signal({ entryPrice: 0 })).validate()).rejects.toThrow();
    await expect(new TraderSignal(signal({ side: 'buy' as unknown as SignalSide })).validate()).rejects.toThrow();
    await expect(new TraderSignal(signal({ postable: 'invalid_postable' as unknown as SignalPostable })).validate()).rejects.toThrow();

    expect(await TraderSignal.countDocuments()).toBe(0);
  });

  it('3. listSignals newest entry first with fromMs, toMs and limit. listUnfinishedSignals oldest first without finished rows. listClosedSignals only rows with a close. getSignalsByPositionIds with 1001 ids is a RangeError.', async () => {
    await insertSignal(signal({ positionId: 'pos-1', entryT: 1000, finished: false, closed: null }));
    await insertSignal(signal({ positionId: 'pos-2', entryT: 2000, finished: true, closed: sampleClose }));
    await insertSignal(signal({ positionId: 'pos-3', entryT: 3000, finished: false, closed: null }));

    const listed = await listSignals({ fromMs: 1500, toMs: 3500, limit: 10 });
    expect(listed.map((s) => s.positionId)).toEqual(['pos-3', 'pos-2']);

    const unfinished = await listUnfinishedSignals();
    expect(unfinished.map((s) => s.positionId)).toEqual(['pos-1', 'pos-3']);

    const closedList = await listClosedSignals();
    expect(closedList.map((s) => s.positionId)).toEqual(['pos-2']);

    // By book: each rule's record reads the closed signals of its own book, oldest first.
    await insertSignal(signal({ positionId: 'pos-4', entryT: 500, finished: true, closed: sampleClose, book: 'p1a', ruleId: 'p1a-trend-tail-perp-4h' }));
    await insertSignal(signal({ positionId: 'pos-5', entryT: 2500, finished: false, closed: sampleClose, book: 'p1a', ruleId: 'p1a-trend-tail-perp-4h' }));
    await insertSignal(signal({ positionId: 'pos-6', entryT: 2600, finished: false, closed: null, book: 'p1a', ruleId: 'p1a-trend-tail-perp-4h' }));
    expect((await listClosedSignals()).map((s) => s.positionId)).toEqual(['pos-4', 'pos-2', 'pos-5']);
    expect((await listClosedSignals({})).map((s) => s.positionId)).toEqual(['pos-4', 'pos-2', 'pos-5']);
    expect((await listClosedSignals({ book: 'p1a' })).map((s) => s.positionId)).toEqual(['pos-4', 'pos-5']);
    expect((await listClosedSignals({ book: 'control' })).map((s) => s.positionId)).toEqual(['pos-2']);
    expect(await listClosedSignals({ book: 'no-such-book' })).toEqual([]);
    for (const bad of ['', 'a b', 'x'.repeat(65), { $ne: null }, 5, null]) {
      await expect(listClosedSignals({ book: bad as unknown as string })).rejects.toThrow(RangeError);
    }

    const ids = Array.from({ length: 1001 }, (_, i) => `pos-overflow-${i}`);
    await expect(getSignalsByPositionIds(ids)).rejects.toThrow(RangeError);

    const fetchedIds = await getSignalsByPositionIds(['pos-1', 'pos-3']);
    expect(fetchedIds.length).toBe(2);
  });

  it('3b. listClosedSignals past its cap reads the NEWEST closed signals, oldest of them first: the one that closed last is always in the record.', async () => {
    expect(CLOSED_SIGNALS_READ_CAP).toBe(5000);
    const rows = Array.from({ length: CLOSED_SIGNALS_READ_CAP + 2 }, (_, i) =>
      signal({ positionId: `pos-cap-${i}`, entryT: 1_000 + i, finished: true, closed: sampleClose, book: i === 1 ? 'p1a' : 'control' })
    );
    await TraderSignal.insertMany(rows);

    const all = await listClosedSignals();
    expect(all).toHaveLength(CLOSED_SIGNALS_READ_CAP);
    expect(all[0].positionId).toBe('pos-cap-2');
    expect(all[all.length - 1].positionId).toBe(`pos-cap-${CLOSED_SIGNALS_READ_CAP + 1}`);
    expect(all[1].entryT).toBeGreaterThan(all[0].entryT);

    // 5,001 rows of the control book: the oldest one falls out, the newest stays.
    const control = await listClosedSignals({ book: 'control' });
    expect(control).toHaveLength(CLOSED_SIGNALS_READ_CAP);
    expect(control[0].positionId).toBe('pos-cap-2');
    expect(control[control.length - 1].positionId).toBe(`pos-cap-${CLOSED_SIGNALS_READ_CAP + 1}`);
    expect((await listClosedSignals({ book: 'p1a' })).map((s) => s.positionId)).toEqual(['pos-cap-1']);
  });

  it('3a2. An unmeasured close is stored and read back as null (never 0), and a NaN is still refused', async () => {
    await insertSignal(signal({ positionId: 'pos-unmeasured' }));
    expect(await closeSignal({ positionId: 'pos-unmeasured', closed: { ...sampleClose, realisedPnl: null, grossPct: null }, now: 4000 })).toBe(true);
    const read = await getSignal('pos-unmeasured');
    expect(read?.closed?.realisedPnl).toBeNull();
    expect(read?.closed?.grossPct).toBeNull();
    await insertSignal(signal({ positionId: 'pos-nan' }));
    await expect(closeSignal({ positionId: 'pos-nan', closed: { ...sampleClose, grossPct: Number.NaN }, now: 4000 })).rejects.toThrow(RangeError);
    await expect(closeSignal({ positionId: 'pos-nan', closed: { ...sampleClose, realisedPnl: Number.POSITIVE_INFINITY }, now: 4000 })).rejects.toThrow(RangeError);
  });

  it('3b. The managed field and the exit kind are written and read back. A row written before they existed reads as managed null and exitKind null. A bad managed value is refused.', async () => {
    const managed = { stopPrice: 49000.5, entryKind: 'fallback' as const };
    await insertSignal(signal({ positionId: 'pos-managed-1', book: 't80d', managed }));
    expect((await getSignal('pos-managed-1'))?.managed).toEqual(managed);
    await insertSignal(signal({ positionId: 'pos-managed-2', book: 't80d', managed: { stopPrice: null, entryKind: 'limit' } }));
    expect((await getSignal('pos-managed-2'))?.managed).toEqual({ stopPrice: null, entryKind: 'limit' });
    await insertSignal(signal({ positionId: 'pos-managed-3', book: 't80d', managed: { stopPrice: 1.5, entryKind: 'unknown' } }));
    expect((await getSignal('pos-managed-3'))?.managed).toEqual({ stopPrice: 1.5, entryKind: 'unknown' });
    await insertSignal(signal({ positionId: 'pos-plain-1' }));
    expect((await getSignal('pos-plain-1'))?.managed).toBeNull();

    expect(await closeSignal({ positionId: 'pos-managed-1', closed: { ...sampleClose, exitKind: 'limit' }, now: 4000 })).toBe(true);
    expect((await getSignal('pos-managed-1'))?.closed?.exitKind).toBe('limit');
    expect(await closeSignal({ positionId: 'pos-managed-2', closed: { ...sampleClose, exitKind: 'market' }, now: 4000 })).toBe(true);
    expect((await getSignal('pos-managed-2'))?.closed?.exitKind).toBe('market');
    expect(await closeSignal({ positionId: 'pos-plain-1', closed: sampleClose, now: 4000 })).toBe(true);
    expect((await getSignal('pos-plain-1'))?.closed?.exitKind).toBeNull();
    const closedBook = await listClosedSignals({ book: 't80d' });
    expect(closedBook.map((r) => [r.positionId, r.managed?.entryKind, r.closed?.exitKind]).sort()).toEqual([
      ['pos-managed-1', 'fallback', 'limit'],
      ['pos-managed-2', 'limit', 'market'],
    ]);

    // Engine version 9: a target price is written and read back, and a row without one reads without the key.
    await insertSignal(signal({ positionId: 'pos-target-1', book: 'pc90p', managed: { stopPrice: 49000.5, targetPrice: 51000.25, entryKind: 'limit' } }));
    expect((await getSignal('pos-target-1'))?.managed).toEqual({ stopPrice: 49000.5, targetPrice: 51000.25, entryKind: 'limit' });
    expect('targetPrice' in ((await getSignal('pos-managed-1'))?.managed ?? {})).toBe(false);
    await expect(
      insertSignal(signal({ positionId: 'pos-target-bad', managed: { stopPrice: 1, targetPrice: -1, entryKind: 'limit' } }))
    ).rejects.toThrow(RangeError);
    expect(await TraderSignal.countDocuments({ positionId: 'pos-target-bad' })).toBe(0);

    // Refused: an unknown entry kind, a stop of 0, an exit kind outside the list.
    await expect(
      insertSignal(signal({ positionId: 'pos-bad-1', managed: { stopPrice: 1, entryKind: 'fast' as unknown as 'limit' } }))
    ).rejects.toThrow(RangeError);
    await expect(
      insertSignal(signal({ positionId: 'pos-bad-2', managed: { stopPrice: 0, entryKind: 'limit' } }))
    ).rejects.toThrow(RangeError);
    await expect(
      closeSignal({ positionId: 'pos-bad-3', closed: { ...sampleClose, exitKind: 'stop' as unknown as 'limit' }, now: 1 })
    ).rejects.toThrow(RangeError);
    expect(await TraderSignal.countDocuments({ positionId: { $in: ['pos-bad-1', 'pos-bad-2', 'pos-bad-3'] } })).toBe(0);

    // A document written by the engine before this change has neither field (inserted as it was, bypassing the model).
    const legacy = signal({ positionId: 'pos-legacy-1', closed: sampleClose, finished: true }) as unknown as Record<string, unknown>;
    delete legacy.managed;
    const legacyClosed = { ...(legacy.closed as Record<string, unknown>) };
    delete legacyClosed.exitKind;
    legacy.closed = legacyClosed;
    await TraderSignal.collection.insertOne(legacy);
    const raw = (await TraderSignal.collection.findOne({ positionId: 'pos-legacy-1' })) as Record<string, unknown>;
    expect('managed' in raw).toBe(false);
    expect('exitKind' in (raw.closed as Record<string, unknown>)).toBe(false);
    const old = await getSignal('pos-legacy-1');
    expect(old?.managed).toBeNull();
    expect(old?.closed?.exitKind).toBeNull();
    expect((await listClosedSignals()).find((r) => r.positionId === 'pos-legacy-1')?.closed?.exitKind).toBeNull();
    expect((await listUnfinishedSignals()).some((r) => r.positionId === 'pos-legacy-1')).toBe(false);
  });

  it('4. setSignalLevels writes once: the second call with OTHER levels answers false and the first levels stay. The same for setSignalReasons and for closeSignal.', async () => {
    await insertSignal(signal({ positionId: 'pos-once-1', levels: null, reasons: null, closed: null }));

    const levelsOk = await setSignalLevels({ positionId: 'pos-once-1', levels: sampleLevels, now: 2000 });
    expect(levelsOk).toBe(true);
    const levelsSecond = await setSignalLevels({
      positionId: 'pos-once-1',
      levels: { ...sampleLevels, tp1: 99999 },
      now: 2500,
    });
    expect(levelsSecond).toBe(false);

    const reasonsOk = await setSignalReasons({ positionId: 'pos-once-1', reasons: sampleReasons, now: 3000 });
    expect(reasonsOk).toBe(true);
    const reasonsSecond = await setSignalReasons({
      positionId: 'pos-once-1',
      reasons: { ...sampleReasons, lines: ['other lines'] },
      now: 3500,
    });
    expect(reasonsSecond).toBe(false);

    const closeOk = await closeSignal({ positionId: 'pos-once-1', closed: sampleClose, now: 4000 });
    expect(closeOk).toBe(true);
    const closeSecond = await closeSignal({
      positionId: 'pos-once-1',
      closed: { ...sampleClose, exitPrice: 1 },
      now: 4500,
    });
    expect(closeSecond).toBe(false);

    const row = await getSignal('pos-once-1');
    expect(row?.levels?.tp1).toBe(52000);
    expect(row?.reasons?.lines).toEqual(sampleReasons.lines);
    expect(row?.closed?.exitPrice).toBe(52000);
  });

  it('5. recordSignalTouches: a later trackedUntil writes, an equal or earlier one answers false and changes nothing.', async () => {
    await insertSignal(signal({ positionId: 'pos-touch-1', trackedUntil: 1000 }));

    const updated = await recordSignalTouches({
      positionId: 'pos-touch-1',
      touches: { ...EMPTY_SIGNAL_TOUCHES, tp1T: 1500 },
      trackedUntil: 2000,
      now: 2000,
    });
    expect(updated).toBe(true);

    const equal = await recordSignalTouches({
      positionId: 'pos-touch-1',
      touches: { ...EMPTY_SIGNAL_TOUCHES, tp1T: 1800 },
      trackedUntil: 2000,
      now: 2100,
    });
    expect(equal).toBe(false);

    const earlier = await recordSignalTouches({
      positionId: 'pos-touch-1',
      touches: { ...EMPTY_SIGNAL_TOUCHES, tp1T: 1200 },
      trackedUntil: 1500,
      now: 2200,
    });
    expect(earlier).toBe(false);

    const row = await getSignal('pos-touch-1');
    expect(row?.trackedUntil).toBe(2000);
    expect(row?.touches.tp1T).toBe(1500);
  });

  it('6. setSignalDemoFill: entryAvg is set once, a second call answers false, exitAvg is independent of it. A price of 0 is a RangeError.', async () => {
    await insertSignal(signal({ positionId: 'pos-demo-1', demo: { entryAvg: null, exitAvg: null } }));

    const entryFirst = await setSignalDemoFill({
      positionId: 'pos-demo-1',
      which: 'entryAvg',
      price: 50100,
      now: 2000,
    });
    expect(entryFirst).toBe(true);

    const entrySecond = await setSignalDemoFill({
      positionId: 'pos-demo-1',
      which: 'entryAvg',
      price: 50200,
      now: 2100,
    });
    expect(entrySecond).toBe(false);

    const exitFirst = await setSignalDemoFill({
      positionId: 'pos-demo-1',
      which: 'exitAvg',
      price: 52000,
      now: 2200,
    });
    expect(exitFirst).toBe(true);

    const row = await getSignal('pos-demo-1');
    expect(row?.demo).toEqual({ entryAvg: 50100, exitAvg: 52000 });

    await expect(
      setSignalDemoFill({
        positionId: 'pos-demo-1',
        which: 'entryAvg',
        price: 0,
        now: 2300,
      })
    ).rejects.toThrow(RangeError);
  });

  it('7. finishSignal: true once, false the second time, false for an unknown position.', async () => {
    await insertSignal(signal({ positionId: 'pos-fin-1', finished: false }));

    const finFirst = await finishSignal({ positionId: 'pos-fin-1', now: 2000 });
    expect(finFirst).toBe(true);

    const finSecond = await finishSignal({ positionId: 'pos-fin-1', now: 2100 });
    expect(finSecond).toBe(false);

    const finUnknown = await finishSignal({ positionId: 'pos-unknown-404', now: 2200 });
    expect(finUnknown).toBe(false);

    const row = await getSignal('pos-fin-1');
    expect(row?.finished).toBe(true);
  });

  it('8. insertSignalPost: a duplicate postKey answers false. The model refuses an empty text, a text of 4097 characters, a status outside the list.', async () => {
    const p1 = post({ postKey: 'pk-dup-1', positionId: 'pos-post-group-1', createdAt: 1000 });
    const p2 = post({ postKey: 'pk-dup-2', positionId: 'pos-post-group-1', createdAt: 2000 });
    expect(await insertSignalPost(p1)).toBe(true);
    expect(await insertSignalPost(p1)).toBe(false);
    expect(await insertSignalPost(p2)).toBe(true);

    const fetchedPost = await getSignalPost('pk-dup-1');
    expect(fetchedPost?.postKey).toBe('pk-dup-1');

    const byPos = await listSignalPosts({ positionId: 'pos-post-group-1' });
    expect(byPos.map((p) => p.postKey)).toEqual(['pk-dup-1', 'pk-dup-2']);

    await expect(insertSignalPost(post({ text: '' }))).rejects.toThrow();
    await expect(insertSignalPost(post({ text: 'a'.repeat(4097) }))).rejects.toThrow();
    await expect(insertSignalPost(post({ status: 'invalid_status' as unknown as SignalPostStatus }))).rejects.toThrow();

    await expect(new TraderSignalPost(post({ text: '' })).validate()).rejects.toThrow();
    await expect(new TraderSignalPost(post({ text: 'a'.repeat(4097) })).validate()).rejects.toThrow();
    await expect(new TraderSignalPost(post({ status: 'invalid_status' as unknown as SignalPostStatus })).validate()).rejects.toThrow();
  });

  it('9. claimSignalPost on a pending post due now: returns the row with status sending, the owner, claimedAt, attempts 1. A second claim by another owner returns null. Twenty claims at once by ten owners: exactly one non-null.', async () => {
    const now = 2_000_000;
    await insertSignalPost(post({ postKey: 'pk-claim-1', status: 'pending', notBefore: now - 1000, attempts: 0 }));

    const claimed = await claimSignalPost({ postKey: 'pk-claim-1', owner: 'owner-alpha-12', now });
    expect(claimed).not.toBeNull();
    expect(claimed?.status).toBe('sending');
    expect(claimed?.claimedBy).toBe('owner-alpha-12');
    expect(claimed?.claimedAt).toBe(now);
    expect(claimed?.attempts).toBe(1);

    const secondClaim = await claimSignalPost({ postKey: 'pk-claim-1', owner: 'owner-beta-3456', now: now + 10 });
    expect(secondClaim).toBeNull();

    await insertSignalPost(post({ postKey: 'pk-claim-race', status: 'pending', notBefore: now, attempts: 0 }));
    const raceClaims = await Promise.all(
      Array.from({ length: 20 }, (_, i) =>
        claimSignalPost({ postKey: 'pk-claim-race', owner: `owner-${i % 10}-runner`, now })
      )
    );
    const nonNullClaims = raceClaims.filter(Boolean);
    expect(nonNullClaims.length).toBe(1);
    expect(nonNullClaims[0]?.attempts).toBe(1);
  });

  it('10. claimSignalPost returns null for a post whose notBefore is in the future, and for statuses sent, failed, dry, skipped_old, sending. It claims an unknown post that is due (attempts becomes 2).', async () => {
    const now = 2_000_000;
    await insertSignalPost(post({ postKey: 'pk-future', status: 'pending', notBefore: now + 5000 }));
    expect(await claimSignalPost({ postKey: 'pk-future', owner: 'owner-12345678', now })).toBeNull();

    const nonClaimableStatuses: SignalPostStatus[] = ['sent', 'failed', 'dry', 'skipped_old', 'sending'];
    for (const st of nonClaimableStatuses) {
      const key = `pk-st-${st}`;
      await insertSignalPost(post({ postKey: key, status: st, notBefore: now - 100 }));
      expect(await claimSignalPost({ postKey: key, owner: 'owner-12345678', now })).toBeNull();
    }

    await insertSignalPost(post({ postKey: 'pk-unknown-due', status: 'unknown', notBefore: now - 100, attempts: 1 }));
    const claimedUnknown = await claimSignalPost({ postKey: 'pk-unknown-due', owner: 'owner-12345678', now });
    expect(claimedUnknown).not.toBeNull();
    expect(claimedUnknown?.status).toBe('sending');
    expect(claimedUnknown?.attempts).toBe(2);
  });

  it('11. recordSignalPostSent by the claiming owner: status sent, messageId, sentAt. By another owner: false, nothing changes. On a post that is not sending: false. A messageId of 0 or 1.5 is a RangeError.', async () => {
    const now = 2_000_000;
    await insertSignalPost(
      post({ postKey: 'pk-sent-1', status: 'sending', claimedBy: 'owner-claimed-1', claimedAt: now - 100 })
    );

    const wrongOwner = await recordSignalPostSent({
      postKey: 'pk-sent-1',
      owner: 'owner-wrong-123',
      messageId: 101,
      now,
    });
    expect(wrongOwner).toBe(false);

    const rightOwner = await recordSignalPostSent({
      postKey: 'pk-sent-1',
      owner: 'owner-claimed-1',
      messageId: 101,
      now,
    });
    expect(rightOwner).toBe(true);

    const sentRow = await getSignalPost('pk-sent-1');
    expect(sentRow?.status).toBe('sent');
    expect(sentRow?.messageId).toBe(101);
    expect(sentRow?.sentAt).toBe(now);
    expect(sentRow?.lastError).toBeNull();

    const notSending = await recordSignalPostSent({
      postKey: 'pk-sent-1',
      owner: 'owner-claimed-1',
      messageId: 102,
      now: now + 10,
    });
    expect(notSending).toBe(false);

    await expect(
      recordSignalPostSent({ postKey: 'pk-sent-1', owner: 'owner-claimed-1', messageId: 0, now })
    ).rejects.toThrow(RangeError);
    await expect(
      recordSignalPostSent({ postKey: 'pk-sent-1', owner: 'owner-claimed-1', messageId: 1.5, now })
    ).rejects.toThrow(RangeError);
  });

  it('12. recordSignalPostOutcome: pending with a notBefore (the post is due again only then), unknown with a notBefore, failed, skipped_old. Without a notBefore for pending or unknown: a RangeError. By another owner: false. A 500 character lastError is stored cut to 300.', async () => {
    const now = 2_000_000;
    const owner = 'owner-out-12345';

    await insertSignalPost(post({ postKey: 'pk-out-pending', status: 'sending', claimedBy: owner }));
    const resPending = await recordSignalPostOutcome({
      postKey: 'pk-out-pending',
      owner,
      now,
      status: 'pending',
      notBefore: now + 5000,
    });
    expect(resPending).toBe(true);
    const postPending = await getSignalPost('pk-out-pending');
    expect(postPending?.status).toBe('pending');
    expect(postPending?.notBefore).toBe(now + 5000);

    await insertSignalPost(post({ postKey: 'pk-out-unknown', status: 'sending', claimedBy: owner }));
    const resUnknown = await recordSignalPostOutcome({
      postKey: 'pk-out-unknown',
      owner,
      now,
      status: 'unknown',
      notBefore: now + 10000,
    });
    expect(resUnknown).toBe(true);
    const postUnknown = await getSignalPost('pk-out-unknown');
    expect(postUnknown?.status).toBe('unknown');
    expect(postUnknown?.notBefore).toBe(now + 10000);

    await insertSignalPost(post({ postKey: 'pk-out-failed', status: 'sending', claimedBy: owner }));
    const longErr = 'x'.repeat(500);
    const resFailed = await recordSignalPostOutcome({
      postKey: 'pk-out-failed',
      owner,
      now,
      status: 'failed',
      lastError: longErr,
    });
    expect(resFailed).toBe(true);
    const postFailed = await getSignalPost('pk-out-failed');
    expect(postFailed?.status).toBe('failed');
    expect(postFailed?.lastError?.length).toBe(300);
    expect(postFailed?.lastError).toBe('x'.repeat(300));

    await insertSignalPost(post({ postKey: 'pk-out-skipped', status: 'sending', claimedBy: owner }));
    const resSkipped = await recordSignalPostOutcome({
      postKey: 'pk-out-skipped',
      owner,
      now,
      status: 'skipped_old',
    });
    expect(resSkipped).toBe(true);
    expect((await getSignalPost('pk-out-skipped'))?.status).toBe('skipped_old');

    await insertSignalPost(post({ postKey: 'pk-no-nb-1', status: 'sending', claimedBy: owner }));
    await expect(
      recordSignalPostOutcome({ postKey: 'pk-no-nb-1', owner, now, status: 'pending' })
    ).rejects.toThrow(RangeError);
    await expect(
      recordSignalPostOutcome({ postKey: 'pk-no-nb-1', owner, now, status: 'unknown' })
    ).rejects.toThrow(RangeError);

    const wrongOwner = await recordSignalPostOutcome({
      postKey: 'pk-no-nb-1',
      owner: 'owner-other-999',
      now,
      status: 'failed',
    });
    expect(wrongOwner).toBe(false);
  });

  it('13. releaseStaleSignalPosts: a sending post claimed 61 s ago becomes unknown with notBefore = now + retryAfterMs, one claimed 59 s ago stays sending. It returns the count.', async () => {
    const now = 2_000_000;
    const claimStaleMs = 60_000;
    const retryAfterMs = 30_000;

    await insertSignalPost(
      post({
        postKey: 'pk-stale-1',
        status: 'sending',
        claimedBy: 'owner-stale-1',
        claimedAt: now - 61_000,
      })
    );
    await insertSignalPost(
      post({
        postKey: 'pk-fresh-1',
        status: 'sending',
        claimedBy: 'owner-fresh-1',
        claimedAt: now - 59_000,
      })
    );

    const count = await releaseStaleSignalPosts({ now, claimStaleMs, retryAfterMs });
    expect(count).toBe(1);

    const stalePost = await getSignalPost('pk-stale-1');
    expect(stalePost?.status).toBe('unknown');
    expect(stalePost?.notBefore).toBe(now + retryAfterMs);

    const freshPost = await getSignalPost('pk-fresh-1');
    expect(freshPost?.status).toBe('sending');
  });

  it('14. listDueSignalPosts: pending and unknown posts that are due, oldest first, not the future ones, not the final ones, at most limit.', async () => {
    const now = 2_000_000;
    await insertSignalPost(post({ postKey: 'pk-due-1', status: 'pending', notBefore: now - 1000, createdAt: 1000 }));
    await insertSignalPost(post({ postKey: 'pk-due-2', status: 'unknown', notBefore: now, createdAt: 2000 }));
    await insertSignalPost(post({ postKey: 'pk-future-1', status: 'pending', notBefore: now + 1000, createdAt: 3000 }));
    await insertSignalPost(post({ postKey: 'pk-sent-1', status: 'sent', notBefore: now - 1000, createdAt: 500 }));
    await insertSignalPost(post({ postKey: 'pk-failed-1', status: 'failed', notBefore: now - 1000, createdAt: 600 }));

    const dueAll = await listDueSignalPosts({ now, limit: 10 });
    expect(dueAll.map((p) => p.postKey)).toEqual(['pk-due-1', 'pk-due-2']);

    const dueLimited = await listDueSignalPosts({ now, limit: 1 });
    expect(dueLimited.map((p) => p.postKey)).toEqual(['pk-due-1']);
  });

  it('15. skipSignalPost: a pending post becomes skipped_old, a sending or sent post is not touched (false).', async () => {
    const now = 2_000_000;
    await insertSignalPost(post({ postKey: 'pk-skip-pend', status: 'pending' }));
    await insertSignalPost(post({ postKey: 'pk-skip-send', status: 'sending', claimedBy: 'owner-test-12' }));
    await insertSignalPost(post({ postKey: 'pk-skip-sent', status: 'sent' }));

    const skipped = await skipSignalPost({ postKey: 'pk-skip-pend', now });
    expect(skipped).toBe(true);
    expect((await getSignalPost('pk-skip-pend'))?.status).toBe('skipped_old');

    expect(await skipSignalPost({ postKey: 'pk-skip-send', now })).toBe(false);
    expect((await getSignalPost('pk-skip-send'))?.status).toBe('sending');

    expect(await skipSignalPost({ postKey: 'pk-skip-sent', now })).toBe(false);
    expect((await getSignalPost('pk-skip-sent'))?.status).toBe('sent');
  });

  it('16. countSignalPosts has every status as a key, zeros included.', async () => {
    await insertSignalPost(post({ postKey: 'pk-c-1', status: 'pending' }));
    await insertSignalPost(post({ postKey: 'pk-c-2', status: 'sent' }));

    const counts = await countSignalPosts();
    for (const status of SIGNAL_POST_STATUSES) {
      expect(counts).toHaveProperty(status);
      expect(typeof counts[status]).toBe('number');
    }
    expect(counts.pending).toBe(1);
    expect(counts.sent).toBe(1);
    expect(counts.unknown).toBe(0);
    expect(counts.failed).toBe(0);
    expect(counts.dry).toBe(0);
    expect(counts.skipped_old).toBe(0);
    expect(counts.sending).toBe(0);
  });

  it('17. getSignalState on an empty database is DEFAULT_SIGNAL_STATE and writes nothing. signalHeartbeat creates one row with muted: false and sinceT: null. A second heartbeat with another mode updates it, and there is still one row.', async () => {
    const s0 = await getSignalState();
    expect(s0).toEqual(DEFAULT_SIGNAL_STATE);
    expect(await TraderSignalStateModel.countDocuments()).toBe(0);

    await signalHeartbeat({ instanceId: 'inst-test-1234', now: 1000, mode: 'live' });
    expect(await TraderSignalStateModel.countDocuments()).toBe(1);
    const s1 = await getSignalState();
    expect(s1.muted).toBe(false);
    expect(s1.sinceT).toBeNull();
    expect(s1.mode).toBe('live');
    expect(s1.instanceId).toBe('inst-test-1234');
    expect(s1.heartbeatAt).toBe(1000);

    await signalHeartbeat({ instanceId: 'inst-test-1234', now: 2000, mode: 'dry_run' });
    expect(await TraderSignalStateModel.countDocuments()).toBe(1);
    const s2 = await getSignalState();
    expect(s2.mode).toBe('dry_run');
    expect(s2.heartbeatAt).toBe(2000);
  });

  it('18. ensureSignalSince: sets it once (returns now), a later call returns the FIRST value. On an empty database it creates the row.', async () => {
    expect(await TraderSignalStateModel.countDocuments()).toBe(0);

    const first = await ensureSignalSince({ now: 5000 });
    expect(first).toBe(5000);
    expect(await TraderSignalStateModel.countDocuments()).toBe(1);

    const second = await ensureSignalSince({ now: 8000 });
    expect(second).toBe(5000);

    const state = await getSignalState();
    expect(state.sinceT).toBe(5000);
  });

  it('19. setSignalMuted({ muted: true }) then signalHeartbeat, recordSignalSendOk, recordSignalError, ensureSignalSince, setSignalLegendMessageId: the state is still muted with the same mutedBy and mutedAt. setSignalMuted({ muted: false }) clears it and records the caller.', async () => {
    const m1 = await setSignalMuted({ muted: true, caller: 'admin-alice', now: 1000 });
    expect(m1.muted).toBe(true);
    expect(m1.mutedBy).toBe('admin-alice');
    expect(m1.mutedAt).toBe(1000);

    await signalHeartbeat({ instanceId: 'inst-runner-99', now: 2000, mode: 'live' });
    await recordSignalSendOk({ now: 3000 });
    await recordSignalError({ error: 'telegram connection timeout', now: 4000 });
    await ensureSignalSince({ now: 5000 });
    await setSignalLegendMessageId({ messageId: 42, now: 6000 });

    const s = await getSignalState();
    expect(s.muted).toBe(true);
    expect(s.mutedBy).toBe('admin-alice');
    expect(s.mutedAt).toBe(1000);
    expect(s.mode).toBe('live');
    expect(s.lastSendOkAt).toBe(3000);
    expect(s.lastError).toBe('telegram connection timeout');
    expect(s.sinceT).toBe(5000);
    expect(s.legendMessageId).toBe(42);

    const m2 = await setSignalMuted({ muted: false, caller: 'admin-bob', now: 7000 });
    expect(m2.muted).toBe(false);
    expect(m2.mutedBy).toBe('admin-bob');
    expect(m2.mutedAt).toBe(7000);
  });

  it('20. WITHOUT the unique index (drop the indexes of TraderSignalStateModel.collection): three setSignalMuted calls and three heartbeats leave exactly ONE row. With two raw rows inserted by hand, one muted and one not, getSignalState().muted is true, and setSignalMuted({ muted: false }) clears both.', async () => {
    await TraderSignalStateModel.collection.dropIndexes();

    await setSignalMuted({ muted: true, caller: 'admin-1', now: 1000 });
    await setSignalMuted({ muted: true, caller: 'admin-2', now: 1100 });
    await setSignalMuted({ muted: false, caller: 'admin-3', now: 1200 });
    await signalHeartbeat({ instanceId: 'inst-hb-11', now: 2000, mode: 'live' });
    await signalHeartbeat({ instanceId: 'inst-hb-12', now: 2100, mode: 'live' });
    await signalHeartbeat({ instanceId: 'inst-hb-13', now: 2200, mode: 'dry_run' });

    expect(await TraderSignalStateModel.countDocuments()).toBe(1);

    await TraderSignalStateModel.deleteMany({});

    await TraderSignalStateModel.collection.insertOne({
      ...DEFAULT_SIGNAL_STATE,
      instanceId: 'inst-raw-1',
      muted: false,
    });
    await TraderSignalStateModel.collection.insertOne({
      ...DEFAULT_SIGNAL_STATE,
      instanceId: 'inst-raw-2',
      muted: true,
      mutedBy: 'operator-raw',
      mutedAt: 500,
    });

    const combinedState = await getSignalState();
    expect(combinedState.muted).toBe(true);
    expect(combinedState.mutedBy).toBe('operator-raw');

    const unmutedState = await setSignalMuted({ muted: false, caller: 'operator-clean', now: 3000 });
    expect(unmutedState.muted).toBe(false);

    const rawRows = await TraderSignalStateModel.find({}).lean();
    expect(rawRows.length).toBe(2);
    expect(rawRows.every((r) => r.muted === false)).toBe(true);
    expect(rawRows.every((r) => r.mutedBy === 'operator-clean')).toBe(true);
  });

  it('21. Argument checks: a now of NaN, an owner of three characters, an empty caller, a caller of 65 characters, a mode outside the list: each a RangeError and nothing is written (the three collections stay empty).', async () => {
    await expect(signalHeartbeat({ instanceId: 'inst-valid-123', now: Number.NaN, mode: 'live' })).rejects.toThrow(
      RangeError
    );

    await expect(claimSignalPost({ postKey: 'pk-valid-key', owner: 'abc', now: 1000 })).rejects.toThrow(
      RangeError
    );

    await expect(setSignalMuted({ muted: true, caller: '', now: 1000 })).rejects.toThrow(
      RangeError
    );

    await expect(setSignalMuted({ muted: true, caller: 'a'.repeat(65), now: 1000 })).rejects.toThrow(
      RangeError
    );

    await expect(
      signalHeartbeat({ instanceId: 'inst-valid-123', now: 1000, mode: 'invalid_mode' as unknown as SignalMode })
    ).rejects.toThrow(RangeError);

    expect(await TraderSignal.countDocuments()).toBe(0);
    expect(await TraderSignalPost.countDocuments()).toBe(0);
    expect(await TraderSignalStateModel.countDocuments()).toBe(0);
  });

  it('21b. claimSignalPost with expectedAttempts claims only a row with that count of claims, and refuses a count that is not a whole number', async () => {
    const now = 5_000;
    await insertSignalPost(post({ postKey: 'pk-cas', status: 'unknown', attempts: 1, notBefore: now }));
    expect(await claimSignalPost({ postKey: 'pk-cas', owner: 'owner-12345678', now, expectedAttempts: 0 })).toBeNull();
    const untouched = await getSignalPost('pk-cas');
    expect(untouched?.status).toBe('unknown');
    expect(untouched?.attempts).toBe(1);
    expect(untouched?.claimedBy).toBeNull();

    const claimed = await claimSignalPost({ postKey: 'pk-cas', owner: 'owner-12345678', now, expectedAttempts: 1 });
    expect(claimed?.status).toBe('sending');
    expect(claimed?.attempts).toBe(2);

    for (const bad of [-1, 1.5, Number.NaN]) {
      await expect(
        claimSignalPost({ postKey: 'pk-cas', owner: 'owner-12345678', now, expectedAttempts: bad })
      ).rejects.toThrow(RangeError);
    }
  });

  it('21c. posts of one instant are listed in the order they were inserted', async () => {
    const keys = ['pk-order-c', 'pk-order-a', 'pk-order-d', 'pk-order-b'];
    for (const postKey of keys) {
      await insertSignalPost(post({ postKey, status: 'pending', notBefore: 1_000, createdAt: 1_000 }));
    }
    const due = await listDueSignalPosts({ now: 2_000 });
    expect(due.map((p) => p.postKey)).toEqual(keys);
  });

  it('22. the state error text is cut to 300 characters, and a good send clears it', async () => {
    await recordSignalError({ error: 'e'.repeat(500), now: 1_000 });
    let state = await getSignalState();
    expect(state.lastError).toBe('e'.repeat(300));
    expect(state.lastSendOkAt).toBeNull();

    await recordSignalSendOk({ now: 2_000 });
    state = await getSignalState();
    expect(state.lastError).toBeNull();
    expect(state.lastSendOkAt).toBe(2_000);
    expect(await TraderSignalStateModel.countDocuments()).toBe(1);
  });
});
