// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { LiveOrderRecord, LiveVenue } from './types';
import type {
  OrderStorePort,
  OrderVenuePort,
  PortAlgoOrder,
  PortOrder,
  PortOrderPatch,
  PortOutcome,
  PortTrade,
} from './ports';
import {
  abandonOrder,
  ORDER_GONE_CODE,
  STOP_THROUGH_CODE,
  type OrderConfig,
  type OrderDeps,
  cancelStopOrder,
  resolveMarketOrder,
  resolveStopOrder,
  sendMarketOrder,
  sendStopOrder,
} from './orders';

export class FakeVenueError extends Error {
  outcome: PortOutcome;
  code: number | null;
  constructor(message: string, outcome: PortOutcome, code: number | null = null) {
    super(message);
    this.name = 'FakeVenueError';
    this.outcome = outcome;
    this.code = code;
  }
}

class FakeStore implements OrderStorePort {
  rows = new Map<string, LiveOrderRecord>();

  calls = {
    getLiveOrder: 0,
    claimLiveSend: 0,
    takeLiveOrder: 0,
    recordLiveOrderResult: 0,
  };

  key(venue: LiveVenue, clientId: string): string {
    return `${venue}|${clientId}`;
  }

  async getLiveOrder(venue: LiveVenue, clientId: string): Promise<LiveOrderRecord | null> {
    this.calls.getLiveOrder += 1;
    const r = this.rows.get(this.key(venue, clientId));
    return r ? { ...r } : null;
  }

  async claimLiveSend(q: {
    venue: LiveVenue;
    clientId: string;
    owner: string;
    now: number;
    claimStaleMs: number;
  }): Promise<LiveOrderRecord | null> {
    this.calls.claimLiveSend += 1;
    const k = this.key(q.venue, q.clientId);
    const row = this.rows.get(k);
    if (!row) return null;
    if (row.status !== 'pending' || row.sentAt !== null || row.attempts !== 0) {
      return null;
    }
    const isFree = row.claimedBy === null;
    const isOwn = row.claimedBy === q.owner;
    const isStale = row.claimedAt !== null && row.claimedAt < q.now - q.claimStaleMs;
    if (!isFree && !isOwn && !isStale) {
      return null;
    }
    row.claimedBy = q.owner;
    row.claimedAt = q.now;
    row.sentAt = q.now;
    row.attempts = 1;
    row.updatedAt = q.now;
    return { ...row };
  }

  async releaseLiveSend(q: { venue: LiveVenue; clientId: string; owner: string; now: number; venueCode: number | null }): Promise<boolean> {
    const row = this.rows.get(this.key(q.venue, q.clientId));
    if (!row || row.status !== 'pending' || row.claimedBy !== q.owner || row.attempts !== 1 || row.sentAt === null || row.venueOrderId !== null) {
      return false;
    }
    Object.assign(row, { sentAt: null, attempts: 0, reason: 'not_sent', venueCode: q.venueCode, claimedAt: q.now, updatedAt: q.now });
    return true;
  }

  async takeLiveOrder(q: {
    venue: LiveVenue;
    clientId: string;
    owner: string;
    now: number;
    claimStaleMs: number;
  }): Promise<LiveOrderRecord | null> {
    this.calls.takeLiveOrder += 1;
    const k = this.key(q.venue, q.clientId);
    const row = this.rows.get(k);
    if (!row) return null;
    if (row.status !== 'pending' && row.status !== 'unknown' && row.status !== 'working') {
      return null;
    }
    const isFree = row.claimedBy === null;
    const isOwn = row.claimedBy === q.owner;
    const isStale = row.claimedAt !== null && row.claimedAt < q.now - q.claimStaleMs;
    if (!isFree && !isOwn && !isStale) {
      return null;
    }
    row.claimedBy = q.owner;
    row.claimedAt = q.now;
    row.updatedAt = q.now;
    return { ...row };
  }

  async recordLiveOrderResult(q: {
    venue: LiveVenue;
    clientId: string;
    owner: string;
    now: number;
    patch: PortOrderPatch;
  }): Promise<boolean> {
    this.calls.recordLiveOrderResult += 1;
    const k = this.key(q.venue, q.clientId);
    const row = this.rows.get(k);
    if (!row) return false;
    if (row.status !== 'pending' && row.status !== 'unknown' && row.status !== 'working') {
      return false;
    }
    if (row.claimedBy !== q.owner) {
      return false;
    }
    Object.assign(row, q.patch);
    row.updatedAt = q.now;
    return true;
  }
}

class FakeVenue implements OrderVenuePort {
  readonly venue: LiveVenue = 'demo';

  bookTickerQueue: Array<{ bid: number; ask: number; time: number } | Error> = [];
  orderByClientIdQueue: Array<PortOrder | null | Error> = [];
  algoOrderByClientIdQueue: Array<PortAlgoOrder | null | Error> = [];
  userTradesQueue: Array<PortTrade[] | Error> = [];
  marketOrderQueue: Array<PortOrder | Error> = [];
  stopMarketOrderQueue: Array<{ algoId: number; clientAlgoId: string } | Error> = [];
  cancelAlgoOrderQueue: Array<void | Error> = [];

  calls = {
    bookTicker: [] as string[],
    orderByClientId: [] as Array<{ symbol: string; clientOrderId: string }>,
    algoOrderByClientId: [] as string[],
    userTrades: [] as Array<{ symbol: string; orderId: number }>,
    marketOrder: [] as Array<{
      symbol: string;
      side: 'BUY' | 'SELL';
      quantity: number;
      reduceOnly: boolean;
      clientOrderId: string;
    }>,
    stopMarketOrder: [] as Array<{
      symbol: string;
      side: 'BUY' | 'SELL';
      triggerPrice: number;
      quantity: number;
      clientAlgoId: string;
    }>,
    cancelAlgoOrder: [] as Array<{ symbol: string; algoId: number }>,
  };

  async bookTicker(symbol: string): Promise<{ bid: number; ask: number; time: number }> {
    this.calls.bookTicker.push(symbol);
    if (this.bookTickerQueue.length === 0) {
      throw new Error('unexpected call of bookTicker');
    }
    const item = this.bookTickerQueue.shift()!;
    if (item instanceof Error) throw item;
    return item;
  }

  async orderByClientId(symbol: string, clientOrderId: string): Promise<PortOrder | null> {
    this.calls.orderByClientId.push({ symbol, clientOrderId });
    if (this.orderByClientIdQueue.length === 0) {
      throw new Error('unexpected call of orderByClientId');
    }
    const item = this.orderByClientIdQueue.shift()!;
    if (item instanceof Error) throw item;
    return item;
  }

  async algoOrderByClientId(clientAlgoId: string): Promise<PortAlgoOrder | null> {
    this.calls.algoOrderByClientId.push(clientAlgoId);
    if (this.algoOrderByClientIdQueue.length === 0) {
      throw new Error('unexpected call of algoOrderByClientId');
    }
    const item = this.algoOrderByClientIdQueue.shift()!;
    if (item instanceof Error) throw item;
    return item;
  }

  async userTrades(q: { symbol: string; orderId: number }): Promise<PortTrade[]> {
    this.calls.userTrades.push(q);
    if (this.userTradesQueue.length === 0) {
      throw new Error('unexpected call of userTrades');
    }
    const item = this.userTradesQueue.shift()!;
    if (item instanceof Error) throw item;
    return item;
  }

  async marketOrder(args: {
    symbol: string;
    side: 'BUY' | 'SELL';
    quantity: number;
    reduceOnly: boolean;
    clientOrderId: string;
  }): Promise<PortOrder> {
    this.calls.marketOrder.push(args);
    if (this.marketOrderQueue.length === 0) {
      throw new Error('unexpected call of marketOrder');
    }
    const item = this.marketOrderQueue.shift()!;
    if (item instanceof Error) throw item;
    return item;
  }

  async stopMarketOrder(args: {
    symbol: string;
    side: 'BUY' | 'SELL';
    triggerPrice: number;
    quantity: number;
    clientAlgoId: string;
  }): Promise<{ algoId: number; clientAlgoId: string }> {
    this.calls.stopMarketOrder.push(args);
    if (this.stopMarketOrderQueue.length === 0) {
      throw new Error('unexpected call of stopMarketOrder');
    }
    const item = this.stopMarketOrderQueue.shift()!;
    if (item instanceof Error) throw item;
    return item;
  }

