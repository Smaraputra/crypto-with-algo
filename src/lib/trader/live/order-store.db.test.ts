// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import {
  claimLiveSend,
  countLiveEntriesSent,
  ensureLiveOrderIndexes,
  getLiveOrder,
  insertLiveOrder,
  listLiveOrdersOfTrade,
  listOpenLiveOrders,
  recordLiveOrderResult,
  takeLiveOrder,
  releaseLiveSend,
  assertLiveOrderIndexes,
  type LiveOrderResultPatch,
} from './order-store';
import type { LiveOrderRecord } from './types';
import { TraderLiveOrder } from '@/lib/models/trader-live-order';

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
  await ensureLiveOrderIndexes();
});

function order(overrides: Partial<LiveOrderRecord> = {}): LiveOrderRecord {
  const freshId = crypto.randomUUID();
  const tradeId = overrides.tradeId ?? freshId;
  const clientId = overrides.clientId ?? `le-${freshId.replace(/-/g, '')}`;
  return {
    venue: overrides.venue ?? 'demo',
    clientId,
    tradeId,
    kind: overrides.kind ?? 'entry',
    symbol: overrides.symbol ?? 'BTCUSDT',
    side: overrides.side ?? 'buy',
    qty: overrides.qty ?? 0.5,
    reduceOnly: overrides.reduceOnly ?? false,
    triggerPrice: overrides.triggerPrice ?? null,
    status: overrides.status ?? 'pending',
    reason: overrides.reason ?? null,
    venueCode: overrides.venueCode ?? null,
    venueOrderId: overrides.venueOrderId ?? null,
    triggeredOrderId: overrides.triggeredOrderId ?? null,
    venueStatus: overrides.venueStatus ?? null,
    executedQty: overrides.executedQty ?? null,
    avgPrice: overrides.avgPrice ?? null,
    venueBid: overrides.venueBid ?? null,
    venueAsk: overrides.venueAsk ?? null,
    attempts: overrides.attempts ?? 0,
    claimedBy: overrides.claimedBy ?? null,
    claimedAt: overrides.claimedAt ?? null,
    sentAt: overrides.sentAt ?? null,
    venueT: overrides.venueT ?? null,
    createdAt: overrides.createdAt ?? 1_000_000,
    updatedAt: overrides.updatedAt ?? 1_000_000,
  };
}

