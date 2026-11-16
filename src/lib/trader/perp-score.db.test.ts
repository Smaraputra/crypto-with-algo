// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { GlobalSignal } from '@/lib/models/global-signal';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { intervalToMs } from '@/lib/intervals';
import {
  PERP_SCORE_INTERVAL,
  PERP_SCORE_STYLE,
  readSpotScores,
} from './perp-score';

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
});

const BAR_MS = intervalToMs(PERP_SCORE_INTERVAL); // 4h = 14_400_000
const BASE_BART = Date.UTC(2026, 0, 1, 20, 0, 0); // 2026-01-01 20:00:00 UTC
const LTF_CLOSE = BASE_BART + BAR_MS; // 2026-01-02 00:00:00 UTC

function makeSignalDoc(overrides: Record<string, unknown> = {}) {
  return {
    symbol: 'BTCUSDT',
    interval: PERP_SCORE_INTERVAL,
    tradingStyle: PERP_SCORE_STYLE,
    score: 65,
    tier: 'buy' as const,
    confidence: 80,
    components: [
      {
        category: 'trend',
        score: 60,
        weight: 0.25,
        weightedScore: 15,
        signals: [],
      },
    ],
    configVersion: SCORER_CONFIG_VERSION,
    candleTimestamp: BASE_BART,
    createdAt: new Date(LTF_CLOSE + 60_000), // 1 minute after close
    expiresAt: new Date(LTF_CLOSE + 7 * 24 * 3_600_000),
    ...overrides,
  };
}

describe('readSpotScores db integration', () => {
  it('1. Returns scores for symbols with valid GlobalSignal rows created after bar close', async () => {
    await GlobalSignal.collection.insertMany([
      makeSignalDoc({ symbol: 'BTCUSDT', score: 65 }),
      makeSignalDoc({ symbol: 'ETHUSDT', score: -30 }),
    ]);

    const result = await readSpotScores({
      symbols: ['BTCUSDT', 'ETHUSDT'],
      barT: BASE_BART,
    });

    expect(result.size).toBe(2);
    expect(result.get('BTCUSDT')).toBe(65);
    expect(result.get('ETHUSDT')).toBe(-30);
  });

  it('2. Ignores rows with other interval, style, configVersion, early createdAt, or unrequested symbol', async () => {
    await GlobalSignal.collection.insertMany([
      // Target matching row
      makeSignalDoc({ symbol: 'BTCUSDT', score: 50 }),
      // Wrong interval
      makeSignalDoc({ symbol: 'BTCUSDT', interval: '1h', score: 99 }),
      // Wrong style
      makeSignalDoc({ symbol: 'BTCUSDT', tradingStyle: 'scalping', score: 98 }),
      // Wrong configVersion
      makeSignalDoc({ symbol: 'BTCUSDT', configVersion: 7, score: 97 }),
      // Created BEFORE the bar close
      makeSignalDoc({
        symbol: 'BTCUSDT',
        createdAt: new Date(LTF_CLOSE - 1_000),
        score: 96,
      }),
      // Symbol not requested
      makeSignalDoc({ symbol: 'SOLUSDT', score: 80 }),
    ]);

    const result = await readSpotScores({
      symbols: ['BTCUSDT'],
      barT: BASE_BART,
    });

    expect(result.size).toBe(1);
    expect(result.get('BTCUSDT')).toBe(50);
    expect(result.has('SOLUSDT')).toBe(false);
  });

  it('3. Two rows of one symbol: the earlier createdAt wins', async () => {
    await GlobalSignal.collection.insertMany([
      makeSignalDoc({
        symbol: 'BTCUSDT',
        score: 42,
        createdAt: new Date(LTF_CLOSE + 10_000), // Earlier
      }),
      makeSignalDoc({
        symbol: 'BTCUSDT',
        score: 99,
        createdAt: new Date(LTF_CLOSE + 50_000), // Later
      }),
    ]);

    const result = await readSpotScores({
      symbols: ['BTCUSDT'],
      barT: BASE_BART,
    });

    expect(result.size).toBe(1);
    expect(result.get('BTCUSDT')).toBe(42);
  });

  it('4. Empty symbol list returns empty map; invalid symbols or NaN barT throw RangeError', async () => {
    // Empty symbol list returns empty map without querying
    const emptyResult = await readSpotScores({ symbols: [], barT: BASE_BART });
    expect(emptyResult.size).toBe(0);

    // Invalid symbols throw RangeError
    await expect(
      readSpotScores({
        symbols: [{ $ne: null } as unknown as string],
        barT: BASE_BART,
      })
    ).rejects.toThrow(RangeError);

    await expect(
      readSpotScores({
        symbols: ['invalid_lowercase'],
        barT: BASE_BART,
      })
    ).rejects.toThrow(RangeError);

    await expect(
      readSpotScores({
        symbols: ['BTC-USDT-INVALID!'],
        barT: BASE_BART,
      })
    ).rejects.toThrow(RangeError);

    // NaN barT throws RangeError
    await expect(
      readSpotScores({
        symbols: ['BTCUSDT'],
        barT: NaN,
      })
    ).rejects.toThrow(RangeError);
  });

  it('5. The collection is unchanged by the read (same document count before and after)', async () => {
    await GlobalSignal.collection.insertMany([
      makeSignalDoc({ symbol: 'BTCUSDT', score: 65 }),
      makeSignalDoc({ symbol: 'ETHUSDT', score: -30 }),
    ]);

    const countBefore = await GlobalSignal.countDocuments();
    await readSpotScores({ symbols: ['BTCUSDT', 'ETHUSDT'], barT: BASE_BART });
    const countAfter = await GlobalSignal.countDocuments();

    expect(countBefore).toBe(2);
    expect(countAfter).toBe(countBefore);
  });
});
