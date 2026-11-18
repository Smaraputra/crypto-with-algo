import { describe, expect, it } from 'vitest';
import type { OHLCV } from '@/types/market';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { P1A_TAIL_PARAMS, countTailSignals } from '@/lib/trader/seed-plan';
import { kindReadingOf, readingRowAt, type TrendReading } from '@/lib/trader/trend-readings';
import { READING_KINDS, type ReadingKind, type TraderReadingRecord } from '@/lib/trader/types';
import {
  SEED_MIN_DIRECTION_ROWS,
  productionSeedDeps,
  SEED_EXIT_FAILED,
  SEED_EXIT_NOT_READY,
  SEED_EXIT_OK,
  SEED_EXIT_USAGE,
  SEED_MAX_PAGES,
  SEED_NOT_ASKED,
  SEED_PAGE_LIMIT,
  SEED_PAGE_PAUSE_MS,
  SEED_USAGE,
  parseSeedArgs,
  runMain,
  runSeed,
  type ScoreRowLite,
  type SeedDeps,
  type SeedMainIo,
  type SeedOptions,
} from './seed-trend-readings';

const BAR = 14_400_000;
/** Bar 100 opens at 100 * BAR and closes at 101 * BAR. */
const LAST = 100 * BAR;
const NOW_20M = 101 * BAR + 20 * 60_000;
const NOW_5M = 101 * BAR + 5 * 60_000;
const WINDOW = 5;
/** A small rule, so twelve bars are a full history. */
const TEST_TAIL = { lookbackBars: 6, minReadings: 3, upperQ: 0.9, lowerQ: 0.1, holdBars: 4 };
const OPT = { bars: 12, countBars: 6, tail: TEST_TAIL } as const;
const FROM = LAST - 11 * BAR;

function series(firstBar: number, count: number): OHLCV[] {
  return Array.from({ length: count }, (_, i) => ({
    timestamp: (firstBar + i) * BAR,
    open: 100,
    high: 110,
    low: 90,
    close: 105,
    volume: 1000,
  }));
}

/** The reading the stub computes for a bar of a coin. */
function valueOf(barT: number, symbol: string): number {
  return ((barT / BAR) % 20) - 10 + symbol.charCodeAt(0) * 0.01;
}

function makeStore() {
  const records: TraderReadingRecord[] = [];
  const same = (r: TraderReadingRecord, q: { symbol: string; interval: string; kind: string; scorerVersion: number }) =>
    r.symbol === q.symbol && r.interval === q.interval && r.kind === q.kind && r.scorerVersion === q.scorerVersion;
  const inserts: TraderReadingRecord[] = [];
  const listReadingWindow: SeedDeps['listReadingWindow'] = async (q) =>
    records
      .filter((r) => same(r, q) && r.barT >= q.fromBarT && r.barT <= q.toBarT)
      .sort((a, b) => a.barT - b.barT)
      .map((r) => ({ barT: r.barT, value: r.value }));
  const insertReading: SeedDeps['insertReading'] = async (rec) => {
    inserts.push({ ...rec });
    if (records.some((r) => same(r, rec) && r.barT === rec.barT)) {
      return false;
    }
    records.push({ ...rec });
    return true;
  };
  return { records, inserts, listReadingWindow, insertReading };
}

function storedRow(symbol: string, barT: number, value: number): TraderReadingRecord {
  return {
    symbol,
    interval: '4h',
    kind: 'trend',
    scorerVersion: SCORER_CONFIG_VERSION,
    barT,
    value,
    source: 'engine',
    candles: WINDOW,
    createdAt: 1,
  };
}

function makeDeps(
  barsBySymbol: Record<string, OHLCV[]>,
  store: ReturnType<typeof makeStore>,
  overrides: Partial<SeedDeps> = {}
) {
  const events: string[] = [];
  const fetchCalls: Array<{ symbol: string; interval: string; limit: number; startTime?: number; endTime?: number }> = [];
  const progress: string[] = [];

  const fetchOhlcv: SeedDeps['fetchOhlcv'] = async (symbol, interval, limit, startTime, endTime) => {
    events.push('fetch');
    fetchCalls.push({ symbol, interval, limit, startTime, endTime });
    let rows = barsBySymbol[symbol] ?? [];
    if (endTime !== undefined) rows = rows.filter((b) => b.timestamp <= endTime);
    if (startTime !== undefined) rows = rows.filter((b) => b.timestamp >= startTime);
    return rows.slice(-limit);
  };

  // Like the real function: a bar that is missing reads bar_missing, a bar with fewer than WINDOW
  // bars up to it reads insufficient_candles.
  const readings: SeedDeps['readings'] = (bars, fromBarT, toBarT, symbol) => {
    const out: TrendReading[] = [];
    for (let t = fromBarT; t <= toBarT; t += BAR) {
      if (!bars.some((b) => b.timestamp === t)) {
        out.push({ ok: false, barT: t, reason: 'bar_missing', detail: `no bar at ${t}` });
      } else if (bars.filter((b) => b.timestamp <= t).length < WINDOW) {
        out.push({ ok: false, barT: t, reason: 'insufficient_candles', detail: 'too few' });
      } else {
        out.push({ ok: true, barT: t, value: valueOf(t, symbol), candles: WINDOW });
      }
    }
    return out;
  };

  // One stored score row per coin, at the newest bar, that agrees with the computed reading.
  const listScoreRows: SeedDeps['listScoreRows'] = async (q) => [
    {
      barT: q.toBarT,
      engineVersion: 1,
      components: [
        { category: 'trend', score: valueOf(q.toBarT, q.symbol) },
        { category: 'momentum', score: 3 },
      ],
      candles: WINDOW,
    },
  ];

  const deps: SeedDeps = {
    fetchOhlcv,
    readings,
    window: WINDOW,
    listReadingWindow: store.listReadingWindow,
    insertReading: store.insertReading,
    listScoreRows,
    now: () => NOW_20M,
    sleep: async (ms) => {
      events.push(`sleep:${ms}`);
    },
    progress: (line) => {
      progress.push(line);
    },
    ...overrides,
  };
  return { deps, events, fetchCalls, progress };
}

const BARS = series(50, 60);

describe('parseSeedArgs', () => {
  it('1. --check gives the defaults, --write with --bars and --symbols gives those values, and everything else is the usage error', () => {
    expect(parseSeedArgs(['--check'])).toEqual({
      mode: 'check',
      bars: 2160,
      countBars: 1080,
      symbols: SIGNAL_SYMBOLS,
      kinds: ['trend'],
    });
    expect(parseSeedArgs(['--write', '--bars', '1080', '--symbols', 'BTCUSDT,ETHUSDT'])).toEqual({
      mode: 'write',
      bars: 1080,
      countBars: 1080,
      symbols: ['BTCUSDT', 'ETHUSDT'],
      kinds: ['trend'],
    });
    // --kind: a list of the reading kinds, in the order given.
    expect(parseSeedArgs(['--check', '--kind', 'price4,momentum']).kinds).toEqual(['price4', 'momentum']);
    expect(parseSeedArgs(['--kind', 'supertrend', '--write']).kinds).toEqual(['supertrend']);
    expect(parseSeedArgs(['--check', '--kind', 'trend,price4,momentum,supertrend']).kinds).toEqual([
      'trend',
      'price4',
      'momentum',
      'supertrend',
    ]);
    expect(parseSeedArgs(['--bars', '4000', '--check']).bars).toBe(4000);

    const bad: string[][] = [
      [],
      ['--check', '--write'],
      ['--check', '--check'],
      ['--check', '--bars', '1079'],
      ['--check', '--bars', '4001'],
      ['--check', '--bars', 'x'],
      ['--check', '--bars', '1e3'],
      ['--check', '--bars'],
      ['--check', '--bars', '1080', '--bars', '1081'],
      ['--check', '--symbols', ''],
      ['--check', '--symbols'],
      ['--check', '--symbols', 'btcusdt'],
      // A coin the engine does not score has no score row to be checked against.
      ['--check', '--symbols', 'PEPEUSDT'],
      // A coin given twice would count twice in the totals.
      ['--check', '--symbols', 'BTCUSDT,BTCUSDT'],
      ['--check', '--symbols', 'BTCUSDT', '--symbols', 'ETHUSDT'],
      ['--check', '--verbose'],
      ['check'],
      ['--check', '--kind'],
      ['--check', '--kind', ''],
      ['--check', '--kind', 'volume'],
      ['--check', '--kind', 'Trend'],
      ['--check', '--kind', 'trend,'],
      // A kind given twice would be written and counted twice.
      ['--check', '--kind', 'trend,trend'],
      ['--check', '--kind', 'trend', '--kind', 'price4'],
    ];
    for (const argv of bad) {
      expect(() => parseSeedArgs(argv), argv.join(' ')).toThrow(RangeError);
      expect(() => parseSeedArgs(argv), argv.join(' ')).toThrow(SEED_USAGE);
    }
  });
});

