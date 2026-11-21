// @vitest-environment node
import { randomUUID } from 'node:crypto';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { TraderLiveTrade } from '@/lib/models/trader-live-trade';
import {
  ensureLiveTradeIndexes,
  insertLiveTrade,
  getLiveTrade,
  existingLiveTradeIds,
  listActiveLiveTrades,
  countActiveLiveTrades,
  listLiveTrades,
  listFinishedLiveTrades,
  listLiveTradesWithoutResult,
  listRecoveredTradeIds,
  transitionLiveTrade,
  writeLiveTradeResult,
} from './trade-store';
import {
  LIVE_ACTIVE_PHASES,
  type LivePhase,
  type LiveTradeRecord,
  type LiveTradeResult,
} from './types';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
  await ensureLiveTradeIndexes();
}, 60_000);

afterAll(async () => {
  await mongoose.disconnect();
  if (mongoServer) {
    await mongoServer.stop();
  }
});

beforeEach(async () => {
  await TraderLiveTrade.deleteMany({});
});

function trade(over: Partial<LiveTradeRecord> = {}): LiveTradeRecord {
  const tradeId = over.tradeId ?? randomUUID();
  const createdAt = over.createdAt ?? 1_000_000;
  const updatedAt = over.updatedAt ?? createdAt;
  const phase = over.phase ?? 'planned';
  const active = over.active !== undefined ? over.active : LIVE_ACTIVE_PHASES.includes(phase);
  const endReason = over.endReason !== undefined ? over.endReason : (phase === 'ended' ? 'stale' : null);

  return {
    venue: over.venue ?? 'demo',
    tradeId,
    book: over.book ?? 't80d',
    ruleId: over.ruleId ?? 'r-t80d-v1',
    engineVersion: over.engineVersion ?? 1,
    symbol: over.symbol ?? 'BNBUSDT',
    side: over.side ?? 'long',
    paper: over.paper ?? {
      entryPrice: 300,
      entryT: 1_000_000,
      qty: 1,
      stopPrice: 290,
      signalBarT: 990_000,
      reason: 'test signal',
    },
    active,
    phase,
    endReason,
    plan: over.plan !== undefined ? over.plan : {
      touch: 300,
      stopPrice: 290,
      stopDistance: 10,
      buffer: 1,
      required: 10,
      mmr: 0.05,
      bracketMaxLeverage: 20,
      bracketNotionalCap: 50_000,
      leverage: 10,
      availableBalance: 1000,
      marginInUse: 0,
      sizingBalance: 1000,
      baseMargin: 100,
      recoveryNotional: 0,
      margin: 100,
      capped: false,
      notional: 300,
      qty: 1,
    },
    recovery: over.recovery ?? null,
    leverageConfirmed: over.leverageConfirmed ?? null,
    leverageConfirmedAt: over.leverageConfirmedAt ?? null,
    entry: over.entry ?? null,
    stop: over.stop ?? null,
    venueLiqPrice: over.venueLiqPrice ?? null,
    closeCause: over.closeCause ?? null,
    closeStartedAt: over.closeStartedAt ?? null,
    flatAt: over.flatAt ?? null,
    closeSeq: over.closeSeq ?? null,
    result: over.result ?? null,
    createdAt,
    updatedAt,
  };
}

