// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { VenueSnapshot } from './ports';
import { FAKE_PHASE_MOVES, FakeTradeStore, FakeTradeVenue, FakeVenueError } from './test-support';
import {
  TRADE_CONFIG_DEFAULTS,
  beginClose,
  coinHasOrders,
  endUnopened,
  isFinalOrder,
  isFlat,
  isHeld,
  newOrderRow,
  orderDepsOf,
  orderSeqOf,
  ordersOfKind,
  positionLiqPrice,
  positionQty,
  qtyTolerance,
  type TradeDeps,
} from './trade-common';
import { LIVE_CONFIG_DEFAULTS, type LivePhase, type LiveTradeRecord } from './types';

const TRADE_ID = '0f8fad5b-d9cb-469f-a165-70867728950e';

function tradeRow(over: Partial<LiveTradeRecord> = {}): LiveTradeRecord {
  return {
    venue: 'demo',
    tradeId: TRADE_ID,
    book: 't80d',
    ruleId: 't80d-rule',
    engineVersion: 7,
    symbol: 'BNBUSDT',
    side: 'long',
    paper: { entryPrice: 100, entryT: 1_000_000, qty: 1, stopPrice: 98, signalBarT: null, reason: null },
    active: true,
    phase: 'protected',
    endReason: null,
    plan: null,
    recovery: null,
    leverageConfirmed: 28,
    leverageConfirmedAt: 1_000_000,
    entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
    stop: null,
    venueLiqPrice: null,
    closeCause: null,
    closeStartedAt: null,
    flatAt: null,
    closeSeq: null,
    result: null,
    createdAt: 1_000_000,
    updatedAt: 1_000_000,
    ...over,
  };
}

function harness() {
  const store = new FakeTradeStore();
  const venue = new FakeTradeVenue('demo');
  let now = 1_000_000;
  const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
  const deps: TradeDeps = {
    venue,
    store,
    owner: 'instance-a1',
    now: () => now,
    config: { ...TRADE_CONFIG_DEFAULTS },
    log: (event, data) => logs.push({ event, data }),
    stepOf: (symbol) => (symbol === 'BNBUSDT' ? 0.01 : undefined),
    flatSeenAt: new Map(),
  };
  return { store, venue, deps, logs, setNow: (t: number) => (now = t) };
}

const snapshotOf = (over: Partial<VenueSnapshot> = {}): VenueSnapshot => ({
  t: 1_000_000,
  readT: 1_000_000,
  positions: [],
  openOrders: [],
  algoOrders: [],
  ...over,
});

