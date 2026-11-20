// @vitest-environment node
/**
 * Golden record of the engine's market-order path (engine version 2: books control, p1a, manual).
 *
 * One scripted run over about 18 hours of ticks: a late bar at start (its seeded reading differs from
 * the engine's, so three reading_mismatch rows are part of the record), entries of both rules, a pause
 * that blocks an entry, a short liquidated at 1x, a UTC day roll, funding settlements, a restart that
 * takes the lease over, a kill that misses a bar and a late evaluation after it, time stops, a
 * re-entry, an operator flatten, and spot scores. Every row the store holds afterwards, the log lines
 * and the tick reports are compared with the fixture recorded at 86081359, before the limit path was
 * wired. A change that alters any of them for these books fails here.
 *
 * Re-recorded once on 2026-11-18 for the reading kinds (no book changed): the run was first shown to
 * equal the fixture of 86081359 with `supertrendDir` dropped from the score rows, the readings of
 * the kinds other than trend filtered out and `kind` removed from the reading_mismatch log lines.
 * The scripted rows hold a trend and a momentum score only, so the record holds no price4 and no
 * supertrend reading: engine.test.ts covers those.
 *
 * Re-record ONLY when a change of these books, or of what the engine stores beside them, is intended
 * and reviewed:
 *   TRADER_GOLDEN_WRITE=1 npx vitest run src/lib/trader/engine-golden.test.ts
 * The write run fails on purpose, so a fixture is never written and passed in one go.
 */
import * as fs from 'node:fs';
import * as path from 'node:path';
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { TraderEngine, type EngineBookConfig, type EngineConfig, type EngineDeps, type TickReport } from './engine';
import type { FundingRow } from './funding';
import type { PerpScoreOutcome } from './perp-score';
import { CONTROL_RULE } from './rules';
import { STF_RULE, STFD_RULE } from './rules-flip';
import { MT90_RULE, MT90D_RULE, P1A_RULE, PC90_RULE, PC90D_RULE, T80_RULE, T80D_RULE } from './rules-tail';
import type { StopUnitsResult } from './stop-units';
import type { TraderBook } from './types';

const FIXTURE = path.join(__dirname, '../../__fixtures__/trader-engine-golden.json');

const BAR = 14_400_000;
const MIN = 60_000;
const HOUR = 3_600_000;
/** Close of bar 0, 2026-11-16 16:00 UTC. */
const C0 = Date.UTC(2026, 10, 16, 16);
const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'] as const;
const BASE: Record<string, number> = { BTCUSDT: 100, ETHUSDT: 50, SOLUSDT: 20 };

/** The books whose rows the record holds. */
export const GOLDEN_BOOKS: readonly TraderBook[] = ['control', 'p1a', 'manual'];

/** Signals by bar open time: [composite, trend] per coin. A bar not listed reads [0, 0] for every coin. */
const SIGNALS = new Map<number, Record<string, [number, number]>>([
  // bar 0: control BTC long and ETH short, p1a BTC long and SOL short
  [C0 - BAR, { BTCUSDT: [35, 55], ETHUSDT: [-40, 10], SOLUSDT: [5, -58] }],
  // bar 1 (paused): control would buy SOL
  [C0, { BTCUSDT: [3, 4], ETHUSDT: [-2, -5], SOLUSDT: [50, -10] }],
  // bar 2: control ETH again (already open), p1a ETH short
  [C0 + BAR, { BTCUSDT: [10, 12], ETHUSDT: [-45, -59], SOLUSDT: [-3, 2] }],
  // bar 3 (evaluated late after the kill): control would buy BTC
  [C0 + 2 * BAR, { BTCUSDT: [40, 57], ETHUSDT: [1, 1], SOLUSDT: [1, 1] }],
  // bar 4: after the time stops, both books buy BTC again
  [C0 + 3 * BAR, { BTCUSDT: [33, 52], ETHUSDT: [-1, -1], SOLUSDT: [2, 3] }],
]);

const outcomesFor = (barT: number): PerpScoreOutcome[] =>
  SYMBOLS.map((symbol) => {
    const [score, trend] = SIGNALS.get(barT)?.[symbol] ?? [0, 0];
    return {
      status: 'scored',
      symbol,
      interval: '4h',
      barT,
      score,
      tier: 'neutral',
      confidence: 0.5,
      // The bar's close: not stored with the score row, read only by a managed book's limit entry.
      close: BASE[symbol],
      components: [
        { category: 'trend', score: trend, weight: 0.4 },
        { category: 'momentum', score: 5, weight: 0.6 },
      ],
      inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
    };
  });

