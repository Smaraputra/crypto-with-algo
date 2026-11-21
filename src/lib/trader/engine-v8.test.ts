// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { TraderEngine, trailIsActive, type EngineBookConfig } from './engine';
import type { PerpScoreOutcome } from './perp-score';
import { T80D_RULE, T80E_RULE, T80T_RULE, T80X_RULE } from './rules-tail';
import type { StopUnit } from './stop-unit';
import type { StopUnitsResult } from './stop-units';
import type { TrailPlan } from './trail';

/** A loosely typed argument of a wrapped fake store method, read by field name in these tests. */
// The wrapped fake methods are called with the engine's own typed values and only read here.
type Loose = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

const BAR = 14_400_000;
const T = Date.UTC(2026, 10, 16, 0); // close of the first signal bar
const SYMBOL = 'BNBUSDT';

const unit = (pct: number): StopUnit => ({
  pct,
  medianTrueRangePct: pct / 2,
  ranges: 1000,
  flooredOrCapped: false,
});

const scored = (barT: number, symbol: string, trend: number, close: number): PerpScoreOutcome => ({
  status: 'scored',
  symbol,
  interval: '4h',
  barT,
  score: 0,
  tier: 'neutral',
  confidence: 0.5,
  close,
  components: [
    { category: 'trend', score: trend, weight: 0.4 },
    { category: 'momentum', score: 5, weight: 0.6 },
  ],
  inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
});

function makeV8Setup(books: EngineBookConfig[] = []) {
  const setup = makeTestSetup();
  setup.config.engineVersion = 8;
  setup.config.symbols = [SYMBOL];
  setup.deps.filters = () =>
    new Map([
      [
        SYMBOL,
        {
          symbol: SYMBOL,
          status: 'TRADING',
          stepSize: 0.001,
          minQty: 0.001,
          minNotional: 5,
          tickSize: 0.01,
        },
      ],
    ]);

  const originalUpdate = setup.store.updateOpenPosition.bind(setup.store);
  setup.store.updateOpenPosition = async (positionId: string, patch: Loose) => {
    const ok = await originalUpdate(positionId, patch);
    if (!ok) return false;
    const pos = setup.store.positions.find((p) => p.positionId === positionId && p.status === 'open');
    if (pos && patch.exitPlan !== undefined) {
      pos.exitPlan = { ...pos.exitPlan, ...patch.exitPlan };
    }
    return true;
  };

  const [control, manual] = setup.config.books;
  setup.config.books = [
    { ...control, book: 'control' },
    ...books,
    { ...manual, book: 'manual' },
  ];

  setup.deps.stopUnits = async (): Promise<StopUnitsResult> => ({
    units: new Map([[SYMBOL, unit(0.02)]]),
    missing: [],
  });

  // Seed 600 readings for BNBUSDT so the 1080-bar window has >= 540 readings.
  // The value ((i + 10) % 20) - 10 gives values -10 to 9 (the newest seeded bar is 0, inside the
  // re-arm band, so the first signal after the seed is the first of its episode), so:
  // 80th percentile is 5.2, 20th percentile is -6.2.
  // 60th percentile is 1.4, 40th percentile is -2.4.
  for (let i = 0; i < 600; i++) {
    setup.store.readings.push({
      symbol: SYMBOL,
      interval: '4h',
      kind: 'trend',
      scorerVersion: SCORER_CONFIG_VERSION,
      barT: T - BAR - (i + 1) * BAR,
      value: ((i + 10) % 20) - 10,
      source: 'seed',
      candles: 500,
      createdAt: T - 1,
    });
  }

  return setup;
}

async function tickAt(
  setup: ReturnType<typeof makeV8Setup>,
  engine: TraderEngine,
  t: number,
  bid: number,
  ask: number
) {
  setup.quotesMap.set(SYMBOL, { bid, ask, t });
  const report = await engine.tick(t);
  await engine.idle();
  return report;
}

async function openShort(setup: ReturnType<typeof makeV8Setup>, engine: TraderEngine) {
  setup.setScoreOutcomes([scored(T - BAR, SYMBOL, -8, 100.0)]);
  await tickAt(setup, engine, T + 75_000, 99.8, 100.0);
  await tickAt(setup, engine, T + 76_000, 99.8, 100.0);
  await tickAt(setup, engine, T + 77_000, 99.8, 100.0);
  await tickAt(setup, engine, T + 78_000, 100.2, 100.3); // maker fill at 100
  setup.setScoreOutcomes([]);
  return setup.store.positions.find((p) => p.book === 't80t' && p.symbol === SYMBOL)!;
}

