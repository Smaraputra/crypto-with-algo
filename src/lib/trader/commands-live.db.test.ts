// @vitest-environment node
import { randomUUID } from 'node:crypto';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { ensureTraderIndexes, listAudit } from '@/lib/trader/store';
import { ensureDemoIndexes } from '@/lib/trader/demo/store';
import { ensureSignalIndexes } from '@/lib/trader/signals/store';
import {
  ensureLiveStateIndexes,
  getLiveState,
  haltLive,
  nextLiveCloseSeq,
} from '@/lib/trader/live/state-store';
import {
  ensureLiveTradeIndexes,
  insertLiveTrade,
  transitionLiveTrade,
  writeLiveTradeResult,
} from '@/lib/trader/live/trade-store';
import {
  claimLiveSend,
  ensureLiveOrderIndexes,
  insertLiveOrder,
  recordLiveOrderResult,
} from '@/lib/trader/live/order-store';
import { defaultLiveState, type LiveOrderRecord, type LiveTradeRecord, type LiveTradeResult } from '@/lib/trader/live/types';
import type { LiveTradeFigures } from '@/lib/trader/live/figures';
import { scorePerpBars } from '@/lib/trader/perp-score';
import {
  CliOnlyCommandError,
  runTraderCommand,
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
  await ensureLiveStateIndexes();
  await ensureLiveTradeIndexes();
  await ensureLiveOrderIndexes();
});

