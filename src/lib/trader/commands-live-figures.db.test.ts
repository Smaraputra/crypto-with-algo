// @vitest-environment node
import { randomUUID } from 'node:crypto';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { ensureTraderIndexes } from '@/lib/trader/store';
import { ensureDemoIndexes } from '@/lib/trader/demo/store';
import { ensureSignalIndexes } from '@/lib/trader/signals/store';
import { ensureLiveStateIndexes, nextLiveCloseSeq } from '@/lib/trader/live/state-store';
import { ensureLiveTradeIndexes, insertLiveTrade, transitionLiveTrade, writeLiveTradeResult } from '@/lib/trader/live/trade-store';
import { ensureLiveOrderIndexes, insertLiveOrder, claimLiveSend, recordLiveOrderResult } from '@/lib/trader/live/order-store';
import type { LiveTradeRecord } from '@/lib/trader/live/types';
import type { LiveTradeFigures } from '@/lib/trader/live/figures';
import type { TraderBook } from '@/lib/trader/types';
import { scorePerpBars } from '@/lib/trader/perp-score';
import { runTraderCommand, type TraderCliDeps } from './commands';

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

const NOW = 1763208000000;
const deps: TraderCliDeps = { now: () => NOW, fetchTop: async () => null, scoreBars: scorePerpBars };