/** A deterministic price path: steps of 0.1% by the hour, SOL lifted to 2.2 times its base inside the liquidation hour. */
const bidOf = (symbol: string, t: number): number => {
  const h = Math.floor((t - C0) / HOUR);
  const step = (((h * 7 + symbol.length) % 11) - 5) / 1000;
  const lift = symbol === 'SOLUSDT' && t >= C0 + 5 * HOUR && t < C0 + 5 * HOUR + 30 * MIN ? 2.2 : 1;
  return Math.round(BASE[symbol] * (1 + step) * lift * 10) / 10;
};

/** Funding settlements of 00:00 and 08:00 UTC on 2026-11-17, marked at each coin's base price. */
const fundingOf = (symbol: string, startTime: number, endTime: number): FundingRow[] =>
  [Date.UTC(2026, 10, 17, 0), Date.UTC(2026, 10, 17, 8)]
    .filter((t) => t >= startTime && t <= endTime)
    .map((fundingTime, i) => ({ fundingTime, rate: i === 0 ? 0.0001 : -0.00005, markPrice: BASE[symbol] }));

/** The engine configuration of the record: production's three books, the real rules, test caps. */
export function goldenConfig(extraBooks: readonly EngineBookConfig[] = []): EngineConfig {
  const base = makeTestSetup().config;
  const [control, manual] = base.books;
  return {
    ...base,
    engineVersion: 2,
    books: [
      { ...control, rule: CONTROL_RULE },
      { ...control, book: 'p1a', rule: P1A_RULE },
      ...extraBooks,
      { ...manual, rule: null },
    ],
  };
}

