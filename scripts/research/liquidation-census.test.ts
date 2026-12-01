// @vitest-environment node
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { gzipSync } from 'node:zlib';

import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  BURST_GAP_MS,
  Census,
  DAY_MS,
  MINUTE_MS,
  SIGNAL_COINS,
  capStats,
  classify,
  formBursts,
  gapReasonClass,
  main,
  notionalUsd,
  parseArgs,
  parseGapRow,
  parseLiqRow,
  quantile,
  quantileSet,
  utcDay,
  utcMonth,
  type GapRow,
  type LiqRow,
} from './liquidation-census';

const REAL_EVENT_LINE =
  '{"_id":{"$oid":"6ac6ecebb4d762abbadf17f8"},"filledAccumulatedQty":917,"side":"SELL","tradeTime":1.791421671197E+12,"symbol":"SANDUSDT","avgPrice":0.07691,"eventTime":1.791421672205E+12,"lastFilledQty":917,"orderType":"LIMIT","origQty":917,"pair":"SANDUSDT","price":0.07621,"receivedAt":1.791421672819E+12,"status":"FILLED","symbolType":1,"timeInForce":"IOC"}';

const REAL_GAP_LINE =
  '{"_id":{"$oid":"6ac6eed833567d477e4d589f"},"start":1.791422167969E+12,"end":1.791422179586E+12,"reason":"shutdown (SIGTERM)"}';

const row = (o: Partial<LiqRow> & { symbol: string; tradeTime: number }): LiqRow => ({
  side: 'SELL',
  status: 'FILLED',
  orderType: 'LIMIT',
  timeInForce: 'IOC',
  avgPrice: 2,
  filledAccumulatedQty: 50,
  eventTime: o.tradeTime + 1000,
  receivedAt: o.tradeTime + 1100,
  symbolType: 1,
  ...o,
});

const T0 = Date.UTC(2026, 9, 12, 10, 0, 0);

describe('parseLiqRow', () => {
  it('parses a real mongoexport event line and rejects invalid inputs', () => {
    const parsed = JSON.parse(REAL_EVENT_LINE) as Record<string, unknown>;
    expect(parseLiqRow(parsed)).toEqual({
      symbol: 'SANDUSDT',
      side: 'SELL',
      status: 'FILLED',
      orderType: 'LIMIT',
      timeInForce: 'IOC',
      avgPrice: 0.07691,
      filledAccumulatedQty: 917,
      tradeTime: 1791421671197,
      eventTime: 1791421672205,
      receivedAt: 1791421672819,
      symbolType: 1,
    });

    expect(parseLiqRow(null)).toBeNull();
    expect(parseLiqRow([])).toBeNull();
    expect(parseLiqRow({})).toBeNull();
    expect(parseLiqRow({ ...parsed, side: 'HOLD' })).toBeNull();
    expect(parseLiqRow({ ...parsed, avgPrice: '1' })).toBeNull();
    expect(parseLiqRow({ ...parsed, tradeTime: 0 })).toBeNull();
    expect(parseLiqRow({ ...parsed, filledAccumulatedQty: -1 })).toBeNull();
    expect(parseLiqRow({ ...parsed, symbol: '' })).toBeNull();

    const withoutReceived = { ...parsed };
    delete withoutReceived.receivedAt;
    expect(parseLiqRow(withoutReceived)).toBeNull();

    const withoutSymbolType = { ...parsed };
    delete withoutSymbolType.symbolType;
    expect(parseLiqRow(withoutSymbolType)?.symbolType).toBeNull();
  });
});

describe('parseGapRow', () => {
  it('parses a real gap line, handles missing/null end, and rejects invalid rows', () => {
    const parsed = JSON.parse(REAL_GAP_LINE) as Record<string, unknown>;
    expect(parseGapRow(parsed)).toEqual({
      start: 1791422167969,
      end: 1791422179586,
      reason: 'shutdown (SIGTERM)',
    });
    expect(parseGapRow({ start: 100, end: null, reason: 'closed' })).toEqual({
      start: 100,
      end: null,
      reason: 'closed',
    });
    expect(parseGapRow({ start: 100, reason: 'closed' })).toEqual({
      start: 100,
      end: null,
      reason: 'closed',
    });
    expect(parseGapRow({ end: 5, reason: 'x' })).toBeNull();
    expect(parseGapRow({ start: 1 })).toBeNull();
  });
});

