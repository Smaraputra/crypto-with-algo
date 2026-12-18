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
  assertLiveTradeIndexes,
  LIVE_PHASE_MOVES,
  type LiveTradeInsert,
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

/**
 * Puts a row in the collection. A planned or ended row goes through the store's own insert. A row
 * in a later phase is written directly: the store refuses to insert it, and a test needs it as a
 * starting state.
 */
async function put(row: LiveTradeRecord): Promise<LiveTradeInsert> {
  if (row.phase === 'planned' || row.phase === 'ended') {
    return insertLiveTrade(row);
  }
  await TraderLiveTrade.create(row);
  return 'inserted';
}

describe('live trade store db integration', () => {
  it('1. insert and read back: every field of a planned row survives, with no _id or __v', async () => {
    const planned = trade();
    const result = await put(planned);
    expect(result).toBe('inserted');

    const fetched = await getLiveTrade(planned.venue, planned.tradeId);
    expect(fetched).toEqual(planned);
    expect((fetched as unknown as Record<string, unknown>)._id).toBeUndefined();
    expect((fetched as unknown as Record<string, unknown>).__v).toBeUndefined();
  });

  it('2. the coin claim: a second ACTIVE trade on the same venue and coin is coin_taken, the same trade id is exists', async () => {
    const tradeA = trade({ symbol: 'BNBUSDT', active: true });
    expect(await put(tradeA)).toBe('inserted');

    const tradeB = trade({ symbol: 'BNBUSDT', active: true });
    expect(await put(tradeB)).toBe('coin_taken');
    expect(await getLiveTrade('demo', tradeB.tradeId)).toBeNull();

    expect(await put(tradeA)).toBe('exists');

    const tradeOtherCoin = trade({ symbol: 'ETHUSDT', active: true });
    expect(await put(tradeOtherCoin)).toBe('inserted');

    const tradeSameCoinLive = trade({ venue: 'live', symbol: 'BNBUSDT', active: true });
    expect(await put(tradeSameCoinLive)).toBe('inserted');
  });

  it('3. an ended row never holds a coin: any number of ended rows on one coin, and a new active trade beside them', async () => {
    for (let i = 0; i < 3; i++) {
      const endedRow = trade({
        symbol: 'BNBUSDT',
        phase: 'ended',
        active: false,
        endReason: 'coin_held',
      });
      expect(await put(endedRow)).toBe('inserted');
    }

    const activeTrade = trade({
      symbol: 'BNBUSDT',
      phase: 'planned',
      active: true,
      endReason: null,
    });
    expect(await put(activeTrade)).toBe('inserted');
  });

  it('4. two inserts of an active trade on one coin at the same time: exactly one wins', async () => {
    const trade1 = trade({ symbol: 'BNBUSDT', active: true });
    const trade2 = trade({ symbol: 'BNBUSDT', active: true });

    const results = await Promise.all([put(trade1), put(trade2)]);
    expect(results.sort()).toEqual(['coin_taken', 'inserted']);

    const activeRows = await listActiveLiveTrades('demo');
    expect(activeRows).toHaveLength(1);
    expect(await countActiveLiveTrades('demo')).toBe(1);
  });

  it('5. the recovery claim: a loss is claimed by one trade only', async () => {
    const lossTradeId = randomUUID();
    const tradeA = trade({ symbol: 'BNBUSDT', recovery: { fromTradeId: lossTradeId, loss: 5 } });
    expect(await put(tradeA)).toBe('inserted');

    const tradeB = trade({ symbol: 'BTCUSDT', recovery: { fromTradeId: lossTradeId, loss: 5 } });
    expect(await put(tradeB)).toBe('recovery_taken');

    const tradeC = trade({ symbol: 'BTCUSDT', recovery: null });
    expect(await put(tradeC)).toBe('inserted');

    const tradeD = trade({ symbol: 'SOLUSDT', recovery: null });
    expect(await put(tradeD)).toBe('inserted');

    const tradeLive = trade({
      venue: 'live',
      symbol: 'BTCUSDT',
      recovery: { fromTradeId: lossTradeId, loss: 5 },
    });
    expect(await put(tradeLive)).toBe('inserted');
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
      await expect(put(trade(bad))).rejects.toThrow(RangeError);
    }

    expect(await TraderLiveTrade.countDocuments()).toBe(0);
  });

  it('7. transition: only from the phases named, and it returns the new row', async () => {
    const t = trade({ phase: 'planned' });
    await put(t);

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
      from: ['entering', 'open'],
      patch: { phase: 'open', entry: { qty: 2.8, avgPrice: 100, t: now2 } },
      now: now2,
    });
    expect(matchedMulti).not.toBeNull();
    expect(matchedMulti!.phase).toBe('open');
    expect(matchedMulti!.active).toBe(true);
    expect(matchedMulti!.updatedAt).toBe(now2);
  });

  it('8. transition to closed or ended frees the coin, and nothing else changes active', async () => {
    const t1 = trade({ symbol: 'BNBUSDT', phase: 'closing', active: true });
    await put(t1);

    const closed = await transitionLiveTrade({
      venue: 'demo',
      tradeId: t1.tradeId,
      from: ['closing'],
      patch: { phase: 'closed', closeSeq: 1, flatAt: 2_000_000 },
      now: 2_000_000,
    });
    expect(closed).not.toBeNull();
    expect(closed!.active).toBe(false);
    expect(closed!.phase).toBe('closed');
    expect(closed!.closeSeq).toBe(1);
    expect(closed!.flatAt).toBe(2_000_000);

    const newActive = trade({ symbol: 'BNBUSDT', phase: 'planned', active: true });
    expect(await put(newActive)).toBe('inserted');

    const t2 = trade({ symbol: 'ETHUSDT', phase: 'entering', active: true });
    await put(t2);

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
    await put(t3);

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
    await put(t);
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
    await put(t);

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
    await put(t);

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
    await put(t);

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
      patch: { phase: 'closing', closeCause: 'paper_exit', closeStartedAt: 1_999_000 },
      now: 1_999_000,
    });
    await transitionLiveTrade({
      venue: 'demo',
      tradeId: t.tradeId,
      from: ['closing'],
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
      await put(r);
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
    await put(noCloseSeq);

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
    await put(protectedRow);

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
      await put(r);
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
    await put(t1);
    await put(t2);

    const existing = await existingLiveTradeIds('demo', [t1.tradeId, t3Id, t2.tradeId]);
    expect(existing).toEqual([t1.tradeId, t2.tradeId]);

    const empty = await existingLiveTradeIds('demo', []);
    expect(empty).toEqual([]);

    expect(await getLiveTrade('demo', randomUUID())).toBeNull();

    const tLive = trade({ venue: 'live', symbol: 'BNBUSDT' });
    await put(tLive);
    expect(await getLiveTrade('demo', tLive.tradeId)).toBeNull();
    expect(await getLiveTrade('live', tLive.tradeId)).toEqual(tLive);
  });

  it('18. listLiveTrades: newest first, the time range, the limit', async () => {
    const t1 = trade({ venue: 'demo', symbol: 'BNBUSDT', createdAt: 100 });
    const t2 = trade({ venue: 'demo', symbol: 'BTCUSDT', createdAt: 200 });
    const t3 = trade({ venue: 'demo', symbol: 'ETHUSDT', createdAt: 300 });
    await put(t1);
    await put(t2);
    await put(t3);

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
    expect(await put(row)).toBe('inserted');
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
    expect(await put(trade({ venue: 'demo', tradeId: id, symbol: 'BNBUSDT' }))).toBe('inserted');
    expect(await put(trade({ venue: 'live', tradeId: id, symbol: 'BNBUSDT' }))).toBe('inserted');
    const moved = await transitionLiveTrade({ venue: 'demo', tradeId: id, from: ['planned'], patch: { phase: 'entering' }, now: 9 });
    expect(moved?.venue).toBe('demo');
    expect((await getLiveTrade('demo', id))?.phase).toBe('entering');
    expect((await getLiveTrade('live', id))?.phase).toBe('planned');
  });

  it('21. mutants: finished trades are only rows with a number, the time range ends before toMs, and a venue never reaches the other venue\'s row', async () => {
    // Rows without a closeSeq are not finished trades, however large the limit.
    await TraderLiveTrade.create(trade({ symbol: 'ADAUSDT', phase: 'closed', active: false, closeSeq: 2, flatAt: 200 }));
    await TraderLiveTrade.create(trade({ symbol: 'BTCUSDT', phase: 'closed', active: false, closeSeq: 1, flatAt: 100 }));
    expect(await put(trade({ symbol: 'ETHUSDT' }))).toBe('inserted');
    expect(await put(trade({ symbol: 'XRPUSDT', phase: 'ended', active: false, endReason: 'stale' }))).toBe('inserted');
    expect((await listFinishedLiveTrades('demo', 200)).map((t) => t.closeSeq)).toEqual([2, 1]);

    // createdAt equal to toMs is outside the range, equal to fromMs is inside.
    await TraderLiveTrade.deleteMany({});
    expect(await put(trade({ symbol: 'ADAUSDT', createdAt: 100 }))).toBe('inserted');
    expect(await put(trade({ symbol: 'BTCUSDT', createdAt: 200 }))).toBe('inserted');
    expect((await listLiveTrades({ venue: 'demo', fromMs: 100, toMs: 200 })).map((t) => t.createdAt)).toEqual([100]);

    // The same trade id on both venues. The demo row is moved on. A transition asked of venue
    // live from the phase only the DEMO row is in must match nothing.
    await TraderLiveTrade.deleteMany({});
    const id = randomUUID();
    expect(await put(trade({ venue: 'demo', tradeId: id, symbol: 'BNBUSDT' }))).toBe('inserted');
    expect(await put(trade({ venue: 'live', tradeId: id, symbol: 'BNBUSDT' }))).toBe('inserted');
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

  // ---- Review of 2026-11-21 (Opus). ----

  it('22. review: the index check passes with the indexes and names what is missing without them', async () => {
    await expect(assertLiveTradeIndexes()).resolves.toBeUndefined();
    for (const name of ['venue_1_symbol_1', 'venue_1_recovery.fromTradeId_1', 'venue_1_closeSeq_1', 'venue_1_tradeId_1']) {
      await TraderLiveTrade.collection.dropIndex(name);
      await expect(assertLiveTradeIndexes()).rejects.toThrow(/has no unique index/);
      await ensureLiveTradeIndexes();
      await expect(assertLiveTradeIndexes()).resolves.toBeUndefined();
    }
    // The same fields are not the index asked for when it is not unique, has no partial filter,
    // has another partial filter, or has its fields in another order.
    const wrong: { key: Record<string, 1>; options: Record<string, unknown> }[] = [
      { key: { venue: 1, symbol: 1 }, options: { partialFilterExpression: { active: true } } },
      { key: { venue: 1, symbol: 1 }, options: { unique: true } },
      { key: { venue: 1, symbol: 1 }, options: { unique: true, partialFilterExpression: { active: false } } },
      { key: { symbol: 1, venue: 1 }, options: { unique: true, partialFilterExpression: { active: true } } },
    ];
    for (const w of wrong) {
      await TraderLiveTrade.collection.dropIndex('venue_1_symbol_1');
      await TraderLiveTrade.collection.createIndex(w.key, { name: 'wrong_index', ...w.options });
      await expect(assertLiveTradeIndexes(), JSON.stringify(w)).rejects.toThrow(/has no unique index/);
      await TraderLiveTrade.collection.dropIndex('wrong_index');
      await ensureLiveTradeIndexes();
      await expect(assertLiveTradeIndexes()).resolves.toBeUndefined();
    }
  });

  it('23. review: without the coin index two active trades on one coin ARE both inserted, which is why the follower must check', async () => {
    await TraderLiveTrade.collection.dropIndex('venue_1_symbol_1');
    expect(await insertLiveTrade(trade({ symbol: 'BNBUSDT' }))).toBe('inserted');
    expect(await insertLiveTrade(trade({ symbol: 'BNBUSDT' }))).toBe('inserted');
    expect(await countActiveLiveTrades('demo')).toBe(2);
    await expect(assertLiveTradeIndexes()).rejects.toThrow();
    await TraderLiveTrade.deleteMany({});
    await ensureLiveTradeIndexes();
  });

  it('24. review: a row is inserted as planned or ended only, and an ended row carries no recovery', async () => {
    for (const phase of ['entering', 'open', 'protected', 'closing', 'closed'] as LivePhase[]) {
      await expect(insertLiveTrade(trade({ phase, active: LIVE_ACTIVE_PHASES.includes(phase) }))).rejects.toThrow(RangeError);
    }
    await expect(
      insertLiveTrade(trade({ phase: 'ended', active: false, endReason: 'coin_held', recovery: { fromTradeId: randomUUID(), loss: 5 } }))
    ).rejects.toThrow(RangeError);
    expect(await TraderLiveTrade.countDocuments({})).toBe(0);
  });

  it('25. review: only the moves of the table are made, and a finished trade never changes again', async () => {
    const all: LivePhase[] = ['planned', 'entering', 'open', 'protected', 'closing', 'closed', 'ended'];
    expect(LIVE_PHASE_MOVES).toEqual({
      planned: ['entering', 'ended'],
      entering: ['open', 'ended'],
      open: ['protected', 'closing'],
      protected: ['open', 'closing'],
      closing: ['closed'],
      closed: [],
      ended: [],
    });
    const patchFor = (to: LivePhase) =>
      to === 'ended' ? { phase: to, endReason: 'stale' as const } : to === 'closed' ? { phase: to, closeSeq: 1, flatAt: 5 } : { phase: to };
    const id = randomUUID();
    for (const from of all) {
      for (const to of all) {
        if (from === to) continue;
        const legal = LIVE_PHASE_MOVES[from].includes(to);
        const call = transitionLiveTrade({ venue: 'demo', tradeId: id, from: [from], patch: patchFor(to), now: 9 });
        if (legal) {
          // No such row: a legal move simply matches nothing.
          await expect(call, `${from} to ${to}`).resolves.toBeNull();
        } else {
          await expect(call, `${from} to ${to}`).rejects.toThrow(RangeError);
        }
      }
    }
    // A from list is refused when ONE of its phases cannot make the move.
    await expect(
      transitionLiveTrade({ venue: 'demo', tradeId: id, from: ['open', 'planned'], patch: { phase: 'closing' }, now: 9 })
    ).rejects.toThrow(RangeError);

    // A closed row: its number and flat time cannot be taken away, it cannot be reopened, and its number cannot be rewritten.
    const closed = trade({ symbol: 'ADAUSDT', phase: 'closed', active: false, closeSeq: 7, flatAt: 3 });
    await put(closed);
    for (const patch of [{ closeSeq: null, flatAt: null }, { phase: 'open' as const }, { phase: 'closed' as const, closeSeq: 10, flatAt: 4 }, { venueLiqPrice: 1 }]) {
      await expect(
        transitionLiveTrade({ venue: 'demo', tradeId: closed.tradeId, from: ['closed'], patch, now: 9 })
      ).rejects.toThrow(RangeError);
    }
    expect(await getLiveTrade('demo', closed.tradeId)).toMatchObject({ phase: 'closed', active: false, closeSeq: 7, flatAt: 3 });
    // The same for an ended row.
    const ended = trade({ symbol: 'BTCUSDT', phase: 'ended', active: false, endReason: 'stale' });
    await put(ended);
    await expect(
      transitionLiveTrade({ venue: 'demo', tradeId: ended.tradeId, from: ['ended'], patch: { phase: 'planned' }, now: 9 })
    ).rejects.toThrow(RangeError);

    // The number and the flat time are written in the move into closed and at no other time.
    const open = trade({ symbol: 'ETHUSDT', phase: 'open', active: true });
    await put(open);
    await expect(transitionLiveTrade({ venue: 'demo', tradeId: open.tradeId, from: ['open'], patch: { flatAt: 5 }, now: 9 })).rejects.toThrow(RangeError);
    await expect(transitionLiveTrade({ venue: 'demo', tradeId: open.tradeId, from: ['open'], patch: { closeSeq: null }, now: 9 })).rejects.toThrow(RangeError);
  });

  it('26. review: a trade that holds a position can never be ended, so its coin is never freed for a second trade', async () => {
    // A fault leaves a row in entering although its entry is recorded.
    const held = trade({ symbol: 'BNBUSDT', phase: 'entering', active: true, entry: { qty: 2.8, avgPrice: 100, t: 5 } });
    await put(held);
    const ended = await transitionLiveTrade({ venue: 'demo', tradeId: held.tradeId, from: ['entering'], patch: { phase: 'ended', endReason: 'stale' }, now: 9 });
    expect(ended).toBeNull();
    expect(await getLiveTrade('demo', held.tradeId)).toMatchObject({ phase: 'entering', active: true });
    // The coin is still taken.
    expect(await insertLiveTrade(trade({ symbol: 'BNBUSDT' }))).toBe('coin_taken');
  });

  it('27. review: a trade that ends without trading gives the loss it meant to win back free again', async () => {
    const lossId = randomUUID();
    const first = trade({ symbol: 'BNBUSDT', recovery: { fromTradeId: lossId, loss: 5 } });
    expect(await insertLiveTrade(first)).toBe('inserted');
    // While it is planned the loss is claimed.
    expect(await insertLiveTrade(trade({ symbol: 'BTCUSDT', recovery: { fromTradeId: lossId, loss: 5 } }))).toBe('recovery_taken');
    // It is refused by the venue and ends: the claim is gone with it.
    const ended = await transitionLiveTrade({ venue: 'demo', tradeId: first.tradeId, from: ['planned'], patch: { phase: 'ended', endReason: 'leverage_refused' }, now: 9 });
    expect(ended).toMatchObject({ phase: 'ended', active: false, recovery: null });
    expect(await listRecoveredTradeIds('demo')).toEqual([]);
    expect(await insertLiveTrade(trade({ symbol: 'BTCUSDT', recovery: { fromTradeId: lossId, loss: 5 } }))).toBe('inserted');
    // A trade that DID trade keeps its claim through every later phase.
    const kept = await transitionLiveTrade({ venue: 'demo', tradeId: (await listActiveLiveTrades('demo'))[0].tradeId, from: ['planned'], patch: { phase: 'entering' }, now: 10 });
    expect(kept?.recovery).toEqual({ fromTradeId: lossId, loss: 5 });
  });

  it('28. review: a finished-trade number is used once per venue', async () => {
    const a = trade({ symbol: 'BNBUSDT', phase: 'closing', active: true });
    const b = trade({ symbol: 'BTCUSDT', phase: 'closing', active: true });
    const onLive = trade({ venue: 'live', symbol: 'BNBUSDT', phase: 'closing', active: true });
    await put(a);
    await put(b);
    await put(onLive);
    const closePatch = { phase: 'closed' as const, closeSeq: 9, flatAt: 5 };
    expect(await transitionLiveTrade({ venue: 'demo', tradeId: a.tradeId, from: ['closing'], patch: closePatch, now: 9 })).not.toBeNull();
    await expect(transitionLiveTrade({ venue: 'demo', tradeId: b.tradeId, from: ['closing'], patch: closePatch, now: 9 })).rejects.toThrow();
    expect((await getLiveTrade('demo', b.tradeId))?.phase).toBe('closing');
    // The other venue numbers its own trades.
    expect(await transitionLiveTrade({ venue: 'live', tradeId: onLive.tradeId, from: ['closing'], patch: closePatch, now: 9 })).not.toBeNull();
  });

  it('29. review: the numbers of a patch and of a result are checked for what they are', async () => {
    const row = trade({ symbol: 'BNBUSDT', phase: 'entering', active: true });
    await put(row);
    const base = { venue: 'demo' as const, tradeId: row.tradeId, now: 9 };
    for (const entry of [{ qty: 0, avgPrice: 100, t: 5 }, { qty: -1, avgPrice: 100, t: 5 }, { qty: 2.8, avgPrice: 0, t: 5 }]) {
      await expect(transitionLiveTrade({ ...base, from: ['entering'], patch: { phase: 'open', entry } })).rejects.toThrow(RangeError);
    }
    for (const algoId of [1.5, -3, 0, 2 ** 60]) {
      await expect(
        transitionLiveTrade({ ...base, from: ['entering'], patch: { stop: { clientAlgoId: 'ls0-x', algoId, triggerPrice: 98, qty: 2.8, seq: 0, confirmedAt: null } } })
      ).rejects.toThrow(RangeError);
    }
    expect((await getLiveTrade('demo', row.tradeId))?.phase).toBe('entering');

    const closed = trade({ symbol: 'ADAUSDT', phase: 'closed', active: false, closeSeq: 1, flatAt: 3 });
    await put(closed);
    const good: LiveTradeResult = { pnl: 1, commission: 0.25, funding: -0.05, net: 0.7, fills: 2, unmatchedFills: 0, fundingMissing: false, readAt: 4 };
    await expect(writeLiveTradeResult({ venue: 'demo', tradeId: closed.tradeId, result: { ...good, net: 999 }, now: 5 })).rejects.toThrow(RangeError);
    expect((await getLiveTrade('demo', closed.tradeId))?.result).toBeNull();
    // An extra key is not stored.
    expect(await writeLiveTradeResult({ venue: 'demo', tradeId: closed.tradeId, result: { ...good, extra: 'x' } as never, now: 5 })).toBe(true);
    const raw = await TraderLiveTrade.findOne({ tradeId: closed.tradeId }).lean();
    expect(Object.keys((raw as unknown as { result: Record<string, unknown> }).result).sort()).toEqual(
      ['commission', 'fills', 'funding', 'fundingMissing', 'net', 'pnl', 'readAt', 'unmatchedFills']
    );
  });
});
