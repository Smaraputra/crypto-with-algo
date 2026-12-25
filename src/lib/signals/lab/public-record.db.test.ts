// @vitest-environment node
//
// The public lab record against a real Mongo: the figures the record page shows
// come out right, and nothing else the lab collections hold can leave with them
// (coins, sides, weights, prices, open trades, the paper book's positions).
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';

import { LabScore } from '@/lib/models/lab-score';
import { LabSignal } from '@/lib/models/lab-signal';
import { RvBook } from '@/lib/models/rv-book';
import { initialEState } from './e-process';
import { publicLabRecord } from './public-record';

const HOUR = 3_600_000;
const START = Date.UTC(2026, 9, 1);
const NOW = Date.UTC(2026, 11, 1);

function score(version: string, hypothesis: string, i: number, state: Record<string, unknown>) {
  return {
    version,
    hypothesis,
    barClose: START + i * HOUR,
    gradedAt: new Date(START + (i + 9) * HOUR),
    n: 10,
    lambda: 0.1,
    lambda0: 0.1,
    bet: true,
    weights: { SOLUSDT: 0.5, DOGEUSDT: -0.5 },
    netBookReturn: 0.0123,
    prices: { SOLUSDT: { start: 101, end: 102 } },
    state: { ...initialEState(), ...state },
  };
}

function signal(version: string, hypothesis: string, candidate: string, timeframe: string, i: number) {
  return {
    version,
    hypothesis,
    candidate,
    timeframe,
    barClose: START + i * HOUR,
    writtenAt: new Date(START + i * HOUR),
    late: false,
    scores: { SOLUSDT: 1, DOGEUSDT: -1 },
    skipped: [],
    inputs: {},
  };
}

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
  await Promise.all([
    LabScore.collection.deleteMany({}),
    LabSignal.collection.deleteMany({}),
    RvBook.collection.deleteMany({}),
  ]);
});

async function seed() {
  await LabScore.collection.insertMany([
    score('lab-v4', 'S1-1h', 0, { n: 1, logE: 0 }),
    score('lab-v4', 'S1-1h', 1, { n: 2, logE: Math.log(2.5432) }),
    score('lab-v1', 'L3-8h', 0, { n: 40, logE: Math.log(900), crossedAt: START + 5 * HOUR }),
    score('lab-v2', 'N3-1d', 0, { n: 3, logE: 1, absorbed: true }),
  ]);
  await LabSignal.collection.insertMany([
    signal('lab-v4', 'S1-1h', 'S1', '1h', 1),
    signal('lab-v4', 'S1-1h', 'S1', '1h', 7),
  ]);
  await RvBook.collection.insertOne({
    bookName: 'rv-v1',
    equity: { taker: 8512.34, maker: 8790.12 },
    tracks: { taker: { positions: { SOLUSDT: 12 }, cash: 1 }, maker: { positions: {}, cash: 2 } },
  });
}

describe('publicLabRecord', () => {
  it('lists every registered idea as not started when nothing is stored', async () => {
    const record = await publicLabRecord(NOW);
    expect(record.hypotheses).toHaveLength(13);
    expect(record.hypotheses.every((h) => h.status === 'not_started')).toBe(true);
    expect(record.hypotheses.every((h) => h.latestBar === null && h.e === 1)).toBe(true);
    expect(record.rejectedRule).toBeNull();
  });

  it('gives each idea its status, dates, counts, evidence, bar and newest bar time', async () => {
    await seed();
    const record = await publicLabRecord(NOW);

    const s1 = record.hypotheses.find((h) => h.id === 'S1-1h');
    expect(s1).toEqual({
      id: 'S1-1h',
      candidate: 'S1',
      timeframe: '1h',
      version: 'lab-v4',
      status: 'under_test',
      underTestSince: '2026-10-01T00:00:00.000Z',
      testEndsAt: '2028-10-01T00:00:00.000Z',
      gradedBars: 2,
      betBars: 2,
      e: 2.5,
      threshold: 800,
      latestBar: { barClose: new Date(START + 7 * HOUR).toISOString() },
    });

    expect(record.hypotheses.find((h) => h.id === 'L3-8h')).toMatchObject({
      status: 'validated',
      betBars: 40,
      threshold: 800,
    });
    // An idea that lost everything stays on the record with no evidence.
    expect(record.hypotheses.find((h) => h.id === 'N3-1d')).toMatchObject({ e: 0, threshold: 400 });
    expect(record.hypotheses.find((h) => h.id === 'F1-1d')).toMatchObject({ threshold: 200 });
    expect(record.rejectedRule).toEqual({ takerPercent: -15, makerPercent: -12 });
  });

  it('marks an idea whose 24 months ended without reaching its bar as not shown', async () => {
    await seed();
    const record = await publicLabRecord(Date.UTC(2028, 9, 2));
    expect(record.hypotheses.find((h) => h.id === 'S1-1h')?.status).toBe('not_shown');
    expect(record.hypotheses.find((h) => h.id === 'L3-8h')?.status).toBe('validated');
  });

  // The book's exact equity moves with the prices of the coins it holds, so two
  // readings and public prices would be enough to work out which coins those are.
  it('gives the paper book in whole percent only', async () => {
    await seed();
    const at = async (taker: number) => {
      await RvBook.collection.updateOne({ bookName: 'rv-v1' }, { $set: { 'equity.taker': taker } });
      return (await publicLabRecord(NOW)).rejectedRule?.takerPercent;
    };
    expect(await at(8512.34)).toBe(await at(8541.99));
    expect(await at(10_003)).toBe(0);
    expect(Object.is(await at(9_997), -0)).toBe(false);
    expect(await at(10_260)).toBe(3);
  });

  it('never carries a coin, a side, a weight, a price or a position', async () => {
    await seed();
    const record = await publicLabRecord(NOW);
    expect(JSON.stringify(record)).not.toMatch(
      /USDT|weight|price|side|position|score|trade|coin|entries|lambda|netReturn|cash|equity/i
    );
  });
});
