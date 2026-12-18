// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { newFollowerMemory, type FollowerStepDeps, type FollowerMemory } from './follower-common';
import { FakePaper, FakeTradeStore, FakeTradeVenue, FakeVenueError } from './test-support';
import { TRADE_CONFIG_DEFAULTS, newOrderRow } from './trade-common';
import { LIVE_CONFIG_DEFAULTS, type LiveOrderRecord, type LiveTradeRecord } from './types';
import { isLiveTradeId, liveFlattenClientId } from './plan';
import {
  FLATTEN_GIVE_UP_MS,
  FLATTEN_MAX_ORDERS,
  FLATTEN_MAX_PER_COIN,
  flattenRequestId,
  flattenStep,
} from './flatten';
import type { VenueSnapshot } from './ports';

function makeTrade(over: Partial<LiveTradeRecord> = {}): LiveTradeRecord {
  return {
    venue: 'demo',
    tradeId: '0f8fad5b-d9cb-469f-a165-70867728950e',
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

function setupHarness(overrides?: { enabled?: boolean }) {
  const store = new FakeTradeStore();
  const venue = new FakeTradeVenue('demo');
  let clock = 1_000_000;
  venue.time = clock;
  venue.setQuote('BNBUSDT', 99.99, 100);
  venue.setQuote('ETHUSDT', 2999.9, 3000);

  const paper = new FakePaper();
  const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
  const deps: FollowerStepDeps = {
    venue,
    store,
    paper,
    market: {
      filterOf: () => undefined,
      bracketOf: () => undefined,
    },
    live: {
      ...LIVE_CONFIG_DEFAULTS,
      allowedSymbols: ['BNBUSDT', 'ETHUSDT'],
    },
    enabled: overrides?.enabled ?? true,
    owner: 'instance-a1',
    now: () => clock,
    config: { ...TRADE_CONFIG_DEFAULTS },
    log: (event, data) => logs.push({ event, data }),
    stepOf: () => 0.01,
    flatSeenAt: new Map(),
    audit: async () => {},
  };

  const memory: FollowerMemory = newFollowerMemory();
  store.state.flattenRequestedAt = 1_000_000;
  store.state.flattenRequestedBy = 'owner';

  const moveClock = (ms: number) => {
    clock += ms;
    venue.time = clock;
  };

  const setClock = (t: number) => {
    clock = t;
    venue.time = clock;
  };

  return {
    store,
    venue,
    paper,
    deps,
    memory,
    logs,
    get clock() {
      return clock;
    },
    moveClock,
    setClock,
  };
}

describe('live flatten', () => {
  it('1. flattenRequestId: the request time as a trade id, and a time it cannot write is refused', () => {
    expect(FLATTEN_GIVE_UP_MS).toBe(300_000);
    expect(FLATTEN_MAX_PER_COIN).toBe(3);
    expect(FLATTEN_MAX_ORDERS).toBe(30);

    const id = flattenRequestId(1_000_000);
    expect(id).toBe('00000000-0000-4000-8000-0000000f4240');
    expect(isLiveTradeId(id)).toBe(true);
    expect(() => flattenRequestId(-1)).toThrow(RangeError);
    expect(() => flattenRequestId(1.5)).toThrow(RangeError);
    expect(() => flattenRequestId(2 ** 48)).toThrow(RangeError);
    expect(() => flattenRequestId(Number.NaN)).toThrow(RangeError);
  });

  it('2. a dry run marks the request disabled and touches nothing', async () => {
    const h = setupHarness({ enabled: false });
    const trade = makeTrade({ phase: 'protected', symbol: 'BNBUSDT' });
    h.store.putTrade(trade);
    h.venue.seedPosition('BNBUSDT', 2.8, 100);
    const snapshot = await h.venue.readSnapshot();
    const venueCallsAfterRead = h.venue.calls.length;

    const res = await flattenStep(h.deps, h.memory, h.store.state, snapshot, [trade]);
    expect(res).toBe('disabled');
    expect(h.store.state.flattenResult).toBe('disabled');
    expect(h.store.trade('demo', trade.tradeId).phase).toBe('protected');
    expect(h.venue.calls.length).toBe(venueCallsAfterRead);
  });

  it("3. the follower's own trades: a held one starts to close for the flatten cause, a planned one ends, an entering one and a closing one are left to their steps", async () => {
    const h = setupHarness();
    const tOpen = makeTrade({
      tradeId: '11111111-1111-4111-8111-111111111111',
      symbol: 'BNBUSDT',
      phase: 'open',
    });
    const tProtected = makeTrade({
      tradeId: '22222222-2222-4222-8222-222222222222',
      symbol: 'ETHUSDT',
      phase: 'protected',
    });
    const tPlanned = makeTrade({
      tradeId: '33333333-3333-4333-8333-333333333333',
      symbol: 'SOLUSDT',
      phase: 'planned',
      entry: null,
    });
    const tEntering = makeTrade({
      tradeId: '44444444-4444-4444-8444-444444444444',
      symbol: 'ADAUSDT',
      phase: 'entering',
    });
    const tClosing = makeTrade({
      tradeId: '55555555-5555-4555-8555-555555555555',
      symbol: 'XRPUSDT',
      phase: 'closing',
    });

    h.store.putTrade(tOpen);
    h.store.putTrade(tProtected);
    h.store.putTrade(tPlanned);
    h.store.putTrade(tEntering);
    h.store.putTrade(tClosing);

    const active = [tOpen, tProtected, tPlanned, tEntering, tClosing];
    const snapshot = await h.venue.readSnapshot();
    const marketOrderCountBefore = h.venue.callCount('marketOrder');

    await flattenStep(h.deps, h.memory, h.store.state, snapshot, active);

    expect(h.store.trade('demo', tOpen.tradeId).phase).toBe('closing');
    expect(h.store.trade('demo', tOpen.tradeId).closeCause).toBe('flatten');

    expect(h.store.trade('demo', tProtected.tradeId).phase).toBe('closing');
    expect(h.store.trade('demo', tProtected.tradeId).closeCause).toBe('flatten');

    expect(h.store.trade('demo', tPlanned.tradeId).phase).toBe('ended');
    expect(h.store.trade('demo', tPlanned.tradeId).endReason).toBe('halted');

    expect(h.store.trade('demo', tEntering.tradeId).phase).toBe('entering');
    expect(h.store.trade('demo', tClosing.tradeId).phase).toBe('closing');

    expect(h.venue.callCount('marketOrder')).toBe(marketOrderCountBefore);
  });

  it('4. an orphan position is closed with ONE reduce-only market order for its size and side', async () => {
    const h = setupHarness();
    h.venue.seedPosition('ETHUSDT', -0.05, 3000);
    const snapshot = await h.venue.readSnapshot();

    await flattenStep(h.deps, h.memory, h.store.state, snapshot, []);

    const expectedClientId = 'lf00000000000000400080000000000f4240';
    const orderCalls = h.venue.calls.filter(([name]) => name === 'marketOrder');
    expect(orderCalls).toHaveLength(1);
    expect(orderCalls[0][1]).toEqual({
      symbol: 'ETHUSDT',
      side: 'BUY',
      quantity: 0.05,
      reduceOnly: true,
      clientOrderId: expectedClientId,
    });
    expect(h.venue.positionOf('ETHUSDT')).toBe(0);

    const row = await h.store.getLiveOrder('demo', expectedClientId);
    expect(row).toBeDefined();
    expect(row?.kind).toBe('flatten');
    expect(row?.tradeId).toBe(flattenRequestId(1_000_000));
    expect(row?.status).toBe('filled');
  });

  it('5. an orphan long is closed with a SELL', async () => {
    const h = setupHarness();
    h.venue.seedPosition('BNBUSDT', 2.8, 100);
    const snapshot = await h.venue.readSnapshot();

    await flattenStep(h.deps, h.memory, h.store.state, snapshot, []);

    const orderCalls = h.venue.calls.filter(([name]) => name === 'marketOrder');
    expect(orderCalls).toHaveLength(1);
    expect(orderCalls[0][1]).toMatchObject({
      symbol: 'BNBUSDT',
      side: 'SELL',
      quantity: 2.8,
    });
  });

  it('6. a coin an active trade holds gets NO flatten order, also when the trade is only entering', async () => {
    const h = setupHarness();
    const trade = makeTrade({ symbol: 'BNBUSDT', phase: 'entering' });
    h.store.putTrade(trade);
    h.venue.seedPosition('BNBUSDT', 2.8, 100);
    const snapshot = await h.venue.readSnapshot();

    await flattenStep(h.deps, h.memory, h.store.state, snapshot, [trade]);

    expect(h.venue.callCount('marketOrder')).toBe(0);
    const rows = await h.store.listLiveOrdersOfTrade('demo', flattenRequestId(1_000_000));
    expect(rows).toHaveLength(0);
  });

  it('7. orphan stops and orphan open orders are cancelled, and those of a coin an active trade holds are not', async () => {
    const h = setupHarness();
    h.venue.seedAlgo({ symbol: 'ETHUSDT', clientAlgoId: 'x' });
    const ethAlgo = h.venue.algosOf('ETHUSDT')[0];
    h.venue.openOrders.push({ symbol: 'ETHUSDT', clientOrderId: 'y' });

    const trade = makeTrade({ symbol: 'BNBUSDT', phase: 'closing' });
    h.store.putTrade(trade);
    h.venue.seedAlgo({ symbol: 'BNBUSDT', clientAlgoId: 'ls0-00000000000000000000000000000000' });

    const snapshot = await h.venue.readSnapshot();
    await flattenStep(h.deps, h.memory, h.store.state, snapshot, [trade]);

    const cancelAlgoCalls = h.venue.calls.filter(([name]) => name === 'cancelAlgoOrder');
    expect(cancelAlgoCalls).toHaveLength(1);
    expect(cancelAlgoCalls[0][1]).toEqual({ symbol: 'ETHUSDT', algoId: ethAlgo.algoId });

    const cancelOpenCalls = h.venue.calls.filter(([name]) => name === 'cancelOpenOrders');
    expect(cancelOpenCalls).toHaveLength(1);
    expect(cancelOpenCalls[0][1]).toBe('ETHUSDT');
  });

  it('8. a cancel that fails is logged and the pass goes on', async () => {
    const h = setupHarness();
    h.venue.seedAlgo({ symbol: 'BNBUSDT', clientAlgoId: 'x' });
    h.venue.seedPosition('ETHUSDT', -0.05, 3000);
    h.venue.failNext('cancelAlgoOrder', new FakeVenueError('x', 'refused', -2011));

    const snapshot = await h.venue.readSnapshot();
    await expect(flattenStep(h.deps, h.memory, h.store.state, snapshot, [])).resolves.not.toThrow();

    expect(h.logs.some((l) => l.event === 'live_flatten_cancel_failed')).toBe(true);
    expect(h.venue.callCount('marketOrder')).toBe(1);
    const marketCall = h.venue.calls.find(([name]) => name === 'marketOrder');
    expect(marketCall?.[1]).toMatchObject({ symbol: 'ETHUSDT', side: 'BUY' });
  });

  it('9. a flatten order of unknown outcome is asked about and never sent twice', async () => {
    const h = setupHarness();
    h.venue.seedPosition('ETHUSDT', 0.05, 3000);

    const realMarketOrder = h.venue.marketOrder.bind(h.venue);
    let failOnce = true;
    h.venue.marketOrder = async (args) => {
      const res = await realMarketOrder(args);
      if (failOnce) {
        failOnce = false;
        throw new FakeVenueError('timeout', 'unknown');
      }
      return res;
    };

    const snap1 = await h.venue.readSnapshot();
    await flattenStep(h.deps, h.memory, h.store.state, snap1, []);
    const rows1 = await h.store.listLiveOrdersOfTrade('demo', flattenRequestId(1_000_000));
    expect(rows1).toHaveLength(1);
    expect(rows1[0].status).toBe('unknown');
    expect(h.venue.callCount('marketOrder')).toBe(1);

    h.moveClock(1000);
    const snap2 = await h.venue.readSnapshot();
    await flattenStep(h.deps, h.memory, h.store.state, snap2, []);
    const rows2 = await h.store.listLiveOrdersOfTrade('demo', flattenRequestId(1_000_000));
    expect(rows2).toHaveLength(1);
    expect(rows2[0].status).toBe('filled');
    expect(h.venue.callCount('marketOrder')).toBe(1);
  });

  it('10. a flatten order is not repeated on a snapshot older than its outcome, and a coin gets three orders at most', async () => {
    const h = setupHarness();
    h.venue.seedPosition('ETHUSDT', -0.05, 3000);
    // The VENUE refuses every order (a refusal that reached it is final and counts).
    h.venue.marketOrder = async (args) => {
      h.venue.calls.push(['marketOrder', args]);
      throw new FakeVenueError('refused', 'refused', -4164);
    };
    const orders = () => h.venue.calls.filter(([name]) => name === 'marketOrder').length;
    const requestId = flattenRequestId(1_000_000);

    const snapshot = await h.venue.readSnapshot();
    await flattenStep(h.deps, h.memory, h.store.state, snapshot, []);
    await flattenStep(h.deps, h.memory, h.store.state, snapshot, []);
    expect((await h.store.listLiveOrdersOfTrade('demo', requestId)).length).toBe(1);
    expect(orders()).toBe(1);

    for (let i = 0; i < 5; i++) {
      h.moveClock(1000);
      await flattenStep(h.deps, h.memory, h.store.state, await h.venue.readSnapshot(), []);
    }
    const rows = await h.store.listLiveOrdersOfTrade('demo', requestId);
    expect(rows.map((r) => r.clientId.slice(0, 4))).toEqual(['lf00', 'lf01', 'lf02']);
    expect(orders()).toBe(3);
  });

  it('10b. a flatten order the venue client refuses to send uses up nothing: the same row is sent again on every pass', async () => {
    const h = setupHarness();
    h.venue.seedPosition('ETHUSDT', -0.05, 3000);
    const realOrder = h.venue.marketOrder.bind(h.venue);
    let refuse = true;
    h.venue.marketOrder = async (args) => {
      if (refuse) {
        h.venue.calls.push(['marketOrder', args]);
        throw new FakeVenueError('paused', 'not_sent');
      }
      return realOrder(args);
    };
    const requestId = flattenRequestId(1_000_000);
    for (let i = 0; i < 6; i++) {
      h.moveClock(1000);
      await flattenStep(h.deps, h.memory, h.store.state, await h.venue.readSnapshot(), []);
    }
    let rows = await h.store.listLiveOrdersOfTrade('demo', requestId);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ status: 'pending', sentAt: null, attempts: 0 });
    expect(h.venue.calls.filter(([name]) => name === 'marketOrder').length).toBe(6);

    refuse = false;
    h.moveClock(1000);
    await flattenStep(h.deps, h.memory, h.store.state, await h.venue.readSnapshot(), []);
    rows = await h.store.listLiveOrdersOfTrade('demo', requestId);
    expect(rows).toHaveLength(1);
    expect(h.venue.positionOf('ETHUSDT')).toBe(0);
  });

  it('11. a coin with two position rows is skipped and logged', async () => {
    const h = setupHarness();
    const snapshot: VenueSnapshot = {
      t: h.clock,
      readT: h.clock,
      positions: [
        { symbol: 'ETHUSDT', positionAmt: 0.05, entryPrice: 3000, liquidationPrice: 2000 },
        { symbol: 'ETHUSDT', positionAmt: 0.05, entryPrice: 3000, liquidationPrice: 2000 },
      ],
      openOrders: [],
      algoOrders: [],
    };

    await flattenStep(h.deps, h.memory, h.store.state, snapshot, []);
    expect(h.venue.callCount('marketOrder')).toBe(0);
    expect(h.logs.some((l) => l.event === 'live_flatten_unreadable' && l.data?.symbol === 'ETHUSDT')).toBe(true);
  });

  it('12. done needs the account read clean twice, settleMs apart', async () => {
    const h = setupHarness();

    const snap1 = await h.venue.readSnapshot();
    const res1 = await flattenStep(h.deps, h.memory, h.store.state, snap1, []);
    expect(res1).toBe('working');
    expect(h.memory.flattenCleanAt).toEqual({ requestedAt: 1_000_000, t: snap1.t });

    h.moveClock(4999);
    const snap2 = await h.venue.readSnapshot();
    const res2 = await flattenStep(h.deps, h.memory, h.store.state, snap2, []);
    expect(res2).toBe('working');
    expect(h.memory.flattenCleanAt).toEqual({ requestedAt: 1_000_000, t: snap1.t });

    h.setClock(1_005_000);
    const snap3 = await h.venue.readSnapshot();
    const res3 = await flattenStep(h.deps, h.memory, h.store.state, snap3, []);
    expect(res3).toBe('done');
    expect(h.store.state.flattenResult).toBe('done');
    expect(h.store.state.flattenHandledAt).toBe(1_005_000);
    expect(h.memory.flattenCleanAt).toBeNull();
  });

  it('13. a clean read that turns dirty starts over', async () => {
    const h = setupHarness();

    const snap1 = await h.venue.readSnapshot();
    await flattenStep(h.deps, h.memory, h.store.state, snap1, []);
    expect(h.memory.flattenCleanAt).toEqual({ requestedAt: 1_000_000, t: snap1.t });

    h.moveClock(1000);
    h.venue.seedPosition('BNBUSDT', 2.8, 100);
    const snap2 = await h.venue.readSnapshot();
    const res2 = await flattenStep(h.deps, h.memory, h.store.state, snap2, []);
    expect(res2).toBe('working');
    expect(h.venue.callCount('marketOrder')).toBe(1);
    expect(h.memory.flattenCleanAt).toBeNull();

    h.moveClock(1000);
    const snap3 = await h.venue.readSnapshot();
    const res3 = await flattenStep(h.deps, h.memory, h.store.state, snap3, []);
    expect(res3).toBe('working');
    expect(h.memory.flattenCleanAt).toEqual({ requestedAt: 1_000_000, t: snap3.t });

    h.moveClock(4999);
    const snap4 = await h.venue.readSnapshot();
    const res4 = await flattenStep(h.deps, h.memory, h.store.state, snap4, []);
    expect(res4).toBe('working');

    h.moveClock(1);
    const snap5 = await h.venue.readSnapshot();
    const res5 = await flattenStep(h.deps, h.memory, h.store.state, snap5, []);
    expect(res5).toBe('done');
  });

  it('13b. a slow first clean read does not shorten the settle window: the stamp is its end', async () => {
    const h = setupHarness();

    // The first clean read started at t and finished 3 s later.
    const raw = await h.venue.readSnapshot();
    const snap1: VenueSnapshot = { ...raw, readT: raw.t + 3000 };
    const res1 = await flattenStep(h.deps, h.memory, h.store.state, snap1, []);
    expect(res1).toBe('working');
    expect(h.memory.flattenCleanAt).toEqual({ requestedAt: 1_000_000, t: snap1.readT });

    // 5,000 ms after the read STARTED is only 2,000 after it ENDED: still working.
    h.setClock(raw.t + 5000);
    const snap2 = await h.venue.readSnapshot();
    const res2 = await flattenStep(h.deps, h.memory, h.store.state, snap2, []);
    expect(res2).toBe('working');
    expect(h.memory.flattenCleanAt).toEqual({ requestedAt: 1_000_000, t: snap1.readT });

    // 8,000 ms after the read started is 5,000 after it ended: done.
    h.setClock(raw.t + 8000);
    const snap3 = await h.venue.readSnapshot();
    const res3 = await flattenStep(h.deps, h.memory, h.store.state, snap3, []);
    expect(res3).toBe('done');
    expect(h.store.state.flattenResult).toBe('done');
    expect(h.memory.flattenCleanAt).toBeNull();
  });

  it('14. an active trade keeps the flatten working however clean the account reads', async () => {
    const h = setupHarness();
    const trade = makeTrade({ phase: 'closing', symbol: 'BNBUSDT' });
    h.store.putTrade(trade);

    const snap1 = await h.venue.readSnapshot();
    const res1 = await flattenStep(h.deps, h.memory, h.store.state, snap1, [trade]);
    expect(res1).toBe('working');
    expect(h.memory.flattenCleanAt).toBeNull();

    h.moveClock(10_000);
    const snap2 = await h.venue.readSnapshot();
    const res2 = await flattenStep(h.deps, h.memory, h.store.state, snap2, [trade]);
    expect(res2).toBe('working');
    expect(h.memory.flattenCleanAt).toBeNull();
  });

  it('15. after FLATTEN_GIVE_UP_MS a flatten that is not done is given up, not before', async () => {
    const h = setupHarness();
    h.venue.seedPosition('BNBUSDT', 2.8, 100);
    for (let i = 0; i < 5; i++) {
      h.venue.failNext('marketOrder', new FakeVenueError('paused', 'not_sent'));
    }

    h.setClock(1_299_999);
    const snap1 = await h.venue.readSnapshot();
    const res1 = await flattenStep(h.deps, h.memory, h.store.state, snap1, []);
    expect(res1).toBe('working');
    expect(h.store.state.flattenResult).toBeNull();

    h.setClock(1_300_000);
    const snap2 = await h.venue.readSnapshot();
    const res2 = await flattenStep(h.deps, h.memory, h.store.state, snap2, []);
    expect(res2).toBe('gave_up');
    expect(h.store.state.flattenResult).toBe('gave_up');
    expect(h.logs.some((l) => l.event === 'live_flatten_gave_up')).toBe(true);
  });

  it('16. a request that is not a number does nothing', async () => {
    const h = setupHarness();
    h.store.state.flattenRequestedAt = null;

    const snap = await h.venue.readSnapshot();
    const venueCallsBefore = h.venue.calls.length;

    const res = await flattenStep(h.deps, h.memory, h.store.state, snap, []);
    expect(res).toBe('working');
    expect(h.store.calls.markLiveFlattenHandled).toBeUndefined();
    expect(h.venue.calls.length).toBe(venueCallsBefore);
  });

  // ---- Added by the reviewer: rules the tests above did not pin. ----

  const REQUEST = flattenRequestId(1_000_000);

  /** A flatten row of the pending request, put in the store as it is. */
  function flattenRow(h: ReturnType<typeof setupHarness>, index: number, symbol: string, over: Partial<LiveOrderRecord>): LiveOrderRecord {
    const row: LiveOrderRecord = {
      ...newOrderRow({
        trade: { venue: 'demo', tradeId: REQUEST, symbol },
        kind: 'flatten',
        clientId: liveFlattenClientId(REQUEST, index),
        side: 'sell',
        qty: 2.8,
        triggerPrice: null,
        now: 1_000_000,
      }),
      ...over,
    };
    h.store.putOrder(row);
    return row;
  }

  const marketOrders = (h: ReturnType<typeof setupHarness>) => h.venue.calls.filter(([name]) => name === 'marketOrder');

  it('17. flattenRequestId writes the largest time it can, and the id of another time differs', () => {
    expect(flattenRequestId(2 ** 48 - 1)).toBe('00000000-0000-4000-8000-ffffffffffff');
    expect(flattenRequestId(0)).toBe('00000000-0000-4000-8000-000000000000');
    expect(flattenRequestId(1_000_001)).not.toBe(REQUEST);
  });

  it('18. a flatten row that was never sent (a crash before the send) is sent, once, under its own id', async () => {
    const h = setupHarness();
    h.venue.seedPosition('BNBUSDT', 2.8, 100);
    flattenRow(h, 0, 'BNBUSDT', {});
    h.moveClock(1000);
    await flattenStep(h.deps, h.memory, h.store.state, await h.venue.readSnapshot(), []);
    expect(marketOrders(h)).toHaveLength(1);
    expect(marketOrders(h)[0][1]).toEqual({ symbol: 'BNBUSDT', side: 'SELL', quantity: 2.8, reduceOnly: true, clientOrderId: liveFlattenClientId(REQUEST, 0) });
    expect(h.venue.positionOf('BNBUSDT')).toBe(0);
    expect((await h.store.listLiveOrdersOfTrade('demo', REQUEST)).length).toBe(1);
  });

  it('19. an open order on a coin an active trade holds is left alone', async () => {
    const h = setupHarness();
    const trade = makeTrade({ phase: 'closing', closeCause: 'paper_exit' });
    h.store.putTrade(trade);
    h.venue.openOrders.push({ symbol: 'BNBUSDT', clientOrderId: 'own-coin' }, { symbol: 'ETHUSDT', clientOrderId: 'orphan' });
    await flattenStep(h.deps, h.memory, h.store.state, await h.venue.readSnapshot(), [trade]);
    const cancels = h.venue.calls.filter(([name]) => name === 'cancelOpenOrders');
    expect(cancels).toEqual([['cancelOpenOrders', 'ETHUSDT']]);
    expect(h.venue.openOrders).toEqual([{ symbol: 'BNBUSDT', clientOrderId: 'own-coin' }]);
  });

  it('20. a coin whose flatten order has no outcome yet gets no second order, however new the snapshot', async () => {
    const h = setupHarness();
    h.venue.seedPosition('BNBUSDT', 2.8, 100);
    // Another instance holds the row, so this one cannot learn its outcome.
    flattenRow(h, 0, 'BNBUSDT', { status: 'unknown', sentAt: 1_000_000, attempts: 1, claimedBy: 'instance-zz', claimedAt: 1_000_000 });
    for (let i = 0; i < 3; i++) {
      h.moveClock(1000);
      expect(await flattenStep(h.deps, h.memory, h.store.state, await h.venue.readSnapshot(), [])).toBe('working');
    }
    expect(marketOrders(h)).toHaveLength(0);
    expect((await h.store.listLiveOrdersOfTrade('demo', REQUEST)).length).toBe(1);
  });

  it('21. two orphan coins in one pass get two orders with two ids, and both are closed', async () => {
    const h = setupHarness();
    h.venue.seedPosition('BNBUSDT', 2.8, 100);
    h.venue.seedPosition('ETHUSDT', -0.05, 3000);
    await flattenStep(h.deps, h.memory, h.store.state, await h.venue.readSnapshot(), []);
    const ids = marketOrders(h).map(([, arg]) => (arg as { clientOrderId: string; symbol: string }));
    expect(ids.map((a) => [a.symbol, a.clientOrderId])).toEqual([
      ['BNBUSDT', liveFlattenClientId(REQUEST, 0)],
      ['ETHUSDT', liveFlattenClientId(REQUEST, 1)],
    ]);
    expect(h.venue.positionOf('BNBUSDT')).toBe(0);
    expect(h.venue.positionOf('ETHUSDT')).toBe(0);
  });

  it('22. a request sends thirty orders at most: the thirtieth goes out, a thirty-first does not', async () => {
    const fill = (h: ReturnType<typeof setupHarness>, n: number) => {
      for (let i = 0; i < n; i++) {
        flattenRow(h, i, `COIN${Math.floor(i / 3)}USDT`, { status: 'rejected', reason: 'not_placed', sentAt: 1_000_000, attempts: 1, claimedBy: 'instance-a1', claimedAt: 1_000_000 });
      }
    };
    expect(FLATTEN_MAX_ORDERS).toBe(30);
    expect(FLATTEN_MAX_PER_COIN).toBe(3);

    const a = setupHarness();
    fill(a, 29);
    a.venue.seedPosition('ETHUSDT', -0.05, 3000);
    a.moveClock(1000);
    await flattenStep(a.deps, a.memory, a.store.state, await a.venue.readSnapshot(), []);
    expect(marketOrders(a)).toHaveLength(1);
    expect((marketOrders(a)[0][1] as { clientOrderId: string }).clientOrderId).toBe(liveFlattenClientId(REQUEST, 29));

    const b = setupHarness();
    fill(b, 30);
    b.venue.seedPosition('ETHUSDT', -0.05, 3000);
    b.moveClock(1000);
    await flattenStep(b.deps, b.memory, b.store.state, await b.venue.readSnapshot(), []);
    expect(marketOrders(b)).toHaveLength(0);
    expect((await b.store.listLiveOrdersOfTrade('demo', REQUEST)).length).toBe(30);
  });

  it('23. the flatten is not done while a stop, an open order or an order row of the request is left, although no position is', async () => {
    const run = async (prepare: (h: ReturnType<typeof setupHarness>) => void, each: (h: ReturnType<typeof setupHarness>) => void) => {
      const h = setupHarness();
      prepare(h);
      const seen: string[] = [];
      for (let i = 0; i < 4; i++) {
        h.moveClock(3000);
        each(h);
        seen.push(await flattenStep(h.deps, h.memory, h.store.state, await h.venue.readSnapshot(), []));
      }
      return { h, seen };
    };
    // A stop that cannot be cancelled.
    const stop = await run(
      (h) => h.venue.seedAlgo({ symbol: 'ETHUSDT', clientAlgoId: 'x' }),
      (h) => h.venue.failNext('cancelAlgoOrder', new FakeVenueError('x', 'unknown'))
    );
    expect(stop.seen).toEqual(['working', 'working', 'working', 'working']);
    expect(stop.h.store.state.flattenResult).toBeNull();
    // An open order that cannot be cancelled.
    const order = await run(
      (h) => h.venue.openOrders.push({ symbol: 'ETHUSDT', clientOrderId: 'y' }),
      (h) => h.venue.failNext('cancelOpenOrders', new FakeVenueError('x', 'unknown'))
    );
    expect(order.seen).toEqual(['working', 'working', 'working', 'working']);
    // An order row of the request whose outcome is not known.
    const row = await run(
      (h) => flattenRow(h, 0, 'BNBUSDT', { status: 'unknown', sentAt: 1_000_000, attempts: 1, claimedBy: 'instance-zz', claimedAt: 1_000_000 }),
      () => {}
    );
    expect(row.seen).toEqual(['working', 'working', 'working', 'working']);
    expect(row.h.memory.flattenCleanAt).toBeNull();
  });

  it('24. a clean read remembered for an earlier request does not finish this one', async () => {
    const h = setupHarness();
    h.memory.flattenCleanAt = { requestedAt: 5, t: 0 };
    h.moveClock(1000);
    const snapshot = await h.venue.readSnapshot();
    expect(await flattenStep(h.deps, h.memory, h.store.state, snapshot, [])).toBe('working');
    expect(h.memory.flattenCleanAt).toEqual({ requestedAt: 1_000_000, t: snapshot.t });
    expect(h.store.state.flattenResult).toBeNull();
  });
});
