// @vitest-environment node
/**
 * Engine version 6: a third rule kind, flip. The STF books enter when the SuperTrend direction of the
 * stored score row differs from the stored direction of the bar before and the trend reading of the
 * bar has the sign of the new direction. The dynamic twin leaves when the direction turns against
 * its position. The managed mechanics themselves are pinned in engine-managed.test.ts and
 * engine-v3.test.ts, the pure decisions in rules-flip.test.ts.
 */
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { TraderEngine } from './engine';
import type { PerpScoreOutcome } from './perp-score';
import { STF_RULE, STFD_RULE, type FlipRuleConfig } from './rules-flip';
import { BOOK_RULES, P1A_RULE, T80D_RULE, type BookRuleConfig, type TailRuleConfig } from './rules-tail';
import type { StopUnit } from './stop-unit';
import type { StopUnitsResult } from './stop-units';
import { TRADER_BOOKS } from './types';

const BAR = 14_400_000;
const T = Date.UTC(2026, 10, 16, 0); // close of the first signal bar
const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'];
const P1: TailRuleConfig = { ...P1A_RULE, lookbackBars: 20, minReadings: 10 };

const unit = (pct: number): StopUnit => ({ pct, medianTrueRangePct: pct / 2, ranges: 1000, flooredOrCapped: false });

/** A score row with a trend score and, when given, a SuperTrend direction. */
const scored = (barT: number, symbol: string, trend: number | null, dir: 1 | -1 | null, close = 100): PerpScoreOutcome => ({
  status: 'scored',
  symbol,
  interval: '4h',
  barT,
  score: 0,
  tier: 'neutral',
  confidence: 0.5,
  close,
  components:
    trend === null
      ? [{ category: 'momentum', score: 5, weight: 0.18 }]
      : [
          { category: 'trend', score: trend, weight: 0.27 },
          { category: 'momentum', score: 5, weight: 0.18 },
        ],
  inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
  ...(dir === null ? {} : { supertrendDir: dir }),
});

/** The stored direction of one coin's bar, as the engine or the seed wrote it. */
function storeDirection(setup: ReturnType<typeof makeTestSetup>, symbol: string, barT: number, value: 1 | -1) {
  setup.store.readings.push({
    symbol,
    interval: '4h',
    kind: 'supertrend',
    scorerVersion: SCORER_CONFIG_VERSION,
    barT,
    value,
    source: 'seed',
    candles: 500,
    createdAt: T - 1,
  });
}

/**
 * Books control, the rules given, manual. Sixty stored trend readings per coin (-10 to 9) for a tail
 * rule beside the flip books. Stop units of 2% for every coin. No direction is stored: a test stores
 * the directions it needs.
 */
function setupBooks(rules: BookRuleConfig[]) {
  const setup = makeTestSetup();
  const [control, manual] = setup.config.books;
  setup.config = {
    ...setup.config,
    books: [control, ...rules.map((rule) => ({ ...control, book: rule.book, rule })), manual],
  };
  for (const symbol of SYMBOLS) {
    for (let i = 0; i < 60; i++) {
      setup.store.readings.push({
        symbol,
        interval: '4h',
        kind: 'trend',
        scorerVersion: SCORER_CONFIG_VERSION,
        barT: T - BAR - (i + 1) * BAR,
        value: (i % 20) - 10,
        source: 'seed',
        candles: 500,
        createdAt: T - 1,
      });
    }
  }
  setup.deps = {
    ...setup.deps,
    stopUnits: async (): Promise<StopUnitsResult> => ({
      units: new Map<string, StopUnit | null>(SYMBOLS.map((s) => [s, unit(0.02)])),
      missing: [],
    }),
  };
  return setup;
}

async function tickAt(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine, t: number, btc: [number, number]) {
  setup.quotesMap.set('BTCUSDT', { bid: btc[0], ask: btc[1], t });
  setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t });
  setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.1, t });
  const report = await engine.tick(t);
  await engine.idle();
  return report;
}

/** Scores and evaluates the bar that opened at barT. */
async function runBar(
  setup: ReturnType<typeof makeTestSetup>,
  engine: TraderEngine,
  barT: number,
  outcomes: PerpScoreOutcome[],
  btc: [number, number] = [100.0, 100.2]
) {
  setup.setScoreOutcomes(outcomes);
  await tickAt(setup, engine, barT + BAR + 75_000, btc);
  await tickAt(setup, engine, barT + BAR + 76_000, btc);
}

type FlipCoin = { symbol: string; direction: number | null; previous: number | null; trend: number | null };
type EvaluateDetail = {
  ruleId: string;
  skips: Array<{ symbol: string; reason: string; score: number | null }>;
  scores: Array<{ symbol: string; score: number | null; status: string }>;
  tail?: unknown;
  flip: {
    direction: string;
    confirm: string;
    scorerVersion: number;
    historyTrusted: boolean;
    previousReadFailed: string[];
    coins: FlipCoin[];
    exits?: Array<{ positionId: string; symbol: string; side: string; direction: number | null; decision: string; why: string }>;
    stopUnits?: unknown;
  };
};
const evaluateRows = (setup: ReturnType<typeof makeTestSetup>, book: string) =>
  setup.store.audit.filter((a) => a.kind === 'evaluate' && a.book === book).map((a) => a.detail as EvaluateDetail);
const positionsOf = (setup: ReturnType<typeof makeTestSetup>, book: string) =>
  setup.store.positions.filter((p) => p.book === book).map((p) => `${p.symbol} ${p.side} ${p.status}`);
