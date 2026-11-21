// @vitest-environment node
import { randomUUID } from 'node:crypto';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { TraderLiveOrder } from '@/lib/models/trader-live-order';
import { TraderLiveStateModel } from '@/lib/models/trader-live-state';
import { TraderLiveTrade } from '@/lib/models/trader-live-trade';
import { TraderOrder } from '@/lib/models/trader-order';
import { TraderPosition } from '@/lib/models/trader-position';
import { ensureTraderIndexes, insertOrder, insertPosition, MAX_LIST_LIMIT } from '@/lib/trader/store';
import type { TraderPositionRecord } from '@/lib/trader/types';
import { paperPort, storePort } from './adapters';
import { ensureLiveOrderIndexes } from './order-store';
import { ensureLiveStateIndexes, requestLiveFlatten } from './state-store';
import { FAKE_PHASE_MOVES } from './test-support';
import { ensureLiveTradeIndexes, LIVE_PHASE_MOVES } from './trade-store';
import type {
  LiveFinding,
  LiveOrderRecord,
  LiveTradeRecord,
  LiveTradeResult,
} from './types';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
  await Promise.all([
    ensureLiveTradeIndexes(),
    ensureLiveOrderIndexes(),
    ensureLiveStateIndexes(),
    ensureTraderIndexes(),
  ]);
}, 60_000);

afterAll(async () => {
  await mongoose.disconnect();
  if (mongoServer) {
    await mongoServer.stop();
  }
});

beforeEach(async () => {
  await TraderLiveTrade.deleteMany({});
  await TraderLiveOrder.deleteMany({});
  await TraderLiveStateModel.deleteMany({});
  await TraderPosition.deleteMany({});
  await TraderOrder.deleteMany({});
});

