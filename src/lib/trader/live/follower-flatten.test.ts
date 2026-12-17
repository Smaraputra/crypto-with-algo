// @vitest-environment node
/**
 * The pass and the operator's flatten together, with nothing mocked: a held trade, an orphan
 * position and a fresh paper entry, from the request to "done".
 */
import { describe, expect, it } from 'vitest';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { TraderPositionRecord } from '../types';
import { followerTick } from './follower';
import { newFollowerMemory, type FollowerStepDeps } from './follower-common';
import { FakePaper, FakeTradeStore, FakeTradeVenue } from './test-support';
import { TRADE_CONFIG_DEFAULTS } from './trade-common';
import { LIVE_CONFIG_DEFAULTS } from './types';

const OLD = '0f8fad5b-d9cb-469f-a165-70867728950e';
const NEW = '1f8fad5b-d9cb-469f-a165-70867728950e';

function harness() {
  const store = new FakeTradeStore();
  const venue = new FakeTradeVenue('demo');
  venue.setQuote('BNBUSDT', 99.99, 100);
  venue.setQuote('ETHUSDT', 2999.9, 3000);
  venue.availableBalance = 100;
  let clock = 1_000_000;
  venue.time = clock;
  const advance = (ms: number) => {
    clock += ms;
    venue.time = clock;
  };
  // A snapshot is always newer than the last write, as on a real clock.
  const readSnapshot = venue.readSnapshot.bind(venue);
  venue.readSnapshot = async () => {
    advance(1);
    return readSnapshot();
  };
  const paper = new FakePaper();
  const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
  const filterOf = (symbol: string): ParsedVenueFilter | undefined =>
    symbol === 'BNBUSDT' || symbol === 'ETHUSDT'
      ? { symbol, status: 'TRADING', stepSize: 0.01, minQty: 0.01, minNotional: 5, tickSize: 0.01 }
      : undefined;
  const deps: FollowerStepDeps = {
    venue,
    store,
    paper,
    market: { filterOf, bracketOf: () => ({ initialLeverage: 75, notionalCap: 50_000, maintMarginRatio: 0.005 }) },
    config: { ...TRADE_CONFIG_DEFAULTS },
    live: { ...LIVE_CONFIG_DEFAULTS, allowedSymbols: ['BNBUSDT', 'ETHUSDT'] },
    enabled: true,
    owner: 'instance-a1',
    now: () => clock,
    stepOf: () => 0.01,
    flatSeenAt: new Map(),
    audit: async () => {},
    log: (event, data) => {
      logs.push({ event, data });
    },
  };
  const memory = newFollowerMemory();
  const paperLong = (positionId: string): void => {
    const position: TraderPositionRecord = {
      positionId,
      book: 't80x',
      engineVersion: 7,
      ruleId: 't80d-rule',
      symbol: 'BNBUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: clock,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: 98 },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    };
    paper.put(position);
  };
  return {
    store,
    venue,
    paper,
    logs,
    paperLong,
    advance,
    now: () => clock,
    tick: async (ms = 0) => {
      if (ms > 0) advance(ms - 1);
      return followerTick(deps, memory);
    },
  };
}

describe('the pass and the flatten together', () => {
  it('a flatten closes the held trade through the normal close steps, closes an orphan position, lets no entry through, and is done only when the account read clean twice', async () => {
    const h = harness();
    h.paperLong(OLD);
    await h.tick();
    expect(h.store.trade('demo', OLD).phase).toBe('protected');
    const held = h.venue.positionOf('BNBUSDT');
    expect(held).toBeGreaterThan(0);

    // An orphan: a position no trade of the follower holds, with a stray stop.
    h.venue.seedPosition('ETHUSDT', -0.05, 3000);
    h.venue.seedAlgo({ symbol: 'ETHUSDT', clientAlgoId: 'stray', side: 'BUY', triggerPrice: 3100, quantity: 0.05 });

    // The operator's flatten, as the command makes it: the halt first, then the request.
    h.advance(1000);
    await h.store.haltLive({ venue: 'demo', reason: 'flatten', now: h.now() });
    h.store.state.flattenRequestedAt = h.now();
    h.store.state.flattenRequestedBy = 'owner';
    const requestedAt = h.now();

    // A paper entry that arrives during the flatten must not be followed.
    h.paper.close(OLD, h.now(), 100);
    h.paperLong(NEW);

    const progress: Array<string | null> = [];
    for (let i = 0; i < 12 && h.store.state.flattenHandledAt === null; i++) {
      progress.push((await h.tick(1000)).flatten);
    }

    expect(h.store.state.flattenResult).toBe('done');
    expect(progress[progress.length - 1]).toBe('done');
    // Not at once: the trade had to close and the account had to read clean twice, 5 s apart.
    expect(progress.filter((p) => p === 'working').length).toBeGreaterThanOrEqual(5);
    expect(h.store.state.flattenHandledAt! - requestedAt).toBeGreaterThanOrEqual(5_000);

    // The account holds nothing and nothing rests on it.
    const end = h.venue.snapshot();
    expect(end.positions).toEqual([]);
    expect(end.algoOrders).toEqual([]);

    // The follower's own trade went through its own close: one reduce-only exit, its stop cancelled.
    const old = h.store.trade('demo', OLD);
    expect(old).toMatchObject({ phase: 'closed', active: false, closeCause: 'flatten', closeSeq: 1 });
    const orders = h.venue.calls.filter(([name]) => name === 'marketOrder').map(([, arg]) => arg as { symbol: string; side: string; reduceOnly: boolean; clientOrderId: string; quantity: number });
    const exits = orders.filter((o) => o.symbol === 'BNBUSDT' && o.reduceOnly);
    expect(exits).toHaveLength(1);
    expect(exits[0]).toMatchObject({ side: 'SELL', quantity: held });
    expect(exits[0].clientOrderId.startsWith('lx0-')).toBe(true);

    // The orphan was closed by one flatten order, and its stray stop was cancelled.
    const orphan = orders.filter((o) => o.symbol === 'ETHUSDT');
    expect(orphan).toHaveLength(1);
    expect(orphan[0]).toMatchObject({ side: 'BUY', quantity: 0.05, reduceOnly: true });
    expect(orphan[0].clientOrderId.startsWith('lf00')).toBe(true);

    // No entry went out after the request, and the new paper position has no row.
    expect(orders.filter((o) => !o.reduceOnly)).toHaveLength(1);
    expect(h.store.trades.has(`demo|${NEW}`)).toBe(false);

    // The halt stays after the flatten is done: only the operator clears it, and until then no entry is made.
    expect(h.store.state.halted).toBe(true);
    h.advance(1000);
    h.paperLong('2f8fad5b-d9cb-469f-a165-70867728950e');
    await h.tick(1000);
    expect(h.venue.calls.filter(([name, arg]) => name === 'marketOrder' && !(arg as { reduceOnly: boolean }).reduceOnly)).toHaveLength(1);
  });
});
