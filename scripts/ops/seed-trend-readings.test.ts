import { describe, expect, it } from 'vitest';
import type { OHLCV } from '@/types/market';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { P1A_TAIL_PARAMS, countTailSignals } from '@/lib/trader/seed-plan';
import type { TrendReading } from '@/lib/trader/trend-readings';
import type { TraderReadingRecord } from '@/lib/trader/types';
import {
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
    expect(parseSeedArgs(['--check'])).toEqual({ mode: 'check', bars: 2160, countBars: 1080, symbols: SIGNAL_SYMBOLS });
    expect(parseSeedArgs(['--write', '--bars', '1080', '--symbols', 'BTCUSDT,ETHUSDT'])).toEqual({
      mode: 'write',
      bars: 1080,
      countBars: 1080,
      symbols: ['BTCUSDT', 'ETHUSDT'],
    });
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
    expect(report.symbols[0]).toEqual({ symbol: 'BTCUSDT', error: 'n'.repeat(300) });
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
      expect(report.symbols[1]).toEqual({ symbol: 'ETHUSDT', error: `Binance futures /fapi/v1/klines failed: HTTP ${status}` });
      expect(report.symbols[2]).toEqual({ symbol: 'SOLUSDT', error: SEED_NOT_ASKED });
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