describe('live trade store db integration', () => {
  it('1. insert and read back: every field of a planned row survives, with no _id or __v', async () => {
    const planned = trade();
    const result = await insertLiveTrade(planned);
    expect(result).toBe('inserted');

    const fetched = await getLiveTrade(planned.venue, planned.tradeId);
    expect(fetched).toEqual(planned);
    expect((fetched as unknown as Record<string, unknown>)._id).toBeUndefined();
    expect((fetched as unknown as Record<string, unknown>).__v).toBeUndefined();
  });

  it('2. the coin claim: a second ACTIVE trade on the same venue and coin is coin_taken, the same trade id is exists', async () => {
    const tradeA = trade({ symbol: 'BNBUSDT', active: true });
    expect(await insertLiveTrade(tradeA)).toBe('inserted');

    const tradeB = trade({ symbol: 'BNBUSDT', active: true });
    expect(await insertLiveTrade(tradeB)).toBe('coin_taken');
    expect(await getLiveTrade('demo', tradeB.tradeId)).toBeNull();

    expect(await insertLiveTrade(tradeA)).toBe('exists');

    const tradeOtherCoin = trade({ symbol: 'ETHUSDT', active: true });
    expect(await insertLiveTrade(tradeOtherCoin)).toBe('inserted');

    const tradeSameCoinLive = trade({ venue: 'live', symbol: 'BNBUSDT', active: true });
    expect(await insertLiveTrade(tradeSameCoinLive)).toBe('inserted');
  });

  it('3. an ended row never holds a coin: any number of ended rows on one coin, and a new active trade beside them', async () => {
    for (let i = 0; i < 3; i++) {
      const endedRow = trade({
        symbol: 'BNBUSDT',
        phase: 'ended',
        active: false,
        endReason: 'coin_held',
      });
      expect(await insertLiveTrade(endedRow)).toBe('inserted');
    }

    const activeTrade = trade({
      symbol: 'BNBUSDT',
      phase: 'planned',
      active: true,
      endReason: null,
    });
    expect(await insertLiveTrade(activeTrade)).toBe('inserted');
  });

  it('4. two inserts of an active trade on one coin at the same time: exactly one wins', async () => {
    const trade1 = trade({ symbol: 'BNBUSDT', active: true });
    const trade2 = trade({ symbol: 'BNBUSDT', active: true });

    const results = await Promise.all([insertLiveTrade(trade1), insertLiveTrade(trade2)]);
    expect(results.sort()).toEqual(['coin_taken', 'inserted']);

    const activeRows = await listActiveLiveTrades('demo');
    expect(activeRows).toHaveLength(1);
    expect(await countActiveLiveTrades('demo')).toBe(1);
  });

  it('5. the recovery claim: a loss is claimed by one trade only', async () => {
    const lossTradeId = randomUUID();
    const tradeA = trade({ symbol: 'BNBUSDT', recovery: { fromTradeId: lossTradeId, loss: 5 } });
    expect(await insertLiveTrade(tradeA)).toBe('inserted');

    const tradeB = trade({ symbol: 'BTCUSDT', recovery: { fromTradeId: lossTradeId, loss: 5 } });
    expect(await insertLiveTrade(tradeB)).toBe('recovery_taken');

    const tradeC = trade({ symbol: 'BTCUSDT', recovery: null });
    expect(await insertLiveTrade(tradeC)).toBe('inserted');

    const tradeD = trade({ symbol: 'SOLUSDT', recovery: null });
    expect(await insertLiveTrade(tradeD)).toBe('inserted');

    const tradeLive = trade({
      venue: 'live',
      symbol: 'BTCUSDT',
      recovery: { fromTradeId: lossTradeId, loss: 5 },
    });
    expect(await insertLiveTrade(tradeLive)).toBe('inserted');
  });

  it('6. insert refuses a row whose flags disagree', async () => {
    const badRows: Array<Partial<LiveTradeRecord>> = [
      { active: false, phase: 'planned' },
      { active: true, phase: 'ended', endReason: 'stale' },
      { phase: 'ended', active: false, endReason: null },
      { phase: 'planned', active: true, endReason: 'coin_held' },
      { closeSeq: 1 },
      {
        result: {
          pnl: 1,
          commission: 0.1,
          funding: 0,
          net: 0.9,
          fills: 1,
          unmatchedFills: 0,
          fundingMissing: false,
          readAt: 100,
        },
      },
      { flatAt: 1000 },
      { recovery: { fromTradeId: randomUUID(), loss: 0 } },
      { recovery: { fromTradeId: 'not-a-uuid', loss: 5 } },
      { venue: 'invalid' as never },
      { tradeId: 'not-a-uuid' },
    ];

    for (const bad of badRows) {
      await expect(insertLiveTrade(trade(bad))).rejects.toThrow(RangeError);
    }

    expect(await TraderLiveTrade.countDocuments()).toBe(0);
  });

  it('7. transition: only from the phases named, and it returns the new row', async () => {
    const t = trade({ phase: 'planned' });
    await insertLiveTrade(t);

    const now1 = 2_000_000;
    const moved = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t.tradeId,
      from: ['planned'],
      patch: { phase: 'entering' },
      now: now1,
    });

    expect(moved).not.toBeNull();
    expect(moved!.phase).toBe('entering');
    expect(moved!.active).toBe(true);
    expect(moved!.updatedAt).toBe(now1);

    const sameAgain = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t.tradeId,
      from: ['planned'],
      patch: { phase: 'entering' },
      now: now1 + 1000,
    });
    expect(sameAgain).toBeNull();

    const storedAfter = await getLiveTrade('demo', t.tradeId);
    expect(storedAfter!.phase).toBe('entering');
    expect(storedAfter!.updatedAt).toBe(now1);

    const now2 = 2_500_000;
    const matchedMulti = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t.tradeId,
      from: ['planned', 'entering'],
      patch: { phase: 'open' },
      now: now2,
    });
    expect(matchedMulti).not.toBeNull();
    expect(matchedMulti!.phase).toBe('open');
    expect(matchedMulti!.active).toBe(true);
    expect(matchedMulti!.updatedAt).toBe(now2);
  });

  it('8. transition to closed or ended frees the coin, and nothing else changes active', async () => {
    const t1 = trade({ symbol: 'BNBUSDT', phase: 'open', active: true });
    await insertLiveTrade(t1);

    const closed = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t1.tradeId,
      from: ['open'],
      patch: { phase: 'closed', closeSeq: 1, flatAt: 2_000_000 },
      now: 2_000_000,
    });
    expect(closed).not.toBeNull();
    expect(closed!.active).toBe(false);
    expect(closed!.phase).toBe('closed');
    expect(closed!.closeSeq).toBe(1);
    expect(closed!.flatAt).toBe(2_000_000);

    const newActive = trade({ symbol: 'BNBUSDT', phase: 'planned', active: true });
    expect(await insertLiveTrade(newActive)).toBe('inserted');

    const t2 = trade({ symbol: 'ETHUSDT', phase: 'entering', active: true });
    await insertLiveTrade(t2);

    const ended = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t2.tradeId,
      from: ['entering'],
      patch: { phase: 'ended', endReason: 'stale' },
      now: 2_100_000,
    });
    expect(ended).not.toBeNull();
    expect(ended!.active).toBe(false);
    expect(ended!.phase).toBe('ended');

    const t3 = trade({ symbol: 'SOLUSDT', phase: 'open', active: true });
    await insertLiveTrade(t3);

    const noPhaseChange = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t3.tradeId,
      from: ['open'],
      patch: { venueLiqPrice: 150 },
      now: 2_200_000,
    });
    expect(noPhaseChange).not.toBeNull();
    expect(noPhaseChange!.active).toBe(true);
    expect(noPhaseChange!.venueLiqPrice).toBe(150);

    await expect(
      transitionLiveTrade({
        venue: 'demo',
        tradeId: t3.tradeId,
        from: ['open'],
        patch: { active: false } as never,
        now: 2_300_000,
      })
    ).rejects.toThrow(RangeError);
  });

  it('9. transition refuses patches that break the rules, before any write', async () => {
    const t = trade({ phase: 'planned' });
    await insertLiveTrade(t);
    const before = await getLiveTrade('demo', t.tradeId);

    const invalidCalls: Array<{ from?: readonly LivePhase[]; patch: Record<string, unknown> }> = [
      { patch: {} },
      { patch: { invalidKey: 'val' } },
      { patch: { phase: 'ended' } },
      { patch: { endReason: 'stale' } },
      { patch: { closeSeq: 3 } },
      { patch: { phase: 'closed', closeSeq: 0 } },
      { patch: { phase: 'closed', closeSeq: 1.5 } },
      { patch: { venueLiqPrice: Number.NaN } },
      { from: [], patch: { phase: 'entering' } },
      { from: ['not_a_phase' as LivePhase], patch: { phase: 'entering' } },
    ];

    for (const bad of invalidCalls) {
      await expect(
        transitionLiveTrade({
          venue: 'demo',
          tradeId: t.tradeId,
          from: bad.from ?? ['planned'],
          patch: bad.patch as never,
          now: 3_000_000,
        })
      ).rejects.toThrow(RangeError);
    }

    const after = await getLiveTrade('demo', t.tradeId);
    expect(after).toEqual(before);
  });

  it('10. two transitions from the same phase at the same time: exactly one wins', async () => {
    const t = trade({ phase: 'planned' });
    await insertLiveTrade(t);

    const [first, second] = await Promise.all([
      transitionLiveTrade({
        venue: 'demo',
        tradeId: t.tradeId,
        from: ['planned'],
        patch: { phase: 'entering' },
        now: 4_000_000,
      }),
      transitionLiveTrade({
        venue: 'demo',
        tradeId: t.tradeId,
        from: ['planned'],
        patch: { phase: 'entering' },
        now: 4_000_000,
      }),
    ]);

    const results = [first, second];
    const winners = results.filter((r) => r !== null);
    const losers = results.filter((r) => r === null);
    expect(winners).toHaveLength(1);
    expect(losers).toHaveLength(1);
    expect(winners[0]!.phase).toBe('entering');
  });

  it('11. the nested fields are stored and read back', async () => {
    const t = trade({ phase: 'entering' });
    await insertLiveTrade(t);

    const withEntry = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t.tradeId,
      from: ['entering'],
      patch: {
        phase: 'open',
        entry: { qty: 1.5, avgPrice: 305.5, t: 1_000_100 },
      },
      now: 1_000_100,
    });
    const expectedEntry = {
      ...t,
      phase: 'open' as const,
      entry: { qty: 1.5, avgPrice: 305.5, t: 1_000_100 },
      updatedAt: 1_000_100,
    };
    expect(withEntry).toEqual(expectedEntry);
    expect(await getLiveTrade('demo', t.tradeId)).toEqual(expectedEntry);

    const withStop = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t.tradeId,
      from: ['open'],
      patch: {
        stop: {
          clientAlgoId: 'algo-stop-1',
          algoId: 1000000296245676,
          triggerPrice: 295,
          qty: 1.5,
          seq: 0,
          confirmedAt: 1_000_200,
        },
      },
      now: 1_000_200,
    });
    const expectedStop = {
      ...expectedEntry,
      stop: {
        clientAlgoId: 'algo-stop-1',
        algoId: 1000000296245676,
        triggerPrice: 295,
        qty: 1.5,
        seq: 0,
        confirmedAt: 1_000_200,
      },
      updatedAt: 1_000_200,
    };
    expect(withStop).toEqual(expectedStop);
    expect(await getLiveTrade('demo', t.tradeId)).toEqual(expectedStop);

    const withFields = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t.tradeId,
      from: ['open'],
      patch: {
        venueLiqPrice: 250,
        closeCause: 'paper_exit',
        closeStartedAt: 1_000_500,
        leverageConfirmed: 10,
        leverageConfirmedAt: 1_000_050,
      },
      now: 1_000_500,
    });
    const expectedFields = {
      ...expectedStop,
      venueLiqPrice: 250,
      closeCause: 'paper_exit' as const,
      closeStartedAt: 1_000_500,
      leverageConfirmed: 10,
      leverageConfirmedAt: 1_000_050,
      updatedAt: 1_000_500,
    };
    expect(withFields).toEqual(expectedFields);
    expect(await getLiveTrade('demo', t.tradeId)).toEqual(expectedFields);
  });

  it('12. the result is written once, and only on a closed row', async () => {
    const t = trade({ phase: 'protected' });
    await insertLiveTrade(t);

    const validResult: LiveTradeResult = {
      pnl: 15.5,
      commission: 0.8,
      funding: 0.1,
      net: 14.8,
      fills: 2,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: 2_000_100,
    };

    const protectedWrite = await writeLiveTradeResult({
      venue: 'demo',
      tradeId: t.tradeId,
      result: validResult,
      now: 2_000_100,
    });
    expect(protectedWrite).toBe(false);

    await transitionLiveTrade({
      venue: 'demo',
      tradeId: t.tradeId,
      from: ['protected'],
      patch: { phase: 'closed', closeSeq: 1, flatAt: 2_000_000 },
      now: 2_000_000,
    });

    const closedWrite = await writeLiveTradeResult({
      venue: 'demo',
      tradeId: t.tradeId,
      result: validResult,
      now: 2_000_100,
    });
    expect(closedWrite).toBe(true);

    const storedWithResult = await getLiveTrade('demo', t.tradeId);
    expect(storedWithResult!.result).toEqual(validResult);
    expect(storedWithResult!.updatedAt).toBe(2_000_100);

    const secondResult: LiveTradeResult = {
      pnl: 999,
      commission: 1,
      funding: 0,
      net: 998,
      fills: 3,
      unmatchedFills: 1,
      fundingMissing: false,
      readAt: 2_000_200,
    };
    const secondWrite = await writeLiveTradeResult({
      venue: 'demo',
      tradeId: t.tradeId,
      result: secondResult,
      now: 2_000_200,
    });
    expect(secondWrite).toBe(false);

    const storedAfterSecond = await getLiveTrade('demo', t.tradeId);
    expect(storedAfterSecond!.result).toEqual(validResult);

    await expect(
      writeLiveTradeResult({
        venue: 'demo',
        tradeId: t.tradeId,
        result: { ...validResult, net: Number.NaN },
        now: 2_000_300,
      })
    ).rejects.toThrow(RangeError);

    await expect(
      writeLiveTradeResult({
        venue: 'demo',
        tradeId: t.tradeId,
        result: { ...validResult, fills: 1.5 },
        now: 2_000_300,
      })
    ).rejects.toThrow(RangeError);
  });

  it('13. listActiveLiveTrades and countActiveLiveTrades: active rows of this venue only, oldest first', async () => {
    const demo1 = trade({ venue: 'demo', symbol: 'BNBUSDT', phase: 'planned', createdAt: 100 });
    const demo2 = trade({ venue: 'demo', symbol: 'BTCUSDT', phase: 'entering', createdAt: 200 });
    const demo3 = trade({ venue: 'demo', symbol: 'ETHUSDT', phase: 'open', createdAt: 150 });
    const demoEnded = trade({ venue: 'demo', symbol: 'SOLUSDT', phase: 'ended', endReason: 'stale', createdAt: 50 });
    const demoClosed = trade({
      venue: 'demo',
      symbol: 'XRPUSDT',
      phase: 'closed',
      active: false,
      closeSeq: 1,
      flatAt: 120,
      createdAt: 70,
    });
    const liveActive = trade({ venue: 'live', symbol: 'BNBUSDT', phase: 'planned', createdAt: 80 });

    for (const r of [demo1, demo2, demo3, demoEnded, liveActive]) {
      await insertLiveTrade(r);
    }
    await TraderLiveTrade.create(demoClosed);

    const demoActiveList = await listActiveLiveTrades('demo');
    expect(demoActiveList.map((r) => r.tradeId)).toEqual([demo1.tradeId, demo3.tradeId, demo2.tradeId]);
    expect(await countActiveLiveTrades('demo')).toBe(3);

    const liveActiveList = await listActiveLiveTrades('live');
    expect(liveActiveList.map((r) => r.tradeId)).toEqual([liveActive.tradeId]);
    expect(await countActiveLiveTrades('live')).toBe(1);
  });

  it('14. listFinishedLiveTrades: rows with a closeSeq, the latest first, limited', async () => {
    const closedRows = [
      trade({ venue: 'demo', symbol: 'ADAUSDT', phase: 'closed', active: false, closeSeq: 3, flatAt: 300 }),
      trade({ venue: 'demo', symbol: 'BNBUSDT', phase: 'closed', active: false, closeSeq: 1, flatAt: 100 }),
      trade({ venue: 'demo', symbol: 'BTCUSDT', phase: 'closed', active: false, closeSeq: 5, flatAt: 500 }),
      trade({ venue: 'demo', symbol: 'DOGEUSDT', phase: 'closed', active: false, closeSeq: 2, flatAt: 200 }),
      trade({ venue: 'demo', symbol: 'ETHUSDT', phase: 'closed', active: false, closeSeq: 4, flatAt: 400 }),
    ];
    for (const r of closedRows) {
      await TraderLiveTrade.create(r);
    }

    const noCloseSeq = trade({ venue: 'demo', symbol: 'SOLUSDT', phase: 'ended', active: false, endReason: 'stale' });
    await insertLiveTrade(noCloseSeq);

    const liveClosed = trade({ venue: 'live', symbol: 'BNBUSDT', phase: 'closed', active: false, closeSeq: 6, flatAt: 600 });
    await TraderLiveTrade.create(liveClosed);

    const finished = await listFinishedLiveTrades('demo', 3);
    expect(finished.map((r) => r.closeSeq)).toEqual([5, 4, 3]);

    await expect(listFinishedLiveTrades('demo', 0)).rejects.toThrow(RangeError);
    await expect(listFinishedLiveTrades('demo', 201)).rejects.toThrow(RangeError);
  });

  it('15. listLiveTradesWithoutResult: closed rows whose result is null, the oldest flatAt first', async () => {
    const closedWithout1 = trade({
      venue: 'demo',
      symbol: 'BNBUSDT',
      phase: 'closed',
      active: false,
      closeSeq: 1,
      flatAt: 150,
      result: null,
    });
    const closedWithout2 = trade({
      venue: 'demo',
      symbol: 'ETHUSDT',
      phase: 'closed',
      active: false,
      closeSeq: 2,
      flatAt: 100,
      result: null,
    });
    const protectedRow = trade({
      venue: 'demo',
      symbol: 'SOLUSDT',
      phase: 'protected',
      active: true,
      result: null,
    });
    await TraderLiveTrade.create(closedWithout1);
    await TraderLiveTrade.create(closedWithout2);
    await insertLiveTrade(protectedRow);

    const closedWith = trade({
      venue: 'demo',
      symbol: 'BTCUSDT',
      phase: 'closed',
      active: false,
      closeSeq: 3,
      flatAt: 120,
      result: null,
    });
    await TraderLiveTrade.create(closedWith);
    await writeLiveTradeResult({
      venue: 'demo',
      tradeId: closedWith.tradeId,
      result: {
        pnl: 1,
        commission: 0,
        funding: 0,
        net: 1,
        fills: 1,
        unmatchedFills: 0,
        fundingMissing: false,
        readAt: 200,
      },
      now: 200,
    });

    const withoutResult = await listLiveTradesWithoutResult('demo');
    expect(withoutResult.map((r) => r.tradeId)).toEqual([closedWithout2.tradeId, closedWithout1.tradeId]);
  });

  it('16. listRecoveredTradeIds: every claimed loss of this venue', async () => {
    const id1 = randomUUID();
    const id2 = randomUUID();
    const idLive = randomUUID();

    const withRec1 = trade({ venue: 'demo', symbol: 'BNBUSDT', recovery: { fromTradeId: id1, loss: 10 } });
    const withRec2 = trade({ venue: 'demo', symbol: 'ETHUSDT', recovery: { fromTradeId: id2, loss: 20 } });
    const noRec1 = trade({ venue: 'demo', symbol: 'BTCUSDT', recovery: null });
    const noRec2 = trade({ venue: 'demo', symbol: 'SOLUSDT', recovery: null });
    const noRec3 = trade({ venue: 'demo', symbol: 'XRPUSDT', recovery: null });
    const liveRec = trade({ venue: 'live', symbol: 'BNBUSDT', recovery: { fromTradeId: idLive, loss: 30 } });

    for (const r of [withRec1, withRec2, noRec1, noRec2, noRec3, liveRec]) {
      await insertLiveTrade(r);
    }

    const demoRecovered = await listRecoveredTradeIds('demo');
    expect(demoRecovered.sort()).toEqual([id1, id2].sort());

    const liveRecovered = await listRecoveredTradeIds('live');
    expect(liveRecovered).toEqual([idLive]);
  });

  it('17. existingLiveTradeIds and getLiveTrade', async () => {
    const t1 = trade({ venue: 'demo', symbol: 'BNBUSDT' });
    const t2 = trade({ venue: 'demo', symbol: 'ETHUSDT' });
    const t3Id = randomUUID();
    await insertLiveTrade(t1);
    await insertLiveTrade(t2);

    const existing = await existingLiveTradeIds('demo', [t1.tradeId, t3Id, t2.tradeId]);
    expect(existing).toEqual([t1.tradeId, t2.tradeId]);

    const empty = await existingLiveTradeIds('demo', []);
    expect(empty).toEqual([]);

    expect(await getLiveTrade('demo', randomUUID())).toBeNull();

    const tLive = trade({ venue: 'live', symbol: 'BNBUSDT' });
    await insertLiveTrade(tLive);
    expect(await getLiveTrade('demo', tLive.tradeId)).toBeNull();
    expect(await getLiveTrade('live', tLive.tradeId)).toEqual(tLive);
  });

  it('18. listLiveTrades: newest first, the time range, the limit', async () => {
    const t1 = trade({ venue: 'demo', symbol: 'BNBUSDT', createdAt: 100 });
    const t2 = trade({ venue: 'demo', symbol: 'BTCUSDT', createdAt: 200 });
    const t3 = trade({ venue: 'demo', symbol: 'ETHUSDT', createdAt: 300 });
    await insertLiveTrade(t1);
    await insertLiveTrade(t2);
    await insertLiveTrade(t3);

    const noRange = await listLiveTrades({ venue: 'demo' });
    expect(noRange.map((r) => r.createdAt)).toEqual([300, 200, 100]);

    const from150 = await listLiveTrades({ venue: 'demo', fromMs: 150 });
    expect(from150.map((r) => r.createdAt)).toEqual([300, 200]);

    const to250 = await listLiveTrades({ venue: 'demo', toMs: 250 });
    expect(to250.map((r) => r.createdAt)).toEqual([200, 100]);

    const limit1 = await listLiveTrades({ venue: 'demo', limit: 1 });
    expect(limit1.map((r) => r.createdAt)).toEqual([300]);

    await expect(listLiveTrades({ venue: 'demo', limit: 1001 })).rejects.toThrow(RangeError);
  });

  it('19. author: a trade is closed only together with its number and its flat time', async () => {
    const row = trade({ phase: 'closing', active: true });
    expect(await insertLiveTrade(row)).toBe('inserted');
    const base = { venue: row.venue, tradeId: row.tradeId, from: ['closing'] as LivePhase[], now: 5 };

    await expect(transitionLiveTrade({ ...base, patch: { phase: 'closed' } })).rejects.toThrow(RangeError);
    await expect(transitionLiveTrade({ ...base, patch: { phase: 'closed', closeSeq: 1 } })).rejects.toThrow(RangeError);
    await expect(transitionLiveTrade({ ...base, patch: { phase: 'closed', flatAt: 4 } })).rejects.toThrow(RangeError);
    await expect(transitionLiveTrade({ ...base, patch: { phase: 'closed', closeSeq: 1, flatAt: NaN } })).rejects.toThrow(RangeError);
    await expect(transitionLiveTrade({ ...base, patch: { phase: 'closed', closeSeq: null, flatAt: 4 } })).rejects.toThrow(RangeError);
    // Nothing was written by any of them.
    expect((await getLiveTrade(row.venue, row.tradeId))?.phase).toBe('closing');

    const closed = await transitionLiveTrade({ ...base, patch: { phase: 'closed', closeSeq: 7, flatAt: 4 } });
    expect(closed).toMatchObject({ phase: 'closed', active: false, closeSeq: 7, flatAt: 4, updatedAt: 5 });
    // And it is then a finished trade the recovery rule can see.
    expect((await listFinishedLiveTrades(row.venue, 5)).map((t) => t.closeSeq)).toEqual([7]);
  });

  it('20. mutants: a transition and a result reach only the row of their venue', async () => {
    const id = randomUUID();
    expect(await insertLiveTrade(trade({ venue: 'demo', tradeId: id, symbol: 'BNBUSDT' }))).toBe('inserted');
    expect(await insertLiveTrade(trade({ venue: 'live', tradeId: id, symbol: 'BNBUSDT' }))).toBe('inserted');
    const moved = await transitionLiveTrade({ venue: 'demo', tradeId: id, from: ['planned'], patch: { phase: 'entering' }, now: 9 });
    expect(moved?.venue).toBe('demo');
    expect((await getLiveTrade('demo', id))?.phase).toBe('entering');
    expect((await getLiveTrade('live', id))?.phase).toBe('planned');
  });

  it('21. mutants: finished trades are only rows with a number, the time range ends before toMs, and a venue never reaches the other venue\'s row', async () => {
    // Rows without a closeSeq are not finished trades, however large the limit.
    await TraderLiveTrade.create(trade({ symbol: 'ADAUSDT', phase: 'closed', active: false, closeSeq: 2, flatAt: 200 }));
    await TraderLiveTrade.create(trade({ symbol: 'BTCUSDT', phase: 'closed', active: false, closeSeq: 1, flatAt: 100 }));
    expect(await insertLiveTrade(trade({ symbol: 'ETHUSDT' }))).toBe('inserted');
    expect(await insertLiveTrade(trade({ symbol: 'XRPUSDT', phase: 'ended', active: false, endReason: 'stale' }))).toBe('inserted');
    expect((await listFinishedLiveTrades('demo', 200)).map((t) => t.closeSeq)).toEqual([2, 1]);

    // createdAt equal to toMs is outside the range, equal to fromMs is inside.
    await TraderLiveTrade.deleteMany({});
    expect(await insertLiveTrade(trade({ symbol: 'ADAUSDT', createdAt: 100 }))).toBe('inserted');
    expect(await insertLiveTrade(trade({ symbol: 'BTCUSDT', createdAt: 200 }))).toBe('inserted');
    expect((await listLiveTrades({ venue: 'demo', fromMs: 100, toMs: 200 })).map((t) => t.createdAt)).toEqual([100]);

    // The same trade id on both venues. The demo row is moved on. A transition asked of venue
    // live from the phase only the DEMO row is in must match nothing.
    await TraderLiveTrade.deleteMany({});
    const id = randomUUID();
    expect(await insertLiveTrade(trade({ venue: 'demo', tradeId: id, symbol: 'BNBUSDT' }))).toBe('inserted');
    expect(await insertLiveTrade(trade({ venue: 'live', tradeId: id, symbol: 'BNBUSDT' }))).toBe('inserted');
    await transitionLiveTrade({ venue: 'demo', tradeId: id, from: ['planned'], patch: { phase: 'entering' }, now: 9 });
    expect(await transitionLiveTrade({ venue: 'live', tradeId: id, from: ['entering'], patch: { phase: 'open' }, now: 10 })).toBeNull();
    expect((await getLiveTrade('demo', id))?.phase).toBe('entering');
    expect((await getLiveTrade('live', id))?.phase).toBe('planned');

    // A result asked of venue live while only the DEMO row is closed is not written anywhere.
    await TraderLiveTrade.updateOne({ venue: 'demo', tradeId: id }, { $set: { phase: 'closed', active: false, closeSeq: 1, flatAt: 5 } });
    const result: LiveTradeResult = { pnl: -5, commission: 0.2, funding: 0, net: -5.2, fills: 2, unmatchedFills: 0, fundingMissing: false, readAt: 11 };
    expect(await writeLiveTradeResult({ venue: 'live', tradeId: id, result, now: 11 })).toBe(false);
    expect((await getLiveTrade('demo', id))?.result).toBeNull();
    expect(await writeLiveTradeResult({ venue: 'demo', tradeId: id, result, now: 12 })).toBe(true);
    expect((await getLiveTrade('demo', id))?.result).toEqual(result);
    expect((await getLiveTrade('live', id))?.result).toBeNull();
  });
});