describe('classify and notionalUsd', () => {
  it('classifies symbols by symbolType and suffix', () => {
    expect(classify('BTCUSDT', 1)).toBe('usdt');
    expect(classify('BTCUSDT', null)).toBe('usdt');
    expect(classify('FILUSDC', 1)).toBe('usdc');
    expect(classify('FILUSD_PERP', 2)).toBe('coin_m');
    expect(classify('BTCUSDT', 2)).toBe('coin_m');
    expect(classify('BTCUSD_PERP', 1)).toBe('other');
  });

  it('computes notionalUsd', () => {
    expect(notionalUsd(row({ symbol: 'BTCUSDT', tradeTime: T0, avgPrice: 50_000, filledAccumulatedQty: 2 }))).toBe(
      100_000
    );
  });
});

describe('quantile and quantileSet', () => {
  it('computes linear interpolated quantiles and does not mutate input', () => {
    expect(quantile([10, 20, 30, 40], 0.5)).toBe(25);
    expect(quantile([10, 20, 30, 40], 0)).toBe(10);
    expect(quantile([10, 20, 30, 40], 1)).toBe(40);
    expect(quantile([7], 0.9)).toBe(7);
    expect(quantile([], 0.5)).toBeNull();

    const input = [40, 10, 30, 20];
    const qs = quantileSet(input);
    expect(input).toEqual([40, 10, 30, 20]);
    expect(qs.n).toBe(4);
    expect(qs.min).toBe(10);
    expect(qs.max).toBe(40);
    expect(qs.q.p10).toBeCloseTo(13, 10);
    expect(qs.q.p25).toBeCloseTo(17.5, 10);
    expect(qs.q.p50).toBeCloseTo(25, 10);
    expect(qs.q.p75).toBeCloseTo(32.5, 10);
    expect(qs.q.p90).toBeCloseTo(37, 10);
    expect(qs.q.p99).toBeCloseTo(39.7, 10);

    expect(quantileSet([])).toEqual({
      n: 0,
      min: null,
      max: null,
      q: { p10: null, p25: null, p50: null, p75: null, p90: null, p99: null },
    });
  });
});

describe('utcDay, utcMonth, gapReasonClass', () => {
  it('formats UTC day and month boundaries', () => {
    const endOfDay = Date.UTC(2026, 9, 12, 23, 59, 59, 999);
    expect(utcDay(endOfDay)).toBe('2026-10-12');
    expect(utcDay(endOfDay + 1)).toBe('2026-10-13');
    expect(utcMonth(Date.UTC(2026, 10, 1))).toBe('2026-11');
  });

  it('classifies gap reasons', () => {
    expect(gapReasonClass('closed 1006')).toBe('closed');
    expect(gapReasonClass('stale: no message for 61 s')).toBe('stale');
    expect(gapReasonClass('shutdown (SIGTERM)')).toBe('shutdown');
    expect(gapReasonClass('process-start')).toBe('process-start');
    expect(gapReasonClass('connect-timeout')).toBe('connect-timeout');
    expect(gapReasonClass('weird')).toBe('other');
  });
});

describe('formBursts', () => {
  it('merges active minutes separated by at most gapMs regardless of map insertion order', () => {
    const map = new Map<number, { rows: number; usd: number }>([
      [T0 + 11 * MINUTE_MS, { rows: 4, usd: 900 }],
      [T0, { rows: 2, usd: 100 }],
      [T0 + 5 * MINUTE_MS, { rows: 1, usd: 50 }],
    ]);
    expect(formBursts('X', 'SELL', map, BURST_GAP_MS)).toEqual([
      {
        symbol: 'X',
        side: 'SELL',
        startMs: T0,
        endMs: T0 + 6 * MINUTE_MS,
        minutes: 6,
        rows: 3,
        usd: 150,
      },
      {
        symbol: 'X',
        side: 'SELL',
        startMs: T0 + 11 * MINUTE_MS,
        endMs: T0 + 12 * MINUTE_MS,
        minutes: 1,
        rows: 4,
        usd: 900,
      },
    ]);
    expect(formBursts('X', 'SELL', new Map(), BURST_GAP_MS)).toEqual([]);
  });
});

describe('capStats', () => {
  it('counts cap-spaced, faster, and longest consecutive cap-spaced run', () => {
    expect(capStats([0, 1000, 2000, 2500, 3600, 4600, 5600, 20000])).toEqual({
      events: 8,
      capSpaced: 5,
      faster: 1,
      longestRun: 3,
    });
    expect(capStats([5])).toEqual({
      events: 1,
      capSpaced: 0,
      faster: 0,
      longestRun: 0,
    });
    // Boundary checks: 999 is faster, 1000 and 1100 count, 1101 does not.
    expect(capStats([0, 999, 1999, 3099, 4200])).toEqual({
      events: 5,
      capSpaced: 2,
      faster: 1,
      longestRun: 2,
    });
    expect(capStats([0, 999, 1998, 3099])).toEqual({
      events: 4,
      capSpaced: 0,
      faster: 2,
      longestRun: 0,
    });
  });
});