describe('trader live order store db integration', () => {
  it('1. insert and read back: every field of a pending row survives, with no _id or __v', async () => {
    const row = order();
    const inserted = await insertLiveOrder(row);
    expect(inserted).toBe(true);

    const fetched = await getLiveOrder('demo', row.clientId);
    expect(fetched).toEqual(row);
    expect((fetched as unknown as Record<string, unknown>)._id).toBeUndefined();
    expect((fetched as unknown as Record<string, unknown>).__v).toBeUndefined();
  });

  it('2. the client id is unique per venue', async () => {
    const row = order({ clientId: 'le-fixedclientid123456789012' });
    const first = await insertLiveOrder(row);
    expect(first).toBe(true);

    const second = await insertLiveOrder(row);
    expect(second).toBe(false);
    const demoRows = await listOpenLiveOrders('demo');
    expect(demoRows).toHaveLength(1);

    const liveRow = order({ venue: 'live', clientId: row.clientId });
    const liveInserted = await insertLiveOrder(liveRow);
    expect(liveInserted).toBe(true);
  });

  it('3. insert refuses a row that is not a fresh pending row or whose kind and flags disagree', async () => {
    const invalidRows: LiveOrderRecord[] = [
      order({ status: 'filled' }),
      order({ attempts: 1 }),
      order({ sentAt: 1000 }),
      order({ claimedBy: 'instance-1' }),
      order({ qty: 0 }),
      order({ kind: 'entry', reduceOnly: true }),
      order({ kind: 'exit', reduceOnly: false }),
      order({ kind: 'flatten', reduceOnly: false }),
      order({ kind: 'stop', reduceOnly: true, triggerPrice: null }),
      order({ kind: 'stop', reduceOnly: true, triggerPrice: 0 }),
      order({ kind: 'stop', reduceOnly: false, triggerPrice: 50000 }),
      order({ kind: 'entry', triggerPrice: 50000 }),
      order({ clientId: 'a'.repeat(37) }),
      order({ clientId: 'bad client id' }),
      order({ venue: 'unknown' as never }),
    ];

    for (const r of invalidRows) {
      await expect(insertLiveOrder(r)).rejects.toThrow(RangeError);
    }

    const demoOpen = await listOpenLiveOrders('demo');
    const liveOpen = await listOpenLiveOrders('live');
    expect(demoOpen).toHaveLength(0);
    expect(liveOpen).toHaveLength(0);
  });

  it('4. claim: the first claim of a pending row sets the claim, sentAt and attempts 1 and returns the row', async () => {
    const row = order();
    await insertLiveOrder(row);

    const claimed = await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 10_000,
      claimStaleMs: 5_000,
    });

    expect(claimed).not.toBeNull();
    expect(claimed?.claimedBy).toBe('follower-1');
    expect(claimed?.claimedAt).toBe(10_000);
    expect(claimed?.sentAt).toBe(10_000);
    expect(claimed?.attempts).toBe(1);
    expect(claimed?.updatedAt).toBe(10_000);
  });

  it('5. a row is sent at most once: no second claim, by the same owner, by another owner, or after the claim went stale', async () => {
    const row = order();
    await insertLiveOrder(row);

    const first = await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 10_000,
      claimStaleMs: 5_000,
    });
    expect(first).not.toBeNull();

    const sameOwner = await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 11_000,
      claimStaleMs: 5_000,
    });
    expect(sameOwner).toBeNull();

    const anotherOwner = await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-2',
      now: 11_000,
      claimStaleMs: 5_000,
    });
    expect(anotherOwner).toBeNull();

    const afterStale = await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-2',
      now: 100_000,
      claimStaleMs: 5_000,
    });
    expect(afterStale).toBeNull();

    const current = await getLiveOrder('demo', row.clientId);
    expect(current?.attempts).toBe(1);
    expect(current?.sentAt).toBe(10_000);
  });

  it('6. two claims of one row at the same time: exactly one wins', async () => {
    const row = order();
    await insertLiveOrder(row);

    const [claimA, claimB] = await Promise.all([
      claimLiveSend({
        venue: 'demo',
        clientId: row.clientId,
        owner: 'follower-1',
        now: 10_000,
        claimStaleMs: 5_000,
      }),
      claimLiveSend({
        venue: 'demo',
        clientId: row.clientId,
        owner: 'follower-2',
        now: 10_000,
        claimStaleMs: 5_000,
      }),
    ]);

    const winnerCount = (claimA ? 1 : 0) + (claimB ? 1 : 0);
    expect(winnerCount).toBe(1);
  });

  it('7. a claim needs a free, own or stale claim', async () => {
    const row = order();
    await insertLiveOrder(row);

    const takenByA = await takeLiveOrder({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 1_000,
      claimStaleMs: 5_000,
    });
    expect(takenByA).not.toBeNull();

    const freshClaimB = await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-2',
      now: 2_000,
      claimStaleMs: 5_000,
    });
    expect(freshClaimB).toBeNull();

    const ownClaimA = await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 2_500,
      claimStaleMs: 5_000,
    });
    expect(ownClaimA).not.toBeNull();

    const row2 = order();
    await insertLiveOrder(row2);
    await takeLiveOrder({
      venue: 'demo',
      clientId: row2.clientId,
      owner: 'follower-1',
      now: 1_000,
      claimStaleMs: 5_000,
    });

    const staleClaimB = await claimLiveSend({
      venue: 'demo',
      clientId: row2.clientId,
      owner: 'follower-2',
      now: 7_000,
      claimStaleMs: 5_000,
    });
    expect(staleClaimB).not.toBeNull();
  });

  it('8. take over: an open row with a free, own or stale claim, and it changes neither sentAt nor attempts', async () => {
    const row = order();
    await insertLiveOrder(row);

    await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 1_000,
      claimStaleMs: 5_000,
    });

    const freshTakeB = await takeLiveOrder({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-2',
      now: 2_000,
      claimStaleMs: 5_000,
    });
    expect(freshTakeB).toBeNull();

    const staleTakeB = await takeLiveOrder({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-2',
      now: 7_000,
      claimStaleMs: 5_000,
    });
    expect(staleTakeB).not.toBeNull();
    expect(staleTakeB?.claimedBy).toBe('follower-2');
    expect(staleTakeB?.sentAt).toBe(1_000);
    expect(staleTakeB?.attempts).toBe(1);

    await recordLiveOrderResult({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-2',
      now: 8_000,
      patch: {
        status: 'filled',
        executedQty: 0.5,
        avgPrice: 50_000,
      },
    });

    const finalTake = await takeLiveOrder({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-3',
      now: 20_000,
      claimStaleMs: 5_000,
    });
    expect(finalTake).toBeNull();
  });

  it('9. a result is written only by the owner and only on an open row', async () => {
    const row = order();
    await insertLiveOrder(row);

    await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 1_000,
      claimStaleMs: 5_000,
    });

    const otherResult = await recordLiveOrderResult({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-2',
      now: 1_500,
      patch: { status: 'unknown' },
    });
    expect(otherResult).toBe(false);

    const unknownResult = await recordLiveOrderResult({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 2_000,
      patch: { status: 'unknown' },
    });
    expect(unknownResult).toBe(true);

    const fillResult = await recordLiveOrderResult({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 3_000,
      patch: {
        status: 'filled',
        executedQty: 2.8,
        avgPrice: 100.5,
        venueOrderId: 3547374562,
        venueStatus: 'FILLED',
        venueT: 5,
      },
    });
    expect(fillResult).toBe(true);

    const stored = await getLiveOrder('demo', row.clientId);
    expect(stored?.status).toBe('filled');
    expect(stored?.executedQty).toBe(2.8);
    expect(stored?.avgPrice).toBe(100.5);
    expect(stored?.venueOrderId).toBe(3547374562);
    expect(stored?.venueStatus).toBe('FILLED');
    expect(stored?.venueT).toBe(5);

    const afterFinal = await recordLiveOrderResult({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 4_000,
      patch: { reason: 'gave_up' },
    });
    expect(afterFinal).toBe(false);
  });

  it('10. a stop goes pending to working to filled or cancelled, with 16 digit ids read back exactly', async () => {
    const stop1 = order({
      kind: 'stop',
      reduceOnly: true,
      triggerPrice: 48000,
      qty: 8.9,
    });
    await insertLiveOrder(stop1);

    await claimLiveSend({
      venue: 'demo',
      clientId: stop1.clientId,
      owner: 'follower-1',
      now: 1_000,
      claimStaleMs: 5_000,
    });

    const workingRes = await recordLiveOrderResult({
      venue: 'demo',
      clientId: stop1.clientId,
      owner: 'follower-1',
      now: 1_500,
      patch: {
        status: 'working',
        venueOrderId: 1000000296245676,
      },
    });
    expect(workingRes).toBe(true);

    const fillRes = await recordLiveOrderResult({
      venue: 'demo',
      clientId: stop1.clientId,
      owner: 'follower-1',
      now: 2_000,
      patch: {
        status: 'filled',
        executedQty: 8.9,
        avgPrice: 0.8986,
        triggeredOrderId: 3547379184,
        venueStatus: 'FINISHED',
      },
    });
    expect(fillRes).toBe(true);

    const readStop1 = await getLiveOrder('demo', stop1.clientId);
    expect(readStop1?.venueOrderId).toBe(1000000296245676);
    expect(readStop1?.triggeredOrderId).toBe(3547379184);

    const stop2 = order({
      kind: 'stop',
      reduceOnly: true,
      triggerPrice: 47000,
      qty: 1.0,
    });
    await insertLiveOrder(stop2);

    await claimLiveSend({
      venue: 'demo',
      clientId: stop2.clientId,
      owner: 'follower-1',
      now: 1_000,
      claimStaleMs: 5_000,
    });

    await recordLiveOrderResult({
      venue: 'demo',
      clientId: stop2.clientId,
      owner: 'follower-1',
      now: 1_500,
      patch: { status: 'working' },
    });

    const cancelRes = await recordLiveOrderResult({
      venue: 'demo',
      clientId: stop2.clientId,
      owner: 'follower-1',
      now: 2_000,
      patch: { status: 'cancelled', venueStatus: 'CANCELED' },
    });
    expect(cancelRes).toBe(true);

    const noFurtherChange = await recordLiveOrderResult({
      venue: 'demo',
      clientId: stop2.clientId,
      owner: 'follower-1',
      now: 2_500,
      patch: { venueStatus: 'OTHER' },
    });
    expect(noFurtherChange).toBe(false);
  });

  it('11. a result patch is checked before any write', async () => {
    const row = order();
    await insertLiveOrder(row);

    await claimLiveSend({
      venue: 'demo',
      clientId: row.clientId,
      owner: 'follower-1',
      now: 1_000,
      claimStaleMs: 5_000,
    });

    const badPatches: LiveOrderResultPatch[] = [
      {} as LiveOrderResultPatch,
      { sentAt: 5 } as never,
      { attempts: 0 } as never,
      { claimedBy: 'x' } as never,
      { status: 'pending' as const },
      { status: 'filled' as const },
      { status: 'filled' as const, executedQty: 0, avgPrice: 100 },
      { status: 'filled' as const, executedQty: 1 },
      { status: 'partial' as const },
      { executedQty: NaN },
      { venueOrderId: 1.5 },
      { venueOrderId: 0 },
    ];

    for (const patch of badPatches) {
      await expect(
        recordLiveOrderResult({
          venue: 'demo',
          clientId: row.clientId,
          owner: 'follower-1',
          now: 2_000,
          patch,
        })
      ).rejects.toThrow(RangeError);
    }

    const current = await getLiveOrder('demo', row.clientId);
    expect(current?.status).toBe('pending');
    expect(current?.attempts).toBe(1);
    expect(current?.sentAt).toBe(1_000);
    expect(current?.executedQty).toBeNull();
  });

  it('12. listOpenLiveOrders and listLiveOrdersOfTrade: the right rows, oldest first, this venue only', async () => {
    const tradeA = crypto.randomUUID();
    const tradeB = crypto.randomUUID();

    const o1 = order({ tradeId: tradeA, createdAt: 100 });
    const o2 = order({ tradeId: tradeA, createdAt: 300 });
    const o3 = order({ tradeId: tradeA, createdAt: 200 });
    const o4 = order({ tradeId: tradeB, createdAt: 150 });
    const oLive = order({ venue: 'live', tradeId: tradeA, createdAt: 50 });

    await insertLiveOrder(o1);
    await insertLiveOrder(o2);
    await insertLiveOrder(o3);
    await insertLiveOrder(o4);
    await insertLiveOrder(oLive);

    await claimLiveSend({ venue: 'demo', clientId: o2.clientId, owner: 'follower-1', now: 300, claimStaleMs: 5_000 });
    await recordLiveOrderResult({ venue: 'demo', clientId: o2.clientId, owner: 'follower-1', now: 300, patch: { status: 'working' } });

    await claimLiveSend({ venue: 'demo', clientId: o3.clientId, owner: 'follower-1', now: 200, claimStaleMs: 5_000 });
    await recordLiveOrderResult({
      venue: 'demo',
      clientId: o3.clientId,
      owner: 'follower-1',
      now: 200,
      patch: { status: 'filled', executedQty: 0.5, avgPrice: 50_000 },
    });

    const demoOpen = await listOpenLiveOrders('demo');
    expect(demoOpen.map((r) => r.clientId)).toEqual([o1.clientId, o4.clientId, o2.clientId]);

    const tradeAOrders = await listLiveOrdersOfTrade('demo', tradeA);
    expect(tradeAOrders.map((r) => r.clientId)).toEqual([o1.clientId, o3.clientId, o2.clientId]);

    const liveOpen = await listOpenLiveOrders('live');
    expect(liveOpen.map((r) => r.clientId)).toEqual([oLive.clientId]);
  });

  it('13. countLiveEntriesSent counts entry rows by sentAt in the half-open range, and nothing else', async () => {
    const e1 = order({ kind: 'entry' });
    const e2 = order({ kind: 'entry' });
    const e3 = order({ kind: 'entry' });
    const exit1 = order({ kind: 'exit', reduceOnly: true });
    const eUnsent = order({ kind: 'entry' });
    const eLive = order({ venue: 'live', kind: 'entry' });

    await insertLiveOrder(e1);
    await insertLiveOrder(e2);
    await insertLiveOrder(e3);
    await insertLiveOrder(exit1);
    await insertLiveOrder(eUnsent);
    await insertLiveOrder(eLive);

    await claimLiveSend({ venue: 'demo', clientId: e1.clientId, owner: 'follower-1', now: 100, claimStaleMs: 5_000 });
    await claimLiveSend({ venue: 'demo', clientId: e2.clientId, owner: 'follower-1', now: 200, claimStaleMs: 5_000 });
    await claimLiveSend({ venue: 'demo', clientId: e3.clientId, owner: 'follower-1', now: 300, claimStaleMs: 5_000 });
    await claimLiveSend({ venue: 'demo', clientId: exit1.clientId, owner: 'follower-1', now: 200, claimStaleMs: 5_000 });
    await claimLiveSend({ venue: 'live', clientId: eLive.clientId, owner: 'follower-1', now: 200, claimStaleMs: 5_000 });

    const count1 = await countLiveEntriesSent({ venue: 'demo', fromMs: 100, toMs: 300 });
    expect(count1).toBe(2);

    const count2 = await countLiveEntriesSent({ venue: 'demo', fromMs: 100, toMs: 301 });
    expect(count2).toBe(3);

    const count3 = await countLiveEntriesSent({ venue: 'demo', fromMs: 0, toMs: 100 });
    expect(count3).toBe(0);
  });

  it('14. mutants: each of the three conditions of the claim blocks a send on its own, and a row is read by venue and client id', async () => {
    // The claim needs a pending status AND a null sentAt AND attempts 0. Each row below breaks ONE of
    // the three (set directly in the database, as a fault would leave it), and none may be claimed.
    const cases: Array<[string, Record<string, unknown>]> = [
      ['status', { status: 'unknown' }],
      ['status', { status: 'working' }],
      ['status', { status: 'rejected' }],
      ['sentAt', { sentAt: 500 }],
      ['attempts', { attempts: 1 }],
    ];
    for (const [what, patch] of cases) {
      const row = order();
      expect(await insertLiveOrder(row)).toBe(true);
      await TraderLiveOrder.updateOne({ venue: row.venue, clientId: row.clientId }, { $set: patch });
      const claimed = await claimLiveSend({ venue: row.venue, clientId: row.clientId, owner: 'follower-1', now: 1_000, claimStaleMs: 5_000 });
      expect(claimed, `a row with a changed ${what} was claimed`).toBeNull();
      const after = await getLiveOrder(row.venue, row.clientId);
      expect(after?.claimedBy).toBeNull();
    }

    // The same client id on both venues: each read gives its own venue's row.
    const shared = `le-${crypto.randomUUID().replace(/-/g, '')}`;
    expect(await insertLiveOrder(order({ venue: 'demo', clientId: shared, qty: 1 }))).toBe(true);
    expect(await insertLiveOrder(order({ venue: 'live', clientId: shared, qty: 2 }))).toBe(true);
    expect((await getLiveOrder('demo', shared))?.qty).toBe(1);
    expect((await getLiveOrder('live', shared))?.qty).toBe(2);
    const onlyDemo = order({ venue: 'demo' });
    expect(await insertLiveOrder(onlyDemo)).toBe(true);
    expect(await getLiveOrder('live', onlyDemo.clientId)).toBeNull();
  });

  // ---- Review of 2026-11-21 (Opus). ----

  it('15. review: the index check, and what happens without the index (two rows, two claims of one client id)', async () => {
    await expect(assertLiveOrderIndexes()).resolves.toBeUndefined();
    await TraderLiveOrder.collection.dropIndex('venue_1_clientId_1');
    await expect(assertLiveOrderIndexes()).rejects.toThrow(/has no unique index/);
    // Without it the outbox no longer prevents a double send: this is what the check is for.
    const row = order();
    expect(await insertLiveOrder(row)).toBe(true);
    expect(await insertLiveOrder({ ...row })).toBe(true);
    const first = await claimLiveSend({ venue: row.venue, clientId: row.clientId, owner: 'follower-1', now: 1_000, claimStaleMs: 5_000 });
    const second = await claimLiveSend({ venue: row.venue, clientId: row.clientId, owner: 'follower-1', now: 1_000, claimStaleMs: 5_000 });
    expect(first).not.toBeNull();
    expect(second).not.toBeNull();
    await TraderLiveOrder.deleteMany({});
    await ensureLiveOrderIndexes();
    await expect(assertLiveOrderIndexes()).resolves.toBeUndefined();
  });

  it('16. review: a row that was never sent can be given up, and can be given no other outcome', async () => {
    const row = order();
    expect(await insertLiveOrder(row)).toBe(true);
    const base = { venue: row.venue, clientId: row.clientId, owner: 'follower-1' };
    expect(await takeLiveOrder({ ...base, now: 1_000, claimStaleMs: 5_000 })).not.toBeNull();
    for (const patch of [
      { status: 'filled', executedQty: 1, avgPrice: 100 },
      { status: 'partial', executedQty: 1, avgPrice: 100 },
      { status: 'working', venueOrderId: 5 },
      { status: 'unknown' },
      { status: 'cancelled' },
      { venueOrderId: 5 },
    ] as LiveOrderResultPatch[]) {
      expect(await recordLiveOrderResult({ ...base, now: 1_100, patch })).toBe(false);
    }
    const untouched = await getLiveOrder(row.venue, row.clientId);
    expect(untouched).toMatchObject({ status: 'pending', sentAt: null, attempts: 0, venueOrderId: null });
    // Given up: the one outcome an unsent row can have.
    expect(await recordLiveOrderResult({ ...base, now: 1_200, patch: { status: 'rejected', reason: 'abandoned' } })).toBe(true);
    expect(await getLiveOrder(row.venue, row.clientId)).toMatchObject({ status: 'rejected', reason: 'abandoned', sentAt: null });
  });

  it('17. review: every write of the owner renews its claim, so a stop that rests for hours stays its own', async () => {
    const tradeId = crypto.randomUUID();
    const stop = order({ kind: 'stop', side: 'sell', reduceOnly: true, triggerPrice: 98, tradeId, clientId: `ls0-${tradeId.replace(/-/g, '')}` });
    expect(await insertLiveOrder(stop)).toBe(true);
    const base = { venue: stop.venue, clientId: stop.clientId };
    expect(await claimLiveSend({ ...base, owner: 'follower-a', now: 1_000, claimStaleMs: 5_000 })).not.toBeNull();
    expect(await recordLiveOrderResult({ ...base, owner: 'follower-a', now: 5_500, patch: { status: 'working', venueOrderId: 1000000296245676 } })).toBe(true);
    expect((await getLiveOrder(stop.venue, stop.clientId))?.claimedAt).toBe(5_500);
    // At 7_000 the first claim (1_000) would be stale. The renewed one (5_500) is not: B cannot take the row.
    expect(await takeLiveOrder({ ...base, owner: 'follower-b', now: 7_000, claimStaleMs: 5_000 })).toBeNull();
    expect(await recordLiveOrderResult({ ...base, owner: 'follower-a', now: 7_100, patch: { status: 'filled', executedQty: 2.8, avgPrice: 97.9, triggeredOrderId: 3547379184 } })).toBe(true);
  });

  // ---- After the Opus review of the follower, 2026-11-21. ----

  it('18. a send that never left the process is given back by its owner: the row is unsent again and can be claimed once more', async () => {
    const row = order();
    expect(await insertLiveOrder(row)).toBe(true);
    const base = { venue: row.venue, clientId: row.clientId };
    expect(await claimLiveSend({ ...base, owner: 'follower-1', now: 1_000, claimStaleMs: 5_000 })).not.toBeNull();

    // Not by another instance.
    expect(await releaseLiveSend({ ...base, owner: 'follower-2', now: 1_100, venueCode: null })).toBe(false);
    expect(await getLiveOrder(row.venue, row.clientId)).toMatchObject({ sentAt: 1_000, attempts: 1 });

    expect(await releaseLiveSend({ ...base, owner: 'follower-1', now: 1_200, venueCode: -1021 })).toBe(true);
    expect(await getLiveOrder(row.venue, row.clientId)).toMatchObject({
      status: 'pending',
      sentAt: null,
      attempts: 0,
      reason: 'not_sent',
      venueCode: -1021,
      claimedBy: 'follower-1',
      claimedAt: 1_200,
    });
    // Twice is once.
    expect(await releaseLiveSend({ ...base, owner: 'follower-1', now: 1_300, venueCode: null })).toBe(false);

    const again = await claimLiveSend({ ...base, owner: 'follower-1', now: 2_000, claimStaleMs: 5_000 });
    expect(again).toMatchObject({ sentAt: 2_000, attempts: 1 });
  });

  it('19. a row that may be on the venue is never given back', async () => {
    // A row with a venue order id.
    const known = order();
    expect(await insertLiveOrder(known)).toBe(true);
    const a = { venue: known.venue, clientId: known.clientId, owner: 'follower-1' };
    await claimLiveSend({ ...a, now: 1_000, claimStaleMs: 5_000 });
    await TraderLiveOrder.updateOne({ clientId: known.clientId }, { $set: { venueOrderId: 3547374562 } });
    expect(await releaseLiveSend({ ...a, now: 1_100, venueCode: null })).toBe(false);

    // A row whose outcome is unknown, and a final one.
    for (const patch of [{ status: 'unknown' }, { status: 'rejected', reason: 'venue_refused' }] as LiveOrderResultPatch[]) {
      const row = order();
      expect(await insertLiveOrder(row)).toBe(true);
      const b = { venue: row.venue, clientId: row.clientId, owner: 'follower-1' };
      await claimLiveSend({ ...b, now: 1_000, claimStaleMs: 5_000 });
      expect(await recordLiveOrderResult({ ...b, now: 1_050, patch })).toBe(true);
      expect(await releaseLiveSend({ ...b, now: 1_100, venueCode: null })).toBe(false);
      expect((await getLiveOrder(row.venue, row.clientId))?.sentAt).toBe(1_000);
    }
    // A row that was never claimed.
    const fresh = order();
    expect(await insertLiveOrder(fresh)).toBe(true);
    expect(await releaseLiveSend({ venue: fresh.venue, clientId: fresh.clientId, owner: 'follower-1', now: 1_100, venueCode: null })).toBe(false);
  });
});
