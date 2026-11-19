// @vitest-environment node
/**
 * Engine version 4: a tail rule ranks the reading its config names. The PC90 books rank the price
 * composite `price4` of the stored score row against the stored price4 readings, at entry and at the
 * information exit, and never the trend. The managed mechanics themselves (limit entry, stop, exits)
 * are pinned in engine-managed.test.ts and engine-v3.test.ts.
 */
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { TraderEngine } from './engine';
import type { PerpScoreOutcome } from './perp-score';
import { price4OfComponents } from './reading-kinds';
import {
  BOOK_RULES,
  P1A_RULE,
  PC90_RULE,
  PC90D_RULE,
  T80_RULE,
  T80D_RULE,
  TAIL_READING_KINDS,
  TAIL_READING_LABELS,
  tailReasonText,
  type TailRuleConfig,
} from './rules-tail';
import type { StopUnit } from './stop-unit';
import type { StopUnitsResult } from './stop-units';
import { tailCutoffs } from './tail';
import { TRADER_BOOKS, type ReadingKind, type TraderBook, type TraderOrderRecord } from './types';

const BAR = 14_400_000;
const T = Date.UTC(2026, 10, 16, 0); // close of the first signal bar
const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'];

/** The rules of the tests: the production rules over a 20-bar window. */
const SHORT = { lookbackBars: 20, minReadings: 10 };
const TREND: TailRuleConfig = { ...T80_RULE, ...SHORT };
const PC: TailRuleConfig = { ...PC90_RULE, ...SHORT };
const PCD: TailRuleConfig = { ...PC90D_RULE, ...SHORT };

const unit = (pct: number): StopUnit => ({ pct, medianTrueRangePct: pct / 2, ranges: 1000, flooredOrCapped: false });

/**
 * A score row with a trend and a price composite of one's choosing: momentum and volatility are 0 and
 * the volume score is set so that (3 trend + 2 momentum + volume + volatility) / 7 is the composite.
 */
const scored = (barT: number, symbol: string, trend: number, composite: number | null, close = 100): PerpScoreOutcome => ({
  status: 'scored',
  symbol,
  interval: '4h',
  barT,
  score: 0,
  tier: 'neutral',
  confidence: 0.5,
  close,
  components:
    composite === null
      ? [
          { category: 'trend', score: trend, weight: 0.27 },
          { category: 'momentum', score: 0, weight: 0.18 },
          { category: 'volatility', score: 0, weight: 0.09 },
        ]
      : [
          { category: 'trend', score: trend, weight: 0.27 },
          { category: 'momentum', score: 0, weight: 0.18 },
          { category: 'volume', score: 7 * composite - 3 * trend, weight: 0.09 },
          { category: 'volatility', score: 0, weight: 0.09 },
        ],
  inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
});

/** The composite the engine reads from a scripted row (the same function, so the same floating point number). */
const compositeOf = (o: PerpScoreOutcome): number => {
  if (o.status !== 'scored') throw new Error('not scored');
  const value = price4OfComponents(o.components);
  if (value === null) throw new Error('no composite');
  return value;
};

/**
 * Sixty stored readings per coin and kind before the first signal bar. Trend: -10 to 9, so in any 20
 * bars the 80th percentile is 5.2 and the 20th -6.2. Price composite: -20 to 18 in steps of 2, so the
 * 90th percentile is 14.2, the 10th -16.2, the 70th 6.6 and the 30th -8.6.
 */
function seedReadings(setup: ReturnType<typeof makeTestSetup>, kinds: readonly ReadingKind[] = ['trend', 'price4']) {
  for (const symbol of SYMBOLS) {
    for (let i = 0; i < 60; i++) {
      for (const kind of kinds) {
        setup.store.readings.push({
          symbol,
          interval: '4h',
          kind,
          scorerVersion: SCORER_CONFIG_VERSION,
          barT: T - BAR - (i + 1) * BAR,
          value: kind === 'trend' ? (i % 20) - 10 : 2 * ((i % 20) - 10),
          source: 'seed',
          candles: 500,
          createdAt: T - 1,
        });
      }
    }
  }
}