describe('Census', () => {
  it('aggregates an end-to-end mixed sequence accurately', () => {
    const census = new Census();
    census.add(row({ symbol: 'BTCUSDT', tradeTime: T0, avgPrice: 100_000, filledAccumulatedQty: 1 }));
    census.add(row({ symbol: 'BTCUSDT', tradeTime: T0 + 1000, avgPrice: 100_000, filledAccumulatedQty: 0.5, side: 'BUY' }));
    census.add(row({ symbol: 'BTCUSDT', tradeTime: T0 + 2000, avgPrice: 100_000, filledAccumulatedQty: 0.2 }));
    census.add(row({ symbol: 'BTCUSDT', tradeTime: T0 + 61_000, avgPrice: 100_000, filledAccumulatedQty: 0.3 }));
    census.add(
      row({ symbol: 'DOGEUSDT', tradeTime: T0 + DAY_MS + 30 * MINUTE_MS, avgPrice: 0.5, filledAccumulatedQty: 1000 })
    );
    census.add(row({ symbol: 'BTCUSDT', tradeTime: T0 + 3000, status: 'NEW', filledAccumulatedQty: 0 }));
    census.add(row({ symbol: 'FILUSDC', tradeTime: T0 + 4000 }));
    census.add(row({ symbol: 'FILUSD_PERP', tradeTime: T0 + 5000, symbolType: 2 }));
    census.addInvalid();
    census.addInvalid();

    const gaps = [
      { start: T0 - 10_000, end: T0 + 20_000, reason: 'closed 1006' },
      { start: T0 + 3_600_000, end: T0 + 3_660_000, reason: 'shutdown (SIGTERM)' },
      { start: T0 + DAY_MS + 29 * MINUTE_MS, end: null, reason: 'stale: no message for 61 s' },
    ];
    const report = census.finish(gaps, ['a.gz']);

    expect(report.input).toEqual({
      files: ['a.gz'],
      rows: 8,
      invalidRows: 2,
      duplicateRows: 0,
      firstTradeTime: new Date(T0).toISOString(),
      lastTradeTime: new Date(T0 + DAY_MS + 30 * MINUTE_MS).toISOString(),
      spanDays: 1.02,
    });
    expect(report.classes).toEqual({ coin_m: 1, other: 0, usdc: 1, usdt: 6 });
    expect(report.statuses).toEqual({ FILLED: 7, NEW: 1 });
    expect(report.orderTypes).toEqual({ 'LIMIT/IOC': 8 });
    expect(report.judged).toEqual({
      rows: 5,
      usd: 200500,
      sellRows: 4,
      sellUsd: 150500,
      buyRows: 1,
      buyUsd: 50000,
      symbols: 2,
    });

    const spanMs = DAY_MS + 30 * MINUTE_MS;
    expect(report.coverage.gaps).toBe(3);
    expect(report.coverage.openGaps).toBe(1);
    expect(report.coverage.invalidGapRows).toBe(0);
    expect(report.coverage.gapMs).toBe(140000);
    expect(report.coverage.spanMs).toBe(spanMs);
    expect(report.coverage.coveredShare).toBeCloseTo(1 - 140000 / spanMs, 6);
    expect(report.coverage.byReason).toEqual({
      closed: { gaps: 1, ms: 20000 },
      shutdown: { gaps: 1, ms: 60000 },
      stale: { gaps: 1, ms: 60000 },
    });
    expect(report.coverage.gapFile).toBe(true);
    // Lengths inside the span: the open gap counts up to the last row, the first gap from the first row.
    expect(report.coverage.longest).toEqual([
      { start: new Date(T0 + 3_600_000).toISOString(), minutes: 1, reason: 'shutdown (SIGTERM)', open: false },
      { start: new Date(T0 + DAY_MS + 29 * MINUTE_MS).toISOString(), minutes: 1, reason: 'stale: no message for 61 s', open: true },
      { start: new Date(T0).toISOString(), minutes: 0.33, reason: 'closed 1006', open: false },
    ]);

    expect(report.daily).toEqual([
      { day: '2026-10-12', rows: 4, usd: 200000, sellUsd: 150000, buyUsd: 50000, symbols: 1 },
      { day: '2026-10-13', rows: 1, usd: 500, sellUsd: 500, buyUsd: 0, symbols: 1 },
    ]);

    expect(report.sizes.atLeast10k).toBe(4);
    expect(report.sizes.atLeast100k).toBe(1);
    expect(report.sizes.atLeast1m).toBe(0);
    expect(report.sizes.usd.n).toBe(5);
    expect(report.sizes.usd.max).toBe(100000);
    expect(report.sizes.usd.q.p50).toBe(30000);

    expect(report.topSymbols).toEqual([
      { symbol: 'BTCUSDT', rows: 4, usd: 200000, sellShareUsd: 0.75 },
      { symbol: 'DOGEUSDT', rows: 1, usd: 500, sellShareUsd: 1 },
    ]);
    expect(report.top10UsdShare).toBe(1);

    expect(report.signalCoins).toHaveLength(SIGNAL_COINS.length);
    expect(report.signalCoins.map((c) => c.symbol)).toEqual([...SIGNAL_COINS]);
    expect(report.signalCoins[0]).toEqual({
      symbol: 'BTCUSDT',
      rows: 4,
      usd: 200000,
      medianUsd: 40000,
      p90Usd: 85000,
      maxUsd: 100000,
    });
    expect(report.signalCoins[1]).toEqual({
      symbol: 'ETHUSDT',
      rows: 0,
      usd: 0,
      medianUsd: null,
      p90Usd: null,
      maxUsd: null,
    });
    const dogeCoin = report.signalCoins.find((c) => c.symbol === 'DOGEUSDT');
    expect(dogeCoin?.rows).toBe(1);
    expect(dogeCoin?.usd).toBe(500);

    expect(report.hours).toHaveLength(24);
    expect(report.hours[10]).toEqual({ hour: 10, rows: 5, usd: 200500 });
    for (let h = 0; h < 24; h++) {
      if (h !== 10) expect(report.hours[h].rows).toBe(0);
    }

    expect(report.weekdays).toHaveLength(7);
    expect(report.weekdays[0]).toEqual({ weekday: 0, rows: 4, usd: 200000 });
    expect(report.weekdays[1]).toEqual({ weekday: 1, rows: 1, usd: 500 });

    expect(report.latency.receivedMinusEvent.n).toBe(8);
    expect(report.latency.receivedMinusEvent.q.p50).toBe(100);
    expect(report.latency.eventMinusTrade.n).toBe(8);
    expect(report.latency.eventMinusTrade.q.p50).toBe(1000);
    expect(report.latency.negativeReceived).toBe(0);
    expect([report.latency.over1s, report.latency.over10s]).toEqual([0, 0]);
    expect(report.latency.byDay).toEqual([
      { day: '2026-10-12', rows: 7, over1s: 0, over10s: 0 },
      { day: '2026-10-13', rows: 1, over1s: 0, over10s: 0 },
    ]);

    expect(report.saturation.events).toBe(6);
    expect(report.saturation.capSpaced).toBe(3);
    expect(report.saturation.faster).toBe(0);
    expect(report.saturation.capSpacedShare).toBe(0.75);
    expect(report.saturation.fasterShare).toBe(0);
    expect(report.saturation.longestRuns[0]).toEqual({ symbol: 'BTCUSDT', longestRun: 3 });

    expect(report.bursts).toHaveLength(3);
    expect(report.bursts[0]).toMatchObject({
      thresholdUsd: 100000,
      bursts: 1,
      sell: 1,
      buy: 0,
      symbols: 1,
      days: 1,
      symbolDays: 1,
      signalCoinBursts: 1,
      byMonth: { '2026-10': 1 },
    });
    expect(report.bursts[0].minutes.q.p50).toBe(2);
    expect(report.bursts[1]).toMatchObject({ thresholdUsd: 1000000, bursts: 0, byMonth: {} });
    expect(report.bursts[2]).toMatchObject({ thresholdUsd: 10000000, bursts: 0, byMonth: {} });

    expect(report.marketMinutes.activeMinutes).toBe(3);
    expect(report.marketMinutes.atLeast1m).toBe(0);
    expect(report.marketMinutes.atLeast10m).toBe(0);
    expect(report.marketMinutes.usd.max).toBe(170000);
  });

  it('requires at least 3 rows for a burst', () => {
    const threeRows = new Census();
    threeRows.add(row({ symbol: 'ETHUSDT', tradeTime: T0, avgPrice: 20_000, filledAccumulatedQty: 2 }));
    threeRows.add(row({ symbol: 'ETHUSDT', tradeTime: T0 + 1000, avgPrice: 20_000, filledAccumulatedQty: 2 }));
    threeRows.add(row({ symbol: 'ETHUSDT', tradeTime: T0 + 2000, avgPrice: 20_000, filledAccumulatedQty: 2 }));
    expect(threeRows.finish([], []).bursts[0].bursts).toBe(1);

    const twoRows = new Census();
    twoRows.add(row({ symbol: 'ETHUSDT', tradeTime: T0, avgPrice: 30_000, filledAccumulatedQty: 2 }));
    twoRows.add(row({ symbol: 'ETHUSDT', tradeTime: T0 + 1000, avgPrice: 30_000, filledAccumulatedQty: 2 }));
    expect(twoRows.finish([], []).bursts[0].bursts).toBe(0);
  });

  it('measures saturation on event times, not trade times', () => {
    const c = new Census();
    // Trades 400 ms apart whose pushes are 1,000 ms apart: the cap is on the pushes.
    c.add(row({ symbol: 'BTCUSDT', tradeTime: T0, eventTime: T0 + 1000 }));
    c.add(row({ symbol: 'BTCUSDT', tradeTime: T0 + 400, eventTime: T0 + 2000 }));
    c.add(row({ symbol: 'BTCUSDT', tradeTime: T0 + 5000, eventTime: T0 + 5900 }));
    const sat = c.finish([], []).saturation;
    expect([sat.events, sat.capSpaced, sat.faster]).toEqual([3, 1, 0]);
    expect(sat.capSpacedShare).toBe(0.5);
  });

  it('counts late rows by day', () => {
    const c = new Census();
    c.add(row({ symbol: 'BTCUSDT', tradeTime: T0, eventTime: T0 + 1000, receivedAt: T0 + 2000 }));
    c.add(row({ symbol: 'BTCUSDT', tradeTime: T0 + 2000, eventTime: T0 + 3000, receivedAt: T0 + 4001 }));
    c.add(row({ symbol: 'FILUSDC', tradeTime: T0 + 3000, eventTime: T0 + 4000, receivedAt: T0 + 14_000 }));
    c.add(row({ symbol: 'ETHUSDT', tradeTime: T0 + DAY_MS, eventTime: T0 + DAY_MS + 1000, receivedAt: T0 + DAY_MS + 11_001 }));
    const latency = c.finish([], []).latency;
    expect([latency.over1s, latency.over10s]).toEqual([3, 1]);
    expect(latency.byDay).toEqual([
      { day: '2026-10-12', rows: 3, over1s: 2, over10s: 0 },
      { day: '2026-10-13', rows: 1, over1s: 1, over10s: 1 },
    ]);
  });

  it('deduplicates event times per symbol in saturation', () => {
    const c = new Census();
    c.add(row({ symbol: 'BTCUSDT', tradeTime: T0 }));
    c.add(row({ symbol: 'BTCUSDT', tradeTime: T0, side: 'BUY' }));
    c.add(row({ symbol: 'BTCUSDT', tradeTime: T0 + 1000 }));
    const sat = c.finish([], []).saturation;
    expect(sat.events).toBe(2);
    expect(sat.capSpaced).toBe(1);
    expect(sat.faster).toBe(0);
  });

  it('handles an empty census', () => {
    const report = new Census().finish([], []);
    expect(report.input.rows).toBe(0);
    expect(report.input.firstTradeTime).toBeNull();
    expect(report.input.spanDays).toBe(0);
    expect(report.coverage.coveredShare).toBeNull();
    expect(report.daily).toEqual([]);
    expect(report.dailySummary.rows.n).toBe(0);
    expect(report.top10UsdShare).toBeNull();
    expect(report.saturation.capSpacedShare).toBeNull();
    expect(report.hours).toHaveLength(24);
    expect(report.signalCoins).toHaveLength(10);
  });
});

