// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { TraderPositionRecord } from '../types';
import { flattenStep } from './flatten';
import {
  newFollowerMemory,
  type FollowerDeps,
  type FollowerMemory,
} from './follower-common';
import { followerTick, type TickReport } from './follower';
import {
  liveEntryClientId,
  type LiveBracket,
} from './plan';
import {
  FakePaper,
  FakeTradeStore,
  FakeTradeVenue,
  FakeVenueError,
} from './test-support';
import {
  TRADE_CONFIG_DEFAULTS,
  newOrderRow,
} from './trade-common';
import {
  LIVE_CONFIG_DEFAULTS,
  type LiveTradeRecord,
  type LiveTradeResult,
} from './types';

vi.mock('./flatten', () => ({
  flattenStep: vi.fn(),
}));

interface Harness {
  store: FakeTradeStore;
  venue: FakeTradeVenue;
  paper: FakePaper;
  deps: FollowerDeps;
  memory: FollowerMemory;
  clock: { now: number; set: (t: number) => void; advance: (ms: number) => void };
  logs: Array<{ event: string; data?: Record<string, unknown> }>;
  audits: Array<{ kind: string; symbol: string | null; detail: Record<string, unknown> }>;
  tick: (ms?: number) => Promise<TickReport>;
  paperLong: (id: string, over?: Partial<TraderPositionRecord>) => TraderPositionRecord;
  plannedTrade: (over?: Partial<LiveTradeRecord>) => LiveTradeRecord;
}

function createHarness(): Harness {
  const store = new FakeTradeStore();
  const venue = new FakeTradeVenue('demo');
  venue.setQuote('BNBUSDT', 99.99, 100);
  venue.setQuote('ETHUSDT', 2999.9, 3000);
  venue.availableBalance = 100;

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

  const originalReadSnapshot = venue.readSnapshot.bind(venue);
  venue.readSnapshot = async () => {
    clock.advance(1);
    return originalReadSnapshot();
  };

  const paper = new FakePaper();
  const memory = newFollowerMemory();
  const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
  const audits: Array<{ kind: string; symbol: string | null; detail: Record<string, unknown> }> = [];

  const market = {
    filterOf(symbol: string): ParsedVenueFilter | undefined {
      if (symbol === 'BNBUSDT' || symbol === 'ETHUSDT') {
        return {
          symbol,
          status: 'TRADING',
          stepSize: 0.01,
          minQty: 0.01,
          minNotional: 5,
          tickSize: 0.01,
        };
      }
      return undefined;
    },
    bracketOf(symbol: string): LiveBracket | undefined {
      if (symbol === 'BNBUSDT' || symbol === 'ETHUSDT') {
        return {
          initialLeverage: 75,
          notionalCap: 50_000,
          maintMarginRatio: 0.005,
        };
      }
      return undefined;
    },
  };

  const deps: FollowerDeps = {
    venue,
    store,
    paper,
    market,
    config: { ...TRADE_CONFIG_DEFAULTS },
    live: { ...LIVE_CONFIG_DEFAULTS, allowedSymbols: ['BNBUSDT', 'ETHUSDT'] },
    enabled: true,
    owner: 'instance-a1',
    now: () => clock.now,
    stepOf: () => 0.01,
    audit: async (kind, symbol, detail) => {
      audits.push({ kind, symbol, detail });
    },
    log: (event, data) => {
      logs.push({ event, data });
    },
  };

  const tick = async (ms = 0): Promise<TickReport> => {
    if (ms > 0) {
      clock.advance(ms - 1);
    }
    return followerTick(deps, memory);
  };

  const paperLong = (id: string, over: Partial<TraderPositionRecord> = {}): TraderPositionRecord => {
    const pos: TraderPositionRecord = {
      positionId: id,
      book: 't80d',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BNBUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: clock.now,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: {
        timeStopAt: null,
        stopPrice: 98,
      },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
      ...over,
    };
    paper.put(pos);
    return pos;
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
        entryT: clock.now,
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
        required: 0.03,
        mmr: 0.005,
        bracketMaxLeverage: 75,
        bracketNotionalCap: 50_000,
        leverage: 20,
        availableBalance: 100,
        marginInUse: 0,
        sizingBalance: 100,
        baseMargin: 10,
        recoveryNotional: 0,
        margin: 10,
        capped: false,
        notional: 200,
        qty: 2,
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
      createdAt: clock.now,
      updatedAt: clock.now,
      ...over,
    };
    store.putTrade(trade);
    return trade;
  };

  return {
    store,
    venue,
    paper,
    deps,
    memory,
    clock,
    logs,
    audits,
    tick,
    paperLong,
    plannedTrade,
  };
}