function setupBooks(rules: TailRuleConfig[], units?: Map<string, StopUnit | null>) {
  const setup = makeTestSetup();
  const [control, manual] = setup.config.books;
  setup.config = {
    ...setup.config,
    books: [control, ...rules.map((rule) => ({ ...control, book: rule.book, rule })), manual],
  };
  seedReadings(setup);
  const byCoin = units ?? new Map<string, StopUnit | null>(SYMBOLS.map((s) => [s, unit(0.02)]));
  setup.deps = {
    ...setup.deps,
    stopUnits: async (): Promise<StopUnitsResult> => ({ units: new Map(byCoin), missing: [] }),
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
async function runBar(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine, barT: number, outcomes: PerpScoreOutcome[]) {
  setup.setScoreOutcomes(outcomes);
  await tickAt(setup, engine, barT + BAR + 75_000, [100.0, 100.2]);
  await tickAt(setup, engine, barT + BAR + 76_000, [100.0, 100.2]);
}

type EvaluateDetail = {
  ruleId: string;
  skips: Array<{ symbol: string; reason: string; score: number | null }>;
  scores: Array<{ symbol: string; score: number | null; status: string }>;
  tail: {
    reading: string;
    windowReadFailed: string[];
    coins: Array<{ symbol: string; reading: number | null; upper: number | null; lower: number | null; readingsUsed: number }>;
    exits?: Array<{ positionId: string; decision: string; why: string; reading: number | null }>;
  };
};
const evaluateRows = (setup: ReturnType<typeof makeTestSetup>, book: string) =>
  setup.store.audit.filter((a) => a.kind === 'evaluate' && a.book === book).map((a) => a.detail as EvaluateDetail);
const positionsOf = (setup: ReturnType<typeof makeTestSetup>, book: string) =>
  setup.store.positions.filter((p) => p.book === book).map((p) => `${p.symbol} ${p.side}`);
const windowReads = (setup: ReturnType<typeof makeTestSetup>) =>
  setup.store.callHistory
    .filter((c) => c.method === 'listReadingWindow')
    .map((c) => `${(c.args as { symbol: string }).symbol} ${(c.args as { kind: string }).kind}`);

describe('engine version 4: the rules', () => {
  it('1. the PC90 twins are the price composite at the 90th and 10th percentiles of 1,080 bars, the static one traded as the control and the dynamic one with the version 3 plan unchanged', () => {
    expect(PC90_RULE).toEqual({
      kind: 'tail',
      ruleId: 'pc90-price4-tail-perp-4h',
      book: 'pc90',
      interval: '4h',
      reading: 'price4',
      lookbackBars: 1080,
      minReadings: 540,
      upperQ: 0.9,
      lowerQ: 0.1,
      holdBars: 4,
      sizeFraction: 0.1,
      maxEntryDelayMs: 600_000,
    });
    expect(PC90D_RULE).toEqual({
      ...PC90_RULE,
      ruleId: 'pc90d-price4-tail-managed-perp-4h',
      book: 'pc90d',
      managed: { restMs: 900_000, stopUnits: 2, exitShift: 0.2, maxHoldBars: 6 },
    });
    // The managed plan is the one of T80-DYN, and the size, hold and delay those of P1-A.
    expect(PC90D_RULE.managed).toEqual(T80D_RULE.managed);
    for (const key of ['lookbackBars', 'minReadings', 'upperQ', 'lowerQ', 'holdBars', 'sizeFraction', 'maxEntryDelayMs', 'interval'] as const) {
      expect(PC90_RULE[key]).toBe(P1A_RULE[key]);
    }
    // The rules of version 4 follow those of versions 1 to 3 (later versions add theirs after them).
    expect(BOOK_RULES.map((r) => r.book).slice(0, 6)).toEqual(['control', 'p1a', 't80', 't80d', 'pc90', 'pc90d']);
    expect(new Set(BOOK_RULES.map((r) => r.ruleId)).size).toBe(BOOK_RULES.length);
    // The rules of versions 2 and 3 still rank the trend.
    expect([P1A_RULE.reading, T80_RULE.reading, T80D_RULE.reading]).toEqual(['trend', 'trend', 'trend']);
  });

  it('2. an entry reason names the reading of its rule, and the trend text is the one stored since version 2', () => {
    expect(TAIL_READING_KINDS).toEqual(['trend', 'price4', 'momentum']);
    expect(TAIL_READING_LABELS).toEqual({ trend: 'v8 trend', price4: 'v8 price composite', momentum: 'v8 momentum' });
    const args = { side: 'long' as const, reading: 41.2, cutoff: 37.85 };
    expect(tailReasonText({ config: P1A_RULE, ...args })).toBe('v8 trend on perp 4h bars 41.20 above its 180-day 90th percentile 37.85');
    expect(tailReasonText({ config: PC90_RULE, ...args })).toBe('v8 price composite on perp 4h bars 41.20 above its 180-day 90th percentile 37.85');
    expect(tailReasonText({ config: { ...PC90_RULE, reading: 'momentum' }, side: 'short', reading: -3, cutoff: -2.5 })).toBe(
      'v8 momentum on perp 4h bars -3.00 below its 180-day 10th percentile -2.50'
    );
    // A config that names no reading is the trend (callers from before the kinds).
    const { interval, lookbackBars, upperQ, lowerQ } = P1A_RULE;
    expect(tailReasonText({ config: { interval, lookbackBars, upperQ, lowerQ }, ...args })).toBe(
      'v8 trend on perp 4h bars 41.20 above its 180-day 90th percentile 37.85'
    );
    expect(() => tailReasonText({ config: { ...P1A_RULE, reading: 'supertrend' as never }, ...args })).toThrow(RangeError);
  });

  it('3. the engine accepts a tail rule on trend, price4 or momentum and refuses any other reading', () => {
    const make = (reading: unknown) => {
      const setup = setupBooks([{ ...PC, reading: reading as TailRuleConfig['reading'] }]);
      return () => new TraderEngine(setup.config, setup.deps);
    };
    for (const reading of TAIL_READING_KINDS) {
      expect(make(reading)).not.toThrow();
    }
    for (const reading of ['supertrend', 'volume', '', undefined, null]) {
      expect(make(reading)).toThrow('tail rule window parameters are not valid');
    }
  });
});

describe('engine version 4: a book ranks its own reading', () => {
  // The trend and the composite disagree on purpose. Trend cutoffs 5.2 and -6.2, composite cutoffs 14.2 and -16.2.
  const bar0 = () => [
    // The trend is in its tail, the composite inside its cutoffs.
    scored(T - BAR, 'BTCUSDT', 8, 10),
    // The other way round.
    scored(T - BAR, 'ETHUSDT', 0, 15),
    // Both below their lower cutoff and below 0.
    scored(T - BAR, 'SOLUSDT', -9, -17),
  ];

  it('4. the static PC90 book enters where the price composite is in its tail of the stored price4 readings, the trend book where the trend is in its tail of the stored trend readings', async () => {
    const setup = setupBooks([TREND, PC]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const outcomes = bar0();
    await runBar(setup, engine, T - BAR, outcomes);

    expect(positionsOf(setup, 't80')).toEqual(['BTCUSDT long', 'SOLUSDT short']);
    expect(positionsOf(setup, 'pc90')).toEqual(['ETHUSDT long', 'SOLUSDT short']);

    const [row] = evaluateRows(setup, 'pc90');
    expect(row.ruleId).toBe('pc90-price4-tail-perp-4h');
    expect(row.tail.reading).toBe('price4');
    expect(row.tail.coins.map((c) => [c.symbol, c.reading, c.readingsUsed])).toEqual([
      ['BTCUSDT', compositeOf(outcomes[0]), 20],
      ['ETHUSDT', compositeOf(outcomes[1]), 20],
      ['SOLUSDT', compositeOf(outcomes[2]), 20],
    ]);
    for (const coin of row.tail.coins) {
      expect(coin.upper).toBeCloseTo(14.2, 9);
      expect(coin.lower).toBeCloseTo(-16.2, 9);
    }
    expect(compositeOf(outcomes[0])).toBeCloseTo(10, 9);
    expect(row.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'inside_cutoffs', score: compositeOf(outcomes[0]) }]);
    // The scores of the audit row are the values the rule decided on: the composites, not the trends.
    expect(row.scores.map((s) => s.score)).toEqual(outcomes.map(compositeOf));

    const [trendRow] = evaluateRows(setup, 't80');
    expect(trendRow.tail.reading).toBe('trend');
    expect(trendRow.tail.coins.map((c) => c.reading)).toEqual([8, 0, -9]);
    expect(trendRow.tail.coins[0].upper).toBeCloseTo(5.2, 9);

    const entries = setup.store.orders.filter((o) => o.book === 'pc90');
    expect(entries.map((o) => [o.symbol, o.side, o.type, o.status, o.ruleId])).toEqual([
      ['ETHUSDT', 'buy', 'market', 'filled', 'pc90-price4-tail-perp-4h'],
      ['SOLUSDT', 'sell', 'market', 'filled', 'pc90-price4-tail-perp-4h'],
    ]);
    // 20 bars of 4h are 3.3 days.
    expect(entries[0].reason).toMatch(/^v8 price composite on perp 4h bars 15\.00 above its 3\.3-day 90th percentile 14\.20$/);
    expect(entries[1].reason).toMatch(/^v8 price composite on perp 4h bars -17\.00 below its 3\.3-day 10th percentile -16\.20$/);
    // As the control: a time stop 16 hours after the entry bar opened, no stop price.
    const eth = setup.store.positions.find((p) => p.book === 'pc90' && p.symbol === 'ETHUSDT')!;
    expect(eth.exitPlan.timeStopAt).toBe(T + 4 * BAR);
    expect(eth.exitPlan.stopPrice ?? null).toBeNull();

    // Each kind's window is read once per coin, for the kind of the rule that asks.
    expect(windowReads(setup).sort()).toEqual([
      'BTCUSDT price4',
      'BTCUSDT trend',
      'ETHUSDT price4',
      'ETHUSDT trend',
      'SOLUSDT price4',
      'SOLUSDT trend',
    ]);
  });

  it('5. the control and the trend book trade a bar the same way with and without the PC90 books', async () => {
    const without = setupBooks([TREND]);
    const engineA = new TraderEngine(without.config, without.deps);
    await engineA.start(T);
    await runBar(without, engineA, T - BAR, bar0());

    const withBooks = setupBooks([TREND, PC, PCD]);
    const engineB = new TraderEngine(withBooks.config, withBooks.deps);
    await engineB.start(T);
    await runBar(withBooks, engineB, T - BAR, bar0());

    const rowsOf = (s: ReturnType<typeof makeTestSetup>, book: string) => ({
      orders: s.store.orders.filter((o) => o.book === book).map((o) => ({ ...o, orderId: '', positionId: '' })),
      positions: s.store.positions.filter((p) => p.book === book).map((p) => ({ ...p, positionId: '', entryOrderId: '' })),
      evaluate: s.store.audit.filter((a) => a.kind === 'evaluate' && a.book === book).map((a) => a.detail),
    });
    for (const book of ['control', 't80']) {
      expect(rowsOf(withBooks, book)).toEqual(rowsOf(without, book));
    }
    expect(without.store.orders.filter((o) => o.book === 't80')).toHaveLength(2);
    // The two PC90 books share one window read per coin.
    expect(windowReads(withBooks).filter((r) => r.endsWith('price4')).sort()).toEqual(['BTCUSDT price4', 'ETHUSDT price4', 'SOLUSDT price4']);
    expect(windowReads(withBooks).filter((r) => r.endsWith('trend')).sort()).toEqual(['BTCUSDT trend', 'ETHUSDT trend', 'SOLUSDT trend']);
    // The readings of the bar are the same whichever books are configured.
    expect(withBooks.store.readings.filter((r) => r.source === 'engine')).toEqual(without.store.readings.filter((r) => r.source === 'engine'));
  });

  it('6. a coin whose stored row holds no price composite gets no decision from the PC90 book, which reads no window for it, while the trend book trades it', async () => {
    const setup = setupBooks([TREND, PC]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    // BTC: a trend in its tail and no volume score, so no composite.
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', 8, null), scored(T - BAR, 'ETHUSDT', 0, 15), scored(T - BAR, 'SOLUSDT', 0, 0)]);
    expect(positionsOf(setup, 't80')).toEqual(['BTCUSDT long']);
    expect(positionsOf(setup, 'pc90')).toEqual(['ETHUSDT long']);
    const [row] = evaluateRows(setup, 'pc90');
    expect(row.skips).toContainEqual({ symbol: 'BTCUSDT', reason: 'no_score', score: null });
    expect(row.tail.coins[0]).toMatchObject({ symbol: 'BTCUSDT', reading: null });
    expect(windowReads(setup)).not.toContain('BTCUSDT price4');
    expect(windowReads(setup)).toContain('BTCUSDT trend');
  });

  it('7. without stored price4 readings the PC90 book reads a short history and enters nothing, whatever the trend history holds', async () => {
    const setup = setupBooks([TREND, PC]);
    setup.store.readings = setup.store.readings.filter((r) => r.kind !== 'price4');
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, bar0());
    expect(positionsOf(setup, 'pc90')).toEqual([]);
    const [row] = evaluateRows(setup, 'pc90');
    expect(row.skips.map((s) => s.reason)).toEqual(['short_history', 'short_history', 'short_history']);
    expect(row.tail.coins.map((c) => c.readingsUsed)).toEqual([0, 0, 0]);
    expect(positionsOf(setup, 't80')).toEqual(['BTCUSDT long', 'SOLUSDT short']);
  });
});

describe('engine version 4: the dynamic PC90 book', () => {
  /** Bar 0: BTC's composite 15 is above its 90th percentile, its trend is 0. The limit fills as maker at 100. */
  async function openLong(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine) {
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 0, 15, 100.05), scored(T - BAR, 'ETHUSDT', 0, 0, 50), scored(T - BAR, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + 75_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 76_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 77_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 78_000, [99.7, 99.8]);
    setup.setScoreOutcomes([]);
    return setup.store.positions.find((p) => p.book === 'pc90d' && p.symbol === 'BTCUSDT')!;
  }
  const ordersOf = (setup: ReturnType<typeof makeTestSetup>) => setup.store.orders.filter((o) => o.book === 'pc90d');

  it('8. it enters on the composite by a post-only limit, with the stop set from the fill and the hold of 6 bars, as T80-DYN does on the trend', async () => {
    const setup = setupBooks([PCD]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    expect(position).toMatchObject({ side: 'long', entryPrice: 100, status: 'open' });
    expect(position.exitPlan).toEqual({ timeStopAt: T + 6 * BAR, stopPrice: 98 });
    const [entry] = ordersOf(setup);
    expect(entry).toMatchObject({ role: 'entry', type: 'limit', status: 'filled', ruleId: 'pc90d-price4-tail-managed-perp-4h' });
    expect(entry.reason).toMatch(/^v8 price composite on perp 4h bars 15\.00 above its 3\.3-day 90th percentile 14\.20$/);
  });

  it('9. the information exit reads the composite, not the trend: a trend of 0 does not close a long whose composite is still above its 70th percentile, and a composite back inside it rests a limit exit with the numbers in its reason', async () => {
    const setup = setupBooks([PCD]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);

    // Bar 1: the composite 12 is above the 70th percentile, the trend 0 would be a zero cross for a trend rule.
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 0, 12, 101), scored(T, 'ETHUSDT', 0, 0, 50), scored(T, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]);
    const hold = evaluateRows(setup, 'pc90d')[1].tail.exits!;
    expect(hold).toMatchObject([{ positionId: position.positionId, decision: 'hold', why: 'inside' }]);
    expect(hold[0].reading).toBeCloseTo(12, 9);
    expect(ordersOf(setup).filter((o) => o.role === 'exit')).toEqual([]);
    expect(position.status).toBe('open');

    // Bar 2: the composite 1 has fallen back, the trend 9 is in its own tail (which this book does not read).
    const history = setup.store.readings
      .filter((r) => r.symbol === 'BTCUSDT' && r.kind === 'price4')
      .map((r) => ({ barT: r.barT, value: r.value }));
    const exitCut = tailCutoffs(history, { barT: T + BAR, barMs: BAR, lookbackBars: 20, minReadings: 10, upperQ: 0.7, lowerQ: 0.3 });
    expect(exitCut.upper).not.toBeNull();
    expect(exitCut.upper!).toBeGreaterThan(1);
    setup.setScoreOutcomes([scored(T + BAR, 'BTCUSDT', 9, 1, 101), scored(T + BAR, 'ETHUSDT', 0, 0, 50), scored(T + BAR, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + 2 * BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 2 * BAR + 76_000, [101.0, 101.2]);
    const exit = ordersOf(setup).find((o) => o.role === 'exit')!;
    expect(exit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 101.2 });
    expect(exit.reason).toBe(`reading fell back: 1.00 < 70th pct ${exitCut.upper!.toFixed(2)}`);
    await tickAt(setup, engine, T + 2 * BAR + 77_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 2 * BAR + 78_000, [101.4, 101.5]);
    expect(position).toMatchObject({ status: 'closed', exitPrice: 101.2, exitReason: exit.reason });
  });

  it('10. a composite that crosses 0 closes a long although it is above nothing but its own zero, and the trend book beside it decides on the trend of the same bars', async () => {
    const setup = setupBooks([{ ...T80D_RULE, ...SHORT }, PCD]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    expect(positionsOf(setup, 't80d')).toEqual([]);

    // Bar 1: composite -1 (below 0), trend 8 (in the trend book's tail: it enters BTC long).
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 8, -1, 101), scored(T, 'ETHUSDT', 0, 0, 50), scored(T, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]);
    const exit = ordersOf(setup).find((o) => o.role === 'exit')!;
    expect(exit.positionId).toBe(position.positionId);
    expect(exit.reason).toMatch(/^reading (fell back: -1\.00 < 70th pct |crossed zero: -1\.00)/);
    const trendEntry = setup.store.orders.find((o) => o.book === 't80d' && o.role === 'entry')!;
    expect(trendEntry).toMatchObject({ symbol: 'BTCUSDT', side: 'buy', type: 'limit' });
    expect(trendEntry.reason).toMatch(/^v8 trend on perp 4h bars 8\.00 above its 3\.3-day 80th percentile /);
  });

  it('11. a pc90d position whose later rows hold no price composite holds (no_reading) and never reads the trend', async () => {
    const setup = setupBooks([PCD]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    // Bar 1: no volume category, so no composite. The trend 0 would be a zero cross for a trend rule.
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 0, null, 101), scored(T, 'ETHUSDT', 0, 0, 50), scored(T, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]);
    expect(evaluateRows(setup, 'pc90d')[1].tail.exits).toMatchObject([
      { positionId: position.positionId, decision: 'hold', why: 'no_reading', reading: null },
    ]);
    expect(setup.store.orders.filter((o) => o.book === 'pc90d' && o.role === 'exit')).toEqual([]);
    expect(position.status).toBe('open');
    // Bar 2: a trend deep in its own tail and still no composite: the book still holds.
    setup.setScoreOutcomes([scored(T + BAR, 'BTCUSDT', -9, null, 101), scored(T + BAR, 'ETHUSDT', 0, 0, 50), scored(T + BAR, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + 2 * BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 2 * BAR + 76_000, [101.0, 101.2]);
    expect(evaluateRows(setup, 'pc90d')[2].tail.exits).toMatchObject([{ decision: 'hold', why: 'no_reading', reading: null }]);
    expect(position.status).toBe('open');
  });
});