describe('trade common helpers', () => {

  it('the flat-confirm window sits below the reconcile settle window', () => {
    expect(TRADE_CONFIG_DEFAULTS.mismatchConfirmMs).toBeLessThan(LIVE_CONFIG_DEFAULTS.settleMs);
  });
  it('1. positionQty: nothing is 0, one row is its signed quantity, and what cannot be read as one position is NaN, never flat', () => {
    expect(positionQty(snapshotOf(), 'BNBUSDT')).toBe(0);
    expect(positionQty(snapshotOf({ positions: [{ symbol: 'BNBUSDT', positionAmt: -2.8, entryPrice: 100, liquidationPrice: 103 }] }), 'BNBUSDT')).toBe(-2.8);
    expect(positionQty(snapshotOf({ positions: [{ symbol: 'ETHUSDT', positionAmt: 1, entryPrice: 1, liquidationPrice: 0 }] }), 'BNBUSDT')).toBe(0);
    const twoRows = snapshotOf({
      positions: [
        { symbol: 'BNBUSDT', positionAmt: 1, entryPrice: 100, liquidationPrice: 0 },
        { symbol: 'BNBUSDT', positionAmt: -1, entryPrice: 100, liquidationPrice: 0 },
      ],
    });
    expect(positionQty(twoRows, 'BNBUSDT')).toBeNaN();
    expect(positionQty(snapshotOf({ positions: [{ symbol: 'BNBUSDT', positionAmt: Number.NaN, entryPrice: 100, liquidationPrice: 0 }] }), 'BNBUSDT')).toBeNaN();
    expect(positionLiqPrice(snapshotOf({ positions: [{ symbol: 'BNBUSDT', positionAmt: 2.8, entryPrice: 100, liquidationPrice: 96.9 }] }), 'BNBUSDT')).toBe(96.9);
    expect(positionLiqPrice(snapshotOf(), 'BNBUSDT')).toBe(0);
    expect(positionLiqPrice(twoRows, 'BNBUSDT')).toBe(0);
  });

  it('2. isFlat and isHeld use half a step, and an unreadable position is neither flat nor held', () => {
    const { deps } = harness();
    expect(qtyTolerance(deps, 'BNBUSDT')).toBeCloseTo(0.005, 6);
    expect(qtyTolerance(deps, 'XRPUSDT')).toBeCloseTo(0, 6);
    const at = (qty: number) => snapshotOf({ positions: [{ symbol: 'BNBUSDT', positionAmt: qty, entryPrice: 100, liquidationPrice: 0 }] });
    expect(isFlat(deps, snapshotOf(), 'BNBUSDT')).toBe(true);
    expect(isHeld(deps, snapshotOf(), 'BNBUSDT')).toBe(false);
    expect(isFlat(deps, at(0.004), 'BNBUSDT')).toBe(true);
    expect(isHeld(deps, at(0.004), 'BNBUSDT')).toBe(false);
    expect(isFlat(deps, at(0.006), 'BNBUSDT')).toBe(false);
    expect(isHeld(deps, at(0.006), 'BNBUSDT')).toBe(true);
    expect(isHeld(deps, at(-2.8), 'BNBUSDT')).toBe(true);
    expect(isFlat(deps, at(Number.NaN), 'BNBUSDT')).toBe(false);
    expect(isHeld(deps, at(Number.NaN), 'BNBUSDT')).toBe(false);
  });

  it('3. coinHasOrders sees a regular order and a conditional order of that coin only', () => {
    expect(coinHasOrders(snapshotOf(), 'BNBUSDT')).toBe(false);
    expect(coinHasOrders(snapshotOf({ openOrders: [{ symbol: 'BNBUSDT', clientOrderId: 'x' }] }), 'BNBUSDT')).toBe(true);
    expect(coinHasOrders(snapshotOf({ openOrders: [{ symbol: 'ETHUSDT', clientOrderId: 'x' }] }), 'BNBUSDT')).toBe(false);
    const venue = new FakeTradeVenue();
    venue.seedAlgo({ symbol: 'BNBUSDT', clientAlgoId: 'someone-else' });
    expect(coinHasOrders(venue.snapshot(), 'BNBUSDT')).toBe(true);
    expect(coinHasOrders(venue.snapshot(), 'ETHUSDT')).toBe(false);
  });

  it('4. newOrderRow builds a fresh pending row: an entry is not reduce-only, every other kind is', () => {
    const trade = tradeRow();
    const entry = newOrderRow({ trade, kind: 'entry', clientId: 'le-x', side: 'buy', qty: 2.8, triggerPrice: null, now: 5 });
    expect(entry).toMatchObject({ venue: 'demo', tradeId: TRADE_ID, symbol: 'BNBUSDT', kind: 'entry', reduceOnly: false, status: 'pending', attempts: 0, sentAt: null, claimedBy: null, createdAt: 5, updatedAt: 5 });
    for (const kind of ['exit', 'flatten', 'stop'] as const) {
      expect(newOrderRow({ trade, kind, clientId: 'x', side: 'sell', qty: 1, triggerPrice: kind === 'stop' ? 98 : null, now: 5 }).reduceOnly).toBe(true);
    }
    const rows = [
      { ...entry, createdAt: 30 },
      { ...newOrderRow({ trade, kind: 'stop', clientId: 'ls1-x', side: 'sell', qty: 1, triggerPrice: 98, now: 20 }) },
      { ...newOrderRow({ trade, kind: 'stop', clientId: 'ls0-x', side: 'sell', qty: 1, triggerPrice: 98, now: 10 }) },
    ];
    expect(ordersOfKind(rows, 'stop').map((r) => r.clientId)).toEqual(['ls0-x', 'ls1-x']);
    expect(ordersOfKind(rows, 'exit')).toEqual([]);
    expect(isFinalOrder({ ...entry, status: 'partial' })).toBe(true);
    expect(isFinalOrder({ ...entry, status: 'working' })).toBe(false);
    expect(isFinalOrder({ ...entry, status: 'unknown' })).toBe(false);
  });

  it('5. beginClose moves an open or protected trade to closing with its cause, halts first when asked, and leaves any other phase alone', async () => {
    const h = harness();
    h.store.putTrade(tradeRow({ phase: 'protected' }));
    h.setNow(1_000_500);
    const closing = await beginClose(h.deps, h.store.trade('demo', TRADE_ID), 'paper_exit');
    expect(closing).toMatchObject({ phase: 'closing', active: true, closeCause: 'paper_exit', closeStartedAt: 1_000_500 });
    expect(h.store.halted).toBeNull();
    expect(h.logs.map((l) => l.event)).toEqual(['live_close_started']);

    // Already closing: nothing changes, the row given is returned, and the first cause stays.
    const again = await beginClose(h.deps, closing, 'flatten');
    expect(again).toBe(closing);
    expect(h.store.trade('demo', TRADE_ID).closeCause).toBe('paper_exit');

    const withHalt = harness();
    withHalt.store.putTrade(tradeRow({ phase: 'open' }));
    const halted = await beginClose(withHalt.deps, withHalt.store.trade('demo', TRADE_ID), 'liq_inside_stop', 'liq_inside_stop');
    expect(halted.phase).toBe('closing');
    expect(withHalt.store.halted).toBe('liq_inside_stop');
    expect(withHalt.logs.map((l) => l.event)).toEqual(['live_halt', 'live_close_started']);
  });

  it('6. endUnopened ends a trade that never held anything and frees its coin', async () => {
    const h = harness();
    h.store.putTrade(tradeRow({ phase: 'planned', entry: null }));
    const ended = await endUnopened(h.deps, h.store.trade('demo', TRADE_ID), ['planned'], 'stale');
    expect(ended).toMatchObject({ phase: 'ended', active: false, endReason: 'stale' });
    // From a phase it is not in: nothing changes.
    const same = await endUnopened(h.deps, ended, ['planned'], 'leverage_refused');
    expect(same).toBe(ended);
    expect(h.store.trade('demo', TRADE_ID).endReason).toBe('stale');
  });

  it('7. orderDepsOf hands the order functions the same venue, store, owner and clock', () => {
    const h = harness();
    const o = orderDepsOf(h.deps);
    expect(o.venue).toBe(h.venue);
    expect(o.store).toBe(h.store);
    expect(o.owner).toBe('instance-a1');
    expect(o.config).toEqual({ claimStaleMs: 60_000, retryBackoffMs: 30_000, maxSendDelayMs: 5_000 });
    expect(o.now()).toBe(1_000_000);
  });
});

