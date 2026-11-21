// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  entrySideOf,
  exitSideOf,
  liveEntryClientId,
  liveStopClientId,
} from './plan';
import {
  FakeTradeStore,
  FakeTradeVenue,
  FakeVenueError,
} from './test-support';
import {
  TRADE_CONFIG_DEFAULTS,
  newOrderRow,
  type TradeDeps,
} from './trade-common';
import {
  enterTrade,
  protectTrade,
  settleEntry,
} from './trade-open';
import type {
  LiveTradeRecord,
} from './types';

interface Harness {
  store: FakeTradeStore;
  venue: FakeTradeVenue;
  deps: TradeDeps;
  clock: { now: number; set: (t: number) => void; advance: (ms: number) => void };
  logs: Array<{ event: string; data?: Record<string, unknown> }>;
  plannedTrade: (over?: Partial<LiveTradeRecord>) => LiveTradeRecord;
}

function createHarness(): Harness {
  const store = new FakeTradeStore();
  const venue = new FakeTradeVenue('demo');
  venue.setQuote('BNBUSDT', 99.99, 100);

  const clock = {
    now: 1_000_000,
    set(t: number) {
      this.now = t;
      venue.time = t;
    },
    advance(ms: number) {
      this.set(this.now + ms);
    },
  };
  venue.time = clock.now;

  const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];

  const deps: TradeDeps = {
    venue,
    store,
    owner: 'instance-a1',
    now: () => clock.now,
    config: { ...TRADE_CONFIG_DEFAULTS },
    log: (event, data) => {
      logs.push({ event, data });
    },
    stepOf: () => 0.01,
  };

  const plannedTrade = (over: Partial<LiveTradeRecord> = {}): LiveTradeRecord => {
    const trade: LiveTradeRecord = {
      venue: 'demo',
      tradeId: '0f8fad5b-d9cb-469f-a165-70867728950e',
      book: 't80d',
      ruleId: 'r1',
      engineVersion: 1,
      symbol: 'BNBUSDT',
      side: 'long',
      paper: {
        entryPrice: 100,
        entryT: 1_000_000,
        qty: 1,
        stopPrice: 98,
        signalBarT: null,
        reason: null,
      },
      active: true,
      phase: 'planned',
      endReason: null,
      plan: {
        touch: 100,
        stopPrice: 98,
        stopDistance: 0.02,
        buffer: 0.01,
        required: 10,
        mmr: 0.005,
        bracketMaxLeverage: 50,
        bracketNotionalCap: 50000,
        leverage: 28,
        availableBalance: 1000,
        marginInUse: 0,
        sizingBalance: 1000,
        baseMargin: 10,
        recoveryNotional: 0,
        margin: 10,
        capped: false,
        notional: 280,
        qty: 2.8,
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
      ...over,
    };
    store.putTrade(trade);
    return trade;
  };

  return { store, venue, deps, clock, logs, plannedTrade };
}

