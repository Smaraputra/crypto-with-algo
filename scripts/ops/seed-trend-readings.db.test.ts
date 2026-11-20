// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import type { OHLCV } from '@/types/market';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { DEFAULT_TEMPLATE_WEIGHTS } from '@/lib/models/signal-template';
import { TraderReading } from '@/lib/models/trader-reading';
import { scorePerpBars, type PerpScoreDeps, type PerpScoreOutcome } from '@/lib/trader/perp-score';
import { readingOf } from '@/lib/trader/reading-kinds';
import { ensureReadingIndexes, getReading } from '@/lib/trader/readings-store';
import { insertScore } from '@/lib/trader/store';
import { READING_KINDS, type TraderScoreRecord } from '@/lib/trader/types';
import {
  SEED_EXIT_FAILED,
  SEED_EXIT_NOT_READY,
  SEED_EXIT_OK,
  productionSeedDeps,
  runSeed,
  type SeedDeps,
  type SeedOptions,
} from './seed-trend-readings';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
}, 60_000);

afterAll(async () => {
  await mongoose.disconnect();
  await mongoServer.stop();
});

beforeEach(async () => {
  await mongoose.connection.db?.dropDatabase();
  await ensureReadingIndexes();
});

const BAR = 14_400_000;
const FIRST = 1000 * BAR;
const COUNT = 530;
/** Open time of the newest bar. */
const LAST = FIRST + (COUNT - 1) * BAR;
/** 20 minutes after the newest bar closed: the seed's newest bar is LAST. */
const NOW = LAST + BAR + 20 * 60_000;
const TEST_TAIL = { lookbackBars: 6, minReadings: 3, upperQ: 0.9, lowerQ: 0.1, holdBars: 4 };

/** 530 deterministic 4h bars with moving prices and a taker volume, oldest first. */
function makeBars(): OHLCV[] {
  let seed = 20261118;
  const rand = () => {
    seed = (seed * 1664525 + 1013904223) % 4294967296;
    return seed / 4294967296;
  };
  const bars: OHLCV[] = [];
  let price = 100;
  for (let i = 0; i < COUNT; i++) {
    const open = price;
    const close = Math.max(10, open + (rand() - 0.48) * 4);
    const volume = 1000 + rand() * 500;
    bars.push({
      timestamp: FIRST + i * BAR,
      open,
      high: Math.max(open, close) + rand() * 2 + 0.1,
      low: Math.max(1, Math.min(open, close) - (rand() * 2 + 0.1)),
      close,
      volume,
      takerBuyVolume: volume * (0.4 + rand() * 0.2),
    });
    price = close;
  }
  return bars;
}

const BARS = makeBars();

/** The engine's scoring of the bar that opened at barT, with no futures, sentiment or higher timeframe input. */
async function engineOutcome(barT: number): Promise<Extract<PerpScoreOutcome, { status: 'scored' }>> {
  const deps: PerpScoreDeps = {
    fetchOhlcv: async (_symbol, interval, limit) =>
      interval === '4h' ? BARS.filter((b) => b.timestamp <= barT + BAR).slice(-limit) : [],
    storedFutures: async () => null,
    newsSentiment: async () => new Map(),
    fearAndGreed: async () => {
      throw new Error('Fear & Greed unavailable');
    },
    weights: async (style) => DEFAULT_TEMPLATE_WEIGHTS[style],
    sleep: async () => {},
  };
  const [outcome] = await scorePerpBars({ symbols: ['BTCUSDT'], barT, now: barT + BAR + 75_000, paceMs: 0 }, deps);
  if (outcome.status !== 'scored') {
    throw new Error(`bar ${barT} was not scored: ${outcome.reason}`);
  }
  return outcome;
}

/** The score row the engine stores for an outcome. */
function scoreRecord(
  outcome: Extract<PerpScoreOutcome, { status: 'scored' }>,
  extra: Partial<TraderScoreRecord> = {}
): TraderScoreRecord {
  return {
    symbol: outcome.symbol,
    interval: '4h',
    barT: outcome.barT,
    engineVersion: 3,
    source: 'perp',
    score: outcome.score,
    tier: outcome.tier,
    components: outcome.components,
    inputs: outcome.inputs,
    supertrendDir: outcome.supertrendDir ?? null,
    spotScore: null,
    createdAt: 1,
    ...extra,
  };
}