describe('the simulated venue behaves as the probe of 2026-11-21 showed', () => {
  it('8. a market entry fills at the touch with no price in its answer, and the query has the price', async () => {
    const venue = new FakeTradeVenue();
    venue.setQuote('BNBUSDT', 99.99, 100);
    const answer = await venue.marketOrder({ symbol: 'BNBUSDT', side: 'BUY', quantity: 2.8, reduceOnly: false, clientOrderId: 'le-1' });
    expect(answer).toMatchObject({ status: 'FILLED', executedQty: 2.8, avgPrice: 0 });
    expect((await venue.orderByClientId('BNBUSDT', 'le-1'))?.avgPrice).toBe(100);
    expect(await venue.orderByClientId('BNBUSDT', 'le-unknown')).toBeNull();
    expect(venue.positionOf('BNBUSDT')).toBe(2.8);
    expect(venue.snapshot().positions).toHaveLength(1);
  });

  it('9. a stop rests, survives the close of its position, and a cancel of a stop that is gone answers -2011', async () => {
    const venue = new FakeTradeVenue();
    venue.setQuote('BNBUSDT', 99.99, 100);
    await venue.marketOrder({ symbol: 'BNBUSDT', side: 'BUY', quantity: 2.8, reduceOnly: false, clientOrderId: 'le-1' });
    const stop = await venue.stopMarketOrder({ symbol: 'BNBUSDT', side: 'SELL', triggerPrice: 98, quantity: 2.8, clientAlgoId: 'ls0-1' });
    expect(String(stop.algoId)).toHaveLength(16);
    expect(venue.snapshot().algoOrders.map((a) => a.clientAlgoId)).toEqual(['ls0-1']);
    await venue.marketOrder({ symbol: 'BNBUSDT', side: 'SELL', quantity: 2.8, reduceOnly: true, clientOrderId: 'lx0-1' });
    expect(venue.positionOf('BNBUSDT')).toBe(0);
    // The stop is still there.
    expect(venue.snapshot().algoOrders).toHaveLength(1);
    expect((await venue.algoOrderByClientId('ls0-1'))?.algoStatus).toBe('NEW');
    await venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: stop.algoId });
    expect((await venue.algoOrderByClientId('ls0-1'))?.algoStatus).toBe('CANCELED');
    expect(venue.snapshot().algoOrders).toHaveLength(0);
    await expect(venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: stop.algoId })).rejects.toMatchObject({ code: -2011, outcome: 'refused' });
    expect(await venue.algoOrderByClientId('ls0-unknown')).toBeNull();
  });

  it('10. a stop triggers when the touch reaches it, closes the position and names the order it created', async () => {
    const venue = new FakeTradeVenue();
    venue.setQuote('BNBUSDT', 99.99, 100);
    await venue.marketOrder({ symbol: 'BNBUSDT', side: 'BUY', quantity: 2.8, reduceOnly: false, clientOrderId: 'le-1' });
    await venue.stopMarketOrder({ symbol: 'BNBUSDT', side: 'SELL', triggerPrice: 98, quantity: 2.8, clientAlgoId: 'ls0-1' });
    venue.setQuote('BNBUSDT', 98.5, 98.51);
    expect(venue.positionOf('BNBUSDT')).toBe(2.8);
    venue.setQuote('BNBUSDT', 97.9, 97.91);
    expect(venue.positionOf('BNBUSDT')).toBe(0);
    const state = await venue.algoOrderByClientId('ls0-1');
    expect(state?.algoStatus).toBe('FINISHED');
    const fills = await venue.userTrades({ symbol: 'BNBUSDT', orderId: state!.actualOrderId! });
    expect(fills).toHaveLength(1);
    expect(fills[0]).toMatchObject({ side: 'SELL', price: 97.9, qty: 2.8 });
    expect(fills[0].realizedPnl).toBeCloseTo((97.9 - 100) * 2.8, 9);
    await expect(venue.cancelAlgoOrder({ symbol: 'BNBUSDT', algoId: state!.algoId })).rejects.toMatchObject({ code: -2011 });
  });

  it('11. the refusals: a stop through its trigger, a reduce-only order on a flat coin, lower leverage on a held coin, and an injected failure', async () => {
    const venue = new FakeTradeVenue();
    venue.setQuote('BNBUSDT', 99.99, 100);
    await expect(venue.stopMarketOrder({ symbol: 'BNBUSDT', side: 'SELL', triggerPrice: 100.5, quantity: 1, clientAlgoId: 'ls0-1' })).rejects.toMatchObject({ code: -2021 });
    await expect(venue.marketOrder({ symbol: 'BNBUSDT', side: 'SELL', quantity: 1, reduceOnly: true, clientOrderId: 'lx0-1' })).rejects.toMatchObject({ code: -2022 });
    expect(await venue.setIsolatedMargin('BNBUSDT')).toBe('set');
    expect(await venue.setIsolatedMargin('BNBUSDT')).toBe('unchanged');
    await venue.setLeverage('BNBUSDT', 28);
    expect(await venue.symbolConfig('BNBUSDT')).toMatchObject({ marginType: 'ISOLATED', leverage: 28 });
    await venue.marketOrder({ symbol: 'BNBUSDT', side: 'BUY', quantity: 2.8, reduceOnly: false, clientOrderId: 'le-1' });
    await expect(venue.setLeverage('BNBUSDT', 20)).rejects.toMatchObject({ code: -4161 });
    await venue.setLeverage('BNBUSDT', 30);
    // A reduce-only exit for more than the position is cut to the position.
    const exit = await venue.marketOrder({ symbol: 'BNBUSDT', side: 'SELL', quantity: 5.6, reduceOnly: true, clientOrderId: 'lx0-2' });
    expect(exit.executedQty).toBe(2.8);
    expect(venue.positionOf('BNBUSDT')).toBe(0);

    venue.failNext('marketOrder', new FakeVenueError('timeout', 'unknown'));
    await expect(venue.marketOrder({ symbol: 'BNBUSDT', side: 'BUY', quantity: 1, reduceOnly: false, clientOrderId: 'le-2' })).rejects.toMatchObject({ outcome: 'unknown' });
    expect(venue.positionOf('BNBUSDT')).toBe(0);
    expect(venue.callCount('marketOrder')).toBe(4);
  });

  it('12. a liquidation empties the position and is listed as a forced order, and funding is read by its time range', async () => {
    const venue = new FakeTradeVenue();
    venue.setQuote('BNBUSDT', 99.99, 100);
    await venue.marketOrder({ symbol: 'BNBUSDT', side: 'BUY', quantity: 2.8, reduceOnly: false, clientOrderId: 'le-1' });
    venue.time = 1_000_900;
    venue.liquidate('BNBUSDT', 96.9);
    expect(venue.positionOf('BNBUSDT')).toBe(0);
    expect(await venue.forceOrders({ symbol: 'BNBUSDT', startTime: 1_000_000 })).toHaveLength(1);
    expect(await venue.forceOrders({ symbol: 'BNBUSDT', startTime: 1_001_000 })).toHaveLength(0);
    venue.addFunding('BNBUSDT', -0.02, 1_000_500);
    expect(await venue.fundingIncome({ symbol: 'BNBUSDT', startTime: 1_000_000, endTime: 1_000_900 })).toEqual([{ income: -0.02, time: 1_000_500 }]);
    expect(await venue.fundingIncome({ symbol: 'BNBUSDT', startTime: 1_000_600, endTime: 1_000_900 })).toEqual([]);
  });

  it('13. orderSeqOf reads the seq of a stop or an exit id from the id itself, and answers NaN for any other id', () => {
    expect(orderSeqOf('ls0-0f8fad5bd9cb469fa16570867728950e')).toBe(0);
    expect(orderSeqOf('ls9-0f8fad5bd9cb469fa16570867728950e')).toBe(9);
    expect(orderSeqOf('lx3-0f8fad5bd9cb469fa16570867728950e')).toBe(3);
    for (const other of ['le-0f8fad5bd9cb469fa16570867728950e', 'lf070f8fad5bd9cb469fa16570867728950e', 'ls-0f8f', 'xs3-0f8f', 'ls31-0f8f', '']) {
      expect(orderSeqOf(other), other).toBeNaN();
    }
    expect(orderSeqOf(undefined as unknown as string)).toBeNaN();
  });

  it('14. the in-memory store holds the rules of the real one: the table of moves, terminal phases, no end with an entry, a sent row for a fill', async () => {
    const all: LivePhase[] = ['planned', 'entering', 'open', 'protected', 'closing', 'closed', 'ended'];
    const patchFor = (to: LivePhase) =>
      to === 'ended' ? { phase: to, endReason: 'stale' as const } : to === 'closed' ? { phase: to, closeSeq: 1, flatAt: 5 } : { phase: to };
    const store = new FakeTradeStore();
    for (const from of all) {
      for (const to of all) {
        if (from === to) continue;
        const call = store.transitionLiveTrade({ venue: 'demo', tradeId: TRADE_ID, from: [from], patch: patchFor(to), now: 9 });
        if (FAKE_PHASE_MOVES[from].includes(to)) {
          await expect(call, `${from} to ${to}`).resolves.toBeNull();
        } else {
          await expect(call, `${from} to ${to}`).rejects.toThrow(RangeError);
        }
      }
    }
    await expect(store.transitionLiveTrade({ venue: 'demo', tradeId: TRADE_ID, from: ['open'], patch: { flatAt: 5 }, now: 9 })).rejects.toThrow(RangeError);

    // A trade with an entry is never ended, and one that ends gives its recovery claim back.
    store.putTrade(tradeRow({ phase: 'entering', entry: { qty: 2.8, avgPrice: 100, t: 5 } }));
    expect(await store.transitionLiveTrade({ venue: 'demo', tradeId: TRADE_ID, from: ['entering'], patch: { phase: 'ended', endReason: 'stale' }, now: 9 })).toBeNull();
    expect(store.trade('demo', TRADE_ID).phase).toBe('entering');
    store.putTrade(tradeRow({ phase: 'planned', entry: null, recovery: { fromTradeId: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', loss: 5 } }));
    const ended = await store.transitionLiveTrade({ venue: 'demo', tradeId: TRADE_ID, from: ['planned'], patch: { phase: 'ended', endReason: 'stale' }, now: 9 });
    expect(ended).toMatchObject({ phase: 'ended', active: false, recovery: null });

    // An order row that was never sent can be given up and can be given no other outcome, and a write renews the claim.
    const row = newOrderRow({ trade: tradeRow(), kind: 'entry', clientId: 'le-0f8fad5bd9cb469fa16570867728950e', side: 'buy', qty: 2.8, triggerPrice: null, now: 1 });
    await store.insertLiveOrder(row);
    const base = { venue: 'demo' as const, clientId: row.clientId, owner: 'instance-a1' };
    expect(await store.takeLiveOrder({ ...base, now: 10, claimStaleMs: 5 })).not.toBeNull();
    expect(await store.recordLiveOrderResult({ ...base, now: 11, patch: { status: 'filled', executedQty: 2.8, avgPrice: 100 } })).toBe(false);
    expect(await store.recordLiveOrderResult({ ...base, now: 12, patch: { status: 'rejected', reason: 'abandoned' } })).toBe(true);
    expect(await store.getLiveOrder('demo', row.clientId)).toMatchObject({ status: 'rejected', claimedAt: 12, sentAt: null });
  });
});