describe('Census review cases', () => {
  const sell = (symbol: string, tradeTime: number, usd: number, extra: Partial<LiqRow> = {}): LiqRow =>
    row({ symbol, tradeTime, avgPrice: usd, filledAccumulatedQty: 1, ...extra });

  it('counts a repeated row once', () => {
    const c = new Census();
    c.add(sell('BTCUSDT', T0, 40_000));
    c.add(sell('BTCUSDT', T0 + 1000, 40_000));
    c.add(sell('BTCUSDT', T0 + 1000, 40_000));
    // Same time and quantity on the other side is a different order.
    c.add(sell('BTCUSDT', T0 + 1000, 40_000, { side: 'BUY' }));
    // So is another quantity at the same time, and the same key on another symbol.
    c.add(sell('BTCUSDT', T0 + 1000, 1, { filledAccumulatedQty: 2 }));
    c.add(sell('ETHUSDT', T0 + 1000, 40_000));
    // A repeat is found when other rows came between.
    c.add(sell('BTCUSDT', T0, 40_000));
    const report = c.finish([], []);
    expect([report.input.rows, report.input.duplicateRows]).toEqual([5, 2]);
    expect(report.judged).toMatchObject({ rows: 5, usd: 160002, sellRows: 4, sellUsd: 120002 });
    expect(report.bursts[0].bursts).toBe(0);
    expect(report.latency.receivedMinusEvent.n).toBe(5);
  });

  it('keeps a burst whole across midnight and counts it on its start day', () => {
    const midnight = Date.UTC(2026, 10, 1);
    const c = new Census();
    c.add(sell('BTCUSDT', midnight - 2000, 40_000));
    c.add(sell('BTCUSDT', midnight - 1000, 30_000));
    c.add(sell('BTCUSDT', midnight, 30_000));
    const burst = c.finish([], []).bursts[0];
    // Exactly at the threshold counts.
    expect([burst.bursts, burst.days, burst.symbolDays]).toEqual([1, 1, 1]);
    expect(burst.byMonth).toEqual({ '2026-10': 1 });
    expect(burst.minutes.q.p50).toBe(2);

    // A second burst on the day the first one ends: two start days, one end day.
    for (const at of [10 * 3_600_000, 10 * 3_600_000 + 1000, 10 * 3_600_000 + 2000]) c.add(sell('BTCUSDT', midnight + at, 40_000));
    const two = c.finish([], []).bursts[0];
    expect([two.bursts, two.days, two.symbolDays]).toEqual([2, 2, 2]);
  });

  it('puts hour, weekday, day and late rows on the trade time', () => {
    // Trade on Sunday 23:59:59.500 UTC, pushed on Monday, received two seconds after the push.
    const sunday = Date.UTC(2026, 9, 18, 23, 59, 59, 500);
    const c = new Census();
    c.add(sell('BTCUSDT', sunday, 100, { eventTime: sunday + 1000, receivedAt: sunday + 3000 }));
    const report = c.finish([], []);
    expect(report.hours.filter((h) => h.rows > 0)).toEqual([{ hour: 23, rows: 1, usd: 100 }]);
    expect(report.weekdays.filter((w) => w.rows > 0)).toEqual([{ weekday: 6, rows: 1, usd: 100 }]);
    expect(report.daily).toEqual([{ day: '2026-10-18', rows: 1, usd: 100, sellUsd: 100, buyUsd: 0, symbols: 1 }]);
    expect(report.latency.byDay).toEqual([{ day: '2026-10-18', rows: 1, over1s: 1, over10s: 0 }]);
    expect(report.dailySummary.rows).toMatchObject({ n: 1, min: 1, max: 1 });
  });

  it('includes days without a judged row in the daily list and summary', () => {
    // The days run from the first to the last row, judged or not.
    const edges = new Census();
    edges.add(sell('BTCUSDT', T0, 100, { status: 'NEW' }));
    edges.add(sell('BTCUSDT', T0 + DAY_MS, 100));
    edges.add(sell('BTCUSDT', T0 + 2 * DAY_MS, 100, { status: 'NEW' }));
    expect(edges.finish([], []).daily.map((d) => [d.day, d.rows])).toEqual([['2026-10-12', 0], ['2026-10-13', 1], ['2026-10-14', 0]]);

    const c = new Census();
    c.add(sell('BTCUSDT', T0, 100));
    c.add(sell('BTCUSDT', T0 + DAY_MS, 100, { status: 'NEW' }));
    c.add(sell('BTCUSDT', T0 + 3 * DAY_MS, 300));
    const report = c.finish([], []);
    expect(report.daily.map((d) => [d.day, d.rows, d.usd])).toEqual([
      ['2026-10-12', 1, 100], ['2026-10-13', 0, 0], ['2026-10-14', 0, 0], ['2026-10-15', 1, 300],
    ]);
    expect(report.dailySummary.rows).toMatchObject({ n: 4, min: 0, max: 1 });
    expect(report.dailySummary.rows.q.p50).toBe(0.5);
    expect(report.dailySummary.usd.q.p50).toBe(50);
  });

  it('takes the ten largest symbols for the top ten share', () => {
    const c = new Census();
    // 1,000 to 11,000: the ten largest hold 65,000 of 66,000, the ten smallest 55,000.
    for (let i = 0; i < 11; i++) c.add(sell(`COIN${i}USDT`, T0 + i, 1000 * (i + 1)));
    const report = c.finish([], []);
    expect(report.top10UsdShare).toBe(0.9848);
    expect(report.topSymbols).toHaveLength(11);
    expect(report.topSymbols[0].symbol).toBe('COIN10USDT');
  });

  it('counts market minutes at the thresholds', () => {
    const c = new Census();
    c.add(sell('AUSDT', T0, 600_000));
    c.add(sell('BUSDT', T0 + 30_000, 400_000));
    c.add(sell('AUSDT', T0 + MINUTE_MS, 999_999));
    c.add(sell('AUSDT', T0 + 2 * MINUTE_MS, 10_000_000));
    const market = c.finish([], []).marketMinutes;
    expect([market.activeMinutes, market.atLeast1m, market.atLeast10m]).toEqual([3, 2, 1]);
  });

  it('measures coverage on the union of the gaps inside the span', () => {
    const c = new Census();
    c.add(sell('BTCUSDT', T0, 100));
    c.add(sell('BTCUSDT', T0 + 60 * MINUTE_MS, 100));
    const gaps: GapRow[] = [
      { start: T0, end: T0 + 50 * MINUTE_MS, reason: 'closed 1006' },
      { start: T0 + 10 * MINUTE_MS, end: T0 + 60 * MINUTE_MS, reason: 'stale: x' },
      { start: T0 + 10 * MINUTE_MS, end: T0 + 60 * MINUTE_MS, reason: 'stale: x' },
      { start: T0 - 200 * MINUTE_MS, end: T0 - 80 * MINUTE_MS, reason: 'process-start' },
    ];
    const coverage = c.finish(gaps, []).coverage;
    expect(coverage.gapMs).toBe(60 * MINUTE_MS);
    expect(coverage.coveredShare).toBe(0);
    // The gap that lies wholly before the first row has no length inside the span.
    expect(coverage.longest.map((g) => [g.minutes, g.reason])).toEqual([[50, 'closed 1006'], [50, 'stale: x'], [50, 'stale: x']]);
    expect(coverage.byReason['process-start']).toEqual({ gaps: 1, ms: 0 });

    const open = new Census();
    open.add(sell('BTCUSDT', T0, 100));
    open.add(sell('BTCUSDT', T0 + 60 * MINUTE_MS, 100));
    const openCoverage = open.finish([{ start: T0 + 10 * MINUTE_MS, end: null, reason: 'closed 1006' }], []).coverage;
    expect(openCoverage.longest).toEqual([{ start: new Date(T0 + 10 * MINUTE_MS).toISOString(), minutes: 50, reason: 'closed 1006', open: true }]);
    expect(openCoverage.coveredShare).toBeCloseTo(1 / 6, 6);

    // Rows out of start order that overlap and leave part of the span uncovered: 10 to 40 is 30 minutes, not 40.
    const part = new Census();
    part.add(sell('BTCUSDT', T0, 100));
    part.add(sell('BTCUSDT', T0 + 60 * MINUTE_MS, 100));
    const partCoverage = part.finish([
      { start: T0 + 20 * MINUTE_MS, end: T0 + 40 * MINUTE_MS, reason: 'closed 1006' },
      { start: T0 + 10 * MINUTE_MS, end: T0 + 30 * MINUTE_MS, reason: 'closed 1006' },
    ], []).coverage;
    expect([partCoverage.gapMs, partCoverage.coveredShare]).toEqual([30 * MINUTE_MS, 0.5]);
  });

  it('reports no covered share without a gap file', () => {
    const c = new Census();
    c.add(sell('BTCUSDT', T0, 100));
    c.add(sell('BTCUSDT', T0 + 60 * MINUTE_MS, 100));
    const coverage = c.finish(null, []).coverage;
    expect([coverage.gapFile, coverage.gaps, coverage.coveredShare]).toEqual([false, 0, null]);
    expect(c.finish([], []).coverage.coveredShare).toBe(1);
  });

  it('claims no covered share when a gap row could not be read', () => {
    const c = new Census();
    c.add(sell('BTCUSDT', T0, 100));
    c.add(sell('BTCUSDT', T0 + 60 * MINUTE_MS, 100));
    const coverage = c.finish([], [], 1).coverage;
    expect([coverage.gapFile, coverage.invalidGapRows, coverage.gapMs, coverage.coveredShare]).toEqual([true, 1, 0, null]);
  });

  it('refuses a row with a timestamp in seconds', () => {
    const good = JSON.parse(REAL_EVENT_LINE) as Record<string, unknown>;
    for (const field of ['tradeTime', 'eventTime', 'receivedAt']) {
      expect([field, parseLiqRow({ ...good, [field]: 1_791_421_671 })]).toEqual([field, null]);
    }
  });

  it('rejects a gap row with an unreadable or reversed end', () => {
    expect(parseGapRow({ start: 10, end: 'bad', reason: 'x' })).toBeNull();
    expect(parseGapRow({ start: 10, end: 5, reason: 'x' })).toBeNull();
    expect(parseGapRow({ start: 10, end: 10, reason: 'x' })).toEqual({ start: 10, end: 10, reason: 'x' });
  });

  it('counts trade time gaps under the cap beside the push gaps', () => {
    const c = new Census();
    c.add(sell('BTCUSDT', T0, 100, { eventTime: T0 + 1000 }));
    c.add(sell('BTCUSDT', T0 + 400, 100, { eventTime: T0 + 2000 }));
    c.add(sell('BTCUSDT', T0 + 5000, 100, { eventTime: T0 + 5900 }));
    const sat = c.finish([], []).saturation;
    expect([sat.capSpaced, sat.faster, sat.tradeGapsUnderCap, sat.tradeGapsUnderCapShare]).toEqual([1, 0, 1, 0.5]);

    // Two orders at one trade time are one distinct trade time, not a gap of zero.
    c.add(sell('BTCUSDT', T0 + 400, 100, { side: 'BUY', eventTime: T0 + 2000 }));
    const again = c.finish([], []).saturation;
    expect([again.tradeGapsUnderCap, again.tradeGapsUnderCapShare]).toEqual([1, 0.5]);
  });
});

