// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';

const runTraderCommand = vi.hoisted(() => vi.fn());
vi.mock('@/lib/trader/commands', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/trader/commands')>()),
  runTraderCommand,
}));

import type { TraderCommand } from '@/lib/trader/cli-core';
import { PAIR_MIN_N, PAIR_SIGNALS, type PairReport, type PairSignal } from '@/lib/trader/pairs';
import type { TraderAuditRecord, TraderBook, TraderPositionRecord } from '@/lib/trader/types';
import { ENGINE_VERSION } from '@/lib/trader/version';
import type { BtcMinuteCache } from './btc-adjusted';
import { createPairReportCache } from './pair-cache';
import { ViewParamError, buildView, type BookData, type VersionsData, type ViewDeps } from './views';

const NOW = 1_795_265_000_000;
const DAY = 86_400_000;
const CUR = ENGINE_VERSION;
const V4 = ENGINE_VERSION - 5;
const T4 = NOW - 10 * DAY;
const T9 = NOW - 5 * DAY;

function memoryCache(): BtcMinuteCache {
  return { getOpen: async () => 50000, setOpen: async () => {}, isPaused: async () => false, pause: async () => {} };
}

function makeDeps(): ViewDeps {
  return {
    now: () => NOW,
    trader: {},
    marketContext: async () => null,
    marks: async (symbols: readonly string[]) => Object.fromEntries(symbols.map((s) => [s, 100])),
    btc: { cache: memoryCache(), fetchOpen: async () => 50000, sleep: async () => {} },
  } as unknown as ViewDeps;
}

function makeAudit(over: Partial<TraderAuditRecord> = {}): TraderAuditRecord {
  return {
    t: NOW - 10_000,
    kind: 'position_opened',
    caller: 'engine',
    engineVersion: CUR,
    book: 'control',
    symbol: 'ETHUSDT',
    detail: {},
    ...over,
  };
}

let seq = 0;
function makePos(book: TraderBook, engineVersion: number, over: Partial<TraderPositionRecord> = {}): TraderPositionRecord {
  seq += 1;
  const entryT = over.entryT ?? T9 + seq * 60_000;
  return {
    positionId: `pos-${book}-${engineVersion}-${seq}`,
    book,
    engineVersion,
    ruleId: `rule-${book}`,
    symbol: 'ETHUSDT',
    side: 'long',
    qty: 1,
    entryPrice: 100,
    entryT,
    leverage: 1,
    liquidationPrice: null,
    exitPlan: { timeStopAt: null, stopPrice: null },
    status: 'closed',
    exitPrice: 110,
    exitT: entryT + 3_600_000,
    exitReason: 'time stop reached',
    fees: 0.1,
    funding: 0,
    realisedPnl: 10,
    ...over,
  };
}

function makePairReport(signal: PairSignal, over: Partial<PairReport> = {}): { signal: PairSignal } & PairReport {
  return {
    signal,
    staticBook: PAIR_SIGNALS[signal].staticBook,
    dynamicBook: PAIR_SIGNALS[signal].dynamicBook,
    entries: { static: 0, dynamic: 0 },
    dynamicEntryKinds: { maker: 0, fallback: 0, market: 0 },
    pairs: 0,
    closedPairs: 0,
    unpaired: { onlyStatic: {}, onlyDynamic: {} },
    exits: {
      static: { time_stop: 0, stop: 0, trail: 0, information: 0, liquidation: 0, flatten: 0, target: 0, other: 0 },
      dynamic: { time_stop: 0, stop: 0, trail: 0, information: 0, liquidation: 0, flatten: 0, target: 0, other: 0 },
    },
    dynamicExitKinds: { maker: 0, fallback: 0, forced: 0, market: 0 },
    means: null,
    meansWithheld: `fewer than ${PAIR_MIN_N} closed pairs`,
    ...over,
  };
}

const V4_T80_MEANS = {
  n: 104,
  diff: 0.01,
  diffSd: 0.05,
  entryPrice: 0.001,
  exitPrice: 0.002,
  costs: 0.0003,
  residual: 0.0004,
  holdHours: 1,
  byDynamicEntry: { market: { n: 104, diff: 0.01 } },
};