  async cancelAlgoOrder(args: { symbol: string; algoId: number }): Promise<void> {
    this.calls.cancelAlgoOrder.push(args);
    if (this.cancelAlgoOrderQueue.length === 0) {
      throw new Error('unexpected call of cancelAlgoOrder');
    }
    const item = this.cancelAlgoOrderQueue.shift()!;
    if (item instanceof Error) throw item;
    return item;
  }

  outcomeOf(err: unknown): PortOutcome {
    if (err instanceof FakeVenueError) {
      return err.outcome;
    }
    return 'unknown';
  }

  codeOf(err: unknown): number | null {
    if (err instanceof FakeVenueError) {
      return err.code;
    }
    return null;
  }
}

function orderRow(over?: Partial<LiveOrderRecord>): LiveOrderRecord {
  return {
    venue: 'demo',
    clientId: 'le-0f8fad5bd9cb469fa16570867728950e',
    tradeId: 'trade-test-1',
    kind: 'entry',
    symbol: 'BNBUSDT',
    side: 'buy',
    qty: 2.8,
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
    createdAt: 1_000_000,
    updatedAt: 1_000_000,
    ...over,
  };
}

interface TestContext {
  store: FakeStore;
  venue: FakeVenue;
  now: number;
  logs: Array<{ event: string; data?: Record<string, unknown> }>;
  deps: OrderDeps;
}

function makeContext(initialNow = 1_000_000): TestContext {
  const store = new FakeStore();
  const venue = new FakeVenue();
  let currentNow = initialNow;
  const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];

  const config: OrderConfig = {
    claimStaleMs: 60_000,
    retryBackoffMs: 30_000,
    maxSendDelayMs: 5_000,
  };

  const deps: OrderDeps = {
    venue,
    store,
    owner: 'instance-a1',
    now: () => currentNow,
    config,
    log: (event: string, data?: Record<string, unknown>) => {
      logs.push({ event, data });
    },
  };

  return {
    store,
    venue,
    get now() {
      return currentNow;
    },
    set now(v: number) {
      currentNow = v;
    },
    logs,
    deps,
  };
}