/** Runs the scripted scenario and returns the store, the logs and the tick reports. */
export async function runGolden(config: EngineConfig = goldenConfig(), extraDeps: Partial<EngineDeps> = {}) {
  const setup = makeTestSetup();
  const reports: TickReport[] = [];

  // 1,080 trend readings per coin before bar 0, values -60 to 60 in a fixed order.
  SYMBOLS.forEach((symbol, idx) => {
    for (let k = 1; k <= 1080; k++) {
      setup.store.readings.push({
        symbol,
        interval: '4h',
        kind: 'trend',
        scorerVersion: SCORER_CONFIG_VERSION,
        barT: C0 - BAR - k * BAR,
        value: ((k * 37 + idx * 13) % 121) - 60,
        source: 'seed',
        candles: 500,
        createdAt: C0 - BAR,
      });
    }
  });
  setup.setSpotScores(new Map([['BTCUSDT', 30], ['ETHUSDT', -38], ['SOLUSDT', 4]]));

  const deps: EngineDeps = {
    ...setup.deps,
    scoreBars: async ({ barT }) => outcomesFor(barT),
    fetchFunding: async (symbol, startTime, endTime) => {
      setup.fetchFundingCalls.push({ symbol, startTime, endTime });
      return fundingOf(symbol, startTime, endTime);
    },
    ...extraDeps,
  };

  const tickAt = async (engine: TraderEngine, t: number): Promise<void> => {
    for (const symbol of SYMBOLS) {
      const bid = bidOf(symbol, t);
      setup.quotesMap.set(symbol, { bid, ask: Math.round((bid + 0.1) * 10) / 10, t });
    }
    reports.push(await engine.tick(t));
    await engine.idle();
  };

  const engineA = new TraderEngine(config, deps);
  await engineA.start(C0 - MIN);
  // The bar that closed 12:00 is evaluated late at the first tick.
  await tickAt(engineA, C0 - 30_000);
  await tickAt(engineA, C0 - 29_000);
  // Bar 0.
  await tickAt(engineA, C0 + 75_000);
  await tickAt(engineA, C0 + 76_000);
  await tickAt(engineA, C0 + 200_000);
  for (let h = 1; h <= 3; h++) await tickAt(engineA, C0 + h * HOUR);
  // Bar 1 while paused.
  setup.store.state.paused = true;
  setup.store.state.changedBy = 'golden-op';
  await tickAt(engineA, C0 + 3 * HOUR + 30 * MIN);
  await tickAt(engineA, C0 + BAR + 75_000);
  await tickAt(engineA, C0 + BAR + 76_000);
  setup.store.state.paused = false;
  await tickAt(engineA, C0 + BAR + 30 * MIN);
  // SOL at 2.2 times its base: the p1a short is liquidated. Then SOL comes back.
  await tickAt(engineA, C0 + 5 * HOUR);
  await tickAt(engineA, C0 + 5 * HOUR + 30 * MIN);
  // Day roll at 00:00 UTC, bar 2.
  await tickAt(engineA, C0 + 7 * HOUR + 30 * MIN);
  await tickAt(engineA, C0 + 2 * BAR + 30_000);
  await tickAt(engineA, C0 + 2 * BAR + 75_000);
  await tickAt(engineA, C0 + 2 * BAR + 76_000);
  await tickAt(engineA, C0 + 9 * HOUR);
  // Restart: the first engine gives the lease back, a second one takes it.
  await engineA.release();
  const engineB = new TraderEngine(config, { ...deps, instanceId: 'engine-golden-0002' });
  await engineB.start(C0 + 10 * HOUR + 10_000);
  await tickAt(engineB, C0 + 10 * HOUR + 11_000);
  // Kill over the close of bar 3, then unkill: bar 3 is evaluated late.
  setup.store.state.killed = true;
  await tickAt(engineB, C0 + 11 * HOUR + 30 * MIN);
  await tickAt(engineB, C0 + 3 * BAR + 75_000);
  await tickAt(engineB, C0 + 3 * BAR + 76_000);
  setup.store.state.killed = false;
  await tickAt(engineB, C0 + 13 * HOUR);
  await tickAt(engineB, C0 + 13 * HOUR + 1_000);
  // Time stops of the bar 0 positions at 08:00 UTC, then bar 4.
  await tickAt(engineB, C0 + 15 * HOUR + 30 * MIN);
  await tickAt(engineB, C0 + 4 * BAR);
  await tickAt(engineB, C0 + 4 * BAR + 75_000);
  await tickAt(engineB, C0 + 4 * BAR + 76_000);
  // Operator flatten.
  setup.store.state.flattenRequestedAt = C0 + 17 * HOUR;
  await tickAt(engineB, C0 + 17 * HOUR + 5_000);
  await tickAt(engineB, C0 + 17 * HOUR + 30 * MIN);
  await engineB.idle();

  return { setup, reports };
}

/** Replaces every engine id (id-N) by its order of first appearance, so an extra id elsewhere does not shift the record. */
export function normaliseIds<T>(value: T): T {
  const seen = new Map<string, string>();
  const walk = (v: unknown): unknown => {
    if (typeof v === 'string') {
      if (/^id-\d+$/.test(v)) {
        if (!seen.has(v)) seen.set(v, `#${seen.size + 1}`);
        return seen.get(v);
      }
      return v;
    }
    if (Array.isArray(v)) return v.map(walk);
    if (v !== null && typeof v === 'object') {
      return Object.fromEntries(Object.keys(v).sort().map((k) => [k, walk((v as Record<string, unknown>)[k])]));
    }
    return v;
  };
  return walk(value) as T;
}

/** Every row of the golden books, plus the rows that belong to no book. */
export function snapshotOf(run: Awaited<ReturnType<typeof runGolden>>, books: readonly TraderBook[] = GOLDEN_BOOKS) {
  const { setup, reports } = run;
  const inBooks = <R extends { book: TraderBook | null }>(rows: R[]): R[] =>
    rows.filter((r) => r.book === null || books.includes(r.book as TraderBook));
  return normaliseIds({
    positions: setup.store.positions.filter((p) => books.includes(p.book)),
    orders: setup.store.orders.filter((o) => books.includes(o.book)),
    fills: setup.store.fills.filter((f) => books.includes(f.book)),
    audit: inBooks(setup.store.audit),
    funding: setup.store.funding.filter((f) => books.includes(f.book)),
    scores: setup.store.scores,
    readings: setup.store.readings.filter((r) => r.source !== 'seed'),
    accounts: [...setup.store.accounts.values()].filter((a) => books.includes(a.book)),
    patchAccountDayCalls: setup.store.patchAccountDayCalls.filter((c) => books.includes(c.book)),
    state: setup.store.state,
    spotScoresCalls: setup.spotScoresCalls,
    fetchFundingCalls: setup.fetchFundingCalls,
    logs: setup.logs,
    reports,
  });
}