const ordersOf = (setup: ReturnType<typeof makeTestSetup>, book: string) => setup.store.orders.filter((o) => o.book === book);
/** Every read of a stored direction the engine asked for, as 'symbol barT'. */
function countDirectionReads(setup: ReturnType<typeof makeTestSetup>, fail?: (key: { symbol: string; barT: number }) => boolean) {
  const asked: string[] = [];
  const get = setup.store.getReading.bind(setup.store);
  setup.store.getReading = async (key) => {
    if (key.kind === 'supertrend') {
      asked.push(`${key.symbol} ${(key.barT - T) / BAR}`);
      if (fail?.(key)) {
        throw new Error('direction read down');
      }
    }
    return get(key);
  };
  return asked;
}

describe('engine version 6: the rules', () => {
  it('1. the STF twins are flip rules on the 4h bar, the static one traded as the control and the dynamic one with the version 3 plan and a direction exit', () => {
    expect(STF_RULE).toEqual({
      kind: 'flip',
      ruleId: 'stf-supertrend-flip-perp-4h',
      book: 'stf',
      interval: '4h',
      holdBars: 4,
      sizeFraction: 0.1,
      maxEntryDelayMs: 600_000,
    });
    expect(STFD_RULE).toEqual({
      ...STF_RULE,
      ruleId: 'stfd-supertrend-flip-managed-perp-4h',
      book: 'stfd',
      managed: { restMs: 900_000, stopUnits: 2, exit: 'direction', maxHoldBars: 6 },
    });
    // The plan of the other dynamic books, less the reading exit.
    const { exitShift, ...plan } = T80D_RULE.managed!;
    expect(exitShift).toBe(0.2);
    expect({ ...plan, exit: 'direction' }).toEqual(STFD_RULE.managed);
    // Sized and timed as P1-A.
    expect([STF_RULE.holdBars, STF_RULE.sizeFraction, STF_RULE.maxEntryDelayMs, STF_RULE.interval]).toEqual([
      P1A_RULE.holdBars,
      P1A_RULE.sizeFraction,
      P1A_RULE.maxEntryDelayMs,
      P1A_RULE.interval,
    ]);
    expect(BOOK_RULES.map((r) => r.book)).toEqual(['control', 'p1a', 't80', 't80d', 'pc90', 'pc90d', 'mt90', 'mt90d', 'stf', 'stfd']);
    expect(new Set(BOOK_RULES.map((r) => r.ruleId)).size).toBe(BOOK_RULES.length);
    expect(BOOK_RULES.filter((r) => r.kind === 'flip').map((r) => r.book)).toEqual(['stf', 'stfd']);
    // No tail rule carries a direction exit.
    expect(BOOK_RULES.filter((r) => r.kind === 'tail' && r.managed?.exit !== undefined)).toEqual([]);
    for (const rule of BOOK_RULES) {
      expect(TRADER_BOOKS).toContain(rule.book);
    }
  });

  it('2. the engine validates a flip rule: its hold and delay, its plan as a tail rule`s, a direction exit only on a flip rule and no exit shift on it', () => {
    const build = (rule: BookRuleConfig, withUnits = true) => {
      const setup = setupBooks([rule]);
      const deps = withUnits ? setup.deps : { ...setup.deps, stopUnits: undefined };
      return () => new TraderEngine(setup.config, deps);
    };
    const flip = (patch: Partial<FlipRuleConfig>): FlipRuleConfig => ({ ...STFD_RULE, ...patch });
    const plan = STFD_RULE.managed!;
    expect(build(STF_RULE)).not.toThrow();
    expect(build(STFD_RULE)).not.toThrow();
    expect(build(STF_RULE, false)).not.toThrow();
    // A managed flip rule without the direction exit leaves at its stop or its time limit only.
    expect(build(flip({ managed: { restMs: 900_000, stopUnits: 2, maxHoldBars: 6 } }))).not.toThrow();
    expect(build(flip({ holdBars: 0 }))).toThrow(/flip rule holdBars and maxEntryDelayMs/);
    expect(build(flip({ holdBars: Number.NaN }))).toThrow(RangeError);
    expect(build(flip({ maxEntryDelayMs: 0 }))).toThrow(/flip rule holdBars and maxEntryDelayMs/);
    expect(build(flip({ managed: { ...plan, exit: 'reading' } }))).toThrow(/managed exit of a flip rule must be 'direction'/);
    expect(build(flip({ managed: { ...plan, exitShift: 0.2 } }))).toThrow(/exitShift does not apply to a flip rule/);
    expect(build(flip({ managed: { ...plan, restMs: 0 } }))).toThrow(/managed restMs/);
    expect(build(flip({ managed: { ...plan, restMs: 3_600_001 } }))).toThrow(/managed restMs/);
    expect(build(flip({ managed: { ...plan, stopUnits: 3 as 2 } }))).toThrow(/stopUnits must be 2/);
    expect(build(flip({ managed: { ...plan, maxHoldBars: 1.5 } }))).toThrow(/maxHoldBars/);
    expect(build(STFD_RULE, false)).toThrow(/no stopUnits dependency/);
    // A tail rule keeps its reading exit: a direction exit on it is refused.
    const tail: TailRuleConfig = { ...T80D_RULE, book: 'stfd' };
    expect(build(tail)).not.toThrow();
    expect(build({ ...tail, managed: { ...tail.managed!, exit: 'reading' } })).not.toThrow();
    expect(build({ ...tail, managed: { ...tail.managed!, exit: 'direction' } })).toThrow(/managed exit of a tail rule must be 'reading'/);
  });
});

