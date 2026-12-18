// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { VenueSnapshot } from './ports';
import { FakeTradeStore, FakeTradeVenue, FakeVenueError } from './test-support';
import { TRADE_CONFIG_DEFAULTS, newOrderRow, ordersOfKind, type TradeDeps } from './trade-common';
import type { LiveOrderRecord, LiveTradeRecord } from './types';
import { closeTrade, readTradeResult, watchTrade } from './trade-close';

const TRADE_ID = '0f8fad5b-d9cb-469f-a165-70867728950e';
const ENTRY_CLIENT_ORDER_ID = 'le-0f8fad5bd9cb469fa16570867728950e';
const STOP_CLIENT_ALGO_ID = 'ls0-0f8fad5bd9cb469fa16570867728950e';

async function held() {
  const store = new FakeTradeStore();
  const venue = new FakeTradeVenue('demo');
  let clock = 1_000_000;
  venue.time = clock;
  venue.setQuote('BNBUSDT', 99.99, 100);

  const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
  const deps: TradeDeps = {
    venue,
    store,
    owner: 'instance-a1',
    now: () => clock,
    config: { ...TRADE_CONFIG_DEFAULTS },
    log: (event, data) => logs.push({ event, data }),
    stepOf: () => 0.01,
    flatSeenAt: new Map(),
  };

  const entryOrder = await venue.marketOrder({
    symbol: 'BNBUSDT',
    side: 'BUY',
    quantity: 2.8,
    reduceOnly: false,
    clientOrderId: ENTRY_CLIENT_ORDER_ID,
  });

  const stopOrder = await venue.stopMarketOrder({
    symbol: 'BNBUSDT',
    side: 'SELL',
    triggerPrice: 98,
    quantity: 2.8,
    clientAlgoId: STOP_CLIENT_ALGO_ID,
  });

  const entryRow: LiveOrderRecord = {
    venue: 'demo',
    clientId: ENTRY_CLIENT_ORDER_ID,
    tradeId: TRADE_ID,
    kind: 'entry',
    symbol: 'BNBUSDT',
    side: 'buy',
    qty: 2.8,
    reduceOnly: false,
    triggerPrice: null,
    status: 'filled',
    reason: null,
    venueCode: null,
    venueOrderId: entryOrder.orderId,
    triggeredOrderId: null,
    venueStatus: 'FILLED',
    executedQty: 2.8,
    avgPrice: 100,
    venueBid: 99.99,
    venueAsk: 100,
    attempts: 1,
    claimedBy: 'instance-a1',
    claimedAt: 1_000_000,
    sentAt: 1_000_000,
    venueT: 1_000_000,
    createdAt: 1_000_000,
    updatedAt: 1_000_000,
  };
  store.putOrder(entryRow);

  const stopRow: LiveOrderRecord = {
    venue: 'demo',
    clientId: STOP_CLIENT_ALGO_ID,
    tradeId: TRADE_ID,
    kind: 'stop',
    symbol: 'BNBUSDT',
    side: 'sell',
    qty: 2.8,
    reduceOnly: true,
    triggerPrice: 98,
    status: 'working',
    reason: null,
    venueCode: null,
    venueOrderId: stopOrder.algoId,
    triggeredOrderId: null,
    venueStatus: 'NEW',
    executedQty: null,
    avgPrice: null,
    venueBid: null,
    venueAsk: null,
    attempts: 1,
    claimedBy: 'instance-a1',
    claimedAt: 1_000_000,
    sentAt: 1_000_000,
    venueT: null,
    createdAt: 1_000_000,
    updatedAt: 1_000_000,
  };
  store.putOrder(stopRow);

  const trade: LiveTradeRecord = {
    venue: 'demo',
    tradeId: TRADE_ID,
    book: 't80d',
    ruleId: 'rule-t80d',
    engineVersion: 1,
    symbol: 'BNBUSDT',
    side: 'long',
    paper: {
      entryPrice: 100,
      entryT: 1_000_000,
      qty: 2.8,
      stopPrice: 98,
      signalBarT: null,
      reason: null,
    },
    active: true,
    phase: 'protected',
    endReason: null,
    plan: {
      touch: 100,
      stopPrice: 98,
      stopDistance: 2,
      buffer: 0.01,
      required: 10,
      mmr: 0.005,
      bracketMaxLeverage: 50,
      bracketNotionalCap: 50_000,
      leverage: 28,
      availableBalance: 1000,
      marginInUse: 10,
      sizingBalance: 1000,
      baseMargin: 10,
      recoveryNotional: 0,
      margin: 10,
      capped: false,
      notional: 280,
      qty: 2.8,
    },
    recovery: null,
    leverageConfirmed: 28,
    leverageConfirmedAt: 1_000_000,
    entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
    stop: {
      clientAlgoId: STOP_CLIENT_ALGO_ID,
      algoId: stopOrder.algoId,
      triggerPrice: 98,
      qty: 2.8,
      seq: 0,
      confirmedAt: 1_000_000,
    },
    venueLiqPrice: null,
    closeCause: null,
    closeStartedAt: null,
    flatAt: null,
    closeSeq: null,
    result: null,
    createdAt: 1_000_000,
    updatedAt: 1_000_000,
  };
  store.putTrade(trade);

  const tick = (ms: number): VenueSnapshot => {
    clock += ms;
    venue.time = clock;
    return venue.snapshot();
  };

  return {
    store,
    venue,
    deps,
    trade,
    tick,
    logs,
    getClock: () => clock,
    setClock: (c: number) => {
      clock = c;
      venue.time = c;
    },
  };
}