async function openLong(setup: ReturnType<typeof makeV8Setup>, engine: TraderEngine) {
  setup.setScoreOutcomes([scored(T - BAR, SYMBOL, 8, 100.0)]);
  await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
  await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
  await tickAt(setup, engine, T + 77_000, 100.0, 100.2);
  await tickAt(setup, engine, T + 78_000, 99.7, 99.8); // maker fill at 100
  setup.setScoreOutcomes([]);
  return setup.store.positions.find((p) => p.book === 't80t' && p.symbol === SYMBOL)!;
}

describe('engine version 8 tests', () => {
  it('1. t80t: nothing moves while the best price is less than 2 units in favour, and the entry stop still fires as a protective stop', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const position = await openShort(setup, engine);
    expect(position.entryPrice).toBe(100);
    expect(position.exitPlan.stopPrice).toBe(102);

    let planUpdateCalls = 0;
    const origUpdate = setup.store.updateOpenPosition.bind(setup.store);
    setup.store.updateOpenPosition = async (id: string, patch: Loose) => {
      if (patch.exitPlan !== undefined) {
        planUpdateCalls++;
      }
      return origUpdate(id, patch);
    };

    // Asks 99.5, 99, 98.01: less than 2 units in favour (threshold is 98.00).
    await tickAt(setup, engine, T + 79_000, 99.4, 99.5);
    await tickAt(setup, engine, T + 80_000, 98.9, 99.0);
    await tickAt(setup, engine, T + 81_000, 98.0, 98.01);

    expect(position.exitPlan.stopPrice).toBe(102);
    expect(planUpdateCalls).toBeLessThanOrEqual(1);
    expect(setup.store.audit.filter((a) => a.kind === 'stop_trail_started')).toHaveLength(0);

    // Ask rises to 102: protective stop triggers
    const report = await tickAt(setup, engine, T + 82_000, 101.9, 102.0);
    expect(report.exits).toBe(1);
    expect(position.status).toBe('closed');
    expect(position.exitReason).toBe('protective stop');
  });

  it('2. t80t: at 2 units in favour the stop moves to the entry price, and one audit row says the trail began', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const position = await openShort(setup, engine);
    expect(position.entryPrice).toBe(100);
    expect(position.exitPlan.stopPrice).toBe(102);

    // Ask arrives at 98.00 (2 units in favour)
    await tickAt(setup, engine, T + 79_000, 97.9, 98.0);

    expect(position.exitPlan.stopPrice).toBe(100);
    expect(position.exitPlan.trail).toEqual({ unit: 1, best: 98 });

    const trails = setup.store.audit.filter((a) => a.kind === 'stop_trail_started');
    expect(trails).toHaveLength(1);
    expect(trails[0].book).toBe('t80t');
    expect(trails[0].symbol).toBe(SYMBOL);
    expect(trails[0].detail).toEqual({
      positionId: position.positionId,
      entryStop: 102,
      stopPrice: 100,
      best: 98,
      unit: 1,
    });
  });

  it('3. t80t: the stop follows the best ask 2 units behind, is never loosened, and no second audit row is written', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const position = await openShort(setup, engine);

    // Ask drops to 97: stop moves to 99
    await tickAt(setup, engine, T + 79_000, 96.9, 97.0);
    expect(position.exitPlan.stopPrice).toBe(99);

    // Ask drops to 96: stop moves to 98
    await tickAt(setup, engine, T + 80_000, 95.9, 96.0);
    expect(position.exitPlan.stopPrice).toBe(98);

    // Ask bounces to 97.5: stop is never loosened, remains 98
    await tickAt(setup, engine, T + 81_000, 97.4, 97.5);
    expect(position.exitPlan.stopPrice).toBe(98);

    // Exactly one stop_trail_started audit row across all ticks
    const trails = setup.store.audit.filter((a) => a.kind === 'stop_trail_started');
    expect(trails).toHaveLength(1);
  });

  it('4. t80t: a bounce through the trailed stop closes the position at market with the reason trailing stop, at a profit', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const position = await openShort(setup, engine);

    // Trail stop to 98 on ask 96
    await tickAt(setup, engine, T + 79_000, 95.9, 96.0);
    expect(position.exitPlan.stopPrice).toBe(98);
    expect(position.exitPlan.trail?.best).toBe(96);

    // Ask rises to 98: market exit triggers with trailing stop
    const report = await tickAt(setup, engine, T + 80_000, 97.9, 98.0);
    expect(report.exits).toBe(1);

    expect(position.status).toBe('closed');
    expect(position.exitReason).toBe('trailing stop');
    expect(position.realisedPnl).toBeGreaterThan(0);

    const exitOrders = setup.store.orders.filter((o) => o.book === 't80t' && o.role === 'exit');
    expect(exitOrders).toHaveLength(1);
    expect(exitOrders[0].type).toBe('market');
    expect(exitOrders[0].reason).toBe('trailing stop');
  });

  it('5. t80t and t80d on the same quotes: t80d holds through the bounce that takes t80t out', async () => {
    const base = makeTestSetup().config.books[0];
    const setup = makeV8Setup([
      { ...base, book: 't80d', rule: T80D_RULE },
      { ...base, book: 't80t', rule: T80T_RULE },
    ]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    // Both books receive the same short signal
    setup.setScoreOutcomes([scored(T - BAR, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + 75_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 77_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 78_000, 100.2, 100.3); // fills both
    setup.setScoreOutcomes([]);

    const t80dPos = setup.store.positions.find((p) => p.book === 't80d')!;
    const t80tPos = setup.store.positions.find((p) => p.book === 't80t')!;
    expect(t80dPos.status).toBe('open');
    expect(t80tPos.status).toBe('open');
    expect(t80dPos.exitPlan.stopPrice).toBe(102);
    expect(t80tPos.exitPlan.stopPrice).toBe(102);

    // Trail t80t down to 98 on ask 96
    await tickAt(setup, engine, T + 79_000, 95.9, 96.0);
    expect(t80tPos.exitPlan.stopPrice).toBe(98);
    expect(t80dPos.exitPlan.stopPrice).toBe(102);

    // Bounce to 98 takes t80t out while t80d holds
    await tickAt(setup, engine, T + 80_000, 97.9, 98.0);
    expect(t80tPos.status).toBe('closed');
    expect(t80tPos.exitReason).toBe('trailing stop');

    expect(t80dPos.status).toBe('open');
    expect(t80dPos.exitPlan.stopPrice).toBe(102);
    expect(t80dPos.exitPlan.trail).toBeUndefined();
  });

  it('6. t80t: a long is the mirror, on the bid', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const position = await openLong(setup, engine);
    expect(position.entryPrice).toBe(100);
    expect(position.exitPlan.stopPrice).toBe(98);

    // Bid reaches 102 (2 units in favour): stop moves to 100
    await tickAt(setup, engine, T + 79_000, 102.0, 102.1);
    expect(position.exitPlan.stopPrice).toBe(100);

    // Bid reaches 104 (4 units in favour): stop moves to 102
    await tickAt(setup, engine, T + 80_000, 104.0, 104.1);
    expect(position.exitPlan.stopPrice).toBe(102);

    // Bid falls to 101.9: closes with trailing stop
    const report = await tickAt(setup, engine, T + 81_000, 101.9, 102.0);
    expect(report.exits).toBe(1);
    expect(position.status).toBe('closed');
    expect(position.exitReason).toBe('trailing stop');
    expect(position.realisedPnl).toBeGreaterThan(0);
  });

  it('7. t80t: a restart keeps the trail', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine1 = new TraderEngine(setup.config, setup.deps);
    await engine1.start(T);

    const position = await openShort(setup, engine1);

    // Trail stop to 98 on ask 96
    await tickAt(setup, engine1, T + 79_000, 95.9, 96.0);
    expect(position.exitPlan.stopPrice).toBe(98);
    expect(position.exitPlan.trail?.best).toBe(96);

    // Restart engine on the same store
    const engine2 = new TraderEngine(setup.config, setup.deps);
    await engine2.start(T + 80_000);

    // Quote with ask 97 does not improve best (96): stop unchanged
    await tickAt(setup, engine2, T + 81_000, 96.9, 97.0);
    expect(position.exitPlan.stopPrice).toBe(98);

    // Better ask 95 moves stop to 97
    await tickAt(setup, engine2, T + 82_000, 94.9, 95.0);
    expect(position.exitPlan.stopPrice).toBe(97);
    expect(position.exitPlan.trail?.best).toBe(95);
    expect(position.exitPlan.stopPrice).toBeLessThan(102);
  });

  it('8. t80t: nothing is trailed while the engine is killed, and the trail resumes from the stored state after the kill', async () => {
    // (A position whose exit is being cancelled or replaced is skipped by trailStops itself: trail.test.ts 7.)
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openShort(setup, engine);
    expect(position.exitPlan.stopPrice).toBe(102);

    let planWrites = 0;
    const origUpdate = setup.store.updateOpenPosition.bind(setup.store);
    setup.store.updateOpenPosition = async (id: string, patch: Loose) => {
      if (patch.exitPlan !== undefined) planWrites++;
      return origUpdate(id, patch);
    };

    setup.store.state.killed = true;
    await tickAt(setup, engine, T + 79_000, 97.9, 98.0);
    await tickAt(setup, engine, T + 80_000, 95.9, 96.0);
    expect(planWrites).toBe(0);
    expect(position.exitPlan.stopPrice).toBe(102);
    expect(setup.store.audit.filter((a) => a.kind === 'stop_trail_started')).toHaveLength(0);

    // After the kill the trail starts from what it sees now: the best ask seen while killed is not remembered.
    setup.store.state.killed = false;
    await tickAt(setup, engine, T + 81_000, 97.9, 98.0);
    expect(position.exitPlan.stopPrice).toBe(100);
    expect(position.exitPlan.trail).toEqual({ unit: 1, best: 98 });
    expect(setup.store.audit.filter((a) => a.kind === 'stop_trail_started')).toHaveLength(1);
  });

  it('9. t80t: a store that fails to write the stop leaves the old stop in force and the engine running', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const position = await openShort(setup, engine);

    // Initial trail stored on first neutral quote
    await tickAt(setup, engine, T + 79_000, 99.4, 99.5);
    expect(position.exitPlan.stopPrice).toBe(102);

    // Fail updateOpenPosition once when moving stop to 100 on ask 98
    let threw = false;
    const origUpdate = setup.store.updateOpenPosition.bind(setup.store);
    setup.store.updateOpenPosition = async (id: string, patch: Loose) => {
      if (patch.exitPlan !== undefined && patch.exitPlan.stopPrice === 100 && !threw) {
        threw = true;
        throw new Error('simulated store failure');
      }
      return origUpdate(id, patch);
    };

    // The tick does not throw
    await expect(tickAt(setup, engine, T + 80_000, 97.9, 98.0)).resolves.not.toThrow();

    // Log line trail_store_error is recorded
    const storeErrors = setup.logs.filter((l) => l.data.event === 'trail_store_error');
    expect(storeErrors.length).toBeGreaterThanOrEqual(1);
    expect(storeErrors[0].data.book).toBe('t80t');

    // The stored stop is unchanged (102)
    expect(position.exitPlan.stopPrice).toBe(102);

    // Next tick moves it successfully
    await tickAt(setup, engine, T + 81_000, 97.9, 98.0);
    expect(position.exitPlan.stopPrice).toBe(100);
  });

  it('10. t80e: the first signal of an episode is entered, and after a stop-out the next bar\'s signal is skipped as not_fresh while t80d enters again', async () => {
    const base = makeTestSetup().config.books[0];
    const setup = makeV8Setup([
      { ...base, book: 't80d', rule: T80D_RULE },
      { ...base, book: 't80e', rule: T80E_RULE },
    ]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    // Bar 1 (opened at T): previous bar T - BAR was neutral (0, inside re-arm band)
    setup.setScoreOutcomes([scored(T, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + BAR + 75_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 77_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 78_000, 100.2, 100.3); // both enter and fill
    setup.setScoreOutcomes([]);

    const t80dPos1 = setup.store.positions.find((p) => p.book === 't80d')!;
    const t80ePos1 = setup.store.positions.find((p) => p.book === 't80e')!;
    expect(t80dPos1.status).toBe('open');
    expect(t80ePos1.status).toBe('open');

    // Stop out both positions before bar 2
    await tickAt(setup, engine, T + BAR + 79_000, 101.9, 102.0);
    expect(t80dPos1.status).toBe('closed');
    expect(t80ePos1.status).toBe('closed');

    // Bar 2 (opened at T + BAR): still a signal (-8), but Bar 1 was also -8 (still_on)
    setup.setScoreOutcomes([scored(T + BAR, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + 2 * BAR + 75_000, 99.8, 100.0);
    // The scoring pass runs in the background: a few ticks let it finish and the book decide.
    await tickAt(setup, engine, T + 2 * BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 2 * BAR + 77_000, 99.8, 100.0);
    setup.setScoreOutcomes([]);

    // t80d entered again (2 entry orders total), t80e skipped (only 1 entry order)
    const t80dOrders = setup.store.orders.filter((o) => o.book === 't80d' && o.role === 'entry');
    const t80eOrders = setup.store.orders.filter((o) => o.book === 't80e' && o.role === 'entry');
    expect(t80dOrders).toHaveLength(2);
    expect(t80eOrders).toHaveLength(1);

    // Evaluate audit row for t80e for Bar 2 carries skip not_fresh and tail fresh detail
    const t80eEvaluates = setup.store.audit.filter((a) => a.book === 't80e' && a.kind === 'evaluate');
    expect(t80eEvaluates).toHaveLength(2);
    const bar2Eval = t80eEvaluates[1];
    expect((bar2Eval.detail as Loose).skips).toContainEqual(
      expect.objectContaining({ symbol: SYMBOL, reason: 'not_fresh' })
    );
    const coinDetail = (bar2Eval.detail as Loose).tail.coins.find((c: Loose) => c.symbol === SYMBOL);
    expect(coinDetail.fresh).toEqual({ fresh: false, why: 'still_on', decidedAtBarT: T });
  });

  it('11. t80e: once a bar is back inside the re-arm band, the next signal is entered again', async () => {
    const base = makeTestSetup().config.books[0];
    const setup = makeV8Setup([{ ...base, book: 't80e', rule: T80E_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    // Bar 1 enters
    setup.setScoreOutcomes([scored(T, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + BAR + 75_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 77_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 78_000, 100.2, 100.3);
    setup.setScoreOutcomes([]);

    // Stop out
    await tickAt(setup, engine, T + BAR + 79_000, 101.9, 102.0);

    // Bar 2 still on: skipped
    setup.setScoreOutcomes([scored(T + BAR, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + 2 * BAR + 75_000, 99.8, 100.0);
    // The scoring pass runs in the background: a few ticks let it finish and the book decide.
    await tickAt(setup, engine, T + 2 * BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 2 * BAR + 77_000, 99.8, 100.0);
    setup.setScoreOutcomes([]);

    // Bar 3: reading falls back inside re-arm band (value 0)
    setup.setScoreOutcomes([scored(T + 2 * BAR, SYMBOL, 0, 100.0)]);
    await tickAt(setup, engine, T + 3 * BAR + 75_000, 99.8, 100.0);
    // The scoring pass runs in the background: a few ticks let it finish and the book decide.
    await tickAt(setup, engine, T + 3 * BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 3 * BAR + 77_000, 99.8, 100.0);
    setup.setScoreOutcomes([]);

    // Bar 4: signal fires again (-8), entered!
    setup.setScoreOutcomes([scored(T + 3 * BAR, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + 4 * BAR + 75_000, 99.8, 100.0);
    // The scoring pass runs in the background: a few ticks let it finish and the book decide.
    await tickAt(setup, engine, T + 4 * BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 4 * BAR + 77_000, 99.8, 100.0);
    setup.setScoreOutcomes([]);

    const entryOrders = setup.store.orders.filter((o) => o.book === 't80e' && o.role === 'entry');
    expect(entryOrders).toHaveLength(2);
    expect(entryOrders[1].reason).toMatch(/, first signal of its episode$/);
  });

  it('12. t80x: both rules together', async () => {
    const base = makeTestSetup().config.books[0];
    const setup = makeV8Setup([{ ...base, book: 't80x', rule: T80X_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    // Bar 1 enters as first signal of episode
    setup.setScoreOutcomes([scored(T, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + BAR + 75_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 77_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 78_000, 100.2, 100.3);
    setup.setScoreOutcomes([]);

    const pos = setup.store.positions.find((p) => p.book === 't80x')!;
    expect(pos.entryPrice).toBe(100);
    expect(pos.exitPlan.stopPrice).toBe(102);

    // Trail stop to 100 at ask 98
    await tickAt(setup, engine, T + BAR + 79_000, 97.9, 98.0);
    expect(pos.exitPlan.stopPrice).toBe(100);

    const trails = setup.store.audit.filter((a) => a.kind === 'stop_trail_started' && a.book === 't80x');
    expect(trails).toHaveLength(1);

    // Bounce closes with trailing stop
    await tickAt(setup, engine, T + BAR + 80_000, 99.9, 100.0);
    expect(pos.status).toBe('closed');
    expect(pos.exitReason).toBe('trailing stop');

    // Bar 2: still_on, skipped as not_fresh
    setup.setScoreOutcomes([scored(T + BAR, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + 2 * BAR + 75_000, 99.8, 100.0);
    // The scoring pass runs in the background: a few ticks let it finish and the book decide.
    await tickAt(setup, engine, T + 2 * BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 2 * BAR + 77_000, 99.8, 100.0);
    setup.setScoreOutcomes([]);

    const orders = setup.store.orders.filter((o) => o.book === 't80x' && o.role === 'entry');
    expect(orders).toHaveLength(1);
    const evalAudits = setup.store.audit.filter((a) => a.book === 't80x' && a.kind === 'evaluate');
    expect((evalAudits[1].detail as Loose).skips).toContainEqual(
      expect.objectContaining({ symbol: SYMBOL, reason: 'not_fresh' })
    );
  });

  it('13. the config of a trailing or episode book is checked at construction', () => {
    const setup = makeV8Setup();
    const base = makeTestSetup().config.books[0];

    // Trailing book without stopUnits dependency throws RangeError naming the book
    expect(
      () =>
        new TraderEngine(
          { ...setup.config, books: [{ ...base, book: 't80t', rule: T80T_RULE }] },
          { ...setup.deps, stopUnits: undefined }
        )
    ).toThrow(/book t80t/);

    // trail: { activateUnits: 0, distanceUnits: 2 } throws
    expect(
      () =>
        new TraderEngine(
          {
            ...setup.config,
            books: [
              {
                ...base,
                book: 't80t',
                rule: {
                  ...T80T_RULE,
                  managed: { ...T80T_RULE.managed!, trail: { activateUnits: 0, distanceUnits: 2 } },
                },
              },
            ],
          },
          setup.deps
        )
    ).toThrow(RangeError);

    // episode: { rearmShift: 0.3, maxBars: 180 } on quantiles 0.8 and 0.2 throws
    expect(
      () =>
        new TraderEngine(
          {
            ...setup.config,
            books: [
              {
                ...base,
                book: 't80e',
                rule: { ...T80E_RULE, episode: { rearmShift: 0.3, maxBars: 180 } },
              },
            ],
          },
          setup.deps
        )
    ).toThrow(RangeError);

    // The three real rules construct without error
    expect(
      () =>
        new TraderEngine(
          {
            ...setup.config,
            books: [
              { ...base, book: 't80t', rule: T80T_RULE },
              { ...base, book: 't80e', rule: T80E_RULE },
              { ...base, book: 't80x', rule: T80X_RULE },
            ],
          },
          setup.deps
        )
    ).not.toThrow();
  });

  it('14. every row the new books write carries engine version 8', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const position = await openShort(setup, engine);

    // Trail and close
    await tickAt(setup, engine, T + 79_000, 95.9, 96.0);
    await tickAt(setup, engine, T + 80_000, 97.9, 98.0);
    expect(position.status).toBe('closed');

    const orders = setup.store.orders.filter((o) => o.book === 't80t');
    expect(orders.length).toBeGreaterThan(0);
    for (const o of orders) {
      expect(o.engineVersion).toBe(8);
    }

    const fills = setup.store.fills.filter((f) => f.book === 't80t');
    expect(fills.length).toBeGreaterThan(0);
    for (const f of fills) {
      expect(f.engineVersion).toBe(8);
    }

    const positions = setup.store.positions.filter((p) => p.book === 't80t');
    expect(positions.length).toBeGreaterThan(0);
    for (const p of positions) {
      expect(p.engineVersion).toBe(8);
    }

    const audits = setup.store.audit.filter((a) => a.book === 't80t');
    expect(audits.length).toBeGreaterThan(0);
    for (const a of audits) {
      expect(a.engineVersion).toBe(8);
    }
  });

  it('15. the books of earlier versions are untouched by the new code', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80d', rule: T80D_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const exitPlanUpdateCalls: Loose[] = [];
    const origUpdate = setup.store.updateOpenPosition.bind(setup.store);
    setup.store.updateOpenPosition = async (id: string, patch: Loose) => {
      if (patch.exitPlan !== undefined) {
        exitPlanUpdateCalls.push(patch.exitPlan);
      }
      return origUpdate(id, patch);
    };

    // Enter short at 100 with stop 102
    setup.setScoreOutcomes([scored(T - BAR, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + 75_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 77_000, 99.8, 100.0);
    await tickAt(setup, engine, T + 78_000, 100.2, 100.3);
    setup.setScoreOutcomes([]);

    // Path of tests 1 to 4: asks 99.5, 99, 98.01, 98, 97, 96, 97.5, 98
    await tickAt(setup, engine, T + 79_000, 99.4, 99.5);
    await tickAt(setup, engine, T + 80_000, 98.9, 99.0);
    await tickAt(setup, engine, T + 81_000, 98.0, 98.01);
    await tickAt(setup, engine, T + 82_000, 97.9, 98.0);
    await tickAt(setup, engine, T + 83_000, 96.9, 97.0);
    await tickAt(setup, engine, T + 84_000, 95.9, 96.0);
    await tickAt(setup, engine, T + 85_000, 97.4, 97.5);
    await tickAt(setup, engine, T + 86_000, 97.9, 98.0);

    expect(exitPlanUpdateCalls).toHaveLength(0);

    const pos = setup.store.positions.find((p) => p.book === 't80d')!;
    expect(pos.exitPlan.trail).toBeUndefined();
    expect(pos.exitPlan.stopPrice).toBe(102);

    expect(setup.store.audit.filter((a) => a.kind === 'stop_trail_started')).toHaveLength(0);

    const skips = setup.store.audit
      .filter((a) => a.kind === 'evaluate')
      .flatMap((a) => (a.detail as Loose).skips ?? []);
    expect(skips.some((s: Loose) => s.reason === 'not_fresh')).toBe(false);
  });

  it('16. trailIsActive: the exported test of a stored trail', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };

    // Short: entry 100, unit 1, best 98 -> favour = 2 units, active
    expect(
      trailIsActive(
        {
          side: 'short',
          entryPrice: 100,
          exitPlan: { timeStopAt: 0, stopPrice: 100, trail: { unit: 1, best: 98 } },
        },
        plan
      )
    ).toBe(true);

    // Short: best 98.01 -> favour = 1.99 units, not active
    expect(
      trailIsActive(
        {
          side: 'short',
          entryPrice: 100,
          exitPlan: { timeStopAt: 0, stopPrice: 102, trail: { unit: 1, best: 98.01 } },
        },
        plan
      )
    ).toBe(false);

    // Undefined position: false
    expect(trailIsActive(undefined, plan)).toBe(false);

    // No trail on plan: false
    expect(
      trailIsActive(
        {
          side: 'short',
          entryPrice: 100,
          exitPlan: { timeStopAt: 0, stopPrice: 102 },
        },
        plan
      )
    ).toBe(false);

    // Null trail: false
    expect(
      trailIsActive(
        {
          side: 'short',
          entryPrice: 100,
          exitPlan: { timeStopAt: 0, stopPrice: 102, trail: null },
        },
        plan
      )
    ).toBe(false);

    // Long mirrored: entry 100, unit 1, best 102 -> favour = 2 units, active
    expect(
      trailIsActive(
        {
          side: 'long',
          entryPrice: 100,
          exitPlan: { timeStopAt: 0, stopPrice: 100, trail: { unit: 1, best: 102 } },
        },
        plan
      )
    ).toBe(true);

    // Long mirrored: best 101.99 -> favour = 1.99 units, not active
    expect(
      trailIsActive(
        {
          side: 'long',
          entryPrice: 100,
          exitPlan: { timeStopAt: 0, stopPrice: 98, trail: { unit: 1, best: 101.99 } },
        },
        plan
      )
    ).toBe(false);
  });

  // ---- Added by the main session. ----

  it('17. a managed plan with a trail and no protective stop is refused, naming the book', () => {
    const setup = makeV8Setup();
    const base = makeTestSetup().config.books[0];
    const noStop = { ...T80T_RULE, managed: { ...T80T_RULE.managed!, stopUnits: undefined } };
    expect(() => new TraderEngine({ ...setup.config, books: [{ ...base, book: 't80t', rule: noStop }] }, setup.deps)).toThrow(
      /book t80t managed trail needs a protective stop/
    );
  });

  it('18. a trail write the store refuses (the position closed meanwhile) changes nothing and writes no audit row', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openShort(setup, engine);
    setup.store.updateOpenPosition = async (_id: string, patch: Loose) => (patch.exitPlan !== undefined ? false : true);
    await tickAt(setup, engine, T + 79_000, 97.9, 98.0);
    expect(position.exitPlan.stopPrice).toBe(102);
    expect(setup.store.audit.filter((a) => a.kind === 'stop_trail_started')).toHaveLength(0);
    expect(position.status).toBe('open');
  });

  // ---- After the Opus review of engine version 8. ----

  it('19. review: a trailed stop that fires while the time-limit exit rests as a limit closes with the reason trailing stop', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openShort(setup, engine);
    await tickAt(setup, engine, T + 79_000, 95.9, 96.0);
    expect(position.exitPlan.stopPrice).toBe(98);
    // The time limit: a limit exit rests at the touch.
    await tickAt(setup, engine, T + 6 * BAR, 96.9, 97.0);
    await tickAt(setup, engine, T + 6 * BAR + 1000, 96.9, 97.0);
    expect(setup.broker.resting().length).toBe(1);
    expect(position.status).toBe('open');
    // The bounce reaches the trailed stop while the limit rests: the limit is cancelled, the market close follows.
    for (let i = 2; i < 8 && position.status === 'open'; i++) {
      await tickAt(setup, engine, T + 6 * BAR + i * 1000, 98.0, 98.1);
    }
    expect(position.status).toBe('closed');
    expect(position.exitReason).toBe('trailing stop');
  });

  it('20. review: an episode book reads its history maxBars bars further back, and the other books read their window as before', async () => {
    const base = makeTestSetup().config.books[0];
    const setup = makeV8Setup([
      { ...base, book: 't80d', rule: T80D_RULE },
      { ...base, book: 't80e', rule: T80E_RULE },
    ]);
    const reads: Array<{ fromBarT: number; toBarT: number }> = [];
    const orig = setup.store.listReadingWindow.bind(setup.store);
    setup.store.listReadingWindow = async (q: Parameters<typeof orig>[0]) => {
      reads.push({ fromBarT: q.fromBarT, toBarT: q.toBarT });
      return orig(q);
    };
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes([scored(T, SYMBOL, -8, 100.0)]);
    await tickAt(setup, engine, T + BAR + 75_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 76_000, 99.8, 100.0);
    await tickAt(setup, engine, T + BAR + 77_000, 99.8, 100.0);
    const window = T - T80D_RULE.lookbackBars * BAR;
    const longer = window - T80E_RULE.episode!.maxBars * BAR;
    expect(reads.map((r) => r.fromBarT)).toContain(window);
    expect(reads.map((r) => r.fromBarT)).toContain(longer);
    expect(new Set(reads.map((r) => r.toBarT))).toEqual(new Set([T - BAR]));
    // The t80d decision is the same as without the episode book beside it.
    expect(setup.store.orders.filter((o) => o.book === 't80d' && o.role === 'entry')).toHaveLength(1);
  });

  it('21. review: a failed audit write keeps the moved stop and logs its own line', async () => {
    const setup = makeV8Setup([{ ...makeTestSetup().config.books[0], book: 't80t', rule: T80T_RULE }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openShort(setup, engine);
    const origAudit = setup.store.appendAudit.bind(setup.store);
    setup.store.appendAudit = async (row: Parameters<typeof origAudit>[0]) => {
      if (row.kind === 'stop_trail_started') throw new Error('audit down');
      return origAudit(row);
    };
    await tickAt(setup, engine, T + 79_000, 97.9, 98.0);
    expect(position.exitPlan.stopPrice).toBe(100);
    expect(setup.logs.some((l) => l.data?.event === 'trail_audit_error')).toBe(true);
    expect(setup.logs.some((l) => l.data?.event === 'trail_store_error')).toBe(false);
  });
});
