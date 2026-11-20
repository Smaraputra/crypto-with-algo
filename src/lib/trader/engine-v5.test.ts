// @vitest-environment node
/**
 * Engine version 5: a tail rule may carry a gate on a second stored reading. The MT90 books rank the
 * trend as P1-A does and enter only when the momentum of the same bar is above (long) or below
 * (short) its own median over the same window. The gate decides entries only: an exit never waits
 * for it. The managed mechanics themselves are pinned in engine-managed.test.ts and engine-v3.test.ts.
 */
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { TraderEngine } from './engine';
import type { PerpScoreOutcome } from './perp-score';
import {
  BOOK_RULES,
  MT90_RULE,
  MT90D_RULE,
  P1A_RULE,
  T80D_RULE,
  gateReasonText,
  tailEntries,
  type TailRuleConfig,
  type TailRuleReading,
} from './rules-tail';
import type { StopUnit } from './stop-unit';
import type { StopUnitsResult } from './stop-units';
import { tailCutoffs } from './tail';
import type { ReadingKind } from './types';

const BAR = 14_400_000;
const T = Date.UTC(2026, 10, 16, 0); // close of the first signal bar
const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'];

/** The rules of the tests: the production rules over a 20-bar window. */
const SHORT = { lookbackBars: 20, minReadings: 10 };
const MT: TailRuleConfig = { ...MT90_RULE, ...SHORT };
const MTD: TailRuleConfig = { ...MT90D_RULE, ...SHORT };
const P1: TailRuleConfig = { ...P1A_RULE, ...SHORT };

const unit = (pct: number): StopUnit => ({ pct, medianTrueRangePct: pct / 2, ranges: 1000, flooredOrCapped: false });

/** A score row with a trend and, when given, a momentum score. */
const scored = (barT: number, symbol: string, trend: number, momentum: number | null, close = 100): PerpScoreOutcome => ({
  status: 'scored',
  symbol,
  interval: '4h',
  barT,
  score: 0,
  tier: 'neutral',
  confidence: 0.5,
  close,
  components:
    momentum === null
      ? [{ category: 'trend', score: trend, weight: 0.27 }]
      : [
          { category: 'trend', score: trend, weight: 0.27 },
          { category: 'momentum', score: momentum, weight: 0.18 },
        ],
  inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
});

/**
 * Sixty stored readings per coin and kind before the first signal bar. Trend: -10 to 9, so in any 20
 * bars the 90th percentile is 7.1 and the 10th -8.1. Momentum: 0 to 38 in steps of 2, so the median
 * of any 20 bars is 19.
 */
function seedReadings(setup: ReturnType<typeof makeTestSetup>, kinds: readonly ReadingKind[] = ['trend', 'momentum']) {
  for (const symbol of SYMBOLS) {
    for (let i = 0; i < 60; i++) {
      for (const kind of kinds) {
        setup.store.readings.push({
          symbol,
          interval: '4h',
          kind,
          scorerVersion: SCORER_CONFIG_VERSION,
          barT: T - BAR - (i + 1) * BAR,
          value: kind === 'trend' ? (i % 20) - 10 : 2 * (i % 20),
          source: 'seed',
          candles: 500,
          createdAt: T - 1,
        });
      }
    }
  }
}

