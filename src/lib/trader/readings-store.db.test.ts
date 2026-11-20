// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import { TraderReading } from '@/lib/models/trader-reading';
import {
  MAX_READING_WINDOW_BARS,
  countReadings,
  ensureReadingIndexes,
  getReading,
  insertReading,
  listReadingWindow,
} from './readings-store';
import { READING_KINDS, type TraderReadingRecord } from './types';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
  await ensureReadingIndexes();
}, 30_000);

afterAll(async () => {
  await mongoose.disconnect();
  await mongoServer.stop();
});

beforeEach(async () => {
  await TraderReading.deleteMany({});
  await ensureReadingIndexes();
});

const BAR = 14_400_000;

function reading(overrides: Partial<TraderReadingRecord> = {}): TraderReadingRecord {
  return {
    symbol: overrides.symbol ?? 'XRPUSDT',
    interval: overrides.interval ?? '4h',
    barT: overrides.barT ?? BAR * 10,
    kind: overrides.kind ?? 'trend',
    scorerVersion: overrides.scorerVersion ?? 8,
    value: overrides.value ?? 42.5,
    source: overrides.source ?? 'engine',
    candles: overrides.candles ?? 500,
    createdAt: overrides.createdAt ?? 1_700_000_000_000,
  };
}

describe('readings-store', () => {
  it('1. insertReading returns true and getReading returns the nine fields exactly (toEqual on the whole object, no _id, no __v)', async () => {
    const rec = reading();
    const inserted = await insertReading(rec);
    expect(inserted).toBe(true);

    const doc = await getReading({
      symbol: rec.symbol,
      interval: rec.interval,
      kind: rec.kind,
      scorerVersion: rec.scorerVersion,
      barT: rec.barT,
    });
    expect(doc).toEqual(rec);
    expect('_id' in (doc as object)).toBe(false);
    expect('__v' in (doc as object)).toBe(false);
  });

  it('2. The first write wins: a second insertReading for the same key with another value and another source returns false, and getReading still returns the first value and source. One document exists.', async () => {
    const first = reading({ value: 1.5, source: 'engine' });
    const second = reading({ value: 2.5, source: 'seed' });

    expect(await insertReading(first)).toBe(true);
    expect(await insertReading(second)).toBe(false);

    const doc = await getReading({
      symbol: first.symbol,
      interval: first.interval,
      kind: first.kind,
      scorerVersion: first.scorerVersion,
      barT: first.barT,
    });
    expect(doc).not.toBeNull();
    expect(doc?.value).toBe(1.5);
    expect(doc?.source).toBe('engine');

    const total = await TraderReading.countDocuments();
    expect(total).toBe(1);
  });

  it('3. The key: the same barT with another symbol, another interval (\'1h\'), or another scorerVersion (9) each insert as a separate row (three more documents), and getReading with scorerVersion: 9 returns that row\'s value, not the version 8 row\'s.', async () => {
    const base = reading();
    expect(await insertReading(base)).toBe(true);

    const diffSymbol = reading({ symbol: 'BTCUSDT' });
    const diffInterval = reading({ interval: '1h' });
    const diffScorerVersion = reading({ scorerVersion: 9, value: 99.9 });

    expect(await insertReading(diffSymbol)).toBe(true);
    expect(await insertReading(diffInterval)).toBe(true);
    expect(await insertReading(diffScorerVersion)).toBe(true);

    const total = await TraderReading.countDocuments();
    expect(total).toBe(4);

    const v9Doc = await getReading({
      symbol: diffScorerVersion.symbol,
      interval: diffScorerVersion.interval,
      kind: diffScorerVersion.kind,
      scorerVersion: 9,
      barT: diffScorerVersion.barT,
    });
    expect(v9Doc).not.toBeNull();
    expect(v9Doc?.value).toBe(99.9);
  });

  it('4. The unique index exists after ensureReadingIndexes(): the collection\'s index list has a unique index whose key is exactly { symbol: 1, interval: 1, kind: 1, scorerVersion: 1, barT: 1 }. Inserting a duplicate DIRECTLY through TraderReading.collection.insertOne rejects with code 11000.', async () => {
    await ensureReadingIndexes();
    const indexes = await TraderReading.collection.indexes();
    const uniqueIndex = indexes.find((idx) => {
      const k = idx.key;
      return (
        k.symbol === 1 &&
        k.interval === 1 &&
        k.kind === 1 &&
        k.scorerVersion === 1 &&
        k.barT === 1 &&
        Object.keys(k).length === 5
      );
    });

    expect(uniqueIndex).toBeDefined();
    expect(uniqueIndex?.unique).toBe(true);

    const rec = reading();
    await TraderReading.collection.insertOne({ ...rec });
    await expect(TraderReading.collection.insertOne({ ...rec })).rejects.toMatchObject({ code: 11000 });
  });

  it('5. A window of 1,080 rows is returned whole: insert 1,200 consecutive bars, read the window of the last 1,080, expect length 1,080, the first barT and the last barT exactly, ascending order, and every element with exactly the keys barT and value.', async () => {
    const startBarT = BAR * 1000;
    const inserts: Promise<boolean>[] = [];
    for (let i = 0; i < 1200; i++) {
      inserts.push(
        insertReading(
          reading({
            barT: startBarT + i * BAR,
            value: i * 0.1,
          })
        )
      );
    }
    const insertedResults = await Promise.all(inserts);
    expect(insertedResults.every((ok) => ok === true)).toBe(true);

    const fromBarT = startBarT + (1200 - 1080) * BAR;
    const toBarT = startBarT + 1199 * BAR;

    const window = await listReadingWindow({
      symbol: 'XRPUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: 8,
      fromBarT,
      toBarT,
    });

    expect(window.length).toBe(1080);
    expect(window[0].barT).toBe(fromBarT);
    expect(window[window.length - 1].barT).toBe(toBarT);

    for (let i = 0; i < window.length - 1; i++) {
      expect(window[i].barT).toBeLessThan(window[i + 1].barT);
    }

    for (const item of window) {
      expect(Object.keys(item).sort()).toEqual(['barT', 'value']);
    }
  });

  it('6. The window\'s bounds are inclusive and exact: rows at fromBarT and at toBarT are in, rows one bar before and one bar after are not. Rows of another symbol, another interval and another scorerVersion inside the range are not returned.', async () => {
    const t0 = BAR * 200;
    const fromBarT = t0;
    const toBarT = t0 + 2 * BAR;

    await insertReading(reading({ barT: t0 - BAR }));
    await insertReading(reading({ barT: t0 }));
    await insertReading(reading({ barT: t0 + BAR }));
    await insertReading(reading({ barT: t0 + 2 * BAR }));
    await insertReading(reading({ barT: t0 + 3 * BAR }));

    await insertReading(reading({ symbol: 'BTCUSDT', barT: t0 }));
    await insertReading(reading({ interval: '1h', barT: t0 }));
    await insertReading(reading({ scorerVersion: 9, barT: t0 }));

    const window = await listReadingWindow({
      symbol: 'XRPUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: 8,
      fromBarT,
      toBarT,
    });

    expect(window.length).toBe(3);
    expect(window.map((r) => r.barT)).toEqual([t0, t0 + BAR, t0 + 2 * BAR]);
  });

  it('7. A window with gaps returns only what is stored (insert 10 of 20 bars, expect those 10), and an empty range returns [].', async () => {
    const t0 = BAR * 500;
    for (let i = 0; i < 20; i += 2) {
      await insertReading(reading({ barT: t0 + i * BAR, value: i }));
    }

    const window = await listReadingWindow({
      symbol: 'XRPUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: 8,
      fromBarT: t0,
      toBarT: t0 + 19 * BAR,
    });

    expect(window.length).toBe(10);
    const expectedBars = [0, 2, 4, 6, 8, 10, 12, 14, 16, 18].map((i) => t0 + i * BAR);
    expect(window.map((r) => r.barT)).toEqual(expectedBars);

    const emptyWindow = await listReadingWindow({
      symbol: 'XRPUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: 8,
      fromBarT: t0 + 100 * BAR,
      toBarT: t0 + 110 * BAR,
    });
    expect(emptyWindow).toEqual([]);
  });

  it('8. listReadingWindow refuses fromBarT > toBarT and a range of MAX_READING_WINDOW_BARS + 1 bars with a RangeError, and accepts a range of exactly MAX_READING_WINDOW_BARS bars (it returns [] on an empty collection).', async () => {
    await expect(
      listReadingWindow({
        symbol: 'XRPUSDT',
        interval: '4h',
        kind: 'trend',
        scorerVersion: 8,
        fromBarT: BAR * 10,
        toBarT: BAR * 9,
      })
    ).rejects.toThrow(RangeError);

    const fromBarT = BAR * 100;
    const tooLargeToBarT = fromBarT + MAX_READING_WINDOW_BARS * BAR;
    await expect(
      listReadingWindow({
        symbol: 'XRPUSDT',
        interval: '4h',
        kind: 'trend',
        scorerVersion: 8,
        fromBarT,
        toBarT: tooLargeToBarT,
      })
    ).rejects.toThrow(RangeError);

    const exactToBarT = fromBarT + (MAX_READING_WINDOW_BARS - 1) * BAR;
    const res = await listReadingWindow({
      symbol: 'XRPUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: 8,
      fromBarT,
      toBarT: exactToBarT,
    });
    expect(res).toEqual([]);
  });

  it('9. Values that are not finite are refused before any write: value of NaN, Infinity and -Infinity each reject with a RangeError and the collection stays empty. The same for a barT off the 4h grid, a candles of 0, a candles of 1.5, a scorerVersion of 0, a kind of \'volume\' and a source of \'manual\'.', async () => {
    await expect(insertReading(reading({ value: NaN }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ value: Infinity }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ value: -Infinity }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ barT: BAR + 1 }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ candles: 0 }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ candles: 1.5 }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ scorerVersion: 0 }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ kind: 'volume' as never }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ source: 'manual' as never }))).rejects.toThrow(RangeError);

    expect(await TraderReading.countDocuments()).toBe(0);
  });

  it('10. Query injection is refused: insertReading, getReading, listReadingWindow and countReadings each reject with a RangeError when symbol is { $ne: null } and when interval is { $gt: \'\' } (cast with as never), and nothing is read or written (the collection is unchanged).', async () => {
    await expect(insertReading(reading({ symbol: { $ne: null } as never }))).rejects.toThrow(RangeError);
    await expect(insertReading(reading({ interval: { $gt: '' } as never }))).rejects.toThrow(RangeError);

    await expect(
      getReading({
        symbol: { $ne: null } as never,
        interval: '4h',
        kind: 'trend',
        scorerVersion: 8,
        barT: BAR,
      })
    ).rejects.toThrow(RangeError);
    await expect(
      getReading({
        symbol: 'XRPUSDT',
        interval: { $gt: '' } as never,
        kind: 'trend',
        scorerVersion: 8,
        barT: BAR,
      })
    ).rejects.toThrow(RangeError);

    await expect(
      listReadingWindow({
        symbol: { $ne: null } as never,
        interval: '4h',
        kind: 'trend',
        scorerVersion: 8,
        fromBarT: BAR,
        toBarT: BAR,
      })
    ).rejects.toThrow(RangeError);
    await expect(
      listReadingWindow({
        symbol: 'XRPUSDT',
        interval: { $gt: '' } as never,
        kind: 'trend',
        scorerVersion: 8,
        fromBarT: BAR,
        toBarT: BAR,
      })
    ).rejects.toThrow(RangeError);

    await expect(
      countReadings({
        symbol: { $ne: null } as never,
        interval: '4h',
        kind: 'trend',
        scorerVersion: 8,
      })
    ).rejects.toThrow(RangeError);
    await expect(
      countReadings({
        symbol: 'XRPUSDT',
        interval: { $gt: '' } as never,
        kind: 'trend',
        scorerVersion: 8,
      })
    ).rejects.toThrow(RangeError);

    expect(await TraderReading.countDocuments()).toBe(0);
  });

  it('11. countReadings counts per source: 3 engine rows and 2 seed rows for one key give { engine: 3, seed: 2 }, rows of another scorerVersion and another symbol are not counted, and an empty key gives { engine: 0, seed: 0 }.', async () => {
    await insertReading(reading({ barT: BAR * 1, source: 'engine' }));
    await insertReading(reading({ barT: BAR * 2, source: 'engine' }));
    await insertReading(reading({ barT: BAR * 3, source: 'engine' }));

    await insertReading(reading({ barT: BAR * 4, source: 'seed' }));
    await insertReading(reading({ barT: BAR * 5, source: 'seed' }));

    await insertReading(reading({ barT: BAR * 6, scorerVersion: 9 }));
    await insertReading(reading({ barT: BAR * 7, symbol: 'BTCUSDT' }));

    const counts = await countReadings({
      symbol: 'XRPUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: 8,
    });
    expect(counts).toEqual({ engine: 3, seed: 2 });

    const emptyCounts = await countReadings({
      symbol: 'ADAUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: 8,
    });
    expect(emptyCounts).toEqual({ engine: 0, seed: 0 });
  });

  it('12. An extra property on the record ({ ...reading(), secret: \'x\' } cast with as never) is not stored: the raw document read through TraderReading.collection.findOne has no secret key.', async () => {
    const rec = { ...reading(), secret: 'x' };
    const inserted = await insertReading(rec as never);
    expect(inserted).toBe(true);

    const rawDoc = await TraderReading.collection.findOne({
      symbol: 'XRPUSDT',
      barT: rec.barT,
    });
    expect(rawDoc).not.toBeNull();
    expect('secret' in (rawDoc as object)).toBe(false);
    expect((rawDoc as Record<string, unknown>).secret).toBeUndefined();
  });

  it('13. An insert error that is not a duplicate is thrown, not read as "exists".', async () => {
    const spy = vi.spyOn(TraderReading, 'create').mockRejectedValueOnce(new Error('boom') as never);
    await expect(insertReading(reading())).rejects.toThrow('boom');
    spy.mockRestore();
    expect(await TraderReading.countDocuments()).toBe(0);
  });

  it('14. getReading reads by the whole key: the row of another interval is returned for that interval only.', async () => {
    await insertReading(reading({ interval: '4h', value: 1 }));
    await insertReading(reading({ interval: '1h', value: 2 }));
    const key = { symbol: 'XRPUSDT', kind: 'trend' as const, scorerVersion: 8, barT: BAR * 10 };
    expect((await getReading({ ...key, interval: '1h' }))?.value).toBe(2);
    expect((await getReading({ ...key, interval: '4h' }))?.value).toBe(1);
  });

  it('15. A window is oldest first whatever the order of the writes.', async () => {
    for (const i of [7, 3, 9, 1, 5]) {
      await insertReading(reading({ barT: BAR * i, value: i }));
    }
    const rows = await listReadingWindow({
      symbol: 'XRPUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: 8,
      fromBarT: BAR,
      toBarT: BAR * 9,
    });
    expect(rows.map((r) => r.barT)).toEqual([1, 3, 5, 7, 9].map((i) => BAR * i));
  });

  it('16. Write-once rests on the unique index: without it a second insert of one key succeeds, and the index can then not be built. (Every writer builds the index first and stops when that fails.)', async () => {
    await TraderReading.collection.dropIndexes();
    expect(await insertReading(reading({ value: 1 }))).toBe(true);
    expect(await insertReading(reading({ value: 2 }))).toBe(true);
    expect(await TraderReading.countDocuments()).toBe(2);
    await expect(ensureReadingIndexes()).rejects.toThrow();
    // Cleared again, the index builds.
    await TraderReading.deleteMany({});
    await ensureReadingIndexes();
    expect(await insertReading(reading({ value: 1 }))).toBe(true);
    expect(await insertReading(reading({ value: 2 }))).toBe(false);
  });

  it('17. The four kinds are four histories: one reading of each kind (trend, price4, momentum, supertrend) for the same coin and bar inserts as its own row, getReading returns each kind\'s own value, a window of one kind holds only that kind, and a second write of a kind is refused while the others stay.', async () => {
    const values = { trend: 42.5, price4: 17.25, momentum: -8.5, supertrend: -1 } as const;
    for (const kind of READING_KINDS) {
      await expect(insertReading(reading({ kind, value: values[kind] }))).resolves.toBe(true);
    }
    expect(await TraderReading.countDocuments({})).toBe(4);
    for (const kind of READING_KINDS) {
      const doc = await getReading({ symbol: 'XRPUSDT', interval: '4h', kind, scorerVersion: 8, barT: BAR * 10 });
      expect(doc?.value).toBe(values[kind]);
      expect(doc?.kind).toBe(kind);
      const window = await listReadingWindow({
        symbol: 'XRPUSDT',
        interval: '4h',
        kind,
        scorerVersion: 8,
        fromBarT: BAR * 10,
        toBarT: BAR * 10,
      });
      expect(window).toEqual([{ barT: BAR * 10, value: values[kind] }]);
    }
    await expect(insertReading(reading({ kind: 'supertrend', value: 1 }))).resolves.toBe(false);
    const kept = await getReading({ symbol: 'XRPUSDT', interval: '4h', kind: 'supertrend', scorerVersion: 8, barT: BAR * 10 });
    expect(kept?.value).toBe(-1);
    expect(await TraderReading.countDocuments({})).toBe(4);
  });
});