describe('engine version 6: the static STF book', () => {
  it('3. it enters a long on a turn up with the trend above 0 and a short on a turn down with the trend below 0, at market with the control`s time stop, and the evaluate row carries both directions and the trend of every coin', async () => {
    const setup = setupBooks([STF_RULE]);
    storeDirection(setup, 'BTCUSDT', T - 2 * BAR, -1);
    storeDirection(setup, 'ETHUSDT', T - 2 * BAR, 1);
    storeDirection(setup, 'SOLUSDT', T - 2 * BAR, 1);
    const asked = countDirectionReads(setup);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', 5, 1), scored(T - BAR, 'ETHUSDT', -3, -1), scored(T - BAR, 'SOLUSDT', 9, 1)]);

    expect(positionsOf(setup, 'stf')).toEqual(['BTCUSDT long open', 'ETHUSDT short open']);
    const [row] = evaluateRows(setup, 'stf');
    expect(row.ruleId).toBe('stf-supertrend-flip-perp-4h');
    expect('tail' in row).toBe(false);
    expect(row.flip).toEqual({
      direction: 'supertrend',
      confirm: 'trend',
      scorerVersion: SCORER_CONFIG_VERSION,
      historyTrusted: true,
      previousReadFailed: [],
      coins: [
        { symbol: 'BTCUSDT', direction: 1, previous: -1, trend: 5 },
        { symbol: 'ETHUSDT', direction: -1, previous: 1, trend: -3 },
        { symbol: 'SOLUSDT', direction: 1, previous: 1, trend: 9 },
      ],
    });
    expect(row.skips).toEqual([{ symbol: 'SOLUSDT', reason: 'no_flip', score: 9 }]);
    // The scores of a flip book's row are the trend readings it decided on, not the composite (0 here).
    expect(row.scores).toEqual([
      { symbol: 'BTCUSDT', score: 5, status: 'scored' },
      { symbol: 'ETHUSDT', score: -3, status: 'scored' },
      { symbol: 'SOLUSDT', score: 9, status: 'scored' },
    ]);

    const orders = ordersOf(setup, 'stf');
    expect(orders.map((o) => [o.symbol, o.side, o.type, o.status, o.ruleId, o.reason])).toEqual([
      ['BTCUSDT', 'buy', 'market', 'filled', 'stf-supertrend-flip-perp-4h', 'SuperTrend turned up on perp 4h bars, v8 trend 5.00 above 0'],
      ['ETHUSDT', 'sell', 'market', 'filled', 'stf-supertrend-flip-perp-4h', 'SuperTrend turned down on perp 4h bars, v8 trend -3.00 below 0'],
    ]);
    const btc = setup.store.positions.find((p) => p.book === 'stf' && p.symbol === 'BTCUSDT')!;
    expect(btc.exitPlan).toEqual({ timeStopAt: T + 4 * BAR, stopPrice: null });
    // The direction before is the stored one of exactly the bar before the signal bar, read once per coin.
    expect([...asked].filter((a) => a.endsWith(' -2')).sort()).toEqual(['BTCUSDT -2', 'ETHUSDT -2', 'SOLUSDT -2']);
    // No reading window is read for a flip rule.
    expect(setup.store.callHistory.some((c) => c.method === 'listReadingWindow')).toBe(false);
  });

  it('4. a turn against the trend, or with a trend of 0, enters nothing: trend_disagrees', async () => {
    const setup = setupBooks([STF_RULE]);
    storeDirection(setup, 'BTCUSDT', T - 2 * BAR, -1);
    storeDirection(setup, 'ETHUSDT', T - 2 * BAR, -1);
    storeDirection(setup, 'SOLUSDT', T - 2 * BAR, 1);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', -2, 1), scored(T - BAR, 'ETHUSDT', 0, 1), scored(T - BAR, 'SOLUSDT', 4, -1)]);
    expect(positionsOf(setup, 'stf')).toEqual([]);
    expect(evaluateRows(setup, 'stf')[0].skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'trend_disagrees', score: -2 },
      { symbol: 'ETHUSDT', reason: 'trend_disagrees', score: 0 },
      { symbol: 'SOLUSDT', reason: 'trend_disagrees', score: 4 },
    ]);
  });

  it('5. without a stored direction of the bar before, without a direction of the signal bar or without a trend reading there is no decision: no_direction, and a direction two bars back does not count', async () => {
    const setup = setupBooks([STF_RULE]);
    // BTC: a direction two bars before the signal bar only. ETH: its row has no direction. SOL: no trend.
    storeDirection(setup, 'BTCUSDT', T - 3 * BAR, -1);
    storeDirection(setup, 'ETHUSDT', T - 2 * BAR, -1);
    storeDirection(setup, 'SOLUSDT', T - 2 * BAR, 1);
    const asked = countDirectionReads(setup);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', 8, 1), scored(T - BAR, 'ETHUSDT', 8, null), scored(T - BAR, 'SOLUSDT', null, -1)]);
    expect(positionsOf(setup, 'stf')).toEqual([]);
    const [row] = evaluateRows(setup, 'stf');
    expect(row.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'no_direction', score: 8 },
      { symbol: 'ETHUSDT', reason: 'no_direction', score: 8 },
      { symbol: 'SOLUSDT', reason: 'no_direction', score: null },
    ]);
    expect(row.flip.coins).toEqual([
      { symbol: 'BTCUSDT', direction: 1, previous: null, trend: 8 },
      { symbol: 'ETHUSDT', direction: null, previous: null, trend: 8 },
      { symbol: 'SOLUSDT', direction: -1, previous: 1, trend: null },
    ]);
    expect(row.flip.previousReadFailed).toEqual([]);
    // A coin without a direction of its own is not asked for the one before.
    expect(asked.filter((a) => a.endsWith(' -2')).sort()).toEqual(['BTCUSDT -2', 'SOLUSDT -2']);
  });

  it('6. the direction the engine stored for a bar is the direction before of the next bar: a turn against it enters, with no seeded reading', async () => {
    const setup = setupBooks([STF_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', -6, -1), scored(T - BAR, 'ETHUSDT', 6, 1), scored(T - BAR, 'SOLUSDT', 6, 1)]);
    expect(positionsOf(setup, 'stf')).toEqual([]);
    expect(evaluateRows(setup, 'stf')[0].skips.map((k) => k.reason)).toEqual(['no_direction', 'no_direction', 'no_direction']);
    expect(
      setup.store.readings.filter((r) => r.kind === 'supertrend').map((r) => [r.symbol, r.barT, r.value, r.source])
    ).toEqual([
      ['BTCUSDT', T - BAR, -1, 'engine'],
      ['ETHUSDT', T - BAR, 1, 'engine'],
      ['SOLUSDT', T - BAR, 1, 'engine'],
    ]);
    await runBar(setup, engine, T, [scored(T, 'BTCUSDT', 6, 1), scored(T, 'ETHUSDT', 6, 1), scored(T, 'SOLUSDT', -6, -1)]);
    expect(positionsOf(setup, 'stf')).toEqual(['BTCUSDT long open', 'SOLUSDT short open']);
    expect(evaluateRows(setup, 'stf')[1].flip.coins).toEqual([
      { symbol: 'BTCUSDT', direction: 1, previous: -1, trend: 6 },
      { symbol: 'ETHUSDT', direction: 1, previous: 1, trend: 6 },
      { symbol: 'SOLUSDT', direction: -1, previous: 1, trend: -6 },
    ]);
    // A later turn of a coin the static book holds is position_open: no reversal before its time stop.
    await runBar(setup, engine, T + BAR, [scored(T + BAR, 'BTCUSDT', -6, -1), scored(T + BAR, 'ETHUSDT', 6, 1), scored(T + BAR, 'SOLUSDT', -6, -1)]);
    expect(evaluateRows(setup, 'stf')[2].skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'position_open', score: -6 },
      { symbol: 'ETHUSDT', reason: 'no_flip', score: 6 },
      { symbol: 'SOLUSDT', reason: 'position_open', score: -6 },
    ]);
    expect(positionsOf(setup, 'stf')).toEqual(['BTCUSDT long open', 'SOLUSDT short open']);
  });

  it('7. a direction before that cannot be read gives that coin no decision, named in the row and logged once, while the other coins trade, and both STF books share the one read', async () => {
    const setup = setupBooks([STF_RULE, STFD_RULE]);
    for (const symbol of SYMBOLS) {
      storeDirection(setup, symbol, T - 2 * BAR, -1);
    }
    const asked = countDirectionReads(setup, (key) => key.symbol === 'ETHUSDT' && key.barT === T - 2 * BAR);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', 5, 1), scored(T - BAR, 'ETHUSDT', 5, 1), scored(T - BAR, 'SOLUSDT', 5, 1)]);
    // One read per coin for the two books, the failed one too.
    expect(asked.filter((a) => a.endsWith(' -2')).sort()).toEqual(['BTCUSDT -2', 'ETHUSDT -2', 'SOLUSDT -2']);
    expect(setup.logs.filter((l) => l.data.event === 'previousDirection_failed').map((l) => [l.data.symbol, l.data.barT])).toEqual([['ETHUSDT', T - BAR]]);
    for (const book of ['stf', 'stfd']) {
      const [row] = evaluateRows(setup, book);
      expect(row.flip.previousReadFailed).toEqual(['ETHUSDT']);
      expect(row.skips).toContainEqual({ symbol: 'ETHUSDT', reason: 'no_direction', score: 5 });
      expect(row.flip.coins[1]).toEqual({ symbol: 'ETHUSDT', direction: 1, previous: null, trend: 5 });
    }
    expect(positionsOf(setup, 'stf')).toEqual(['BTCUSDT long open', 'SOLUSDT long open']);
    expect(ordersOf(setup, 'stfd').map((o) => [o.symbol, o.type, o.role])).toEqual([
      ['BTCUSDT', 'limit', 'entry'],
      ['SOLUSDT', 'limit', 'entry'],
    ]);
  });

  it('8. without the readings index (appendReadings false) the stored directions are not trusted: none is read and the STF book enters nothing', async () => {
    const setup = setupBooks([STF_RULE]);
    setup.config = { ...setup.config, appendReadings: false };
    for (const symbol of SYMBOLS) {
      storeDirection(setup, symbol, T - 2 * BAR, -1);
    }
    const asked = countDirectionReads(setup);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', 5, 1), scored(T - BAR, 'ETHUSDT', 5, 1), scored(T - BAR, 'SOLUSDT', 5, 1)]);
    expect(asked).toEqual([]);
    expect(positionsOf(setup, 'stf')).toEqual([]);
    const [row] = evaluateRows(setup, 'stf');
    expect(row.flip.historyTrusted).toBe(false);
    expect(row.flip.previousReadFailed).toEqual([]);
    expect(row.skips.map((k) => k.reason)).toEqual(['no_direction', 'no_direction', 'no_direction']);
    expect(row.flip.coins.map((c) => [c.direction, c.previous])).toEqual([
      [1, null],
      [1, null],
      [1, null],
    ]);
  });

  it('9. the control and P1-A trade a bar the same way with and without the STF books, and the same readings are stored', async () => {
    const outcomes = () => [scored(T - BAR, 'BTCUSDT', 8, 1), scored(T - BAR, 'ETHUSDT', 8, 1), scored(T - BAR, 'SOLUSDT', -9, -1)];
    const seed = (s: ReturnType<typeof makeTestSetup>) => {
      storeDirection(s, 'BTCUSDT', T - 2 * BAR, -1);
      storeDirection(s, 'ETHUSDT', T - 2 * BAR, 1);
      storeDirection(s, 'SOLUSDT', T - 2 * BAR, 1);
    };
    const without = setupBooks([P1]);
    seed(without);
    const engineA = new TraderEngine(without.config, without.deps);
    await engineA.start(T);
    await runBar(without, engineA, T - BAR, outcomes());

    const withBooks = setupBooks([P1, STF_RULE, STFD_RULE]);
    seed(withBooks);
    const engineB = new TraderEngine(withBooks.config, withBooks.deps);
    await engineB.start(T);
    await runBar(withBooks, engineB, T - BAR, outcomes());

    const rowsOf = (s: ReturnType<typeof makeTestSetup>, book: string) => ({
      orders: s.store.orders.filter((o) => o.book === book).map((o) => ({ ...o, orderId: '', positionId: '' })),
      positions: s.store.positions.filter((p) => p.book === book).map((p) => ({ ...p, positionId: '', entryOrderId: '' })),
      evaluate: s.store.audit.filter((a) => a.kind === 'evaluate' && a.book === book).map((a) => a.detail),
    });
    for (const book of ['control', 'p1a']) {
      expect(rowsOf(withBooks, book)).toEqual(rowsOf(without, book));
    }
    expect(without.store.orders.filter((o) => o.book === 'p1a')).toHaveLength(3);
    expect(positionsOf(withBooks, 'stf')).toEqual(['BTCUSDT long open', 'SOLUSDT short open']);
    expect(withBooks.store.readings.filter((r) => r.source === 'engine')).toEqual(without.store.readings.filter((r) => r.source === 'engine'));
    // A tail book's row has no flip block and a flip book's row no tail block.
    expect('flip' in (rowsOf(withBooks, 'p1a').evaluate[0] as object)).toBe(false);
    expect('tail' in (rowsOf(withBooks, 'stf').evaluate[0] as object)).toBe(false);
  });
});