describe('runSeed', () => {
  it('2. the bar range ends at the newest bar that closed at least 15 minutes ago, the same for every coin, and the report says it in words', async () => {
    const at20 = makeDeps({ BTCUSDT: BARS, ETHUSDT: BARS }, makeStore());
    const r20 = await runSeed({ mode: 'check', symbols: ['BTCUSDT', 'ETHUSDT'], ...OPT }, at20.deps);
    expect(r20.report.symbols.map((s) => [s.fromBarT, s.lastBarT])).toEqual([
      [FROM, LAST],
      [FROM, LAST],
    ]);
    expect(r20.report.lastBarIso).toBe(new Date(LAST).toISOString());
    expect(r20.report.fromBarIso).toBe(new Date(FROM).toISOString());
    expect(r20.report.nowIso).toBe(new Date(NOW_20M).toISOString());
    expect(r20.report).toMatchObject({ mode: 'check', interval: '4h', scorerVersion: SCORER_CONFIG_VERSION, bars: 12, countBars: 6, window: WINDOW, rateLimited: false });

    const at5 = makeDeps({ BTCUSDT: BARS }, makeStore(), { now: () => NOW_5M });
    const r5 = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], ...OPT }, at5.deps);
    expect(r5.report.symbols[0].lastBarT).toBe(LAST - BAR);
    expect(r5.report.symbols[0].fromBarT).toBe(FROM - BAR);
  });

  it('3. paging: newest page first by its end time, a pause between two pages and none before the first, and it stops exactly when there are enough bars', async () => {
    const long = series(LAST / BAR - 3999, 4000);
    const { deps, fetchCalls, events } = makeDeps({ BTCUSDT: long }, makeStore(), {
      window: 500,
      readings: () => [],
    });
    const { report } = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 2160, countBars: 6, tail: TEST_TAIL }, deps);
    expect(fetchCalls).toEqual([
      { symbol: 'BTCUSDT', interval: '4h', limit: SEED_PAGE_LIMIT, startTime: undefined, endTime: LAST + BAR - 1 },
      { symbol: 'BTCUSDT', interval: '4h', limit: SEED_PAGE_LIMIT, startTime: undefined, endTime: LAST - 1499 * BAR - 1 },
    ]);
    expect(events).toEqual(['fetch', `sleep:${SEED_PAGE_PAUSE_MS}`, 'fetch']);
    expect(report.symbols[0]).toMatchObject({ venueCalls: 2, barsFetched: 3000, oldestBarT: LAST - 2999 * BAR });

    // Exactly enough after one page: 1,001 readings of a 500-bar window need 1,500 bars.
    const exact = makeDeps({ BTCUSDT: long }, makeStore(), { window: 500, readings: () => [] });
    await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 1001, countBars: 6, tail: TEST_TAIL }, exact.deps);
    expect(exact.fetchCalls).toHaveLength(1);
    // One reading more needs one bar more, so a second page.
    const more = makeDeps({ BTCUSDT: long }, makeStore(), { window: 500, readings: () => [] });
    await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 1002, countBars: 6, tail: TEST_TAIL }, more.deps);
    expect(more.fetchCalls).toHaveLength(2);
  });

  it('3b. paging ends at the start of a coin`s history (an empty page), at a page that adds nothing, and at the page limit', async () => {
    // 700 bars exist: the second page is empty.
    const young = makeDeps({ BTCUSDT: series(LAST / BAR - 699, 700) }, makeStore(), { window: 500, readings: () => [] });
    const youngRun = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 2160, countBars: 6, tail: TEST_TAIL }, young.deps);
    expect(young.fetchCalls).toHaveLength(2);
    expect(youngRun.report.symbols[0]).toMatchObject({ venueCalls: 2, barsFetched: 700, oldestBarT: LAST - 699 * BAR });

    // A venue that answers the same page again: the second page adds no bar.
    const page = series(LAST / BAR - 1499, 1500);
    let calls = 0;
    const stuck = makeDeps({}, makeStore(), {
      window: 500,
      readings: () => [],
      fetchOhlcv: async () => {
        calls += 1;
        return page;
      },
    });
    await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 2160, countBars: 6, tail: TEST_TAIL }, stuck.deps);
    expect(calls).toBe(2);

    // Always a full page of older bars, and more wanted than four pages hold.
    const endless = makeDeps({ BTCUSDT: series(LAST / BAR - 9999, 10_000) }, makeStore(), { window: 500, readings: () => [] });
    const endlessRun = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 7000, countBars: 6, tail: TEST_TAIL }, endless.deps);
    expect(endless.fetchCalls).toHaveLength(SEED_MAX_PAGES);
    expect(endless.events.filter((e) => e.startsWith('sleep'))).toHaveLength(SEED_MAX_PAGES - 1);
    expect(endlessRun.report.symbols[0].barsFetched).toBe(SEED_MAX_PAGES * SEED_PAGE_LIMIT);
  });

  it('4. check mode writes nothing and reports what a write would do', async () => {
    const store = makeStore();
    const { deps, progress } = makeDeps({ BTCUSDT: BARS }, store);
    const { exitCode, report } = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], ...OPT }, deps);
    const coin = report.symbols[0];
    expect(store.inserts).toEqual([]);
    expect(store.records).toEqual([]);
    expect('written' in coin).toBe(false);
    expect('writeSkipped' in coin).toBe(false);
    expect(coin.computed).toEqual({ finite: 12, missing: [] });
    expect(coin.before).toEqual({ equal: 0, different: [], maxAbsDiff: 0, toWrite: 12 });
    expect(coin.after).toEqual(coin.before);
    expect(coin.scoreRows).toEqual({ rows: 1, equal: 1, maxAbsDiff: 0, different: [], candlesNotWindow: [] });
    expect(coin.nextWindowFinite).toBe(6);
    expect(coin.ready).toBe(true);
    expect('notReady' in coin).toBe(false);
    expect(exitCode).toBe(SEED_EXIT_OK);
    expect(progress).toEqual(['[BTCUSDT] fetched 51 bars in 1 requests']);
  });

  it('5. write mode inserts every missing finite reading once, oldest first, with the record of its own reading, and a second run writes nothing', async () => {
    const store = makeStore();
    // Readings whose candles differ from the window, so the record must carry the reading's own.
    const readings: SeedDeps['readings'] = (_bars, fromBarT, toBarT, symbol) => {
      const out: TrendReading[] = [];
      for (let t = fromBarT; t <= toBarT; t += BAR) {
        out.push({ ok: true, barT: t, value: valueOf(t, symbol), candles: 7 });
      }
      return out;
    };
    const { deps } = makeDeps({ BTCUSDT: BARS }, store, { readings });
    const { exitCode, report } = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, deps);

    expect(store.inserts).toHaveLength(12);
    expect(store.inserts.map((r) => r.barT)).toEqual(Array.from({ length: 12 }, (_, i) => FROM + i * BAR));
    expect(store.inserts[0]).toEqual({
      symbol: 'BTCUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: SCORER_CONFIG_VERSION,
      barT: FROM,
      value: valueOf(FROM, 'BTCUSDT'),
      source: 'seed',
      candles: 7,
      createdAt: NOW_20M,
    });
    expect(store.inserts.every((r) => r.value === valueOf(r.barT, 'BTCUSDT'))).toBe(true);
    const coin = report.symbols[0];
    expect(coin.written).toEqual({ inserted: 12, existed: 0 });
    expect(coin.before).toEqual({ equal: 0, different: [], maxAbsDiff: 0, toWrite: 12 });
    expect(coin.after).toEqual({ equal: 12, different: [], maxAbsDiff: 0, toWrite: 0 });
    expect(coin.ready).toBe(true);
    expect(exitCode).toBe(SEED_EXIT_OK);

    const again = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, deps);
    expect(store.inserts).toHaveLength(12);
    expect(again.report.symbols[0].written).toEqual({ inserted: 0, existed: 0 });
    expect(again.report.symbols[0].before).toEqual({ equal: 12, different: [], maxAbsDiff: 0, toWrite: 0 });
    expect(again.exitCode).toBe(SEED_EXIT_OK);
  });

  it('6. a stored reading within the tolerance is equal, one beyond it is a mismatch: nothing is written for that coin and the stored value stays', async () => {
    const near = makeStore();
    near.records.push(storedRow('BTCUSDT', LAST, valueOf(LAST, 'BTCUSDT') + 5e-7));
    const nearRun = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, makeDeps({ BTCUSDT: BARS }, near).deps);
    expect(nearRun.report.symbols[0].before).toMatchObject({ equal: 1, different: [], toWrite: 11 });
    expect(nearRun.report.symbols[0].before?.maxAbsDiff).toBeCloseTo(5e-7, 12);
    expect(nearRun.report.symbols[0].written).toEqual({ inserted: 11, existed: 0 });
    expect(nearRun.exitCode).toBe(SEED_EXIT_OK);

    const far = makeStore();
    const wrong = valueOf(LAST, 'BTCUSDT') + 2e-6;
    far.records.push(storedRow('BTCUSDT', LAST, wrong));
    const farRun = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, makeDeps({ BTCUSDT: BARS }, far).deps);
    const coin = farRun.report.symbols[0];
    expect(coin.before?.different).toEqual([{ barT: LAST, stored: wrong, computed: valueOf(LAST, 'BTCUSDT') }]);
    expect(coin.after).toEqual(coin.before);
    expect(coin.written).toEqual({ inserted: 0, existed: 0 });
    expect(coin.writeSkipped).toBe('stored readings differ from the computed ones');
    expect(far.inserts).toEqual([]);
    expect(far.records).toEqual([storedRow('BTCUSDT', LAST, wrong)]);
    expect(coin.ready).toBe(false);
    expect(farRun.report.totals.mismatches).toBe(1);
    expect(farRun.exitCode).toBe(SEED_EXIT_FAILED);
  });

  it('7. a reading written by someone else between the compare and the write is not overwritten, and the check after the writes reads the store as it then is', async () => {
    const racer = (value: number) => {
      const store = makeStore();
      const realInsert = store.insertReading;
      let first = true;
      const insertReading: SeedDeps['insertReading'] = async (rec) => {
        if (first) {
          first = false;
          // The engine wrote this bar a moment ago.
          store.records.push(storedRow(rec.symbol, rec.barT, value));
        }
        return realInsert(rec);
      };
      return { store, deps: makeDeps({ BTCUSDT: BARS }, store, { insertReading }).deps };
    };

    const sameValue = racer(valueOf(FROM, 'BTCUSDT'));
    const sameRun = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, sameValue.deps);
    expect(sameRun.report.symbols[0].written).toEqual({ inserted: 11, existed: 1 });
    expect(sameRun.report.symbols[0].after).toEqual({ equal: 12, different: [], maxAbsDiff: 0, toWrite: 0 });
    expect(sameRun.exitCode).toBe(SEED_EXIT_OK);

    const otherValue = racer(999);
    const otherRun = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, otherValue.deps);
    expect(otherRun.report.symbols[0].written).toEqual({ inserted: 11, existed: 1 });
    expect(otherRun.report.symbols[0].after?.different).toEqual([
      { barT: FROM, stored: 999, computed: valueOf(FROM, 'BTCUSDT') },
    ]);
    expect(otherRun.report.symbols[0].after?.equal).toBe(11);
    expect(otherValue.store.records.find((r) => r.barT === FROM)?.value).toBe(999);
    expect(otherRun.exitCode).toBe(SEED_EXIT_FAILED);
  });

  it('8. readings that are not finite are reported with their reason and detail and never written', async () => {
    const store = makeStore();
    const gap = BARS.filter((b) => b.timestamp !== LAST - 3 * BAR);
    const { deps } = makeDeps({ BTCUSDT: gap }, store);
    const { report, exitCode } = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, deps);
    const coin = report.symbols[0];
    expect(coin.computed).toEqual({
      finite: 11,
      missing: [{ barT: LAST - 3 * BAR, reason: 'bar_missing', detail: `no bar at ${LAST - 3 * BAR}` }],
    });
    expect(coin.before?.toWrite).toBe(11);
    expect(store.inserts.map((r) => r.barT)).not.toContain(LAST - 3 * BAR);
    expect(store.inserts).toHaveLength(11);
    expect(coin.nextWindowFinite).toBe(5);
    expect(exitCode).toBe(SEED_EXIT_OK);
  });

  it('9. stored score rows are the evidence: equal rows pass, and a row that differs, has no trend, or sits on a bar without a computed reading is a mismatch that stops the write', async () => {
    const row = (barT: number, engineVersion: number, trend: number | null, candles = WINDOW): ScoreRowLite => ({
      barT,
      engineVersion,
      components: trend === null ? [{ category: 'momentum', score: 1 }] : [{ category: 'trend', score: trend }],
      candles,
    });
    const v = (barT: number) => valueOf(barT, 'BTCUSDT');
    const run = async (rows: ScoreRowLite[], bars = BARS) => {
      const store = makeStore();
      const { deps } = makeDeps({ BTCUSDT: bars }, store, { listScoreRows: async () => rows });
      const out = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, deps);
      return { ...out, store, coin: out.report.symbols[0] };
    };

    // Two engine versions on one bar, one of them 5e-7 away, one row with other candle counts.
    const good = await run([row(LAST, 1, v(LAST)), row(LAST, 2, v(LAST) + 5e-7), row(LAST - BAR, 1, v(LAST - BAR), 499), row(LAST - 2 * BAR, 1, v(LAST - 2 * BAR), 501)]);
    expect(good.coin.scoreRows?.rows).toBe(4);
    expect(good.coin.scoreRows?.equal).toBe(4);
    expect(good.coin.scoreRows?.different).toEqual([]);
    expect(good.coin.scoreRows?.maxAbsDiff).toBeCloseTo(5e-7, 12);
    expect(good.coin.scoreRows?.candlesNotWindow).toEqual([
      { barT: LAST - BAR, engineVersion: 1, candles: 499 },
      { barT: LAST - 2 * BAR, engineVersion: 1, candles: 501 },
    ]);
    expect(good.exitCode).toBe(SEED_EXIT_OK);
    expect(good.store.inserts).toHaveLength(12);

    // The second version of a bar differs: only that row is listed, and nothing is written.
    const differs = await run([row(LAST, 1, v(LAST)), row(LAST, 2, v(LAST) + 2e-6)]);
    expect(differs.coin.scoreRows?.different).toEqual([
      { barT: LAST, engineVersion: 2, stored: v(LAST) + 2e-6, computed: v(LAST) },
    ]);
    expect(differs.coin.scoreRows?.equal).toBe(1);
    expect(differs.store.inserts).toEqual([]);
    expect(differs.coin.written).toEqual({ inserted: 0, existed: 0 });
    expect(differs.coin.writeSkipped).toBe('stored score rows differ from the computed readings');
    expect(differs.coin.ready).toBe(false);
    expect(differs.report.totals.mismatches).toBe(1);
    expect(differs.exitCode).toBe(SEED_EXIT_FAILED);

    const noTrend = await run([row(LAST, 1, null)]);
    expect(noTrend.coin.scoreRows?.different).toEqual([{ barT: LAST, engineVersion: 1, stored: null, computed: v(LAST) }]);
    expect(noTrend.store.inserts).toEqual([]);
    expect(noTrend.exitCode).toBe(SEED_EXIT_FAILED);

    // The engine scored a bar the seed has no bar for.
    const hole = LAST - 3 * BAR;
    const noBar = await run([row(hole, 1, 12)], BARS.filter((b) => b.timestamp !== hole));
    expect(noBar.coin.scoreRows?.different).toEqual([{ barT: hole, engineVersion: 1, stored: 12, computed: null }]);
    expect(noBar.exitCode).toBe(SEED_EXIT_FAILED);

    const neither = await run([row(hole, 1, null)], BARS.filter((b) => b.timestamp !== hole));
    expect(neither.coin.scoreRows?.different).toEqual([{ barT: hole, engineVersion: 1, stored: null, computed: null }]);
    expect(neither.exitCode).toBe(SEED_EXIT_FAILED);
  });

  it('10. a coin with no stored score row has no evidence: it is not ready, nothing is written for it, and the exit code is 3', async () => {
    for (const mode of ['check', 'write'] as const) {
      const store = makeStore();
      const { deps } = makeDeps({ BTCUSDT: BARS }, store, { listScoreRows: async () => [] });
      const { report, exitCode } = await runSeed({ mode, symbols: ['BTCUSDT'], ...OPT }, deps);
      const coin = report.symbols[0];
      expect(coin.scoreRows).toEqual({ rows: 0, equal: 0, maxAbsDiff: 0, different: [], candlesNotWindow: [] });
      expect(coin.ready).toBe(false);
      expect(coin.notReady).toContain('no stored score row to check against');
      expect(store.inserts).toEqual([]);
      expect(report.totals).toMatchObject({ coinsFailed: 0, coinsNotReady: 1, mismatches: 0 });
      expect(exitCode).toBe(SEED_EXIT_NOT_READY);
      if (mode === 'write') {
        expect(coin.writeSkipped).toBe('no stored score row to check the computed readings against');
        expect(coin.notReady).toContain('12 readings not written');
      }
    }
  });

  it('11. a history too short for the rule is not ready: with the real rule twelve bars give exit code 3 and say how many readings are there', async () => {
    const { deps } = makeDeps({ BTCUSDT: BARS }, makeStore());
    const { report, exitCode } = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 12, countBars: 6 }, deps);
    const coin = report.symbols[0];
    expect(coin.nextWindowFinite).toBe(12);
    expect(coin.ready).toBe(false);
    expect(coin.notReady).toEqual(['12 readings in the next window, 540 needed']);
    expect(coin.count).toEqual(
      countTailSignals(
        Array.from({ length: 12 }, (_, i) => ({ barT: FROM + i * BAR, value: valueOf(FROM + i * BAR, 'BTCUSDT') })),
        { lastBarT: LAST, barMs: BAR, countBars: 6, ...P1A_TAIL_PARAMS }
      )
    );
    expect(coin.count?.shortHistory).toBe(6);
    expect(exitCode).toBe(SEED_EXIT_NOT_READY);

    // The window the next decision reads is the newest lookbackBars bars, the newest bar included.
    const small = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 12, countBars: 6, tail: { ...TEST_TAIL, lookbackBars: 4, minReadings: 4 } }, deps);
    expect(small.report.symbols[0].nextWindowFinite).toBe(4);
    expect(small.report.symbols[0].ready).toBe(true);
    const tooFew = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], bars: 12, countBars: 6, tail: { ...TEST_TAIL, lookbackBars: 12, minReadings: 12 } }, makeDeps({ BTCUSDT: BARS.filter((b) => b.timestamp !== LAST - 3 * BAR) }, makeStore()).deps);
    expect(tooFew.report.symbols[0].nextWindowFinite).toBe(11);
    expect(tooFew.report.symbols[0].ready).toBe(false);
  });

  it('12. one coin`s failure is that coin`s: its error is cut to 300 characters, what it had reached is kept, and the next coin is done in full', async () => {
    const store = makeStore();
    const base = makeDeps({ BTCUSDT: BARS, ETHUSDT: BARS }, store);
    const fetchOhlcv: SeedDeps['fetchOhlcv'] = async (symbol, ...rest) => {
      if (symbol === 'BTCUSDT') {
        throw new Error('n'.repeat(400));
      }
      return base.deps.fetchOhlcv(symbol, ...rest);
    };
    const { report, exitCode } = await runSeed(
      { mode: 'write', symbols: ['BTCUSDT', 'ETHUSDT'], ...OPT },
      { ...base.deps, fetchOhlcv }
    );
    expect(report.symbols[0]).toEqual({ symbol: 'BTCUSDT', kind: 'trend', error: 'n'.repeat(300) });
    expect(report.symbols[1]).toMatchObject({
      symbol: 'ETHUSDT',
      ready: true,
      written: { inserted: 12, existed: 0 },
      after: { equal: 12, different: [], maxAbsDiff: 0, toWrite: 0 },
    });
    expect('error' in report.symbols[1]).toBe(false);
    expect(report.rateLimited).toBe(false);
    expect(report.totals).toMatchObject({ coinsFailed: 1, coinsNotReady: 0, mismatches: 0 });
    expect(exitCode).toBe(SEED_EXIT_FAILED);

    // An insert that throws half way: the report keeps what was read, and the rows written stay.
    const half = makeStore();
    let n = 0;
    const insertReading: SeedDeps['insertReading'] = async (rec) => {
      n += 1;
      if (n === 4) {
        throw new Error('db down');
      }
      return half.insertReading(rec);
    };
    const halfRun = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], ...OPT }, makeDeps({ BTCUSDT: BARS }, half, { insertReading }).deps);
    expect(halfRun.report.symbols[0]).toMatchObject({
      symbol: 'BTCUSDT',
      error: 'db down',
      venueCalls: 1,
      before: { toWrite: 12 },
      written: { inserted: 3, existed: 0 },
    });
    expect(half.records).toHaveLength(3);
    expect(halfRun.exitCode).toBe(SEED_EXIT_FAILED);
  });

  it('13. a rate limit or ban answer (HTTP 429 or 418) ends the venue calls: the remaining coins are not asked', async () => {
    for (const status of [429, 418]) {
      const store = makeStore();
      const base = makeDeps({ BTCUSDT: BARS, ETHUSDT: BARS, SOLUSDT: BARS }, store);
      let calls = 0;
      const fetchOhlcv: SeedDeps['fetchOhlcv'] = async (symbol, ...rest) => {
        calls += 1;
        if (symbol === 'ETHUSDT') {
          throw Object.assign(new Error(`Binance futures /fapi/v1/klines failed: HTTP ${status}`), { status });
        }
        return base.deps.fetchOhlcv(symbol, ...rest);
      };
      const { report, exitCode } = await runSeed(
        { mode: 'check', symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], ...OPT },
        { ...base.deps, fetchOhlcv }
      );
      expect(calls).toBe(2);
      expect(report.symbols[0].ready).toBe(true);
      expect(report.symbols[1]).toEqual({
        symbol: 'ETHUSDT',
        kind: 'trend',
        error: `Binance futures /fapi/v1/klines failed: HTTP ${status}`,
      });
      expect(report.symbols[2]).toEqual({ symbol: 'SOLUSDT', kind: 'trend', error: SEED_NOT_ASKED });
      expect(report.rateLimited).toBe(true);
      expect(report.totals.coinsFailed).toBe(2);
      expect(exitCode).toBe(SEED_EXIT_FAILED);
    }

    // Any other venue error is one coin's failure, and the run goes on.
    const base = makeDeps({ BTCUSDT: BARS, ETHUSDT: BARS }, makeStore());
    const fetchOhlcv: SeedDeps['fetchOhlcv'] = async (symbol, ...rest) => {
      if (symbol === 'BTCUSDT') {
        throw Object.assign(new Error('HTTP 500'), { status: 500 });
      }
      return base.deps.fetchOhlcv(symbol, ...rest);
    };
    const other = await runSeed({ mode: 'check', symbols: ['BTCUSDT', 'ETHUSDT'], ...OPT }, { ...base.deps, fetchOhlcv });
    expect(other.report.rateLimited).toBe(false);
    expect(other.report.symbols[1].ready).toBe(true);
  });

  it('14. real signals reach the totals: two coins with opposite readings give the hand-counted signals and entries, and the totals and entries per day are their sums', async () => {
    const bars = series(LAST / BAR - 699, 700);
    // The newest six readings: +50, +60, -50, 0, +70, -80. Everything before alternates +1 and -1,
    // so the cutoffs stay near +1 and -1. With a hold of 4 bars the long of bar 0 blocks bars 1 to 3
    // and bar 4 enters again: 3 long signals, 2 short signals, 2 long entries, 0 short entries.
    const tailValues = [50, 60, -50, 0, 70, -80];
    const reading = (t: number, symbol: string): number => {
      const sign = symbol === 'BTCUSDT' ? 1 : -1;
      const back = (LAST - t) / BAR;
      return sign * (back < 6 ? tailValues[5 - back] : (t / BAR) % 2 === 0 ? 1 : -1);
    };
    const readings: SeedDeps['readings'] = (_bars, fromBarT, toBarT, symbol) => {
      const out: TrendReading[] = [];
      for (let t = fromBarT; t <= toBarT; t += BAR) {
        out.push({ ok: true, barT: t, value: reading(t, symbol), candles: WINDOW });
      }
      return out;
    };
    const listScoreRows: SeedDeps['listScoreRows'] = async (q) => [
      { barT: q.toBarT, engineVersion: 1, components: [{ category: 'trend', score: reading(q.toBarT, q.symbol) }], candles: WINDOW },
    ];
    const { deps } = makeDeps({ BTCUSDT: bars, ETHUSDT: bars }, makeStore(), { readings, listScoreRows });

    const { report, exitCode } = await runSeed({ mode: 'check', bars: 600, countBars: 6, symbols: ['BTCUSDT', 'ETHUSDT'] }, deps);
    expect(exitCode).toBe(SEED_EXIT_OK);
    expect(report.symbols[0].count).toMatchObject({
      bars: 6,
      shortHistory: 0,
      noReading: 0,
      longSignals: 3,
      shortSignals: 2,
      longEntries: 2,
      shortEntries: 0,
      // The 599 readings before the newest bar: the window ends one bar before it.
      newestUsed: 599,
    });
    expect(report.symbols[1].count).toMatchObject({ longSignals: 2, shortSignals: 3, longEntries: 0, shortEntries: 2 });
    expect(report.symbols[0].nextWindowFinite).toBe(600);
    expect(report.totals).toEqual({
      longSignals: 5,
      shortSignals: 5,
      longEntries: 2,
      shortEntries: 2,
      // Four entries over six 4h bars, which is one day.
      entriesPerDay: 4,
      coinsFailed: 0,
      coinsNotReady: 0,
      mismatches: 0,
    });
  });

  it('15. the clock is read once: every reading of a run carries the same createdAt and the same bar range, also when the clock moves on', async () => {
    const store = makeStore();
    let calls = 0;
    const { deps } = makeDeps({ BTCUSDT: BARS, ETHUSDT: BARS }, store, {
      now: () => {
        calls += 1;
        return NOW_20M + (calls - 1) * 5 * BAR;
      },
    });
    const { report } = await runSeed({ mode: 'write', symbols: ['BTCUSDT', 'ETHUSDT'], ...OPT }, deps);
    expect(calls).toBe(1);
    expect(store.records).toHaveLength(24);
    expect(new Set(store.records.map((r) => r.createdAt))).toEqual(new Set([NOW_20M]));
    expect(report.symbols.map((s) => s.lastBarT)).toEqual([LAST, LAST]);
  });

  it('16. invalid options reject with a RangeError before any venue call', async () => {
    const { deps, fetchCalls } = makeDeps({ BTCUSDT: BARS }, makeStore());
    const bad: SeedOptions[] = [
      { mode: 'check', symbols: ['BTCUSDT'], bars: 0, countBars: 1 },
      { mode: 'check', symbols: ['BTCUSDT'], bars: 1.5, countBars: 1 },
      { mode: 'check', symbols: ['BTCUSDT'], bars: 12, countBars: 13 },
      { mode: 'check', symbols: ['BTCUSDT'], bars: 12, countBars: 0 },
      { mode: 'check', symbols: [], bars: 12, countBars: 6 },
    ];
    for (const options of bad) {
      await expect(runSeed(options, deps)).rejects.toThrow(RangeError);
    }
    expect(fetchCalls).toEqual([]);
  });
});

