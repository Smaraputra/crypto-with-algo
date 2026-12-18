// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { VenueSnapshot } from './ports';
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
  LiveOrderRecord,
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
    flatSeenAt: new Map(),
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

      // The venue client refused to send: nothing is used up. The trade stays entering and the
      // same row is sent by the next pass while the entry is fresh.
      expect(result.phase).toBe('entering');
      const row = await h.store.getLiveOrder('demo', liveEntryClientId(trade.tradeId));
      expect(row).toMatchObject({ status: 'pending', sentAt: null, attempts: 0 });
      h.clock.set(1_002_000);
      const next = await settleEntry(h.deps, result);
      expect(next.phase).toBe('open');
      expect(h.venue.callCount('marketOrder')).toBe(2);
    }

    // Not sent for longer than the entry lag: given up, ended as entry_not_placed.
    {
      const h = createHarness();
      const trade = h.plannedTrade();
      h.venue.failNext('marketOrder', new FakeVenueError('paused', 'not_sent'));
      const result = await enterTrade(h.deps, trade, h.venue.snapshot());
      expect(result.phase).toBe('entering');
      h.clock.set(1_030_001);
      const late = await settleEntry(h.deps, result);
      expect(late).toMatchObject({ phase: 'ended', endReason: 'entry_not_placed' });
      expect(h.venue.callCount('marketOrder')).toBe(1);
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
      // The venue client refused to send: the row is unsent again, it used up no seq.
      expect(stops[0]).toMatchObject({ status: 'pending', sentAt: null, attempts: 0 });

      h.clock.set(1_002_000);
      const snap2 = h.venue.snapshot();
      const res2 = await protectTrade(h.deps, res1, snap2, false);
      expect(res2.phase).toBe('protected');
      expect(res2.stop?.seq).toBe(0);
      expect(res2.stop?.clientAlgoId).toBe('ls0-0f8fad5bd9cb469fa16570867728950e');
      expect((await h.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId)).length).toBe(1);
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
      h.clock.set(1_003_000);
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
      h.clock.set(1_003_000);
      const snap = h.venue.snapshot();

      // The first flat read is recorded and waited through; the position is called gone only
      // after it has read flat for mismatchConfirmMs.
      const res = await protectTrade(h.deps, trade, snap, false);
      expect(res).toBe(trade);
      expect(h.store.halted).toBeNull();
      expect(h.deps.flatSeenAt.get(trade.tradeId)).toBeTypeOf('number');

      h.clock.set(1_006_999);
      const stillWaiting = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
      expect(stillWaiting).toBe(trade);
      expect(h.store.halted).toBeNull();

      h.clock.set(1_007_000);
      const res2 = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
      expect(res2.phase).toBe('closing');
      expect(res2.closeCause).toBe('flatten');
      expect(h.store.halted).toBe('position_mismatch');
      expect(h.deps.flatSeenAt.has(trade.tradeId)).toBe(false);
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
      h.clock.set(1_003_000);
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

  // ---- Added by the reviewer: rules the tests above did not pin. ----

  const TID = '0f8fad5b-d9cb-469f-a165-70867728950e';
  const HEX = '0f8fad5bd9cb469fa16570867728950e';

  /** An entry row in a given state, put in the store as it is. */
  function entryRow(h: Harness, trade: LiveTradeRecord, over: Partial<LiveOrderRecord>): LiveOrderRecord {
    const row: LiveOrderRecord = {
      ...newOrderRow({
        trade,
        kind: 'entry',
        clientId: liveEntryClientId(trade.tradeId),
        side: entrySideOf(trade.side),
        qty: trade.plan!.qty,
        triggerPrice: null,
        now: 1_000_000,
      }),
      ...over,
    };
    h.store.putOrder(row);
    return row;
  }

  /** A stop row in a given state, put in the store as it is. */
  function stopRow(h: Harness, trade: LiveTradeRecord, seq: number, over: Partial<LiveOrderRecord>): LiveOrderRecord {
    const row: LiveOrderRecord = {
      ...newOrderRow({
        trade,
        kind: 'stop',
        clientId: liveStopClientId(trade.tradeId, seq),
        side: exitSideOf(trade.side),
        qty: 2.8,
        triggerPrice: trade.plan!.stopPrice,
        now: 1_000_000 + seq * 100,
      }),
      ...over,
    };
    h.store.putOrder(row);
    return row;
  }

  /** An open long trade that holds 2.8 on the venue, entered at 1_000_000. */
  function openLong(h: Harness, over: Partial<LiveTradeRecord> = {}): LiveTradeRecord {
    const trade = h.plannedTrade({ phase: 'open', entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 }, ...over });
    h.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
    return trade;
  }

  it('26. enterTrade: a row without a plan is ended as bad_input and nothing is asked of the venue', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ plan: null });
    const res = await enterTrade(h.deps, trade, h.venue.snapshot());
    expect(res).toMatchObject({ phase: 'ended', endReason: 'bad_input', active: false });
    expect(h.venue.calls).toEqual([]);
    expect(h.store.orders.size).toBe(0);
  });

  it('27. enterTrade: an entry exactly maxEntryLagMs old is still followed, one millisecond older is not', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    h.clock.set(1_030_000);
    const res = await enterTrade(h.deps, trade, h.venue.snapshot());
    expect(res.phase).toBe('open');
    expect(h.venue.callCount('marketOrder')).toBe(1);

    const late = createHarness();
    const lateTrade = late.plannedTrade();
    late.clock.set(1_030_001);
    expect((await enterTrade(late.deps, lateTrade, late.venue.snapshot())).endReason).toBe('stale');
  });

  it('28. enterTrade: the entry is sent once, for the planned quantity and never the paper quantity, after the trade is entering', async () => {
    const h = createHarness();
    const trade = h.plannedTrade();
    const phasesAtSend: string[] = [];
    const original = h.venue.marketOrder.bind(h.venue);
    h.venue.marketOrder = async (args) => {
      phasesAtSend.push(h.store.trade('demo', TID).phase);
      return original(args);
    };
    await enterTrade(h.deps, trade, h.venue.snapshot());
    expect(phasesAtSend).toEqual(['entering']);
    const sent = h.venue.calls.filter((c) => c[0] === 'marketOrder');
    expect(sent).toHaveLength(1);
    expect((sent[0][1] as { quantity: number }).quantity).toBe(2.8);
    expect(h.store.trade('demo', TID).leverageConfirmed).toBe(28);
    expect(h.store.trade('demo', TID).leverageConfirmedAt).toBe(1_000_000);
  });

  it('29. settleEntry: an entering trade without an entry row is ended as entry_not_placed', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ phase: 'entering' });
    const res = await settleEntry(h.deps, trade);
    expect(res).toMatchObject({ phase: 'ended', endReason: 'entry_not_placed', active: false });
    expect(h.venue.calls).toEqual([]);
  });

  it('30. settleEntry: a partial entry opens the trade with what filled, at the time the venue gave', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ phase: 'entering' });
    entryRow(h, trade, { status: 'partial', sentAt: 1_000_400, attempts: 1, claimedBy: 'instance-a1', claimedAt: 1_000_400, executedQty: 1.4, avgPrice: 100.02, venueOrderId: 3547374562, venueT: 1_000_500 });
    h.clock.set(1_010_000);
    const res = await settleEntry(h.deps, trade);
    expect(res.phase).toBe('open');
    expect(res.entry).toEqual({ qty: 1.4, avgPrice: 100.02, t: 1_000_500 });
    expect(h.venue.calls).toEqual([]);
    expect(h.logs.some((l) => l.event === 'live_entry_filled')).toBe(true);

    // Without a venue time the time of the send stands in, never the time of this pass.
    const h2 = createHarness();
    const trade2 = h2.plannedTrade({ phase: 'entering' });
    entryRow(h2, trade2, { status: 'filled', sentAt: 1_000_400, attempts: 1, claimedBy: 'instance-a1', claimedAt: 1_000_400, executedQty: 2.8, avgPrice: 100, venueOrderId: 3547374562, venueT: null });
    h2.clock.set(1_010_000);
    expect((await settleEntry(h2.deps, trade2)).entry).toEqual({ qty: 2.8, avgPrice: 100, t: 1_000_400 });
  });

  it('31. settleEntry: an entry the venue ended without a fill ends the trade as entry_no_fill', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ phase: 'entering' });
    entryRow(h, trade, { status: 'cancelled', reason: 'no_fill', sentAt: 1_000_400, attempts: 1, claimedBy: 'instance-a1', claimedAt: 1_000_400, venueOrderId: 3547374562 });
    const res = await settleEntry(h.deps, trade);
    expect(res).toMatchObject({ phase: 'ended', endReason: 'entry_no_fill', active: false });
    expect(h.store.halted).toBeNull();
  });

  it('32. settleEntry: a fill recorded without its numbers never opens the trade, and halts when it lasts', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ phase: 'entering' });
    entryRow(h, trade, { status: 'filled', sentAt: 1_000_000, attempts: 1, claimedBy: 'instance-a1', claimedAt: 1_000_000, executedQty: null, avgPrice: null });
    h.clock.set(1_119_999);
    expect((await settleEntry(h.deps, trade)).phase).toBe('entering');
    expect(h.store.halted).toBeNull();
    h.clock.set(1_120_000);
    expect((await settleEntry(h.deps, trade)).phase).toBe('entering');
    expect(h.store.halted).toBe('unresolved_order');
  });

  it('33. protectTrade: a row that is open without an entry or a plan is logged and left alone', async () => {
    for (const over of [{ entry: null }, { plan: null }] as Partial<LiveTradeRecord>[]) {
      const h = createHarness();
      const trade = openLong(h, over);
      h.clock.set(1_001_000);
      const res = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
      expect(res).toBe(trade);
      expect(h.venue.calls).toEqual([]);
      expect(h.logs.map((l) => l.event)).toEqual(['live_trade_unreadable']);
    }
  });

  it('34. protectTrade: after a partial entry the stop covers what the venue holds, and the trade records that quantity', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ phase: 'open', entry: { qty: 1.4, avgPrice: 100, t: 1_000_000 } });
    h.venue.seedPosition('BNBUSDT', 1.4, 100, 28);
    h.clock.set(1_001_000);
    const res = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
    expect(res.phase).toBe('protected');
    expect(res.stop).toMatchObject({ qty: 1.4, seq: 0, triggerPrice: 98 });
    const sent = h.venue.calls.filter((c) => c[0] === 'stopMarketOrder');
    expect(sent).toHaveLength(1);
    expect(sent[0][1]).toMatchObject({ quantity: 1.4, side: 'SELL' });
  });

  it('35. protectTrade: a short gets a BUY stop for the size of its position, and a short that reads long is left alone', async () => {
    const h = createHarness();
    const base = h.plannedTrade();
    const trade = h.plannedTrade({
      side: 'short',
      phase: 'open',
      entry: { qty: 2.8, avgPrice: 99.99, t: 1_000_000 },
      paper: { ...base.paper, stopPrice: 102 },
      plan: { ...base.plan!, stopPrice: 102 },
    });
    h.venue.seedPosition('BNBUSDT', -2.8, 99.99, 28);
    h.clock.set(1_001_000);
    const res = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
    expect(res.phase).toBe('protected');
    const sent = h.venue.calls.filter((c) => c[0] === 'stopMarketOrder');
    expect(sent).toHaveLength(1);
    expect(sent[0][1]).toEqual({ symbol: 'BNBUSDT', side: 'BUY', triggerPrice: 102, quantity: 2.8, clientAlgoId: `ls0-${HEX}` });

    const w = createHarness();
    const wBase = w.plannedTrade();
    const wTrade = w.plannedTrade({
      side: 'short',
      phase: 'open',
      entry: { qty: 2.8, avgPrice: 99.99, t: 1_000_000 },
      paper: { ...wBase.paper, stopPrice: 102 },
      plan: { ...wBase.plan!, stopPrice: 102 },
    });
    w.venue.seedPosition('BNBUSDT', 2.8, 100, 28);
    w.clock.set(1_001_000);
    const wRes = await protectTrade(w.deps, wTrade, w.venue.snapshot(), false);
    expect(wRes).toBe(wTrade);
    expect(w.venue.callCount('stopMarketOrder')).toBe(0);
    expect(w.logs.some((l) => l.event === 'live_position_wrong_side')).toBe(true);
  });

  it('36. protectTrade: the stop sits at the PLAN stop price (on the tick), not at the raw paper stop', async () => {
    const h = createHarness();
    const base = h.plannedTrade();
    const trade = openLong(h, { paper: { ...base.paper, stopPrice: 98.013 }, plan: { ...base.plan!, stopPrice: 98.01 } });
    h.clock.set(1_001_000);
    const res = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
    expect(res.stop?.triggerPrice).toBe(98.01);
    const sent = h.venue.calls.filter((c) => c[0] === 'stopMarketOrder');
    expect((sent[0][1] as { triggerPrice: number }).triggerPrice).toBe(98.01);
  });

  it('37. protectTrade: a stop row already refused in an earlier pass is acted on without another stop', async () => {
    // Through the price: close, no halt.
    const a = createHarness();
    const tradeA = openLong(a);
    stopRow(a, tradeA, 0, { status: 'rejected', reason: 'venue_refused', venueCode: -2021, sentAt: 1_000_100, attempts: 1 });
    a.clock.set(1_001_000);
    const resA = await protectTrade(a.deps, tradeA, a.venue.snapshot(), false);
    expect(resA).toMatchObject({ phase: 'closing', closeCause: 'stop_through' });
    expect(a.store.halted).toBeNull();
    expect(a.venue.callCount('stopMarketOrder')).toBe(0);

    // Refused for another reason: close and halt.
    const b = createHarness();
    const tradeB = openLong(b);
    stopRow(b, tradeB, 0, { status: 'rejected', reason: 'venue_refused', venueCode: -1111, sentAt: 1_000_100, attempts: 1 });
    b.clock.set(1_001_000);
    const resB = await protectTrade(b.deps, tradeB, b.venue.snapshot(), false);
    expect(resB).toMatchObject({ phase: 'closing', closeCause: 'stop_refused' });
    expect(b.store.halted).toBe('stop_refused');
    expect(b.venue.callCount('stopMarketOrder')).toBe(0);
  });

  it('38. protectTrade: the tenth stop (seq 9) is still tried after nine that never reached the venue, and its seq is read from its id', async () => {
    const h = createHarness();
    const trade = openLong(h);
    for (let seq = 0; seq < 9; seq++) {
      stopRow(h, trade, seq, { status: 'rejected', reason: 'not_placed', sentAt: 1_000_100, attempts: 1 });
    }
    h.clock.set(1_005_000);
    const res = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
    expect(res.phase).toBe('protected');
    expect(res.stop).toMatchObject({ clientAlgoId: `ls9-${HEX}`, seq: 9 });
    expect(h.venue.callCount('stopMarketOrder')).toBe(1);
    expect(h.store.halted).toBeNull();
  });

  it('39. protectTrade: after a crash, an unsent stop row is sent and a working one is taken as it is', async () => {
    // Inserted, never sent.
    const a = createHarness();
    const tradeA = openLong(a);
    stopRow(a, tradeA, 0, {});
    a.clock.set(1_001_000);
    const resA = await protectTrade(a.deps, tradeA, a.venue.snapshot(), false);
    expect(resA.phase).toBe('protected');
    expect(a.venue.callCount('stopMarketOrder')).toBe(1);
    expect(a.store.orders.size).toBe(1);

    // Sent and confirmed, the phase change was lost. A later row (seq 1) is the one that counts.
    const b = createHarness();
    const tradeB = openLong(b);
    stopRow(b, tradeB, 0, { status: 'rejected', reason: 'not_placed', sentAt: 1_000_100, attempts: 1 });
    b.venue.seedAlgo({ symbol: 'BNBUSDT', clientAlgoId: `ls1-${HEX}`, algoId: 1000000296245999, triggerPrice: 98, quantity: 2.8 });
    stopRow(b, tradeB, 1, { status: 'working', sentAt: 1_000_200, attempts: 1, claimedBy: 'instance-a1', claimedAt: 1_000_200, venueOrderId: 1000000296245999 });
    b.clock.set(1_001_000);
    const resB = await protectTrade(b.deps, tradeB, b.venue.snapshot(), false);
    expect(resB.phase).toBe('protected');
    expect(resB.stop).toMatchObject({ clientAlgoId: `ls1-${HEX}`, algoId: 1000000296245999, seq: 1, qty: 2.8 });
    expect(b.venue.calls).toEqual([]);
  });

  it('40. protectTrade: a stop row that cannot be read back still runs into the naked limit', async () => {
    const run = async (at: number) => {
      const h = createHarness();
      const trade = openLong(h);
      const original = h.store.getLiveOrder.bind(h.store);
      h.store.getLiveOrder = async (venue, clientId) => (clientId.startsWith('ls') ? null : original(venue, clientId));
      h.clock.set(at);
      const res = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
      return { h, res };
    };
    const early = await run(1_014_999);
    expect(early.res.phase).toBe('open');
    expect(early.h.store.halted).toBeNull();

    const late = await run(1_015_000);
    expect(late.res).toMatchObject({ phase: 'closing', closeCause: 'no_stop_timeout' });
    expect(late.h.store.halted).toBe('stop_refused');
    expect(late.h.venue.callCount('stopMarketOrder')).toBe(0);
  });

  // ---- After the Opus review of 2026-11-21. ----

  it('41. review: a flat read younger than flatSettleMs starts the wait but never decides', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ phase: 'open', updatedAt: 1_000_000, entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 } });
    // The venue's position read lags the fill: it still shows nothing.
    h.clock.set(1_002_999);
    const res = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
    expect(res).toBe(trade);
    expect(h.store.halted).toBeNull();
    expect(h.venue.callCount('forceOrders')).toBe(0);
    // The window starts at the first flat read, young or not; the position is called gone once
    // the coin has read flat for mismatchConfirmMs after it.
    expect(h.deps.flatSeenAt.get(trade.tradeId)).toBe(1_002_999);
    expect(h.logs.filter((l) => l.event === 'live_flat_seen')).toHaveLength(1);

    h.clock.set(1_003_000);
    const first = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
    expect(first).toBe(trade);
    expect(h.store.halted).toBeNull();

    h.clock.set(1_006_998);
    const waiting = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
    expect(waiting).toBe(trade);
    expect(h.store.halted).toBeNull();
    expect(h.logs.filter((l) => l.event === 'live_flat_seen')).toHaveLength(1);

    h.clock.set(1_006_999);
    const late = await protectTrade(h.deps, trade, h.venue.snapshot(), false);
    expect(late).toMatchObject({ phase: 'closing', closeCause: 'flatten' });
    expect(h.store.halted).toBe('position_mismatch');
    expect(h.deps.flatSeenAt.has(trade.tradeId)).toBe(false);
  });

  it('41b. review: the flat wait runs on snapshot times: stamped at the first read\'s end, ended at a deciding read\'s start', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ phase: 'open', updatedAt: 1_000_000, entry: { qty: 2.8, avgPrice: 100, t: 1_000_000 } });
    // A slow first flat read: it started at 1_002_999 and ended 3 s later. The stamp is its end,
    // and deps.now() running far ahead (the rest of a slow pass) must not move it.
    h.clock.set(1_002_999);
    const first: VenueSnapshot = { ...h.venue.snapshot(), readT: 1_005_999 };
    h.clock.set(1_060_000);
    const res = await protectTrade(h.deps, trade, first, false);
    expect(res).toBe(trade);
    expect(h.store.halted).toBeNull();
    expect(h.deps.flatSeenAt.get(trade.tradeId)).toBe(1_005_999);

    // The deciding reads are measured on their own start times: 3,999 ms after the first read
    // ended still waits, 4,000 ms decides.
    const snapMid: VenueSnapshot = { ...h.venue.snapshot(), t: 1_009_998, readT: 1_009_998 };
    const waiting = await protectTrade(h.deps, trade, snapMid, false);
    expect(waiting).toBe(trade);
    expect(h.store.halted).toBeNull();

    const snapLate: VenueSnapshot = { ...h.venue.snapshot(), t: 1_009_999, readT: 1_009_999 };
    const late = await protectTrade(h.deps, trade, snapLate, false);
    expect(late).toMatchObject({ phase: 'closing', closeCause: 'flatten' });
    expect(h.store.halted).toBe('position_mismatch');
    expect(h.deps.flatSeenAt.has(trade.tradeId)).toBe(false);
  });

  it('42. review: settleEntry opens the trade on the position the venue shows only for a sent entry, on a snapshot newer than the send, and on the right side', async () => {
    const build = () => {
      const h = createHarness();
      const trade = h.plannedTrade({ phase: 'entering' });
      // Sent, no outcome, and held by another instance so that it cannot be asked about.
      entryRow(h, trade, { status: 'unknown', sentAt: 1_000_500, attempts: 1, claimedBy: 'instance-zz', claimedAt: 1_000_500 });
      return { h, trade };
    };
    // The position is there, on a snapshot taken after the send: open, with the venue's numbers.
    const a = build();
    a.h.venue.seedPosition('BNBUSDT', 2.8, 100.02, 28);
    a.h.clock.set(1_001_000);
    const opened = await settleEntry(a.h.deps, a.trade, a.h.venue.snapshot());
    expect(opened.phase).toBe('open');
    expect(opened.entry).toEqual({ qty: 2.8, avgPrice: 100.02, t: 1_000_500 });
    expect(a.h.venue.callCount('marketOrder')).toBe(0);

    // A snapshot that is not newer than the send says nothing.
    const b = build();
    b.h.venue.seedPosition('BNBUSDT', 2.8, 100.02, 28);
    b.h.clock.set(1_000_500);
    expect((await settleEntry(b.h.deps, b.trade, b.h.venue.snapshot())).phase).toBe('entering');

    // A position on the other side is not this trade's.
    const c = build();
    c.h.venue.seedPosition('BNBUSDT', -2.8, 100.02, 28);
    c.h.clock.set(1_001_000);
    expect((await settleEntry(c.h.deps, c.trade, c.h.venue.snapshot())).phase).toBe('entering');

    // No snapshot given, or no position: as before.
    const d = build();
    d.h.clock.set(1_001_000);
    expect((await settleEntry(d.h.deps, d.trade)).phase).toBe('entering');
    expect((await settleEntry(d.h.deps, d.trade, d.h.venue.snapshot())).phase).toBe('entering');

    // An entry that was never sent is not opened from a position.
    const e = createHarness();
    const unsentTrade = e.plannedTrade({ phase: 'entering' });
    entryRow(e, unsentTrade, { claimedBy: 'instance-zz', claimedAt: 1_000_500 });
    e.venue.seedPosition('BNBUSDT', 2.8, 100.02, 28);
    e.clock.set(1_001_000);
    expect((await settleEntry(e.deps, unsentTrade, e.venue.snapshot())).phase).not.toBe('open');
  });

  it('43. review 2: an entry is given up at the last moment when the follower may not enter NOW, however fresh it is', async () => {
    const h = createHarness();
    const trade = h.plannedTrade({ phase: 'entering' });
    entryRow(h, trade, {});
    let asked = 0;
    h.deps.entryAllowed = async () => {
      asked += 1;
      return false;
    };
    h.clock.set(1_001_000);
    const res = await settleEntry(h.deps, trade);
    expect(asked).toBe(1);
    expect(h.venue.callCount('marketOrder')).toBe(0);
    expect(res).toMatchObject({ phase: 'ended', endReason: 'entry_not_placed' });
    expect(await h.store.getLiveOrder('demo', liveEntryClientId(trade.tradeId))).toMatchObject({ status: 'rejected', reason: 'abandoned', sentAt: null });

    // Allowed: it is sent. The gate is asked once per send.
    const ok = createHarness();
    const okTrade = ok.plannedTrade({ phase: 'entering' });
    entryRow(ok, okTrade, {});
    let okAsked = 0;
    ok.deps.entryAllowed = async () => {
      okAsked += 1;
      return true;
    };
    ok.clock.set(1_001_000);
    expect((await settleEntry(ok.deps, okTrade)).phase).toBe('open');
    expect(okAsked).toBe(1);

    // enterTrade asks it too, after the leverage calls and right before the entry leaves.
    const late = createHarness();
    const planned = late.plannedTrade();
    const order: string[] = [];
    const realLeverage = late.venue.setLeverage.bind(late.venue);
    late.venue.setLeverage = async (symbol, leverage) => {
      order.push('setLeverage');
      return realLeverage(symbol, leverage);
    };
    late.deps.entryAllowed = async () => {
      order.push('entryAllowed');
      return false;
    };
    const ended = await enterTrade(late.deps, planned, late.venue.snapshot());
    expect(order).toEqual(['setLeverage', 'entryAllowed']);
    expect(ended).toMatchObject({ phase: 'ended', endReason: 'entry_not_placed' });
    expect(late.venue.callCount('marketOrder')).toBe(0);
  });
});