describe('adapters db integration tests', () => {
  it('10. storePort drives a trade from planned to closed with its result through the real stores', async () => {
    const store = storePort();
    const tradeId = randomUUID();

    const plannedTrade: LiveTradeRecord = {
      venue: 'demo',
      tradeId,
      book: 't80d',
      ruleId: 'r-t80d',
      engineVersion: 1,
      symbol: 'BNBUSDT',
      side: 'long',
      paper: {
        entryPrice: 300,
        entryT: 1_000_000,
        qty: 1,
        stopPrice: 290,
        signalBarT: 990_000,
        reason: 'test signal',
      },
      active: true,
      phase: 'planned',
      endReason: null,
      plan: {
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
      recovery: null,
      leverageConfirmed: null,
      leverageConfirmedAt: null,
      entry: null,
      stop: null,
      venueLiqPrice: null,
      closeCause: null,
      closeStartedAt: null,
      flatAt: null,
      closeSeq: null,
      result: null,
      createdAt: 1_000_000,
      updatedAt: 1_000_000,
    };

    // 1. insert a planned trade
    const ins1 = await store.insertLiveTrade(plannedTrade);
    expect(ins1).toBe('inserted');

    // 2. a second insert on the same coin answers coin_taken
    const tradeId2 = randomUUID();
    const tradeRow2: LiveTradeRecord = {
      ...plannedTrade,
      tradeId: tradeId2,
    };
    const ins2 = await store.insertLiveTrade(tradeRow2);
    expect(ins2).toBe('coin_taken');

    // 3. listActiveLiveTrades has one row
    const activeTrades = await store.listActiveLiveTrades('demo');
    expect(activeTrades).toHaveLength(1);
    expect(activeTrades[0].tradeId).toBe(tradeId);

    // 4. insert its entry order row
    const hex = tradeId.replace(/-/g, '');
    const clientId = `le-${hex}`;
    const orderRow: LiveOrderRecord = {
      venue: 'demo',
      clientId,
      tradeId,
      kind: 'entry',
      symbol: 'BNBUSDT',
      side: 'buy',
      qty: 1,
      reduceOnly: false,
      triggerPrice: null,
      status: 'pending',
      reason: null,
      venueCode: null,
      venueOrderId: null,
      triggeredOrderId: null,
      venueStatus: null,
      executedQty: null,
      avgPrice: null,
      venueBid: null,
      venueAsk: null,
      attempts: 0,
      claimedBy: null,
      claimedAt: null,
      sentAt: null,
      venueT: null,
      createdAt: 1_000_100,
      updatedAt: 1_000_100,
    };
    const insOrder = await store.insertLiveOrder(orderRow);
    expect(insOrder).toBe(true);

    // 5. claimLiveSend
    const claimed = await store.claimLiveSend({
      venue: 'demo',
      clientId,
      owner: 'inst-owner-1',
      now: 1_000_200,
      claimStaleMs: 30_000,
    });
    expect(claimed).not.toBeNull();
    expect(claimed!.claimedBy).toBe('inst-owner-1');
    expect(claimed!.attempts).toBe(1);

    // 6. recordLiveOrderResult (filled)
    const recRes = await store.recordLiveOrderResult({
      venue: 'demo',
      clientId,
      owner: 'inst-owner-1',
      now: 1_000_300,
      patch: {
        status: 'filled',
        executedQty: 1,
        avgPrice: 300,
        venueOrderId: 887766,
      },
    });
    expect(recRes).toBe(true);

    // 7. transitionLiveTrade to entering, open, protected, closing
    const toEntering = await store.transitionLiveTrade({
      venue: 'demo',
      tradeId,
      from: ['planned'],
      patch: { phase: 'entering' },
      now: 1_000_400,
    });
    expect(toEntering?.phase).toBe('entering');

    const toOpen = await store.transitionLiveTrade({
      venue: 'demo',
      tradeId,
      from: ['entering'],
      patch: {
        phase: 'open',
        entry: { qty: 1, avgPrice: 300, t: 1_000_300 },
      },
      now: 1_000_500,
    });
    expect(toOpen?.phase).toBe('open');

    const toProtected = await store.transitionLiveTrade({
      venue: 'demo',
      tradeId,
      from: ['open'],
      patch: {
        phase: 'protected',
        stop: {
          clientAlgoId: `ls0-${hex}`,
          algoId: 1000000296245676,
          triggerPrice: 290,
          qty: 1,
          seq: 0,
          confirmedAt: 1_000_600,
        },
      },
      now: 1_000_600,
    });
    expect(toProtected?.phase).toBe('protected');

    const toClosing = await store.transitionLiveTrade({
      venue: 'demo',
      tradeId,
      from: ['protected'],
      patch: {
        phase: 'closing',
        closeCause: 'paper_exit',
        closeStartedAt: 1_000_700,
      },
      now: 1_000_700,
    });
    expect(toClosing?.phase).toBe('closing');

    // 8. nextLiveCloseSeq and the move to closed
    const seq = await store.nextLiveCloseSeq({ venue: 'demo', now: 1_000_800 });
    expect(seq).toBe(1);

    const toClosed = await store.transitionLiveTrade({
      venue: 'demo',
      tradeId,
      from: ['closing'],
      patch: {
        phase: 'closed',
        closeSeq: seq,
        flatAt: 1_000_800,
      },
      now: 1_000_800,
    });
    expect(toClosed?.phase).toBe('closed');
    expect(toClosed?.closeSeq).toBe(1);
    expect(toClosed?.flatAt).toBe(1_000_800);

    // 9. listLiveTradesWithoutResult has it
    const withoutResult = await store.listLiveTradesWithoutResult('demo');
    expect(withoutResult.map((t) => t.tradeId)).toContain(tradeId);

    // 10. writeLiveTradeResult
    const resultObj: LiveTradeResult = {
      pnl: 10,
      commission: 1,
      funding: 0.5,
      net: 9.5,
      fills: 2,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: 1_000_900,
    };
    const wroteRes = await store.writeLiveTradeResult({
      venue: 'demo',
      tradeId,
      result: resultObj,
      now: 1_000_900,
    });
    expect(wroteRes).toBe(true);

    // 11. listFinishedLiveTrades has it with the result
    const finished = await store.listFinishedLiveTrades('demo', 10);
    expect(finished).toHaveLength(1);
    expect(finished[0].tradeId).toBe(tradeId);
    expect(finished[0].result).toEqual(resultObj);

    // 12. getLiveState shows closeSeqCounter: 1
    const liveState = await store.getLiveState('demo');
    expect(liveState.closeSeqCounter).toBe(1);

    // 13. countLiveEntriesSent counts the one entry
    const entriesSent = await store.countLiveEntriesSent({
      venue: 'demo',
      fromMs: 0,
      toMs: 2_000_000,
    });
    expect(entriesSent).toBe(1);

    // 14. existingLiveTradeIds answers the id
    const knownIds = await store.existingLiveTradeIds('demo', [tradeId, randomUUID()]);
    expect(knownIds).toEqual([tradeId]);

    // 15. haltLive sets the halt
    const haltRes = await store.haltLive({
      venue: 'demo',
      reason: 'operator',
      now: 1_001_000,
    });
    expect(haltRes).toBe(true);
    const haltedState = await store.getLiveState('demo');
    expect(haltedState.halted).toBe(true);
    expect(haltedState.haltReason).toBe('operator');

    // 16. recordLiveReconcile, setLiveNaked and markLiveFlattenHandled each change the state row
    const finding: LiveFinding = {
      kind: 'unexpected_order',
      symbol: 'BNBUSDT',
      detail: 'extra order found',
    };
    await store.recordLiveReconcile({
      venue: 'demo',
      now: 1_002_000,
      ok: false,
      findings: [finding],
    });
    const stateAfterReconcile = await store.getLiveState('demo');
    expect(stateAfterReconcile.lastReconcileAt).toBe(1_002_000);
    expect(stateAfterReconcile.lastReconcileOk).toBe(false);
    expect(stateAfterReconcile.lastFindings).toEqual([finding]);

    await store.setLiveNaked({
      venue: 'demo',
      symbols: ['ETHUSDT', 'BNBUSDT'],
      now: 1_003_000,
    });
    const stateAfterNaked = await store.getLiveState('demo');
    expect(stateAfterNaked.nakedSymbols).toEqual(['BNBUSDT', 'ETHUSDT']);

    await requestLiveFlatten({
      venue: 'demo',
      caller: 'operator',
      now: 1_004_000,
    });
    const flattenHandled = await store.markLiveFlattenHandled({
      venue: 'demo',
      requestedAt: 1_004_000,
      result: 'done',
      now: 1_005_000,
    });
    expect(flattenHandled).toBe(true);
    const stateAfterFlatten = await store.getLiveState('demo');
    expect(stateAfterFlatten.flattenRequestedAt).toBe(1_004_000);
    expect(stateAfterFlatten.flattenHandledAt).toBe(1_005_000);
    expect(stateAfterFlatten.flattenResult).toBe('done');
  });

  it('11. the table of moves the test fake holds is the real store\'s', () => {
    expect(FAKE_PHASE_MOVES).toEqual(LIVE_PHASE_MOVES);
  });

  it('12. paperPort lists the positions of the given books entered since a time, oldest first, and reads one by id', async () => {
    const paper = paperPort();
    const cut = 1_000_000;

    const makePaperPos = (
      id: string,
      book: TraderPositionRecord['book'],
      symbol: string,
      entryT: number
    ): TraderPositionRecord => ({
      positionId: id,
      book,
      engineVersion: 1,
      ruleId: `r-${book}`,
      symbol,
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: {
        timeStopAt: null,
        stopPrice: 90,
      },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    });

    const pos1 = makePaperPos('pos-t80d-1', 't80d', 'BTCUSDT', cut + 100);
    const pos2 = makePaperPos('pos-pc90d-1', 'pc90d', 'ETHUSDT', cut + 200);
    const pos3Old = makePaperPos('pos-t80d-old', 't80d', 'SOLUSDT', cut - 100);
    const pos4Control = makePaperPos('pos-ctrl-1', 'control', 'BNBUSDT', cut + 50);
    const pos5 = makePaperPos('pos-pc90d-2', 'pc90d', 'ADAUSDT', cut);

    await insertPosition(pos1);
    await insertPosition(pos2);
    await insertPosition(pos3Old);
    await insertPosition(pos4Control);
    await insertPosition(pos5);

    const listed = await paper.listPositionsEnteredSince(['t80d', 'pc90d'], cut);

    expect(listed.map((p) => p.positionId)).toEqual(['pos-pc90d-2', 'pos-t80d-1', 'pos-pc90d-1']);
    expect(listed.map((p) => p.entryT)).toEqual([cut, cut + 100, cut + 200]);

    const readPos1 = await paper.getPosition(pos1.positionId);
    expect(readPos1).toEqual(pos1);

    const missing = await paper.getPosition('pos-missing');
    expect(missing).toBeNull();
  });

  it('13. paperPort.entryDetail answers the signal bar and reason of the paper entry order, and nulls when there is none', async () => {
    const paper = paperPort();

    const makePaperPos = (id: string, symbol: string): TraderPositionRecord => ({
      positionId: id,
      book: 't80d',
      engineVersion: 1,
      ruleId: 'r-t80d',
      symbol,
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: 1_000_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: {
        timeStopAt: null,
        stopPrice: 90,
      },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    });

    const posWithOrder = makePaperPos('pos-with-ord', 'BTCUSDT');
    const posWithoutOrder = makePaperPos('pos-no-ord', 'ETHUSDT');

    await insertPosition(posWithOrder);
    await insertPosition(posWithoutOrder);

    await insertOrder({
      orderId: 'ord-entry-detail',
      book: posWithOrder.book,
      engineVersion: 1,
      ruleId: 'r-t80d',
      symbol: posWithOrder.symbol,
      side: 'buy',
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: 1,
      status: 'filled',
      positionId: posWithOrder.positionId,
      signalBarT: 995_000,
      replacesOrderId: null,
      reason: 'breakout confirmed',
      createdAt: 1_000_000,
      expiresAt: null,
      closedAt: 1_000_000,
      closeReason: 'filled',
    });

    // Two rows that must NOT be taken for it: the exit order of the same position (newer, so it is
    // listed first), and the entry order of another position on the same coin.
    await insertOrder({
      orderId: 'ord-exit-same-pos',
      book: posWithOrder.book,
      engineVersion: 1,
      ruleId: 'r-t80d',
      symbol: posWithOrder.symbol,
      side: 'sell',
      type: 'market',
      role: 'exit',
      limitPrice: null,
      qty: 1,
      status: 'filled',
      positionId: posWithOrder.positionId,
      signalBarT: 999_999,
      replacesOrderId: null,
      reason: 'the exit, not the entry',
      createdAt: 1_000_900,
      expiresAt: null,
      closedAt: 1_000_900,
      closeReason: 'filled',
    });
    await insertOrder({
      orderId: 'ord-entry-other-pos',
      book: posWithOrder.book,
      engineVersion: 1,
      ruleId: 'r-t80d',
      symbol: posWithOrder.symbol,
      side: 'buy',
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: 1,
      status: 'filled',
      positionId: 'another-position',
      signalBarT: 111_111,
      replacesOrderId: null,
      reason: 'the entry of another position',
      createdAt: 1_000_950,
      expiresAt: null,
      closedAt: 1_000_950,
      closeReason: 'filled',
    });

    const detailWith = await paper.entryDetail(posWithOrder);
    expect(detailWith).toEqual({
      signalBarT: 995_000,
      reason: 'breakout confirmed',
    });

    const detailWithout = await paper.entryDetail(posWithoutOrder);
    expect(detailWithout).toEqual({
      signalBarT: null,
      reason: null,
    });
  });

  it('14. reviewer: a book with as many positions as one read holds is refused, never cut short', async () => {
    const paper = paperPort();
    const rows = Array.from({ length: MAX_LIST_LIMIT }, (_, i) => ({
      positionId: `bulk-${String(i).padStart(5, '0')}`,
      book: 't80d',
      engineVersion: 1,
      ruleId: 'r-t80d',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: 2_000_000 + i,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: 90 },
      status: 'closed',
      exitPrice: 101,
      exitT: 2_500_000 + i,
      exitReason: 'time stop',
      fees: 0,
      funding: 0,
      realisedPnl: 1,
    }));
    await TraderPosition.collection.insertMany(rows);
    await expect(paper.listPositionsEnteredSince(['t80d'], 2_000_000)).rejects.toThrow(RangeError);
    // One row fewer is a whole list.
    await TraderPosition.collection.deleteOne({ positionId: 'bulk-00000' });
    const list = await paper.listPositionsEnteredSince(['t80d'], 2_000_000);
    expect(list).toHaveLength(MAX_LIST_LIMIT - 1);
    expect(list[0].entryT).toBeLessThan(list[list.length - 1].entryT);
  });
});