describe('versions view', () => {
  let deps: ViewDeps;
  let positions: Map<string, TraderPositionRecord[]>;
  let recordedCommands: TraderCommand[];

  function setupMock(handler: (command: TraderCommand) => Promise<unknown> | unknown) {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      return await handler(command);
    });
  }

  /** The standard fixture: versions 4 and 9, t80 with 104 closed pairs in v4 and 57 in v9. */
  function defaultAnswer(command: TraderCommand): unknown {
    switch (command.name) {
      case 'audit':
        if (command.kind === 'engine_start') {
          return [
            makeAudit({ t: T4, kind: 'engine_start', engineVersion: V4, book: null, symbol: null }),
            makeAudit({ t: T9, kind: 'engine_start', engineVersion: CUR, book: null, symbol: null }),
          ];
        }
        return [];
      case 'pairs': {
        if (command.signal === 't80' && command.fromMs === T4) {
          return makePairReport('t80', { closedPairs: 104, pairs: 110, means: V4_T80_MEANS, meansWithheld: null });
        }
        if (command.signal === 't80' && command.fromMs === T9) {
          return makePairReport('t80', { closedPairs: 57, pairs: 60 });
        }
        return makePairReport(command.signal);
      }
      case 'positions':
        return positions.get(`${command.book}|${command.status}`) ?? [];
      case 'orders':
        return [];
      default:
        throw new Error(`Unexpected command in test: ${command.name}`);
    }
  }

  beforeEach(() => {
    runTraderCommand.mockReset();
    deps = makeDeps();
    recordedCommands = [];
    seq = 0;
    positions = new Map();
    setupMock(defaultAnswer);
  });

  const cell = (data: VersionsData, book: TraderBook, version: number) =>
    data.cells.find((c) => c.book === book && c.version === version)!;

  it('a static twin shows result and stats only in the version whose pair reached the minimum', async () => {
    positions.set('t80|closed', [
      ...Array.from({ length: 3 }, (_, i) => makePos('t80', V4, { entryT: T4 + i * DAY })),
      makePos('t80', CUR, { entryT: T9 + DAY }),
      makePos('t80', CUR, { entryT: T9 + 2 * DAY, side: 'short' }),
    ]);
    positions.set('t80|open', [makePos('t80', CUR, { entryT: T9 + DAY, status: 'open', exitPrice: null, exitT: null, realisedPnl: null })]);
    // The pair is read only where both books have rows: the dynamic twin needs a row in each version.
    positions.set('t80d|closed', [makePos('t80d', V4, { entryT: T4 }), makePos('t80d', CUR)]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    expect(data.versions).toEqual([CUR, V4]);
    expect(data.current).toBe(CUR);

    const v4 = cell(data, 't80', V4);
    expect(v4.closed).toBe(3);
    expect(v4.pairs).toEqual({ signal: 't80', closed: 104, min: PAIR_MIN_N });
    expect(v4.result?.basis).toBe('gross-pct');
    expect(v4.stats?.n).toBe(3);
    expect('withheld' in v4).toBe(false);

    const v9 = cell(data, 't80', CUR);
    expect(v9.closed).toBe(2);
    expect('result' in v9).toBe(false);
    expect('stats' in v9).toBe(false);
    expect(v9.withheld).toBe('pairs');
    expect(v9.pairs).toEqual({ signal: 't80', closed: 57, min: PAIR_MIN_N });
    // Counts are never a result: entries per day is present on the withheld cell, open rows included.
    expect(v9.entriesPerDay).toEqual([
      { day: Math.floor((T9 + DAY) / DAY) * DAY, long: 2, short: 0 },
      { day: Math.floor((T9 + 2 * DAY) / DAY) * DAY, long: 0, short: 1 },
    ]);
  });

  it('P1-A never has a result or stats in any version; control is net-usdt with an interval from 30 trades', async () => {
    positions.set('p1a|closed', [makePos('p1a', CUR), makePos('p1a', V4, { entryT: T4 })]);
    positions.set(
      'control|closed',
      Array.from({ length: 35 }, (_, i) => makePos('control', CUR, { realisedPnl: i + 1 }))
    );
    positions.set('t80d|closed', Array.from({ length: 10 }, () => makePos('t80d', CUR)));

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    for (const c of data.cells.filter((c) => c.book === 'p1a')) {
      expect('result' in c).toBe(false);
      expect('stats' in c).toBe(false);
      expect(c.withheld).toBe('p1a-rule');
      expect('pairs' in c).toBe(false);
    }

    const control = cell(data, 'control', CUR);
    expect(control.result?.basis).toBe('net-usdt');
    expect(control.stats?.n).toBe(35);
    expect(control.stats?.mean).toBe(18);
    expect(control.stats?.interval).not.toBeNull();
    expect(control.stats?.exits).toEqual({ time_stop: 35 });
    // With identical entryPrice/exitPrice the gross basis differs from the USDT mean: the bases stay apart.
    expect(control.stats?.mean).not.toBeCloseTo(((110 / 100 - 1) * 100) as number, 6);

    const t80d = cell(data, 't80d', CUR);
    expect(t80d.stats?.n).toBe(10);
    expect(t80d.stats?.interval).toBeNull();
    expect(t80d.stats?.hitRate).toBe(1);
    expect(t80d.stats?.feesPerTrade).toBeCloseTo(0.1, 12);
  });

  it('cells before a book\'s first version are omitted, and a book at the read cap is flagged', async () => {
    positions.set('pc90p|closed', [makePos('pc90p', CUR)]);
    positions.set('t80|closed', [
      ...Array.from({ length: 1000 }, () => makePos('t80', CUR)),
      makePos('t80', V4, { entryT: T4 }),
    ]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    expect(data.cells.filter((c) => c.book === 'pc90p').map((c) => c.version)).toEqual([CUR]);
    // Every other book without any position has no cell at all.
    expect(data.cells.every((c) => c.book === 'pc90p' || c.book === 't80')).toBe(true);

    expect(data.truncatedBooks).toEqual(['t80']);
    expect(cell(data, 't80', CUR).truncated).toBe(true);
    expect(cell(data, 't80', V4).truncated).toBe(true);
    expect('truncated' in cell(data, 'pc90p', CUR)).toBe(false);
  });

  it('pairDiffs: the diff is present only at the minimum and only for a single-segment version', async () => {
    positions.set('t80|closed', [makePos('t80', CUR), makePos('t80', V4, { entryT: T4 })]);
    positions.set('t80d|closed', [makePos('t80d', CUR), makePos('t80d', V4, { entryT: T4 })]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    const v4 = data.pairDiffs.find((d) => d.signal === 't80' && d.version === V4)!;
    expect(v4.closedPairs).toBe(104);
    expect(v4.min).toBe(PAIR_MIN_N);
    expect(v4.diff?.mean).toBe(0.01);
    const half = (1.96 * 0.05) / Math.sqrt(104);
    expect(v4.diff?.interval?.[0]).toBeCloseTo(0.01 - half, 9);
    expect(v4.diff?.interval?.[1]).toBeCloseTo(0.01 + half, 9);

    const v9 = data.pairDiffs.find((d) => d.signal === 't80' && d.version === CUR)!;
    expect(v9.closedPairs).toBe(57);
    expect('diff' in v9).toBe(false);

    // Signals whose books never traded in a version have no row.
    expect(data.pairDiffs.every((d) => d.signal === 't80')).toBe(true);
  });

  it('pairDiffs: the take-profit pair shows a diff once both books are full at 100 closed pairs', async () => {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      if (command.name === 'pairs' && command.signal === 'pc90p') {
        // pc90d (static) and pc90p are both full-access books.
        return makePairReport('pc90p', { closedPairs: 104, pairs: 110, means: V4_T80_MEANS, meansWithheld: null });
      }
      return defaultAnswer(command);
    });
    positions.set('pc90d|closed', [makePos('pc90d', CUR)]);
    positions.set('pc90p|closed', [makePos('pc90p', CUR)]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    const diff = data.pairDiffs.find((d) => d.signal === 'pc90p')!;
    expect(diff.closedPairs).toBe(104);
    expect(diff.diff?.mean).toBe(0.01);
    const half = (1.96 * 0.05) / Math.sqrt(104);
    expect(diff.diff?.interval?.[0]).toBeCloseTo(0.01 - half, 9);
    expect(diff.diff?.interval?.[1]).toBeCloseTo(0.01 + half, 9);
  });

  it('pairDiffs: an interval is published only from STATS_MIN_N means', async () => {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      if (command.name === 'pairs' && command.signal === 't80' && command.fromMs === T4) {
        // 100 closed pairs but only 20 of them have matching sides: means exist, the interval does not.
        return makePairReport('t80', {
          closedPairs: 104,
          pairs: 110,
          means: { ...V4_T80_MEANS, n: 20 },
          meansWithheld: null,
        });
      }
      return defaultAnswer(command);
    });
    positions.set('t80|closed', [makePos('t80', V4, { entryT: T4 })]);
    positions.set('t80d|closed', [makePos('t80d', V4, { entryT: T4 })]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    const v4 = data.pairDiffs.find((d) => d.signal === 't80' && d.version === V4)!;
    expect(v4.diff?.mean).toBe(0.01);
    expect(v4.diff?.interval).toBeNull();
  });

  it('a pair is read only where both its books have rows in the version', async () => {
    positions.set('t80|closed', [makePos('t80', CUR)]);
    positions.set('t80d|closed', [makePos('t80d', CUR)]);

    await buildView('versions', new URLSearchParams(), deps);
    const pairSignals = recordedCommands.filter((c) => c.name === 'pairs').map((c) => c.signal);
    // t80 has rows in both books in v9; nothing else does.
    expect(pairSignals).toEqual(['t80']);
    expect(pairSignals).not.toContain('t80ep');
  });

  it('a static twin whose pair was not read for the version carries no pairs key, and stays withheld', async () => {
    // t80 has rows in v9 but t80d has none anywhere: the t80 signal is filtered out, the count is unknown.
    positions.set('t80|closed', [makePos('t80', CUR)]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    const c = cell(data, 't80', CUR);
    expect('pairs' in c).toBe(false);
    expect('result' in c).toBe(false);
    expect('stats' in c).toBe(false);
    expect(c.withheld).toBe('pairs');
    expect(recordedCommands.filter((cm) => cm.name === 'pairs')).toHaveLength(0);
  });

  it('a position in both the open and closed reads counts once, closed winning', async () => {
    const dup = makePos('t80d', CUR, { positionId: 'dup-1' });
    positions.set('t80d|open', [{ ...dup, status: 'open', exitPrice: null, exitT: null, realisedPnl: null }]);
    positions.set('t80d|closed', [dup, makePos('t80d', CUR, { entryT: T9 + DAY, side: 'short' })]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    const c = cell(data, 't80d', CUR);
    expect(c.closed).toBe(2);
    expect(c.entriesPerDay).toEqual([
      { day: Math.floor(dup.entryT / DAY) * DAY, long: 1, short: 0 },
      { day: Math.floor((T9 + DAY) / DAY) * DAY, long: 0, short: 1 },
    ]);
    expect(c.stats?.n).toBe(2);
  });

  it('pairDiffs: populated means under an entry-only static summary still give no diff', async () => {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      if (command.name === 'pairs' && command.signal === 't80' && command.fromMs === T4) {
        // Deliberately inconsistent: means present while the static twin is below the minimum.
        return makePairReport('t80', { closedPairs: 57, pairs: 60, means: V4_T80_MEANS, meansWithheld: null });
      }
      return defaultAnswer(command);
    });
    positions.set('t80|closed', [makePos('t80', V4, { entryT: T4 })]);
    positions.set('t80d|closed', [makePos('t80d', V4, { entryT: T4 })]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    const v4 = data.pairDiffs.find((d) => d.signal === 't80' && d.version === V4)!;
    expect(v4.closedPairs).toBe(57);
    expect('diff' in v4).toBe(false);
  });

  it('a version with two segments carries no diff: the means of the newest segment cover only part', async () => {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      if (command.name === 'audit' && command.kind === 'engine_start') {
        // v9 ran, then a rollback to v4, then v9 again: v9 has two segments.
        return [
          makeAudit({ t: T4 - DAY, kind: 'engine_start', engineVersion: CUR, book: null, symbol: null }),
          makeAudit({ t: T4, kind: 'engine_start', engineVersion: V4, book: null, symbol: null }),
          makeAudit({ t: T9, kind: 'engine_start', engineVersion: CUR, book: null, symbol: null }),
        ];
      }
      if (command.name === 'pairs') {
        if (command.signal === 't80' && command.fromMs === T9) {
          return makePairReport('t80', { closedPairs: 120, pairs: 121, means: V4_T80_MEANS, meansWithheld: null });
        }
        if (command.signal === 't80' && command.fromMs === T4 - DAY) {
          return makePairReport('t80', { closedPairs: 30, pairs: 30 });
        }
        if (command.signal === 't80' && command.fromMs === T4) {
          return makePairReport('t80', { closedPairs: 104, pairs: 110, means: V4_T80_MEANS, meansWithheld: null });
        }
        return makePairReport(command.signal);
      }
      return defaultAnswer(command);
    });
    positions.set('t80|closed', [makePos('t80', CUR), makePos('t80', V4, { entryT: T4 })]);
    positions.set('t80d|closed', [makePos('t80d', CUR), makePos('t80d', V4, { entryT: T4 })]);

    const data = (await buildView('versions', new URLSearchParams(), deps)) as VersionsData;
    const v9 = data.pairDiffs.find((d) => d.signal === 't80' && d.version === CUR)!;
    expect(v9.closedPairs).toBe(150);
    expect('diff' in v9).toBe(false);
    const v4 = data.pairDiffs.find((d) => d.signal === 't80' && d.version === V4)!;
    expect(v4.diff?.mean).toBe(0.01);
  });

  it('with pairCache, a second build 30 s later issues no pairs command for settled or fresh segments', async () => {
    let nowMs = NOW;
    deps.now = () => nowMs;
    deps.pairCache = createPairReportCache();
    positions.set('t80|closed', [makePos('t80', CUR)]);
    positions.set('t80d|closed', [makePos('t80d', CUR)]);

    await buildView('versions', new URLSearchParams(), deps);
    expect(recordedCommands.filter((c) => c.name === 'pairs').length).toBeGreaterThan(0);

    nowMs = NOW + 30_000;
    recordedCommands.length = 0;
    await buildView('versions', new URLSearchParams(), deps);
    expect(recordedCommands.filter((c) => c.name === 'pairs')).toHaveLength(0);
  });
});