/** productionSeedDeps with only the venue, the clock, the pause and the progress line replaced. */
function seedDeps(): SeedDeps {
  return {
    ...productionSeedDeps(),
    fetchOhlcv: async (_symbol, _interval, limit, startTime, endTime) => {
      let rows = BARS;
      if (endTime !== undefined) rows = rows.filter((b) => b.timestamp <= endTime);
      if (startTime !== undefined) rows = rows.filter((b) => b.timestamp >= startTime);
      return rows.slice(-limit);
    },
    now: () => NOW,
    sleep: async () => {},
    progress: () => {},
  };
}

const ENGINE_BARS = [LAST - 2 * BAR, LAST - BAR, LAST];
const options = (mode: 'check' | 'write'): SeedOptions => ({
  mode,
  symbols: ['BTCUSDT'],
  bars: 12,
  countBars: 6,
  tail: TEST_TAIL,
  kinds: ['trend', 'price4', 'momentum', 'supertrend'],
});

describe('readings seed against stored score rows', () => {
  it(
    '1. listScoreRows of the production dependencies returns barT, engineVersion, category and score of every component (no weight), the candles of the inputs and the SuperTrend direction, for the coin, interval and inclusive bar range asked, ordered by barT then engineVersion',
    async () => {
      function makeTestScore(overrides: Partial<TraderScoreRecord>): TraderScoreRecord {
        const base: TraderScoreRecord = {
          symbol: 'BTCUSDT',
          interval: '4h',
          barT: 100 * BAR,
          engineVersion: 3,
          source: 'perp',
          score: 5,
          tier: 'neutral',
          spotScore: null,
          createdAt: 1,
          inputs: { candles: 499, htfCandles: 7, hasFutures: true, hasSentiment: false, hasHtf: true },
          components: [
            { category: 'trend', score: 11, weight: 0.27 },
            { category: 'momentum', score: -4, weight: 0.18 },
          ],
        };
        return { ...base, ...overrides };
      }

      expect(await insertScore(makeTestScore({ barT: 100 * BAR, engineVersion: 3, supertrendDir: -1 }))).toBe(true);
      expect(await insertScore(makeTestScore({ barT: 100 * BAR, engineVersion: 2, supertrendDir: 1 }))).toBe(true);
      expect(await insertScore(makeTestScore({ barT: 101 * BAR, engineVersion: 3 }))).toBe(true);
      expect(await insertScore(makeTestScore({ barT: 102 * BAR, engineVersion: 3, supertrendDir: null }))).toBe(true);
      expect(await insertScore(makeTestScore({ barT: 103 * BAR, engineVersion: 3, supertrendDir: 1 }))).toBe(true);
      expect(await insertScore(makeTestScore({ barT: 99 * BAR, engineVersion: 3, supertrendDir: 1 }))).toBe(true);
      expect(await insertScore(makeTestScore({ symbol: 'ETHUSDT', barT: 100 * BAR, engineVersion: 3, supertrendDir: 1 }))).toBe(true);
      expect(await insertScore(makeTestScore({ interval: '1h', barT: 100 * BAR, engineVersion: 3, supertrendDir: 1 }))).toBe(true);

      await mongoose.connection.db!.collection('traderscores').insertOne({
        symbol: 'BTCUSDT',
        interval: '4h',
        barT: 102 * BAR,
        engineVersion: 2,
        source: 'perp',
        score: 5,
        tier: 'neutral',
        components: [
          { category: 'trend', score: 11, weight: 0.27 },
          { category: 'momentum', score: -4, weight: 0.18 },
        ],
        inputs: { candles: 499, htfCandles: 7, hasFutures: true, hasSentiment: false, hasHtf: true },
        spotScore: null,
        createdAt: 1,
      });

      const rows = await productionSeedDeps().listScoreRows({
        symbol: 'BTCUSDT',
        interval: '4h',
        fromBarT: 100 * BAR,
        toBarT: 102 * BAR,
      });

      expect(rows).toStrictEqual([
        {
          barT: 100 * BAR,
          engineVersion: 2,
          components: [
            { category: 'trend', score: 11 },
            { category: 'momentum', score: -4 },
          ],
          candles: 499,
          supertrendDir: 1,
        },
        {
          barT: 100 * BAR,
          engineVersion: 3,
          components: [
            { category: 'trend', score: 11 },
            { category: 'momentum', score: -4 },
          ],
          candles: 499,
          supertrendDir: -1,
        },
        {
          barT: 101 * BAR,
          engineVersion: 3,
          components: [
            { category: 'trend', score: 11 },
            { category: 'momentum', score: -4 },
          ],
          candles: 499,
          supertrendDir: null,
        },
        // The raw document never had the field: undefined, so the seed can tell it from a stored null.
        {
          barT: 102 * BAR,
          engineVersion: 2,
          components: [
            { category: 'trend', score: 11 },
            { category: 'momentum', score: -4 },
          ],
          candles: 499,
          supertrendDir: undefined,
        },
        {
          barT: 102 * BAR,
          engineVersion: 3,
          components: [
            { category: 'trend', score: 11 },
            { category: 'momentum', score: -4 },
          ],
          candles: 499,
          supertrendDir: null,
        },
      ]);
    },
    60_000
  );

  it(
    "2. a seed of all four kinds on rows the engine wrote: every stored score row equals the computed reading of every kind exactly, 12 readings of each kind are written, and each written reading of an engine bar is the reading of that bar`s stored row",
    async () => {
      const outcomes: Array<Extract<PerpScoreOutcome, { status: 'scored' }>> = [];
      for (const barT of ENGINE_BARS) {
        const outcome = await engineOutcome(barT);
        expect(outcome.supertrendDir === 1 || outcome.supertrendDir === -1).toBe(true);
        expect(outcome.inputs.candles).toBe(500);
        expect(await insertScore(scoreRecord(outcome))).toBe(true);
        outcomes.push(outcome);
      }

      const { exitCode, report } = await runSeed(options('write'), seedDeps());
      expect(exitCode).toBe(SEED_EXIT_OK);
      expect(report.kinds).toStrictEqual(['trend', 'price4', 'momentum', 'supertrend']);
      expect(report.symbols.map((r) => r.kind)).toStrictEqual(['trend', 'price4', 'momentum', 'supertrend']);
      expect(report.window).toBe(500);

      expect(report.symbols).toHaveLength(4);
      for (const entry of report.symbols) {
        expect(entry.error).toBeUndefined();
        expect(entry.computed).toStrictEqual({ finite: 12, missing: [] });
        expect(entry.scoreRows).toStrictEqual({
          rows: 3,
          equal: 3,
          maxAbsDiff: 0,
          different: [],
          candlesNotWindow: [],
          // The kind supertrend also compares the trend of the same pass with every stored row.
          ...(entry.kind === 'supertrend' ? { trendRows: 3 } : {}),
        });
        expect(entry.written).toStrictEqual({ inserted: 12, existed: 0 });
        expect(entry.after).toStrictEqual({ equal: 12, different: [], maxAbsDiff: 0, toWrite: 0 });
        expect(entry.ready).toBe(true);
      }

      expect(await TraderReading.countDocuments({})).toBe(48);
      expect(await TraderReading.countDocuments({ source: 'seed' })).toBe(48);

      for (const outcome of outcomes) {
        for (const kind of READING_KINDS) {
          const stored = await getReading({
            symbol: 'BTCUSDT',
            interval: '4h',
            kind,
            scorerVersion: SCORER_CONFIG_VERSION,
            barT: outcome.barT,
          });
          expect(stored?.value).toBe(readingOf(kind, outcome));
          expect(readingOf(kind, outcome)).not.toBeNull();
          expect(stored?.candles).toBe(500);
        }
      }

      const checkRun = await runSeed(options('check'), seedDeps());
      expect(checkRun.exitCode).toBe(SEED_EXIT_OK);
      expect(checkRun.report.symbols).toHaveLength(4);
      for (const entry of checkRun.report.symbols) {
        expect(entry.before).toStrictEqual({ equal: 12, different: [], maxAbsDiff: 0, toWrite: 0 });
      }
      expect(await TraderReading.countDocuments({})).toBe(48);
    },
    60_000
  );

  it(
    '3. a stored row whose direction is the other one stops the supertrend writes and nothing else: exit 1, the row is named, no supertrend reading is stored, the other three kinds are written',
    async () => {
      let lastOutcome: Extract<PerpScoreOutcome, { status: 'scored' }> | null = null;
      for (const barT of ENGINE_BARS) {
        const outcome = await engineOutcome(barT);
        expect(outcome.supertrendDir === 1 || outcome.supertrendDir === -1).toBe(true);
        expect(outcome.inputs.candles).toBe(500);
        if (barT === LAST) {
          lastOutcome = outcome;
          const negatedDir = outcome.supertrendDir === 1 ? -1 : 1;
          expect(await insertScore(scoreRecord(outcome, { supertrendDir: negatedDir }))).toBe(true);
        } else {
          expect(await insertScore(scoreRecord(outcome))).toBe(true);
        }
      }
      if (!lastOutcome) {
        throw new Error('LAST outcome not found');
      }
      const negatedDir = lastOutcome.supertrendDir === 1 ? -1 : 1;

      const { exitCode, report } = await runSeed(options('write'), seedDeps());
      expect(exitCode).toBe(SEED_EXIT_FAILED);

      const stEntry = report.symbols.find((r) => r.kind === 'supertrend');
      if (!stEntry) {
        throw new Error('supertrend entry not found');
      }
      expect(stEntry.scoreRows?.rows).toBe(3);
      expect(stEntry.scoreRows?.equal).toBe(2);
      expect(stEntry.scoreRows?.different).toStrictEqual([
        { barT: LAST, engineVersion: 3, stored: negatedDir, computed: lastOutcome.supertrendDir },
      ]);
      expect(stEntry.writeSkipped).toBe('stored score rows differ from the computed readings');
      expect(stEntry.written).toStrictEqual({ inserted: 0, existed: 0 });
      expect(stEntry.ready).toBe(false);

      for (const kind of ['trend', 'price4', 'momentum'] as const) {
        const entry = report.symbols.find((r) => r.kind === kind);
        if (!entry) {
          throw new Error(`${kind} entry not found`);
        }
        expect(entry.written).toStrictEqual({ inserted: 12, existed: 0 });
        expect(entry.ready).toBe(true);
      }

      expect(await TraderReading.countDocuments({ kind: 'supertrend' })).toBe(0);
      expect(await TraderReading.countDocuments({})).toBe(36);
    },
    60_000
  );

  it(
    '4. rows without the direction field are no evidence for the direction: with the three engine rows stored without it, the supertrend entry is not ready, says 0 of 3, and writes nothing, while the other kinds are checked against those rows and written',
    async () => {
      for (const barT of ENGINE_BARS) {
        const outcome = await engineOutcome(barT);
        expect(outcome.supertrendDir === 1 || outcome.supertrendDir === -1).toBe(true);
        expect(outcome.inputs.candles).toBe(500);
        expect(await insertScore(scoreRecord(outcome))).toBe(true);
      }
      // Take the field away, as on rows written before it existed.
      await mongoose.connection.db!.collection('traderscores').updateMany({}, { $unset: { supertrendDir: '' } });
      const raw = await mongoose.connection.db!.collection('traderscores').find({}).toArray();
      expect(raw).toHaveLength(3);
      expect(raw.every((d) => !('supertrendDir' in d))).toBe(true);

      const { exitCode, report } = await runSeed(options('write'), seedDeps());
      expect(exitCode).toBe(SEED_EXIT_NOT_READY);
      expect(exitCode).toBe(3);

      const stEntry = report.symbols.find((r) => r.kind === 'supertrend');
      if (!stEntry) {
        throw new Error('supertrend entry not found');
      }
      expect(stEntry.scoreRows).toStrictEqual({
        rows: 0,
        equal: 0,
        maxAbsDiff: 0,
        different: [],
        candlesNotWindow: [],
        trendRows: 3,
      });
      expect(stEntry.writeSkipped).toBe(
        '0 stored score rows carry a SuperTrend direction, 3 needed to check the computed readings against'
      );
      expect(stEntry.ready).toBe(false);
      expect(stEntry.notReady).toContain(
        '0 stored score rows carry a SuperTrend direction, 3 needed'
      );

      for (const kind of ['trend', 'price4', 'momentum'] as const) {
        const entry = report.symbols.find((r) => r.kind === kind);
        if (!entry) {
          throw new Error(`${kind} entry not found`);
        }
        expect(entry.scoreRows?.rows).toBe(3);
        expect(entry.scoreRows?.equal).toBe(3);
        expect(entry.written).toStrictEqual({ inserted: 12, existed: 0 });
        expect(entry.ready).toBe(true);
      }

      expect(await TraderReading.countDocuments({ kind: 'supertrend' })).toBe(0);
    },
    60_000
  );

  it(
    '5. a row that has the field and holds null is evidence: the model stores null when no direction is given, the seed reads it as a stored null against its computed direction, names the row, exits 1 and writes no supertrend reading',
    async () => {
      const outcomes: Array<Extract<PerpScoreOutcome, { status: 'scored' }>> = [];
      for (const barT of ENGINE_BARS) {
        const outcome = await engineOutcome(barT);
        outcomes.push(outcome);
        // The newest row is stored without a direction: the model's default writes null.
        const record = scoreRecord(outcome);
        if (barT === LAST) {
          delete record.supertrendDir;
        }
        expect(await insertScore(record)).toBe(true);
      }
      const newest = await mongoose.connection.db!.collection('traderscores').findOne({ barT: LAST });
      expect(newest !== null && 'supertrendDir' in newest).toBe(true);
      expect(newest?.supertrendDir).toBeNull();

      const { exitCode, report } = await runSeed(options('write'), seedDeps());
      expect(exitCode).toBe(SEED_EXIT_FAILED);
      const stEntry = report.symbols.find((r) => r.kind === 'supertrend');
      if (!stEntry) {
        throw new Error('supertrend entry not found');
      }
      expect(stEntry.scoreRows?.rows).toBe(3);
      expect(stEntry.scoreRows?.equal).toBe(2);
      expect(stEntry.scoreRows?.different).toStrictEqual([
        { barT: LAST, engineVersion: 3, stored: null, computed: outcomes[2].supertrendDir },
      ]);
      expect(stEntry.writeSkipped).toBe('stored score rows differ from the computed readings');
      expect(await TraderReading.countDocuments({ kind: 'supertrend' })).toBe(0);
      expect(await TraderReading.countDocuments({})).toBe(36);
    },
    60_000
  );

  it(
    '6. the window check: a direction-only seed also compares the trend of its pass with every stored row, so a stored row whose trend differs stops the supertrend writes although its direction agrees, and with clean rows the direction is written and no trend reading is',
    async () => {
      const directionOnly = (mode: 'check' | 'write'): SeedOptions => ({ ...options(mode), kinds: ['supertrend'] });
      const outcomes: Array<Extract<PerpScoreOutcome, { status: 'scored' }>> = [];
      for (const barT of ENGINE_BARS) {
        const outcome = await engineOutcome(barT);
        outcomes.push(outcome);
        expect(await insertScore(scoreRecord(outcome))).toBe(true);
      }

      const clean = await runSeed(directionOnly('write'), seedDeps());
      expect(clean.exitCode).toBe(SEED_EXIT_OK);
      expect(clean.report.kinds).toStrictEqual(['supertrend']);
      expect(clean.report.symbols.map((r) => r.kind)).toStrictEqual(['supertrend']);
      expect(clean.report.symbols[0].scoreRows).toStrictEqual({
        rows: 3,
        equal: 3,
        maxAbsDiff: 0,
        different: [],
        candlesNotWindow: [],
        trendRows: 3,
      });
      expect(await TraderReading.countDocuments({ kind: 'supertrend' })).toBe(12);
      expect(await TraderReading.countDocuments({})).toBe(12);

      // The same rows, the middle one with another trend score (its direction untouched).
      await mongoose.connection.db!.dropDatabase();
      await ensureReadingIndexes();
      const storedTrend = outcomes[1].components.find((c) => c.category === 'trend')!.score;
      for (const outcome of outcomes) {
        const record = scoreRecord(outcome);
        if (outcome.barT === LAST - BAR) {
          record.components = record.components.map((c) => (c.category === 'trend' ? { ...c, score: c.score + 1 } : c));
        }
        expect(await insertScore(record)).toBe(true);
      }
      const shifted = await runSeed(directionOnly('write'), seedDeps());
      expect(shifted.exitCode).toBe(SEED_EXIT_FAILED);
      const entry = shifted.report.symbols[0];
      expect(entry.scoreRows?.rows).toBe(3);
      expect(entry.scoreRows?.equal).toBe(3);
      expect(entry.scoreRows?.trendRows).toBe(3);
      expect(entry.scoreRows?.different).toStrictEqual([
        { barT: LAST - BAR, engineVersion: 3, stored: storedTrend + 1, computed: storedTrend, reading: 'trend' },
      ]);
      expect(entry.writeSkipped).toBe('stored score rows differ from the computed readings');
      expect(entry.written).toStrictEqual({ inserted: 0, existed: 0 });
      expect(await TraderReading.countDocuments({})).toBe(0);
    },
    60_000
  );
});