function setupBooks(rules: TailRuleConfig[]) {
  const setup = makeTestSetup();
  const [control, manual] = setup.config.books;
  setup.config = {
    ...setup.config,
    books: [control, ...rules.map((rule) => ({ ...control, book: rule.book, rule })), manual],
  };
  seedReadings(setup);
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
async function runBar(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine, barT: number, outcomes: PerpScoreOutcome[]) {
  setup.setScoreOutcomes(outcomes);
  await tickAt(setup, engine, barT + BAR + 75_000, [100.0, 100.2]);
  await tickAt(setup, engine, barT + BAR + 76_000, [100.0, 100.2]);
}

type EvaluateDetail = {
  ruleId: string;
  skips: Array<{ symbol: string; reason: string; score: number | null }>;
  tail: {
    reading: string;
    gate?: string;
    windowReadFailed: string[];
    gateWindowReadFailed?: string[];
    coins: Array<{ symbol: string; reading: number | null; gate?: { reading: number | null; median: number | null; readingsUsed: number; windowRead?: false } }>;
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

describe('engine version 5: the rules', () => {
  it('1. the MT90 twins are P1-A`s trend tail with a momentum gate, the static one traded as the control and the dynamic one with the version 3 plan unchanged', () => {
    expect(MT90_RULE).toEqual({
      kind: 'tail',
      ruleId: 'mt90-trend-momentum-gate-perp-4h',
      book: 'mt90',
      interval: '4h',
      reading: 'trend',
      lookbackBars: 1080,
      minReadings: 540,
      upperQ: 0.9,
      lowerQ: 0.1,
      holdBars: 4,
      sizeFraction: 0.1,
      maxEntryDelayMs: 600_000,
      gate: { reading: 'momentum' },
    });
    expect(MT90D_RULE).toEqual({
      ...MT90_RULE,
      ruleId: 'mt90d-trend-momentum-gate-managed-perp-4h',
      book: 'mt90d',
      managed: { restMs: 900_000, stopUnits: 2, exitShift: 0.2, maxHoldBars: 6 },
    });
    expect(MT90D_RULE.managed).toEqual(T80D_RULE.managed);
    // Without its gate, its book and its id, MT90 is P1-A.
    expect({ ...MT90_RULE, gate: undefined, ruleId: P1A_RULE.ruleId, book: P1A_RULE.book }).toEqual(P1A_RULE);
    expect(BOOK_RULES.slice(0, 8).map((r) => r.book)).toEqual(['control', 'p1a', 't80', 't80d', 'pc90', 'pc90d', 'mt90', 'mt90d']);
    expect(new Set(BOOK_RULES.map((r) => r.ruleId)).size).toBe(BOOK_RULES.length);
    // No earlier rule carries a gate.
    expect(BOOK_RULES.filter((r) => r.kind === 'tail' && r.gate !== undefined).map((r) => r.book)).toEqual(['mt90', 'mt90d']);
  });

  it('2. the gate words of an entry reason', () => {
    const config = { ...MT90_RULE, gate: { reading: 'momentum' as const } };
    expect(gateReasonText({ config, side: 'long', value: 12.3, median: 4.1 })).toBe(
      ', v8 momentum 12.30 above its 180-day median 4.10'
    );
    expect(gateReasonText({ config, side: 'short', value: -3, median: 2.5 })).toBe(
      ', v8 momentum -3.00 below its 180-day median 2.50'
    );
    expect(gateReasonText({ config: { ...MT, gate: { reading: 'price4' as const } }, side: 'long', value: 1, median: 0 })).toBe(
      ', v8 price composite 1.00 above its 3.3-day median 0.00'
    );
    expect(() => gateReasonText({ config: { ...MT, gate: { reading: 'supertrend' as never } }, side: 'long', value: 1, median: 0 })).toThrow(RangeError);
  });

  it('3. the engine and tailEntries accept a gate on trend, price4 or momentum and refuse any other', () => {
    for (const reading of ['trend', 'price4', 'momentum'] as const) {
      const setup = setupBooks([{ ...MT, gate: { reading } }]);
      expect(() => new TraderEngine(setup.config, setup.deps)).not.toThrow();
    }
    for (const reading of ['supertrend', 'volume', '', undefined, null]) {
      const setup = setupBooks([{ ...MT, gate: { reading: reading as never } }]);
      expect(() => new TraderEngine(setup.config, setup.deps)).toThrow('tail rule window parameters are not valid');
      expect(() =>
        tailEntries({ config: { ...MT, gate: { reading: reading as never } }, barT: T - BAR, now: T + 60_000, readings: [], open: [], pendingEntrySymbols: [] })
      ).toThrow(RangeError);
    }
  });
});

describe('engine version 5: tailEntries with a gate', () => {
  const barT = T - BAR;
  const trendHistory = Array.from({ length: 20 }, (_, i) => ({ barT: barT - (i + 1) * BAR, value: i - 10 }));
  const momentumHistory = Array.from({ length: 20 }, (_, i) => ({ barT: barT - (i + 1) * BAR, value: 2 * i }));
  const row = (reading: number | null, gateValue: number | null | undefined, history = momentumHistory): TailRuleReading => ({
    symbol: 'BTCUSDT',
    barT,
    reading,
    history: trendHistory,
    ...(gateValue === undefined ? {} : { gate: { reading: gateValue, history } }),
  });
  const decide = (config: TailRuleConfig, rows: TailRuleReading[], open: string[] = []) =>
    tailEntries({
      config,
      barT,
      now: T + 60_000,
      readings: rows,
      open: open.map((symbol) => ({ positionId: `p-${symbol}`, symbol, side: 'long' as const, timeStopAt: T + 4 * BAR, exitPending: false })),
      pendingEntrySymbols: [],
    });

  it('4. a long passes above the median and a short below it, the reason carries the gate, and the detail of every coin carries the gate reading and median', () => {
    const long = decide(MT, [row(8, 25)]);
    expect(long.intents.map((i) => [i.side, i.score])).toEqual([['long', 8]]);
    expect(long.intents[0].reason).toBe('v8 trend on perp 4h bars 8.00 above its 3.3-day 90th percentile 7.10, v8 momentum 25.00 above its 3.3-day median 19.00');
    expect(long.detail[0].gate).toEqual({ reading: 25, median: 19, readingsUsed: 20 });
    const short = decide(MT, [row(-9, 3)]);
    expect(short.intents.map((i) => i.side)).toEqual(['short']);
    expect(short.intents[0].reason).toMatch(/, v8 momentum 3\.00 below its 3\.3-day median 19\.00$/);
  });

  it('5. closed on the wrong side and at the median, missing without a value or a median, and the skip keeps the trend reading as its score', () => {
    expect(decide(MT, [row(8, 10)]).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_closed', score: 8 }]);
    expect(decide(MT, [row(-9, 30)]).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_closed', score: -9 }]);
    expect(decide(MT, [row(8, 19)]).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_closed', score: 8 }]);
    expect(decide(MT, [row(-9, 19)]).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_closed', score: -9 }]);
    for (const value of [null, Number.NaN, Number.POSITIVE_INFINITY]) {
      const d = decide(MT, [row(8, value)]);
      expect(d.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_missing', score: 8 }]);
      expect(d.detail[0].gate).toEqual({ reading: null, median: 19, readingsUsed: 20 });
    }
    // No gate field at all on the row of a gated rule, and a window too short for a median.
    expect(decide(MT, [row(8, undefined)]).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_missing', score: 8 }]);
    const short = decide(MT, [row(8, 25, momentumHistory.slice(0, 9))]);
    expect(short.skips).toEqual([{ symbol: 'BTCUSDT', reason: 'gate_missing', score: 8 }]);
    expect(short.detail[0].gate).toEqual({ reading: 25, median: null, readingsUsed: 9 });
  });

  it('6. the gate is judged only on a signal: a coin inside its cutoffs, without a trend reading, with a short history or an open position keeps its earlier reason', () => {
    expect(decide(MT, [row(3, null)]).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'inside_cutoffs', score: 3 }]);
    expect(decide(MT, [row(null, 25)]).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'no_score', score: null }]);
    expect(decide(MT, [row(8, null)], ['BTCUSDT']).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'position_open', score: 8 }]);
    const shortTrend: TailRuleReading = { ...row(8, null), history: trendHistory.slice(0, 9) };
    expect(decide(MT, [shortTrend]).skips).toEqual([{ symbol: 'BTCUSDT', reason: 'short_history', score: 8 }]);
  });

  it('7. a rule without a gate ignores a gate on the row and reports none, so P1-A decides exactly as before', () => {
    const withGate = decide(P1, [row(8, 0)]);
    const without = decide(P1, [row(8, undefined)]);
    expect(withGate).toEqual(without);
    expect(withGate.intents[0].reason).toBe('v8 trend on perp 4h bars 8.00 above its 3.3-day 90th percentile 7.10');
    expect('gate' in withGate.detail[0]).toBe(false);
  });
});

describe('engine version 5: the static MT90 book', () => {
  it('8. it enters where the trend is in its tail and the momentum agrees, skips gate_closed where it does not, and P1-A beside it enters on the trend alone', async () => {
    const setup = setupBooks([P1, MT]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [
      scored(T - BAR, 'BTCUSDT', 8, 25),
      scored(T - BAR, 'ETHUSDT', 8, 10),
      scored(T - BAR, 'SOLUSDT', -9, 5),
    ]);

    expect(positionsOf(setup, 'p1a')).toEqual(['BTCUSDT long', 'ETHUSDT long', 'SOLUSDT short']);
    expect(positionsOf(setup, 'mt90')).toEqual(['BTCUSDT long', 'SOLUSDT short']);

    const [row] = evaluateRows(setup, 'mt90');
    expect(row.ruleId).toBe('mt90-trend-momentum-gate-perp-4h');
    expect(row.tail.reading).toBe('trend');
    expect(row.tail.gate).toBe('momentum');
    expect(row.tail.gateWindowReadFailed).toEqual([]);
    expect(row.skips).toEqual([{ symbol: 'ETHUSDT', reason: 'gate_closed', score: 8 }]);
    expect(row.tail.coins.map((c) => [c.symbol, c.reading, c.gate])).toEqual([
      ['BTCUSDT', 8, { reading: 25, median: 19, readingsUsed: 20 }],
      ['ETHUSDT', 8, { reading: 10, median: 19, readingsUsed: 20 }],
      ['SOLUSDT', -9, { reading: 5, median: 19, readingsUsed: 20 }],
    ]);
    // The ungated book's row has no gate fields.
    const [p1aRow] = evaluateRows(setup, 'p1a');
    expect('gate' in p1aRow.tail).toBe(false);
    expect('gateWindowReadFailed' in p1aRow.tail).toBe(false);
    expect(p1aRow.tail.coins.every((c) => !('gate' in c))).toBe(true);

    const orders = setup.store.orders.filter((o) => o.book === 'mt90');
    expect(orders.map((o) => [o.symbol, o.side, o.type, o.status, o.ruleId])).toEqual([
      ['BTCUSDT', 'buy', 'market', 'filled', 'mt90-trend-momentum-gate-perp-4h'],
      ['SOLUSDT', 'sell', 'market', 'filled', 'mt90-trend-momentum-gate-perp-4h'],
    ]);
    expect(orders[0].reason).toBe('v8 trend on perp 4h bars 8.00 above its 3.3-day 90th percentile 7.10, v8 momentum 25.00 above its 3.3-day median 19.00');
    const btc = setup.store.positions.find((p) => p.book === 'mt90' && p.symbol === 'BTCUSDT')!;
    expect(btc.exitPlan.timeStopAt).toBe(T + 4 * BAR);

    // One trend window and one momentum window per coin, shared by both books.
    expect(windowReads(setup).sort()).toEqual([
      'BTCUSDT momentum',
      'BTCUSDT trend',
      'ETHUSDT momentum',
      'ETHUSDT trend',
      'SOLUSDT momentum',
      'SOLUSDT trend',
    ]);
  });

  it('9. a coin without a momentum reading, a coin whose momentum window cannot be read and a momentum at its median enter nothing, and P1-A on the same coins trades as before', async () => {
    const setup = setupBooks([P1, MT]);
    const list = setup.store.listReadingWindow.bind(setup.store);
    setup.store.listReadingWindow = async (q) => {
      if (q.symbol === 'ETHUSDT' && q.kind === 'momentum') {
        throw new Error('momentum window down');
      }
      return list(q);
    };
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [
      scored(T - BAR, 'BTCUSDT', 8, null),
      scored(T - BAR, 'ETHUSDT', 8, 25),
      scored(T - BAR, 'SOLUSDT', -9, 19),
    ]);
    expect(positionsOf(setup, 'mt90')).toEqual([]);
    expect(positionsOf(setup, 'p1a')).toEqual(['BTCUSDT long', 'ETHUSDT long', 'SOLUSDT short']);
    const [row] = evaluateRows(setup, 'mt90');
    expect(row.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'gate_missing', score: 8 },
      { symbol: 'ETHUSDT', reason: 'gate_missing', score: 8 },
      { symbol: 'SOLUSDT', reason: 'gate_closed', score: -9 },
    ]);
    expect(row.tail.windowReadFailed).toEqual([]);
    expect(row.tail.gateWindowReadFailed).toEqual(['ETHUSDT']);
    // The first two gate windows were not read (no gate reading, a failed read): the row says so.
    expect(row.tail.coins.map((c) => c.gate)).toEqual([
      { reading: null, median: null, readingsUsed: 0, windowRead: false },
      { reading: null, median: null, readingsUsed: 0, windowRead: false },
      { reading: 19, median: 19, readingsUsed: 20 },
    ]);
    // No momentum window is read for a coin without a momentum reading.
    expect(windowReads(setup)).not.toContain('BTCUSDT momentum');
    expect(setup.logs.filter((l) => l.data.event === 'listReadingWindow_failed').map((l) => [l.data.symbol, l.data.gate])).toEqual([
      ['ETHUSDT', 'momentum'],
    ]);
    expect(setup.store.state.lastEvaluatedBarT).toBe(T - BAR);
  });

  it('10. without stored momentum readings there is no median: every signal is gate_missing', async () => {
    const setup = setupBooks([MT]);
    setup.store.readings = setup.store.readings.filter((r) => r.kind !== 'momentum');
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', 8, 25), scored(T - BAR, 'ETHUSDT', 3, 25), scored(T - BAR, 'SOLUSDT', -9, 5)]);
    expect(positionsOf(setup, 'mt90')).toEqual([]);
    expect(evaluateRows(setup, 'mt90')[0].skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'gate_missing', score: 8 },
      { symbol: 'ETHUSDT', reason: 'inside_cutoffs', score: 3 },
      { symbol: 'SOLUSDT', reason: 'gate_missing', score: -9 },
    ]);
  });

  it('11. the control and P1-A trade a bar the same way with and without the MT90 books', async () => {
    const outcomes = () => [scored(T - BAR, 'BTCUSDT', 8, 25), scored(T - BAR, 'ETHUSDT', 8, 10), scored(T - BAR, 'SOLUSDT', -9, 5)];
    const without = setupBooks([P1]);
    const engineA = new TraderEngine(without.config, without.deps);
    await engineA.start(T);
    await runBar(without, engineA, T - BAR, outcomes());

    const withBooks = setupBooks([P1, MT, MTD]);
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
    expect(withBooks.store.readings.filter((r) => r.source === 'engine')).toEqual(without.store.readings.filter((r) => r.source === 'engine'));
  });
});