function baseTrade(tradeId: string, book: TraderBook, symbol: string, createdAt: number): LiveTradeRecord {
  return {
    venue: 'demo',
    tradeId,
    book,
    ruleId: `r-${book}`,
    engineVersion: 8,
    symbol,
    side: 'short',
    paper: { entryPrice: 100, entryT: createdAt, qty: 1, stopPrice: 105, signalBarT: createdAt - 10, reason: 'test' },
    active: true,
    phase: 'planned',
    endReason: null,
    plan: {
      touch: 100, stopPrice: 105, stopDistance: 5, buffer: 1, required: 10, mmr: 0.05, bracketMaxLeverage: 20, bracketNotionalCap: 50000,
      leverage: 10, availableBalance: 1000, marginInUse: 0, sizingBalance: 1000, baseMargin: 100, recoveryNotional: 0, margin: 100, capped: false,
      notional: 1000, qty: 10,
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
    createdAt,
    updatedAt: createdAt,
  };
}

/** A closed trade whose margin is the planned 100, so net % of margin equals the net. */
async function closedTrade(book: TraderBook, symbol: string, net: number | null, createdAt: number): Promise<string> {
  const tradeId = randomUUID();
  await insertLiveTrade(baseTrade(tradeId, book, symbol, createdAt));
  const t = createdAt;
  await transitionLiveTrade({ venue: 'demo', tradeId, from: ['planned'], patch: { phase: 'entering' }, now: t + 1 });
  await transitionLiveTrade({ venue: 'demo', tradeId, from: ['entering'], patch: { phase: 'open' }, now: t + 2 });
  await transitionLiveTrade({ venue: 'demo', tradeId, from: ['open'], patch: { phase: 'closing' }, now: t + 3 });
  const closeSeq = await nextLiveCloseSeq({ venue: 'demo', now: t + 4 });
  await transitionLiveTrade({ venue: 'demo', tradeId, from: ['closing'], patch: { phase: 'closed', closeSeq, flatAt: t + 4, closeCause: 'paper_exit' }, now: t + 4 });
  if (net !== null) {
    await writeLiveTradeResult({
      venue: 'demo', tradeId, now: t + 5,
      result: { pnl: net, commission: 0, funding: 0, net, fills: 2, unmatchedFills: 0, fundingMissing: false, readAt: t + 5 },
    });
  }
  return tradeId;
}

type PairsAnswer = Record<string, unknown> & {
  follower?: { venue: string; book: string; trades: number; withResult: number; wins: number; losses: number; net: number | null; meanNetPctOfMargin: number | null; window: { finishedRead: number; cap: number; note: string } } | null;
  followerReason?: string | null;
};

describe('live --trade and pairs --venue', () => {
  it('live with a trade id returns that trade and its figures per venue, with the exit price from its orders', async () => {
    const tradeId = await closedTrade('t80x', 'ETHUSDT', -7.5, 1000);
    await insertLiveOrder({
      venue: 'demo', clientId: 'lx1-fig-exit', tradeId, kind: 'exit', symbol: 'ETHUSDT', side: 'buy', qty: 10, reduceOnly: true, triggerPrice: null,
      status: 'pending', reason: null, venueCode: null, venueOrderId: null, triggeredOrderId: null, venueStatus: null, executedQty: null, avgPrice: null,
      venueBid: null, venueAsk: null, venueT: null, attempts: 0, claimedBy: null, claimedAt: null, sentAt: null, createdAt: 1010, updatedAt: 1010,
    });
    await claimLiveSend({ venue: 'demo', clientId: 'lx1-fig-exit', owner: 'owner-fig-1', now: 1020, claimStaleMs: 5000 });
    await recordLiveOrderResult({
      venue: 'demo', clientId: 'lx1-fig-exit', owner: 'owner-fig-1', now: 1030,
      patch: { status: 'filled', venueStatus: 'FILLED', venueOrderId: 9, executedQty: 10, avgPrice: 104.5 },
    });

    const out = (await runTraderCommand({ command: { name: 'live', tradeId }, caller: 'web' }, deps, 'web')) as {
      tradeId: string;
      venues: { venue: string; trade: LiveTradeRecord | null; figures: LiveTradeFigures | null }[];
    };
    expect(out.tradeId).toBe(tradeId);
    expect(out.venues.map((v) => v.venue)).toEqual(['demo', 'live']);
    expect(out.venues[0].trade?.tradeId).toBe(tradeId);
    expect(out.venues[0].figures).toMatchObject({ leverage: 10, margin: 100, marginBasis: 'sized', netUsdt: -7.5, netPctOfMargin: -7.5, exitPrice: 104.5 });
    expect(out.venues[1]).toEqual({ venue: 'live', trade: null, figures: null });
  });

  it('live with a trade id nobody followed, or a malformed one, finds nothing and does not throw', async () => {
    for (const id of [randomUUID(), 'pos-not-a-uuid']) {
      const out = (await runTraderCommand({ command: { name: 'live', tradeId: id }, caller: 'web' }, deps, 'web')) as {
        venues: { trade: unknown; figures: unknown }[];
      };
      expect(out.venues.every((v) => v.trade === null && v.figures === null)).toBe(true);
    }
  });

  it('pairs with a venue adds the follower block of the dynamic book, and without one the report is unchanged', async () => {
    await closedTrade('t80x', 'ETHUSDT', -10, 1000);
    await closedTrade('t80x', 'SOLUSDT', 4, 2000);
    await closedTrade('t80x', 'ADAUSDT', null, 3000);
    await closedTrade('stfd', 'XRPUSDT', 9, 4000);

    const plain = (await runTraderCommand({ command: { name: 'pairs', signal: 't80x' }, caller: 'cli' }, deps, 'cli')) as PairsAnswer;
    expect('follower' in plain).toBe(false);
    expect('followerReason' in plain).toBe(false);

    const withVenue = (await runTraderCommand({ command: { name: 'pairs', signal: 't80x', venue: 'demo' }, caller: 'cli' }, deps, 'cli')) as PairsAnswer;
    const { follower, followerReason, ...rest } = withVenue;
    expect(rest).toEqual(plain);
    expect(followerReason).toBeNull();
    expect(follower).toMatchObject({ venue: 'demo', book: 't80x', trades: 3, withResult: 2, wins: 1, losses: 1, net: -6, meanNetPctOfMargin: -3 });
    expect(follower?.window).toMatchObject({ finishedRead: 4, cap: 200 });
    expect(typeof follower?.window.note).toBe('string');

    const stf = (await runTraderCommand({ command: { name: 'pairs', signal: 'stf', venue: 'demo' }, caller: 'cli' }, deps, 'cli')) as PairsAnswer;
    expect(stf.follower).toMatchObject({ book: 'stfd', trades: 1, wins: 1, net: 9 });

    const span = (await runTraderCommand({ command: { name: 'pairs', signal: 't80x', venue: 'demo', fromMs: 1500 }, caller: 'cli' }, deps, 'cli')) as PairsAnswer;
    expect(span.follower).toMatchObject({ trades: 2, net: 4 });
  });

  it('pairs with a venue for a book the follower does not follow says so, and an unused book has no net', async () => {
    const t80 = (await runTraderCommand({ command: { name: 'pairs', signal: 't80', venue: 'demo' }, caller: 'cli' }, deps, 'cli')) as PairsAnswer;
    expect(t80.follower).toBeNull();
    expect(t80.followerReason).toBe('no follower trades of t80d on demo');

    const empty = (await runTraderCommand({ command: { name: 'pairs', signal: 'mt90', venue: 'live' }, caller: 'cli' }, deps, 'cli')) as PairsAnswer;
    expect(empty.follower).toBeNull();
    expect(empty.followerReason).toBe('no follower trades of mt90d on live');
  });

  it('pairs with a venue shows the follower rows of a book the follower no longer follows (t80d, before engine version 8), and null with a reason when there are none', async () => {
    await closedTrade('t80d', 'ETHUSDT', 3, 1000);
    const shown = (await runTraderCommand({ command: { name: 'pairs', signal: 't80', venue: 'demo' }, caller: 'cli' }, deps, 'cli')) as PairsAnswer;
    expect(shown.followerReason).toBeNull();
    expect(shown.follower).toMatchObject({ venue: 'demo', book: 't80d', trades: 1, withResult: 1, net: 3 });
    const none = (await runTraderCommand({ command: { name: 'pairs', signal: 't80', venue: 'live' }, caller: 'cli' }, deps, 'cli')) as PairsAnswer;
    expect(none.follower).toBeNull();
    expect(none.followerReason).toBe('no follower trades of t80d on live');
  });
});
