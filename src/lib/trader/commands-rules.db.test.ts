// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { TraderOrder } from '@/lib/models/trader-order';
import { TraderPosition } from '@/lib/models/trader-position';
import { TraderReading } from '@/lib/models/trader-reading';
import { TraderScore } from '@/lib/models/trader-score';
import type { PerpScoreOutcome } from '@/lib/trader/perp-score';
import * as readingsStore from '@/lib/trader/readings-store';
import { ensureReadingIndexes } from '@/lib/trader/readings-store';
import { P1A_RULE } from '@/lib/trader/rules-tail';
import { appendAudit, ensureTraderIndexes, insertOrder, insertScore } from '@/lib/trader/store';
import type { TraderBook, TraderReadingRecord } from '@/lib/trader/types';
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
  await ensureReadingIndexes();
});

describe('runTraderCommand with two rules', () => {
  const BAR = 14_400_000;
  const fixedNow = 1763208000000; // on the 4h grid
  const barT = fixedNow - BAR; // the last closed bar
  const barClose = barT + BAR;
  let fakeOutcomes: PerpScoreOutcome[] = [];

  const deps: TraderCliDeps = {
    now: () => fixedNow,
    fetchTop: async () => null,
    scoreBars: async () => fakeOutcomes,
  };

  beforeEach(() => {
    fakeOutcomes = [];
  });

  const order = (
    orderId: string,
    book: TraderBook,
    engineVersion: number,
    signalBarT: number | null,
    symbol = 'BTCUSDT',
    createdAt = barClose + 76_000
  ) => ({
    orderId,
    book,
    engineVersion,
    ruleId: book === 'p1a' ? 'p1a-trend-tail-perp-4h' : book === 'control' ? 'control-v8-perp-4h' : 'manual',
    symbol,
    side: 'buy' as const,
    type: 'market' as const,
    role: 'entry' as const,
    limitPrice: null,
    qty: 1,
    status: 'filled' as const,
    positionId: null,
    signalBarT,
    replacesOrderId: null,
    reason: 'entry',
    createdAt,
    expiresAt: null,
    closedAt: createdAt,
    closeReason: 'filled',
  });

  const scoreRow = (engineVersion: number, score: number, symbol = 'BTCUSDT') => ({
    symbol,
    interval: '4h',
    barT,
    engineVersion,
    source: 'perp' as const,
    score,
    tier: 'neutral',
    components: [{ category: 'trend', score: 41.25, weight: 1 }],
    inputs: { candles: 500, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
    spotScore: null,
    createdAt: barClose + 75_000,
  });

  const explain = async (orderId: string) =>
    (await runTraderCommand({ command: { name: 'explain', orderId }, caller: 'c' }, deps, 'cli')) as {
      order: { orderId: string };
      score: { score: number; engineVersion: number } | null;
      tail?: unknown;
    };

  it('explain reads the score row of the engine version that placed the order, not of the version of the code', async () => {
    await insertScore(scoreRow(1, 35));
    await insertScore(scoreRow(2, -12));
    await insertOrder(order('ord-v1', 'control', 1, barT));
    await insertOrder(order('ord-v2', 'control', 2, barT));
    await insertOrder(order('ord-v3', 'control', 3, barT));
    await insertOrder(order('ord-manual', 'manual', 2, null));

    const v1 = await explain('ord-v1');
    expect(v1.score).toMatchObject({ score: 35, engineVersion: 1 });
    const v2 = await explain('ord-v2');
    expect(v2.score).toMatchObject({ score: -12, engineVersion: 2 });
    expect((await explain('ord-v3')).score).toBeNull();
    expect((await explain('ord-manual')).score).toBeNull();
    // An order of the control carries no tail detail at all.
    expect('tail' in v1).toBe(false);
    expect('tail' in v2).toBe(false);
  });

  it('explain of a trend-rule order adds the cutoffs its decision rested on, from the evaluate row of its book and bar', async () => {
    const coin = (symbol: string, reading: number, upper: number) => ({
      symbol,
      reading,
      upper,
      lower: -upper,
      readingsUsed: 1080,
      fromBarT: barT - 1080 * BAR,
      toBarT: barT - BAR,
    });
    const evaluate = (t: number, book: TraderBook, detail: Record<string, unknown>) =>
      appendAudit({ t, kind: 'evaluate', caller: 'engine', engineVersion: 2, book, symbol: null, detail });

    await insertScore(scoreRow(2, 3));
    // The control's row of the same bar, and a row of the tail book for the bar after: neither is the one.
    await evaluate(barClose + 75_000, 'control', { barT, ruleId: 'control-v8-perp-4h', intents: 0, skips: [], scores: [] });
    // An older row of the same book and bar (a first pass that was repeated): the newest one counts.
    await evaluate(barClose + 74_000, 'p1a', {
      barT,
      ruleId: 'p1a-trend-tail-perp-4h',
      tail: { scorerVersion: 8, coins: [coin('BTCUSDT', 30, 29)] },
    });
    await evaluate(barClose + 75_000, 'p1a', {
      barT,
      ruleId: 'p1a-trend-tail-perp-4h',
      tail: { scorerVersion: 8, coins: [coin('ETHUSDT', -60, 55), coin('BTCUSDT', 41.25, 37.85)] },
    });
    // The bar evaluated again after a restart, later than the order, with a window that could not be
    // read: the order was not decided on it.
    await evaluate(barClose + 300_000, 'p1a', {
      barT,
      ruleId: 'p1a-trend-tail-perp-4h',
      tail: {
        scorerVersion: 8,
        coins: [{ symbol: 'BTCUSDT', reading: null, upper: null, lower: null, readingsUsed: 0, fromBarT: 0, toBarT: 0 }],
      },
    });
    await evaluate(barClose + BAR + 76_000, 'p1a', {
      barT: barT + BAR,
      ruleId: 'p1a-trend-tail-perp-4h',
      tail: { scorerVersion: 8, coins: [coin('BTCUSDT', 99, 98)] },
    });
    // Rows written after the right one and no later than the order (the list is newest first): the
    // late result of the bar before, and a row of another book that carries a tail detail. Neither is the one.
    await evaluate(barClose + 75_500, 'p1a', {
      barT: barT - BAR,
      ruleId: 'p1a-trend-tail-perp-4h',
      tail: { scorerVersion: 8, coins: [coin('BTCUSDT', 97, 96)] },
    });
    await evaluate(barClose + 76_000, 'manual', {
      barT,
      ruleId: 'p1a-trend-tail-perp-4h',
      tail: { scorerVersion: 8, coins: [coin('BTCUSDT', 95, 94)] },
    });
    await insertOrder(order('ord-tail', 'p1a', 2, barT));
    await insertOrder(order('ord-tail-sol', 'p1a', 2, barT, 'SOLUSDT'));
    await insertOrder(order('ord-tail-old', 'p1a', 2, barT - BAR));

    const exp = await explain('ord-tail');
    expect(exp.score).toMatchObject({ score: 3, engineVersion: 2 });
    expect(exp.tail).toEqual({ ...coin('BTCUSDT', 41.25, 37.85), scorerVersion: 8 });
    // A coin the row does not list, and a bar with no row: the field is there and null.
    expect((await explain('ord-tail-sol')).tail).toBeNull();
    expect((await explain('ord-tail-old')).tail).toBeNull();
  });

  it('explain finds an evaluate row written at the last allowed moment of the entry window, and none after it', async () => {
    const row = (t: number, upper: number) =>
      appendAudit({
        t,
        kind: 'evaluate',
        caller: 'engine',
        engineVersion: 2,
        book: 'p1a',
        symbol: null,
        detail: {
          barT,
          tail: { coins: [{ symbol: 'BTCUSDT', reading: 1, upper, lower: -1, readingsUsed: 600, fromBarT: 0, toBarT: 1 }] },
        },
      });
    await insertOrder(order('ord-edge', 'p1a', 2, barT, 'BTCUSDT', barClose + P1A_RULE.maxEntryDelayMs));
    // An order stamped after the entry window (the engine places none): the window still ends where it ends.
    await insertOrder(order('ord-after', 'p1a', 2, barT, 'BTCUSDT', barClose + P1A_RULE.maxEntryDelayMs + 5_000));

    await row(barClose + P1A_RULE.maxEntryDelayMs + 1, 9);
    await row(barClose - 1, 8);
    expect((await explain('ord-edge')).tail).toBeNull();
    expect((await explain('ord-after')).tail).toBeNull();

    await row(barClose + P1A_RULE.maxEntryDelayMs, 7);
    // A row without a scorer version (never written by the engine) reads as null there.
    expect((await explain('ord-edge')).tail).toMatchObject({ upper: 7, scorerVersion: null });
    expect((await explain('ord-after')).tail).toMatchObject({ upper: 7 });
    // A row written one tick after the order is not the order's row.
    await insertOrder(order('ord-before', 'p1a', 2, barT, 'BTCUSDT', barClose + P1A_RULE.maxEntryDelayMs - 1));
    expect((await explain('ord-before')).tail).toBeNull();

    // The window opens at the bar close itself.
    await insertOrder(order('ord-open', 'p1a', 2, barT + BAR, 'BTCUSDT', barClose + BAR));
    await appendAudit({
      t: barClose + BAR,
      kind: 'evaluate',
      caller: 'engine',
      engineVersion: 2,
      book: 'p1a',
      symbol: null,
      detail: {
        barT: barT + BAR,
        tail: { coins: [{ symbol: 'BTCUSDT', reading: 1, upper: 6, lower: -1, readingsUsed: 600, fromBarT: 0, toBarT: 1 }] },
      },
    });
    expect((await explain('ord-open')).tail).toMatchObject({ upper: 6 });
  });

  it('status says what the running engine reported at its last start, the readings history included', async () => {
    const status = async () =>
      (await runTraderCommand({ command: { name: 'status' }, caller: 'c' }, deps, 'cli')) as {
        engineVersionOfCode: number;
        lastStart: { t: number; engineVersion: number; appendReadings: boolean | null } | null;
      };
    expect((await status()).lastStart).toBeNull();

    const start = (t: number, engineVersion: number, detail: Record<string, unknown>) =>
      appendAudit({ t, kind: 'engine_start', caller: 'engine', engineVersion, book: null, symbol: null, detail });
    // A start row of an engine that did not say (version 1).
    await start(1_000, 1, { instanceId: 'a' });
    expect((await status()).lastStart).toEqual({ t: 1_000, engineVersion: 1, appendReadings: null });
    await start(2_000, 2, { instanceId: 'b', appendReadings: false });
    expect((await status()).lastStart).toEqual({ t: 2_000, engineVersion: 2, appendReadings: false });
    await start(3_000, 2, { instanceId: 'c', appendReadings: true });
    expect((await status()).lastStart).toEqual({ t: 3_000, engineVersion: 2, appendReadings: true });
  });

  const reading = (symbol: string, t: number, value: number, over: Partial<TraderReadingRecord> = {}): TraderReadingRecord => ({
    symbol,
    interval: '4h',
    kind: 'trend',
    scorerVersion: SCORER_CONFIG_VERSION,
    barT: t,
    value,
    source: 'seed',
    candles: 500,
    createdAt: barT,
    ...over,
  });
  /** `count` readings of the bars before the signal bar, values cycling through -10 to 10. */
  const seed = async (symbol: string, count: number, over: Partial<TraderReadingRecord> = {}) => {
    await TraderReading.insertMany(
      Array.from({ length: count }, (_, i) => reading(symbol, barT - (i + 1) * BAR, (i % 21) - 10, over))
    );
  };
  const outcome = (score: number, trend: number | null, candles = 500): PerpScoreOutcome => ({
    status: 'scored',
    symbol: 'BTCUSDT',
    interval: '4h',
    barT,
    score,
    tier: 'neutral',
    confidence: 0.5,
    components: trend === null ? [] : [{ category: 'trend', score: trend, weight: 1 }],
    inputs: { candles, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
  });
  const evaluate = async () =>
    (await runTraderCommand({ command: { name: 'evaluate', symbol: 'BTCUSDT' }, caller: 'c' }, deps, 'cli')) as {
      barT: number;
      decision: { intents: Array<{ side: string; ruleId: string }>; skips: Array<{ reason: string }> };
      tail: {
        book: string;
        ruleId: string;
        reading: number | null;
        scorerVersion: number;
        windowError: string | null;
        decision: {
          intents: Array<{ side: string; ruleId: string; reason: string; timeStopAt: number; signalBarT: number }>;
          skips: Array<{ symbol: string; reason: string; score: number | null }>;
          detail: Array<{ readingsUsed: number; upper: number | null; lower: number | null; fromBarT: number; toBarT: number }>;
        };
      };
      note: string;
    };

  it('evaluate gives the dry decision of every rule: the control on the composite, the trend rules on the trend against the stored window', async () => {
    await seed('BTCUSDT', 540);
    // Rows that are not this coin's window: another coin, another scorer version, another interval.
    await seed('ETHUSDT', 30);
    await seed('BTCUSDT', 30, { scorerVersion: SCORER_CONFIG_VERSION + 1, value: 1000 });
    await seed('BTCUSDT', 30, { interval: '1h', value: 1000 });

    fakeOutcomes = [outcome(-40, 41.25)];
    const long = await evaluate();
    expect(long.barT).toBe(barT);
    expect(long.note).toBe('dry run on perpetual bars, nothing stored');
    expect(long.decision.intents.map((i) => [i.side, i.ruleId])).toEqual([['short', 'control-v8-perp-4h']]);
    expect(long.tail).toMatchObject({
      book: 'p1a',
      ruleId: 'p1a-trend-tail-perp-4h',
      reading: 41.25,
      scorerVersion: SCORER_CONFIG_VERSION,
      windowError: null,
    });
    expect(long.tail.decision.skips).toEqual([]);
    expect(long.tail.decision.intents).toHaveLength(1);
    expect(long.tail.decision.intents[0]).toMatchObject({
      side: 'long',
      ruleId: 'p1a-trend-tail-perp-4h',
      signalBarT: barT,
      timeStopAt: barClose + 4 * BAR,
    });
    expect(long.tail.decision.intents[0].reason).toMatch(/^v8 trend on perp 4h bars 41\.25 above its 180-day 90th percentile 8\.\d\d$/);
    expect(long.tail.decision.detail).toEqual([
      {
        symbol: 'BTCUSDT',
        reading: 41.25,
        upper: expect.any(Number),
        lower: expect.any(Number),
        readingsUsed: 540,
        fromBarT: barT - 1080 * BAR,
        toBarT: barT - BAR,
      },
    ]);
    expect(long.tail.decision.detail[0].upper).toBeGreaterThan(7.9);
    expect(long.tail.decision.detail[0].upper).toBeLessThan(9);
    expect(long.tail.decision.detail[0].lower).toBeLessThan(-7.9);

    // Every trend rule on the same reading and window: P1-A, and the T80 twins at their 80th percentile
    // (which a reading of 41.25 also passes). The twins decide alike: only their book and rule differ.
    const tails = (long as unknown as { tails: Array<{ book: string; ruleId: string; managed: boolean; decision: { intents: Array<{ side: string; ruleId: string }> } }> }).tails;
    expect(tails.map((t) => [t.book, t.managed, t.decision.intents.map((i) => [i.side, i.ruleId])])).toEqual([
      ['p1a', false, [['long', 'p1a-trend-tail-perp-4h']]],
      ['t80', false, [['long', 't80-trend-tail-perp-4h']]],
      ['t80d', true, [['long', 't80d-trend-tail-managed-perp-4h']]],
    ]);

    fakeOutcomes = [outcome(40, -41.25)];
    const short = await evaluate();
    expect(short.decision.intents.map((i) => i.side)).toEqual(['long']);
    expect(short.tail.decision.intents.map((i) => i.side)).toEqual(['short']);

    fakeOutcomes = [outcome(0, 3)];
    const inside = await evaluate();
    expect(inside.tail.decision.intents).toEqual([]);
    expect(inside.tail.decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'inside_cutoffs', score: 3 }]);

    // Nothing was stored by any of it.
    expect(await TraderReading.countDocuments()).toBe(630);
    expect(await TraderScore.countDocuments()).toBe(0);
    expect(await TraderOrder.countDocuments()).toBe(0);
    expect(await TraderPosition.countDocuments()).toBe(0);
  });

  it('evaluate of the trend rule: a short window is short_history, and an outcome with no usable trend has no reading', async () => {
    await seed('BTCUSDT', 539);
    fakeOutcomes = [outcome(0, 41.25)];
    const short = await evaluate();
    expect(short.tail.reading).toBe(41.25);
    expect(short.tail.decision.intents).toEqual([]);
    expect(short.tail.decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'short_history', score: 41.25 }]);
    expect(short.tail.decision.detail[0]).toMatchObject({ readingsUsed: 539, upper: null, lower: null });

    await TraderReading.create(reading('BTCUSDT', barT - 540 * BAR, 0));
    const enough = await evaluate();
    expect(enough.tail.decision.intents.map((i) => i.side)).toEqual(['long']);

    const noReading = async (o: PerpScoreOutcome[]) => {
      fakeOutcomes = o;
      const res = await evaluate();
      expect(res.tail.decision.intents).toEqual([]);
      return [res.tail.reading, res.tail.decision.skips.map((s) => s.reason), res.tail.windowError];
    };
    // No trend component, a composite that is not a number, a row that scored no candle, a coin not scored.
    expect(await noReading([outcome(0, null)])).toEqual([null, ['no_score'], null]);
    expect(await noReading([outcome(Number.NaN, 41.25)])).toEqual([null, ['no_score'], null]);
    expect(await noReading([outcome(0, 41.25, 0)])).toEqual([null, ['no_score'], null]);
    expect(
      await noReading([{ status: 'skipped', symbol: 'BTCUSDT', interval: '4h', barT, reason: 'fetch_error', detail: 'x' }])
    ).toEqual([null, ['no_score'], null]);
    expect(await noReading([])).toEqual([null, ['no_score'], null]);
  });

  it('evaluate with a window that cannot be read: the trend rule has no reading and says why, the control decides as before', async () => {
    await seed('BTCUSDT', 540);
    fakeOutcomes = [outcome(-40, 41.25)];
    const spy = vi.spyOn(readingsStore, 'listReadingWindow').mockRejectedValueOnce(new Error('window read failed'));
    try {
      const res = await evaluate();
      expect(spy).toHaveBeenCalledTimes(1);
      expect(res.tail.reading).toBeNull();
      expect(res.tail.windowError).toBe('window read failed');
      expect(res.tail.decision.intents).toEqual([]);
      expect(res.tail.decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'no_score', score: null }]);
      expect(res.decision.intents.map((i) => i.side)).toEqual(['short']);
    } finally {
      spy.mockRestore();
    }
    // The next call reads the window again.
    const again = await evaluate();
    expect(again.tail.windowError).toBeNull();
    expect(again.tail.decision.intents.map((i) => i.side)).toEqual(['long']);
  });

  it('pairs reads both twins of a signal, joins their entries by signal bar and coin, and shows counts only below 100 closed pairs', async () => {
    const at = barClose + 76_000;
    const row = (orderId: string, book: TraderBook, symbol: string, over: Record<string, unknown> = {}) => ({
      ...order(orderId, book, 3, barT, symbol, at),
      ruleId: book,
      positionId: `pos-${orderId}`,
      ...over,
    });
    await insertOrder(row('s-btc', 't80', 'BTCUSDT'));
    await insertOrder(row('d-btc', 't80d', 'BTCUSDT', { type: 'limit', limitPrice: 100 }));
    await insertOrder(row('s-eth', 't80', 'ETHUSDT'));
    // Another book and a row before the span are not read.
    await insertOrder(row('p-btc', 'p1a', 'BTCUSDT'));
    await insertOrder(row('s-old', 't80', 'SOLUSDT', { createdAt: barClose - 30 * 86_400_000 }));
    await appendAudit({ t: at, kind: 'evaluate', caller: 'engine', engineVersion: 3, book: 't80d', symbol: null, detail: { barT, skips: [{ symbol: 'ETHUSDT', reason: 'no_stop_unit', score: 8 }] } });

    const report = (await runTraderCommand(
      { command: { name: 'pairs', signal: 't80', fromMs: barClose - 86_400_000, toMs: barClose + 3_600_000 }, caller: 'c' },
      deps,
      'cli'
    )) as Record<string, unknown>;
    // Without a span the report ends now: the rows written after now are not read.
    const untilNow = (await runTraderCommand({ command: { name: 'pairs', signal: 't80' }, caller: 'c' }, deps, 'cli')) as Record<string, unknown>;
    expect(untilNow).toMatchObject({ fromMs: 0, toMs: fixedNow, entries: { static: 1, dynamic: 0 } });
    expect(report).toMatchObject({
      signal: 't80',
      fromMs: barClose - 86_400_000,
      toMs: barClose + 3_600_000,
      staticBook: 't80',
      dynamicBook: 't80d',
      entries: { static: 2, dynamic: 1 },
      dynamicEntryKinds: { maker: 1, fallback: 0, market: 0 },
      pairs: 1,
      closedPairs: 0,
      unpaired: { onlyStatic: { no_stop_unit: 1 }, onlyDynamic: {} },
      means: null,
      meansWithheld: 'fewer than 100 closed pairs',
    });
  });
});