describe('engine version 5: what is read', () => {
  it('14. a coin whose stored row has no trend reading gets no decision and no window read, neither of the trend nor of the gate', async () => {
    const setup = setupBooks([MT]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const momentumOnly: PerpScoreOutcome = {
      ...scored(T - BAR, 'BTCUSDT', 0, 25),
      components: [{ category: 'momentum', score: 25, weight: 0.18 }],
    } as PerpScoreOutcome;
    await runBar(setup, engine, T - BAR, [momentumOnly, scored(T - BAR, 'ETHUSDT', 8, 25), scored(T - BAR, 'SOLUSDT', 0, 5)]);
    expect(evaluateRows(setup, 'mt90')[0].skips[0]).toEqual({ symbol: 'BTCUSDT', reason: 'no_score', score: null });
    // The gate reading is there, its window was not read: the row does not pass that off as an empty history.
    expect(evaluateRows(setup, 'mt90')[0].tail.coins[0].gate).toEqual({ reading: 25, median: null, readingsUsed: 0, windowRead: false });
    expect(evaluateRows(setup, 'mt90')[0].tail.coins[1].gate).toEqual({ reading: 25, median: 19, readingsUsed: 20 });
    expect(windowReads(setup).filter((r) => r.startsWith('BTCUSDT'))).toEqual([]);
    expect(windowReads(setup).sort()).toEqual(['ETHUSDT momentum', 'ETHUSDT trend', 'SOLUSDT momentum', 'SOLUSDT trend']);
    expect(positionsOf(setup, 'mt90')).toEqual(['ETHUSDT long']);
  });
});

describe('engine version 5: shared and trusted reads', () => {
  it('15. the two MT90 books share one momentum window per coin, a failed one too: one read, one log line, and both books list the coin', async () => {
    const setup = setupBooks([MT, MTD]);
    const list = setup.store.listReadingWindow.bind(setup.store);
    // Every read the engine asks for, the failing one too.
    const asked: string[] = [];
    setup.store.listReadingWindow = async (q) => {
      asked.push(`${q.symbol} ${q.kind}`);
      if (q.symbol === 'ETHUSDT' && q.kind === 'momentum') {
        throw new Error('momentum window down');
      }
      return list(q);
    };
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', 8, 25), scored(T - BAR, 'ETHUSDT', 8, 25), scored(T - BAR, 'SOLUSDT', -9, 5)]);
    expect([...asked].sort()).toEqual([
      'BTCUSDT momentum',
      'BTCUSDT trend',
      'ETHUSDT momentum',
      'ETHUSDT trend',
      'SOLUSDT momentum',
      'SOLUSDT trend',
    ]);
    expect(setup.logs.filter((l) => l.data.event === 'listReadingWindow_failed')).toHaveLength(1);
    for (const book of ['mt90', 'mt90d']) {
      const [row] = evaluateRows(setup, book);
      expect(row.tail.gateWindowReadFailed).toEqual(['ETHUSDT']);
      expect(row.skips).toContainEqual({ symbol: 'ETHUSDT', reason: 'gate_missing', score: 8 });
    }
    expect(positionsOf(setup, 'mt90')).toEqual(['BTCUSDT long', 'SOLUSDT short']);
  });

  it('16. without the readings index (appendReadings false) no window is read, of the trend or of the gate, and the MT90 book enters nothing', async () => {
    const setup = setupBooks([MT]);
    setup.config = { ...setup.config, appendReadings: false };
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await runBar(setup, engine, T - BAR, [scored(T - BAR, 'BTCUSDT', 8, 25), scored(T - BAR, 'ETHUSDT', 8, 25), scored(T - BAR, 'SOLUSDT', -9, 5)]);
    expect(windowReads(setup)).toEqual([]);
    expect(positionsOf(setup, 'mt90')).toEqual([]);
    const [row] = evaluateRows(setup, 'mt90');
    expect(row.skips.map((k) => k.reason)).toEqual(['short_history', 'short_history', 'short_history']);
    expect(row.tail.coins.map((c) => c.gate)).toEqual([
      { reading: 25, median: null, readingsUsed: 0, windowRead: false },
      { reading: 25, median: null, readingsUsed: 0, windowRead: false },
      { reading: 5, median: null, readingsUsed: 0, windowRead: false },
    ]);
  });
});

describe('engine version 5: the dynamic MT90 book', () => {
  /** Bar 0: BTC's trend 8 is in its tail and its momentum 25 above the median. The limit fills as maker at 100. */
  async function openLong(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine) {
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 8, 25, 100.05), scored(T - BAR, 'ETHUSDT', 0, 0, 50), scored(T - BAR, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + 75_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 76_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 77_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 78_000, [99.7, 99.8]);
    setup.setScoreOutcomes([]);
    return setup.store.positions.find((p) => p.book === 'mt90d' && p.symbol === 'BTCUSDT')!;
  }
  const ordersOf = (setup: ReturnType<typeof makeTestSetup>) => setup.store.orders.filter((o) => o.book === 'mt90d');
  const exitCutoff = (setup: ReturnType<typeof makeTestSetup>, barT: number) => {
    const history = setup.store.readings
      .filter((r) => r.symbol === 'BTCUSDT' && r.kind === 'trend')
      .map((r) => ({ barT: r.barT, value: r.value }));
    return tailCutoffs(history, { barT, barMs: BAR, lookbackBars: 20, minReadings: 10, upperQ: 0.7, lowerQ: 0.3 });
  };

  it('12. it enters by a post-only limit with the gate in its reason, with the stop set from the fill and the hold of 6 bars', async () => {
    const setup = setupBooks([MTD]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    expect(position).toMatchObject({ side: 'long', entryPrice: 100, status: 'open' });
    expect(position.exitPlan).toEqual({ timeStopAt: T + 6 * BAR, stopPrice: 98 });
    const [entry] = ordersOf(setup);
    expect(entry).toMatchObject({ role: 'entry', type: 'limit', status: 'filled', ruleId: 'mt90d-trend-momentum-gate-managed-perp-4h' });
    expect(entry.reason).toBe('v8 trend on perp 4h bars 8.00 above its 3.3-day 90th percentile 7.10, v8 momentum 25.00 above its 3.3-day median 19.00');
  });

  it('13. the gate never holds or forces an exit: a momentum far below its median keeps a long whose trend is still above its 70th percentile, and a trend back inside it closes the long while the momentum window cannot be read', async () => {
    const setup = setupBooks([MTD]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);

    // Bar 1: trend 5 above the 70th percentile, momentum 0 (far below its median).
    const cut1 = exitCutoff(setup, T);
    expect(cut1.upper!).toBeLessThan(5);
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 5, 0, 101), scored(T, 'ETHUSDT', 0, 0, 50), scored(T, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]);
    expect(evaluateRows(setup, 'mt90d')[1].tail.exits).toMatchObject([{ positionId: position.positionId, decision: 'hold', why: 'inside' }]);
    expect(ordersOf(setup).filter((o) => o.role === 'exit')).toEqual([]);
    expect(position.status).toBe('open');

    // Bar 2: trend 1 has fallen back. The momentum window of BTC cannot be read: the exit does not care.
    const list = setup.store.listReadingWindow.bind(setup.store);
    setup.store.listReadingWindow = async (q) => {
      if (q.kind === 'momentum') {
        throw new Error('momentum window down');
      }
      return list(q);
    };
    const cut2 = exitCutoff(setup, T + BAR);
    expect(cut2.upper!).toBeGreaterThan(1);
    setup.setScoreOutcomes([scored(T + BAR, 'BTCUSDT', 1, 40, 101), scored(T + BAR, 'ETHUSDT', 0, 0, 50), scored(T + BAR, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + 2 * BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 2 * BAR + 76_000, [101.0, 101.2]);
    const exit = ordersOf(setup).find((o) => o.role === 'exit')!;
    expect(exit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 101.2 });
    expect(exit.reason).toBe(`reading fell back: 1.00 < 70th pct ${cut2.upper!.toFixed(2)}`);
    await tickAt(setup, engine, T + 2 * BAR + 77_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 2 * BAR + 78_000, [101.4, 101.5]);
    expect(position).toMatchObject({ status: 'closed', exitPrice: 101.2, exitReason: exit.reason });
  });
});
