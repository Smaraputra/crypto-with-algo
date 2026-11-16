// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { TraderDemoOrder } from '@/lib/models/trader-demo-order';
import { TraderDemoStateModel } from '@/lib/models/trader-demo-state';
import {
  ensureDemoIndexes,
  insertDemoOrder,
  getDemoOrder,
  getDemoOrdersByPaperIds,
  findDemoEntry,
  listOpenDemoOrders,
  listDemoOrders,
  claimDemoSend,
  recordDemoResult,
  setDemoCommission,
  listDemoOrdersMissingCommission,
  sumDemoPositions,
  countDemoSends,
  getDemoState,
  demoHeartbeat,
  haltDemo,
  unhaltDemo,
  recordDemoReconcile,
} from './store';
import {
  DEFAULT_DEMO_STATE,
  DEMO_BOOK,
  type DemoOrderStatus,
  type TraderDemoOrderRecord,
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
  await ensureDemoIndexes();
});

function row(overrides: Partial<TraderDemoOrderRecord> = {}): TraderDemoOrderRecord {
  const paperOrderId = overrides.paperOrderId ?? `po-${Math.random().toString(36).slice(2, 10)}`;
  return {
    paperOrderId,
    paperPositionId: overrides.paperPositionId ?? `pos-${Math.random().toString(36).slice(2, 10)}`,
    book: overrides.book ?? DEMO_BOOK,
    engineVersion: overrides.engineVersion ?? 1,
    symbol: overrides.symbol ?? 'BTCUSDT',
    side: overrides.side ?? 'buy',
    role: overrides.role ?? 'entry',
    clientOrderId: overrides.clientOrderId ?? `co-${paperOrderId}`,
    paperQty: overrides.paperQty ?? 0.1,
    paperPrice: overrides.paperPrice ?? 50000,
    paperT: overrides.paperT ?? 1_000_000,
    qty: overrides.qty ?? null,
    reduceOnly: overrides.reduceOnly ?? false,
    status: overrides.status ?? 'pending',
    reason: overrides.reason ?? null,
    venueCode: overrides.venueCode ?? null,
    venueOrderId: overrides.venueOrderId ?? null,
    venueStatus: overrides.venueStatus ?? null,
    executedQty: overrides.executedQty ?? null,
    avgPrice: overrides.avgPrice ?? null,
    commission: overrides.commission ?? null,
    venueBid: overrides.venueBid ?? null,
    venueAsk: overrides.venueAsk ?? null,
    attempts: overrides.attempts ?? 0,
    claimedBy: overrides.claimedBy ?? null,
    claimedAt: overrides.claimedAt ?? null,
    sentAt: overrides.sentAt ?? null,
    venueT: overrides.venueT ?? null,
    late: overrides.late ?? false,
    createdAt: overrides.createdAt ?? 1_000_000,
    updatedAt: overrides.updatedAt ?? 1_000_000,
  };
}