describe('engine version 6: the dynamic STF book', () => {
  /** Bar 0: BTC turns up (the bar before was down) with a trend of 8, close 100.05. The limit fills as maker at 100. */
  async function openLong(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine) {
    storeDirection(setup, 'BTCUSDT', T - 2 * BAR, -1);
    storeDirection(setup, 'ETHUSDT', T - 2 * BAR, 1);
    storeDirection(setup, 'SOLUSDT', T - 2 * BAR, 1);
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 8, 1, 100.05), scored(T - BAR, 'ETHUSDT', 0, 1, 50), scored(T - BAR, 'SOLUSDT', 0, 1, 20)]);
    await tickAt(setup, engine, T + 75_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 76_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 77_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 78_000, [99.7, 99.8]);
    setup.setScoreOutcomes([]);
    return setup.store.positions.find((p) => p.book === 'stfd' && p.symbol === 'BTCUSDT')!;
  }
  const quiet = (barT: number): PerpScoreOutcome[] => [scored(barT, 'ETHUSDT', 0, 1, 50), scored(barT, 'SOLUSDT', 0, 1, 20)];

  it('10. it enters by a post-only limit at the signal close with the turn in its reason, the stop set from the fill and the hold of 6 bars, and its row names the stop units', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    expect(position).toMatchObject({ side: 'long', entryPrice: 100, status: 'open' });
    expect(position.exitPlan).toEqual({ timeStopAt: T + 6 * BAR, stopPrice: 98 });
    const [entry] = ordersOf(setup, 'stfd');
    expect(entry).toMatchObject({ role: 'entry', type: 'limit', status: 'filled', limitPrice: 100, ruleId: 'stfd-supertrend-flip-managed-perp-4h' });
    expect(entry.reason).toBe('SuperTrend turned up on perp 4h bars, v8 trend 8.00 above 0');
    const [row] = evaluateRows(setup, 'stfd');
    expect(row.flip.exits).toEqual([]);
    expect(row.flip.stopUnits).toEqual({ units: { BTCUSDT: 0.02, ETHUSDT: 0.02, SOLUSDT: 0.02 }, missing: [] });
    expect(row.skips).toEqual([
      { symbol: 'ETHUSDT', reason: 'no_flip', score: 0 },
      { symbol: 'SOLUSDT', reason: 'no_flip', score: 0 },
    ]);
  });

  it('11. the direction exit: the long holds while the direction stays up, and a turn down rests a limit exit at the touch with the direction in its reason; with the trend still above 0 no short follows', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);

    // Bar 1: still up, the trend far below 0. The trend never closes the position: only the direction does.
    await runBar(setup, engine, T, [scored(T, 'BTCUSDT', -9, 1, 101), ...quiet(T)], [101.0, 101.2]);
    expect(evaluateRows(setup, 'stfd')[1].flip.exits).toEqual([
      { positionId: position.positionId, symbol: 'BTCUSDT', side: 'long', direction: 1, decision: 'hold', why: 'same' },
    ]);
    expect(evaluateRows(setup, 'stfd')[1].skips[0]).toEqual({ symbol: 'BTCUSDT', reason: 'position_open', score: -9 });
    expect(ordersOf(setup, 'stfd').filter((o) => o.role === 'exit')).toEqual([]);
    expect(position.status).toBe('open');

    // Bar 2: the direction turns down, the trend is above 0.
    await runBar(setup, engine, T + BAR, [scored(T + BAR, 'BTCUSDT', 3, -1, 101), ...quiet(T + BAR)], [101.0, 101.2]);
    const row = evaluateRows(setup, 'stfd')[2];
    expect(row.flip.exits).toEqual([
      { positionId: position.positionId, symbol: 'BTCUSDT', side: 'long', direction: -1, decision: 'close', why: 'turned' },
    ]);
    expect(row.skips[0]).toEqual({ symbol: 'BTCUSDT', reason: 'trend_disagrees', score: 3 });
    const exit = ordersOf(setup, 'stfd').find((o) => o.role === 'exit')!;
    expect(exit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 101.2, reason: 'direction turned: SuperTrend down' });
    expect(setup.store.audit.filter((a) => a.kind === 'reentry_planned')).toEqual([]);
    await tickAt(setup, engine, T + 2 * BAR + 77_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 2 * BAR + 78_000, [101.4, 101.5]);
    expect(position).toMatchObject({ status: 'closed', exitPrice: 101.2, exitReason: 'direction turned: SuperTrend down' });
    expect(positionsOf(setup, 'stfd')).toEqual(['BTCUSDT long closed']);
  });

  it('12. a bar without a direction holds the position, and so does a direction before that cannot be read: the exit needs only the bar`s own direction', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await runBar(setup, engine, T, [scored(T, 'BTCUSDT', 5, null, 101), ...quiet(T)], [101.0, 101.2]);
    expect(evaluateRows(setup, 'stfd')[1].flip.exits).toEqual([
      { positionId: position.positionId, symbol: 'BTCUSDT', side: 'long', direction: null, decision: 'hold', why: 'no_direction' },
    ]);
    expect(position.status).toBe('open');
    // Bar 2 turns down, and every read of a direction before fails.
    countDirectionReads(setup, () => true);
    await runBar(setup, engine, T + BAR, [scored(T + BAR, 'BTCUSDT', -5, -1, 101), ...quiet(T + BAR)], [101.0, 101.2]);
    const row = evaluateRows(setup, 'stfd')[2];
    expect(row.flip.previousReadFailed).toEqual(['BTCUSDT', 'ETHUSDT', 'SOLUSDT']);
    expect(row.flip.exits).toMatchObject([{ positionId: position.positionId, decision: 'close', why: 'turned' }]);
    // The turn down is no entry without the direction before: the exit rests alone, with no re-entry planned.
    expect(row.skips[0]).toEqual({ symbol: 'BTCUSDT', reason: 'no_direction', score: -5 });
    expect(ordersOf(setup, 'stfd').filter((o) => o.role === 'exit').map((o) => [o.type, o.status, o.reason])).toEqual([
      ['limit', 'resting', 'direction turned: SuperTrend down'],
    ]);
    expect(setup.store.audit.filter((a) => a.kind === 'reentry_planned')).toEqual([]);
  });

  it('13. a turn down with the trend below 0 reverses: the direction exit goes to market once its cancel lands and the short follows at market in the same tick', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await runBar(setup, engine, T, [scored(T, 'BTCUSDT', -4, -1, 101), ...quiet(T)], [101.0, 101.2]);
    expect(setup.store.audit.filter((a) => a.book === 'stfd' && a.kind === 'reentry_planned').map((a) => a.detail)).toEqual([
      { symbol: 'BTCUSDT', positionId: position.positionId, exitOrderId: expect.any(String), side: 'short', signalBarT: T },
    ]);
    // The direction before of bar 1 is the one the engine stored for bar 0.
    expect(evaluateRows(setup, 'stfd')[1].flip.coins[0]).toEqual({ symbol: 'BTCUSDT', direction: -1, previous: 1, trend: -4 });
    const report = await tickAt(setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    expect(report.entries).toBe(1);
    expect(report.exits).toBe(1);
    expect(position).toMatchObject({ status: 'closed', exitReason: 'direction turned: SuperTrend down' });
    const exitOrders = ordersOf(setup, 'stfd').filter((o) => o.role === 'exit');
    expect(exitOrders.map((o) => [o.type, o.status])).toEqual([
      ['limit', 'cancelled'],
      ['market', 'filled'],
    ]);
    expect(exitOrders[0].closeReason).toBe('cancelled: signal');
    expect(exitOrders[1].replacesOrderId).toBe(exitOrders[0].orderId);
    const short = setup.store.positions.find((p) => p.book === 'stfd' && p.status === 'open')!;
    expect(short).toMatchObject({ side: 'short', exitPlan: { timeStopAt: T + BAR + 6 * BAR, stopPrice: 103 } });
    const reentry = ordersOf(setup, 'stfd').find((o) => o.role === 'entry' && o.positionId === short.positionId)!;
    expect(reentry.type).toBe('market');
    expect(reentry.reason).toBe('SuperTrend turned down on perp 4h bars, v8 trend -4.00 below 0; market after the earlier position closed');
  });

  it('17. a kill while a direction exit rests: it is an information exit, cancelled with trigger info and lost, and the position stays open', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await runBar(setup, engine, T, [scored(T, 'BTCUSDT', 3, -1, 101), ...quiet(T)], [101.0, 101.2]);
    expect(ordersOf(setup, 'stfd').filter((o) => o.role === 'exit').map((o) => o.status)).toEqual(['resting']);
    setup.store.state.killed = true;
    await tickAt(setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 78_000, [101.0, 101.2]);
    const audit = (kind: string) => setup.store.audit.filter((a) => a.book === 'stfd' && a.kind === kind).map((a) => a.detail);
    expect(audit('exit_cancelled')).toMatchObject([{ cause: 'kill', trigger: 'info' }]);
    expect(audit('exit_lost').map((d) => (d as { cause: string }).cause)).toEqual(['kill']);
    expect(position.status).toBe('open');
  });

  /** Bar 0: BTC turns down (the bar before was up) with a trend of -8, close 99.95. The limit fills as maker at 100. */
  async function openShort(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine) {
    storeDirection(setup, 'BTCUSDT', T - 2 * BAR, 1);
    storeDirection(setup, 'ETHUSDT', T - 2 * BAR, 1);
    storeDirection(setup, 'SOLUSDT', T - 2 * BAR, 1);
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', -8, -1, 99.95), scored(T - BAR, 'ETHUSDT', 0, 1, 50), scored(T - BAR, 'SOLUSDT', 0, 1, 20)]);
    await tickAt(setup, engine, T + 75_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 76_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 77_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 78_000, [100.2, 100.3]);
    setup.setScoreOutcomes([]);
    return setup.store.positions.find((p) => p.book === 'stfd' && p.symbol === 'BTCUSDT')!;
  }

  it('18. a short leaves when the direction turns up, by a limit at the bid, and with the trend above 0 the long follows as a re-entry whose audit row names the coin', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openShort(setup, engine);
    expect(position).toMatchObject({ side: 'short', entryPrice: 100, exitPlan: { timeStopAt: T + 6 * BAR, stopPrice: 102 } });
    // Bar 1 turns up with the trend still below 0: the exit only.
    await runBar(setup, engine, T, [scored(T, 'BTCUSDT', -3, 1, 99), ...quiet(T)], [99.0, 99.2]);
    expect(evaluateRows(setup, 'stfd')[1].flip.exits).toEqual([
      { positionId: position.positionId, symbol: 'BTCUSDT', side: 'short', direction: 1, decision: 'close', why: 'turned' },
    ]);
    const exit = ordersOf(setup, 'stfd').find((o) => o.role === 'exit')!;
    expect(exit).toMatchObject({ side: 'buy', type: 'limit', status: 'resting', limitPrice: 99.0, reason: 'direction turned: SuperTrend up' });
    expect(setup.store.audit.filter((a) => a.kind === 'reentry_planned')).toEqual([]);

    // The same turn with the trend above 0 is also a long signal: the re-entry is planned for the coin.
    const reversing = setupBooks([STFD_RULE]);
    const second = new TraderEngine(reversing.config, reversing.deps);
    await second.start(T);
    const short = await openShort(reversing, second);
    await runBar(reversing, second, T, [scored(T, 'BTCUSDT', 4, 1, 99), ...quiet(T)], [99.0, 99.2]);
    const planned = reversing.store.audit.filter((a) => a.kind === 'reentry_planned');
    expect(planned.map((a) => [a.book, a.symbol, (a.detail as { side: string; positionId: string }).side, (a.detail as { positionId: string }).positionId])).toEqual([
      ['stfd', 'BTCUSDT', 'long', short.positionId],
    ]);
  });

  it('19. the direction exit needs no trend reading: a long leaves on a turn down of a bar whose row has none, and nothing is entered on it', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await runBar(setup, engine, T, [scored(T, 'BTCUSDT', null, -1, 101), ...quiet(T)], [101.0, 101.2]);
    const row = evaluateRows(setup, 'stfd')[1];
    expect(row.flip.exits).toMatchObject([{ positionId: position.positionId, direction: -1, decision: 'close', why: 'turned' }]);
    expect(row.skips[0]).toEqual({ symbol: 'BTCUSDT', reason: 'no_direction', score: null });
    expect(ordersOf(setup, 'stfd').filter((o) => o.role === 'exit').map((o) => [o.type, o.status, o.reason])).toEqual([
      ['limit', 'resting', 'direction turned: SuperTrend down'],
    ]);
  });

  it('20. never two exits for one position: a turn on the bar of the time limit, while the time-limit exit rests, is held as exit_pending', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    for (let k = 0; k < 5; k++) {
      await runBar(setup, engine, T + k * BAR, [scored(T + k * BAR, 'BTCUSDT', 5, 1, 101), ...quiet(T + k * BAR)], [101.0, 101.2]);
    }
    expect(position.status).toBe('open');
    // The time limit at the close of the sixth bar: the limit exit rests before the bar is evaluated.
    await tickAt(setup, engine, T + 6 * BAR + 1_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 6 * BAR + 2_000, [101.0, 101.2]);
    expect(ordersOf(setup, 'stfd').filter((o) => o.role === 'exit').map((o) => [o.status, o.reason])).toEqual([['resting', 'time stop reached']]);
    // That bar turns down, with the trend above 0 (no new signal).
    await runBar(setup, engine, T + 5 * BAR, [scored(T + 5 * BAR, 'BTCUSDT', 3, -1, 101), ...quiet(T + 5 * BAR)], [101.0, 101.2]);
    const rows = evaluateRows(setup, 'stfd');
    expect(rows[rows.length - 1].flip.exits).toEqual([
      { positionId: position.positionId, symbol: 'BTCUSDT', side: 'long', direction: -1, decision: 'hold', why: 'exit_pending' },
    ]);
    expect(ordersOf(setup, 'stfd').filter((o) => o.role === 'exit').map((o) => [o.type, o.status, o.reason])).toEqual([
      ['limit', 'resting', 'time stop reached'],
    ]);
  });

  it('21. a stop that is cancelling the resting exit on the evaluation tick keeps the coin closed to a new signal: position_open, no re-entry planned, one market close', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    for (let k = 0; k < 5; k++) {
      await runBar(setup, engine, T + k * BAR, [scored(T + k * BAR, 'BTCUSDT', 5, 1, 101), ...quiet(T + k * BAR)], [101.0, 101.2]);
    }
    await tickAt(setup, engine, T + 6 * BAR + 1_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 6 * BAR + 2_000, [101.0, 101.2]); // the time-limit exit rests
    // The sixth bar turns down with the trend below 0 (a short signal), and on the tick that evaluates
    // it the stop of the long (98) is touched: the stop cancels the resting exit first.
    setup.setScoreOutcomes([scored(T + 5 * BAR, 'BTCUSDT', -4, -1, 101), ...quiet(T + 5 * BAR)]);
    await tickAt(setup, engine, T + 6 * BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 6 * BAR + 76_000, [97.9, 98.0]);
    expect(setup.logs.some((l) => l.data.event === 'pending_exit_cancel' && l.data.cause === 'stop')).toBe(true);
    const rows = evaluateRows(setup, 'stfd');
    expect(rows[rows.length - 1].skips[0]).toEqual({ symbol: 'BTCUSDT', reason: 'position_open', score: -4 });
    expect(setup.store.audit.filter((a) => a.kind === 'reentry_planned')).toEqual([]);
    await tickAt(setup, engine, T + 6 * BAR + 77_000, [97.9, 98.0]);
    expect(position).toMatchObject({ status: 'closed', exitReason: 'protective stop' });
    expect(ordersOf(setup, 'stfd').filter((o) => o.role === 'exit').map((o) => [o.type, o.status])).toEqual([
      ['limit', 'cancelled'],
      ['market', 'filled'],
    ]);
    expect(positionsOf(setup, 'stfd')).toEqual(['BTCUSDT long closed']);
  });

  it('22. a bar evaluated too late to be entered asks for no direction before, and its direction exit still runs', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    const asked = countDirectionReads(setup);
    // Bar 1 is scored 11 minutes after its close: every coin is late.
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', -4, -1, 101), ...quiet(T)]);
    await tickAt(setup, engine, T + BAR + 660_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 661_000, [101.0, 101.2]);
    const row = evaluateRows(setup, 'stfd')[1];
    expect(row.skips.map((k) => k.reason)).toEqual(['late', 'late', 'late']);
    expect(row.flip.previousReadFailed).toEqual([]);
    expect(asked.filter((a) => a.endsWith(' -1'))).toEqual([]);
    expect(row.flip.exits).toMatchObject([{ positionId: position.positionId, decision: 'close', why: 'turned' }]);
    expect(setup.store.audit.filter((a) => a.kind === 'reentry_planned')).toEqual([]);

    // Exactly 10 minutes after the close is still in time: the direction before is read and the turn enters.
    const onTime = setupBooks([STF_RULE]);
    storeDirection(onTime, 'BTCUSDT', T - 2 * BAR, -1);
    const second = new TraderEngine(onTime.config, onTime.deps);
    await second.start(T);
    onTime.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 5, 1)]);
    await tickAt(onTime, second, T + 599_000, [100.0, 100.2]);
    await tickAt(onTime, second, T + 600_000, [100.0, 100.2]);
    expect(evaluateRows(onTime, 'stf')[0].flip.coins).toEqual([{ symbol: 'BTCUSDT', direction: 1, previous: -1, trend: 5 }]);
    expect(positionsOf(onTime, 'stf')).toEqual(['BTCUSDT long open']);
  });

  it('14. the protective stop of the dynamic STF book fires at market, and a kill holds it with one log line', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await tickAt(setup, engine, T + 79_000, [98.1, 98.2]);
    expect(position.status).toBe('open');
    const report = await tickAt(setup, engine, T + 80_000, [98.0, 98.1]);
    expect(report.exits).toBe(1);
    expect(position).toMatchObject({ status: 'closed', exitReason: 'protective stop' });

    const held = setupBooks([STFD_RULE]);
    const heldEngine = new TraderEngine(held.config, held.deps);
    await heldEngine.start(T);
    const heldPosition = await openLong(held, heldEngine);
    held.store.state.killed = true;
    await tickAt(held, heldEngine, T + 79_000, [97.0, 97.1]);
    await tickAt(held, heldEngine, T + 80_000, [97.0, 97.1]);
    expect(heldPosition.status).toBe('open');
    expect(ordersOf(held, 'stfd').filter((o) => o.role === 'exit')).toEqual([]);
    expect(held.logs.filter((l) => l.data.event === 'stop_held_by_kill').map((l) => [l.data.book, l.data.positionId])).toEqual([['stfd', heldPosition.positionId]]);
  });

  it('15. the time limit of 6 bars leaves by a limit at the touch, as for every dynamic book, and no stop unit means no entry', async () => {
    const setup = setupBooks([STFD_RULE]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await tickAt(setup, engine, T + 6 * BAR, [101.0, 101.2]);
    const exit = ordersOf(setup, 'stfd').find((o) => o.role === 'exit')!;
    expect(exit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 101.2, reason: 'time stop reached' });
    expect(position.status).toBe('open');

    const noUnits = setupBooks([STFD_RULE]);
    noUnits.deps = {
      ...noUnits.deps,
      stopUnits: async (): Promise<StopUnitsResult> => ({
        units: new Map<string, StopUnit | null>([['BTCUSDT', null]]),
        missing: [{ symbol: 'BTCUSDT', reason: 'no_unit', detail: 'test' }],
      }),
    };
    const second = new TraderEngine(noUnits.config, noUnits.deps);
    await second.start(T);
    storeDirection(noUnits, 'BTCUSDT', T - 2 * BAR, -1);
    await runBar(noUnits, second, T - BAR, [scored(T - BAR, 'BTCUSDT', 8, 1, 100.05)]);
    expect(evaluateRows(noUnits, 'stfd')[0].skips).toContainEqual({ symbol: 'BTCUSDT', reason: 'no_stop_unit', score: 8 });
    expect(ordersOf(noUnits, 'stfd')).toEqual([]);
  });

  it('16. a managed flip rule without the direction exit never leaves on a turn: no exits block in its row and the position stays open', async () => {
    const plain: FlipRuleConfig = { ...STFD_RULE, managed: { restMs: 900_000, stopUnits: 2, maxHoldBars: 6 } };
    const setup = setupBooks([plain]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await runBar(setup, engine, T, [scored(T, 'BTCUSDT', 3, -1, 101), ...quiet(T)], [101.0, 101.2]);
    const row = evaluateRows(setup, 'stfd')[1];
    expect('exits' in row.flip).toBe(false);
    expect(row.skips[0]).toEqual({ symbol: 'BTCUSDT', reason: 'position_open', score: 3 });
    expect(position.status).toBe('open');
    expect(ordersOf(setup, 'stfd').filter((o) => o.role === 'exit')).toEqual([]);
  });
});
