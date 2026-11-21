// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { VenueSnapshot } from './ports';
import { FakeTradeStore, FakeTradeVenue, FakeVenueError } from './test-support';
import { TRADE_CONFIG_DEFAULTS, ordersOfKind, type TradeDeps } from './trade-common';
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

  it('7. watchTrade: a position that someone else closed halts as position_mismatch', async () => {
    const { venue, store, deps, trade, tick } = await held();
    await venue.marketOrder({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
      reduceOnly: true,
      clientOrderId: 'someone-else-order',
    });
    const snap = tick(1000);
    const res = await watchTrade(deps, trade, snap, false);
    expect(res.closeCause).toBe('flatten');
    expect(store.halted).toBe('position_mismatch');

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

  it('14. closeTrade: an exit the venue never got is replaced by the next seq, and after three exits the follower halts as exit_failed', async () => {
    const { venue, store, deps, trade, tick } = await held();
    const snap0 = tick(1000);
    const closingTrade = await watchTrade(deps, trade, snap0, true);

    venue.marketOrder = async (args) => {
      venue.calls.push(['marketOrder', args]);
      throw new FakeVenueError('connection refused', 'not_sent');
    };

    const snap1 = tick(1000);
    await closeTrade(deps, closingTrade, snap1);
    const snap2 = tick(1000);
    await closeTrade(deps, closingTrade, snap2);
    const snap3 = tick(1000);
    await closeTrade(deps, closingTrade, snap3);

    const orderRows = await store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    const exits = ordersOfKind(orderRows, 'exit');
    expect(exits.length).toBe(3);
    expect(exits[0].clientId).toBe('lx0-0f8fad5bd9cb469fa16570867728950e');
    expect(exits[1].clientId).toBe('lx1-0f8fad5bd9cb469fa16570867728950e');
    expect(exits[2].clientId).toBe('lx2-0f8fad5bd9cb469fa16570867728950e');
    expect(exits.every((e) => e.status === 'rejected')).toBe(true);

    const marketOrderCountBefore = venue.callCount('marketOrder');
    const snap4 = tick(1000);
    const afterTick4 = await closeTrade(deps, closingTrade, snap4);
    expect(venue.callCount('marketOrder')).toBe(marketOrderCountBefore);
    expect(store.halted).toBe('exit_failed');
    expect(venue.snapshot().algoOrders.some((a) => a.clientAlgoId === trade.stop!.clientAlgoId)).toBe(true);
    expect(afterTick4.phase).toBe('closing');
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
    const resOneUnmatched = await readTradeResult(deps, { ...closedTrade, result: null });
    expect(resOneUnmatched.result?.unmatchedFills).toBe(1);
    expect(resOneUnmatched.result?.pnl).toBeCloseTo(resAllMatched.result!.pnl, 5);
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
});