describe('book view series and result filter', () => {
  let deps: ViewDeps;
  let positions: Map<string, TraderPositionRecord[]>;
  let recordedCommands: TraderCommand[];

  function setupMock(handler: (command: TraderCommand) => Promise<unknown> | unknown) {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      return await handler(command);
    });
  }

  function defaultAnswer(command: TraderCommand): unknown {
    switch (command.name) {
      case 'audit':
        if (command.kind === 'engine_start') {
          return [makeAudit({ t: T9, kind: 'engine_start', engineVersion: CUR, book: null, symbol: null })];
        }
        return [];
      case 'pairs':
        return makePairReport(command.signal);
      case 'positions':
        return positions.get(`${command.book}|${command.status}`) ?? [];
      case 'orders':
        return [];
      default:
        throw new Error(`Unexpected command in test: ${command.name}`);
    }
  }

  beforeEach(() => {
    runTraderCommand.mockReset();
    deps = makeDeps();
    recordedCommands = [];
    seq = 0;
    positions = new Map();
    setupMock(defaultAnswer);
  });

  it('series: the selected version first, then up to two previous versions, sorted by exit', async () => {
    positions.set('t80d|closed', [
      ...Array.from({ length: 5 }, (_, i) => makePos('t80d', CUR, { exitT: T9 + (5 - i) * 60_000, entryT: T9 + (5 - i) * 60_000 - 3_600_000 })),
      ...Array.from({ length: 3 }, () => makePos('t80d', CUR - 1)),
      ...Array.from({ length: 2 }, () => makePos('t80d', CUR - 2)),
      makePos('t80d', CUR - 3),
    ]);

    const data = (await buildView('book', new URLSearchParams('book=t80d'), deps)) as BookData;
    expect(data.series?.map((s) => s.version)).toEqual([CUR, CUR - 1, CUR - 2]);
    const points = data.series![0].points;
    expect(points).toHaveLength(5);
    expect(points.map((p) => p.exitT)).toEqual([...points.map((p) => p.exitT)].sort((a, b) => a - b));
    expect(points[0].grossPct).toBeCloseTo(10, 6);
    expect(points[0].netUsdt).toBe(10);
    expect(points[0].coin).toBe('ETH');
    expect(points[0].side).toBe('long');
    // Fewer than BTC_MIN_N counted trades: no minus-BTC value anywhere.
    expect(points.every((p) => !('minusBtcPct' in p))).toBe(true);
    expect(data.series![1].points.every((p) => !('minusBtcPct' in p))).toBe(true);
  });

  it('series: minusBtcPct appears once the version counted BTC_MIN_N trades', async () => {
    positions.set(
      't80d|closed',
      Array.from({ length: 120 }, (_, i) => makePos('t80d', CUR, { entryT: T9 + i * 60_000 }))
    );
    const data = (await buildView('book', new URLSearchParams('book=t80d'), deps)) as BookData;
    const points = data.series![0].points;
    expect(points).toHaveLength(120);
    expect(points.every((p) => typeof p.minusBtcPct === 'number')).toBe(true);
    // The fixture's BTC never moves (50000 at both minutes): minus-BTC equals the trade's own gross.
    expect(points[0].minusBtcPct).toBeCloseTo(points[0].grossPct as number, 6);
  });

  it('series: absent for an entry-only book and for all versions', async () => {
    positions.set('t80|closed', [makePos('t80', CUR)]);
    positions.set('t80d|closed', [makePos('t80d', CUR)]);
    const withheld = (await buildView('book', new URLSearchParams('book=t80'), deps)) as BookData;
    expect('series' in withheld).toBe(false);
    const all = (await buildView('book', new URLSearchParams('book=t80d&version=all'), deps)) as BookData;
    expect('series' in all).toBe(false);
  });

  it('rmin/rmax filter the closed table only: totals and paging reflect the filter, figures cover all rows', async () => {
    positions.set(
      't80d|closed',
      Array.from({ length: 10 }, (_, i) => makePos('t80d', CUR, { exitPrice: 100 + i, realisedPnl: i }))
    );
    const data = (await buildView('book', new URLSearchParams('book=t80d&rmin=2&rmax=5'), deps)) as BookData;
    expect(data.resultFilter).toEqual({ min: 2, max: 5 });
    // gross +2%, +3%, +4% pass
    expect(data.closedTotal).toBe(3);
    expect(data.pageCount).toBe(1);
    expect(data.positions).toHaveLength(3);
    // Result, counts and stats stay over every closed row of the version.
    expect(data.result.n).toBe(10);
    expect(data.counts.closed).toBe(10);

    const unfiltered = (await buildView('book', new URLSearchParams('book=t80d'), deps)) as BookData;
    expect('resultFilter' in unfiltered).toBe(false);
    expect(unfiltered.closedTotal).toBe(10);

    const lowerOnly = (await buildView('book', new URLSearchParams('book=t80d&rmin=8'), deps)) as BookData;
    expect(lowerOnly.closedTotal).toBe(2);
    expect(lowerOnly.resultFilter).toEqual({ min: 8, max: null });
  });

  it('the result filter is refused for an entry-only book, a net-usdt basis and all versions', async () => {
    positions.set('t80|closed', [makePos('t80', CUR)]);
    positions.set('control|closed', [makePos('control', CUR)]);
    positions.set('t80d|closed', [makePos('t80d', CUR)]);

    await expect(buildView('book', new URLSearchParams('book=t80&rmin=0'), deps)).rejects.toThrow(
      'result filter is not available for this book'
    );
    await expect(buildView('book', new URLSearchParams('book=control&rmin=0&rmax=1'), deps)).rejects.toThrow(
      'result filter is not available for this book'
    );
    await expect(buildView('book', new URLSearchParams('book=t80d&version=all&rmin=0'), deps)).rejects.toThrow(
      'result filter is not available for this book'
    );
    await expect(buildView('book', new URLSearchParams('book=t80d&rmin=abc'), deps)).rejects.toBeInstanceOf(ViewParamError);
    await expect(buildView('book', new URLSearchParams('book=t80d&rmin=5&rmax=2'), deps)).rejects.toThrow('rmin must be below rmax');
  });

  it('the filter boundary is the rounded gross %: long 100 -> 113 passes rmin=13 and fails rmax=13', async () => {
    positions.set('t80d|closed', [makePos('t80d', CUR, { entryPrice: 100, exitPrice: 113 })]);

    const included = (await buildView('book', new URLSearchParams('book=t80d&rmin=13'), deps)) as BookData;
    expect(included.closedTotal).toBe(1);
    expect(included.series?.[0].points[0].grossPct).toBe(13);

    const excluded = (await buildView('book', new URLSearchParams('book=t80d&rmax=13'), deps)) as BookData;
    expect(excluded.closedTotal).toBe(0);
  });

  it('a pair shows its means on the take-profit book page once both books are full', async () => {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      if (command.name === 'pairs' && command.signal === 'pc90p') {
        return makePairReport('pc90p', { closedPairs: 104, pairs: 110, means: V4_T80_MEANS, meansWithheld: null });
      }
      if (command.name === 'pairs' && command.signal === 'pc90') {
        return makePairReport('pc90', { closedPairs: 57, pairs: 60 });
      }
      return defaultAnswer(command);
    });
    positions.set('pc90d|closed', [makePos('pc90d', CUR)]);
    positions.set('pc90p|closed', [makePos('pc90p', CUR)]);
    positions.set('pc90|closed', [makePos('pc90', CUR)]);

    const dynamic = (await buildView('book', new URLSearchParams('book=pc90p'), deps)) as BookData;
    expect(dynamic.pair?.closedPairs).toBe(104);
    expect(dynamic.pair?.means).toEqual(V4_T80_MEANS);

    // The static pc90 twin below 100 pairs still withholds the pair's means on the pc90d page.
    const stat = (await buildView('book', new URLSearchParams('book=pc90d'), deps)) as BookData;
    expect(stat.pair?.signal).toBe('pc90');
    expect(stat.pair?.means).toBeNull();
    expect(stat.pair?.meansWithheld).toBe(`fewer than ${PAIR_MIN_N} closed pairs`);
  });

  it('under all versions a populated pair report still withholds its means: the static summary is entry-only', async () => {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      if (command.name === 'pairs' && command.signal === 't80') {
        return makePairReport('t80', { closedPairs: 104, pairs: 110, means: V4_T80_MEANS, meansWithheld: null });
      }
      return defaultAnswer(command);
    });
    positions.set('t80|closed', [makePos('t80', CUR)]);
    positions.set('t80d|closed', [makePos('t80d', CUR)]);

    // t80d is always full, but under 'all' the t80 summary is entry-only, so the means stay withheld.
    const data = (await buildView('book', new URLSearchParams('book=t80d&version=all'), deps)) as BookData;
    expect(data.pair?.closedPairs).toBe(104);
    expect(data.pair?.means).toBeNull();
    expect(data.pair?.meansWithheld).toBe('one book of the pair is never shown');
  });

  it('the both-books rule still withholds pair means while a static twin is below 100', async () => {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      if (command.name === 'pairs' && command.signal === 't80') {
        return makePairReport('t80', { closedPairs: 57, pairs: 60 });
      }
      return defaultAnswer(command);
    });
    positions.set('t80|closed', [makePos('t80', CUR)]);
    positions.set('t80d|closed', [makePos('t80d', CUR)]);

    // t80d is always full, but its pair's means stay withheld while the static side has not reached 100.
    const data = (await buildView('book', new URLSearchParams('book=t80d'), deps)) as BookData;
    expect(data.pair?.closedPairs).toBe(57);
    expect(data.pair?.means).toBeNull();
    expect(data.pair?.meansWithheld).toBe(`fewer than ${PAIR_MIN_N} closed pairs`);
  });

  it('a position in both the open and closed reads counts once, closed winning', async () => {
    const dup = makePos('t80d', CUR, { positionId: 'dup-1' });
    positions.set('t80d|open', [{ ...dup, status: 'open', exitPrice: null, exitT: null, realisedPnl: null }]);
    positions.set('t80d|closed', [dup]);

    const data = (await buildView('book', new URLSearchParams('book=t80d'), deps)) as BookData;
    expect(data.counts.open).toBe(0);
    expect(data.counts.closed).toBe(1);
    expect(data.counts.entries).toBe(1);
  });

  it('a v9 book without a BOOK_RULES entry still resolves its rule', async () => {
    positions.set('t80ep|closed', [makePos('t80ep', CUR)]);

    const data = (await buildView('book', new URLSearchParams('book=t80ep'), deps)) as BookData;
    expect(data.ruleId).toBe('t80ep-trend-tail-episode-target-perp-4h');
    expect(data.description).not.toBe('No rule.');
    expect(data.description.length).toBeGreaterThan(0);
  });
});