describe('followerTick', () => {
  it('1. a new paper entry is planned, entered and given its stop in ONE pass', async () => {
    const h = createHarness();
    h.paperLong('11111111-1111-4111-8111-111111111111');

    const rep = await h.tick();
    const trade = h.store.trade('demo', '11111111-1111-4111-8111-111111111111');

    expect(trade.phase).toBe('protected');
    expect(trade.leverageConfirmed).toBe(trade.plan?.leverage);
    expect(h.venue.positionOf('BNBUSDT')).toBe(trade.plan?.qty);

    const marketOrders = h.venue.calls.filter(([m, a]) => {
      if (m !== 'marketOrder') return false;
      const arg = a as { side: string; reduceOnly: boolean };
      return arg.side === 'BUY' && arg.reduceOnly === false;
    });
    expect(marketOrders).toHaveLength(1);

    const stopOrders = h.venue.calls.filter(([m, a]) => {
      if (m !== 'stopMarketOrder') return false;
      const arg = a as { side: string; triggerPrice: number };
      return arg.side === 'SELL' && arg.triggerPrice === 98;
    });
    expect(stopOrders).toHaveLength(1);

    expect(h.venue.callCount('readSnapshot')).toBe(2);
    expect(rep).toMatchObject({ ok: true, active: 1, planned: 1, skipped: 0 });

    const auditRows = h.audits.filter((a) => a.kind === 'live_entry');
    expect(auditRows).toHaveLength(1);
    expect(auditRows[0].symbol).toBe('BNBUSDT');
  });

  it('2. the plan follows the owner sizing: 10 percent of the balance as margin, leverage under the ceiling of 30', async () => {
    const h = createHarness();
    h.paperLong('22222222-2222-4222-8222-222222222222');

    await h.tick();
    const trade = h.store.trade('demo', '22222222-2222-4222-8222-222222222222');
    const plan = trade.plan!;

    expect(plan.margin).toBe(10);
    expect(plan.leverage).toBeLessThanOrEqual(30);
    const expectedQty = Math.floor((plan.margin * plan.leverage) / 100 / 0.01) * 0.01;
    expect(Math.abs(plan.qty - expectedQty)).toBeLessThan(1e-9);
    expect(trade.recovery).toBeNull();
  });

  it('3. when the venue cannot be read nothing is done at all', async () => {
    const h = createHarness();
    h.paperLong('33333333-3333-4333-8333-333333333333');
    h.plannedTrade({ tradeId: '44444444-4444-4444-8444-444444444444', phase: 'protected' });

    const storeCallsBefore = { ...h.store.calls };
    h.venue.failNext('readSnapshot', new FakeVenueError('snapshot offline', 'unknown'));

    const rep = await h.tick();

    expect(rep.ok).toBe(false);
    expect(h.store.trades.has('demo|33333333-3333-4333-8333-333333333333')).toBe(false);

    const storeKeysAfter = Object.keys(h.store.calls);
    expect(storeKeysAfter).toEqual(expect.arrayContaining(['getLiveState']));
    for (const key of storeKeysAfter) {
      if (key === 'getLiveState') {
        expect(h.store.calls[key]).toBe((storeCallsBefore[key] ?? 0) + 1);
      } else {
        expect(h.store.calls[key]).toBe(storeCallsBefore[key] ?? 0);
      }
    }

    expect(h.venue.calls).toEqual([['readSnapshot', null]]);
  });

  it('4. a halt lets no entry through and writes no row for it, and still steps held trades', async () => {
    const h = createHarness();
    const heldId = '55555555-5555-4555-8555-555555555555';
    h.paperLong(heldId);
    await h.tick();

    const heldBefore = h.store.trade('demo', heldId);
    expect(heldBefore.phase).toBe('protected');

    h.store.state.halted = true;
    const freshId = '66666666-6666-4666-8666-666666666666';
    h.paperLong(freshId);
    h.paper.close(heldId, h.clock.now, 105, 'time stop');

    const entryMarketOrdersBefore = h.venue.calls.filter(
      ([m, a]) => m === 'marketOrder' && (a as { reduceOnly: boolean }).reduceOnly === false
    ).length;

    await h.tick(1000);

    const heldAfter = h.store.trade('demo', heldId);
    expect(heldAfter.phase).toBe('closing');
    expect(heldAfter.closeCause).toBe('paper_exit');
    expect(h.store.trades.has(`demo|${freshId}`)).toBe(false);

    const entryMarketOrdersAfter = h.venue.calls.filter(
      ([m, a]) => m === 'marketOrder' && (a as { reduceOnly: boolean }).reduceOnly === false
    ).length;
    expect(entryMarketOrdersAfter).toBe(entryMarketOrdersBefore);
  });

  it('5. a dry run records what it would have sent and sends nothing', async () => {
    const h = createHarness();
    h.deps.enabled = false;
    const id = '77777777-7777-4777-8777-777777777777';
    h.paperLong(id);

    const rep = await h.tick();
    const trade = h.store.trade('demo', id);

    expect(trade.phase).toBe('ended');
    expect(trade.endReason).toBe('disabled');
    expect(trade.plan).not.toBeNull();
    expect(trade.plan!.qty).toBeGreaterThan(0);
    expect(trade.active).toBe(false);

    const forbiddenCalls = h.venue.calls.filter(([m]) =>
      ['marketOrder', 'setLeverage', 'stopMarketOrder'].includes(m)
    );
    expect(forbiddenCalls).toHaveLength(0);
    expect(rep.skipped).toBe(1);
    expect(rep.planned).toBe(0);
  });

  it('6. a planned row found at the start of a pass is ended, not entered, while the follower is blocked', async () => {
    // Case A: halted
    const hA = createHarness();
    const idA = '88888888-8888-4888-8888-888888888888';
    hA.plannedTrade({ tradeId: idA, phase: 'planned' });
    hA.store.state.halted = true;
    await hA.tick();
    expect(hA.store.trade('demo', idA).phase).toBe('ended');
    expect(hA.store.trade('demo', idA).endReason).toBe('halted');
    expect(hA.venue.callCount('marketOrder')).toBe(0);

    // Case B: enabled false
    const hB = createHarness();
    const idB = '88888888-8888-4888-8888-888888888889';
    hB.plannedTrade({ tradeId: idB, phase: 'planned' });
    hB.deps.enabled = false;
    await hB.tick();
    expect(hB.store.trade('demo', idB).phase).toBe('ended');
    expect(hB.store.trade('demo', idB).endReason).toBe('halted');
    expect(hB.venue.callCount('marketOrder')).toBe(0);

    // Case C: pending flatten
    const hC = createHarness();
    const idC = '88888888-8888-4888-8888-88888888888a';
    hC.plannedTrade({ tradeId: idC, phase: 'planned' });
    hC.store.state.flattenRequestedAt = 999_000;
    vi.mocked(flattenStep).mockResolvedValue('working');
    await hC.tick();
    expect(hC.store.trade('demo', idC).phase).toBe('ended');
    expect(hC.store.trade('demo', idC).endReason).toBe('halted');
    expect(hC.venue.callCount('marketOrder')).toBe(0);

    // Case D: not blocked
    const hD = createHarness();
    const idD = '88888888-8888-4888-8888-88888888888b';
    hD.plannedTrade({ tradeId: idD, phase: 'planned' });
    await hD.tick();
    expect(hD.venue.callCount('marketOrder')).toBe(1);
  });

  it('7. an entry row that was never sent is given up when the follower is blocked, and a sent one is still settled', async () => {
    // Part 1: unsent entry row
    const h1 = createHarness();
    const id1 = '99999999-9999-4999-8999-999999999991';
    const trade1 = h1.plannedTrade({
      tradeId: id1,
      phase: 'entering',
      leverageConfirmed: 20,
      leverageConfirmedAt: h1.clock.now,
    });
    const row1 = newOrderRow({
      trade: trade1,
      kind: 'entry',
      clientId: liveEntryClientId(id1),
      side: 'buy',
      qty: trade1.plan!.qty,
      triggerPrice: null,
      now: h1.clock.now,
    });
    h1.store.putOrder(row1);
    h1.store.state.halted = true;

    await h1.tick();
    const order1After = await h1.store.getLiveOrder('demo', row1.clientId);
    expect(order1After?.status).toBe('rejected');
    expect(order1After?.reason).toBe('abandoned');
    expect(h1.store.trade('demo', id1).phase).toBe('ended');
    expect(h1.store.trade('demo', id1).endReason).toBe('entry_not_placed');
    expect(h1.venue.callCount('marketOrder')).toBe(0);

    // Part 2: sent entry row filled on venue
    const h2 = createHarness();
    const id2 = '99999999-9999-4999-8999-999999999992';
    const trade2 = h2.plannedTrade({
      tradeId: id2,
      phase: 'entering',
      leverageConfirmed: 20,
      leverageConfirmedAt: h2.clock.now,
    });
    const clientId2 = liveEntryClientId(id2);
    await h2.venue.marketOrder({
      symbol: trade2.symbol,
      side: 'BUY',
      quantity: trade2.plan!.qty,
      reduceOnly: false,
      clientOrderId: clientId2,
    });
    const row2 = newOrderRow({
      trade: trade2,
      kind: 'entry',
      clientId: clientId2,
      side: 'buy',
      qty: trade2.plan!.qty,
      triggerPrice: null,
      now: h2.clock.now,
    });
    row2.status = 'unknown';
    row2.sentAt = h2.clock.now;
    h2.store.putOrder(row2);
    h2.store.state.halted = true;

    await h2.tick();
    expect(h2.store.trade('demo', id2).phase).toBe('open');

    await h2.tick(1000);
    expect(h2.store.trade('demo', id2).phase).toBe('protected');
  });

  it('8. the second book on a held coin is skipped as coin_held, and a sixth coin as over_coin_limit', async () => {
    // Part 1: two paper longs on BNBUSDT
    const h1 = createHarness();
    h1.paperLong('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', { book: 't80d', entryT: h1.clock.now });
    h1.paperLong('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaab', { book: 'pc90d', entryT: h1.clock.now + 1 });

    await h1.tick();
    const t1 = h1.store.trade('demo', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa');
    const t2 = h1.store.trade('demo', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaab');
    expect(t1.phase).toBe('protected');
    expect(t2.phase).toBe('ended');
    expect(t2.endReason).toBe('coin_held');
    const entryOrders = h1.venue.calls.filter(
      ([m, a]) => m === 'marketOrder' && (a as { reduceOnly: boolean }).reduceOnly === false
    );
    expect(entryOrders).toHaveLength(1);

    // Part 2: maxCoins = 1
    const h2 = createHarness();
    h2.deps.live.maxCoins = 1;
    h2.paperLong('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbba', { symbol: 'BNBUSDT', entryT: h2.clock.now });
    h2.paperLong('bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', { symbol: 'ETHUSDT', entryT: h2.clock.now + 1 });

    await h2.tick();
    const ethTrade = h2.store.trade('demo', 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb');
    expect(ethTrade.phase).toBe('ended');
    expect(ethTrade.endReason).toBe('over_coin_limit');
  });

  it('9. a candidate on a coin whose trade is closing waits without a row, and is entered once the coin is free', async () => {
    const h = createHarness();
    const oldId = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
    h.paperLong(oldId);
    await h.tick();
    expect(h.store.trade('demo', oldId).phase).toBe('protected');

    h.paper.close(oldId, h.clock.now, 105, 'time stop');
    const newId = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';
    h.paperLong(newId, { entryT: h.clock.now });

    await h.tick();
    expect(h.store.trade('demo', oldId).phase).toBe('closing');
    expect(h.store.trades.has(`demo|${newId}`)).toBe(false);

    let passes = 0;
    while (passes < 15 && !h.store.trades.has(`demo|${newId}`)) {
      await h.tick(1000);
      passes += 1;
    }

    const oldTrade = h.store.trade('demo', oldId);
    expect(oldTrade.phase).toBe('closed');
    const newTrade = h.store.trade('demo', newId);
    expect(newTrade.phase).toBe('protected');

    const entryOrders = h.venue.calls.filter(
      ([m, a]) => m === 'marketOrder' && (a as { reduceOnly: boolean }).reduceOnly === false
    );
    expect(entryOrders).toHaveLength(2);
  });

  it('10. a candidate older than the entry lag gets a stale row and no order', async () => {
    const h = createHarness();
    const id = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee';
    h.paperLong(id, { entryT: h.clock.now - 30_001 });

    await h.tick();
    const trade = h.store.trade('demo', id);
    expect(trade.phase).toBe('ended');
    expect(trade.endReason).toBe('stale');
    const writes = h.venue.calls.filter(([m]) =>
      ['marketOrder', 'setLeverage', 'stopMarketOrder'].includes(m)
    );
    expect(writes).toHaveLength(0);
  });

  it('11. a candidate whose quote cannot be read gets no row and is taken on the next pass', async () => {
    const h = createHarness();
    const id = 'ffffffff-ffff-4fff-8fff-ffffffffffff';
    h.paperLong(id);
    h.venue.failNext('bookTicker', new FakeVenueError('ticker offline', 'unknown'));

    await h.tick();
    expect(h.store.trades.has(`demo|${id}`)).toBe(false);

    await h.tick(1000);
    const trade = h.store.trade('demo', id);
    expect(trade.phase).toBe('protected');
  });

  it('12. when the balance cannot be read no row is written and the candidates wait', async () => {
    const h = createHarness();
    const id = '10101010-1010-4010-8010-101010101010';
    h.paperLong(id);
    h.venue.failNext('readBalance', new FakeVenueError('balance offline', 'unknown'));

    await h.tick();
    expect(h.store.trades.has(`demo|${id}`)).toBe(false);
    expect(h.logs.some((l) => l.event === 'live_entries_unreadable')).toBe(true);

    await h.tick(1000);
    expect(h.store.trade('demo', id).phase).toBe('protected');
  });

  it('13. two entries in one pass: the second is sized on what the first left', async () => {
    const h = createHarness();
    const id1 = '13131313-1313-4313-8313-131313131311';
    const id2 = '13131313-1313-4313-8313-131313131312';
    h.paperLong(id1, { symbol: 'BNBUSDT', entryT: h.clock.now });
    h.paperLong(id2, {
      symbol: 'ETHUSDT',
      entryPrice: 3000,
      exitPlan: { timeStopAt: null, stopPrice: 2940 },
      entryT: h.clock.now + 1,
    });

    await h.tick();
    const t1 = h.store.trade('demo', id1);
    const t2 = h.store.trade('demo', id2);

    expect(t1.plan?.availableBalance).toBe(100);
    expect(t1.plan?.marginInUse).toBe(0);
    expect(t2.plan?.availableBalance).toBe(100 - t1.plan!.margin);
    expect(t2.plan?.marginInUse).toBe(t1.plan!.margin);
  });

  it('14. a loss is won back by ONE later trade, capped at 20 percent of the balance, and not by a second', async () => {
    const h = createHarness();
    const loserId = '14141414-1414-4414-8414-141414141410';
    const result1: LiveTradeResult = {
      pnl: 1.0008,
      commission: 0.0008,
      funding: 0,
      net: 1,
      fills: 2,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: h.clock.now,
    };
    const result2: LiveTradeResult = {
      pnl: -4.9992,
      commission: 0.0008,
      funding: 0,
      net: -5,
      fills: 2,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: h.clock.now,
    };

    h.plannedTrade({
      tradeId: '14141414-1414-4414-8414-141414141401',
      phase: 'closed',
      active: false,
      closeSeq: 1,
      result: result1,
      recovery: null,
    });
    h.plannedTrade({
      tradeId: loserId,
      phase: 'closed',
      active: false,
      closeSeq: 2,
      result: result2,
      recovery: null,
    });
    h.store.closeSeqCounter = 2;

    const id1 = '14141414-1414-4414-8414-141414141411';
    const id2 = '14141414-1414-4414-8414-141414141412';
    h.paperLong(id1, { symbol: 'BNBUSDT', entryT: h.clock.now });
    h.paperLong(id2, {
      symbol: 'ETHUSDT',
      entryPrice: 3000,
      exitPlan: { timeStopAt: null, stopPrice: 2940 },
      entryT: h.clock.now + 1,
    });

    await h.tick();
    const t1 = h.store.trade('demo', id1);
    const t2 = h.store.trade('demo', id2);

    expect(t1.recovery).toEqual({ fromTradeId: loserId, loss: 5 });
    expect(t1.plan!.margin).toBeGreaterThan(10);
    expect(t1.plan!.margin).toBeLessThanOrEqual(20);

    expect(t2.recovery).toBeNull();
    expect(t2.plan!.recoveryNotional).toBe(0);
  });

  it('15. a loss whose trade is not the newest finished one, or whose result is not read yet, is not won back', async () => {
    const h = createHarness();
    const loserId = '15151515-1515-4515-8515-151515151510';
    const result1: LiveTradeResult = {
      pnl: 1.0008,
      commission: 0.0008,
      funding: 0,
      net: 1,
      fills: 2,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: h.clock.now,
    };
    const result2: LiveTradeResult = {
      pnl: -4.9992,
      commission: 0.0008,
      funding: 0,
      net: -5,
      fills: 2,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: h.clock.now,
    };

    h.plannedTrade({
      tradeId: '15151515-1515-4515-8515-151515151501',
      phase: 'closed',
      active: false,
      closeSeq: 1,
      result: result1,
      recovery: null,
    });
    h.plannedTrade({
      tradeId: loserId,
      phase: 'closed',
      active: false,
      closeSeq: 2,
      result: result2,
      recovery: null,
    });
    // Third trade finished but has no result row in the list:
    h.store.closeSeqCounter = 3;

    const id1 = '15151515-1515-4515-8515-151515151511';
    h.paperLong(id1, { symbol: 'BNBUSDT', entryT: h.clock.now });

    await h.tick();
    const t1 = h.store.trade('demo', id1);

    expect(t1.recovery).toBeNull();
    expect(t1.plan!.margin).toBe(10);
  });

  it('16. one trade that throws does not stop the others', async () => {
    const h = createHarness();
    const id1 = '16161616-1616-4616-8616-161616161611';
    const id2 = '16161616-1616-4616-8616-161616161612';
    h.paperLong(id1, { symbol: 'BNBUSDT', entryT: h.clock.now });
    h.paperLong(id2, {
      symbol: 'ETHUSDT',
      entryPrice: 3000,
      exitPlan: { timeStopAt: null, stopPrice: 2940 },
      entryT: h.clock.now + 1,
    });

    await h.tick();
    expect(h.store.trade('demo', id1).phase).toBe('protected');
    expect(h.store.trade('demo', id2).phase).toBe('protected');

    // Make paper.getPosition throw for id1 only:
    const origGetPosition = h.paper.getPosition.bind(h.paper);
    h.paper.getPosition = async (pid: string) => {
      if (pid === id1) {
        throw new Error('paper failure for id1');
      }
      return origGetPosition(pid);
    };
    h.paper.close(id2, h.clock.now, 3100, 'time stop');

    await h.tick(1000);
    expect(h.store.trade('demo', id1).phase).toBe('protected');
    expect(h.store.trade('demo', id2).phase).toBe('closing');
    expect(h.logs.some((l) => l.event === 'live_paper_unreadable')).toBe(true);

    // Now restore paper read and close id1 paper position so it moves to closing:
    h.paper.getPosition = origGetPosition;
    h.paper.close(id1, h.clock.now, 105, 'time stop');

    // Step once so id1 reaches closing:
    await h.tick(1000);
    expect(h.store.trade('demo', id1).phase).toBe('closing');

    // Now make store.listLiveOrdersOfTrade throw for id1 while it is closing:
    const origListOrders = h.store.listLiveOrdersOfTrade.bind(h.store);
    h.store.listLiveOrdersOfTrade = async (venue, tradeId) => {
      if (tradeId === id1) {
        throw new Error('store error for id1');
      }
      return origListOrders(venue, tradeId);
    };

    await h.tick(1000);
    const stepFailedLogs = h.logs.filter((l) => l.event === 'live_step_failed');
    expect(stepFailedLogs.some((l) => (l.data as { tradeId?: string })?.tradeId === id1)).toBe(true);

    // And second trade still moves on:
    while (h.store.trade('demo', id2).phase !== 'closed') {
      await h.tick(1000);
    }
    expect(h.store.trade('demo', id2).phase).toBe('closed');
  });

  it('17. the venue stop firing is followed to a closed trade and its result, with no order sent by the follower', async () => {
    const h = createHarness();
    const id = '17171717-1717-4717-8717-171717171717';
    h.paperLong(id);
    await h.tick();
    expect(h.store.trade('demo', id).phase).toBe('protected');

    const entryOrdersCount = h.venue.calls.filter(([m]) => m === 'marketOrder').length;

    h.venue.setQuote('BNBUSDT', 97.9, 97.91);

    let passes = 0;
    while (passes < 4 && h.store.trade('demo', id).phase !== 'closed') {
      await h.tick(1000);
      passes += 1;
    }
    expect(h.store.trade('demo', id).phase).toBe('closed');

    const rep = await h.tick(5000);
    const trade = h.store.trade('demo', id);
    expect(trade.result).not.toBeNull();
    expect(trade.result!.net).toBeLessThan(0);
    expect(rep.results).toBe(1);

    const auditResults = h.audits.filter((a) => a.kind === 'live_result');
    expect(auditResults).toHaveLength(1);

    const postEntryMarketOrders = h.venue.calls.filter(([m]) => m === 'marketOrder').length;
    expect(postEntryMarketOrders).toBe(entryOrdersCount);
  });

  it('18. a position the follower does not know halts as position_mismatch only when seen twice, settleMs apart', async () => {
    const h = createHarness();
    h.venue.seedPosition('ETHUSDT', 0.05, 3000);

    const rep1 = await h.tick();
    expect(h.store.halted).toBeNull();
    expect(rep1.findings).toHaveLength(1);
    expect(rep1.findings[0].kind).toBe('unknown_position');

    await h.tick(4999);
    expect(h.store.halted).toBeNull();

    await h.tick(1);
    expect(h.store.halted).toBe('position_mismatch');
    const haltAudits = h.audits.filter((a) => a.kind === 'live_halt');
    expect(haltAudits).toHaveLength(1);
    expect(haltAudits[0].detail.set).toBe(true);
  });

  it('19. an order the follower does not know halts as open_order_on_venue, and a finding that goes away is forgotten', async () => {
    // Part 1: Halts after settleMs
    const h1 = createHarness();
    h1.venue.openOrders.push({ symbol: 'ETHUSDT', clientOrderId: 'x' });
    await h1.tick();
    expect(h1.store.halted).toBeNull();
    await h1.tick(5000);
    expect(h1.store.halted).toBe('open_order_on_venue');

    // Part 2: Removed after pass 1
    const h2 = createHarness();
    h2.venue.openOrders.push({ symbol: 'ETHUSDT', clientOrderId: 'x' });
    await h2.tick();
    expect(h2.memory.findings.size).toBe(1);

    h2.venue.openOrders.length = 0;
    await h2.tick(5000);
    expect(h2.store.halted).toBeNull();
    expect(h2.memory.findings.size).toBe(0);
  });

  it('20. a coin changed in this pass is not judged on the snapshot taken before the change', async () => {
    const h = createHarness();
    h.paperLong('20202020-2020-4020-8020-202020202020');

    const rep = await h.tick();
    expect(rep.findings).toHaveLength(0);
    expect(rep.naked).toHaveLength(0);
  });

  it('21. the reconcile outcome is stored when it changes and every reconcileEveryMs, not on every pass', async () => {
    const h = createHarness();
    await h.tick();
    await h.tick(1000);
    await h.tick(1000);
    expect(h.store.calls['recordLiveReconcile']).toBe(1);

    await h.tick(30_000);
    expect(h.store.calls['recordLiveReconcile']).toBe(2);

    h.venue.seedPosition('ETHUSDT', 0.05, 3000);
    await h.tick(1000);
    expect(h.store.calls['recordLiveReconcile']).toBe(3);
  });

  it('22. a held coin without a stop is recorded as naked, and the record is written only when it changes', async () => {
    const h = createHarness();
    h.venue.seedPosition('ETHUSDT', 0.05, 3000);

    const rep = await h.tick();
    expect(rep.naked).toEqual(['ETHUSDT']);
    expect(h.store.state.nakedSymbols).toEqual(['ETHUSDT']);
    expect(h.store.calls['setLiveNaked']).toBe(1);

    await h.tick(1000);
    expect(h.store.calls['setLiveNaked']).toBe(1);
  });

  it('23. a pending flatten calls flattenStep, makes no entry, and reports its progress', async () => {
    vi.mocked(flattenStep).mockClear();
    const h1 = createHarness();
    h1.store.state.flattenRequestedAt = 999_000;
    vi.mocked(flattenStep).mockResolvedValue('working');
    h1.paperLong('23232323-2323-4323-8323-232323232323');

    const rep1 = await h1.tick();
    expect(flattenStep).toHaveBeenCalledTimes(1);
    expect(h1.store.trades.has('demo|23232323-2323-4323-8323-232323232323')).toBe(false);
    expect(rep1.flatten).toBe('working');

    // Without a request:
    vi.mocked(flattenStep).mockClear();
    const h2 = createHarness();
    const rep2 = await h2.tick();
    expect(rep2.flatten).toBeNull();
    expect(flattenStep).not.toHaveBeenCalled();
  });

  it('24. forty entries a day and no more', async () => {
    const h = createHarness();
    const startOfUtc = h.clock.now - (h.clock.now % 86_400_000);

    for (let i = 0; i < 40; i++) {
      const order = newOrderRow({
        trade: { venue: 'demo', tradeId: `dummy-${i}`, symbol: 'BNBUSDT' },
        kind: 'entry',
        clientId: `dummy-entry-${i}`,
        side: 'buy',
        qty: 1,
        triggerPrice: null,
        now: startOfUtc + i * 1000,
      });
      order.sentAt = startOfUtc + i * 1000;
      h.store.putOrder(order);
    }

    const id = '24242424-2424-4424-8424-242424242424';
    h.paperLong(id);

    await h.tick();
    const trade = h.store.trade('demo', id);
    expect(trade.phase).toBe('ended');
    expect(trade.endReason).toBe('over_daily_cap');
  });
});