describe('engine golden record (market path, books control, p1a, manual)', () => {
  it('reproduces every stored row, log line and tick report of the recorded run', async () => {
    const snap = snapshotOf(await runGolden());
    if (process.env.TRADER_GOLDEN_WRITE === '1') {
      fs.writeFileSync(FIXTURE, `${JSON.stringify(snap, null, 1)}\n`);
      throw new Error(`fixture written to ${FIXTURE}: re-run without TRADER_GOLDEN_WRITE`);
    }
    const recorded = JSON.parse(fs.readFileSync(FIXTURE, 'utf8'));
    expect(snap).toEqual(recorded);
  });

  it('the scenario reaches every path it claims to cover', async () => {
    const { setup, reports } = await runGolden();
    const kinds = new Set(setup.store.audit.map((a) => a.kind));
    const reasons = setup.store.positions.map((p) => p.exitReason);
    expect(reports.reduce((n, r) => n + r.entries, 0)).toBeGreaterThanOrEqual(7);
    expect(reports.reduce((n, r) => n + r.liquidations, 0)).toBe(1);
    expect(reports.reduce((n, r) => n + r.exits, 0)).toBeGreaterThanOrEqual(3);
    expect(reports.reduce((n, r) => n + r.flattened, 0)).toBeGreaterThanOrEqual(2);
    expect(reports.some((r) => r.killed)).toBe(true);
    expect(reasons).toEqual(expect.arrayContaining(['liquidated', 'operator flatten']));
    for (const k of ['evaluate', 'engine_start', 'flatten_done', 'risk_block', 'liquidation', 'funding', 'reading_mismatch']) {
      expect(kinds.has(k)).toBe(true);
    }
    expect(setup.store.audit.filter((a) => a.kind === 'engine_start')).toHaveLength(2);
    expect(setup.store.audit.find((a) => a.kind === 'risk_block')?.detail).toMatchObject({ reason: 'paused', symbol: 'SOLUSDT' });
    const evaluate = setup.store.audit.filter((a) => a.kind === 'evaluate');
    const skipReasons = new Set(
      evaluate.flatMap((a) => ((a.detail as { skips?: Array<{ reason: string }> }).skips ?? []).map((s) => s.reason))
    );
    expect(skipReasons.has('late')).toBe(true);
    expect(skipReasons.has('position_open')).toBe(true);
    expect(setup.store.funding.length).toBeGreaterThan(0);
    expect(setup.store.scores.some((s) => s.spotScore !== null)).toBe(true);
    expect(setup.store.readings.some((r) => r.source === 'engine')).toBe(true);
    expect(new Set(setup.store.positions.map((p) => p.book))).toEqual(new Set(['control', 'p1a']));
    expect(setup.store.state.leaseOwner).toBe('engine-golden-0002');
  });

  it('the rows of control, p1a and manual are unchanged with the two version 3 books configured', async () => {
    const base = makeTestSetup().config.books[0];
    const extra: EngineBookConfig[] = [
      { ...base, book: 't80', rule: T80_RULE },
      { ...base, book: 't80d', rule: T80D_RULE },
    ];
    const units: StopUnitsResult = {
      units: new Map(SYMBOLS.map((symbol) => [symbol, { pct: 0.02, medianTrueRangePct: 0.01, ranges: 1000, flooredOrCapped: false }])),
      missing: [],
    };
    const run = await runGolden(goldenConfig(extra), { stopUnits: async () => units });
    // The new books did trade in the run, so the comparison is not empty.
    expect(run.setup.store.orders.some((o) => o.book === 't80')).toBe(true);
    expect(run.setup.store.orders.some((o) => o.book === 't80d')).toBe(true);
    // Leave out what names every book (the start rows, the logs, the tick reports, the funding asks).
    const comparable = (snap: Record<string, unknown>) => {
      const rest = Object.fromEntries(
        Object.entries(snap).filter(([key]) => !['logs', 'reports', 'fetchFundingCalls'].includes(key))
      ) as Record<string, unknown>;
      return {
        ...rest,
        audit: (rest.audit as Array<{ kind: string }>).filter((a) => a.kind !== 'engine_start'),
        // A fill id is its order's id plus a suffix, which the id normaliser does not reach: rebuild it
        // from the normalised order id.
        fills: (rest.fills as Array<{ fillId: string; orderId: string }>).map((f) => ({ ...f, fillId: `${f.orderId}:${f.fillId.split(':').pop()}` })),
      };
    };
    const recorded = JSON.parse(fs.readFileSync(FIXTURE, 'utf8'));
    expect(comparable(snapshotOf(run))).toEqual(comparable(recorded));
  });

  it('the rows of control, p1a and manual are unchanged with the version 3 and the version 4 books configured, and the PC90 books decide every bar without trading (the scripted rows hold no price composite)', async () => {
    const base = makeTestSetup().config.books[0];
    const extra: EngineBookConfig[] = [
      { ...base, book: 't80', rule: T80_RULE },
      { ...base, book: 't80d', rule: T80D_RULE },
      { ...base, book: 'pc90', rule: PC90_RULE },
      { ...base, book: 'pc90d', rule: PC90D_RULE },
    ];
    const units: StopUnitsResult = {
      units: new Map(SYMBOLS.map((symbol) => [symbol, { pct: 0.02, medianTrueRangePct: 0.01, ranges: 1000, flooredOrCapped: false }])),
      missing: [],
    };
    const run = await runGolden(goldenConfig(extra), { stopUnits: async () => units });
    expect(run.setup.store.orders.some((o) => o.book === 't80d')).toBe(true);
    // The PC90 books were evaluated at every bar and found no composite to rank.
    for (const book of ['pc90', 'pc90d'] as const) {
      const rows = run.setup.store.audit.filter((a) => a.kind === 'evaluate' && a.book === book);
      expect(rows.length).toBeGreaterThanOrEqual(4);
      for (const row of rows) {
        const detail = row.detail as { tail: { reading: string }; skips: Array<{ reason: string }> };
        expect(detail.tail.reading).toBe('price4');
        expect(detail.skips.every((k) => k.reason === 'no_score' || k.reason === 'late')).toBe(true);
      }
      expect(run.setup.store.orders.filter((o) => o.book === book)).toEqual([]);
    }
    const comparable = (snap: Record<string, unknown>) => {
      const rest = Object.fromEntries(
        Object.entries(snap).filter(([key]) => !['logs', 'reports', 'fetchFundingCalls'].includes(key))
      ) as Record<string, unknown>;
      return {
        ...rest,
        audit: (rest.audit as Array<{ kind: string }>).filter((a) => a.kind !== 'engine_start'),
        fills: (rest.fills as Array<{ fillId: string; orderId: string }>).map((f) => ({ ...f, fillId: `${f.orderId}:${f.fillId.split(':').pop()}` })),
      };
    };
    const recorded = JSON.parse(fs.readFileSync(FIXTURE, 'utf8'));
    expect(comparable(snapshotOf(run))).toEqual(comparable(recorded));
  });

  it('the rows of control, p1a and manual are unchanged with the books of versions 3 to 5 configured, and the MT90 books decide every bar without trading (no stored momentum history to take a median of)', async () => {
    const base = makeTestSetup().config.books[0];
    const extra: EngineBookConfig[] = [
      { ...base, book: 't80', rule: T80_RULE },
      { ...base, book: 't80d', rule: T80D_RULE },
      { ...base, book: 'pc90', rule: PC90_RULE },
      { ...base, book: 'pc90d', rule: PC90D_RULE },
      { ...base, book: 'mt90', rule: MT90_RULE },
      { ...base, book: 'mt90d', rule: MT90D_RULE },
    ];
    const units: StopUnitsResult = {
      units: new Map(SYMBOLS.map((symbol) => [symbol, { pct: 0.02, medianTrueRangePct: 0.01, ranges: 1000, flooredOrCapped: false }])),
      missing: [],
    };
    const run = await runGolden(goldenConfig(extra), { stopUnits: async () => units });
    expect(run.setup.store.orders.some((o) => o.book === 't80d')).toBe(true);
    for (const book of ['mt90', 'mt90d'] as const) {
      const rows = run.setup.store.audit.filter((a) => a.kind === 'evaluate' && a.book === book);
      expect(rows.length).toBeGreaterThanOrEqual(4);
      for (const row of rows) {
        const detail = row.detail as { tail: { reading: string; gate: string }; skips: Array<{ reason: string }> };
        expect(detail.tail.reading).toBe('trend');
        expect(detail.tail.gate).toBe('momentum');
        expect(detail.skips.every((k) => ['gate_missing', 'inside_cutoffs', 'late', 'no_score'].includes(k.reason))).toBe(true);
      }
      // The trend did signal on these bars: the gate is what kept the books out.
      expect(rows.some((r) => (r.detail as { skips: Array<{ reason: string }> }).skips.some((k) => k.reason === 'gate_missing'))).toBe(true);
      expect(run.setup.store.orders.filter((o) => o.book === book)).toEqual([]);
    }
    const comparable = (snap: Record<string, unknown>) => {
      const rest = Object.fromEntries(
        Object.entries(snap).filter(([key]) => !['logs', 'reports', 'fetchFundingCalls'].includes(key))
      ) as Record<string, unknown>;
      return {
        ...rest,
        audit: (rest.audit as Array<{ kind: string }>).filter((a) => a.kind !== 'engine_start'),
        fills: (rest.fills as Array<{ fillId: string; orderId: string }>).map((f) => ({ ...f, fillId: `${f.orderId}:${f.fillId.split(':').pop()}` })),
      };
    };
    const recorded = JSON.parse(fs.readFileSync(FIXTURE, 'utf8'));
    expect(comparable(snapshotOf(run))).toEqual(comparable(recorded));
  });

  it('the rows of control, p1a and manual are unchanged with the books of versions 3 to 6 configured, and the STF books decide every bar without trading (the scenario stores no direction)', async () => {
    const base = makeTestSetup().config.books[0];
    const extra: EngineBookConfig[] = [
      { ...base, book: 't80', rule: T80_RULE },
      { ...base, book: 't80d', rule: T80D_RULE },
      { ...base, book: 'pc90', rule: PC90_RULE },
      { ...base, book: 'pc90d', rule: PC90D_RULE },
      { ...base, book: 'mt90', rule: MT90_RULE },
      { ...base, book: 'mt90d', rule: MT90D_RULE },
      { ...base, book: 'stf', rule: STF_RULE },
      { ...base, book: 'stfd', rule: STFD_RULE },
    ];
    const units: StopUnitsResult = {
      units: new Map(SYMBOLS.map((symbol) => [symbol, { pct: 0.02, medianTrueRangePct: 0.01, ranges: 1000, flooredOrCapped: false }])),
      missing: [],
    };
    const run = await runGolden(goldenConfig(extra), { stopUnits: async () => units });
    const reasons = new Set<string>();
    for (const book of ['stf', 'stfd'] as const) {
      const rows = run.setup.store.audit.filter((a) => a.kind === 'evaluate' && a.book === book);
      expect(rows.length).toBeGreaterThanOrEqual(4);
      for (const row of rows) {
        const detail = row.detail as { flip: { direction: string; confirm: string; historyTrusted: boolean }; skips: Array<{ reason: string }> };
        expect('tail' in detail).toBe(false);
        expect(detail.flip).toMatchObject({ direction: 'supertrend', confirm: 'trend', historyTrusted: true });
        for (const k of detail.skips) {
          reasons.add(k.reason);
        }
      }
    }
    // The scenario's score rows carry no SuperTrend direction, so every coin reads no_direction and nothing is traded.
    expect([...reasons].sort()).toEqual(['late', 'no_direction']);
    expect(run.setup.store.orders.filter((o) => o.book === 'stf' || o.book === 'stfd')).toEqual([]);
    const comparable = (snap: Record<string, unknown>) => {
      const rest = Object.fromEntries(
        Object.entries(snap).filter(([key]) => !['logs', 'reports', 'fetchFundingCalls'].includes(key))
      ) as Record<string, unknown>;
      return {
        ...rest,
        audit: (rest.audit as Array<{ kind: string }>).filter((a) => a.kind !== 'engine_start'),
        fills: (rest.fills as Array<{ fillId: string; orderId: string }>).map((f) => ({ ...f, fillId: `${f.orderId}:${f.fillId.split(':').pop()}` })),
      };
    };
    const recorded = JSON.parse(fs.readFileSync(FIXTURE, 'utf8'));
    expect(comparable(snapshotOf(run))).toEqual(comparable(recorded));
  });
});
