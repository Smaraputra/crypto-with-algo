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
    type DryTail = {
      book: string;
      ruleId: string;
      managed: boolean;
      reading: string;
      value: number | null;
      windowError: string | null;
      decision: { intents: Array<{ side: string; ruleId: string; reason: string }>; skips: Array<{ symbol: string; reason: string; score: number | null }> };
    };
    const tails = (long as unknown as { tails: DryTail[] }).tails;
    expect(tails.map((t) => [t.book, t.managed, t.reading, t.value, t.decision.intents.map((i) => [i.side, i.ruleId])])).toEqual([
      ['p1a', false, 'trend', 41.25, [['long', 'p1a-trend-tail-perp-4h']]],
      ['t80', false, 'trend', 41.25, [['long', 't80-trend-tail-perp-4h']]],
      ['t80d', true, 'trend', 41.25, [['long', 't80d-trend-tail-managed-perp-4h']]],
      // The PC90 twins rank the price composite: this outcome holds only a trend score, so it has none.
      ['pc90', false, 'price4', null, []],
      ['pc90d', true, 'price4', null, []],
      // The MT90 twins rank the trend and enter only when the momentum agrees: this outcome holds no
      // momentum score, so the gate has nothing to judge.
      ['mt90', false, 'trend', 41.25, []],
      ['mt90d', true, 'trend', 41.25, []],
    ]);
    expect(tails[3].decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'no_score', score: null }]);
    expect(tails[5].decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_missing', score: 41.25 }]);
    expect(tails.every((t) => t.windowError === null)).toBe(true);
    // Only a gated rule reports its gate.
    const gates = (long as unknown as { tails: Array<{ book: string; gate?: unknown }> }).tails.map((t) => [t.book, t.gate ?? null]);
    expect(gates).toEqual([
      ['p1a', null],
      ['t80', null],
      ['t80d', null],
      ['pc90', null],
      ['pc90d', null],
      ['mt90', { reading: 'momentum', value: null, windowError: null }],
      ['mt90d', { reading: 'momentum', value: null, windowError: null }],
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

  it('evaluate runs each tail rule on its own reading and its own window: the PC90 twins rank the price composite against the stored price4 readings, the trend rules the trend against the stored trend readings', async () => {
    // Two windows of 540 bars that tell the kinds apart: trend readings -10 to 10, price4 readings 100 to 120.
    await seed('BTCUSDT', 540);
    await TraderReading.insertMany(
      Array.from({ length: 540 }, (_, i) => reading('BTCUSDT', barT - (i + 1) * BAR, 100 + (i % 21), { kind: 'price4' }))
    );
    const full = (trend: number, momentum: number, volume: number, volatility: number): PerpScoreOutcome => ({
      status: 'scored',
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      score: 0,
      tier: 'neutral',
      confidence: 0.5,
      components: [
        { category: 'trend', score: trend, weight: 0.27 },
        { category: 'momentum', score: momentum, weight: 0.18 },
        { category: 'volume', score: volume, weight: 0.09 },
        { category: 'volatility', score: volatility, weight: 0.09 },
      ],
      inputs: { candles: 500, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
    });
    type DryTail = {
      book: string;
      reading: string;
      value: number | null;
      decision: {
        intents: Array<{ side: string; ruleId: string; reason: string; score: number }>;
        skips: Array<{ symbol: string; reason: string; score: number | null }>;
        detail: Array<{ reading: number | null; upper: number | null; lower: number | null; readingsUsed: number }>;
      };
    };
    const tailsOf = async () => ((await evaluate()) as unknown as { tails: DryTail[] }).tails;
    const by = (tails: DryTail[], book: string) => tails.find((t) => t.book === book)!;

    // price4 = (3 * 3 + 2 * 400 + 200 + 200) / 7 = 1209 / 7 = 172.71: above the price4 window (at most 120).
    // The trend itself, 3, is inside the trend window's cutoffs.
    fakeOutcomes = [full(3, 400, 200, 200)];
    const composite = (3 / 7) * 3 + (2 / 7) * 400 + (1 / 7) * 200 + (1 / 7) * 200;
    expect(composite).toBeCloseTo(1209 / 7, 9);
    let tails = await tailsOf();
    expect(by(tails, 'p1a').value).toBe(3);
    expect(by(tails, 'p1a').decision.intents).toEqual([]);
    expect(by(tails, 'p1a').decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'inside_cutoffs', score: 3 }]);
    expect(by(tails, 't80').decision.intents).toEqual([]);
    for (const book of ['pc90', 'pc90d']) {
      const t = by(tails, book);
      expect(t.reading).toBe('price4');
      expect(t.value).toBe(composite);
      expect(t.decision.detail[0]).toMatchObject({ reading: composite, readingsUsed: 540 });
      // The cutoffs are those of the price4 window (100 to 120), not of the trend window (-10 to 10).
      expect(t.decision.detail[0].upper).toBeGreaterThan(117);
      expect(t.decision.detail[0].lower).toBeGreaterThan(99);
      expect(t.decision.intents.map((i) => [i.side, i.score])).toEqual([['long', composite]]);
      expect(t.decision.intents[0].reason).toMatch(/^v8 price composite on perp 4h bars 172\.71 above its 180-day 90th percentile 11\d\.\d\d$/);
    }
    expect(by(tails, 'pc90').decision.intents[0].ruleId).toBe('pc90-price4-tail-perp-4h');
    expect(by(tails, 'pc90d').decision.intents[0].ruleId).toBe('pc90d-price4-tail-managed-perp-4h');

    // The other way round: a trend of 41.25 passes the trend cutoffs, a composite of 110 is inside the price4 window.
    // (3 * 41.25 + 2 * 250 + 100 + 46.25) / 7 = 770 / 7 = 110
    fakeOutcomes = [full(41.25, 250, 100, 46.25)];
    tails = await tailsOf();
    expect(by(tails, 'p1a').decision.intents.map((i) => i.side)).toEqual(['long']);
    expect(by(tails, 't80d').decision.intents.map((i) => i.side)).toEqual(['long']);
    expect(by(tails, 'pc90').value).toBeCloseTo(110, 9);
    expect(by(tails, 'pc90').decision.intents).toEqual([]);
    expect(by(tails, 'pc90').decision.skips.map((k) => k.reason)).toEqual(['inside_cutoffs']);

    // Without a stored price4 window the composite has a short history, while the trend rules still decide.
    await TraderReading.deleteMany({ kind: 'price4' });
    fakeOutcomes = [full(41.25, 400, 200, 200)];
    tails = await tailsOf();
    expect(by(tails, 'pc90').decision.skips.map((k) => k.reason)).toEqual(['short_history']);
    expect(by(tails, 'p1a').decision.intents.map((i) => i.side)).toEqual(['long']);
  });

  it('evaluate of the gated MT90 twins: the trend tail enters only when the momentum is on its side of the median of the stored momentum readings, and the gate is reported with its reading, median and window', async () => {
    // Trend readings -10 to 10 cycling (90th percentile about 8), momentum readings 0 to 20 cycling (median 10).
    await seed('BTCUSDT', 540);
    await TraderReading.insertMany(
      Array.from({ length: 540 }, (_, i) => reading('BTCUSDT', barT - (i + 1) * BAR, i % 21, { kind: 'momentum' }))
    );
    const withMomentum = (trend: number, momentum: number): PerpScoreOutcome => ({
      status: 'scored',
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      score: 0,
      tier: 'neutral',
      confidence: 0.5,
      components: [
        { category: 'trend', score: trend, weight: 0.27 },
        { category: 'momentum', score: momentum, weight: 0.18 },
      ],
      inputs: { candles: 500, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
    });
    type DryTail = {
      book: string;
      gate?: { reading: string; value: number | null; windowError: string | null };
      decision: {
        intents: Array<{ side: string; ruleId: string; reason: string }>;
        skips: Array<{ symbol: string; reason: string; score: number | null }>;
        detail: Array<{ gate?: { reading: number | null; median: number | null; readingsUsed: number } }>;
      };
    };
    const tailsOf = async () => ((await evaluate()) as unknown as { tails: DryTail[] }).tails;
    const by = (tails: DryTail[], book: string) => tails.find((t) => t.book === book)!;

    // A trend in its long tail with momentum 15 above its median 10: both twins enter long.
    fakeOutcomes = [withMomentum(41.25, 15)];
    let tails = await tailsOf();
    for (const book of ['mt90', 'mt90d']) {
      const t = by(tails, book);
      expect(t.gate).toEqual({ reading: 'momentum', value: 15, windowError: null });
      expect(t.decision.detail[0].gate).toEqual({ reading: 15, median: 10, readingsUsed: 540 });
      expect(t.decision.intents.map((i) => i.side)).toEqual(['long']);
      expect(t.decision.intents[0].reason).toMatch(
        /^v8 trend on perp 4h bars 41\.25 above its 180-day 90th percentile \d+\.\d\d, v8 momentum 15\.00 above its 180-day median 10\.00$/
      );
    }
    expect(by(tails, 'mt90').decision.intents[0].ruleId).toBe('mt90-trend-momentum-gate-perp-4h');
    expect(by(tails, 'mt90d').decision.intents[0].ruleId).toBe('mt90d-trend-momentum-gate-managed-perp-4h');
    // P1-A on the same bar enters without a gate.
    expect(by(tails, 'p1a').decision.intents.map((i) => i.side)).toEqual(['long']);

    // The same trend with momentum 5 below the median: gate_closed, while P1-A still enters.
    fakeOutcomes = [withMomentum(41.25, 5)];
    tails = await tailsOf();
    expect(by(tails, 'mt90').decision.intents).toEqual([]);
    expect(by(tails, 'mt90').decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_closed', score: 41.25 }]);
    expect(by(tails, 'p1a').decision.intents.map((i) => i.side)).toEqual(['long']);

    // A momentum equal to the median is closed too.
    fakeOutcomes = [withMomentum(41.25, 10)];
    tails = await tailsOf();
    expect(by(tails, 'mt90d').decision.skips.map((k) => k.reason)).toEqual(['gate_closed']);

    // A short: the trend in its low tail and momentum below the median.
    fakeOutcomes = [withMomentum(-41.25, 3)];
    tails = await tailsOf();
    expect(by(tails, 'mt90').decision.intents.map((i) => i.side)).toEqual(['short']);
    expect(by(tails, 'mt90').decision.intents[0].reason).toMatch(/, v8 momentum 3\.00 below its 180-day median 10\.00$/);

    // Without stored momentum readings there is no median: gate_missing.
    await TraderReading.deleteMany({ kind: 'momentum' });
    fakeOutcomes = [withMomentum(41.25, 15)];
    tails = await tailsOf();
    expect(by(tails, 'mt90').decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_missing', score: 41.25 }]);
    expect(by(tails, 'mt90').decision.detail[0].gate).toEqual({ reading: 15, median: null, readingsUsed: 0 });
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
      // Every trend rule shares the one failed read and says why. The PC90 twins have no composite and asked for no window.
      const tails = (res as unknown as { tails: Array<{ book: string; value: number | null; windowError: string | null }> }).tails;
      expect(tails.map((t) => [t.book, t.value, t.windowError])).toEqual([
        ['p1a', null, 'window read failed'],
        ['t80', null, 'window read failed'],
        ['t80d', null, 'window read failed'],
        ['pc90', null, null],
        ['pc90d', null, null],
        ['mt90', null, 'window read failed'],
        ['mt90d', null, 'window read failed'],
      ]);
    } finally {
      spy.mockRestore();
    }
    // The next call reads the window again.
    const again = await evaluate();
    expect(again.tail.windowError).toBeNull();
    expect(again.tail.decision.intents.map((i) => i.side)).toEqual(['long']);
  });

  it('pairs --signal pc90 reads the PC90 twins and only them, and the T80 report does not read the PC90 books', async () => {
    const at = barClose + 76_000;
    const row = (orderId: string, book: TraderBook, symbol: string, over: Record<string, unknown> = {}) => ({
      ...order(orderId, book, 4, barT, symbol, at),
      ruleId: book,
      positionId: `pos-${orderId}`,
      ...over,
    });
    await insertOrder(row('pc-s-btc', 'pc90', 'BTCUSDT'));
    await insertOrder(row('pc-d-btc', 'pc90d', 'BTCUSDT', { type: 'limit', limitPrice: 100 }));
    await insertOrder(row('pc-s-sol', 'pc90', 'SOLUSDT'));
    await insertOrder(row('t-s-btc', 't80', 'BTCUSDT'));
    await insertOrder(row('t-d-eth', 't80d', 'ETHUSDT'));
    const span = { fromMs: barClose - 86_400_000, toMs: barClose + 3_600_000 };
    const pairsOf = async (signal: 't80' | 'pc90') =>
      (await runTraderCommand({ command: { name: 'pairs', signal, ...span }, caller: 'c' }, deps, 'cli')) as Record<string, unknown>;

    expect(await pairsOf('pc90')).toMatchObject({
      signal: 'pc90',
      staticBook: 'pc90',
      dynamicBook: 'pc90d',
      entries: { static: 2, dynamic: 1 },
      dynamicEntryKinds: { maker: 1, fallback: 0, market: 0 },
      pairs: 1,
      closedPairs: 0,
      means: null,
    });
    expect(await pairsOf('t80')).toMatchObject({
      signal: 't80',
      staticBook: 't80',
      dynamicBook: 't80d',
      entries: { static: 1, dynamic: 1 },
      pairs: 0,
    });
  });

  it('pairs --signal mt90 reads the MT90 twins and only them: the static twin is mt90, the dynamic twin mt90d', async () => {
    const at = barClose + 76_000;
    const row = (orderId: string, book: TraderBook, symbol: string, over: Record<string, unknown> = {}) => ({
      ...order(orderId, book, 5, barT, symbol, at),
      ruleId: book,
      positionId: `pos-${orderId}`,
      ...over,
    });
    await insertOrder(row('mt-s-btc', 'mt90', 'BTCUSDT'));
    await insertOrder(row('mt-s-sol', 'mt90', 'SOLUSDT'));
    await insertOrder(row('mt-d-btc', 'mt90d', 'BTCUSDT', { type: 'limit', limitPrice: 100 }));
    // A PC90-DYN entry of the coin the static MT90 twin entered alone: it is not an MT90 pair.
    await insertOrder(row('pc-d-sol', 'pc90d', 'SOLUSDT', { type: 'limit', limitPrice: 100 }));
    const span = { fromMs: barClose - 86_400_000, toMs: barClose + 3_600_000 };
    const res = await runTraderCommand({ command: { name: 'pairs', signal: 'mt90', ...span }, caller: 'c' }, deps, 'cli');
    expect(res).toMatchObject({
      signal: 'mt90',
      staticBook: 'mt90',
      dynamicBook: 'mt90d',
      entries: { static: 2, dynamic: 1 },
      dynamicEntryKinds: { maker: 1, fallback: 0, market: 0 },
      pairs: 1,
      closedPairs: 0,
      means: null,
    });
    const pc = await runTraderCommand({ command: { name: 'pairs', signal: 'pc90', ...span }, caller: 'c' }, deps, 'cli');
    expect(pc).toMatchObject({ staticBook: 'pc90', dynamicBook: 'pc90d', entries: { static: 0, dynamic: 1 }, pairs: 0 });
  });

  it('evaluate of the gated twins when a window cannot be read: a failed momentum window is named by the gate and skips gate_missing, a failed trend window is the rule`s own error with no gate read, and a rule without a gate carries no gate key', async () => {
    await seed('BTCUSDT', 540);
    await TraderReading.insertMany(
      Array.from({ length: 540 }, (_, i) => reading('BTCUSDT', barT - (i + 1) * BAR, i % 21, { kind: 'momentum' }))
    );
    fakeOutcomes = [
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 0,
        tier: 'neutral',
        confidence: 0.5,
        components: [
          { category: 'trend', score: 41.25, weight: 0.27 },
          { category: 'momentum', score: 15, weight: 0.18 },
        ],
        inputs: { candles: 500, htfCandles: 5, hasFutures: true, hasSentiment: false, hasHtf: false },
      },
    ];
    type Tail = Record<string, unknown> & {
      book: string;
      value: number | null;
      windowError: string | null;
      gate?: { reading: string; value: number | null; windowError: string | null };
      decision: { skips: unknown[]; intents: unknown[] };
    };
    const real = readingsStore.listReadingWindow;
    const tailsWith = async (failKind: string) => {
      const kinds: string[] = [];
      const spy = vi.spyOn(readingsStore, 'listReadingWindow').mockImplementation(async (q) => {
        kinds.push(q.kind);
        if (q.kind === failKind) {
          throw new Error(`${failKind} window down`);
        }
        return real(q);
      });
      try {
        return { tails: ((await evaluate()) as unknown as { tails: Tail[] }).tails, kinds };
      } finally {
        spy.mockRestore();
      }
    };

    // The momentum window fails: the trend is read and stands, the gate says why it has no value.
    const momentumDown = await tailsWith('momentum');
    for (const t of momentumDown.tails.filter((x) => x.book === 'mt90' || x.book === 'mt90d')) {
      expect(t.value).toBe(41.25);
      expect(t.windowError).toBeNull();
      expect(t.gate).toEqual({ reading: 'momentum', value: null, windowError: 'momentum window down' });
      expect(t.decision.intents).toEqual([]);
      expect(t.decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_missing', score: 41.25 }]);
    }
    // One read of each kind, shared by every rule.
    expect(momentumDown.kinds.sort()).toEqual(['momentum', 'trend']);
    // A rule without a gate has no gate key at all (not a null one), and enters on the trend.
    const ungated = momentumDown.tails.filter((x) => !x.book.startsWith('mt90'));
    expect(ungated.map((t) => t.book)).toEqual(['p1a', 't80', 't80d', 'pc90', 'pc90d']);
    expect(ungated.every((t) => !('gate' in t))).toBe(true);
    expect(ungated.find((t) => t.book === 'p1a')!.decision.intents).toHaveLength(1);

    // The trend window fails: that is the rule's own window error, the gate window is not read and the gate reports no error.
    const trendDown = await tailsWith('trend');
    for (const t of trendDown.tails.filter((x) => x.book === 'mt90' || x.book === 'mt90d')) {
      expect(t.value).toBeNull();
      expect(t.windowError).toBe('trend window down');
      expect(t.gate).toEqual({ reading: 'momentum', value: 15, windowError: null });
      expect(t.decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'no_score', score: null }]);
    }
    expect(trendDown.kinds).toEqual(['trend']);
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

  type DryFlip = {
    book: string;
    ruleId: string;
    managed: boolean;
    direction: number | null;
    previous: number | null;
    previousError: string | null;
    trend: number | null;
    decision: {
      intents: Array<{ side: string; ruleId: string; reason: string; timeStopAt: number; orderType: string }>;
      skips: Array<{ symbol: string; reason: string; score: number | null }>;
      detail: Array<{ symbol: string; direction: number | null; previous: number | null; trend: number | null }>;
    };
  };
  const flipsOf = async () =>
    ((await runTraderCommand({ command: { name: 'evaluate', symbol: 'BTCUSDT' }, caller: 'c' }, deps, 'cli')) as { flips: DryFlip[] }).flips;
  const turned = (trend: number | null, dir: 1 | -1 | null): PerpScoreOutcome => ({
    ...outcome(0, trend),
    ...(dir === null ? {} : { supertrendDir: dir }),
  });

  it('evaluate dry-runs the flip rules: the direction and the trend of the dry outcome against the stored direction of the bar before, for the static and the dynamic STF twin alike', async () => {
    // Rows that are not the direction before: another coin, another kind, another scorer version, another
    // interval, and the bar two bars back.
    await TraderReading.insertMany([
      reading('ETHUSDT', barT - BAR, 1, { kind: 'supertrend' }),
      reading('BTCUSDT', barT - BAR, 1, { kind: 'trend' }),
      reading('BTCUSDT', barT - BAR, 1, { kind: 'supertrend', scorerVersion: SCORER_CONFIG_VERSION + 1 }),
      reading('BTCUSDT', barT - BAR, 1, { kind: 'supertrend', interval: '1h' }),
      reading('BTCUSDT', barT - 2 * BAR, 1, { kind: 'supertrend' }),
    ]);
    fakeOutcomes = [turned(41.25, 1)];
    // No stored direction of the bar before: no decision.
    const none = await flipsOf();
    expect(none.map((f) => [f.book, f.ruleId, f.managed, f.direction, f.previous, f.previousError, f.trend])).toEqual([
      ['stf', 'stf-supertrend-flip-perp-4h', false, 1, null, null, 41.25],
      ['stfd', 'stfd-supertrend-flip-managed-perp-4h', true, 1, null, null, 41.25],
    ]);
    for (const f of none) {
      expect(f.decision.intents).toEqual([]);
      expect(f.decision.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'no_direction', score: 41.25 }]);
    }

    // The bar before was down: a turn up with the trend above 0 is a long for both twins.
    await TraderReading.insertMany([reading('BTCUSDT', barT - BAR, -1, { kind: 'supertrend' })]);
    const long = await flipsOf();
    expect(long.map((f) => [f.book, f.direction, f.previous, f.decision.intents.map((i) => [i.side, i.ruleId, i.orderType])])).toEqual([
      ['stf', 1, -1, [['long', 'stf-supertrend-flip-perp-4h', 'market']]],
      ['stfd', 1, -1, [['long', 'stfd-supertrend-flip-managed-perp-4h', 'market']]],
    ]);
    expect(long[0].decision.intents[0].reason).toBe('SuperTrend turned up on perp 4h bars, v8 trend 41.25 above 0');
    expect(long[0].decision.intents[0].timeStopAt).toBe(barClose + 4 * BAR);
    expect(long[0].decision.detail).toEqual([{ symbol: 'BTCUSDT', direction: 1, previous: -1, trend: 41.25 }]);

    // The same direction as the bar before, a turn against the trend, and a row without a trend.
    fakeOutcomes = [turned(41.25, -1)];
    expect((await flipsOf()).map((f) => f.decision.skips[0].reason)).toEqual(['no_flip', 'no_flip']);
    fakeOutcomes = [turned(-3, 1)];
    expect((await flipsOf()).map((f) => f.decision.skips[0].reason)).toEqual(['trend_disagrees', 'trend_disagrees']);
    fakeOutcomes = [turned(null, 1)];
    expect((await flipsOf()).map((f) => [f.trend, f.decision.skips[0].reason])).toEqual([
      [null, 'no_direction'],
      [null, 'no_direction'],
    ]);

    // An outcome without a direction: none, and the direction before is not asked for.
    const spy = vi.spyOn(readingsStore, 'getReading');
    try {
      fakeOutcomes = [turned(41.25, null)];
      const blind = await flipsOf();
      expect(blind.map((f) => [f.direction, f.previous, f.decision.skips[0].reason])).toEqual([
        [null, null, 'no_direction'],
        [null, null, 'no_direction'],
      ]);
      expect(spy).not.toHaveBeenCalled();
      // With a direction it is read once for both twins, at the bar before, of the kind supertrend.
      fakeOutcomes = [turned(41.25, 1)];
      await flipsOf();
      expect(spy.mock.calls.map((c) => c[0])).toEqual([
        { symbol: 'BTCUSDT', interval: '4h', kind: 'supertrend', scorerVersion: SCORER_CONFIG_VERSION, barT: barT - BAR },
      ]);
    } finally {
      spy.mockRestore();
    }

    // A direction before that cannot be read: said in the row, and no decision.
    const failing = vi.spyOn(readingsStore, 'getReading').mockRejectedValue(new Error('direction read failed'));
    try {
      const failed = await flipsOf();
      expect(failed.map((f) => [f.previous, f.previousError, f.decision.skips[0].reason])).toEqual([
        [null, 'direction read failed', 'no_direction'],
        [null, 'direction read failed', 'no_direction'],
      ]);
    } finally {
      failing.mockRestore();
    }
    // Nothing was stored by any of it.
    expect(await TraderScore.countDocuments()).toBe(0);
    expect(await TraderOrder.countDocuments()).toBe(0);
    expect(await TraderReading.countDocuments()).toBe(6);
  });

  it('explain of a flip-rule order adds the directions and the trend its decision rested on, from the evaluate row of its book and bar, and no tail detail', async () => {
    const evaluate = (t: number, book: TraderBook, detail: Record<string, unknown>) =>
      appendAudit({ t, kind: 'evaluate', caller: 'engine', engineVersion: 6, book, symbol: null, detail });
    const coin = (symbol: string, direction: number, previous: number, trend: number) => ({ symbol, direction, previous, trend });
    const flipOrder = (orderId: string, book: 'stf' | 'stfd', signalBarT: number, symbol = 'BTCUSDT') => ({
      ...order(orderId, book, 6, signalBarT, symbol),
      ruleId: book === 'stf' ? 'stf-supertrend-flip-perp-4h' : 'stfd-supertrend-flip-managed-perp-4h',
    });
    await insertScore(scoreRow(6, 3));
    // An older row of the same book and bar: the newest one no later than the order counts.
    await evaluate(barClose + 74_000, 'stfd', { barT, ruleId: 'stfd-supertrend-flip-managed-perp-4h', flip: { scorerVersion: 8, coins: [coin('BTCUSDT', 1, 1, 9)] } });
    await evaluate(barClose + 75_000, 'stfd', {
      barT,
      ruleId: 'stfd-supertrend-flip-managed-perp-4h',
      flip: { scorerVersion: 8, coins: [coin('ETHUSDT', -1, 1, -6), coin('BTCUSDT', 1, -1, 12.3)] },
    });
    // The static twin's row of the same bar, a row of the bar after, and a row written after the order.
    await evaluate(barClose + 75_000, 'stf', { barT, ruleId: 'stf-supertrend-flip-perp-4h', flip: { scorerVersion: 8, coins: [coin('BTCUSDT', 1, -1, 77)] } });
    await evaluate(barClose + BAR + 76_000, 'stfd', { barT: barT + BAR, ruleId: 'stfd-supertrend-flip-managed-perp-4h', flip: { scorerVersion: 8, coins: [coin('BTCUSDT', -1, 1, -99)] } });
    await evaluate(barClose + 300_000, 'stfd', { barT, ruleId: 'stfd-supertrend-flip-managed-perp-4h', flip: { scorerVersion: 8, coins: [coin('BTCUSDT', -1, -1, 0)] } });
    // Written after the right row and no later than the order (the list is newest first): the late result of the bar before.
    await evaluate(barClose + 75_500, 'stfd', { barT: barT - BAR, ruleId: 'stfd-supertrend-flip-managed-perp-4h', flip: { scorerVersion: 8, coins: [coin('BTCUSDT', -1, 1, -55)] } });
    await insertOrder(flipOrder('ord-flip', 'stfd', barT));
    await insertOrder(flipOrder('ord-flip-static', 'stf', barT));
    await insertOrder(flipOrder('ord-flip-sol', 'stfd', barT, 'SOLUSDT'));
    await insertOrder(flipOrder('ord-flip-old', 'stfd', barT - 2 * BAR));
    await insertOrder(order('ord-tail-beside', 'p1a', 6, barT));

    const exp = (await explain('ord-flip')) as Awaited<ReturnType<typeof explain>> & { flip?: unknown };
    expect(exp.score).toMatchObject({ score: 3, engineVersion: 6 });
    expect(exp.flip).toEqual({ symbol: 'BTCUSDT', direction: 1, previous: -1, trend: 12.3, scorerVersion: 8 });
    expect('tail' in exp).toBe(false);
    expect(((await explain('ord-flip-static')) as { flip?: unknown }).flip).toEqual({ symbol: 'BTCUSDT', direction: 1, previous: -1, trend: 77, scorerVersion: 8 });
    // A coin the row does not list, and a bar with no row: the field is there and null.
    expect(((await explain('ord-flip-sol')) as { flip?: unknown }).flip).toBeNull();
    expect(((await explain('ord-flip-old')) as { flip?: unknown }).flip).toBeNull();
    // A tail rule's order carries no flip detail.
    const tail = await explain('ord-tail-beside');
    expect('flip' in tail).toBe(false);
    expect(tail.tail).toBeNull();
  });

  it('pairs --signal stf reads the STF twins and only them, and a direction exit of the dynamic twin counts as an information exit', async () => {
    const at = barClose + 76_000;
    const row = (orderId: string, book: TraderBook, symbol: string, over: Record<string, unknown> = {}) => ({
      ...order(orderId, book, 6, barT, symbol, at),
      ruleId: book,
      positionId: `pos-${orderId}`,
      ...over,
    });
    await insertOrder(row('st-s-btc', 'stf', 'BTCUSDT'));
    await insertOrder(row('st-s-sol', 'stf', 'SOLUSDT'));
    await insertOrder(row('st-d-btc', 'stfd', 'BTCUSDT', { type: 'limit', limitPrice: 100 }));
    // An MT90-DYN entry of the coin the static STF twin entered alone: it is not an STF pair.
    await insertOrder(row('mt-d-sol', 'mt90d', 'SOLUSDT', { type: 'limit', limitPrice: 100 }));
    const span = { fromMs: barClose - 86_400_000, toMs: barClose + 3_600_000 };
    const res = await runTraderCommand({ command: { name: 'pairs', signal: 'stf', ...span }, caller: 'c' }, deps, 'cli');
    expect(res).toMatchObject({
      signal: 'stf',
      staticBook: 'stf',
      dynamicBook: 'stfd',
      entries: { static: 2, dynamic: 1 },
      dynamicEntryKinds: { maker: 1, fallback: 0, market: 0 },
      pairs: 1,
      closedPairs: 0,
      means: null,
    });
    const mt = await runTraderCommand({ command: { name: 'pairs', signal: 'mt90', ...span }, caller: 'c' }, deps, 'cli');
    expect(mt).toMatchObject({ staticBook: 'mt90', dynamicBook: 'mt90d', entries: { static: 0, dynamic: 1 }, pairs: 0 });
  });

  it('evaluate at any time in the bar dry-runs every rule as of the close of the last closed bar, and explain of a flip-rule exit order (no signal bar) carries no flip field', async () => {
    await seed('BTCUSDT', 540);
    await TraderReading.insertMany([reading('BTCUSDT', barT - BAR, -1, { kind: 'supertrend' })]);
    fakeOutcomes = [turned(41.25, 1)];
    // Two hours after the close, far past the 10 minutes an entry may be late.
    const later: TraderCliDeps = { ...deps, now: () => fixedNow + 2 * 3_600_000 };
    const res = (await runTraderCommand({ command: { name: 'evaluate', symbol: 'BTCUSDT' }, caller: 'c' }, later, 'cli')) as {
      barT: number;
      tail: { decision: { intents: Array<{ side: string }> } };
      flips: DryFlip[];
    };
    expect(res.barT).toBe(barT);
    expect(res.tail.decision.intents.map((i) => i.side)).toEqual(['long']);
    expect(res.flips.map((f) => f.decision.intents.map((i) => i.side))).toEqual([['long'], ['long']]);

    await insertOrder({
      ...order('ord-flip-exit', 'stfd', 6, null),
      ruleId: 'stfd-supertrend-flip-managed-perp-4h',
      side: 'sell' as const,
      role: 'exit' as const,
      reason: 'direction turned: SuperTrend down',
    });
    // A row that a search from the start of time would find.
    await appendAudit({
      t: BAR + 1000,
      kind: 'evaluate',
      caller: 'engine',
      engineVersion: 6,
      book: 'stfd',
      symbol: null,
      detail: { barT: 0, ruleId: 'stfd-supertrend-flip-managed-perp-4h', flip: { scorerVersion: 8, coins: [{ symbol: 'BTCUSDT', direction: 1, previous: -1, trend: 1 }] } },
    });
    const exp = await explain('ord-flip-exit');
    expect('flip' in exp).toBe(false);
    expect(exp.score).toBeNull();
  });
});