describe('live commands db integration', () => {
  const fixedNow = 1763208000000;
  const deps: TraderCliDeps = {
    now: () => fixedNow,
    fetchTop: async () => null,
    scoreBars: scorePerpBars,
  };

  it("5. live reports each venue's state, active trades, summary, finished trades and open orders", async () => {
    const idPlanned = randomUUID();
    const plannedTrade: LiveTradeRecord = {
      venue: 'demo',
      tradeId: idPlanned,
      book: 't80d',
      ruleId: 'r-t80d-v1',
      engineVersion: 1,
      symbol: 'BTCUSDT',
      side: 'long',
      paper: {
        entryPrice: 50000,
        entryT: 1000,
        qty: 1,
        stopPrice: 49000,
        signalBarT: 990,
        reason: 'test signal',
      },
      active: true,
      phase: 'planned',
      endReason: null,
      plan: {
        touch: 50000,
        stopPrice: 49000,
        stopDistance: 1000,
        buffer: 1,
        required: 10,
        mmr: 0.05,
        bracketMaxLeverage: 20,
        bracketNotionalCap: 50000,
        leverage: 10,
        availableBalance: 1000,
        marginInUse: 0,
        sizingBalance: 1000,
        baseMargin: 100,
        recoveryNotional: 0,
        margin: 100,
        capped: false,
        notional: 50000,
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
      createdAt: 1000,
      updatedAt: 1000,
    };
    await insertLiveTrade(plannedTrade);

    const idClosed1 = randomUUID();
    const tradeToClose1: LiveTradeRecord = {
      ...plannedTrade,
      tradeId: idClosed1,
      symbol: 'ETHUSDT',
      paper: {
        ...plannedTrade.paper,
        entryPrice: 3000,
        stopPrice: 2900,
      },
    };
    await insertLiveTrade(tradeToClose1);
    await transitionLiveTrade({ venue: 'demo', tradeId: idClosed1, from: ['planned'], patch: { phase: 'entering' }, now: 1100 });
    await transitionLiveTrade({ venue: 'demo', tradeId: idClosed1, from: ['entering'], patch: { phase: 'open' }, now: 1200 });
    await transitionLiveTrade({ venue: 'demo', tradeId: idClosed1, from: ['open'], patch: { phase: 'closing' }, now: 1300 });
    const closeSeq1 = await nextLiveCloseSeq({ venue: 'demo', now: 1400 });
    await transitionLiveTrade({
      venue: 'demo',
      tradeId: idClosed1,
      from: ['closing'],
      patch: { phase: 'closed', closeSeq: closeSeq1, flatAt: 1400, closeCause: 'stop_fired' },
      now: 1400,
    });
    const result1: LiveTradeResult = {
      pnl: 15,
      commission: 2,
      funding: 0.5,
      net: 13.5,
      fills: 2,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: 1500,
    };
    await writeLiveTradeResult({ venue: 'demo', tradeId: idClosed1, result: result1, now: 1500 });

    const idClosed2 = randomUUID();
    const tradeToClose2: LiveTradeRecord = {
      ...plannedTrade,
      tradeId: idClosed2,
      symbol: 'SOLUSDT',
      paper: {
        ...plannedTrade.paper,
        entryPrice: 150,
        stopPrice: 140,
      },
    };
    await insertLiveTrade(tradeToClose2);
    await transitionLiveTrade({ venue: 'demo', tradeId: idClosed2, from: ['planned'], patch: { phase: 'entering' }, now: 1510 });
    await transitionLiveTrade({ venue: 'demo', tradeId: idClosed2, from: ['entering'], patch: { phase: 'open' }, now: 1520 });
    await transitionLiveTrade({ venue: 'demo', tradeId: idClosed2, from: ['open'], patch: { phase: 'closing' }, now: 1530 });
    const closeSeq2 = await nextLiveCloseSeq({ venue: 'demo', now: 1600 });
    await transitionLiveTrade({
      venue: 'demo',
      tradeId: idClosed2,
      from: ['closing'],
      patch: { phase: 'closed', closeSeq: closeSeq2, flatAt: 1600, closeCause: 'paper_exit' },
      now: 1600,
    });
    const result2: LiveTradeResult = {
      pnl: 6,
      commission: 1,
      funding: 0,
      net: 5,
      fills: 1,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: 1650,
    };
    await writeLiveTradeResult({ venue: 'demo', tradeId: idClosed2, result: result2, now: 1650 });

    const pendingOrder: LiveOrderRecord = {
      venue: 'demo',
      clientId: 'le-ord-pending-1',
      tradeId: idPlanned,
      kind: 'entry',
      symbol: 'BTCUSDT',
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
      createdAt: 1000,
      updatedAt: 1000,
    };
    await insertLiveOrder(pendingOrder);
    await insertLiveOrder({
      ...pendingOrder,
      clientId: 'lx1-ord-exit-1',
      tradeId: idClosed1,
      kind: 'exit',
      side: 'sell',
      reduceOnly: true,
    });
    await claimLiveSend({ venue: 'demo', clientId: 'lx1-ord-exit-1', owner: 'test-owner', now: 1300, claimStaleMs: 5000 });
    await recordLiveOrderResult({
      venue: 'demo',
      clientId: 'lx1-ord-exit-1',
      owner: 'test-owner',
      now: 1310,
      patch: { status: 'filled', venueStatus: 'FILLED', venueOrderId: 777, executedQty: 1, avgPrice: 3100 },
    });

    type LiveAnswer = {
      venues: Array<{
        venue: string;
        state: unknown;
        active: LiveTradeRecord[];
        summary: { closed: number; net: number };
        finished: LiveTradeRecord[];
        openOrders: LiveOrderRecord[];
        activeFigures: Record<string, LiveTradeFigures>;
        finishedFigures: Record<string, LiveTradeFigures>;
        summaryWindow: { finishedRead: number; cap: number };
      }>;
      note: string;
    };

    const fullRes = (await runTraderCommand(
      { command: { name: 'live' }, caller: 'cli-user' },
      deps,
      'cli'
    )) as LiveAnswer;

    expect(fullRes.note).toBe(
      'the venue demo is the DEMO venue, whose order book is not the live one. Nothing here validates a rule.'
    );
    expect(fullRes.venues).toHaveLength(2);
    expect(fullRes.venues[0].venue).toBe('demo');
    expect(fullRes.venues[1].venue).toBe('live');

    const demoEntry = fullRes.venues[0];
    expect(demoEntry.state).toEqual(await getLiveState('demo'));
    expect(demoEntry.active).toHaveLength(1);
    expect(demoEntry.active[0].tradeId).toBe(idPlanned);
    expect(demoEntry.summary.closed).toBe(2);
    expect(demoEntry.summary.net).toBe(18.5);
    expect(demoEntry.finished).toHaveLength(2);
    expect(demoEntry.openOrders).toHaveLength(1);
    expect(demoEntry.openOrders[0].clientId).toBe('le-ord-pending-1');
    expect(Object.keys(demoEntry.activeFigures)).toEqual([idPlanned]);
    expect(demoEntry.activeFigures[idPlanned].leverage).toBe(10);
    expect(demoEntry.activeFigures[idPlanned].leverageBasis).toBe('planned');
    expect(demoEntry.activeFigures[idPlanned].margin).toBe(100);
    expect(demoEntry.activeFigures[idPlanned].marginBasis).toBe('sized');
    expect(Object.keys(demoEntry.finishedFigures).sort()).toEqual([idClosed1, idClosed2].sort());
    expect(demoEntry.finishedFigures[idClosed1].exitPrice).toBe(3100);
    expect(demoEntry.finishedFigures[idClosed1].netUsdt).toBe(13.5);
    expect(demoEntry.finishedFigures[idClosed1].venueStopFirst).toBe(true);
    expect(demoEntry.finishedFigures[idClosed2].exitPrice).toBeNull();
    expect(demoEntry.finishedFigures[idClosed2].venueStopFirst).toBe(false);
    expect(demoEntry.summaryWindow).toEqual({ finishedRead: 2, cap: 200 });

    const liveEntry = fullRes.venues[1];
    expect(liveEntry.state).toEqual(defaultLiveState('live'));
    expect(liveEntry.active).toEqual([]);
    expect(liveEntry.summary.closed).toBe(0);
    expect(liveEntry.finished).toEqual([]);
    expect(liveEntry.openOrders).toEqual([]);
    expect(liveEntry.activeFigures).toEqual({});
    expect(liveEntry.finishedFigures).toEqual({});
    expect(liveEntry.summaryWindow).toEqual({ finishedRead: 0, cap: 200 });

    const singleRes = (await runTraderCommand(
      { command: { name: 'live', venue: 'demo' }, caller: 'cli-user' },
      deps,
      'cli'
    )) as LiveAnswer;
    expect(singleRes.venues).toHaveLength(1);
    expect(singleRes.venues[0].venue).toBe('demo');

    const cutRes = (await runTraderCommand(
      { command: { name: 'live', venue: 'demo', limit: 1 }, caller: 'cli-user' },
      deps,
      'cli'
    )) as LiveAnswer;
    expect(cutRes.venues).toHaveLength(1);
    expect(cutRes.venues[0].finished).toHaveLength(1);
    expect(cutRes.venues[0].summary.closed).toBe(2);
    expect(Object.keys(cutRes.venues[0].finishedFigures)).toHaveLength(1);
    expect(cutRes.venues[0].summaryWindow).toEqual({ finishedRead: 2, cap: 200 });
  });

  it('6. live-halt without a venue halts both venues, with a venue only that one, and a second halt changes nothing', async () => {
    type LiveHaltAnswer = {
      venues: Array<{
        venue: string;
        changed: boolean;
        state: { halted: boolean; haltReason: string; haltedAt: number };
      }>;
    };

    const resAll = (await runTraderCommand(
      { command: { name: 'live-halt' }, caller: 'admin' },
      deps,
      'api'
    )) as LiveHaltAnswer;

    expect(resAll.venues).toHaveLength(2);
    expect(resAll.venues[0].venue).toBe('demo');
    expect(resAll.venues[0].changed).toBe(true);
    expect(resAll.venues[0].state.halted).toBe(true);
    expect(resAll.venues[0].state.haltReason).toBe('operator');
    expect(resAll.venues[1].venue).toBe('live');
    expect(resAll.venues[1].changed).toBe(true);
    expect(resAll.venues[1].state.halted).toBe(true);
    expect(resAll.venues[1].state.haltReason).toBe('operator');

    const demoState = await getLiveState('demo');
    const liveState = await getLiveState('live');
    expect(demoState.halted).toBe(true);
    expect(demoState.haltReason).toBe('operator');
    expect(liveState.halted).toBe(true);
    expect(liveState.haltReason).toBe('operator');

    // Fresh database for venue: demo test
    await mongoose.connection.db?.dropDatabase();
    await ensureLiveStateIndexes();

    const resSingle = (await runTraderCommand(
      { command: { name: 'live-halt', venue: 'demo' }, caller: 'admin' },
      deps,
      'api'
    )) as LiveHaltAnswer;

    expect(resSingle.venues).toHaveLength(1);
    expect(resSingle.venues[0].venue).toBe('demo');
    expect(resSingle.venues[0].changed).toBe(true);
    expect(resSingle.venues[0].state.halted).toBe(true);

    const demoStateOnly = await getLiveState('demo');
    const liveStateUntouched = await getLiveState('live');
    expect(demoStateOnly.halted).toBe(true);
    expect(demoStateOnly.haltReason).toBe('operator');
    expect(demoStateOnly.haltedAt).toBe(fixedNow);
    expect(liveStateUntouched.halted).toBe(false);

    // Repeat halt with moved clock
    const depsLater: TraderCliDeps = {
      ...deps,
      now: () => fixedNow + 5000,
    };
    const resRepeat = (await runTraderCommand(
      { command: { name: 'live-halt', venue: 'demo' }, caller: 'admin' },
      depsLater,
      'api'
    )) as LiveHaltAnswer;

    expect(resRepeat.venues[0].changed).toBe(false);
    expect(resRepeat.venues[0].state.halted).toBe(true);
    expect(resRepeat.venues[0].state.haltedAt).toBe(fixedNow);
  });

  it('7. live-flatten halts with the reason flatten and then records the request, on its venue only', async () => {
    type LiveFlattenAnswer = {
      venue: string;
      haltChanged: boolean;
      state: {
        halted: boolean;
        haltReason: string;
        haltedAt: number;
        flattenRequestedAt: number | null;
        flattenRequestedBy: string | null;
        flattenHandledAt: number | null;
      };
    };

    const res = (await runTraderCommand(
      { command: { name: 'live-flatten', venue: 'demo' }, caller: 'flat-admin' },
      deps,
      'api'
    )) as LiveFlattenAnswer;

    expect(res.venue).toBe('demo');
    expect(res.haltChanged).toBe(true);
    expect(res.state.halted).toBe(true);
    expect(res.state.haltReason).toBe('flatten');
    expect(res.state.flattenRequestedAt).toBe(fixedNow);
    expect(res.state.flattenRequestedBy).toBe('flat-admin');
    expect(res.state.flattenHandledAt).toBeNull();

    const liveState = await getLiveState('live');
    expect(liveState.halted).toBe(false);
    expect(liveState.flattenRequestedAt).toBeNull();

    // When the venue was already halted as operator
    await mongoose.connection.db?.dropDatabase();
    await ensureLiveStateIndexes();
    await haltLive({ venue: 'demo', reason: 'operator', now: fixedNow });

    const depsLater: TraderCliDeps = {
      ...deps,
      now: () => fixedNow + 3000,
    };
    const resAlreadyHalted = (await runTraderCommand(
      { command: { name: 'live-flatten', venue: 'demo' }, caller: 'second-admin' },
      depsLater,
      'api'
    )) as LiveFlattenAnswer;

    expect(resAlreadyHalted.haltChanged).toBe(false);
    expect(resAlreadyHalted.state.haltReason).toBe('operator');
    expect(resAlreadyHalted.state.haltedAt).toBe(fixedNow);
    expect(resAlreadyHalted.state.flattenRequestedAt).toBe(fixedNow + 3000);
    expect(resAlreadyHalted.state.flattenRequestedBy).toBe('second-admin');
  });

  it('8. live-unhalt clears the halt of its venue, records the caller, and is refused over HTTP before any write', async () => {
    await haltLive({ venue: 'demo', reason: 'operator', now: fixedNow });
    await haltLive({ venue: 'live', reason: 'operator', now: fixedNow });

    const auditCountBefore = (await listAudit()).length;

    await expect(
      runTraderCommand(
        { command: { name: 'live-unhalt', venue: 'demo' }, caller: 'http-caller' },
        deps,
        'api'
      )
    ).rejects.toThrow(CliOnlyCommandError);

    const demoStillHalted = await getLiveState('demo');
    const liveStillHalted = await getLiveState('live');
    expect(demoStillHalted.halted).toBe(true);
    expect(liveStillHalted.halted).toBe(true);
    expect((await listAudit()).length).toBe(auditCountBefore);

    type LiveUnhaltAnswer = {
      venue: string;
      halted: boolean;
      changedBy: string;
    };
    const unhaltRes = (await runTraderCommand(
      { command: { name: 'live-unhalt', venue: 'demo' }, caller: 'cli-operator' },
      deps,
      'cli'
    )) as LiveUnhaltAnswer;

    expect(unhaltRes.halted).toBe(false);
    expect(unhaltRes.changedBy).toBe('cli-operator');

    const demoAfter = await getLiveState('demo');
    const liveAfter = await getLiveState('live');
    expect(demoAfter.halted).toBe(false);
    expect(demoAfter.changedBy).toBe('cli-operator');
    expect(liveAfter.halted).toBe(true);
  });

  it('9. each live control writes its audit row like the demo controls', async () => {
    // live-halt with api
    await runTraderCommand(
      { command: { name: 'live-halt' }, caller: 'halt-caller' },
      deps,
      'api'
    );
    const auditAfterHalt = await listAudit();
    const haltKinds = auditAfterHalt.map((a) => a.kind);
    expect(haltKinds).toContain('api_call');
    expect(haltKinds).toContain('live_halt');
    const haltRow = auditAfterHalt.find((a) => a.kind === 'live_halt');
    expect(haltRow?.detail).toEqual({
      command: 'live-halt',
      args: {},
      via: 'api',
    });
    expect(haltRow?.caller).toBe('halt-caller');

    // live-flatten with api
    await runTraderCommand(
      { command: { name: 'live-flatten', venue: 'demo' }, caller: 'flat-caller' },
      deps,
      'api'
    );
    const auditAfterFlat = await listAudit();
    const flatKinds = auditAfterFlat.map((a) => a.kind);
    expect(flatKinds).toContain('live_flatten');
    const flatRow = auditAfterFlat.find((a) => a.kind === 'live_flatten');
    expect(flatRow?.detail).toEqual({
      command: 'live-flatten',
      args: { venue: 'demo' },
      via: 'api',
    });
    expect(flatRow?.caller).toBe('flat-caller');

    // live-unhalt with cli
    await runTraderCommand(
      { command: { name: 'live-unhalt', venue: 'demo' }, caller: 'unhalt-caller' },
      deps,
      'cli'
    );
    const auditAfterUnhalt = await listAudit();
    const unhaltKinds = auditAfterUnhalt.map((a) => a.kind);
    expect(unhaltKinds).toContain('cli_call');
    expect(unhaltKinds).toContain('live_unhalt');
    const unhaltRow = auditAfterUnhalt.find((a) => a.kind === 'live_unhalt');
    expect(unhaltRow?.detail).toEqual({
      command: 'live-unhalt',
      args: { venue: 'demo' },
      via: 'cli',
    });
    expect(unhaltRow?.caller).toBe('unhalt-caller');
  });
});