describe('parseArgs', () => {
  it('parses required flags and rejects invalid invocations', () => {
    expect(parseArgs(['--in', 'd', '--out', 'o'])).toEqual({ in: 'd', out: 'o' });
    for (const bad of [
      [],
      ['--in', 'd'],
      ['--in', 'd', '--out'],
      ['--in', 'd', '--in', 'e', '--out', 'o'],
      ['--in', 'd', '--out', 'o', '--x'],
    ]) {
      expect(() => parseArgs(bad)).toThrow(/^usage:/);
    }
  });
});

describe('main', () => {
  const dirs: string[] = [];

  afterEach(() => {
    vi.restoreAllMocks();
    while (dirs.length > 0) {
      const d = dirs.pop();
      if (d && existsSync(d)) {
        rmSync(d, { recursive: true, force: true });
      }
    }
  });

  it('reads gzipped jsonl files, skips non-event files, and writes deterministic output', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const dir = mkdtempSync(join(tmpdir(), 'liq-census-'));
    dirs.push(dir);
    const inDir = join(dir, 'in');
    mkdirSync(inDir);

    const day1 = [REAL_EVENT_LINE, 'not json', '', '{"symbol":"X"}'].join('\n') + '\n';
    const day2 =
      JSON.stringify({
        symbol: 'BTCUSDT',
        side: 'BUY',
        status: 'FILLED',
        orderType: 'LIMIT',
        timeInForce: 'IOC',
        avgPrice: 5e4,
        filledAccumulatedQty: 1,
        tradeTime: 1.791508071197e12,
        eventTime: 1.791508072197e12,
        receivedAt: 1.791508072297e12,
        symbolType: 1,
      }) + '\n';
    const gapsContent = [REAL_GAP_LINE, '{"reason":"x"}'].join('\n') + '\n';

    writeFileSync(join(inDir, 'events-2026-10-12.jsonl.gz'), gzipSync(day1));
    writeFileSync(join(inDir, 'events-2026-10-13.jsonl.gz'), gzipSync(day2));
    writeFileSync(join(inDir, 'gaps.jsonl.gz'), gzipSync(gapsContent));
    writeFileSync(join(inDir, 'notes.txt'), 'ignore me\n');

    const outPath = join(dir, 'out', 'census.json');
    expect(await main(['--in', inDir, '--out', outPath])).toBe(0);

    const raw1 = readFileSync(outPath, 'utf8');
    expect(raw1.endsWith('\n')).toBe(true);
    expect(readdirSync(join(dir, 'out')).some((f) => f.includes('.tmp'))).toBe(false);

    const parsed = JSON.parse(raw1);
    expect(parsed.input.files).toEqual(['events-2026-10-12.jsonl.gz', 'events-2026-10-13.jsonl.gz']);
    expect(parsed.input.rows).toBe(2);
    expect(parsed.input.invalidRows).toBe(2);
    expect(parsed.coverage.gaps).toBe(1);
    expect(parsed.coverage.invalidGapRows).toBe(1);

    expect(await main(['--in', inDir, '--out', outPath])).toBe(0);
    const raw2 = readFileSync(outPath, 'utf8');
    expect(raw2).toBe(raw1);

    const noGaps = join(dir, 'no-gaps');
    mkdirSync(noGaps);
    writeFileSync(join(noGaps, 'events-2026-10-12.jsonl.gz'), gzipSync(REAL_EVENT_LINE + '\n'));
    const noGapsOut = join(dir, 'no-gaps.json');
    expect(await main(['--in', noGaps, '--out', noGapsOut])).toBe(0);
    const unknown = JSON.parse(readFileSync(noGapsOut, 'utf8'));
    expect([unknown.coverage.gapFile, unknown.coverage.coveredShare]).toEqual([false, null]);

    const emptyIn = join(dir, 'empty');
    mkdirSync(emptyIn);
    const emptyOut = join(dir, 'empty-out.json');
    expect(await main(['--in', emptyIn, '--out', emptyOut])).toBe(1);
    expect(existsSync(emptyOut)).toBe(false);

    expect(await main([])).toBe(64);
  });
});