describe('trade-close', () => {
  it('1. watchTrade: a held position with its stop on the venue needs nothing: no call at all', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap = tick(1000);
    const venueCallsBefore = venue.calls.length;
    const storeCallsBefore = Object.values(store.calls).reduce((a, b) => a + b, 0);

    const res = await watchTrade(deps, trade, snap, false);
    expect(res).toBe(trade);
    expect(venue.calls.length).toBe(venueCallsBefore);
    const storeCallsAfter = Object.values(store.calls).reduce((a, b) => a + b, 0);
    expect(storeCallsAfter).toBe(storeCallsBefore);
  });

  it('2. watchTrade and closeTrade: a snapshot not newer than the row says nothing', async () => {
    const { venue, store, deps, trade } = await held();
    const snap = venue.snapshot();
    expect(snap.t).toBe(trade.updatedAt);
    const venueCallsBefore = venue.calls.length;
    const storeCallsBefore = Object.values(store.calls).reduce((a, b) => a + b, 0);

    const resWatch = await watchTrade(deps, trade, snap, false);
    expect(resWatch).toBe(trade);
    expect(venue.calls.length).toBe(venueCallsBefore);
    expect(Object.values(store.calls).reduce((a, b) => a + b, 0)).toBe(storeCallsBefore);

    const closingTrade: LiveTradeRecord = { ...trade, phase: 'closing' };
    const resClose = await closeTrade(deps, closingTrade, snap);
    expect(resClose).toBe(closingTrade);
    expect(venue.calls.length).toBe(venueCallsBefore);
    expect(Object.values(store.calls).reduce((a, b) => a + b, 0)).toBe(storeCallsBefore);
  });

  it('3. watchTrade: the paper position closed: closing for paper_exit, and the stop is still on the venue', async () => {
    const { venue, store, deps, trade, tick, getClock } = await held();
    const snap = tick(1000);
    const res = await watchTrade(deps, trade, snap, true);
    expect(res.phase).toBe('closing');
    expect(res.closeCause).toBe('paper_exit');
    expect(res.closeStartedAt).toBe(getClock());
    expect(store.halted).toBeNull();
    expect(venue.snapshot().algoOrders.some((a) => a.clientAlgoId === trade.stop?.clientAlgoId)).toBe(true);
  });

  it('4. watchTrade: the venue\'s stop fired: closing for stop_fired, with the stop row filled from its fill', async () => {
    const { venue, store, deps, trade, tick } = await held();
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    const snap = tick(1000);
    const res = await watchTrade(deps, trade, snap, false);
    expect(res.phase).toBe('closing');
    expect(res.closeCause).toBe('stop_fired');
    expect(store.halted).toBeNull();

    const stopRow = await store.getLiveOrder(trade.venue, trade.stop!.clientAlgoId);
    expect(stopRow?.status).toBe('filled');
    expect(stopRow?.executedQty).toBe(2.8);
    expect(stopRow?.avgPrice).toBe(97.9);
    expect(stopRow?.triggeredOrderId).toBeTypeOf('number');
  });

  it('5. watchTrade: a stop that fired but whose fills cannot be read yet is waited for, not taken for a lost position', async () => {
    const { venue, store, deps, trade, tick } = await held();
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    venue.failNext('userTrades', new FakeVenueError('timeout', 'unknown'));
    const snap1 = tick(1000);
    const res1 = await watchTrade(deps, trade, snap1, false);
    expect(res1).toBe(trade);
    expect(res1.phase).toBe('protected');
    expect(store.halted).toBeNull();
    expect(venue.calls.some(([name]) => name === 'forceOrders')).toBe(false);

    const snap2 = tick(1000);
    const res2 = await watchTrade(deps, res1, snap2, false);
    expect(res2.phase).toBe('closing');
    expect(res2.closeCause).toBe('stop_fired');
  });

  it('6. watchTrade: a liquidation closes for liquidated and halts', async () => {
    const { venue, store, deps, trade, tick } = await held();
    venue.liquidate('BNBUSDT', 96.9);
    const snap = tick(1000);
    const res = await watchTrade(deps, trade, snap, false);
    expect(res.closeCause).toBe('liquidated');
    expect(store.halted).toBe('liquidated');
  });

  it('7. watchTrade: a position that someone else closed halts as position_mismatch only after the coin read flat for mismatchConfirmMs', async () => {
    const { venue, store, deps, trade, tick } = await held();
    await venue.marketOrder({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'someone-else-order',
    });
    // +1000 ms: the first flat read is recorded and waited through.
    const snap = tick(1000);
    const res = await watchTrade(deps, trade, snap, false);
    expect(res).toBe(trade);
    expect(store.halted).toBeNull();
    expect(deps.flatSeenAt.get(trade.tradeId)).toBeTypeOf('number');

    // +1000 ms after the first flat read: still waiting, nothing decided.
    const snapMid = tick(1000);
    const resMid = await watchTrade(deps, trade, snapMid, false);
    expect(resMid).toBe(trade);
    expect(store.halted).toBeNull();

    // +4000 ms after the first flat read: the position is called gone.
    const snapLate = tick(3000);
    const resLate = await watchTrade(deps, trade, snapLate, false);
    expect(resLate.phase).toBe('closing');
    expect(resLate.closeCause).toBe('flatten');
    expect(store.halted).toBe('position_mismatch');
    expect(deps.flatSeenAt.has(trade.tradeId)).toBe(false);

    const { venue: venue2, store: store2, deps: deps2, trade: trade2, tick: tick2 } = await held();
    await venue2.marketOrder({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'someone-else-order-2',
    });
    venue2.failNext('forceOrders', new FakeVenueError('timeout', 'unknown'));
    const snap2 = tick2(1000);
    const res2 = await watchTrade(deps2, trade2, snap2, false);
    expect(res2).toBe(trade2);
    expect(store2.halted).toBeNull();
  });

  it('7b. watchTrade: a stop that fired but still reports NEW does not halt, and closes stop_fired when the report lands (the false halt of 2026-11-27)', async () => {
    const { venue, store, deps, trade, tick } = await held();
    // The venue fills the stop but keeps reporting the algo NEW for a while.
    venue.lagAlgoFinish(STOP_CLIENT_ALGO_ID);
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    const snap = tick(1000);
    const res = await watchTrade(deps, trade, snap, false);
    expect(res).toBe(trade);
    expect(res.phase).toBe('protected');
    expect(store.halted).toBeNull();
    expect(deps.flatSeenAt.get(trade.tradeId)).toBeTypeOf('number');
    expect(venue.callCount('algoOrderByClientId')).toBeGreaterThan(0);

    // The report lands: the next read closes for stop_fired.
    venue.endAlgoLag(STOP_CLIENT_ALGO_ID);
    const snap2 = tick(1000);
    const res2 = await watchTrade(deps, trade, snap2, false);
    expect(res2.phase).toBe('closing');
    expect(res2.closeCause).toBe('stop_fired');
    expect(store.halted).toBeNull();
    expect(deps.flatSeenAt.has(trade.tradeId)).toBe(false);
  });

  it('7c. watchTrade: a coin held again restarts the flat wait', async () => {
    const { venue, store, deps, trade, tick } = await held();
    await venue.marketOrder({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'first-close',
    });
    await watchTrade(deps, trade, tick(1000), false);
    expect(deps.flatSeenAt.has(trade.tradeId)).toBe(true);

    // The position reads held again (the stop still rests, so nothing is decided for it).
    venue.seedPosition('BNBUSDT', 2.8, 99.5, 28);
    const resHeld = await watchTrade(deps, trade, tick(1000), false);
    expect(resHeld).toBe(trade);
    expect(deps.flatSeenAt.has(trade.tradeId)).toBe(false);

    // Flat again 4000 ms after the first flat read: the wait runs from THIS read, not from the
    // first one, so this read decides nothing.
    await venue.marketOrder({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'second-close',
    });
    const resWait = await watchTrade(deps, trade, tick(3000), false);
    expect(resWait).toBe(trade);
    expect(store.halted).toBeNull();

    const resLate = await watchTrade(deps, trade, tick(4000), false);
    expect(resLate.closeCause).toBe('flatten');
    expect(store.halted).toBe('position_mismatch');
  });

  it('7d. watchTrade: an empty flat memory (a restart) restarts the wait', async () => {
    const { venue, store, deps, trade, tick } = await held();
    await venue.marketOrder({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'someone-else-order',
    });
    await watchTrade(deps, trade, tick(1000), false);
    expect(deps.flatSeenAt.has(trade.tradeId)).toBe(true);

    deps.flatSeenAt = new Map();
    // 4500 ms after the ORIGINAL first flat read, but the memory is empty: the wait restarts here.
    const resWait = await watchTrade(deps, trade, tick(4500), false);
    expect(resWait).toBe(trade);
    expect(store.halted).toBeNull();

    const resLate = await watchTrade(deps, trade, tick(4000), false);
    expect(resLate.closeCause).toBe('flatten');
    expect(store.halted).toBe('position_mismatch');
  });

  it('7e. watchTrade: the flat wait ends at exactly mismatchConfirmMs', async () => {
    const { venue, store, deps, trade, tick } = await held();
    await venue.marketOrder({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'someone-else-order',
    });
    await watchTrade(deps, trade, tick(1000), false);

    // 3,999 ms after the first flat read: still waiting.
    const res3999 = await watchTrade(deps, trade, tick(3999), false);
    expect(res3999).toBe(trade);
    expect(store.halted).toBeNull();

    // 4,000 ms: the position is called gone.
    const res4000 = await watchTrade(deps, trade, tick(1), false);
    expect(res4000.closeCause).toBe('flatten');
    expect(store.halted).toBe('position_mismatch');
    expect(deps.flatSeenAt.has(trade.tradeId)).toBe(false);
  });

  it('7f. watchTrade: the flat wait runs on snapshot times: stamped at the first read\'s end, ended at a deciding read\'s start', async () => {
    const { venue, store, deps, trade, tick, setClock } = await held();
    await venue.marketOrder({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'someone-else-order',
    });
    // A slow first flat read: it started at t and ended 3 s later. The stamp is its end, and
    // deps.now() running far ahead (the rest of a slow pass) must not move it.
    const snapFirst = tick(1000);
    const first: VenueSnapshot = { ...snapFirst, readT: snapFirst.t + 3000 };
    setClock(snapFirst.t + 60_000);
    const res = await watchTrade(deps, trade, first, false);
    expect(res).toBe(trade);
    expect(deps.flatSeenAt.get(trade.tradeId)).toBe(snapFirst.t + 3000);

    // The deciding reads are measured on their own start times: 3,999 ms after the first read
    // ended still waits, 4,000 ms decides.
    const snapMid: VenueSnapshot = { ...venue.snapshot(), t: first.readT + 3999, readT: first.readT + 3999 };
    const resMid = await watchTrade(deps, trade, snapMid, false);
    expect(resMid).toBe(trade);
    expect(store.halted).toBeNull();

    const snapLate: VenueSnapshot = { ...venue.snapshot(), t: first.readT + 4000, readT: first.readT + 4000 };
    const resLate = await watchTrade(deps, trade, snapLate, false);
    expect(resLate.closeCause).toBe('flatten');
    expect(store.halted).toBe('position_mismatch');
    expect(deps.flatSeenAt.has(trade.tradeId)).toBe(false);
  });

  it('8. watchTrade: a stop that was cancelled while the position is held sends the trade back to open, so that the next stop is placed', async () => {
    const { venue, store, deps, trade, tick, logs } = await held();
    const stopOrder = venue.algosOf('BNBUSDT')[0];
    await venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: stopOrder.algoId });
    const marketOrderCountBefore = venue.callCount('marketOrder');
    const stopMarketOrderCountBefore = venue.callCount('stopMarketOrder');

    const snap = tick(1000);
    const res = await watchTrade(deps, trade, snap, false);
    expect(res.phase).toBe('open');
    expect(res.stop).toBeNull();
    const stopRow = await store.getLiveOrder(trade.venue, trade.stop!.clientAlgoId);
    expect(stopRow?.status).toBe('cancelled');
    expect(logs.some((l) => l.event === 'live_stop_lost')).toBe(true);
    expect(store.halted).toBeNull();
    expect(venue.callCount('marketOrder')).toBe(marketOrderCountBefore);
    expect(venue.callCount('stopMarketOrder')).toBe(stopMarketOrderCountBefore);
  });

  it('9. watchTrade: a position that cannot be read, and a protected row without a stop', async () => {
    const { venue, store, deps, trade, tick } = await held();
    tick(1000);
    const snapTwoPositions: VenueSnapshot = {
      t: venue.time,
      readT: venue.time,
      positions: [
        { symbol: 'BNBUSDT', positionAmt: 2.8, entryPrice: 100, liquidationPrice: 50 },
        { symbol: 'BNBUSDT', positionAmt: -2.8, entryPrice: 100, liquidationPrice: 150 },
      ],
      openOrders: [],
      algoOrders: venue.algosOf('BNBUSDT'),
    };
    const venueCallsBefore = venue.calls.length;
    const storeCallsBefore = Object.values(store.calls).reduce((a, b) => a + b, 0);
    const res1 = await watchTrade(deps, trade, snapTwoPositions, false);
    expect(res1).toBe(trade);
    expect(venue.calls.length).toBe(venueCallsBefore);
    expect(Object.values(store.calls).reduce((a, b) => a + b, 0)).toBe(storeCallsBefore);

    const protectedWithoutStop: LiveTradeRecord = { ...trade, stop: null };
    store.putTrade(protectedWithoutStop);
    const res2 = await watchTrade(deps, protectedWithoutStop, tick(1000), false);
    expect(res2.phase).toBe('open');
  });

  it('10. closeTrade: the full close after a paper exit. Tick 1 sends ONE reduce-only exit and leaves the stop, tick 2 cancels the stop, tick 3 closes the trade', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, true);
    expect(closingTrade.phase).toBe('closing');
    expect(closingTrade.closeCause).toBe('paper_exit');

    // Tick 1
    const snap1 = tick(1000);
    const afterTick1 = await closeTrade(deps, closingTrade, snap1);
    expect(afterTick1.phase).toBe('closing');
    const marketOrders = venue.calls.filter(([name]) => name === 'marketOrder');
    expect(marketOrders.length).toBe(2);
    const exitCall = marketOrders[1][1] as {
      symbol: string;
      side: string;
      quantity: number;
      reduceOnly: boolean;
      clientOrderId: string;
    };
    expect(exitCall).toEqual({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'lx0-0f8fad5bd9cb469fa16570867728950e',
    });
    expect(venue.positionOf('BNBUSDT')).toBe(0);
    expect(venue.snapshot().algoOrders.some((a) => a.clientAlgoId === trade.stop!.clientAlgoId)).toBe(true);

    // Tick 2
    const snap2 = tick(1000);
    const afterTick2 = await closeTrade(deps, afterTick1, snap2);
    expect(afterTick2.phase).toBe('closing');
    expect(venue.callCount('cancelAlgoOrder')).toBe(1);
    const stopRow = await store.getLiveOrder(trade.venue, trade.stop!.clientAlgoId);
    expect(stopRow?.status).toBe('cancelled');

    // Tick 3
    const snap3 = tick(1000);
    const afterTick3 = await closeTrade(deps, afterTick2, snap3);
    expect(afterTick3.phase).toBe('closed');
    expect(afterTick3.active).toBe(false);
    expect(afterTick3.closeSeq).toBe(1);
    expect(afterTick3.flatAt).toBe(snap3.t);
    expect(venue.callCount('marketOrder')).toBe(2);
    expect(venue.callCount('cancelAlgoOrder')).toBe(1);
  });

  it('11. closeTrade: after the venue\'s stop fired nothing is sent: the trade closes once the coin is clean', async () => {
    const { venue, store, deps, trade, tick } = await held();
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, false);
    expect(closingTrade.phase).toBe('closing');
    expect(closingTrade.closeCause).toBe('stop_fired');

    const marketCountBefore = venue.callCount('marketOrder');
    const cancelCountBefore = venue.callCount('cancelAlgoOrder');

    let currentTrade = closingTrade;
    for (let i = 0; i < 2; i++) {
      const snap = tick(1000);
      currentTrade = await closeTrade(deps, currentTrade, snap);
      if (currentTrade.phase === 'closed') break;
    }
    expect(venue.callCount('marketOrder')).toBe(marketCountBefore);
    expect(venue.callCount('cancelAlgoOrder')).toBe(cancelCountBefore);
    expect(currentTrade.phase).toBe('closed');
    expect(currentTrade.closeSeq).toBe(1);
    const orderRows = await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    const exits = ordersOfKind(orderRows, 'exit');
    expect(exits.length).toBe(0);
  });

  it('12. closeTrade: an exit is never repeated on a snapshot older than its outcome', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, true);

    const snap1 = tick(1000);
    await closeTrade(deps, closingTrade, snap1);
    const marketOrderCount = venue.callCount('marketOrder');
    const orderRows1 = await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    const exitRows1 = ordersOfKind(orderRows1, 'exit');
    expect(exitRows1.length).toBe(1);

    await closeTrade(deps, closingTrade, snap1);
    expect(venue.callCount('marketOrder')).toBe(marketOrderCount);
    const orderRows2 = await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    const exitRows2 = ordersOfKind(orderRows2, 'exit');
    expect(exitRows2.length).toBe(1);
  });

  it('13. closeTrade: an exit of unknown outcome is asked about, never sent twice, and halts after unresolvedHaltMs', async () => {
    const { venue, store, deps, trade, tick, setClock } = await held();
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, true);

    venue.failNext('marketOrder', new FakeVenueError('timeout', 'unknown'));
    venue.orderByClientId = async () => {
      throw new FakeVenueError('query timeout', 'unknown');
    };

    const snap1 = tick(1000);
    await closeTrade(deps, closingTrade, snap1);
    const orderRows1 = await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    const exitRows1 = ordersOfKind(orderRows1, 'exit');
    expect(exitRows1.length).toBe(1);
    expect(exitRows1[0].status).toBe('unknown');
    const marketOrderCount = venue.callCount('marketOrder');

    const sentAt = exitRows1[0].sentAt!;
    setClock(sentAt + 119_000);
    const snap2 = venue.snapshot();
    await closeTrade(deps, closingTrade, snap2);
    expect(venue.callCount('marketOrder')).toBe(marketOrderCount);
    expect(store.halted).toBeNull();

    setClock(sentAt + 120_000);
    const snap3 = venue.snapshot();
    await closeTrade(deps, closingTrade, snap3);
    expect(store.halted).toBe('unresolved_order');
    const orderRows3 = await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    expect(ordersOfKind(orderRows3, 'exit').length).toBe(1);
    expect(venue.snapshot().algoOrders.some((a) => a.clientAlgoId === trade.stop!.clientAlgoId)).toBe(true);
  });

  it('14. closeTrade: an exit the venue client refuses to send uses up nothing: the same row is sent pass after pass, it halts when that lasts, and it closes the position once the client sends again', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, true);

    const realOrder = venue.marketOrder.bind(venue);
    let refuse = true;
    venue.marketOrder = async (args) => {
      if (refuse) {
        venue.calls.push(['marketOrder', args]);
        throw new FakeVenueError('paused', 'not_sent');
      }
      return realOrder(args);
    };

    // Ten passes, 1 s apart: ONE exit row, sent ten times, never final, no halt yet.
    for (let i = 0; i < 10; i++) {
      await closeTrade(deps, closingTrade, tick(1000));
    }
    let exits = ordersOfKind(await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId), 'exit');
    expect(exits).toHaveLength(1);
    expect(exits[0]).toMatchObject({ clientId: 'lx0-0f8fad5bd9cb469fa16570867728950e', status: 'pending', sentAt: null, attempts: 0, reason: 'not_sent' });
    expect(venue.callCount('marketOrder')).toBe(1 + 10);
    expect(store.halted).toBeNull();
    expect(venue.snapshot().algoOrders.some((a) => a.clientAlgoId === trade.stop!.clientAlgoId)).toBe(true);

    // 120 s after the close began it is worth a halt. The exit is still tried.
    const before = venue.callCount('marketOrder');
    await closeTrade(deps, closingTrade, tick(120_000));
    expect(store.halted).toBe('exit_failed');
    expect(venue.callCount('marketOrder')).toBe(before + 1);

    // The client sends again: the same row goes out and the position is closed.
    refuse = false;
    await closeTrade(deps, closingTrade, tick(1000));
    exits = ordersOfKind(await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId), 'exit');
    expect(exits).toHaveLength(1);
    expect(exits[0].attempts).toBe(1);
    expect(venue.positionOf('BNBUSDT')).toBe(0);
  });

  it('14b. closeTrade: exits the VENUE refused are counted: after three the follower halts, and it still tries again, spaced out, while the coin is held', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const closingTrade = await watchTrade(deps, trade, tick(1000), true);
    venue.marketOrder = async (args) => {
      venue.calls.push(['marketOrder', args]);
      throw new FakeVenueError('refused', 'refused', -4164);
    };
    for (let i = 0; i < 3; i++) {
      await closeTrade(deps, closingTrade, tick(1000));
    }
    let exits = ordersOfKind(await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId), 'exit');
    expect(exits.map((e) => e.clientId)).toEqual(['lx0-0f8fad5bd9cb469fa16570867728950e', 'lx1-0f8fad5bd9cb469fa16570867728950e', 'lx2-0f8fad5bd9cb469fa16570867728950e']);
    expect(exits.every((e) => e.status === 'rejected' && e.reason === 'venue_refused')).toBe(true);
    expect(store.halted).toBeNull();

    // The fourth pass halts and sends nothing: the last refusal is younger than the backoff.
    const sent = venue.callCount('marketOrder');
    await closeTrade(deps, closingTrade, tick(1000));
    expect(store.halted).toBe('exit_failed');
    expect(venue.callCount('marketOrder')).toBe(sent);
    // After the backoff the next exit goes out although the follower is halted.
    await closeTrade(deps, closingTrade, tick(30_000));
    expect(venue.callCount('marketOrder')).toBe(sent + 1);
    exits = ordersOfKind(await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId), 'exit');
    expect(exits).toHaveLength(4);
    expect(exits[3].clientId).toBe('lx3-0f8fad5bd9cb469fa16570867728950e');
    expect(venue.snapshot().algoOrders.some((a) => a.clientAlgoId === trade.stop!.clientAlgoId)).toBe(true);
  });

  it('15. closeTrade: a partial exit sends the rest, for the quantity the venue still shows', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, true);

    const origMarketOrder = venue.marketOrder.bind(venue);
    let firstReduceOnly = true;
    venue.marketOrder = async (args) => {
      if (args.reduceOnly && firstReduceOnly) {
        firstReduceOnly = false;
        venue.calls.push(['marketOrder', args]);
        venue.seedPosition('BNBUSDT', 1.4, 100);
        return {
          orderId: 999991,
          clientOrderId: args.clientOrderId,
          symbol: args.symbol,
          status: 'CANCELED',
          side: args.side,
          origQty: args.quantity,
          executedQty: 1.4,
          avgPrice: 0,
          reduceOnly: true,
          updateTime: venue.time,
        };
      }
      return origMarketOrder(args);
    };
    const origOrderByClientId = venue.orderByClientId.bind(venue);
    venue.orderByClientId = async (symbol, clientOrderId) => {
      if (clientOrderId === 'lx0-0f8fad5bd9cb469fa16570867728950e') {
        return {
          orderId: 999991,
          clientOrderId,
          symbol,
          status: 'CANCELED',
          side: 'SELL',
          origQty: 2.8,
          executedQty: 1.4,
          avgPrice: 99.99,
          reduceOnly: true,
          updateTime: venue.time,
        };
      }
      return origOrderByClientId(symbol, clientOrderId);
    };

    const snap1 = tick(1000);
    await closeTrade(deps, closingTrade, snap1);
    const orderRows1 = await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    const exits1 = ordersOfKind(orderRows1, 'exit');
    expect(exits1.length).toBe(1);
    expect(exits1[0].status).toBe('partial');

    const snap2 = tick(1000);
    await closeTrade(deps, closingTrade, snap2);
    const orderRows2 = await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    const exits2 = ordersOfKind(orderRows2, 'exit');
    expect(exits2.length).toBe(2);
    expect(exits2[1].clientId).toBe('lx1-0f8fad5bd9cb469fa16570867728950e');
    expect(exits2[1].qty).toBe(1.4);
  });

  it('16. closeTrade: no exit is sent against a position of the wrong side, and none when the quantity cannot be read', async () => {
    const { venue, store, deps, trade, tick, logs } = await held();
    const closingTrade: LiveTradeRecord = { ...trade, phase: 'closing' };
    store.putTrade(closingTrade);

    venue.seedPosition('BNBUSDT', -2.8, 100);
    const marketOrderCountBefore = venue.callCount('marketOrder');
    const snap1 = tick(1000);
    await closeTrade(deps, closingTrade, snap1);
    expect(venue.callCount('marketOrder')).toBe(marketOrderCountBefore);
    expect(logs.some((l) => l.event === 'live_position_wrong_side')).toBe(true);

    const snapTwoRows: VenueSnapshot = {
      t: venue.time + 1000,
      readT: venue.time + 1000,
      positions: [
        { symbol: 'BNBUSDT', positionAmt: 2.8, entryPrice: 100, liquidationPrice: 50 },
        { symbol: 'BNBUSDT', positionAmt: -2.8, entryPrice: 100, liquidationPrice: 150 },
      ],
      openOrders: [],
      algoOrders: venue.algosOf('BNBUSDT'),
    };
    const callsBefore = venue.calls.length;
    await closeTrade(deps, closingTrade, snapTwoRows);
    expect(venue.calls.length).toBe(callsBefore);
  });

  it('17. closeTrade: a trade is not closed while anything of it is left: an unresolved stop, an order on the coin, or a row newer than the snapshot', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, true);

    venue.seedPosition('BNBUSDT', 0, 100);
    venue.failNext('cancelAlgoOrder', new FakeVenueError('timeout', 'unknown'));

    const snap1 = tick(1000);
    let res = await closeTrade(deps, closingTrade, snap1);
    expect(res.phase).toBe('closing');
    expect(store.closeSeqCounter).toBe(0);

    const snap2 = tick(1000);
    res = await closeTrade(deps, res, snap2);
    expect(res.phase).toBe('closing');
    expect(store.closeSeqCounter).toBe(0);

    const snap3 = tick(1000);
    res = await closeTrade(deps, res, snap3);

    const snap4 = tick(1000);
    res = await closeTrade(deps, res, snap4);
    expect(res.phase).toBe('closed');
  });

  it('18. closeTrade: a stop that was never sent is given up, and the trade then closes', async () => {
    const { venue, store, deps, trade, tick } = await held();
    venue.seedPosition('BNBUSDT', 0, 100);
    const stopAlgo = venue.algosOf('BNBUSDT')[0];
    await venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: stopAlgo.algoId });

    const unsentStopRow: LiveOrderRecord = {
      venue: 'demo',
      clientId: 'ls1-0f8fad5bd9cb469fa16570867728950e',
      tradeId: trade.tradeId,
      kind: 'stop',
      symbol: 'BNBUSDT',
      side: 'sell',
      qty: 2.8,
      reduceOnly: true,
      triggerPrice: 98,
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
      createdAt: 1_000_000,
      updatedAt: 1_000_000,
    };
    const originalStop = await store.getLiveOrder(trade.venue, trade.stop!.clientAlgoId);
    if (originalStop) {
      store.putOrder({ ...originalStop, status: 'cancelled' });
    }
    store.putOrder(unsentStopRow);

    const closingTrade: LiveTradeRecord = { ...trade, phase: 'closing' };
    store.putTrade(closingTrade);

    const snap1 = tick(1000);
    const res1 = await closeTrade(deps, closingTrade, snap1);
    const abandonedRow = await store.getLiveOrder(trade.venue, unsentStopRow.clientId);
    expect(abandonedRow?.status).toBe('rejected');
    expect(abandonedRow?.reason).toBe('abandoned');
    expect(venue.callCount('stopMarketOrder')).toBe(1);

    const snap2 = tick(1000);
    const res2 = await closeTrade(deps, res1, snap2);
    expect(res2.phase).toBe('closed');
  });

  it('19. closeTrade: a foreign order on the coin keeps the trade closing', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, true);
    venue.seedPosition('BNBUSDT', 0, 100);
    const stopAlgo = venue.algosOf('BNBUSDT')[0];
    await venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: stopAlgo.algoId });
    const stopRow = await store.getLiveOrder(trade.venue, trade.stop!.clientAlgoId);
    if (stopRow) store.putOrder({ ...stopRow, status: 'cancelled' });

    venue.seedAlgo({ symbol: 'BNBUSDT', clientAlgoId: 'someone-else' });

    const snap1 = tick(1000);
    const res1 = await closeTrade(deps, closingTrade, snap1);
    expect(res1.phase).toBe('closing');
    expect(store.closeSeqCounter).toBe(0);

    const snap2 = tick(1000);
    const res2 = await closeTrade(deps, res1, snap2);
    expect(res2.phase).toBe('closing');
    expect(store.closeSeqCounter).toBe(0);
  });

  it('20. readTradeResult: a stop-out. The result is the venue\'s own numbers: price result, both commissions, funding', async () => {
    const { venue, store, deps, trade, tick, setClock } = await held();
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, false);

    let closedTrade = closingTrade;
    for (let i = 0; i < 2; i++) {
      const snap = tick(1000);
      closedTrade = await closeTrade(deps, closedTrade, snap);
      if (closedTrade.phase === 'closed') break;
    }
    expect(closedTrade.phase).toBe('closed');
    expect(closedTrade.flatAt).toBeTypeOf('number');

    venue.addFunding('BNBUSDT', -0.02, trade.entry!.t + 500);
    setClock(closedTrade.flatAt! + 5000);

    const withResult = await readTradeResult(deps, closedTrade);
    expect(withResult.result).not.toBeNull();
    const res = withResult.result!;
    expect(res.pnl).toBeCloseTo((97.9 - 100) * 2.8, 5);
    expect(res.commission).toBeCloseTo((100 * 2.8 + 97.9 * 2.8) * 0.0004, 5);
    expect(res.funding).toBeCloseTo(-0.02, 5);
    expect(res.net).toBeCloseTo(-5.88 - 0.221648 - 0.02, 5);
    expect(res.fills).toBe(2);
    expect(res.unmatchedFills).toBe(0);
    expect(res.fundingMissing).toBe(false);
    expect(res.readAt).toBe(deps.now());

    const stored = store.trade(trade.venue, trade.tradeId);
    expect(stored.result).toEqual(res);
  });

  it('21. readTradeResult: not before the delay, not twice, and not after it was given up', async () => {
    const { venue, store, deps, trade, tick, setClock } = await held();
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, false);

    let closedTrade = closingTrade;
    for (let i = 0; i < 2; i++) {
      const snap = tick(1000);
      closedTrade = await closeTrade(deps, closedTrade, snap);
      if (closedTrade.phase === 'closed') break;
    }
    expect(closedTrade.phase).toBe('closed');

    // At flatAt + 4999: unchanged, userTrades not called
    setClock(closedTrade.flatAt! + 4999);
    const userTradesBefore = venue.callCount('userTrades');
    const res1 = await readTradeResult(deps, closedTrade);
    expect(res1).toBe(closedTrade);
    expect(venue.callCount('userTrades')).toBe(userTradesBefore);

    // At flatAt + 5000: result is written
    setClock(closedTrade.flatAt! + 5000);
    const withResult = await readTradeResult(deps, closedTrade);
    expect(withResult.result).not.toBeNull();

    // Second call makes no call and returns same trade
    const userTradesAfter = venue.callCount('userTrades');
    const storeCallsBefore = Object.values(store.calls).reduce((a, b) => a + b, 0);
    const resSecond = await readTradeResult(deps, withResult);
    expect(resSecond).toBe(withResult);
    expect(venue.callCount('userTrades')).toBe(userTradesAfter);
    expect(Object.values(store.calls).reduce((a, b) => a + b, 0)).toBe(storeCallsBefore);

    // Closed trade without a result at flatAt + 600_001: no call
    setClock(closedTrade.flatAt! + 600_001);
    const userTradesCountBeforeGivingUp = venue.callCount('userTrades');
    const resGivenUp = await readTradeResult(deps, closedTrade);
    expect(resGivenUp).toBe(closedTrade);
    expect(venue.callCount('userTrades')).toBe(userTradesCountBeforeGivingUp);
  });

  it('22. readTradeResult: a failed fills read or an unreadable result changes nothing, and funding that cannot be read is waited for, then given up with a mark', async () => {
    const { venue, deps, trade, tick, setClock, logs } = await held();
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, false);

    let closedTrade = closingTrade;
    for (let i = 0; i < 2; i++) {
      const snap = tick(1000);
      closedTrade = await closeTrade(deps, closedTrade, snap);
      if (closedTrade.phase === 'closed') break;
    }
    expect(closedTrade.phase).toBe('closed');

    // userTrades throws: unchanged
    setClock(closedTrade.flatAt! + 5000);
    venue.failNext('userTrades', new FakeVenueError('timeout', 'unknown'));
    const resUserTradesFailed = await readTradeResult(deps, closedTrade);
    expect(resUserTradesFailed).toBe(closedTrade);
    expect(resUserTradesFailed.result).toBeNull();

    // fundingIncome throws at flatAt + 10_000: unchanged (no result)
    setClock(closedTrade.flatAt! + 10_000);
    venue.failNext('fundingIncome', new FakeVenueError('timeout', 'unknown'));
    const resFundingThrowsEarly = await readTradeResult(deps, closedTrade);
    expect(resFundingThrowsEarly).toBe(closedTrade);
    expect(resFundingThrowsEarly.result).toBeNull();

    // Fill with commissionAsset BNB: unchanged, live_result_unreadable logged
    const origUserTrades = venue.userTrades.bind(venue);
    venue.userTrades = async (q) => {
      const fills = await origUserTrades(q);
      return fills.map((f) => ({ ...f, commissionAsset: 'BNB', commission: 0.01 }));
    };
    const resUnreadable = await readTradeResult(deps, closedTrade);
    expect(resUnreadable).toBe(closedTrade);
    expect(logs.some((l) => l.event === 'live_result_unreadable')).toBe(true);
    venue.userTrades = origUserTrades;

    // fundingIncome throws at flatAt + 300_000: a result with fundingMissing: true and funding 0
    setClock(closedTrade.flatAt! + 300_000);
    venue.failNext('fundingIncome', new FakeVenueError('timeout', 'unknown'));
    const resFundingGivenUp = await readTradeResult(deps, closedTrade);
    expect(resFundingGivenUp.result).not.toBeNull();
    expect(resFundingGivenUp.result!.fundingMissing).toBe(true);
    expect(resFundingGivenUp.result!.funding).toBe(0);
  });

  it('23. readTradeResult: the order ids the trade knows are its entry, its exits and the order its stop created, never the stop\'s algo id', async () => {
    const { venue, store, deps, trade, tick, setClock } = await held();
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, false);

    let closedTrade = closingTrade;
    for (let i = 0; i < 2; i++) {
      const snap = tick(1000);
      closedTrade = await closeTrade(deps, closedTrade, snap);
      if (closedTrade.phase === 'closed') break;
    }
    setClock(closedTrade.flatAt! + 5000);

    const resAllMatched = await readTradeResult(deps, closedTrade);
    expect(resAllMatched.result?.unmatchedFills).toBe(0);

    const stopRow = await store.getLiveOrder(trade.venue, trade.stop!.clientAlgoId);
    store.putOrder({ ...stopRow!, triggeredOrderId: null });
    store.putTrade({ ...closedTrade, result: null });
    // The order the stop created is not known by its id: the trade's own fills (its entry alone)
    // do not net to zero, so NO result is written. A result without its closing leg would read a
    // stop-out as "did not lose".
    const resOneUnmatched = await readTradeResult(deps, { ...closedTrade, result: null });
    expect(resOneUnmatched.result).toBeNull();
    expect(store.trade(trade.venue, trade.tradeId).result).toBeNull();
  });

  it('24. each function makes no call for a trade in another phase', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap = tick(1000);
    const venueCallsBefore = venue.calls.length;
    const storeCallsBefore = Object.values(store.calls).reduce((a, b) => a + b, 0);

    const closingTrade: LiveTradeRecord = { ...trade, phase: 'closing' };
    const resWatch = await watchTrade(deps, closingTrade, snap, false);
    expect(resWatch).toBe(closingTrade);
    expect(venue.calls.length).toBe(venueCallsBefore);
    expect(Object.values(store.calls).reduce((a, b) => a + b, 0)).toBe(storeCallsBefore);

    const protectedTrade = trade;
    const resClose = await closeTrade(deps, protectedTrade, snap);
    expect(resClose).toBe(protectedTrade);
    expect(venue.calls.length).toBe(venueCallsBefore);
    expect(Object.values(store.calls).reduce((a, b) => a + b, 0)).toBe(storeCallsBefore);

    const resReadClosing = await readTradeResult(deps, closingTrade);
    expect(resReadClosing).toBe(closingTrade);
    expect(venue.calls.length).toBe(venueCallsBefore);
    expect(Object.values(store.calls).reduce((a, b) => a + b, 0)).toBe(storeCallsBefore);

    const closedWithResult: LiveTradeRecord = {
      ...trade,
      phase: 'closed',
      result: {
        pnl: 1,
        commission: 0.1,
        funding: 0,
        net: 0.9,
        fills: 1,
        unmatchedFills: 0,
        fundingMissing: false,
        readAt: 1000,
      },
    };
    const resReadClosedWithResult = await readTradeResult(deps, closedWithResult);
    expect(resReadClosedWithResult).toBe(closedWithResult);
    expect(venue.calls.length).toBe(venueCallsBefore);
    expect(Object.values(store.calls).reduce((a, b) => a + b, 0)).toBe(storeCallsBefore);
  });

  // ---- Added by the reviewer: rules the tests above did not pin. ----

  const HEX = '0f8fad5bd9cb469fa16570867728950e';
  type Held = Awaited<ReturnType<typeof held>>;
  const storeCalls = (store: FakeTradeStore): number => Object.values(store.calls).reduce((a, b) => a + b, 0);

  /** The same starting state as `held`, for either side and from any start time, on a fresh venue. */
  async function scene(opts: { side?: 'long' | 'short'; start?: number } = {}) {
    const side = opts.side ?? 'long';
    const start = opts.start ?? 1_000_000;
    const template = await held();
    const entryTemplate = (await template.store.getLiveOrder('demo', ENTRY_CLIENT_ORDER_ID))!;
    const stopTemplate = (await template.store.getLiveOrder('demo', STOP_CLIENT_ALGO_ID))!;

    const store = new FakeTradeStore();
    const venue = new FakeTradeVenue('demo');
    let clock = start;
    venue.time = clock;
    venue.setQuote('BNBUSDT', 99.99, 100);
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const deps: TradeDeps = {
      venue,
      store,
      owner: 'instance-a1',
      now: () => clock,
      config: { ...TRADE_CONFIG_DEFAULTS },
      log: (event, data) => logs.push({ event, data }),
      stepOf: () => 0.01,
      flatSeenAt: new Map(),
    };
    const long = side === 'long';
    const stopPrice = long ? 98 : 102;
    const entryPrice = long ? 100 : 99.99;
    const entryOrder = await venue.marketOrder({ symbol: 'BNBUSDT', side: long ? 'BUY' : 'SELL', quantity: 2.8, reduceOnly: false, clientOrderId: ENTRY_CLIENT_ORDER_ID });
    const stopOrder = await venue.stopMarketOrder({ symbol: 'BNBUSDT', side: long ? 'SELL' : 'BUY', triggerPrice: stopPrice, quantity: 2.8, clientAlgoId: STOP_CLIENT_ALGO_ID });
    store.putOrder({ ...entryTemplate, side: long ? 'buy' : 'sell', venueOrderId: entryOrder.orderId, avgPrice: entryPrice, claimedAt: start, sentAt: start, venueT: start, createdAt: start, updatedAt: start });
    store.putOrder({ ...stopTemplate, side: long ? 'sell' : 'buy', triggerPrice: stopPrice, venueOrderId: stopOrder.algoId, claimedAt: start, sentAt: start, createdAt: start, updatedAt: start });
    const trade: LiveTradeRecord = {
      ...template.trade,
      side,
      paper: { ...template.trade.paper, entryT: start, entryPrice, stopPrice },
      plan: { ...template.trade.plan!, stopPrice },
      entry: { qty: 2.8, avgPrice: entryPrice, t: start },
      stop: { ...template.trade.stop!, algoId: stopOrder.algoId, triggerPrice: stopPrice, confirmedAt: start },
      leverageConfirmedAt: start,
      createdAt: start,
      updatedAt: start,
    };
    store.putTrade(trade);
    return {
      store,
      venue,
      deps,
      trade,
      logs,
      entryOrderId: entryOrder.orderId,
      tick: (ms: number): VenueSnapshot => {
        clock += ms;
        venue.time = clock;
        return venue.snapshot();
      },
      setClock: (c: number) => {
        clock = c;
        venue.time = c;
      },
    };
  }

  /** Puts the trade of a scene in phase closing (as a paper exit began it at the start time). */
  function closing(h: Pick<Held, 'store' | 'trade'>): LiveTradeRecord {
    const t: LiveTradeRecord = { ...h.trade, phase: 'closing', closeCause: 'paper_exit', closeStartedAt: h.trade.updatedAt };
    h.store.putTrade(t);
    return t;
  }

  /** The stop is gone from the venue and its row is final. */
  async function dropStop(h: Pick<Held, 'store' | 'venue' | 'trade'>): Promise<void> {
    await h.venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: h.trade.stop!.algoId! });
    const row = (await h.store.getLiveOrder('demo', STOP_CLIENT_ALGO_ID))!;
    h.store.putOrder({ ...row, status: 'cancelled', venueStatus: 'CANCELED' });
  }

  /** The position is closed by an order that is not the follower's. */
  async function flattenElsewhere(h: Pick<Held, 'venue'>): Promise<void> {
    await h.venue.marketOrder({ symbol: 'BNBUSDT', side: 'SELL', quantity: 2.8, reduceOnly: true, clientOrderId: 'someone-else' });
  }

  /** An exit row in a given state, put in the store as it is. */
  function exitRow(h: Pick<Held, 'store' | 'trade'>, seq: number, over: Partial<LiveOrderRecord>): LiveOrderRecord {
    const row: LiveOrderRecord = {
      ...newOrderRow({ trade: h.trade, kind: 'exit', clientId: `lx${seq}-${HEX}`, side: 'sell', qty: 2.8, triggerPrice: null, now: h.trade.updatedAt }),
      ...over,
    };
    h.store.putOrder(row);
    return row;
  }

  const SENT = { sentAt: 1_000_000, attempts: 1, claimedBy: 'instance-a1', claimedAt: 1_000_000 };

  it('25. watchTrade: a snapshot taken at the very time the row changed does not start a close, even when the paper position closed', async () => {
    const h = await held();
    const snap = h.venue.snapshot();
    expect(snap.t).toBe(h.trade.updatedAt);
    const before = storeCalls(h.store);
    const res = await watchTrade(h.deps, h.trade, snap, true);
    expect(res).toBe(h.trade);
    expect(storeCalls(h.store)).toBe(before);
    expect(h.store.trade('demo', TRADE_ID).phase).toBe('protected');
  });

  it('26. watchTrade: a position that cannot be read starts nothing, even when the paper position closed', async () => {
    const h = await held();
    const snap = h.tick(1000);
    const twoRows: VenueSnapshot = { ...snap, positions: [snap.positions[0], { ...snap.positions[0] }] };
    const res = await watchTrade(h.deps, h.trade, twoRows, true);
    expect(res).toBe(h.trade);
    expect(h.store.trade('demo', TRADE_ID).phase).toBe('protected');
  });

  it('27. watchTrade: another order on the coin is not this trade\'s stop: the trade goes back to open', async () => {
    const h = await held();
    await h.venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: h.trade.stop!.algoId! });
    h.venue.seedAlgo({ symbol: 'BNBUSDT', clientAlgoId: 'not-ours', triggerPrice: 98, quantity: 2.8 });
    const snap = h.tick(1000);
    expect(snap.algoOrders).toHaveLength(1);
    const res = await watchTrade(h.deps, h.trade, snap, false);
    expect(res).toMatchObject({ phase: 'open', stop: null });
    expect(h.logs.some((l) => l.event === 'live_stop_lost')).toBe(true);
  });

  it('28. watchTrade: a stop that is on the venue no more and has no row sends the trade back to open', async () => {
    const h = await held();
    await h.venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: h.trade.stop!.algoId! });
    h.store.orders.delete(`demo|${STOP_CLIENT_ALGO_ID}`);
    const res = await watchTrade(h.deps, h.trade, h.tick(1000), false);
    expect(res).toMatchObject({ phase: 'open', stop: null });
    expect(h.logs.find((l) => l.event === 'live_stop_lost')?.data).toMatchObject({ status: null });
    expect(h.store.halted).toBeNull();
  });

  it('29. watchTrade: a stop missing from the list that the venue still reports as resting keeps the trade protected', async () => {
    const h = await held();
    const snap: VenueSnapshot = { ...h.tick(1000), algoOrders: [] };
    const res = await watchTrade(h.deps, h.trade, snap, false);
    expect(res.phase).toBe('protected');
    expect(h.store.trade('demo', TRADE_ID)).toMatchObject({ phase: 'protected' });
    expect(h.store.trade('demo', TRADE_ID).stop).not.toBeNull();
    expect(h.logs.some((l) => l.event === 'live_stop_lost')).toBe(false);
    expect(h.venue.callCount('algoOrderByClientId')).toBe(1);
  });

  it('30. closeTrade: a position that cannot be read makes no call of any kind', async () => {
    const h = await held();
    const trade = closing(h);
    const snap = h.tick(1000);
    const twoRows: VenueSnapshot = { ...snap, positions: [snap.positions[0], { ...snap.positions[0] }] };
    const venueBefore = h.venue.calls.length;
    const before = storeCalls(h.store);
    expect(await closeTrade(h.deps, trade, twoRows)).toBe(trade);
    expect(h.venue.calls.length).toBe(venueBefore);
    expect(storeCalls(h.store)).toBe(before);
  });

  it('31. closeTrade: a short is closed with a reduce-only BUY for the size of its position, and never against a position that reads long', async () => {
    const h = await scene({ side: 'short' });
    expect(h.venue.positionOf('BNBUSDT')).toBe(-2.8);
    const trade = closing(h);
    await closeTrade(h.deps, trade, h.tick(1000));
    const sent = h.venue.calls.filter((c) => c[0] === 'marketOrder');
    expect(sent).toHaveLength(2);
    expect(sent[1][1]).toEqual({ symbol: 'BNBUSDT', side: 'BUY', quantity: 2.8, reduceOnly: true, clientOrderId: `lx0-${HEX}` });
    expect(h.venue.positionOf('BNBUSDT')).toBe(0);

    const w = await scene({ side: 'short' });
    const wTrade = closing(w);
    const snap = w.tick(1000);
    const reversed: VenueSnapshot = { ...snap, positions: [{ ...snap.positions[0], positionAmt: 2.8 }] };
    expect(await closeTrade(w.deps, wTrade, reversed)).toBe(wTrade);
    expect(w.venue.callCount('marketOrder')).toBe(1);
    expect(w.logs.some((l) => l.event === 'live_position_wrong_side')).toBe(true);
  });

  it('32. closeTrade: after a crash before the send, the exit row that exists is sent, and no second row is made', async () => {
    const h = await held();
    const trade = closing(h);
    exitRow(h, 0, {});
    await closeTrade(h.deps, trade, h.tick(1000));
    const sent = h.venue.calls.filter((c) => c[0] === 'marketOrder');
    expect(sent).toHaveLength(2);
    expect(sent[1][1]).toMatchObject({ clientOrderId: `lx0-${HEX}`, reduceOnly: true, side: 'SELL', quantity: 2.8 });
    expect(ordersOfKind(await h.store.listLiveOrdersOfTrade('demo', TRADE_ID), 'exit')).toHaveLength(1);
    expect(h.venue.positionOf('BNBUSDT')).toBe(0);
  });

  it('33. closeTrade: three exits of which the last filled only part halt as exit_partial, and no fourth is sent', async () => {
    const h = await held();
    const trade = closing(h);
    exitRow(h, 0, { ...SENT, status: 'rejected', reason: 'not_placed', updatedAt: 1_000_500 });
    exitRow(h, 1, { ...SENT, status: 'rejected', reason: 'not_placed', updatedAt: 1_000_500, createdAt: 1_000_100 });
    exitRow(h, 2, { ...SENT, status: 'partial', executedQty: 1.4, avgPrice: 99.99, updatedAt: 1_000_500, createdAt: 1_000_200 });
    const res = await closeTrade(h.deps, trade, h.tick(1000));
    expect(res.phase).toBe('closing');
    expect(h.store.halted).toBe('exit_partial');
    expect(h.venue.callCount('marketOrder')).toBe(1);
    expect(ordersOfKind(await h.store.listLiveOrdersOfTrade('demo', TRADE_ID), 'exit')).toHaveLength(3);
  });

  it('34. closeTrade: on a flat coin an exit that was never sent is given up, and the trade closes on the NEXT snapshot, not on the one its rows changed in', async () => {
    const h = await held();
    await dropStop(h);
    await flattenElsewhere(h);
    const trade = closing(h);
    exitRow(h, 0, {});
    const sentBefore = h.venue.callCount('marketOrder');

    const first = await closeTrade(h.deps, trade, h.tick(1000));
    expect(first.phase).toBe('closing');
    expect(await h.store.getLiveOrder('demo', `lx0-${HEX}`)).toMatchObject({ status: 'rejected', reason: 'abandoned', sentAt: null });
    expect(h.store.calls.nextLiveCloseSeq ?? 0).toBe(0);

    const second = await closeTrade(h.deps, first, h.tick(1000));
    expect(second).toMatchObject({ phase: 'closed', active: false, closeSeq: 1 });
    expect(h.venue.callCount('marketOrder')).toBe(sentBefore);
  });

  it('35. closeTrade: on a flat coin an exit of unknown outcome is asked about, and the trade closes with its fill recorded', async () => {
    const h = await held();
    await dropStop(h);
    const trade = closing(h);
    // The exit reached the venue and filled. The follower never got the answer.
    await h.venue.marketOrder({ symbol: 'BNBUSDT', side: 'SELL', quantity: 2.8, reduceOnly: true, clientOrderId: `lx0-${HEX}` });
    exitRow(h, 0, { ...SENT, status: 'unknown' });
    const sentBefore = h.venue.callCount('marketOrder');

    const first = await closeTrade(h.deps, trade, h.tick(1000));
    expect(first.phase).toBe('closing');
    expect(await h.store.getLiveOrder('demo', `lx0-${HEX}`)).toMatchObject({ status: 'filled', executedQty: 2.8, avgPrice: 99.99 });
    const second = await closeTrade(h.deps, first, h.tick(1000));
    expect(second.phase).toBe('closed');
    expect(h.venue.callCount('marketOrder')).toBe(sentBefore);
  });

  it('36. closeTrade: on a flat coin a stop of unknown outcome that rests on the venue is found, cancelled, and only then is the trade closed', async () => {
    const h = await held();
    await flattenElsewhere(h);
    const trade = closing(h);
    const stop = (await h.store.getLiveOrder('demo', STOP_CLIENT_ALGO_ID))!;
    h.store.putOrder({ ...stop, status: 'unknown', venueOrderId: null });

    let now = trade;
    const phases: string[] = [];
    for (let i = 0; i < 4 && now.phase !== 'closed'; i++) {
      now = await closeTrade(h.deps, now, h.tick(1000));
      phases.push(now.phase);
    }
    expect(now.phase).toBe('closed');
    expect(phases.length).toBeGreaterThanOrEqual(3);
    expect(h.venue.callCount('cancelAlgoOrder')).toBe(1);
    expect(await h.store.getLiveOrder('demo', STOP_CLIENT_ALGO_ID)).toMatchObject({ status: 'cancelled' });
    expect(h.venue.snapshot().algoOrders).toEqual([]);
  });

  it('37. closeTrade: a trade is not closed while one of its orders has no outcome, although the coin reads flat and clean', async () => {
    const h = await held();
    await dropStop(h);
    await flattenElsewhere(h);
    const trade = closing(h);
    // An exit that another instance still holds: this one cannot take it, so its outcome stays open.
    exitRow(h, 0, { sentAt: 1_000_000, attempts: 1, claimedBy: 'instance-zz', claimedAt: 1_000_000, status: 'unknown' });
    let now = trade;
    for (let i = 0; i < 3; i++) {
      now = await closeTrade(h.deps, now, h.tick(1000));
      expect(now.phase).toBe('closing');
    }
    expect(h.store.calls.nextLiveCloseSeq ?? 0).toBe(0);
    expect(await h.store.getLiveOrder('demo', `lx0-${HEX}`)).toMatchObject({ status: 'unknown', updatedAt: 1_000_000 });
  });

  /** A closed long trade: entered at `entryT`, its exit filled at `exitT`, read flat at `flatAt`. */
  async function closedScene(entryT: number, exitT: number, flatAt: number) {
    const h = await scene({ start: entryT });
    await dropStop(h);
    h.setClock(exitT);
    const exit = await h.venue.marketOrder({ symbol: 'BNBUSDT', side: 'SELL', quantity: 2.8, reduceOnly: true, clientOrderId: `lx0-${HEX}` });
    exitRow(h, 0, { sentAt: exitT, attempts: 1, claimedBy: 'instance-a1', claimedAt: exitT, status: 'filled', executedQty: 2.8, avgPrice: 99.99, venueOrderId: exit.orderId, updatedAt: exitT });
    const trade: LiveTradeRecord = { ...h.trade, phase: 'closed', active: false, stop: null, closeCause: 'paper_exit', closeStartedAt: exitT, flatAt, closeSeq: 1, updatedAt: flatAt };
    h.store.putTrade(trade);
    return { ...h, trade };
  }

  it('38. readTradeResult: a closed row without an entry is left alone, with no call', async () => {
    const h = await closedScene(1_000_000, 1_001_000, 1_002_000);
    const broken: LiveTradeRecord = { ...h.trade, entry: null };
    h.setClock(1_007_000);
    const before = h.venue.calls.length;
    expect(await readTradeResult(h.deps, broken)).toBe(broken);
    expect(h.venue.calls.length).toBe(before);
  });

  it('39. readTradeResult: the result is still read exactly resultGiveUpMs after the flat read, and its window takes in a fill made just before that read', async () => {
    const h = await closedScene(1_000_000, 1_001_500, 1_002_000);
    h.setClock(1_002_000 + 600_000);
    const res = await readTradeResult(h.deps, h.trade);
    expect(res.result).not.toBeNull();
    // Both fills: the entry, and the exit made 500 ms before the flat read.
    expect(res.result).toMatchObject({ fills: 2, unmatchedFills: 0 });
    expect(res.result!.pnl).toBeCloseTo((99.99 - 100) * 2.8, 8);
  });

  it('40. readTradeResult: when another pass wrote the result first, the row given is returned without one', async () => {
    const h = await closedScene(1_000_000, 1_001_000, 1_002_000);
    h.store.writeLiveTradeResult = async () => false;
    h.setClock(1_007_000);
    const res = await readTradeResult(h.deps, h.trade);
    expect(res.result).toBeNull();
  });

  it('41. readTradeResult: a trade held across the start of an hour waits fundingSettleMs after that hour, and one that was not waits for nothing', async () => {
    const HOUR = 3_600_000;
    // Entered a second before the hour, flat ten seconds after it.
    const a = await closedScene(HOUR - 1_000, HOUR + 9_500, HOUR + 10_000);
    a.venue.addFunding('BNBUSDT', -0.03, HOUR + 20);
    for (const at of [HOUR + 16_000, HOUR + 89_999]) {
      a.setClock(at);
      const before = a.venue.calls.length;
      expect(await readTradeResult(a.deps, a.trade)).toBe(a.trade);
      expect(a.venue.calls.length).toBe(before);
    }
    a.setClock(HOUR + 90_000);
    const read = await readTradeResult(a.deps, a.trade);
    expect(read.result).toMatchObject({ fills: 2, fundingMissing: false });
    expect(read.result!.funding).toBeCloseTo(-0.03, 8);

    // Entered after the hour began: nothing settled while it was held.
    const b = await closedScene(HOUR + 1_000, HOUR + 9_500, HOUR + 10_000);
    b.setClock(HOUR + 16_000);
    expect((await readTradeResult(b.deps, b.trade)).result).not.toBeNull();

    // Entered at the very start of the hour: the settlement of that instant is not waited for.
    const c = await closedScene(HOUR, HOUR + 9_500, HOUR + 10_000);
    c.setClock(HOUR + 16_000);
    expect((await readTradeResult(c.deps, c.trade)).result).not.toBeNull();
  });

  // ---- After the Opus review of 2026-11-21. ----

  it('42. review: a stop that fired between the two reads of a snapshot is a stop-out, not a lost stop and not a mismatch', async () => {
    const h = await held();
    h.venue.setQuote('BNBUSDT', 97.9, 97.91);
    const snap = h.tick(1000);
    // The position was read a moment BEFORE the trigger, the order list a moment after.
    const mixed: VenueSnapshot = { ...snap, positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8, entryPrice: 100, liquidationPrice: 0 }], algoOrders: [] };
    const res = await watchTrade(h.deps, h.trade, mixed, false);
    expect(res).toMatchObject({ phase: 'closing', closeCause: 'stop_fired' });
    expect(h.store.halted).toBeNull();
    expect(await h.store.getLiveOrder('demo', STOP_CLIENT_ALGO_ID)).toMatchObject({ status: 'filled', executedQty: 2.8 });
    expect(h.venue.callCount('forceOrders')).toBe(0);
  });

  it('43. review: a flat coin whose stop cannot be asked about is waited for: no halt, no forced-order read, and the stop-out is seen once the query works', async () => {
    const h = await held();
    h.venue.setQuote('BNBUSDT', 97.9, 97.91);
    const realQuery = h.venue.algoOrderByClientId.bind(h.venue);
    let broken = true;
    h.venue.algoOrderByClientId = async (id) => {
      if (broken) throw new FakeVenueError('timeout', 'unknown');
      return realQuery(id);
    };
    for (let i = 0; i < 3; i++) {
      const res = await watchTrade(h.deps, h.trade, h.tick(1000), false);
      expect(res).toBe(h.trade);
    }
    expect(h.store.halted).toBeNull();
    expect(h.venue.callCount('forceOrders')).toBe(0);
    expect(h.store.trade('demo', TRADE_ID).phase).toBe('protected');

    broken = false;
    const res = await watchTrade(h.deps, h.trade, h.tick(1000), false);
    expect(res).toMatchObject({ phase: 'closing', closeCause: 'stop_fired' });
    expect(h.store.halted).toBeNull();
  });

  it('44. review: the fill of a re-entry on the same coin, made moments after this trade went flat, is counted and never summed into its result', async () => {
    const h = await closedScene(1_000_000, 1_001_500, 1_002_000);
    // The next trade on the coin enters 400 ms after the flat read.
    h.setClock(1_002_400);
    await h.venue.marketOrder({ symbol: 'BNBUSDT', side: 'BUY', quantity: 2.8, reduceOnly: false, clientOrderId: 'le-1f8fad5bd9cb469fa16570867728950e' });
    h.setClock(1_007_000);
    const res = await readTradeResult(h.deps, h.trade);
    expect(res.result).toMatchObject({ fills: 2, unmatchedFills: 1, fundingMissing: false });
    expect(res.result!.commission).toBeCloseTo((100 * 2.8 + 99.99 * 2.8) * 0.0004, 8);
    expect(res.result!.pnl).toBeCloseTo((99.99 - 100) * 2.8, 8);
  });

  it('45. review: a liquidation is the trade\'s own loss: its fills are summed although no order row knows them, and without the forced-order read no result is written', async () => {
    const build = async () => {
      const h = await scene({ start: 1_000_000 });
      await dropStop(h);
      h.setClock(1_001_000);
      h.venue.liquidate('BNBUSDT', 96.9);
      const trade: LiveTradeRecord = { ...h.trade, phase: 'closed', active: false, stop: null, closeCause: 'liquidated', closeStartedAt: 1_001_000, flatAt: 1_002_000, closeSeq: 1, updatedAt: 1_002_000 };
      h.store.putTrade(trade);
      h.setClock(1_007_000);
      return { ...h, trade };
    };
    const a = await build();
    const res = await readTradeResult(a.deps, a.trade);
    expect(res.result).toMatchObject({ fills: 2, unmatchedFills: 0 });
    expect(res.result!.pnl).toBeCloseTo((96.9 - 100) * 2.8, 8);
    expect(res.result!.net).toBeLessThan(0);

    const b = await build();
    b.venue.failNext('forceOrders', new FakeVenueError('timeout', 'unknown'));
    const none = await readTradeResult(b.deps, b.trade);
    expect(none.result).toBeNull();
    expect(b.store.trade('demo', TRADE_ID).result).toBeNull();
  });

  it('46. review: a result whose own fills do not net to zero is not written (an order of the trade is not known by its id yet)', async () => {
    const h = await closedScene(1_000_000, 1_001_500, 1_002_000);
    // The exit row lost its venue order id.
    const exit = (await h.store.getLiveOrder('demo', `lx0-${HEX}`))!;
    h.store.putOrder({ ...exit, venueOrderId: null });
    h.setClock(1_007_000);
    const res = await readTradeResult(h.deps, h.trade);
    expect(res.result).toBeNull();
    expect(h.logs.some((l) => l.event === 'live_result_unbalanced')).toBe(true);
    expect(h.store.calls.writeLiveTradeResult ?? 0).toBe(0);
  });

  it('47. review: a trade that opened on the position the venue showed has its entry order asked about before the coin is freed', async () => {
    const h = await held();
    await dropStop(h);
    await flattenElsewhere(h);
    const trade = closing(h);
    // The entry row still has no outcome (the trade opened from the position).
    const entry = (await h.store.getLiveOrder('demo', ENTRY_CLIENT_ORDER_ID))!;
    h.store.putOrder({ ...entry, status: 'unknown', venueOrderId: null, executedQty: null, avgPrice: null });
    const first = await closeTrade(h.deps, trade, h.tick(1000));
    expect(first.phase).toBe('closing');
    expect(await h.store.getLiveOrder('demo', ENTRY_CLIENT_ORDER_ID)).toMatchObject({ status: 'filled', executedQty: 2.8, avgPrice: 100 });
    const second = await closeTrade(h.deps, first, h.tick(1000));
    expect(second.phase).toBe('closed');

    // While the entry order cannot be asked about (another instance holds its row), the coin is not freed.
    const g = await held();
    await dropStop(g);
    await flattenElsewhere(g);
    const stuck = closing(g);
    const gEntry = (await g.store.getLiveOrder('demo', ENTRY_CLIENT_ORDER_ID))!;
    g.store.putOrder({ ...gEntry, status: 'unknown', venueOrderId: null, executedQty: null, avgPrice: null, claimedBy: 'instance-zz', claimedAt: 1_000_000 });
    let now = stuck;
    for (let i = 0; i < 3; i++) {
      now = await closeTrade(g.deps, now, g.tick(1000));
      expect(now.phase).toBe('closing');
    }
    expect(g.store.calls.nextLiveCloseSeq ?? 0).toBe(0);
  });

  it('48. review 2: on a flat coin a stop the venue answers nothing for is waited for: no halt, no cancel, only a mark on its row', async () => {
    const h = await held();
    h.venue.setQuote('BNBUSDT', 97.9, 97.91);
    // The stop fired, and the venue's query does not show it (yet).
    h.venue.algoOrderByClientId = async () => null;
    for (let i = 0; i < 3; i++) {
      expect(await watchTrade(h.deps, h.trade, h.tick(1000), false)).toBe(h.trade);
    }
    expect(h.store.halted).toBeNull();
    expect(h.venue.callCount('forceOrders')).toBe(0);
    expect(h.venue.callCount('cancelAlgoOrder')).toBe(0);
    const row = (await h.store.getLiveOrder('demo', STOP_CLIENT_ALGO_ID))!;
    expect(row.status).toBe('working');
    expect(row.reason).toMatch(/^missing_since:\d+$/);
  });

  it('49. review 2: a stop of the trade that the venue still lists although its row ended is cancelled by its id, so the coin is freed', async () => {
    const h = await held();
    await flattenElsewhere(h);
    const trade = closing(h);
    // The row was ended (taken for gone) while the stop still rests on the venue.
    const stop = (await h.store.getLiveOrder('demo', STOP_CLIENT_ALGO_ID))!;
    h.store.putOrder({ ...stop, status: 'cancelled', reason: 'gone' });
    expect(h.venue.snapshot().algoOrders).toHaveLength(1);

    const first = await closeTrade(h.deps, trade, h.tick(1000));
    expect(first.phase).toBe('closing');
    expect(h.venue.calls.filter(([name]) => name === 'cancelAlgoOrder')).toEqual([['cancelAlgoOrder', { symbol: 'BNBUSDT', algoId: stop.venueOrderId }]]);
    expect(h.venue.snapshot().algoOrders).toEqual([]);
    const second = await closeTrade(h.deps, first, h.tick(1000));
    expect(second.phase).toBe('closed');

    // A stop of another trade, or a stray order that is not this trade's, is not touched by it.
    const o = await held();
    await dropStop(o);
    await flattenElsewhere(o);
    const other = closing(o);
    o.venue.seedAlgo({ symbol: 'BNBUSDT', clientAlgoId: 'not-ours' });
    const cancels = o.venue.callCount('cancelAlgoOrder');
    expect((await closeTrade(o.deps, other, o.tick(1000))).phase).toBe('closing');
    expect(o.venue.callCount('cancelAlgoOrder')).toBe(cancels);
  });
});