describe('runMain', () => {
  function makeIo(overrides: Partial<SeedMainIo> = {}) {
    const order: string[] = [];
    const out: string[] = [];
    const err: string[] = [];
    const store = makeStore();
    const inner = makeDeps(Object.fromEntries(SIGNAL_SYMBOLS.map((s) => [s, series(LAST / BAR - 2999, 3000)])), store, {
      window: 500,
      readings: (_bars, fromBarT, toBarT, symbol) => {
        const res: TrendReading[] = [];
        for (let t = fromBarT; t <= toBarT; t += BAR) {
          res.push({ ok: true, barT: t, value: valueOf(t, symbol), candles: 500 });
        }
        return res;
      },
      listScoreRows: async (q) => [
        { barT: q.toBarT, engineVersion: 1, components: [{ category: 'trend', score: valueOf(q.toBarT, q.symbol) }], candles: 500 },
      ],
    });
    const deps: SeedDeps = {
      ...inner.deps,
      fetchOhlcv: async (...args) => {
        order.push('fetch');
        return inner.deps.fetchOhlcv(...args);
      },
      insertReading: async (rec) => {
        order.push('insert');
        return inner.deps.insertReading(rec);
      },
    };
    const io: SeedMainIo = {
      connect: async () => {
        order.push('connect');
      },
      disconnect: async () => {
        order.push('disconnect');
      },
      ensureIndexes: async () => {
        order.push('ensureIndexes');
      },
      deps: () => deps,
      out: (text) => {
        out.push(text);
      },
      err: (text) => {
        err.push(text);
      },
      ...overrides,
    };
    return { io, order, out, err, store };
  }

  it('17. a wrong call prints the usage on stderr and exits 2 without connecting', async () => {
    const { io, order, out, err } = makeIo();
    expect(await runMain(['--both'], io)).toBe(SEED_EXIT_USAGE);
    expect(err).toEqual([SEED_USAGE]);
    expect(out).toEqual([]);
    expect(order).toEqual([]);
  });

  it('18. --write builds the unique index before anything is fetched or written, prints one JSON report on stdout and disconnects', async () => {
    const { io, order, out, err, store } = makeIo();
    const code = await runMain(['--write', '--symbols', 'BTCUSDT'], io);
    expect(code).toBe(SEED_EXIT_OK);
    expect(order.slice(0, 3)).toEqual(['connect', 'ensureIndexes', 'fetch']);
    expect(order[order.length - 1]).toBe('disconnect');
    expect(order.filter((o) => o === 'disconnect')).toHaveLength(1);
    expect(order.filter((o) => o === 'insert')).toHaveLength(2160);
    expect(store.records).toHaveLength(2160);
    expect(err).toEqual([]);
    expect(out).toHaveLength(1);
    const report = JSON.parse(out[0]);
    expect(report).toMatchObject({ mode: 'write', bars: 2160, countBars: 1080, window: 500 });
    expect(report.symbols).toHaveLength(1);
    expect(report.symbols[0]).toMatchObject({ symbol: 'BTCUSDT', ready: true, nextWindowFinite: 1080, written: { inserted: 2160, existed: 0 } });
    expect(out[0]).toBe(JSON.stringify(report, null, 2));
  });

  it('19. when the index cannot be built nothing is fetched and nothing is written: exit 1, the error on stderr, a disconnect', async () => {
    const { io, order, out, err, store } = makeIo({
      ensureIndexes: async () => {
        throw new Error(`E11000 duplicate key ${'k'.repeat(400)}`);
      },
    });
    expect(await runMain(['--write'], io)).toBe(SEED_EXIT_FAILED);
    expect(order).toEqual(['connect', 'disconnect']);
    expect(store.records).toEqual([]);
    expect(out).toEqual([]);
    expect(err).toHaveLength(1);
    const parsed = JSON.parse(err[0]);
    expect(parsed.error.startsWith('E11000 duplicate key')).toBe(true);
    expect(parsed.error).toHaveLength(300);
  });

  it('20. --check sends no index command and writes nothing, and the run`s exit code is passed on', async () => {
    const { io, order, out, store } = makeIo();
    expect(await runMain(['--check', '--symbols', 'BTCUSDT,ETHUSDT'], io)).toBe(SEED_EXIT_OK);
    expect(order).not.toContain('ensureIndexes');
    expect(order).not.toContain('insert');
    expect(store.records).toEqual([]);
    expect(JSON.parse(out[0]).symbols.map((s: { symbol: string }) => s.symbol)).toEqual(['BTCUSDT', 'ETHUSDT']);

    // A coin that is not ready: exit code 3 reaches the caller.
    const notReady = makeIo();
    const inner = notReady.io.deps();
    notReady.io.deps = () => ({ ...inner, listScoreRows: async () => [] });
    expect(await runMain(['--check', '--symbols', 'BTCUSDT'], notReady.io)).toBe(SEED_EXIT_NOT_READY);
    expect(notReady.out).toHaveLength(1);
  });

  it('21. a connection that fails exits 1 with the error on stderr and without a disconnect, and a failing disconnect does not change the result', async () => {
    const failing = makeIo({
      connect: async () => {
        throw new Error('no database');
      },
    });
    expect(await runMain(['--check'], failing.io)).toBe(SEED_EXIT_FAILED);
    expect(failing.order).toEqual([]);
    expect(failing.err).toEqual([JSON.stringify({ error: 'no database' })]);
    expect(failing.out).toEqual([]);

    const badClose = makeIo({
      disconnect: async () => {
        throw new Error('close failed');
      },
    });
    expect(await runMain(['--check', '--symbols', 'BTCUSDT'], badClose.io)).toBe(SEED_EXIT_OK);
    expect(badClose.out).toHaveLength(1);
  });
});