describe('trade-open', () => {
  it('1. enterTrade: the happy path sets isolated margin and leverage, confirms them, sends ONE entry and ends open', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    const snapshot = h.venue.snapshot();

    const result = await enterTrade(h.deps, trade, snapshot);

    expect(result.phase).toBe('open');
    expect(result.leverageConfirmed).toBe(28);
    expect(result.entry).toEqual({
      qty: 2.8,
      avgPrice: 100,
      t: h.venue.time,
    });
    expect(h.venue.positionOf('BNBUSDT')).toBe(2.8);

    const callNames = h.venue.calls.map((c) => c[0]);
    expect(callNames[0]).toBe('setIsolatedMargin');
    expect(callNames[1]).toBe('setLeverage');
    expect(callNames[2]).toBe('symbolConfig');

    const marketCalls = h.venue.calls.filter((c) => c[0] === 'marketOrder');
    expect(marketCalls.length).toBe(1);
    expect(marketCalls[0][1]).toEqual({
      symbol: 'BNBUSDT',
      side: 'BUY',
      quantity: 2.8,
      reduceOnly: false,
      clientOrderId: 'le-0f8fad5bd9cb469fa16570867728950e',
    });
  });

  it('2. enterTrade: a short enters with a SELL', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({
      side: 'short',
      paper: {
        entryPrice: 100,
        entryT: 1_000_000,
        qty: 1,
        stopPrice: 102,
        signalBarT: null,
        reason: null,
      },
      plan: {
        touch: 99.99,
        stopPrice: 102,
        stopDistance: 0.02,
        buffer: 0.01,
        required: 10,
        mmr: 0.005,
        bracketMaxLeverage: 50,
        bracketNotionalCap: 50000,
        leverage: 28,
        availableBalance: 1000,
        marginInUse: 0,
        sizingBalance: 1000,
        baseMargin: 10,
        recoveryNotional: 0,
        margin: 10,
        capped: false,
        notional: 280,
        qty: 2.8,
      },
    });
    const snapshot = h.venue.snapshot();

    const result = await enterTrade(h.deps, trade, snapshot);

    expect(result.phase).toBe('open');
    const marketCalls = h.venue.calls.filter((c) => c[0] === 'marketOrder');
    expect(marketCalls.length).toBe(1);
    expect((marketCalls[0][1] as { side: string }).side).toBe('SELL');
    expect(h.venue.positionOf('BNBUSDT')).toBe(-2.8);
  });

  it('3. enterTrade: a stale paper entry is ended and nothing is asked of the venue', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    h.clock.set(1_030_001);
    const snapshot = h.venue.snapshot();

    const result = await enterTrade(h.deps, trade, snapshot);

    expect(result.phase).toBe('ended');
    expect(result.endReason).toBe('stale');
    expect(result.active).toBe(false);
    expect(h.venue.calls.length).toBe(0);
  });

  it('4. enterTrade: a coin that is not clean is ended as venue_not_flat with no venue write', async () => {
    // Case A: seeded position
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.seedPosition('BNBUSDT', 1, 100);
      const snapshot = h.venue.snapshot();

      const result = await enterTrade(h.deps, trade, snapshot);

      expect(result.phase).toBe('ended');
      expect(result.endReason).toBe('venue_not_flat');
      expect(h.venue.callCount('setLeverage')).toBe(0);
      expect(h.venue.callCount('marketOrder')).toBe(0);
    }

    // Case B: seeded algo
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.seedAlgo({ symbol: 'BNBUSDT', clientAlgoId: 'other' });
      const snapshot = h.venue.snapshot();

      const result = await enterTrade(h.deps, trade, snapshot);

      expect(result.phase).toBe('ended');
      expect(result.endReason).toBe('venue_not_flat');
      expect(h.venue.callCount('setLeverage')).toBe(0);
      expect(h.venue.callCount('marketOrder')).toBe(0);
    }
  });

  it('5. enterTrade: a leverage that is refused, unconfirmed or different ends the trade and no entry is sent', async () => {
    // Case A: setLeverage throws
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.failNext('setLeverage', new FakeVenueError('x', 'refused', -4028));
      const snapshot = h.venue.snapshot();

      const result = await enterTrade(h.deps, trade, snapshot);

      expect(result.phase).toBe('ended');
      expect(result.endReason).toBe('leverage_refused');
      expect(h.venue.callCount('marketOrder')).toBe(0);
      const orders = await h.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
      expect(orders.length).toBe(0);
      expect(h.store.halted).toBeNull();
    }

    // Case B: symbolConfig throws
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.failNext('symbolConfig', new FakeVenueError('x', 'unknown'));
      const snapshot = h.venue.snapshot();

      const result = await enterTrade(h.deps, trade, snapshot);

      expect(result.phase).toBe('ended');
      expect(result.endReason).toBe('leverage_refused');
      expect(h.venue.callCount('marketOrder')).toBe(0);
      const orders = await h.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
      expect(orders.length).toBe(0);
      expect(h.store.halted).toBeNull();
    }

    // Case C: setIsolatedMargin throws
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.failNext('setIsolatedMargin', new FakeVenueError('x', 'refused', -4168));
      const snapshot = h.venue.snapshot();

      const result = await enterTrade(h.deps, trade, snapshot);

      expect(result.phase).toBe('ended');
      expect(result.endReason).toBe('leverage_refused');
      expect(h.venue.callCount('marketOrder')).toBe(0);
      const orders = await h.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
      expect(orders.length).toBe(0);
      expect(h.store.halted).toBeNull();
    }

    // Case D: symbolConfig reports different leverage
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.symbolConfig = async (symbol: string) => ({
        symbol,
        marginType: 'ISOLATED',
        leverage: 20,
        maxNotionalValue: null,
      });
      const snapshot = h.venue.snapshot();

      const result = await enterTrade(h.deps, trade, snapshot);

      expect(result.phase).toBe('ended');
      expect(result.endReason).toBe('leverage_refused');
      expect(h.venue.callCount('marketOrder')).toBe(0);
      const orders = await h.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
      expect(orders.length).toBe(0);
      expect(h.store.halted).toBeNull();
    }
  });

  it('6. enterTrade: a coin that stays on cross margin halts as margin_mode and no entry is sent', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    h.venue.symbolConfig = async (symbol: string) => ({
      symbol,
      marginType: 'CROSSED',
      leverage: 28,
      maxNotionalValue: null,
    });
    const snapshot = h.venue.snapshot();

    const result = await enterTrade(h.deps, trade, snapshot);

    expect(result.phase).toBe('ended');
    expect(result.endReason).toBe('leverage_refused');
    expect(h.store.halted).toBe('margin_mode');
    expect(h.venue.callCount('marketOrder')).toBe(0);
  });

  it('7. enterTrade: an entry that grew stale while the leverage was being set is not sent', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    const origSetLeverage = h.venue.setLeverage.bind(h.venue);
    h.venue.setLeverage = async (symbol: string, leverage: number) => {
      const res = await origSetLeverage(symbol, leverage);
      h.clock.set(1_030_001);
      return res;
    };
    const snapshot = h.venue.snapshot();

    const result = await enterTrade(h.deps, trade, snapshot);

    expect(result.phase).toBe('ended');
    expect(result.endReason).toBe('stale');
    expect(h.venue.callCount('marketOrder')).toBe(0);
    const orders = await h.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    expect(orders.length).toBe(0);
  });

  it('8. enterTrade: when another pass moved the trade on, nothing is sent', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    h.store.transitionLiveTrade = async () => null;
    const snapshot = h.venue.snapshot();

    const result = await enterTrade(h.deps, trade, snapshot);

    expect(result).toBe(trade);
    expect(h.venue.callCount('marketOrder')).toBe(0);
  });

  it('9. enterTrade and the other two make no call for a trade in another phase', async () => {
    const h = createHarness();
    const tradeOpen = h.plannedTrade({ phase: 'open' });
    const tradePlanned = h.plannedTrade({ tradeId: '1f8fad5b-d9cb-469f-a165-70867728950e', phase: 'planned' });
    const tradeProtected = h.plannedTrade({ tradeId: '2f8fad5b-d9cb-469f-a165-70867728950e', phase: 'protected' });
    const snapshot = h.venue.snapshot();

    const res1 = await enterTrade(h.deps, tradeOpen, snapshot);
    expect(res1).toBe(tradeOpen);
    expect(h.venue.calls.length).toBe(0);
    expect(Object.keys(h.store.calls).length).toBe(0);

    const res2 = await settleEntry(h.deps, tradePlanned);
    expect(res2).toBe(tradePlanned);
    expect(h.venue.calls.length).toBe(0);
    expect(Object.keys(h.store.calls).length).toBe(0);

    const res3 = await protectTrade(h.deps, tradeProtected, snapshot, false);
    expect(res3).toBe(tradeProtected);
    expect(h.venue.calls.length).toBe(0);
    expect(Object.keys(h.store.calls).length).toBe(0);
  });

  it('10. settleEntry: an entry the venue refuses ends the trade as entry_refused, and one it never got as entry_not_placed', async () => {
    // Refused
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.failNext('marketOrder', new FakeVenueError('Margin is insufficient.', 'refused', -2019));
      const snapshot = h.venue.snapshot();

      const result = await enterTrade(h.deps, trade, snapshot);

      expect(result.phase).toBe('ended');
      expect(result.endReason).toBe('entry_refused');
      expect(h.venue.positionOf('BNBUSDT')).toBe(0);
    }

    // Not sent
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.failNext('marketOrder', new FakeVenueError('paused', 'not_sent'));
      const snapshot = h.venue.snapshot();

      const result = await enterTrade(h.deps, trade, snapshot);

      expect(result.phase).toBe('ended');
      expect(result.endReason).toBe('entry_not_placed');
    }
  });

  it('11. settleEntry: an entry of unknown outcome is never sent again, stays entering, and is found filled by the next call', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    const snapshot = h.venue.snapshot();

    let orderVisible = false;
    const realMarketOrder = h.venue.marketOrder.bind(h.venue);
    h.venue.marketOrder = async (args) => {
      await realMarketOrder(args);
      throw new FakeVenueError('timeout', 'unknown');
    };

    const realOrderByClientId = h.venue.orderByClientId.bind(h.venue);
    h.venue.orderByClientId = async (symbol: string, clientOrderId: string) => {
      if (!orderVisible) {
        return null;
      }
      return realOrderByClientId(symbol, clientOrderId);
    };

    const afterEnter = await enterTrade(h.deps, trade, snapshot);

    expect(afterEnter.phase).toBe('entering');
    expect(h.venue.positionOf('BNBUSDT')).toBe(2.8);
    expect(h.venue.callCount('marketOrder')).toBe(1);

    orderVisible = true;
    const afterSettle = await settleEntry(h.deps, afterEnter);

    expect(afterSettle.phase).toBe('open');
    expect(afterSettle.entry?.qty).toBe(2.8);
    expect(afterSettle.entry?.avgPrice).toBe(100);
    expect(h.venue.callCount('marketOrder')).toBe(1);
  });

  it('12. settleEntry: an entry of unknown outcome that the venue never got ends as entry_not_placed only after the backoff', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    const snapshot = h.venue.snapshot();

    h.venue.failNext('marketOrder', new FakeVenueError('timeout', 'unknown'));

    const afterEnter = await enterTrade(h.deps, trade, snapshot);
    expect(afterEnter.phase).toBe('entering');

    h.clock.set(1_029_999);
    const settle1 = await settleEntry(h.deps, afterEnter);
    expect(settle1.phase).toBe('entering');

    h.clock.set(1_030_000);
    const settle2 = await settleEntry(h.deps, settle1);
    expect(settle2.phase).toBe('ended');
    expect(settle2.endReason).toBe('entry_not_placed');
    expect(settle2.active).toBe(false);
    expect(h.venue.callCount('marketOrder')).toBe(1);
  });

  it('13. settleEntry: an unresolved entry halts after unresolvedHaltMs and stays entering', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    const snapshot = h.venue.snapshot();

    h.venue.failNext('marketOrder', new FakeVenueError('timeout', 'unknown'));
    h.venue.orderByClientId = async () => {
      throw new FakeVenueError('network error', 'unknown');
    };

    const enteringTrade = await enterTrade(h.deps, trade, snapshot);
    expect(enteringTrade.phase).toBe('entering');

    h.clock.set(1_119_999);
    const s1 = await settleEntry(h.deps, enteringTrade);
    expect(h.store.halted).toBeNull();
    expect(s1.phase).toBe('entering');

    h.clock.set(1_120_000);
    const s2 = await settleEntry(h.deps, enteringTrade);
    expect(h.store.halted).toBe('unresolved_order');
    expect(s2.phase).toBe('entering');
  });

  it('14. settleEntry: after a crash before the send, a fresh entry is sent and a stale one is given up', async () => {
    // Fresh
    {
      const h = createHarness();
      const trade = h.plannedTrade({ phase: 'entering' });
      const entryClientId = liveEntryClientId(trade.tradeId);
      const row = newOrderRow({
        trade,
        kind: 'entry',
        clientId: entryClientId,
        side: entrySideOf(trade.side),
        qty: trade.plan!.qty,
        triggerPrice: null,
        now: h.clock.now,
      });
      await h.store.insertLiveOrder(row);

      h.clock.set(1_010_000);
      const res = await settleEntry(h.deps, trade);

      expect(h.venue.callCount('marketOrder')).toBe(1);
      expect(res.phase).toBe('open');
    }

    // Stale
    {
      const h = createHarness();
      const trade = h.plannedTrade({ phase: 'entering' });
      const entryClientId = liveEntryClientId(trade.tradeId);
      const row = newOrderRow({
        trade,
        kind: 'entry',
        clientId: entryClientId,
        side: entrySideOf(trade.side),
        qty: trade.plan!.qty,
        triggerPrice: null,
        now: h.clock.now,
      });
      await h.store.insertLiveOrder(row);

      h.clock.set(1_030_001);
      const res = await settleEntry(h.deps, trade);

      expect(h.venue.callCount('marketOrder')).toBe(0);
      const order = await h.store.getLiveOrder(trade.venue, entryClientId);
      expect(order?.status).toBe('rejected');
      expect(order?.reason).toBe('abandoned');
      expect(res.phase).toBe('ended');
      expect(res.endReason).toBe('entry_not_placed');
    }
  });

  it('15. protectTrade: places ONE reduce-only stop for the whole position at the paper stop and ends protected', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    const snap1 = h.venue.snapshot();
    const openTrade = await enterTrade(h.deps, trade, snap1);
    expect(openTrade.phase).toBe('open');

    h.clock.set(1_001_000);
    const snap2 = h.venue.snapshot();

    const protectedTrade = await protectTrade(h.deps, openTrade, snap2, false);

    expect(protectedTrade.phase).toBe('protected');
    expect(protectedTrade.stop).toEqual({
      clientAlgoId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
      algoId: expect.any(Number),
      triggerPrice: 98,
      qty: 2.8,
      seq: 0,
      confirmedAt: 1_001_000,
    });
    expect(String(protectedTrade.stop?.algoId).length).toBe(16);
    expect(protectedTrade.venueLiqPrice).toBe(snap2.positions[0].liquidationPrice);

    const stopCalls = h.venue.calls.filter((c) => c[0] === 'stopMarketOrder');
    expect(stopCalls.length).toBe(1);
    expect(stopCalls[0][1]).toEqual({
      symbol: 'BNBUSDT',
      side: 'SELL',
      triggerPrice: 98,
      quantity: 2.8,
      clientAlgoId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
    });

    const openAlgos = h.venue.algosOf('BNBUSDT').filter((a) => a.algoStatus === 'NEW');
    expect(openAlgos.length).toBe(1);
    expect(openAlgos[0].clientAlgoId).toBe('ls0-0f8fad5bd9cb469fa16570867728950e');
  });

  it('16. protectTrade: a snapshot taken before the trade last changed says nothing: no call', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({
      phase: 'open',
      updatedAt: 1_001_000,
      entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
    });
    h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);

    h.clock.set(1_001_000);
    const snapshot = h.venue.snapshot();
    expect(snapshot.t).toBe(trade.updatedAt);

    const result = await protectTrade(h.deps, trade, snapshot, false);

    expect(result).toBe(trade);
    expect(h.venue.callCount('stopMarketOrder')).toBe(0);
  });

  it('17. protectTrade: a price already through the stop closes the position at once for stop_through, with no halt', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({
      phase: 'open',
      updatedAt: 1_000_000,
      entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
    });
    h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
    h.clock.set(1_001_000);
    h.venue.setQuote('BNBUSDT', 97.5, 97.51);
    const snapshot = h.venue.snapshot();

    const result = await protectTrade(h.deps, trade, snapshot, false);

    expect(result.phase).toBe('closing');
    expect(result.closeCause).toBe('stop_through');
    expect(h.store.halted).toBeNull();
  });

  it('18. protectTrade: a stop the venue refuses for another reason closes the position and halts', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({
      phase: 'open',
      updatedAt: 1_000_000,
      entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
    });
    h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
    h.clock.set(1_001_000);
    h.venue.failNext('stopMarketOrder', new FakeVenueError('x', 'refused', -1111));
    const snapshot = h.venue.snapshot();

    const result = await protectTrade(h.deps, trade, snapshot, false);

    expect(result.phase).toBe('closing');
    expect(result.closeCause).toBe('stop_refused');
    expect(h.store.halted).toBe('stop_refused');
  });

  it('19. protectTrade: a stop of unknown outcome is asked about, never sent twice', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({
      phase: 'open',
      updatedAt: 1_000_000,
      entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
    });
    h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);

    const origStopMarketOrder = h.venue.stopMarketOrder.bind(h.venue);
    h.venue.stopMarketOrder = async (args) => {
      await origStopMarketOrder(args);
      throw new FakeVenueError('timeout', 'unknown');
    };

    h.clock.set(1_001_000);
    const snap1 = h.venue.snapshot();

    const res1 = await protectTrade(h.deps, trade, snap1, false);
    expect(res1.phase).toBe('open');
    expect(h.venue.callCount('stopMarketOrder')).toBe(1);

    h.clock.set(1_002_000);
    const snap2 = h.venue.snapshot();

    const res2 = await protectTrade(h.deps, res1, snap2, false);
    expect(res2.phase).toBe('protected');
    expect(h.venue.callCount('stopMarketOrder')).toBe(1);
  });

  it('20. protectTrade: a stop that never reached the venue is replaced by the next seq, and the position is closed when none works before the naked limit', async () => {
    // Scenario 1: first fail, second works
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);

      h.venue.failNext('stopMarketOrder', new FakeVenueError('not sent', 'not_sent'));
      h.clock.set(1_001_000);
      const snap1 = h.venue.snapshot();

      const res1 = await protectTrade(h.deps, trade, snap1, false);
      expect(res1.phase).toBe('open');
      const stops = await h.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
      expect(stops.length).toBe(1);
      expect(stops[0].status).toBe('rejected');

      h.clock.set(1_002_000);
      const snap2 = h.venue.snapshot();
      const res2 = await protectTrade(h.deps, res1, snap2, false);
      expect(res2.phase).toBe('protected');
      expect(res2.stop?.seq).toBe(1);
      expect(res2.stop?.clientAlgoId).toBe('ls1-0f8fad5bd9cb469fa16570867728950e');
    }

    // Scenario 2: every send throws not_sent, naked limit reached
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
      h.venue.stopMarketOrder = async () => {
        throw new FakeVenueError('network down', 'not_sent');
      };

      h.clock.set(1_015_000);
      const snap = h.venue.snapshot();

      const res = await protectTrade(h.deps, trade, snap, false);
      expect(res.phase).toBe('closing');
      expect(res.closeCause).toBe('no_stop_timeout');
      expect(h.store.halted).toBe('stop_refused');
    }
  });

  it('21. protectTrade: the venue\'s liquidation price inside the stop closes the position and halts', async () => {
    // Inside stop
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
      h.clock.set(1_001_000);
      const baseSnap = h.venue.snapshot();
      const snapInside = {
        ...baseSnap,
        positions: [{ ...baseSnap.positions[0], liquidationPrice: 97.9 }],
      };

      const res = await protectTrade(h.deps, trade, snapInside, false);
      expect(res.phase).toBe('closing');
      expect(res.closeCause).toBe('liq_inside_stop');
      expect(h.store.halted).toBe('liq_inside_stop');
    }

    // Unknown liquidation price (0)
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
      h.clock.set(1_001_000);
      const baseSnap = h.venue.snapshot();
      const snapZero = {
        ...baseSnap,
        positions: [{ ...baseSnap.positions[0], liquidationPrice: 0 }],
      };

      const res = await protectTrade(h.deps, trade, snapZero, false);
      expect(res.phase).toBe('protected');
      expect(res.venueLiqPrice).toBeNull();
    }
  });

  it('22. protectTrade: the paper position closed before the stop was placed: close for paper_exit, no stop is sent', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({
      phase: 'open',
      updatedAt: 1_000_000,
      entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
    });
    h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
    h.clock.set(1_001_000);
    const snap = h.venue.snapshot();

    const res = await protectTrade(h.deps, trade, snap, true);

    expect(res.phase).toBe('closing');
    expect(res.closeCause).toBe('paper_exit');
    expect(h.venue.callCount('stopMarketOrder')).toBe(0);
  });

  it('23. protectTrade: a position that is gone is a liquidation when the venue lists a forced order, and a mismatch otherwise, and both halt', async () => {
    // Case A: liquidation
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
      h.venue.liquidate('BNBUSDT', 96.9);
      h.clock.set(1_001_000);
      const snap = h.venue.snapshot();

      const res = await protectTrade(h.deps, trade, snap, false);
      expect(res.phase).toBe('closing');
      expect(res.closeCause).toBe('liquidated');
      expect(h.store.halted).toBe('liquidated');
    }

    // Case B: mismatch (closed directly on venue)
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
      await h.venue.marketOrder({
        symbol: 'BNBUSDT',
        side: 'SELL',
        quantity: 2.8,
        reduceOnly: true,
        clientOrderId: 'direct-close',
      });
      h.clock.set(1_001_000);
      const snap = h.venue.snapshot();

      const res = await protectTrade(h.deps, trade, snap, false);
      expect(res.phase).toBe('closing');
      expect(res.closeCause).toBe('flatten');
      expect(h.store.halted).toBe('position_mismatch');
    }

    // Case C: forceOrders throws
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.venue.failNext('forceOrders', new FakeVenueError('timeout', 'unknown'));
      h.clock.set(1_001_000);
      const snap = h.venue.snapshot();

      const res = await protectTrade(h.deps, trade, snap, false);
      expect(res).toBe(trade);
      expect(h.store.halted).toBeNull();
    }
  });

  it('24. protectTrade: no stop is placed on a position of the wrong side or on one that cannot be read', async () => {
    // Wrong side
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.venue.seedPosition('BNBUSDT', -2.8, 100, 28);
      h.clock.set(1_001_000);
      const snap = h.venue.snapshot();

      const res = await protectTrade(h.deps, trade, snap, false);
      expect(res).toBe(trade);
      expect(h.venue.callCount('stopMarketOrder')).toBe(0);
      expect(h.logs.some((l) => l.event === 'live_position_wrong_side')).toBe(true);
    }

    // Two rows for the coin in the snapshot
    {
      const h = createHarness();
      const trade = h.plannedTrade({
        phase: 'open',
        updatedAt: 1_000_000,
        entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
      });
      h.clock.set(1_001_000);
      const baseSnap = h.venue.snapshot();
      const snapTwoRows = {
        ...baseSnap,
        positions: [
          { symbol: 'BNBUSDT', positionAmt: 1.4, entryPrice: 100, liquidationPrice: 90 },
          { symbol: 'BNBUSDT', positionAmt: 1.4, entryPrice: 100, liquidationPrice: 90 },
        ],
      };

      const res = await protectTrade(h.deps, trade, snapTwoRows, false);
      expect(res).toBe(trade);
      expect(h.venue.callCount('stopMarketOrder')).toBe(0);
    }
  });

  it('25. protectTrade: after nine failed stops the tenth seq is not tried: the position is closed and the follower halted', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({
      phase: 'open',
      updatedAt: 1_000_000,
      entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 },
    });
    h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);

    for (let seq = 0; seq < 10; seq++) {
      const clientId = liveStopClientId(trade.tradeId, seq);
      const row = newOrderRow({
        trade,
        kind: 'stop',
        clientId,
        side: exitSideOf(trade.side),
        qty: 2.8,
        triggerPrice: trade.plan!.stopPrice,
        now: 1_000_000 + seq * 100,
      });
      row.status = 'rejected';
      row.reason = 'not_placed';
      h.store.putOrder(row);
    }

    h.clock.set(1_005_000);
    const snap = h.venue.snapshot();

    const res = await protectTrade(h.deps, trade, snap, false);

    expect(res.phase).toBe('closing');
    expect(res.closeCause).toBe('stop_refused');
    expect(h.store.halted).toBe('stop_refused');
    expect(h.venue.callCount('stopMarketOrder')).toBe(0);
  });
});