describe('orders', () => {
  it('1. a market entry that fills: one order sent, the price asked once, the row filled with the touch', async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.marketOrderQueue.push({
      orderId: 3547374562,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 1_000_050,
    });
    ctx.venue.orderByClientIdQueue.push({
      orderId: 3547374562,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100.02,
      reduceOnly: false,
      updateTime: 1_000_050,
    });

    const res = await sendMarketOrder(ctx.deps, row);

    expect(res.status).toBe('filled');
    expect(res.executedQty).toBe(2.8);
    expect(res.avgPrice).toBe(100.02);
    expect(res.venueOrderId).toBe(3547374562);
    expect(res.venueStatus).toBe('FILLED');
    expect(res.venueT).toBe(1_000_050);
    expect(res.venueBid).toBe(99.99);
    expect(res.venueAsk).toBe(100);
    expect(res.sentAt).toBe(1_000_000);
    expect(res.attempts).toBe(1);

    expect(ctx.venue.calls.marketOrder).toHaveLength(1);
    expect(ctx.venue.calls.marketOrder[0]).toEqual({
      symbol: 'BNBUSDT',
      side: 'BUY',
      quantity: 2.8,
      reduceOnly: false,
      clientOrderId: row.clientId,
    });
    expect(ctx.venue.calls.orderByClientId).toHaveLength(1);
    expect(ctx.venue.calls.orderByClientId[0]).toEqual({
      symbol: 'BNBUSDT',
      clientOrderId: row.clientId,
    });
  });

  it('2. an exit is sent as a reduce-only SELL of a long', async () => {
    const ctx = makeContext();
    const row = orderRow({ kind: 'exit', side: 'sell', reduceOnly: true });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.marketOrderQueue.push({
      orderId: 100,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'SELL',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100,
      reduceOnly: true,
      updateTime: 1_000_010,
    });

    const res = await sendMarketOrder(ctx.deps, row);
    expect(res.status).toBe('filled');
    expect(ctx.venue.calls.marketOrder).toHaveLength(1);
    expect(ctx.venue.calls.marketOrder[0].side).toBe('SELL');
    expect(ctx.venue.calls.marketOrder[0].reduceOnly).toBe(true);
  });

  it('3. a row is sent at most once: a second send of the same row makes no venue call', async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.marketOrderQueue.push({
      orderId: 3547374562,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100,
      reduceOnly: false,
      updateTime: 1_000_050,
    });

    const first = await sendMarketOrder(ctx.deps, row);
    expect(first.status).toBe('filled');
    expect(ctx.venue.calls.marketOrder).toHaveLength(1);

    const second = await sendMarketOrder(ctx.deps, first);
    expect(second.status).toBe('filled');
    expect(ctx.venue.calls.marketOrder).toHaveLength(1);

    const third = await sendMarketOrder(ctx.deps, row);
    expect(third.status).toBe('filled');
    expect(ctx.venue.calls.marketOrder).toHaveLength(1);
  });

  it('4. a row another pass holds is not sent', async () => {
    const ctx = makeContext();
    const row = orderRow({ claimedBy: 'instance-b2', claimedAt: 1_000_000 });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    const res = await sendMarketOrder(ctx.deps, row);
    expect(res.claimedBy).toBe('instance-b2');
    expect(ctx.venue.calls.marketOrder).toHaveLength(0);
  });

  it('5. no quote does not stop the order', async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push(new Error('ticker unavailable'));
    ctx.venue.marketOrderQueue.push({
      orderId: 101,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100,
      reduceOnly: false,
      updateTime: 1_000_010,
    });

    const res = await sendMarketOrder(ctx.deps, row);
    expect(res.status).toBe('filled');
    expect(res.venueBid).toBeNull();
    expect(res.venueAsk).toBeNull();
    expect(ctx.venue.calls.marketOrder).toHaveLength(1);
    expect(ctx.logs.some((l) => l.event === 'live_order_no_quote')).toBe(true);
  });

  it("6. a refusal ends the row as rejected with the venue's code, and nothing is sent again", async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.marketOrderQueue.push(new FakeVenueError('refused by venue', 'refused', -2019));

    const res = await sendMarketOrder(ctx.deps, row);
    expect(res.status).toBe('rejected');
    expect(res.reason).toBe('venue_refused');
    expect(res.venueCode).toBe(-2019);

    const resolved = await resolveMarketOrder(ctx.deps, res);
    expect(resolved.status).toBe('rejected');
    expect(ctx.venue.calls.orderByClientId).toHaveLength(0);
  });

  it('7. an order the venue client refused to send is given back as unsent, and the SAME row is sent by a later pass', async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.marketOrderQueue.push(new FakeVenueError('cannot send', 'not_sent', null));

    const res = await sendMarketOrder(ctx.deps, row);
    // Not final, not sent: it used up nothing.
    expect(res).toMatchObject({ status: 'pending', sentAt: null, attempts: 0, reason: 'not_sent', venueOrderId: null });
    expect(ctx.venue.calls.marketOrder).toHaveLength(1);
    expect(ctx.logs.some((l) => l.event === 'live_order_not_sent' && l.data?.released === true)).toBe(true);

    // The next pass sends the same client id, and this time it is claimed and sent.
    ctx.now = 1_002_000;
    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_002_000 });
    ctx.venue.marketOrderQueue.push(new FakeVenueError('timeout', 'unknown', null));
    const again = await sendMarketOrder(ctx.deps, res);
    expect(ctx.venue.calls.marketOrder).toHaveLength(2);
    expect(again).toMatchObject({ status: 'unknown', sentAt: 1_002_000, attempts: 1 });
    // A send of unknown outcome is NOT given back: it may be on the venue.
    const third = await sendMarketOrder(ctx.deps, again);
    expect(ctx.venue.calls.marketOrder).toHaveLength(2);
    expect(third.sentAt).toBe(1_002_000);
  });

  it('7b. a claim that grew old before the send (a stalled quote read) is not sent on', async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
    // The quote read takes 5_001 ms.
    const realTicker = ctx.venue.bookTicker.bind(ctx.venue);
    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.bookTicker = async (symbol: string) => {
      const answer = await realTicker(symbol);
      ctx.now = 1_005_001;
      return answer;
    };
    const res = await sendMarketOrder(ctx.deps, row);
    expect(ctx.venue.calls.marketOrder).toHaveLength(0);
    expect(res).toMatchObject({ status: 'pending', sentAt: null, attempts: 0 });

    // Exactly at the bound it is still sent.
    const ok = makeContext();
    ok.store.rows.set(ok.store.key(row.venue, row.clientId), { ...row });
    const okTicker = ok.venue.bookTicker.bind(ok.venue);
    ok.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ok.venue.bookTicker = async (symbol: string) => {
      const answer = await okTicker(symbol);
      ok.now = 1_005_000;
      return answer;
    };
    ok.venue.marketOrderQueue.push(new FakeVenueError('timeout', 'unknown', null));
    await sendMarketOrder(ok.deps, row);
    expect(ok.venue.calls.marketOrder).toHaveLength(1);

    // A sender whose row another instance took in the meantime cannot give it back, and sends nothing.
    const stolen = makeContext();
    stolen.store.rows.set(stolen.store.key(row.venue, row.clientId), { ...row });
    const stolenTicker = stolen.venue.bookTicker.bind(stolen.venue);
    stolen.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    stolen.venue.bookTicker = async (symbol: string) => {
      const answer = await stolenTicker(symbol);
      stolen.now = 1_070_000;
      const held = stolen.store.rows.get(stolen.store.key(row.venue, row.clientId))!;
      Object.assign(held, { claimedBy: 'instance-b2', status: 'rejected', reason: 'not_placed' });
      return answer;
    };
    const late = await sendMarketOrder(stolen.deps, row);
    expect(stolen.venue.calls.marketOrder).toHaveLength(0);
    expect(late).toMatchObject({ status: 'rejected', reason: 'not_placed', claimedBy: 'instance-b2' });
  });

  it('8. an unknown outcome is never sent again: the row is unknown and the venue is asked', async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.marketOrderQueue.push(new FakeVenueError('timeout', 'unknown', null));

    const res = await sendMarketOrder(ctx.deps, row);
    expect(res.status).toBe('unknown');
    expect(ctx.venue.calls.marketOrder).toHaveLength(1);

    ctx.venue.orderByClientIdQueue.push({
      orderId: 200,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100.02,
      reduceOnly: false,
      updateTime: 1_000_050,
    });

    const resolved = await resolveMarketOrder(ctx.deps, res);
    expect(resolved.status).toBe('filled');
    expect(ctx.venue.calls.marketOrder).toHaveLength(1);
  });

  it('9. "the venue does not know it" is believed only after the backoff, and never for a row that has a venue order id', async () => {
    const ctx = makeContext();
    const row = orderRow({ status: 'unknown', sentAt: 1_000_000, venueOrderId: null });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.now = 1_029_999;
    ctx.venue.orderByClientIdQueue.push(null);
    const res1 = await resolveMarketOrder(ctx.deps, row);
    expect(res1.status).toBe('unknown');

    ctx.now = 1_030_000;
    ctx.venue.orderByClientIdQueue.push(null);
    const res2 = await resolveMarketOrder(ctx.deps, res1);
    expect(res2.status).toBe('rejected');
    expect(res2.reason).toBe('not_placed');

    const row2 = orderRow({
      clientId: 'second-id',
      status: 'unknown',
      sentAt: 1_000_000,
      venueOrderId: 77,
    });
    ctx.store.rows.set(ctx.store.key(row2.venue, row2.clientId), { ...row2 });

    ctx.now = 2_000_000;
    ctx.venue.orderByClientIdQueue.push(null);
    const res3 = await resolveMarketOrder(ctx.deps, row2);
    expect(res3.status).toBe('unknown');
  });

  it('10. a filled order without a price stays unknown and keeps its venue order id', async () => {
    const ctx1 = makeContext();
    const row1 = orderRow();
    ctx1.store.rows.set(ctx1.store.key(row1.venue, row1.clientId), { ...row1 });

    ctx1.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx1.venue.marketOrderQueue.push({
      orderId: 301,
      clientOrderId: row1.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 1_000_050,
    });
    ctx1.venue.orderByClientIdQueue.push({
      orderId: 301,
      clientOrderId: row1.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 1_000_050,
    });

    const res1 = await sendMarketOrder(ctx1.deps, row1);
    expect(res1.status).toBe('unknown');
    expect(res1.venueOrderId).toBe(301);
    expect(res1.executedQty).toBeNull();

    const ctx2 = makeContext();
    const row2 = orderRow({ clientId: 'id-query-throws' });
    ctx2.store.rows.set(ctx2.store.key(row2.venue, row2.clientId), { ...row2 });

    ctx2.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx2.venue.marketOrderQueue.push({
      orderId: 302,
      clientOrderId: row2.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 1_000_050,
    });
    ctx2.venue.orderByClientIdQueue.push(new Error('price query failed'));

    const res2 = await sendMarketOrder(ctx2.deps, row2);
    expect(res2.status).toBe('unknown');
    expect(res2.venueOrderId).toBe(302);
    expect(res2.executedQty).toBeNull();

    ctx1.venue.orderByClientIdQueue.push({
      orderId: 301,
      clientOrderId: row1.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100.02,
      reduceOnly: false,
      updateTime: 1_000_050,
    });

    const resolved = await resolveMarketOrder(ctx1.deps, res1);
    expect(resolved.status).toBe('filled');
    expect(resolved.executedQty).toBe(2.8);
    expect(resolved.avgPrice).toBe(100.02);
  });

  it("11. the venue's other words: a partial fill, no fill, and an order still working", async () => {
    const ctx = makeContext();

    const rowA = orderRow({ clientId: 'case-a', status: 'unknown', sentAt: 1_000_000 });
    ctx.store.rows.set(ctx.store.key(rowA.venue, rowA.clientId), { ...rowA });
    ctx.venue.orderByClientIdQueue.push({
      orderId: 401,
      clientOrderId: rowA.clientId,
      symbol: 'BNBUSDT',
      status: 'CANCELED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 1.4,
      avgPrice: 100,
      reduceOnly: false,
      updateTime: 1_000_010,
    });
    const resA = await resolveMarketOrder(ctx.deps, rowA);
    expect(resA.status).toBe('partial');
    expect(resA.executedQty).toBe(1.4);

    const rowB = orderRow({ clientId: 'case-b', status: 'unknown', sentAt: 1_000_000 });
    ctx.store.rows.set(ctx.store.key(rowB.venue, rowB.clientId), { ...rowB });
    ctx.venue.orderByClientIdQueue.push({
      orderId: 402,
      clientOrderId: rowB.clientId,
      symbol: 'BNBUSDT',
      status: 'EXPIRED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 0,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 1_000_010,
    });
    const resB = await resolveMarketOrder(ctx.deps, rowB);
    expect(resB.status).toBe('rejected');
    expect(resB.reason).toBe('no_fill');

    const rowC = orderRow({ clientId: 'case-c', status: 'unknown', sentAt: 1_000_000 });
    ctx.store.rows.set(ctx.store.key(rowC.venue, rowC.clientId), { ...rowC });
    ctx.venue.orderByClientIdQueue.push({
      orderId: 403,
      clientOrderId: rowC.clientId,
      symbol: 'BNBUSDT',
      status: 'NEW',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 0,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 1_000_010,
    });
    const resC = await resolveMarketOrder(ctx.deps, rowC);
    expect(resC.status).toBe('unknown');

    const rowD = orderRow({ clientId: 'case-d', status: 'unknown', sentAt: 1_000_000 });
    ctx.store.rows.set(ctx.store.key(rowD.venue, rowD.clientId), { ...rowD });
    ctx.venue.orderByClientIdQueue.push({
      orderId: 404,
      clientOrderId: rowD.clientId,
      symbol: 'BNBUSDT',
      status: 'PARTIALLY_FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 1,
      avgPrice: 100,
      reduceOnly: false,
      updateTime: 1_000_010,
    });
    const resD = await resolveMarketOrder(ctx.deps, rowD);
    expect(resD.status).toBe('unknown');
  });

  it('12. resolve makes no call for a row that was never sent or is final, and a failed query records nothing', async () => {
    const ctx = makeContext();
    const rowPending = orderRow({ status: 'pending', sentAt: null });
    const rowFilled = orderRow({ status: 'filled', sentAt: 1_000_000 });

    const res1 = await resolveMarketOrder(ctx.deps, rowPending);
    expect(res1.status).toBe('pending');
    expect(ctx.venue.calls.orderByClientId).toHaveLength(0);

    const res2 = await resolveMarketOrder(ctx.deps, rowFilled);
    expect(res2.status).toBe('filled');
    expect(ctx.venue.calls.orderByClientId).toHaveLength(0);

    const rowUnknown = orderRow({ status: 'unknown', sentAt: 1_000_000 });
    ctx.store.rows.set(ctx.store.key(rowUnknown.venue, rowUnknown.clientId), { ...rowUnknown });
    ctx.venue.orderByClientIdQueue.push(new Error('query connection error'));

    const res3 = await resolveMarketOrder(ctx.deps, rowUnknown);
    expect(res3.status).toBe('unknown');
    expect(ctx.logs.some((l) => l.event === 'live_order_query_failed')).toBe(true);
  });

  it('13. the price query of a send must be the same order', async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.marketOrderQueue.push({
      orderId: 5,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 1_000_050,
    });
    ctx.venue.orderByClientIdQueue.push({
      orderId: 6,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100,
      reduceOnly: false,
      updateTime: 1_000_050,
    });

    const res = await sendMarketOrder(ctx.deps, row);
    expect(res.status).toBe('unknown');
    expect(res.venueOrderId).toBe(5);
  });

  it('14. a stop that the venue takes is working with its 16 digit id', async () => {
    const ctx = makeContext();
    const row = orderRow({
      kind: 'stop',
      side: 'sell',
      triggerPrice: 98,
      reduceOnly: true,
      clientId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
    });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.stopMarketOrderQueue.push({
      algoId: 1000000296245676,
      clientAlgoId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
    });

    const res = await sendStopOrder(ctx.deps, row);

    expect(res.status).toBe('working');
    expect(res.venueOrderId).toBe(1000000296245676);
    expect(res.venueStatus).toBe('NEW');

    expect(ctx.venue.calls.stopMarketOrder).toHaveLength(1);
    expect(ctx.venue.calls.stopMarketOrder[0]).toEqual({
      symbol: 'BNBUSDT',
      side: 'SELL',
      triggerPrice: 98,
      quantity: 2.8,
      clientAlgoId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
    });
  });

  it('15. a stop is sent at most once, and a stop already through its trigger ends rejected with code -2021', async () => {
    const ctx = makeContext();
    const workingRow = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      sentAt: 1_000_000,
      venueOrderId: 1000000296245676,
    });
    ctx.store.rows.set(ctx.store.key(workingRow.venue, workingRow.clientId), { ...workingRow });

    const second = await sendStopOrder(ctx.deps, workingRow);
    expect(second.status).toBe('working');
    expect(ctx.venue.calls.stopMarketOrder).toHaveLength(0);

    const freshStop = orderRow({
      kind: 'stop',
      side: 'sell',
      triggerPrice: 98,
      clientId: 'fresh-stop-through',
    });
    ctx.store.rows.set(ctx.store.key(freshStop.venue, freshStop.clientId), { ...freshStop });

    ctx.venue.stopMarketOrderQueue.push(
      new FakeVenueError('stop price through', 'refused', -2021)
    );

    const res = await sendStopOrder(ctx.deps, freshStop);
    expect(res.status).toBe('rejected');
    expect(res.reason).toBe('venue_refused');
    expect(res.venueCode).toBe(STOP_THROUGH_CODE);
  });

  it('16. a stop of unknown outcome is asked about, never sent again', async () => {
    const ctx = makeContext();
    const row = orderRow({ kind: 'stop', triggerPrice: 98, clientId: 'ls-stop-unknown' });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.stopMarketOrderQueue.push(new FakeVenueError('timeout', 'unknown', null));

    const res = await sendStopOrder(ctx.deps, row);
    expect(res.status).toBe('unknown');

    ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 1000000296245676,
      clientAlgoId: row.clientId,
      symbol: 'BNBUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'NEW',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: null,
    });

    const resolved = await resolveStopOrder(ctx.deps, res);
    expect(resolved.status).toBe('working');
    expect(resolved.venueOrderId).toBe(1000000296245676);
    expect(ctx.venue.calls.stopMarketOrder).toHaveLength(1);

    const row2 = orderRow({ kind: 'stop', triggerPrice: 98, clientId: 'ls-stop-null' });
    ctx.store.rows.set(ctx.store.key(row2.venue, row2.clientId), { ...row2 });
    ctx.venue.stopMarketOrderQueue.push(new FakeVenueError('timeout', 'unknown', null));
    const res2 = await sendStopOrder(ctx.deps, row2);
    expect(res2.status).toBe('unknown');

    ctx.now = 1_029_999;
    ctx.venue.algoOrderByClientIdQueue.push(null);
    const resolvedBefore = await resolveStopOrder(ctx.deps, res2);
    expect(resolvedBefore.status).toBe('unknown');

    ctx.now = 1_030_000;
    ctx.venue.algoOrderByClientIdQueue.push(null);
    const resolvedAt = await resolveStopOrder(ctx.deps, resolvedBefore);
    expect(resolvedAt.status).toBe('rejected');
    expect(resolvedAt.reason).toBe('not_placed');
  });

  it('17. a working stop the venue does not show is never taken for not placed, and for gone only on the venue\'s own word', async () => {
    const make = () => {
      const ctx = makeContext();
      const row = orderRow({ kind: 'stop', triggerPrice: 98, status: 'working', venueOrderId: 1000000296245676, sentAt: 1_000_000 });
      ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
      return { ctx, row };
    };

    // A stop that has rested for hours and is missing from ONE read: nothing but a mark. No cancel.
    const { ctx, row } = make();
    ctx.now = 15_000_000;
    ctx.venue.algoOrderByClientIdQueue.push(null);
    const first = await resolveStopOrder(ctx.deps, row);
    expect(first).toMatchObject({ status: 'working', reason: 'missing_since:15000000', venueOrderId: 1000000296245676 });
    expect(ctx.venue.calls.cancelAlgoOrder).toHaveLength(0);
    expect(ctx.logs.some((l) => l.event === 'live_stop_missing_at_venue')).toBe(true);

    // Still missing 29_999 ms later: still nothing.
    ctx.now = 15_029_999;
    ctx.venue.algoOrderByClientIdQueue.push(null);
    const second = await resolveStopOrder(ctx.deps, first);
    expect(second.status).toBe('working');
    expect(ctx.venue.calls.cancelAlgoOrder).toHaveLength(0);

    // Missing for the whole backoff: the venue is asked to cancel it by its id. "No such order" means gone.
    ctx.now = 15_030_000;
    ctx.venue.algoOrderByClientIdQueue.push(null);
    ctx.venue.cancelAlgoOrderQueue.push(new FakeVenueError('Unknown order sent.', 'refused', -2011));
    const third = await resolveStopOrder(ctx.deps, second);
    expect(ctx.venue.calls.cancelAlgoOrder).toEqual([{ symbol: row.symbol, algoId: 1000000296245676 }]);
    expect(third).toMatchObject({ status: 'cancelled', reason: 'gone' });
    expect(third.reason).not.toBe('not_placed');

    // The cancel is CONFIRMED: the stop did rest (the reads lagged). It is cancelled now, not "gone",
    // so no second stop is ever placed beside a resting one.
    const b = make();
    b.ctx.now = 15_000_000;
    b.ctx.venue.algoOrderByClientIdQueue.push(null);
    const marked = await resolveStopOrder(b.ctx.deps, b.row);
    b.ctx.now = 15_030_000;
    b.ctx.venue.algoOrderByClientIdQueue.push(null);
    b.ctx.venue.cancelAlgoOrderQueue.push(undefined as never);
    const cancelled = await resolveStopOrder(b.ctx.deps, marked);
    expect(cancelled).toMatchObject({ status: 'cancelled', reason: 'cancelled_unlisted', venueStatus: 'CANCELED' });

    // The cancel has no clear answer: the row stays as it is.
    const c = make();
    c.ctx.now = 15_000_000;
    c.ctx.venue.algoOrderByClientIdQueue.push(null);
    const cMarked = await resolveStopOrder(c.ctx.deps, c.row);
    c.ctx.now = 15_030_000;
    c.ctx.venue.algoOrderByClientIdQueue.push(null);
    c.ctx.venue.cancelAlgoOrderQueue.push(new FakeVenueError('timeout', 'unknown', null));
    expect((await resolveStopOrder(c.ctx.deps, cMarked)).status).toBe('working');

    // A stop that is listed again loses its mark.
    const d = make();
    d.ctx.now = 15_000_000;
    d.ctx.venue.algoOrderByClientIdQueue.push(null);
    const dMarked = await resolveStopOrder(d.ctx.deps, d.row);
    d.ctx.now = 15_040_000;
    d.ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 1000000296245676,
      clientAlgoId: d.row.clientId,
      symbol: d.row.symbol,
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'NEW',
      triggerPrice: 98,
      quantity: d.row.qty,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: null,
    });
    const back = await resolveStopOrder(d.ctx.deps, dMarked);
    expect(back).toMatchObject({ status: 'working', reason: null });
    expect(d.ctx.venue.calls.cancelAlgoOrder).toHaveLength(0);
  });

  it('17b. a stop whose claim grew old before the send is not sent on', async () => {
    const ctx = makeContext();
    const row = orderRow({ kind: 'stop', triggerPrice: 98 });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
    // The process stalls between the claim and the send.
    const realClaim = ctx.store.claimLiveSend.bind(ctx.store);
    ctx.store.claimLiveSend = async (q) => {
      const claimed = await realClaim(q);
      ctx.now = 1_005_001;
      return claimed;
    };
    const res = await sendStopOrder(ctx.deps, row);
    expect(ctx.venue.calls.stopMarketOrder).toHaveLength(0);
    expect(res).toMatchObject({ status: 'pending', sentAt: null, attempts: 0 });
  });

  it('18. a triggered stop is filled from the fills of the order it created', async () => {
    const ctx = makeContext();
    const row = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 1000000296251561,
      sentAt: 1_000_000,
      clientId: 'ls-trig',
    });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 1000000296251561,
      clientAlgoId: row.clientId,
      symbol: 'BNBUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'FINISHED',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: 3547379184,
    });
    ctx.venue.userTradesQueue.push([
      {
        id: 1,
        orderId: 3547379184,
        symbol: 'BNBUSDT',
        side: 'SELL',
        price: 98,
        qty: 2,
        realizedPnl: 0,
        commission: 0.05,
        commissionAsset: 'USDT',
        time: 10,
      },
      {
        id: 2,
        orderId: 3547379184,
        symbol: 'BNBUSDT',
        side: 'SELL',
        price: 97.5,
        qty: 0.8,
        realizedPnl: 0,
        commission: 0.02,
        commissionAsset: 'USDT',
        time: 12,
      },
    ]);

    const res = await resolveStopOrder(ctx.deps, row);
    expect(res.status).toBe('filled');
    expect(res.executedQty).toBe(2.8);
    expect(res.avgPrice).toBeCloseTo(97.857142857, 6);
    expect(res.triggeredOrderId).toBe(3547379184);
    expect(res.venueStatus).toBe('FINISHED');
    expect(res.venueT).toBe(12);

    expect(ctx.venue.calls.userTrades).toHaveLength(1);
    expect(ctx.venue.calls.userTrades[0]).toEqual({
      symbol: 'BNBUSDT',
      orderId: 3547379184,
    });
  });

  it('19. a triggered stop whose fills are not readable yet stays as it is', async () => {
    const ctx = makeContext();

    const row1 = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 1,
      sentAt: 1_000_000,
      clientId: 'stop-act-null',
    });
    ctx.store.rows.set(ctx.store.key(row1.venue, row1.clientId), { ...row1 });
    ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 1,
      clientAlgoId: row1.clientId,
      symbol: 'BNBUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'FINISHED',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: null,
    });
    const res1 = await resolveStopOrder(ctx.deps, row1);
    expect(res1.status).toBe('working');

    const row2 = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 2,
      sentAt: 1_000_000,
      clientId: 'stop-fills-empty',
    });
    ctx.store.rows.set(ctx.store.key(row2.venue, row2.clientId), { ...row2 });
    ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 2,
      clientAlgoId: row2.clientId,
      symbol: 'BNBUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'FINISHED',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: 55,
    });
    ctx.venue.userTradesQueue.push([]);
    const res2 = await resolveStopOrder(ctx.deps, row2);
    expect(res2.status).toBe('working');

    const row3 = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 3,
      sentAt: 1_000_000,
      clientId: 'stop-fills-throw',
    });
    ctx.store.rows.set(ctx.store.key(row3.venue, row3.clientId), { ...row3 });
    ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 3,
      clientAlgoId: row3.clientId,
      symbol: 'BNBUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'FINISHED',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: 56,
    });
    ctx.venue.userTradesQueue.push(new Error('trades fail'));
    const res3 = await resolveStopOrder(ctx.deps, row3);
    expect(res3.status).toBe('working');
  });

  it('20. a stop the venue reports cancelled, expired or rejected is cancelled, and an unread word changes nothing', async () => {
    const ctx = makeContext();

    for (const word of ['CANCELED', 'EXPIRED', 'REJECTED'] as const) {
      const r = orderRow({
        kind: 'stop',
        triggerPrice: 98,
        status: 'working',
        venueOrderId: 10,
        sentAt: 1_000_000,
        clientId: `stop-${word}`,
      });
      ctx.store.rows.set(ctx.store.key(r.venue, r.clientId), { ...r });
      ctx.venue.algoOrderByClientIdQueue.push({
        algoId: 10,
        clientAlgoId: r.clientId,
        symbol: 'BNBUSDT',
        side: 'SELL',
        type: 'STOP_MARKET',
        algoStatus: word,
        triggerPrice: 98,
        quantity: 2.8,
        reduceOnly: true,
        closePosition: false,
        workingType: 'CONTRACT_PRICE',
        actualOrderId: null,
      });
      const res = await resolveStopOrder(ctx.deps, r);
      expect(res.status).toBe('cancelled');
      expect(res.venueStatus).toBe(word);
    }

    for (const word of ['TRIGGERED', '']) {
      const r = orderRow({
        kind: 'stop',
        triggerPrice: 98,
        status: 'working',
        venueOrderId: 11,
        sentAt: 1_000_000,
        clientId: `stop-word-${word || 'empty'}`,
      });
      ctx.store.rows.set(ctx.store.key(r.venue, r.clientId), { ...r });
      ctx.venue.algoOrderByClientIdQueue.push({
        algoId: 11,
        clientAlgoId: r.clientId,
        symbol: 'BNBUSDT',
        side: 'SELL',
        type: 'STOP_MARKET',
        algoStatus: word,
        triggerPrice: 98,
        quantity: 2.8,
        reduceOnly: true,
        closePosition: false,
        workingType: 'CONTRACT_PRICE',
        actualOrderId: null,
      });
      const res = await resolveStopOrder(ctx.deps, r);
      expect(res.status).toBe('working');
      expect(
        ctx.logs.some((l) => l.event === 'live_stop_state_unread' && l.data?.algoStatus === word)
      ).toBe(true);
    }
  });

  it('21. cancel: a confirmed cancel is recorded without asking the venue again', async () => {
    const ctx = makeContext();
    const row = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 1000000296245676,
      sentAt: 1_000_000,
      clientId: 'stop-cancel-ok',
    });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.cancelAlgoOrderQueue.push(undefined);

    const res = await cancelStopOrder(ctx.deps, row);
    expect(res.status).toBe('cancelled');
    expect(res.venueStatus).toBe('CANCELED');

    expect(ctx.venue.calls.cancelAlgoOrder).toHaveLength(1);
    expect(ctx.venue.calls.cancelAlgoOrder[0]).toEqual({
      symbol: 'BNBUSDT',
      algoId: 1000000296245676,
    });
    expect(ctx.venue.calls.algoOrderByClientId).toHaveLength(0);
  });

  it('22. cancel of a stop that is gone asks why: it triggered, or it was cancelled', async () => {
    const ctx = makeContext();

    const rowA = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 1000000296245676,
      sentAt: 1_000_000,
      clientId: 'stop-cancel-case-a',
    });
    ctx.store.rows.set(ctx.store.key(rowA.venue, rowA.clientId), { ...rowA });
    ctx.venue.cancelAlgoOrderQueue.push(
      new FakeVenueError('order gone', 'refused', ORDER_GONE_CODE)
    );
    ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 1000000296245676,
      clientAlgoId: rowA.clientId,
      symbol: 'BNBUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'FINISHED',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: 999,
    });
    ctx.venue.userTradesQueue.push([
      {
        id: 1,
        orderId: 999,
        symbol: 'BNBUSDT',
        side: 'SELL',
        price: 98,
        qty: 2.8,
        realizedPnl: 0,
        commission: 0.05,
        commissionAsset: 'USDT',
        time: 15,
      },
    ]);
    const resA = await cancelStopOrder(ctx.deps, rowA);
    expect(resA.status).toBe('filled');

    const rowB = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 1000000296245676,
      sentAt: 1_000_000,
      clientId: 'stop-cancel-case-b',
    });
    ctx.store.rows.set(ctx.store.key(rowB.venue, rowB.clientId), { ...rowB });
    ctx.venue.cancelAlgoOrderQueue.push(
      new FakeVenueError('order gone', 'refused', ORDER_GONE_CODE)
    );
    ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 1000000296245676,
      clientAlgoId: rowB.clientId,
      symbol: 'BNBUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'CANCELED',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: null,
    });
    const resB = await cancelStopOrder(ctx.deps, rowB);
    expect(resB.status).toBe('cancelled');

    const rowC = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 1000000296245676,
      sentAt: 1_000_000,
      clientId: 'stop-cancel-case-c',
    });
    ctx.store.rows.set(ctx.store.key(rowC.venue, rowC.clientId), { ...rowC });
    ctx.venue.cancelAlgoOrderQueue.push(
      new FakeVenueError('order gone', 'refused', ORDER_GONE_CODE)
    );
    ctx.venue.algoOrderByClientIdQueue.push({
      algoId: 1000000296245676,
      clientAlgoId: rowC.clientId,
      symbol: 'BNBUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'NEW',
      triggerPrice: 98,
      quantity: 2.8,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: null,
    });
    const resC = await cancelStopOrder(ctx.deps, rowC);
    expect(resC.status).toBe('working');
  });

  it('23. cancel that fails for another reason records nothing', async () => {
    const ctx = makeContext();

    const row1 = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 100,
      clientId: 'c-fail-unknown',
    });
    ctx.store.rows.set(ctx.store.key(row1.venue, row1.clientId), { ...row1 });
    ctx.venue.cancelAlgoOrderQueue.push(new FakeVenueError('timeout', 'unknown', null));
    const res1 = await cancelStopOrder(ctx.deps, row1);
    expect(res1.status).toBe('working');

    const row2 = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 101,
      clientId: 'c-fail-refused-other',
    });
    ctx.store.rows.set(ctx.store.key(row2.venue, row2.clientId), { ...row2 });
    ctx.venue.cancelAlgoOrderQueue.push(new FakeVenueError('bad req', 'refused', -1021));
    const res2 = await cancelStopOrder(ctx.deps, row2);
    expect(res2.status).toBe('working');

    const row3 = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: 102,
      clientId: 'c-fail-not-sent',
    });
    ctx.store.rows.set(ctx.store.key(row3.venue, row3.clientId), { ...row3 });
    ctx.venue.cancelAlgoOrderQueue.push(new FakeVenueError('not sent', 'not_sent', null));
    const res3 = await cancelStopOrder(ctx.deps, row3);
    expect(res3.status).toBe('working');

    expect(ctx.venue.calls.algoOrderByClientId).toHaveLength(0);
    expect(ctx.logs.filter((l) => l.event === 'live_stop_cancel_failed')).toHaveLength(3);
  });

  it('24. cancel makes no call for a row that is not working or has no venue id', async () => {
    const ctx = makeContext();

    const pendingRow = orderRow({ kind: 'stop', triggerPrice: 98, status: 'pending' });
    const unknownRow = orderRow({ kind: 'stop', triggerPrice: 98, status: 'unknown' });
    const cancelledRow = orderRow({ kind: 'stop', triggerPrice: 98, status: 'cancelled' });
    const filledRow = orderRow({ kind: 'stop', triggerPrice: 98, status: 'filled' });
    const workingNoId = orderRow({
      kind: 'stop',
      triggerPrice: 98,
      status: 'working',
      venueOrderId: null,
    });

    for (const r of [pendingRow, unknownRow, cancelledRow, filledRow, workingNoId]) {
      const res = await cancelStopOrder(ctx.deps, r);
      expect(res.status).toBe(r.status);
    }
    expect(ctx.venue.calls.cancelAlgoOrder).toHaveLength(0);
  });

  it('25. each function refuses a row of the wrong kind', async () => {
    const ctx = makeContext();
    const stopRow = orderRow({ kind: 'stop', triggerPrice: 98 });
    const entryRow = orderRow({ kind: 'entry' });
    const stopNoPrice = orderRow({ kind: 'stop', triggerPrice: null });
    const stopZeroPrice = orderRow({ kind: 'stop', triggerPrice: 0 });

    await expect(sendMarketOrder(ctx.deps, stopRow)).rejects.toThrow(RangeError);
    await expect(resolveMarketOrder(ctx.deps, stopRow)).rejects.toThrow(RangeError);
    await expect(sendStopOrder(ctx.deps, entryRow)).rejects.toThrow(RangeError);
    await expect(resolveStopOrder(ctx.deps, entryRow)).rejects.toThrow(RangeError);
    await expect(cancelStopOrder(ctx.deps, entryRow)).rejects.toThrow(RangeError);
    await expect(sendStopOrder(ctx.deps, stopNoPrice)).rejects.toThrow(RangeError);
    await expect(sendStopOrder(ctx.deps, stopZeroPrice)).rejects.toThrow(RangeError);

    expect(ctx.store.calls.claimLiveSend).toBe(0);
    expect(ctx.store.calls.takeLiveOrder).toBe(0);
    expect(ctx.venue.calls.marketOrder).toHaveLength(0);
    expect(ctx.venue.calls.stopMarketOrder).toHaveLength(0);
    expect(ctx.venue.calls.cancelAlgoOrder).toHaveLength(0);
  });

  it('26. a result that cannot be written (the claim was lost) changes nothing and the row is returned as it stands', async () => {
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });

    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 1_000_000 });
    ctx.venue.marketOrderQueue.push({
      orderId: 9999,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100,
      reduceOnly: false,
      updateTime: 1_000_050,
    });

    const origMarketOrder = ctx.venue.marketOrder.bind(ctx.venue);
    ctx.venue.marketOrder = async (args) => {
      const res = await origMarketOrder(args);
      ctx.store.rows.get(ctx.store.key(row.venue, row.clientId))!.claimedBy = 'instance-b2';
      return res;
    };

    const res = await sendMarketOrder(ctx.deps, row);
    expect(res.claimedBy).toBe('instance-b2');
    expect(res.status).toBe('pending');
  });

  // ---- Added by the author after reading the source. ----

  function workingStop(over?: Partial<LiveOrderRecord>): LiveOrderRecord {
    return orderRow({
      kind: 'stop',
      side: 'sell',
      reduceOnly: true,
      triggerPrice: 98,
      clientId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
      status: 'working',
      venueOrderId: 1000000296245676,
      venueStatus: 'NEW',
      attempts: 1,
      sentAt: 1_000_000,
      claimedBy: 'instance-a1',
      claimedAt: 1_000_000,
      ...over,
    });
  }
  const finished = (actualOrderId: number | null): PortAlgoOrder => ({
    algoId: 1000000296245676,
    clientAlgoId: 'ls0-0f8fad5bd9cb469fa16570867728950e',
    symbol: 'BNBUSDT',
    side: 'SELL',
    type: 'STOP_MARKET',
    algoStatus: 'FINISHED',
    triggerPrice: 98,
    quantity: 2.8,
    reduceOnly: true,
    closePosition: false,
    workingType: 'CONTRACT_PRICE',
    actualOrderId,
  });

  it('27. a stop that triggered without a fill is noted first, and ends as triggered_no_fill only after the backoff and an empty read of its fills', async () => {
    const ctx = makeContext();
    const row = workingStop();
    const key = ctx.store.key(row.venue, row.clientId);
    ctx.store.rows.set(key, { ...row });

    // First sight at 1_000_000: the state is noted with the time, the status stays working.
    ctx.venue.algoOrderByClientIdQueue.push(finished(3547379184));
    ctx.venue.userTradesQueue.push([]);
    let res = await resolveStopOrder(ctx.deps, row);
    expect(res.status).toBe('working');
    expect(res.venueStatus).toBe('FINISHED');
    expect(res.triggeredOrderId).toBe(3547379184);
    expect(res.venueT).toBe(1_000_000);

    // One millisecond before the backoff: still working, the noted time is not moved.
    ctx.now = 1_029_999;
    ctx.venue.algoOrderByClientIdQueue.push(finished(3547379184));
    ctx.venue.userTradesQueue.push([]);
    res = await resolveStopOrder(ctx.deps, res);
    expect(res.status).toBe('working');
    expect(res.venueT).toBe(1_000_000);

    // At the backoff, but the read of the fills fails: nothing is decided on a failed read.
    ctx.now = 1_030_000;
    ctx.venue.algoOrderByClientIdQueue.push(finished(3547379184));
    ctx.venue.userTradesQueue.push(new Error('timeout'));
    res = await resolveStopOrder(ctx.deps, res);
    expect(res.status).toBe('working');

    // At the backoff with an empty read: the row ends.
    ctx.venue.algoOrderByClientIdQueue.push(finished(3547379184));
    ctx.venue.userTradesQueue.push([]);
    res = await resolveStopOrder(ctx.deps, res);
    expect(res.status).toBe('cancelled');
    expect(res.reason).toBe('triggered_no_fill');
    expect(res.venueStatus).toBe('FINISHED');
    expect(res.triggeredOrderId).toBe(3547379184);
    expect(res.executedQty).toBeNull();

    // A final row is not asked about again.
    res = await resolveStopOrder(ctx.deps, res);
    expect(ctx.venue.calls.algoOrderByClientId).toHaveLength(4);
  });

  it('28. fills that arrive late still fill a stop that was noted as finished', async () => {
    const ctx = makeContext();
    const row = workingStop({ venueStatus: 'FINISHED', venueT: 1_000_000, triggeredOrderId: 3547379184 });
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
    ctx.now = 1_500_000;
    ctx.venue.algoOrderByClientIdQueue.push(finished(3547379184));
    ctx.venue.userTradesQueue.push([
      { id: 1, orderId: 3547379184, symbol: 'BNBUSDT', side: 'SELL', price: 98, qty: 2.8, realizedPnl: -5.6, commission: 0.1, commissionAsset: 'USDT', time: 1_000_500 },
    ]);
    const res = await resolveStopOrder(ctx.deps, row);
    expect(res.status).toBe('filled');
    expect(res.executedQty).toBe(2.8);
    expect(res.avgPrice).toBe(98);
    expect(res.venueT).toBe(1_000_500);
  });

  it('29. a finished stop that names no order yet is noted and never ended without a read of its fills', async () => {
    const ctx = makeContext();
    const row = workingStop();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
    ctx.venue.algoOrderByClientIdQueue.push(finished(null));
    let res = await resolveStopOrder(ctx.deps, row);
    expect(res.status).toBe('working');
    expect(res.venueStatus).toBe('FINISHED');
    expect(res.venueT).toBe(1_000_000);
    expect(ctx.venue.calls.userTrades).toHaveLength(0);
    // Long after the backoff, still without an order id: no fills were read, so it stays open.
    ctx.now = 5_000_000;
    ctx.venue.algoOrderByClientIdQueue.push(finished(null));
    res = await resolveStopOrder(ctx.deps, res);
    expect(res.status).toBe('working');
  });

  it('30. a cancel the venue confirmed is not undone by a failing store, and the venue is not asked again', async () => {
    const ctx = makeContext();
    const row = workingStop();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
    ctx.venue.cancelAlgoOrderQueue.push(undefined);
    const realRecord = ctx.store.recordLiveOrderResult.bind(ctx.store);
    ctx.store.recordLiveOrderResult = async () => {
      throw new Error('database down');
    };
    // The store's error reaches the caller as it is. It is not logged as a failed cancel, and no
    // state read is made (its queue is empty, a call would throw "unexpected call").
    await expect(cancelStopOrder(ctx.deps, row)).rejects.toThrow('database down');
    expect(ctx.logs.some((l) => l.event === 'live_stop_cancel_failed')).toBe(false);
    expect(ctx.venue.calls.cancelAlgoOrder).toHaveLength(1);
    expect(ctx.venue.calls.algoOrderByClientId).toHaveLength(0);
    ctx.store.recordLiveOrderResult = realRecord;
  });

  it('31. mutants: resolve asks the venue once, a working stop that reads NEW is not written again, and cancel only touches a working stop that has an id', async () => {
    // A filled order without a price: resolve makes ONE query and no second one for the price.
    const a = makeContext();
    const unknownRow = orderRow({ status: 'unknown', attempts: 1, sentAt: 1_000_000, claimedBy: 'instance-a1', claimedAt: 1_000_000 });
    a.store.rows.set(a.store.key(unknownRow.venue, unknownRow.clientId), { ...unknownRow });
    a.venue.orderByClientIdQueue.push({
      orderId: 77,
      clientOrderId: unknownRow.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 5,
    });
    const afterResolve = await resolveMarketOrder(a.deps, unknownRow);
    expect(afterResolve.status).toBe('unknown');
    expect(afterResolve.venueOrderId).toBe(77);
    expect(a.venue.calls.orderByClientId).toHaveLength(1);

    // A partial row is final: no call.
    const partial = orderRow({ status: 'partial', attempts: 1, sentAt: 1_000_000, executedQty: 1.4, avgPrice: 100 });
    a.store.rows.set(a.store.key(partial.venue, partial.clientId), { ...partial });
    const takesBefore = a.store.calls.takeLiveOrder;
    await resolveMarketOrder(a.deps, partial);
    expect(a.store.calls.takeLiveOrder).toBe(takesBefore);
    expect(a.venue.calls.orderByClientId).toHaveLength(1);

    // A working stop that the venue still reports NEW: nothing is written.
    const b = makeContext();
    const stop = workingStop();
    b.store.rows.set(b.store.key(stop.venue, stop.clientId), { ...stop });
    b.venue.algoOrderByClientIdQueue.push({ ...finished(null), algoStatus: 'NEW' });
    await resolveStopOrder(b.deps, stop);
    expect(b.store.calls.recordLiveOrderResult).toBe(0);

    // Cancel: a working stop without a venue id, and a stop of unknown outcome that has an id, get no cancel call.
    const c = makeContext();
    for (const row of [workingStop({ venueOrderId: null }), workingStop({ status: 'unknown' }), workingStop({ status: 'pending' })]) {
      c.store.rows.set(c.store.key(row.venue, row.clientId), { ...row });
      await cancelStopOrder(c.deps, row);
    }
    expect(c.venue.calls.cancelAlgoOrder).toHaveLength(0);
    expect(c.store.calls.takeLiveOrder).toBe(0);
    expect(c.logs).toHaveLength(0);

    // -2011 that did not come as a refusal (a 5xx carrying the code) says nothing: no state read.
    const d = makeContext();
    const stop2 = workingStop();
    d.store.rows.set(d.store.key(stop2.venue, stop2.clientId), { ...stop2 });
    d.venue.cancelAlgoOrderQueue.push(new FakeVenueError('server error', 'unknown', ORDER_GONE_CODE));
    const res = await cancelStopOrder(d.deps, stop2);
    expect(res.status).toBe('working');
    expect(d.venue.calls.algoOrderByClientId).toHaveLength(0);
    expect(d.logs.map((l) => l.event)).toEqual(['live_stop_cancel_failed']);
  });

  it('32. mutants: the guards before the store. A row that was sent, or is not pending, is never offered to the claim, and a row never sent or final is never asked about', async () => {
    const ctx = makeContext();
    const pendingStop = workingStop({ status: 'pending', venueOrderId: null, venueStatus: null, attempts: 0, sentAt: null, claimedBy: null, claimedAt: null });

    // Send: a pending row whose sentAt is set (a crash between the claim and the send), and a row
    // that is not pending while its sentAt is null. Neither reaches the claim or the venue.
    const cases: LiveOrderRecord[] = [
      orderRow({ status: 'pending', sentAt: 1_000_000, attempts: 1 }),
      orderRow({ status: 'unknown', sentAt: null }),
      orderRow({ status: 'rejected', sentAt: null }),
    ];
    for (const row of cases) {
      ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
      expect(await sendMarketOrder(ctx.deps, row)).toBe(row);
    }
    const stopCases: LiveOrderRecord[] = [
      { ...pendingStop, sentAt: 1_000_000, attempts: 1 },
      { ...pendingStop, status: 'unknown' },
      { ...pendingStop, status: 'cancelled' },
    ];
    for (const row of stopCases) {
      ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
      expect(await sendStopOrder(ctx.deps, row)).toBe(row);
    }
    expect(ctx.store.calls.claimLiveSend).toBe(0);
    expect(ctx.store.calls.getLiveOrder).toBe(0);
    expect(ctx.venue.calls.marketOrder).toHaveLength(0);
    expect(ctx.venue.calls.stopMarketOrder).toHaveLength(0);
    expect(ctx.venue.calls.bookTicker).toHaveLength(0);

    // Resolve: a row never sent, and a final row that was sent. Neither is taken or asked about.
    const neverSent = orderRow({ status: 'pending', sentAt: null });
    const finalSent = orderRow({ status: 'filled', sentAt: 1_000_000, attempts: 1, executedQty: 2.8, avgPrice: 100 });
    for (const row of [neverSent, finalSent]) {
      ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
      expect(await resolveMarketOrder(ctx.deps, row)).toBe(row);
    }
    const stopNeverSent = pendingStop;
    const stopFinalSent: LiveOrderRecord = { ...pendingStop, status: 'cancelled', sentAt: 1_000_000, attempts: 1 };
    for (const row of [stopNeverSent, stopFinalSent]) {
      ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
      expect(await resolveStopOrder(ctx.deps, row)).toBe(row);
    }
    expect(ctx.store.calls.takeLiveOrder).toBe(0);
    expect(ctx.venue.calls.orderByClientId).toHaveLength(0);
    expect(ctx.venue.calls.algoOrderByClientId).toHaveLength(0);
    expect(ctx.logs).toHaveLength(0);

    // A stop that never left (a pause, an unusable clock) is given back as unsent, not unknown and
    // not final, and the same row is sent by the next pass.
    const fresh = makeContext();
    fresh.store.rows.set(fresh.store.key(pendingStop.venue, pendingStop.clientId), { ...pendingStop });
    fresh.venue.stopMarketOrderQueue.push(new FakeVenueError('paused', 'not_sent', null));
    const res = await sendStopOrder(fresh.deps, pendingStop);
    expect(res).toMatchObject({ status: 'pending', sentAt: null, attempts: 0, reason: 'not_sent' });
    expect(fresh.venue.calls.stopMarketOrder).toHaveLength(1);
    fresh.venue.stopMarketOrderQueue.push({ algoId: 1000000296245999, clientAlgoId: pendingStop.clientId });
    const sent = await sendStopOrder(fresh.deps, res);
    expect(sent).toMatchObject({ status: 'working', venueOrderId: 1000000296245999, attempts: 1 });
    expect(fresh.venue.calls.stopMarketOrder).toHaveLength(2);
  });

  it('33. the values written are ones the store accepts: an order without an update time is recorded with a null time', async () => {
    // The real store refuses a venueT that is not above 0. A fill must never fail to be recorded for that.
    const ctx = makeContext();
    const row = orderRow();
    ctx.store.rows.set(ctx.store.key(row.venue, row.clientId), { ...row });
    const realRecord = ctx.store.recordLiveOrderResult.bind(ctx.store);
    const patches: PortOrderPatch[] = [];
    ctx.store.recordLiveOrderResult = async (q) => {
      patches.push(q.patch);
      for (const name of ['avgPrice', 'venueBid', 'venueAsk', 'venueT'] as const) {
        const value = q.patch[name];
        if (value !== undefined && value !== null && !(value > 0)) {
          throw new RangeError(`${name} must be above 0 or null`);
        }
      }
      return realRecord(q);
    };
    ctx.venue.bookTickerQueue.push({ bid: 99.99, ask: 100, time: 0 });
    ctx.venue.marketOrderQueue.push({
      orderId: 5,
      clientOrderId: row.clientId,
      symbol: 'BNBUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 2.8,
      executedQty: 2.8,
      avgPrice: 100.02,
      reduceOnly: false,
      updateTime: 0,
    });
    const res = await sendMarketOrder(ctx.deps, row);
    expect(res.status).toBe('filled');
    expect(res.venueT).toBeNull();
    expect(patches).toHaveLength(1);
    expect(patches[0].venueT).toBeNull();
  });

  it('34. abandonOrder ends a row that was never sent, and never a row that was', async () => {
    const ctx = makeContext();
    const never = orderRow();
    ctx.store.rows.set(ctx.store.key(never.venue, never.clientId), { ...never });
    const res = await abandonOrder(ctx.deps, never, 'abandoned');
    expect(res.status).toBe('rejected');
    expect(res.reason).toBe('abandoned');
    expect(res.sentAt).toBeNull();
    expect(res.attempts).toBe(0);
    // It can no longer be sent: the claim needs a pending row.
    expect(await sendMarketOrder(ctx.deps, res)).toBe(res);
    expect(ctx.venue.calls.marketOrder).toHaveLength(0);

    // A row that was sent (pending with a sentAt, unknown, working, final) is returned as it is, with no store call.
    const other = makeContext();
    for (const row of [
      orderRow({ status: 'pending', sentAt: 1_000_000, attempts: 1 }),
      orderRow({ status: 'unknown', sentAt: 1_000_000, attempts: 1 }),
      orderRow({ status: 'filled', sentAt: 1_000_000, attempts: 1 }),
    ]) {
      other.store.rows.set(other.store.key(row.venue, row.clientId), { ...row });
      expect(await abandonOrder(other.deps, row, 'abandoned')).toBe(row);
    }
    expect(other.store.calls.takeLiveOrder).toBe(0);
    expect(other.store.calls.recordLiveOrderResult).toBe(0);

    // The row was sent by another pass between the read and the take: it is left alone.
    const raced = makeContext();
    const stale = orderRow();
    raced.store.rows.set(raced.store.key(stale.venue, stale.clientId), { ...stale, sentAt: 1_000_000, attempts: 1, claimedBy: 'instance-a1', claimedAt: 1_000_000 });
    const left = await abandonOrder(raced.deps, stale, 'abandoned');
    expect(left.status).toBe('pending');
    expect(left.sentAt).toBe(1_000_000);
    expect(raced.store.calls.recordLiveOrderResult).toBe(0);

    // A row another pass holds is left alone too.
    const held = makeContext();
    held.store.rows.set(held.store.key(stale.venue, stale.clientId), { ...stale, claimedBy: 'instance-b2', claimedAt: 1_000_000 });
    expect((await abandonOrder(held.deps, stale, 'abandoned')).status).toBe('pending');
    expect(held.store.calls.recordLiveOrderResult).toBe(0);
  });
});