describe('runSeed with several kinds', () => {
  const ALL: readonly ReadingKind[] = ['trend', 'price4', 'momentum', 'supertrend'];

  /** What the stub computes for a kind at a bar of a coin. */
  function kv(kind: ReadingKind, barT: number, symbol: string): number {
    const v = valueOf(barT, symbol);
    return kind === 'trend' ? v : kind === 'momentum' ? -2 * v + 1 : kind === 'price4' ? v / 2 + 3 : v >= 0 ? 1 : -1;
  }

  /** A stored score row whose own readings are the stub's: volume is chosen so that price4 comes out, volatility is 0. */
  function scoreRow(barT: number, symbol: string, extra: Partial<ScoreRowLite> = {}): ScoreRowLite {
    const trend = kv('trend', barT, symbol);
    const momentum = kv('momentum', barT, symbol);
    return {
      barT,
      engineVersion: 3,
      components: [
        { category: 'trend', score: trend },
        { category: 'momentum', score: momentum },
        // price4 = (3 trend + 2 momentum + volume + volatility) / 7
        { category: 'volume', score: 7 * kv('price4', barT, symbol) - 3 * trend - 2 * momentum },
        { category: 'volatility', score: 0 },
      ],
      candles: WINDOW,
      supertrendDir: kv('supertrend', barT, symbol),
      ...extra,
    };
  }

  function kindDeps(
    barsBySymbol: Record<string, OHLCV[]>,
    store: ReturnType<typeof makeStore>,
    rows: (q: { symbol: string; toBarT: number }) => ScoreRowLite[],
    overrides: Partial<SeedDeps> = {}
  ) {
    const calls: Array<{ symbol: string; kinds: readonly ReadingKind[] }> = [];
    let trendOnlyCalls = 0;
    const kindReadings: NonNullable<SeedDeps['kindReadings']> = (_bars, fromBarT, toBarT, symbol, kinds) => {
      calls.push({ symbol, kinds: [...kinds] });
      const out: Partial<Record<ReadingKind, TrendReading[]>> = {};
      for (const kind of kinds) {
        const list: TrendReading[] = [];
        for (let t = fromBarT; t <= toBarT; t += BAR) {
          list.push({ ok: true, barT: t, value: kv(kind, t, symbol), candles: WINDOW });
        }
        out[kind] = list;
      }
      return out;
    };
    const made = makeDeps(barsBySymbol, store, {
      kindReadings,
      readings: () => {
        trendOnlyCalls += 1;
        return [];
      },
      listScoreRows: async (q) => rows(q),
      ...overrides,
    });
    return { ...made, calls, trendOnlyCalls: () => trendOnlyCalls };
  }

  const threeRows = (q: { symbol: string; toBarT: number }) =>
    [q.toBarT - 2 * BAR, q.toBarT - BAR, q.toBarT].map((t) => scoreRow(t, q.symbol));

  it('K1. one pass: every bar is scored once per coin for all the kinds, the report has one entry per coin and kind in the order asked, and only the trend entry carries the rule count', async () => {
    const store = makeStore();
    const { deps, calls, trendOnlyCalls, fetchCalls } = kindDeps({ BTCUSDT: BARS, ETHUSDT: BARS }, store, threeRows);
    const { report, exitCode } = await runSeed({ mode: 'check', symbols: ['BTCUSDT', 'ETHUSDT'], kinds: ALL, ...OPT }, deps);

    expect(calls).toEqual([
      { symbol: 'BTCUSDT', kinds: ['trend', 'price4', 'momentum', 'supertrend'] },
      { symbol: 'ETHUSDT', kinds: ['trend', 'price4', 'momentum', 'supertrend'] },
    ]);
    expect(trendOnlyCalls()).toBe(0);
    expect(fetchCalls.map((c) => c.symbol)).toEqual(['BTCUSDT', 'ETHUSDT']);
    expect(report.kinds).toEqual(['trend', 'price4', 'momentum', 'supertrend']);
    expect(report.symbols.map((r) => `${r.symbol} ${r.kind}`)).toEqual([
      'BTCUSDT trend',
      'BTCUSDT price4',
      'BTCUSDT momentum',
      'BTCUSDT supertrend',
      'ETHUSDT trend',
      'ETHUSDT price4',
      'ETHUSDT momentum',
      'ETHUSDT supertrend',
    ]);
    for (const entry of report.symbols) {
      expect(entry.computed).toEqual({ finite: 12, missing: [] });
      expect(entry.before).toEqual({ equal: 0, different: [], maxAbsDiff: 0, toWrite: 12 });
      expect(entry.scoreRows?.rows).toBe(3);
      expect(entry.scoreRows?.equal).toBe(3);
      expect(entry.scoreRows?.different).toEqual([]);
      expect(entry.scoreRows?.maxAbsDiff).toBeLessThan(1e-9);
      expect(entry.venueCalls).toBe(1);
      expect(entry.barsFetched).toBe(51);
      expect(entry.ready).toBe(true);
      expect('count' in entry).toBe(entry.kind === 'trend');
    }
    expect(store.inserts).toEqual([]);
    expect(report.totals).toMatchObject({ coinsFailed: 0, coinsNotReady: 0, mismatches: 0 });
    expect(exitCode).toBe(SEED_EXIT_OK);

    // The default is the kind trend alone, through the same pass when it is there.
    const single = kindDeps({ BTCUSDT: BARS }, makeStore(), threeRows);
    const one = await runSeed({ mode: 'check', symbols: ['BTCUSDT'], ...OPT }, single.deps);
    expect(single.calls).toEqual([{ symbol: 'BTCUSDT', kinds: ['trend'] }]);
    expect(one.report.kinds).toEqual(['trend']);
    expect(one.report.symbols.map((r) => r.kind)).toEqual(['trend']);
  });

  it('K2. write mode writes each kind under its own key with its own values, kind after kind and oldest first, and a second run writes nothing', async () => {
    const store = makeStore();
    const { deps } = kindDeps({ BTCUSDT: BARS }, store, threeRows);
    const options: SeedOptions = { mode: 'write', symbols: ['BTCUSDT'], kinds: ['price4', 'momentum', 'supertrend'], ...OPT };
    const { report, exitCode } = await runSeed(options, deps);

    expect(store.inserts).toHaveLength(36);
    expect(store.inserts.map((r) => r.kind)).toEqual([
      ...Array(12).fill('price4'),
      ...Array(12).fill('momentum'),
      ...Array(12).fill('supertrend'),
    ]);
    for (const kind of ['price4', 'momentum', 'supertrend'] as const) {
      const rows = store.inserts.filter((r) => r.kind === kind);
      expect(rows.map((r) => r.barT)).toEqual(Array.from({ length: 12 }, (_, i) => FROM + i * BAR));
      expect(rows.every((r) => r.value === kv(kind, r.barT, 'BTCUSDT'))).toBe(true);
      expect(rows.every((r) => r.source === 'seed' && r.candles === WINDOW && r.createdAt === NOW_20M)).toBe(true);
    }
    expect(new Set(store.inserts.filter((r) => r.kind === 'supertrend').map((r) => r.value))).toEqual(new Set([1, -1]));
    expect(store.records.some((r) => r.kind === 'trend')).toBe(false);
    for (const entry of report.symbols) {
      expect(entry.written).toEqual({ inserted: 12, existed: 0 });
      expect(entry.after).toMatchObject({ equal: 12, different: [], toWrite: 0 });
      expect('count' in entry).toBe(false);
    }
    expect(exitCode).toBe(SEED_EXIT_OK);

    const again = await runSeed(options, deps);
    expect(store.inserts).toHaveLength(36);
    expect(again.report.symbols.map((r) => r.written)).toEqual(Array(3).fill({ inserted: 0, existed: 0 }));
    expect(again.exitCode).toBe(SEED_EXIT_OK);
  });

  it('K3. the evidence is judged per kind: a stored score row whose momentum differs stops the momentum writes of that coin only, and a stored reading of one kind is not taken for another', async () => {
    const store = makeStore();
    const rows = (q: { symbol: string; toBarT: number }) => {
      const list = threeRows(q);
      list[1] = {
        ...list[1],
        components: list[1].components.map((c) => (c.category === 'momentum' ? { ...c, score: c.score + 0.5 } : c)),
      };
      return list;
    };
    // A stored price4 reading that equals the computed TREND of that bar, not its price4: it must be
    // compared with the price4 and found different.
    store.records.push({ ...storedRow('BTCUSDT', FROM, kv('trend', FROM, 'BTCUSDT')), kind: 'price4' });
    const { deps } = kindDeps({ BTCUSDT: BARS }, store, rows);
    const { report, exitCode } = await runSeed(
      { mode: 'write', symbols: ['BTCUSDT'], kinds: ['trend', 'price4', 'momentum'], ...OPT },
      deps
    );
    const [trend, price4, momentum] = report.symbols;

    // The momentum change moved that row's price4 by 2/7 * 0.5 as well: both kinds are stopped, trend is not.
    expect(trend.scoreRows).toMatchObject({ rows: 3, equal: 3, different: [] });
    expect(trend.written).toEqual({ inserted: 12, existed: 0 });
    expect(trend.ready).toBe(true);

    expect(momentum.scoreRows?.different).toEqual([
      {
        barT: LAST - BAR,
        engineVersion: 3,
        stored: kv('momentum', LAST - BAR, 'BTCUSDT') + 0.5,
        computed: kv('momentum', LAST - BAR, 'BTCUSDT'),
      },
    ]);
    expect(momentum.writeSkipped).toBe('stored score rows differ from the computed readings');
    expect(momentum.written).toEqual({ inserted: 0, existed: 0 });
    expect(momentum.ready).toBe(false);

    expect(price4.before?.different).toEqual([
      { barT: FROM, stored: kv('trend', FROM, 'BTCUSDT'), computed: kv('price4', FROM, 'BTCUSDT') },
    ]);
    expect(price4.writeSkipped).toBe('stored readings differ from the computed ones');
    expect(price4.scoreRows?.different).toHaveLength(1);
    expect(price4.scoreRows?.maxAbsDiff).toBeCloseTo(1 / 7, 9);

    expect(store.inserts.every((r) => r.kind === 'trend')).toBe(true);
    expect(store.inserts).toHaveLength(12);
    expect(report.totals.mismatches).toBe(3);
    expect(exitCode).toBe(SEED_EXIT_FAILED);
  });

  it('K4. the SuperTrend direction needs stored rows that carry one: rows without a direction are no evidence, fewer than three are too few, three equal ones pass, and a different one is a mismatch', async () => {
    expect(SEED_MIN_DIRECTION_ROWS).toBe(3);
    const run = async (rows: (q: { symbol: string; toBarT: number }) => ScoreRowLite[]) => {
      const store = makeStore();
      const { deps } = kindDeps({ BTCUSDT: BARS }, store, rows);
      const out = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], kinds: ['momentum', 'supertrend'], ...OPT }, deps);
      return { ...out, store, momentum: out.report.symbols[0], direction: out.report.symbols[1] };
    };

    // Five rows from before the direction was stored: evidence for momentum, none for the direction.
    const older = await run((q) =>
      [4, 3, 2, 1, 0].map((k) => {
        const row = scoreRow(q.toBarT - k * BAR, q.symbol);
        delete row.supertrendDir;
        return row;
      })
    );
    expect(older.momentum.scoreRows?.rows).toBe(5);
    expect(older.momentum.written).toEqual({ inserted: 12, existed: 0 });
    expect(older.direction.scoreRows).toStrictEqual({
      rows: 0,
      equal: 0,
      maxAbsDiff: 0,
      different: [],
      candlesNotWindow: [],
      trendRows: 5,
    });
    expect(older.direction.writeSkipped).toBe(
      '0 stored score rows carry a SuperTrend direction, 3 needed to check the computed readings against'
    );
    expect(older.direction.notReady).toEqual([
      '0 stored score rows carry a SuperTrend direction, 3 needed',
      '12 readings not written',
    ]);
    expect(older.store.inserts.some((r) => r.kind === 'supertrend')).toBe(false);
    expect(older.exitCode).toBe(SEED_EXIT_NOT_READY);

    // Two with a direction (and three without the field): still too few.
    const two = await run((q) =>
      [4, 3, 2, 1, 0].map((k) => {
        const row = scoreRow(q.toBarT - k * BAR, q.symbol);
        if (k >= 2) {
          delete row.supertrendDir;
        }
        return row;
      })
    );
    expect(two.direction.scoreRows?.rows).toBe(2);
    expect(two.direction.notReady).toEqual([
      '2 stored score rows carry a SuperTrend direction, 3 needed',
      '12 readings not written',
    ]);
    expect(two.store.inserts.some((r) => r.kind === 'supertrend')).toBe(false);
    expect(two.exitCode).toBe(SEED_EXIT_NOT_READY);

    // Three that agree.
    const three = await run(threeRows);
    expect(three.direction.scoreRows).toMatchObject({ rows: 3, equal: 3, different: [] });
    expect(three.direction.written).toEqual({ inserted: 12, existed: 0 });
    expect(three.direction.ready).toBe(true);
    expect(three.exitCode).toBe(SEED_EXIT_OK);

    // One of three says the other direction.
    const flipped = await run((q) => {
      const list = threeRows(q);
      list[2] = { ...list[2], supertrendDir: -kv('supertrend', q.toBarT, q.symbol) };
      return list;
    });
    expect(flipped.direction.scoreRows?.different).toEqual([
      {
        barT: LAST,
        engineVersion: 3,
        stored: -kv('supertrend', LAST, 'BTCUSDT'),
        computed: kv('supertrend', LAST, 'BTCUSDT'),
      },
    ]);
    expect(flipped.direction.writeSkipped).toBe('stored score rows differ from the computed readings');
    expect(flipped.store.inserts.some((r) => r.kind === 'supertrend')).toBe(false);
    expect(flipped.momentum.written).toEqual({ inserted: 12, existed: 0 });
    expect(flipped.exitCode).toBe(SEED_EXIT_FAILED);

    // A row that HAS the field and holds null is evidence, not a row to skip: it differs from the computed direction.
    const storedNull = await run((q) => {
      const list = threeRows(q);
      list[0] = { ...list[0], supertrendDir: null };
      return list;
    });
    expect(storedNull.direction.scoreRows?.rows).toBe(3);
    expect(storedNull.direction.scoreRows?.equal).toBe(2);
    expect(storedNull.direction.scoreRows?.different).toEqual([
      { barT: LAST - 2 * BAR, engineVersion: 3, stored: null, computed: kv('supertrend', LAST - 2 * BAR, 'BTCUSDT') },
    ]);
    expect(storedNull.direction.writeSkipped).toBe('stored score rows differ from the computed readings');
    expect(storedNull.store.inserts.some((r) => r.kind === 'supertrend')).toBe(false);
    expect(storedNull.exitCode).toBe(SEED_EXIT_FAILED);
  });

  it('K8. the window check of the kind supertrend: the trend of the same pass is compared with the trend of every stored score row, with or without a direction, so a seed that scored another window is stopped although its directions agree. A direction-only run computes the trend with it and writes only directions', async () => {
    // Directions agree on all three rows, the trend of an older row without a direction does not.
    const rows = (q: { symbol: string; toBarT: number }) => {
      const old = scoreRow(q.toBarT - 3 * BAR, q.symbol);
      delete old.supertrendDir;
      old.components = old.components.map((c) => (c.category === 'trend' ? { ...c, score: c.score + 0.25 } : c));
      return [old, ...threeRows(q)];
    };
    const store = makeStore();
    const made = kindDeps({ BTCUSDT: BARS }, store, rows);
    const out = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], kinds: ['supertrend'], ...OPT }, made.deps);

    // The pass was asked for the trend too, and the report holds the one kind asked.
    expect(made.calls).toEqual([{ symbol: 'BTCUSDT', kinds: ['supertrend', 'trend'] }]);
    expect(out.report.kinds).toEqual(['supertrend']);
    expect(out.report.symbols.map((r) => r.kind)).toEqual(['supertrend']);
    const entry = out.report.symbols[0];
    expect(entry.scoreRows?.rows).toBe(3);
    expect(entry.scoreRows?.equal).toBe(3);
    expect(entry.scoreRows?.trendRows).toBe(4);
    expect(entry.scoreRows?.different).toEqual([
      {
        barT: LAST - 3 * BAR,
        engineVersion: 3,
        stored: kv('trend', LAST - 3 * BAR, 'BTCUSDT') + 0.25,
        computed: kv('trend', LAST - 3 * BAR, 'BTCUSDT'),
        reading: 'trend',
      },
    ]);
    expect(entry.writeSkipped).toBe('stored score rows differ from the computed readings');
    expect(entry.ready).toBe(false);
    expect(store.inserts).toEqual([]);
    expect(out.report.totals.mismatches).toBe(1);
    expect(out.exitCode).toBe(SEED_EXIT_FAILED);

    // A stored row without a trend score fails the window check as well.
    const noTrend = kindDeps({ BTCUSDT: BARS }, makeStore(), (q) => {
      const list = threeRows(q);
      list[1] = { ...list[1], components: list[1].components.filter((c) => c.category !== 'trend') };
      return list;
    });
    const noTrendRun = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], kinds: ['supertrend'], ...OPT }, noTrend.deps);
    expect(noTrendRun.report.symbols[0].scoreRows?.different).toEqual([
      { barT: LAST - BAR, engineVersion: 3, stored: null, computed: kv('trend', LAST - BAR, 'BTCUSDT'), reading: 'trend' },
    ]);
    expect(noTrendRun.exitCode).toBe(SEED_EXIT_FAILED);

    // Clean rows: the directions are written, and no trend reading is (it was computed to compare).
    const cleanStore = makeStore();
    const clean = kindDeps({ BTCUSDT: BARS }, cleanStore, threeRows);
    const cleanRun = await runSeed({ mode: 'write', symbols: ['BTCUSDT'], kinds: ['supertrend'], ...OPT }, clean.deps);
    expect(cleanRun.exitCode).toBe(SEED_EXIT_OK);
    expect(cleanRun.report.symbols[0].scoreRows).toMatchObject({ rows: 3, equal: 3, different: [], trendRows: 3 });
    expect(cleanStore.inserts).toHaveLength(12);
    expect(cleanStore.inserts.every((r) => r.kind === 'supertrend')).toBe(true);

    // With the trend asked as well, the pass is asked once for each kind, in the order given.
    const both = kindDeps({ BTCUSDT: BARS }, makeStore(), threeRows);
    await runSeed({ mode: 'check', symbols: ['BTCUSDT'], kinds: ['supertrend', 'trend'], ...OPT }, both.deps);
    expect(both.calls).toEqual([{ symbol: 'BTCUSDT', kinds: ['supertrend', 'trend'] }]);
    const without = kindDeps({ BTCUSDT: BARS }, makeStore(), threeRows);
    await runSeed({ mode: 'check', symbols: ['BTCUSDT'], kinds: ['price4', 'momentum'], ...OPT }, without.deps);
    expect(without.calls).toEqual([{ symbol: 'BTCUSDT', kinds: ['price4', 'momentum'] }]);
  });

  it('K5. options that cannot run are refused before any venue call: a kind other than trend without the one-pass dependency, an empty list, a kind twice, an unknown kind', async () => {
    const plain = makeDeps({ BTCUSDT: BARS }, makeStore());
    await expect(
      runSeed({ mode: 'check', symbols: ['BTCUSDT'], kinds: ['price4'], ...OPT }, plain.deps)
    ).rejects.toThrow(RangeError);
    await expect(
      runSeed({ mode: 'check', symbols: ['BTCUSDT'], kinds: ['trend', 'momentum'], ...OPT }, plain.deps)
    ).rejects.toThrow(RangeError);
    const withPass = kindDeps({ BTCUSDT: BARS }, makeStore(), threeRows);
    for (const kinds of [[], ['trend', 'trend'], ['volume'], ['trend', 'volume']]) {
      await expect(
        runSeed({ mode: 'check', symbols: ['BTCUSDT'], kinds: kinds as ReadingKind[], ...OPT }, withPass.deps)
      ).rejects.toThrow(RangeError);
    }
    expect(plain.fetchCalls).toEqual([]);
    expect(withPass.fetchCalls).toEqual([]);
    expect(withPass.calls).toEqual([]);
  });

  it('K6. a failure inside one kind keeps the kinds done before it, marks that kind and the ones after it failed, and the next coin is done in full. A rate limit leaves one entry per kind for every coin not asked', async () => {
    const store = makeStore();
    let n = 0;
    const insertReading: SeedDeps['insertReading'] = async (rec) => {
      n += 1;
      // The 16th write: BTC's fourth momentum reading (12 price4 readings went before).
      if (n === 16) {
        throw new Error('db down');
      }
      return store.insertReading(rec);
    };
    const { deps } = kindDeps({ BTCUSDT: BARS, ETHUSDT: BARS }, store, threeRows, { insertReading });
    const { report, exitCode } = await runSeed(
      { mode: 'write', symbols: ['BTCUSDT', 'ETHUSDT'], kinds: ['price4', 'momentum', 'supertrend'], ...OPT },
      deps
    );
    expect(report.symbols.map((r) => `${r.symbol} ${r.kind} ${r.error ?? 'ok'}`)).toEqual([
      'BTCUSDT price4 ok',
      'BTCUSDT momentum db down',
      'BTCUSDT supertrend db down',
      'ETHUSDT price4 ok',
      'ETHUSDT momentum ok',
      'ETHUSDT supertrend ok',
    ]);
    expect(report.symbols[0]).toMatchObject({ written: { inserted: 12, existed: 0 }, ready: true });
    expect(report.symbols[1]).toMatchObject({ venueCalls: 1, before: { toWrite: 12 }, written: { inserted: 3, existed: 0 } });
    expect(report.symbols[2]).toEqual({
      symbol: 'BTCUSDT',
      kind: 'supertrend',
      venueCalls: 1,
      fromBarT: FROM,
      lastBarT: LAST,
      barsFetched: 51,
      oldestBarT: BARS[0].timestamp,
      error: 'db down',
    });
    expect(store.records.filter((r) => r.symbol === 'BTCUSDT').map((r) => r.kind)).toEqual([
      ...Array(12).fill('price4'),
      ...Array(3).fill('momentum'),
    ]);
    expect(store.records.filter((r) => r.symbol === 'ETHUSDT')).toHaveLength(36);
    expect(report.totals).toMatchObject({ coinsFailed: 2, coinsNotReady: 0 });
    expect(exitCode).toBe(SEED_EXIT_FAILED);

    const limited = kindDeps({ BTCUSDT: BARS, ETHUSDT: BARS, SOLUSDT: BARS }, makeStore(), threeRows);
    const fetchOhlcv: SeedDeps['fetchOhlcv'] = async (symbol, ...rest) => {
      if (symbol === 'ETHUSDT') {
        throw Object.assign(new Error('HTTP 429'), { status: 429 });
      }
      return limited.deps.fetchOhlcv(symbol, ...rest);
    };
    const out = await runSeed(
      { mode: 'check', symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], kinds: ['price4', 'momentum'], ...OPT },
      { ...limited.deps, fetchOhlcv }
    );
    expect(out.report.rateLimited).toBe(true);
    expect(out.report.symbols.map((r) => `${r.symbol} ${r.kind} ${r.error ?? 'ok'}`)).toEqual([
      'BTCUSDT price4 ok',
      'BTCUSDT momentum ok',
      'ETHUSDT price4 HTTP 429',
      'ETHUSDT momentum HTTP 429',
      `SOLUSDT price4 ${SEED_NOT_ASKED}`,
      `SOLUSDT momentum ${SEED_NOT_ASKED}`,
    ]);
    expect(out.report.symbols[2]).toStrictEqual({ symbol: 'ETHUSDT', kind: 'price4', error: 'HTTP 429' });
    expect(limited.fetchCalls.map((c) => c.symbol)).toEqual(['BTCUSDT']);
  });

  it('K7. production: the one pass gives for every kind the reading of the real score row of each bar, and its trend series is the series the trend-only path computes', () => {
    // 520 deterministic bars with moving prices and a taker volume, as the venue's klines have.
    let seed = 20261118;
    const rand = () => {
      seed = (seed * 1664525 + 1013904223) % 4294967296;
      return seed / 4294967296;
    };
    const bars: OHLCV[] = [];
    let price = 100;
    for (let i = 0; i < 520; i++) {
      const open = price;
      const close = Math.max(10, open + (rand() - 0.48) * 4);
      const volume = 1000 + rand() * 500;
      bars.push({
        timestamp: (1000 + i) * BAR,
        open,
        high: Math.max(open, close) + rand() * 2 + 0.1,
        low: Math.max(1, Math.min(open, close) - (rand() * 2 + 0.1)),
        close,
        volume,
        takerBuyVolume: volume * (0.4 + rand() * 0.2),
      });
      price = close;
    }
    const from = bars[510].timestamp;
    const to = bars[519].timestamp;
    const deps = productionSeedDeps();
    expect(deps.window).toBe(500);
    const byKind = deps.kindReadings!(bars, from, to, 'BTCUSDT', READING_KINDS);
    expect(Object.keys(byKind).sort()).toEqual([...READING_KINDS].sort());
    expect(byKind.trend).toEqual(deps.readings(bars, from, to, 'BTCUSDT'));
    for (const kind of READING_KINDS) {
      const list = byKind[kind]!;
      expect(list).toHaveLength(10);
      list.forEach((reading, i) => {
        const expected = kindReadingOf(kind, readingRowAt(bars, from + i * BAR, 'BTCUSDT'));
        expect(reading).toEqual(expected);
        expect(reading.ok).toBe(true);
      });
    }
    expect(new Set(byKind.supertrend!.map((r) => (r.ok ? r.value : 0))).size).toBeGreaterThanOrEqual(1);
    expect(byKind.supertrend!.every((r) => r.ok && (r.value === 1 || r.value === -1))).toBe(true);
    // Only the kinds asked are computed.
    expect(Object.keys(deps.kindReadings!(bars, from, to, 'BTCUSDT', ['momentum']))).toEqual(['momentum']);
  });
});