describe('engine version 4: the start sweep after a rollback', () => {
  it('12. a resting order of a book this image does not know is cancelled at start with audit rows that carry no book and name it in their detail, the start goes on, and the orders of known books are cancelled as before', async () => {
    const setup = setupBooks([PCD]);
    const resting = (orderId: string, book: string, role: 'entry' | 'exit', reason: string): TraderOrderRecord => ({
      orderId,
      book: book as TraderBook,
      engineVersion: 9,
      ruleId: 'some-rule',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role,
      limitPrice: 100,
      qty: 1,
      status: 'resting',
      positionId: role === 'exit' ? `pos-${orderId}` : null,
      signalBarT: T - BAR,
      replacesOrderId: null,
      reason,
      createdAt: T - 60_000,
      expiresAt: T + 840_000,
      closedAt: null,
      closeReason: null,
    });
    setup.store.orders.push(
      resting('ord-later-entry', 'xyzd', 'entry', 'a later version'),
      resting('ord-later-exit', 'qqd', 'exit', 'direction turned'),
      resting('ord-known', 'pc90d', 'entry', 'v8 price composite')
    );
    // As the real store: an audit row of a book that is not in TRADER_BOOKS is refused.
    const append = setup.store.appendAudit.bind(setup.store);
    setup.store.appendAudit = async (rec) => {
      if (rec.book !== null && !(TRADER_BOOKS as readonly string[]).includes(rec.book)) {
        throw new RangeError(`book must be one of ${TRADER_BOOKS.join(', ')}`);
      }
      return append(rec);
    };

    const engine = new TraderEngine(setup.config, setup.deps);
    await expect(engine.start(T)).resolves.not.toThrow();

    expect(setup.store.orders.map((o) => [o.orderId, o.status, o.closeReason])).toEqual([
      ['ord-later-entry', 'cancelled', 'engine restart'],
      ['ord-later-exit', 'cancelled', 'engine restart'],
      ['ord-known', 'cancelled', 'engine restart'],
    ]);
    const rows = setup.store.audit.filter((a) => ['order_cancelled', 'entry_lost', 'exit_lost'].includes(a.kind));
    expect(rows.map((a) => [a.kind, a.book, (a.detail as { orderId: string }).orderId, (a.detail as { book?: string }).book ?? null])).toEqual([
      ['order_cancelled', null, 'ord-later-entry', 'xyzd'],
      ['entry_lost', null, 'ord-later-entry', 'xyzd'],
      ['order_cancelled', null, 'ord-later-exit', 'qqd'],
      ['exit_lost', null, 'ord-later-exit', 'qqd'],
      ['order_cancelled', 'pc90d', 'ord-known', null],
      ['entry_lost', 'pc90d', 'ord-known', null],
    ]);
    // A known book's rows keep their old shape: no book in the detail.
    expect(rows[4].detail).toEqual({ orderId: 'ord-known', reason: 'engine restart' });
    // And the engine runs: the next tick is taken.
    await expect(tickAt(setup, engine, T + 1_000, [100.0, 100.2])).resolves.toBeDefined();
  });
});