describe('trader demo store db integration', () => {
  it('1. insertDemoOrder stores a row and getDemoOrder returns it deeply equal', async () => {
    const r = row({ paperOrderId: 'po-1', clientOrderId: 'co-1' });
    const inserted = await insertDemoOrder(r);
    expect(inserted).toBe(true);

    const fetched = await getDemoOrder('po-1');
    expect(fetched).toEqual(r);
    expect((fetched as unknown as Record<string, unknown>)._id).toBeUndefined();
    expect((fetched as unknown as Record<string, unknown>).__v).toBeUndefined();

    // Second insert with same paperOrderId returns false and stores nothing
    const dupOrder = await insertDemoOrder(row({ paperOrderId: 'po-1', clientOrderId: 'co-2' }));
    expect(dupOrder).toBe(false);

    // Row with another paperOrderId but same clientOrderId returns false too
    const dupClient = await insertDemoOrder(row({ paperOrderId: 'po-2', clientOrderId: 'co-1' }));
    expect(dupClient).toBe(false);

    expect(await TraderDemoOrder.countDocuments()).toBe(1);
  });

  it('2. The model refuses paperQty 0, paperPrice NaN, attempts -1 and 1.5, a status outside the list', async () => {
    await expect(insertDemoOrder(row({ paperQty: 0 }))).rejects.toThrow();
    await expect(insertDemoOrder(row({ paperPrice: Number.NaN }))).rejects.toThrow();
    await expect(insertDemoOrder(row({ attempts: -1 }))).rejects.toThrow();
    await expect(insertDemoOrder(row({ attempts: 1.5 }))).rejects.toThrow();
    await expect(insertDemoOrder(row({ status: 'invalid_status' as DemoOrderStatus }))).rejects.toThrow();

    expect(await TraderDemoOrder.countDocuments()).toBe(0);

    await expect(new TraderDemoOrder(row({ paperQty: 0 })).validate()).rejects.toThrow();
    await expect(new TraderDemoOrder(row({ paperPrice: Number.NaN })).validate()).rejects.toThrow();
    await expect(new TraderDemoOrder(row({ attempts: -1 })).validate()).rejects.toThrow();
    await expect(new TraderDemoOrder(row({ attempts: 1.5 })).validate()).rejects.toThrow();
    await expect(new TraderDemoOrder(row({ status: 'outside' as DemoOrderStatus })).validate()).rejects.toThrow();
  });

  it('3. claimDemoSend on a fresh pending row with expectedAttempts: 0', async () => {
    const r = row({ paperOrderId: 'po-3', status: 'pending', attempts: 0 });
    await insertDemoOrder(r);

    const now = 2_000_000;
    const claimed = await claimDemoSend({
      paperOrderId: 'po-3',
      owner: 'owner-alpha-1234',
      now,
      claimStaleMs: 60_000,
      expectedAttempts: 0,
    });

    expect(claimed).not.toBeNull();
    expect(claimed!.attempts).toBe(1);
    expect(claimed!.claimedBy).toBe('owner-alpha-1234');
    expect(claimed!.claimedAt).toBe(now);
    expect(claimed!.sentAt).toBe(now);
    expect(claimed!.updatedAt).toBe(now);

    // The same call again (still expectedAttempts: 0) returns null and the stored row is unchanged
    const second = await claimDemoSend({
      paperOrderId: 'po-3',
      owner: 'owner-alpha-1234',
      now: now + 1000,
      claimStaleMs: 60_000,
      expectedAttempts: 0,
    });
    expect(second).toBeNull();

    const stored = await getDemoOrder('po-3');
    expect(stored!.attempts).toBe(1);
    expect(stored!.claimedAt).toBe(now);
    expect(stored!.sentAt).toBe(now);
  });

  it('4. Twenty claimDemoSend calls for the same row at once, ten owners, expectedAttempts: 0', async () => {
    for (let race = 0; race < 20; race++) {
      const paperOrderId = `po-race-${race}`;
      await insertDemoOrder(row({ paperOrderId, status: 'pending', attempts: 0 }));

      const calls = Array.from({ length: 20 }, (_, i) => {
        const ownerIndex = i % 10;
        const owner = `owner-${String(ownerIndex).padStart(2, '0')}-race1234`;
        return claimDemoSend({
          paperOrderId,
          owner,
          now: 3_000_000 + race,
          claimStaleMs: 60_000,
          expectedAttempts: 0,
        });
      });

      const results = await Promise.all(calls);
      const winners = results.filter((res) => res !== null);
      expect(winners).toHaveLength(1);

      const stored = await getDemoOrder(paperOrderId);
      expect(stored!.attempts).toBe(1);
    }
  });

  it('5. Another owner cannot claim while the claim is fresh, same owner can renew, another owner can take once stale', async () => {
    const paperOrderId = 'po-5';
    await insertDemoOrder(row({ paperOrderId, status: 'pending', attempts: 0 }));

    const t0 = 1_000_000;
    const aClaim = await claimDemoSend({
      paperOrderId,
      owner: 'owner-aaaa-1111',
      now: t0,
      claimStaleMs: 60_000,
      expectedAttempts: 0,
    });
    expect(aClaim).not.toBeNull();
    expect(aClaim!.attempts).toBe(1);

    // Another owner cannot claim while the claim is fresh (expectedAttempts: 1, claimStaleMs: 60_000, 10s later: null)
    const t1 = t0 + 10_000;
    const bFresh = await claimDemoSend({
      paperOrderId,
      owner: 'owner-bbbb-2222',
      now: t1,
      claimStaleMs: 60_000,
      expectedAttempts: 1,
    });
    expect(bFresh).toBeNull();

    // The same owner can renew (attempts 2)
    const aRenew = await claimDemoSend({
      paperOrderId,
      owner: 'owner-aaaa-1111',
      now: t1,
      claimStaleMs: 60_000,
      expectedAttempts: 1,
    });
    expect(aRenew).not.toBeNull();
    expect(aRenew!.attempts).toBe(2);
    expect(aRenew!.claimedBy).toBe('owner-aaaa-1111');

    // Another owner can take it once the claim is stale (61s later: the row, claimedBy the new owner)
    const t2 = t1 + 61_000;
    const bStale = await claimDemoSend({
      paperOrderId,
      owner: 'owner-bbbb-2222',
      now: t2,
      claimStaleMs: 60_000,
      expectedAttempts: 2,
    });
    expect(bStale).not.toBeNull();
    expect(bStale!.attempts).toBe(3);
    expect(bStale!.claimedBy).toBe('owner-bbbb-2222');
  });

  it('6. claimDemoSend returns null for a row that is filled, partial, rejected or skipped, and for missing row', async () => {
    const statuses: DemoOrderStatus[] = ['filled', 'partial', 'rejected', 'skipped'];
    for (const status of statuses) {
      const paperOrderId = `po-terminal-${status}`;
      await insertDemoOrder(row({ paperOrderId, status, attempts: 0 }));

      const res = await claimDemoSend({
        paperOrderId,
        owner: 'owner-aaaa-1111',
        now: 1_000_000,
        claimStaleMs: 60_000,
        expectedAttempts: 0,
      });
      expect(res).toBeNull();
    }

    const nonExistent = await claimDemoSend({
      paperOrderId: 'po-missing-404',
      owner: 'owner-aaaa-1111',
      now: 1_000_000,
      claimStaleMs: 60_000,
      expectedAttempts: 0,
    });
    expect(nonExistent).toBeNull();
  });

  it('7. recordDemoResult by claiming owner, another owner, already filled row, and patch validation', async () => {
    const paperOrderId = 'po-7';
    await insertDemoOrder(row({ paperOrderId, status: 'pending', attempts: 0 }));

    await claimDemoSend({
      paperOrderId,
      owner: 'owner-alpha-1234',
      now: 1_000_000,
      claimStaleMs: 60_000,
      expectedAttempts: 0,
    });

    // By another owner it answers false and changes nothing
    const wrongOwner = await recordDemoResult({
      paperOrderId,
      owner: 'owner-beta-5678',
      now: 2_000_000,
      patch: { status: 'filled', executedQty: 0.1, avgPrice: 50100 },
    });
    expect(wrongOwner).toBe(false);

    let current = await getDemoOrder(paperOrderId);
    expect(current!.status).toBe('pending');

    // Claiming owner sets status filled
    const ok = await recordDemoResult({
      paperOrderId,
      owner: 'owner-alpha-1234',
      now: 3_000_000,
      patch: {
        status: 'filled',
        executedQty: 0.1,
        avgPrice: 50100,
        venueOrderId: 99999,
        venueStatus: 'FILLED',
        venueT: 2_999_000,
      },
    });
    expect(ok).toBe(true);

    current = await getDemoOrder(paperOrderId);
    expect(current!.status).toBe('filled');
    expect(current!.executedQty).toBe(0.1);
    expect(current!.avgPrice).toBe(50100);
    expect(current!.venueOrderId).toBe(99999);
    expect(current!.venueStatus).toBe('FILLED');
    expect(current!.venueT).toBe(2_999_000);
    expect(current!.updatedAt).toBe(3_000_000);

    // On a row that is already filled it answers false
    const alreadyFilled = await recordDemoResult({
      paperOrderId,
      owner: 'owner-alpha-1234',
      now: 4_000_000,
      patch: { status: 'filled', executedQty: 0.2, avgPrice: 1 },
    });
    expect(alreadyFilled).toBe(false);
    expect((await getDemoOrder(paperOrderId))!.executedQty).toBe(0.1);

    // A patch with key attempts, claimedBy, paperPrice or commission is RangeError and changes nothing
    await expect(
      recordDemoResult({
        paperOrderId,
        owner: 'owner-alpha-1234',
        now: 5_000_000,
        patch: { attempts: 10 } as unknown as { status?: DemoOrderStatus },
      })
    ).rejects.toThrow(RangeError);

    await expect(
      recordDemoResult({
        paperOrderId,
        owner: 'owner-alpha-1234',
        now: 5_000_000,
        patch: { claimedBy: 'other-owner' } as unknown as { status?: DemoOrderStatus },
      })
    ).rejects.toThrow(RangeError);

    await expect(
      recordDemoResult({
        paperOrderId,
        owner: 'owner-alpha-1234',
        now: 5_000_000,
        patch: { paperPrice: 123 } as unknown as { status?: DemoOrderStatus },
      })
    ).rejects.toThrow(RangeError);

    await expect(
      recordDemoResult({
        paperOrderId,
        owner: 'owner-alpha-1234',
        now: 5_000_000,
        patch: { commission: 0.5 } as unknown as { status?: DemoOrderStatus },
      })
    ).rejects.toThrow(RangeError);

    // An empty patch is a RangeError
    await expect(
      recordDemoResult({
        paperOrderId,
        owner: 'owner-alpha-1234',
        now: 5_000_000,
        patch: {},
      })
    ).rejects.toThrow(RangeError);
  });

  it('8. setDemoCommission works once on filled row, rejects duplicate, pending, and invalid values', async () => {
    const paperOrderId = 'po-8';
    await insertDemoOrder(row({ paperOrderId, status: 'filled', commission: null }));

    // Works once on a filled row (true, value stored)
    const ok = await setDemoCommission({ paperOrderId, commission: 0.05, now: 5_000_000 });
    expect(ok).toBe(true);

    let stored = await getDemoOrder(paperOrderId);
    expect(stored!.commission).toBe(0.05);

    // Answers false the second time
    const second = await setDemoCommission({ paperOrderId, commission: 0.1, now: 6_000_000 });
    expect(second).toBe(false);

    stored = await getDemoOrder(paperOrderId);
    expect(stored!.commission).toBe(0.05);

    // False on a pending row
    const pendingId = 'po-8-pending';
    await insertDemoOrder(row({ paperOrderId: pendingId, status: 'pending', commission: null }));
    const onPending = await setDemoCommission({ paperOrderId: pendingId, commission: 0.05, now: 5_000_000 });
    expect(onPending).toBe(false);

    // Rejects -1 and NaN with a RangeError
    await expect(setDemoCommission({ paperOrderId, commission: -1, now: 7_000_000 })).rejects.toThrow(RangeError);
    await expect(setDemoCommission({ paperOrderId, commission: Number.NaN, now: 7_000_000 })).rejects.toThrow(RangeError);
  });

  it('9. listOpenDemoOrders returns pending and unknown oldest first, listDemoOrdersMissingCommission filters properly', async () => {
    const r1 = row({ paperOrderId: 'po-9-1', status: 'pending', createdAt: 100 });
    const r2 = row({ paperOrderId: 'po-9-2', status: 'filled', commission: null, createdAt: 150 });
    const r3 = row({ paperOrderId: 'po-9-3', status: 'unknown', createdAt: 200 });
    const r4 = row({ paperOrderId: 'po-9-4', status: 'rejected', createdAt: 250 });
    const r5 = row({ paperOrderId: 'po-9-5', status: 'partial', commission: null, createdAt: 300 });
    const r6 = row({ paperOrderId: 'po-9-6', status: 'skipped', createdAt: 350 });
    const r7 = row({ paperOrderId: 'po-9-7', status: 'filled', commission: 0.01, createdAt: 220 });
    const r8 = row({ paperOrderId: 'po-9-8', status: 'filled', commission: null, createdAt: 50 });

    for (const r of [r1, r2, r3, r4, r5, r6, r7, r8]) {
      await insertDemoOrder(r);
    }

    const open = await listOpenDemoOrders();
    expect(open.map((r) => r.paperOrderId)).toEqual(['po-9-1', 'po-9-3']);

    const missing = await listDemoOrdersMissingCommission({ fromMs: 100 });
    expect(missing.map((r) => r.paperOrderId)).toEqual(['po-9-2', 'po-9-5']);

    // Also check listDemoOrders filtering
    const filtered = await listDemoOrders({ status: 'filled', fromMs: 100, toMs: 250 });
    expect(filtered.map((r) => r.paperOrderId)).toEqual(['po-9-7', 'po-9-2']);
  });

  it('10. sumDemoPositions aggregates positions correctly and handles float residue', async () => {
    await insertDemoOrder(row({ symbol: 'XRPUSDT', side: 'buy', executedQty: 12.5, status: 'filled' }));
    await insertDemoOrder(row({ symbol: 'XRPUSDT', side: 'sell', executedQty: 12.5, status: 'filled' }));
    await insertDemoOrder(row({ symbol: 'SOLUSDT', side: 'buy', executedQty: 0.03, status: 'partial' }));
    await insertDemoOrder(row({ symbol: 'ETHUSDT', side: 'sell', executedQty: 0.001, status: 'filled' }));
    await insertDemoOrder(row({ symbol: 'BTCUSDT', side: 'buy', executedQty: null, status: 'rejected' }));
    await insertDemoOrder(row({ symbol: 'ADAUSDT', side: 'buy', executedQty: null, status: 'skipped' }));

    const res1 = await sumDemoPositions();
    expect(res1).toEqual([
      { symbol: 'ETHUSDT', qty: -0.001 },
      { symbol: 'SOLUSDT', qty: 0.03 },
    ]);

    // Ten buys of 0.1 and ten sells of 0.1 in one symbol leave that symbol out (no float residue)
    for (let i = 0; i < 10; i++) {
      await insertDemoOrder(row({ symbol: 'DOGEUSDT', side: 'buy', executedQty: 0.1, status: 'filled' }));
      await insertDemoOrder(row({ symbol: 'DOGEUSDT', side: 'sell', executedQty: 0.1, status: 'filled' }));
    }

    const res2 = await sumDemoPositions();
    expect(res2).toEqual([
      { symbol: 'ETHUSDT', qty: -0.001 },
      { symbol: 'SOLUSDT', qty: 0.03 },
    ]);
  });

  it('11. countDemoSends adds the attempts of rows whose sentAt lies in [fromMs, toMs): a retry counts', async () => {
    expect(await countDemoSends({ fromMs: 100, toMs: 200 })).toBe(0);
    await insertDemoOrder(row({ sentAt: 100, attempts: 1 }));
    await insertDemoOrder(row({ sentAt: 150, attempts: 3 }));
    await insertDemoOrder(row({ sentAt: 200, attempts: 5 }));
    await insertDemoOrder(row({ sentAt: 50, attempts: 7 }));
    await insertDemoOrder(row({ sentAt: null, attempts: 0 }));

    expect(await countDemoSends({ fromMs: 100, toMs: 200 })).toBe(4);
    expect(await countDemoSends({ fromMs: 0, toMs: 1_000 })).toBe(16);
    expect(await countDemoSends({ fromMs: 300, toMs: 400 })).toBe(0);
    await expect(countDemoSends({ fromMs: 200, toMs: 100 })).rejects.toThrow(RangeError);
  });

  it('11b. every claim of one row counts as a send, and the claim moves sentAt', async () => {
    const paperOrderId = 'po-11b';
    await insertDemoOrder(row({ paperOrderId }));
    const claim = (now: number, expectedAttempts: number) =>
      claimDemoSend({ paperOrderId, owner: 'owner-alpha-1234', now, claimStaleMs: 60_000, expectedAttempts });
    expect((await claim(1_000, 0))!.sentAt).toBe(1_000);
    expect(await countDemoSends({ fromMs: 0, toMs: 10_000 })).toBe(1);
    expect((await claim(2_000, 1))!.sentAt).toBe(2_000);
    expect((await claim(3_000, 2))!.sentAt).toBe(3_000);
    expect(await countDemoSends({ fromMs: 0, toMs: 10_000 })).toBe(3);
  });

  it('12. getDemoState with no row returns DEFAULT_DEMO_STATE without writing', async () => {
    const state = await getDemoState();
    expect(state).toEqual(DEFAULT_DEMO_STATE);
    expect(await TraderDemoStateModel.countDocuments()).toBe(0);
  });

  it('13. demoHeartbeat inserts unhalted row and updates only heartbeat fields on halted row', async () => {
    await demoHeartbeat({ instanceId: 'inst-aaaa-1111', now: 1000, enabled: true });
    let s = await getDemoState();
    expect(s.halted).toBe(false);
    expect(s.instanceId).toBe('inst-aaaa-1111');
    expect(s.heartbeatAt).toBe(1000);
    expect(s.enabled).toBe(true);

    await haltDemo({ reason: 'test_halt', now: 2000 });
    s = await getDemoState();
    expect(s.halted).toBe(true);
    expect(s.haltReason).toBe('test_halt');

    await demoHeartbeat({ instanceId: 'inst-bbbb-2222', now: 3000, enabled: false });
    s = await getDemoState();
    expect(s.halted).toBe(true);
    expect(s.haltReason).toBe('test_halt');
    expect(s.haltedAt).toBe(2000);
    expect(s.instanceId).toBe('inst-bbbb-2222');
    expect(s.heartbeatAt).toBe(3000);
    expect(s.enabled).toBe(false);
  });

  it('14. haltDemo halts, preserves first reason on second call, handles race on empty collection', async () => {
    const h1 = await haltDemo({ reason: 'first_reason', now: 1000 });
    expect(h1).toBe(true);

    const h2 = await haltDemo({ reason: 'second_reason', now: 2000 });
    expect(h2).toBe(false);

    const s = await getDemoState();
    expect(s.halted).toBe(true);
    expect(s.haltReason).toBe('first_reason');
    expect(s.haltedAt).toBe(1000);

    // Drop db and test race
    await mongoose.connection.db?.dropDatabase();
    await ensureDemoIndexes();

    const results = await Promise.all(
      Array.from({ length: 10 }, (_, i) => haltDemo({ reason: `reason-${i}`, now: 1000 + i }))
    );
    const trues = results.filter(Boolean);
    expect(trues).toHaveLength(1);
    expect(await TraderDemoStateModel.countDocuments()).toBe(1);
  });


  it('14b. haltDemo never adds a second state row when the unique index is missing (a CLI call before the follower ever ran)', async () => {
    await TraderDemoStateModel.collection.dropIndexes();
    expect(await haltDemo({ reason: 'operator', now: 1_000 })).toBe(true);
    expect(await haltDemo({ reason: 'second', now: 2_000 })).toBe(false);
    expect(await haltDemo({ reason: 'third', now: 3_000 })).toBe(false);
    expect(await TraderDemoStateModel.countDocuments()).toBe(1);
    const state = await getDemoState();
    expect(state.halted).toBe(true);
    expect(state.haltReason).toBe('operator');
    expect(state.haltedAt).toBe(1_000);
  });

  it('14c. haltDemo halts a row that exists and is not halted (a heartbeat came first), keeping its other fields', async () => {
    await demoHeartbeat({ instanceId: 'instance-0001', now: 500, enabled: true });
    expect(await haltDemo({ reason: 'position_mismatch', now: 1_000, mismatches: [{ symbol: 'XRPUSDT', expected: 1, actual: 0 }] })).toBe(true);
    const state = await getDemoState();
    expect(state.halted).toBe(true);
    expect(state.heartbeatAt).toBe(500);
    expect(state.enabled).toBe(true);
    expect(state.lastMismatches).toEqual([{ symbol: 'XRPUSDT', expected: 1, actual: 0 }]);
    expect(await TraderDemoStateModel.countDocuments()).toBe(1);
  });

  it('15. unhaltDemo clears halt, sets changedBy and changedAt, resets pending and unknown rows', async () => {
    await haltDemo({ reason: 'halt_reason', now: 1000 });

    const rPending = row({
      paperOrderId: 'po-15-p',
      status: 'pending',
      attempts: 2,
      claimedBy: 'owner-aaaa-1111',
      claimedAt: 1000,
      sentAt: 900,
    });
    const rUnknown = row({
      paperOrderId: 'po-15-u',
      status: 'unknown',
      attempts: 3,
      claimedBy: 'owner-aaaa-1111',
      claimedAt: 1000,
      sentAt: 900,
    });
    const rFilled = row({
      paperOrderId: 'po-15-f',
      status: 'filled',
      attempts: 1,
      claimedBy: 'owner-aaaa-1111',
      claimedAt: 1000,
    });

    await insertDemoOrder(rPending);
    await insertDemoOrder(rUnknown);
    await insertDemoOrder(rFilled);

    const newState = await unhaltDemo({ caller: 'operator-1', now: 5000 });
    expect(newState.halted).toBe(false);
    expect(newState.haltReason).toBeNull();
    expect(newState.haltedAt).toBeNull();
    expect(newState.changedBy).toBe('operator-1');
    expect(newState.changedAt).toBe(5000);

    // Attempts start again. The claim and sentAt stay: a claim may belong to a send in flight, and
    // sentAt is how the follower knows the row must be asked about before it is sent again.
    const checkP = await getDemoOrder('po-15-p');
    expect(checkP!.attempts).toBe(0);
    expect(checkP!.claimedBy).toBe('owner-aaaa-1111');
    expect(checkP!.claimedAt).toBe(1000);
    expect(checkP!.sentAt).toBe(900);

    const checkU = await getDemoOrder('po-15-u');
    expect(checkU!.attempts).toBe(0);
    expect(checkU!.claimedBy).toBe('owner-aaaa-1111');
    expect(checkU!.claimedAt).toBe(1000);
    expect(checkU!.sentAt).toBe(900);

    const checkF = await getDemoOrder('po-15-f');
    expect(checkF!.attempts).toBe(1);
    expect(checkF!.claimedBy).toBe('owner-aaaa-1111');
    expect(checkF!.claimedAt).toBe(1000);
  });

  it('16. recordDemoReconcile stores reconcile fields without altering halted flag', async () => {
    // Check on a missing row
    await recordDemoReconcile({ now: 1000, ok: true, mismatches: [] });
    let s = await getDemoState();
    expect(s.lastReconcileAt).toBe(1000);
    expect(s.lastReconcileOk).toBe(true);
    expect(s.lastMismatches).toEqual([]);
    expect(s.halted).toBe(false);

    // Halt it
    await haltDemo({ reason: 'reconcile_halt', now: 2000 });

    // Check on a halted row
    await recordDemoReconcile({
      now: 3000,
      ok: false,
      mismatches: [{ symbol: 'BTCUSDT', expected: 0.1, actual: 0.2 }],
    });

    s = await getDemoState();
    expect(s.lastReconcileAt).toBe(3000);
    expect(s.lastReconcileOk).toBe(false);
    expect(s.lastMismatches).toEqual([{ symbol: 'BTCUSDT', expected: 0.1, actual: 0.2 }]);
    expect(s.halted).toBe(true);
    expect(s.haltReason).toBe('reconcile_halt');
  });

  it('17. Argument checks: validates owner, now, claimStaleMs, expectedAttempts, id count, reason, and mismatches', async () => {
    // owner of 3 characters
    await expect(
      claimDemoSend({
        paperOrderId: 'po-1',
        owner: 'abc',
        now: 1000,
        claimStaleMs: 60_000,
        expectedAttempts: 0,
      })
    ).rejects.toThrow(RangeError);

    // now of NaN
    await expect(
      claimDemoSend({
        paperOrderId: 'po-1',
        owner: 'owner-aaaa-1111',
        now: Number.NaN,
        claimStaleMs: 60_000,
        expectedAttempts: 0,
      })
    ).rejects.toThrow(RangeError);

    // claimStaleMs of 0
    await expect(
      claimDemoSend({
        paperOrderId: 'po-1',
        owner: 'owner-aaaa-1111',
        now: 1000,
        claimStaleMs: 0,
        expectedAttempts: 0,
      })
    ).rejects.toThrow(RangeError);

    // expectedAttempts of 1.5
    await expect(
      claimDemoSend({
        paperOrderId: 'po-1',
        owner: 'owner-aaaa-1111',
        now: 1000,
        claimStaleMs: 60_000,
        expectedAttempts: 1.5,
      })
    ).rejects.toThrow(RangeError);

    // 1001 ids in getDemoOrdersByPaperIds
    const manyIds = Array.from({ length: 1001 }, (_, i) => `id-${i}`);
    await expect(getDemoOrdersByPaperIds(manyIds)).rejects.toThrow(RangeError);

    // getDemoOrdersByPaperIds([]) returns []
    expect(await getDemoOrdersByPaperIds([])).toEqual([]);

    // reason of 65 characters
    const longReason = 'a'.repeat(65);
    await expect(haltDemo({ reason: longReason, now: 1000 })).rejects.toThrow(RangeError);

    // mismatch with a NaN
    await expect(
      haltDemo({
        reason: 'halt_nan',
        now: 1000,
        mismatches: [{ symbol: 'BTCUSDT', expected: Number.NaN, actual: 0 }],
      })
    ).rejects.toThrow(RangeError);

    await expect(
      recordDemoReconcile({
        now: 1000,
        ok: false,
        mismatches: [{ symbol: 'BTCUSDT', expected: 0, actual: Number.NaN }],
      })
    ).rejects.toThrow(RangeError);

    // Check findDemoEntry
    expect(await findDemoEntry('pos-nonexistent')).toBeNull();

    // Verify database wrote nothing
    expect(await TraderDemoStateModel.countDocuments()).toBe(0);
    expect(await TraderDemoOrder.countDocuments()).toBe(0);
  });

  // Review 2026-11-16.

  it('18. sumDemoPositions keeps a residual of one BTC step (0.0001)', async () => {
    await insertDemoOrder(row({ symbol: 'BTCUSDT', side: 'buy', executedQty: 0.0021, status: 'filled' }));
    await insertDemoOrder(row({ symbol: 'BTCUSDT', side: 'sell', executedQty: 0.002, status: 'partial' }));
    expect(await sumDemoPositions()).toEqual([{ symbol: 'BTCUSDT', qty: 0.0001 }]);
  });

  it('19. recordDemoResult refuses a value out of its range, and a fill without a quantity and a price, before any write', async () => {
    const paperOrderId = 'po-19';
    await insertDemoOrder(row({ paperOrderId }));
    await claimDemoSend({ paperOrderId, owner: 'owner-alpha-1234', now: 1_000, claimStaleMs: 60_000, expectedAttempts: 0 });
    const before = await getDemoOrder(paperOrderId);
    const bad: Array<Record<string, unknown>> = [
      { executedQty: Number.POSITIVE_INFINITY },
      { executedQty: Number.NaN },
      { executedQty: -1 },
      { avgPrice: 0 },
      { avgPrice: -1 },
      { venueBid: 0 },
      { venueAsk: -0.5 },
      { venueT: 0 },
      { venueOrderId: 1.5 },
      { venueOrderId: 0 },
      { venueOrderId: -3 },
      { venueCode: 1.5 },
      { venueStatus: 'X'.repeat(33) },
      { status: 'filled' },
      { status: 'filled', executedQty: 0.1 },
      { status: 'filled', avgPrice: 50_000 },
      { status: 'filled', executedQty: 0.1, avgPrice: null },
      { status: 'filled', executedQty: 0, avgPrice: 50_000 },
      { status: 'partial', executedQty: 0, avgPrice: 50_000 },
      { status: 'partial', executedQty: 0.05 },
    ];
    for (const patch of bad) {
      await expect(
        recordDemoResult({ paperOrderId, owner: 'owner-alpha-1234', now: 2_000, patch: patch as never }),
        JSON.stringify(patch)
      ).rejects.toThrow(RangeError);
    }
    expect(await getDemoOrder(paperOrderId)).toEqual(before);

    // What stays allowed: an unknown outcome with the venue's id, a refusal with its code, a partial fill.
    expect(
      await recordDemoResult({
        paperOrderId,
        owner: 'owner-alpha-1234',
        now: 3_000,
        patch: { status: 'unknown', venueOrderId: 77, venueStatus: 'NEW', venueCode: -2019, executedQty: 0 },
      })
    ).toBe(true);
    expect(
      await recordDemoResult({
        paperOrderId,
        owner: 'owner-alpha-1234',
        now: 4_000,
        patch: { status: 'partial', executedQty: 0.05, avgPrice: 50_010 },
      })
    ).toBe(true);
  });

  it('20. haltDemo halts a row that appears between its first two steps (a heartbeat won the race)', async () => {
    const original = TraderDemoStateModel.updateOne.bind(TraderDemoStateModel) as (...args: unknown[]) => unknown;
    let calls = 0;
    const spy = vi.spyOn(TraderDemoStateModel, 'updateOne').mockImplementation(((...args: unknown[]) => {
      calls += 1;
      const call = calls;
      return (async () => {
        if (call === 2) {
          await TraderDemoStateModel.collection.insertOne({ key: 'demo', halted: false, heartbeatAt: 500 });
        }
        return original(...args);
      })();
    }) as never);
    try {
      expect(await haltDemo({ reason: 'operator', now: 1_000 })).toBe(true);
    } finally {
      spy.mockRestore();
    }
    expect(calls).toBe(3);
    const state = await getDemoState();
    expect(state.halted).toBe(true);
    expect(state.haltReason).toBe('operator');
    expect(state.heartbeatAt).toBe(500);
    expect(await TraderDemoStateModel.countDocuments()).toBe(1);
  });

  it('21. a state row without the halted field is halted by haltDemo', async () => {
    await TraderDemoStateModel.collection.insertOne({ key: 'demo', heartbeatAt: 500 });
    expect((await getDemoState()).halted).toBe(false);
    expect(await haltDemo({ reason: 'operator', now: 1_000 })).toBe(true);
    expect((await getDemoState()).halted).toBe(true);
    expect(await TraderDemoStateModel.countDocuments()).toBe(1);
  });

  it('22. with two state rows (the unique index was missing) the read fails closed, and unhaltDemo clears both', async () => {
    await TraderDemoStateModel.collection.dropIndexes();
    await TraderDemoStateModel.collection.insertOne({ key: 'demo', halted: false, heartbeatAt: 500 });
    await TraderDemoStateModel.collection.insertOne({
      key: 'demo',
      halted: true,
      haltReason: 'position_mismatch',
      haltedAt: 700,
    });
    const state = await getDemoState();
    expect(state.halted).toBe(true);
    expect(state.haltReason).toBe('position_mismatch');
    expect(state.haltedAt).toBe(700);
    expect(state.heartbeatAt).toBe(500);
    // The row that was not halted is halted by a new call, so every row agrees.
    expect(await haltDemo({ reason: 'later', now: 900 })).toBe(true);
    expect((await getDemoState()).haltReason).toBe('later');

    const after = await unhaltDemo({ caller: 'operator-1', now: 2_000 });
    expect(after.halted).toBe(false);
    const raw = await TraderDemoStateModel.collection.find({ key: 'demo' }).toArray();
    expect(raw).toHaveLength(2);
    expect(raw.every((r) => r.halted === false && r.changedBy === 'operator-1')).toBe(true);
  });

  it('23. unhaltDemo while nothing is halted writes nothing', async () => {
    await insertDemoOrder(row({ paperOrderId: 'po-23', status: 'unknown', attempts: 2, sentAt: 900 }));
    const state = await unhaltDemo({ caller: 'operator-1', now: 2_000 });
    expect(state.halted).toBe(false);
    expect(state.changedBy).toBeNull();
    expect(await TraderDemoStateModel.countDocuments()).toBe(0);
    expect((await getDemoOrder('po-23'))!.attempts).toBe(2);

    await demoHeartbeat({ instanceId: 'instance-0001', now: 500, enabled: true });
    await unhaltDemo({ caller: 'operator-1', now: 3_000 });
    expect((await getDemoState()).changedBy).toBeNull();
    expect((await getDemoOrder('po-23'))!.attempts).toBe(2);
  });

  it('24. an unhalt during a send in flight does not let a second owner send the same order', async () => {
    const paperOrderId = 'po-24';
    await insertDemoOrder(row({ paperOrderId }));
    // Owner A claims and is waiting for the venue.
    const a = await claimDemoSend({ paperOrderId, owner: 'owner-alpha-1234', now: 1_000, claimStaleMs: 60_000, expectedAttempts: 0 });
    expect(a!.attempts).toBe(1);
    await haltDemo({ reason: 'operator', now: 1_100 });
    await unhaltDemo({ caller: 'operator-1', now: 1_200 });
    const rowAfter = await getDemoOrder(paperOrderId);
    expect(rowAfter!.attempts).toBe(0);
    expect(rowAfter!.claimedBy).toBe('owner-alpha-1234');
    expect(rowAfter!.sentAt).toBe(1_000);
    // Owner B sees attempts 0 and tries to take it: refused, the claim is alive.
    expect(
      await claimDemoSend({ paperOrderId, owner: 'owner-beta-5678', now: 1_300, claimStaleMs: 60_000, expectedAttempts: 0 })
    ).toBeNull();
    // Owner A's result is still written.
    expect(
      await recordDemoResult({
        paperOrderId,
        owner: 'owner-alpha-1234',
        now: 1_400,
        patch: { status: 'filled', executedQty: 0.1, avgPrice: 50_000 },
      })
    ).toBe(true);
  });
});
