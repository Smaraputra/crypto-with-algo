// @vitest-environment node
/**
 * Engine version 3: a managed book with a protective stop, an information exit, a longer hold and a
 * re-entry when a coin signals again while its exit rests. The limit order mechanics themselves are
 * pinned in engine-managed.test.ts.
 */
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { TraderEngine } from './engine';
import type { PerpScoreOutcome } from './perp-score';
import { P1A_RULE, type TailRuleConfig } from './rules-tail';
import type { StopUnit } from './stop-unit';
import type { StopUnitsResult } from './stop-units';
import type { TraderPositionRecord } from './types';

const BAR = 14_400_000;
const T = Date.UTC(2026, 10, 16, 0); // close of the first signal bar
const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'];
/** The dynamic twin of the tests: 80th and 20th percentiles of a 20-bar window, the version 3 plan. */
const DYN: TailRuleConfig = {
  ...P1A_RULE,
  lookbackBars: 20,
  minReadings: 10,
  upperQ: 0.8,
  lowerQ: 0.2,
  managed: { restMs: 900_000, stopUnits: 2, exitShift: 0.2, maxHoldBars: 6 },
};

const unit = (pct: number): StopUnit => ({ pct, medianTrueRangePct: pct / 2, ranges: 1000, flooredOrCapped: false });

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

/**
 * Books control, p1a (here the managed rule), manual. Readings -10..9 repeated over 60 bars before the
 * first signal bar: in any 20-bar window the 80th percentile is 5.2, the 20th -6.2, the 60th 1.4, the
 * 40th -2.4. Stop units: BTC 2%, SOL 3%, ETH none.
 */
function setupDyn(rule: TailRuleConfig = DYN, units?: Map<string, StopUnit | null>) {
  const setup = makeTestSetup();
  const [control, manual] = setup.config.books;
  setup.config = { ...setup.config, books: [control, { ...control, book: 'p1a', rule }, manual] };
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
  const unitCalls: Array<{ barT: number }> = [];
  const byCoin = units ?? new Map<string, StopUnit | null>([['BTCUSDT', unit(0.02)], ['ETHUSDT', null], ['SOLUSDT', unit(0.03)]]);
  setup.deps = {
    ...setup.deps,
    stopUnits: async ({ barT }): Promise<StopUnitsResult> => {
      unitCalls.push({ barT });
      return {
        units: new Map(byCoin),
        missing: [...byCoin].filter(([, u]) => u === null).map(([symbol]) => ({ symbol, reason: 'no_unit' as const, detail: 'test' })),
      };
    },
  };
  return { setup, unitCalls };
}

async function tickAt(
  setup: ReturnType<typeof makeTestSetup>,
  engine: TraderEngine,
  t: number,
  btc: [number, number],
  others: { eth?: [number, number]; sol?: [number, number] } = {}
) {
  setup.quotesMap.set('BTCUSDT', { bid: btc[0], ask: btc[1], t });
  setup.quotesMap.set('ETHUSDT', { bid: (others.eth ?? [50, 50.1])[0], ask: (others.eth ?? [50, 50.1])[1], t });
  setup.quotesMap.set('SOLUSDT', { bid: (others.sol ?? [20, 20.1])[0], ask: (others.sol ?? [20, 20.1])[1], t });
  const report = await engine.tick(t);
  await engine.idle();
  return report;
}

/** Bar 0 signals a BTC long (trend 8, close 100.05) and an ETH long (no stop unit); the limit fills as maker at 100. */
async function openLong(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine) {
  setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 8, 100.05), scored(T - BAR, 'ETHUSDT', 8, 50.05), scored(T - BAR, 'SOLUSDT', 0, 20)]);
  await tickAt(setup, engine, T + 75_000, [100.0, 100.2]);
  await tickAt(setup, engine, T + 76_000, [100.0, 100.2]);
  await tickAt(setup, engine, T + 77_000, [100.0, 100.2]);
  await tickAt(setup, engine, T + 78_000, [99.7, 99.8]);
  setup.setScoreOutcomes([]);
  return setup.store.positions.find((p) => p.book === 'p1a' && p.symbol === 'BTCUSDT')!;
}

const p1aOrders = (setup: ReturnType<typeof makeTestSetup>) => setup.store.orders.filter((o) => o.book === 'p1a');
const p1aAudit = (setup: ReturnType<typeof makeTestSetup>, kind: string) =>
  setup.store.audit.filter((a) => a.book === 'p1a' && a.kind === kind);

describe('engine version 3: the managed plan', () => {
  it('1. the plan is validated: stopUnits only 2 and only with a stopUnits dependency, exitShift keeps the exit quantiles apart, maxHoldBars a whole number', () => {
    const make = (managed: TailRuleConfig['managed'], withUnits = true) => {
      const { setup } = setupDyn({ ...DYN, managed });
      const deps = withUnits ? setup.deps : { ...setup.deps, stopUnits: undefined };
      return () => new TraderEngine(setup.config, deps);
    };
    expect(make({ restMs: 900_000, stopUnits: 3 as 2 })).toThrow('managed stopUnits must be 2');
    expect(make({ restMs: 900_000, stopUnits: 2 }, false)).toThrow('has a protective stop and the engine has no stopUnits dependency');
    expect(make({ restMs: 900_000, exitShift: 0 })).toThrow(RangeError);
    expect(make({ restMs: 900_000, exitShift: 0.3 })).toThrow(RangeError); // 0.5 is not below 0.5
    expect(make({ restMs: 900_000, maxHoldBars: 0 })).toThrow(RangeError);
    expect(make({ restMs: 900_000, maxHoldBars: 1.5 })).toThrow(RangeError);
    expect(make({ restMs: 900_000, stopUnits: 2, exitShift: 0.29, maxHoldBars: 6 })).not.toThrow();
    expect(make({ restMs: 900_000 }, false)).not.toThrow();
  });

  it('2. the stop units of a bar are asked once, in the scoring pass, and a coin without one is skipped as no_stop_unit; the evaluate row names the units', async () => {
    const { setup, unitCalls } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    expect(unitCalls).toEqual([{ barT: T - BAR }]);
    const evaluate = p1aAudit(setup, 'evaluate')[0].detail as { skips: unknown[]; tail: { stopUnits: unknown } };
    expect(evaluate.skips).toContainEqual({ symbol: 'ETHUSDT', reason: 'no_stop_unit', score: 8 });
    expect(evaluate.tail.stopUnits).toEqual({
      units: { BTCUSDT: 0.02, ETHUSDT: null, SOLUSDT: 0.03 },
      missing: [{ symbol: 'ETHUSDT', reason: 'no_unit', detail: 'test' }],
    });
    expect(p1aOrders(setup).map((o) => o.symbol)).toEqual(['BTCUSDT']);
    // The stop is set from the fill (100 less 2%), the hold is 6 bars from the signal bar's close.
    expect(position.exitPlan).toEqual({ timeStopAt: T + 6 * BAR, stopPrice: 98 });
  });

  it('3. with no stop units for the bar the managed book enters nothing, and a book without a stop is not asked for any', async () => {
    const failing = setupDyn();
    failing.setup.deps = { ...failing.setup.deps, stopUnits: async () => { throw new Error('venue down'); } };
    const engine = new TraderEngine(failing.setup.config, failing.setup.deps);
    await engine.start(T);
    await openLong(failing.setup, engine);
    expect(p1aOrders(failing.setup)).toEqual([]);
    expect(failing.setup.logs.some((l) => l.data.event === 'stopUnits_rejected')).toBe(true);
    const skips = (p1aAudit(failing.setup, 'evaluate')[0].detail as { skips: Array<{ symbol: string; reason: string }> }).skips;
    expect(skips.filter((s) => s.reason === 'no_stop_unit').map((s) => s.symbol)).toEqual(['BTCUSDT', 'ETHUSDT']);

    const plain = setupDyn({ ...DYN, managed: { restMs: 900_000 } });
    const engine2 = new TraderEngine(plain.setup.config, plain.setup.deps);
    await engine2.start(T);
    await openLong(plain.setup, engine2);
    expect(plain.unitCalls).toEqual([]);
  });

  it('4. the stop fires on the bid for a long at market with reason protective stop, not on a stale quote', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await tickAt(setup, engine, T + 79_000, [98.1, 98.2]);
    expect(position.status).toBe('open');
    // A stale quote at the stop: the BTC quote is not renewed (the engine keeps the 79 s one).
    setup.quotesMap.set('BTCUSDT', { bid: 97.0, ask: 97.1, t: T + 79_000 });
    await engine.tick(T + 85_000);
    await engine.idle();
    expect(position.status).toBe('open');
    const report = await tickAt(setup, engine, T + 86_000, [98.0, 98.1]);
    expect(report.exits).toBe(1);
    expect(position.status).toBe('closed');
    expect(position.exitReason).toBe('protective stop');
    expect(position.exitPrice).toBeCloseTo(98.0 * (1 - 0.0002), 10);
  });

  it('5. the stop fires on the ask for a short', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', -9, 99.95), scored(T - BAR, 'ETHUSDT', 0, 50), scored(T - BAR, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + 75_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 76_000, [99.8, 100.0]); // a SELL at 100.0
    await tickAt(setup, engine, T + 77_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 78_000, [100.2, 100.3]); // maker fill at 100
    const position = setup.store.positions.find((p) => p.book === 'p1a')!;
    expect(position).toMatchObject({ side: 'short', entryPrice: 100, exitPlan: { stopPrice: 102 } });
    await tickAt(setup, engine, T + 79_000, [101.8, 101.9]);
    expect(position.status).toBe('open');
    await tickAt(setup, engine, T + 80_000, [101.9, 102.0]);
    expect(position.exitReason).toBe('protective stop');
  });

  it('6. a stop while an exit rests cancels the exit first and closes at market once the cancel has landed, never with two exits', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    // The time stop: a limit SELL rests at the ask 101.2.
    await tickAt(setup, engine, T + 6 * BAR, [101.0, 101.2]);
    const limit = p1aOrders(setup).find((o) => o.role === 'exit')!;
    expect(limit).toMatchObject({ type: 'limit', status: 'resting', reason: 'time stop reached' });
    await tickAt(setup, engine, T + 6 * BAR + 1000, [97.9, 98.0]); // the stop is touched: cancel asked
    expect(setup.logs.some((l) => l.data.event === 'pending_exit_cancel' && l.data.cause === 'stop')).toBe(true);
    expect(position.status).toBe('open');
    await tickAt(setup, engine, T + 6 * BAR + 2000, [97.9, 98.0]); // cancel landed: the market stop
    expect(limit).toMatchObject({ status: 'cancelled', closeReason: 'cancelled: stop' });
    expect(position.exitReason).toBe('protective stop');
    const exits = p1aOrders(setup).filter((o) => o.role === 'exit');
    expect(exits.map((o) => [o.type, o.status, o.replacesOrderId])).toEqual([
      ['limit', 'cancelled', null],
      ['market', 'filled', limit.orderId],
    ]);
  });

  it('7. a kill holds the stop: no order, one log line naming the position', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    setup.store.state.killed = true;
    await tickAt(setup, engine, T + 79_000, [97.0, 97.1]);
    await tickAt(setup, engine, T + 80_000, [97.0, 97.1]);
    expect(position.status).toBe('open');
    expect(p1aOrders(setup).filter((o) => o.role === 'exit')).toEqual([]);
    expect(setup.logs.filter((l) => l.data.event === 'stop_held_by_kill').map((l) => l.data.positionId)).toEqual([position.positionId]);
  });

  it('8. the information exit: a reading back inside the 60th percentile rests a limit exit at the touch with the numbers in its reason; a reading still above holds', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    // Bar 1: reading 3 is above the 60th percentile (1.4): hold.
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 3, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]);
    const hold = (p1aAudit(setup, 'evaluate')[1].detail as { tail: { exits: Array<{ why: string }> } }).tail.exits;
    expect(hold).toMatchObject([{ positionId: position.positionId, decision: 'hold', why: 'inside' }]);
    expect(p1aOrders(setup).filter((o) => o.role === 'exit')).toEqual([]);
    // Bar 2: reading 1 has fallen back: a limit SELL at the ask, the reason carries the numbers.
    setup.setScoreOutcomes([scored(T + BAR, 'BTCUSDT', 1, 101), scored(T + BAR, 'ETHUSDT', 0, 50), scored(T + BAR, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + 2 * BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 2 * BAR + 76_000, [101.0, 101.2]);
    const exit = p1aOrders(setup).find((o) => o.role === 'exit')!;
    expect(exit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 101.2 });
    expect(exit.reason).toMatch(/^reading fell back: 1\.00 < 60th pct 1\.40$/);
    await tickAt(setup, engine, T + 2 * BAR + 77_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 2 * BAR + 78_000, [101.4, 101.5]);
    expect(position).toMatchObject({ status: 'closed', exitPrice: 101.2, exitReason: exit.reason });
  });

  it('9. a new opposite signal while the exit rests: the exit goes to market once its cancel lands and the new entry follows at market in the same tick', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', -9, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]); // information exit rests, the short signal plans a re-entry
    expect(p1aAudit(setup, 'reentry_planned').map((a) => a.detail)).toEqual([
      { symbol: 'BTCUSDT', positionId: position.positionId, exitOrderId: expect.any(String), side: 'short', signalBarT: T },
    ]);
    const report = await tickAt(setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    expect(report.entries).toBe(1);
    expect(report.exits).toBe(1);
    expect(position.status).toBe('closed');
    expect(position.exitReason).toMatch(/^reading fell back/);
    // The market close names the limit exit it replaces, which was cancelled for the new signal.
    const exitOrders = p1aOrders(setup).filter((o) => o.role === 'exit');
    expect(exitOrders.map((o) => [o.type, o.status])).toEqual([['limit', 'cancelled'], ['market', 'filled']]);
    expect(exitOrders[0].closeReason).toBe('cancelled: signal');
    expect(exitOrders[1].replacesOrderId).toBe(exitOrders[0].orderId);
    const short = setup.store.positions.find((p) => p.book === 'p1a' && p.status === 'open')!;
    // Sized again at the market (101 less 2 bps) from the equity after the long's close (about 1000.86):
    // 100.086 / 100.9798 floored to the step is 0.991. The stop is 2% above the fill, on the tick: 103.
    expect(short).toMatchObject({ side: 'short', qty: 0.991, exitPlan: { timeStopAt: T + BAR + 6 * BAR, stopPrice: 103 } });
    expect(short.entryPrice).toBeCloseTo(101.0 * (1 - 0.0002), 10);
    const reentry = p1aOrders(setup).find((o) => o.role === 'entry' && o.positionId === short.positionId)!;
    expect(reentry.reason).toMatch(/; market after the earlier position closed$/);
  });

  it('10. a same-direction signal on the bar of the time stop: the resting time-stop exit goes to market and the long is entered again', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await tickAt(setup, engine, T + 6 * BAR, [101.0, 101.2]); // time stop: a limit exit rests
    await tickAt(setup, engine, T + 6 * BAR + 1000, [101.0, 101.2]); // its arrival (the engine ticks every second)
    setup.setScoreOutcomes([scored(T + 5 * BAR, 'BTCUSDT', 8, 101.1), scored(T + 5 * BAR, 'ETHUSDT', 0, 50), scored(T + 5 * BAR, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + 6 * BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 6 * BAR + 76_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + 6 * BAR + 77_000, [101.0, 101.2]);
    expect(position).toMatchObject({ status: 'closed', exitReason: 'time stop reached' });
    const again = setup.store.positions.filter((p) => p.book === 'p1a' && p.status === 'open');
    expect(again.map((p) => [p.symbol, p.side])).toEqual([['BTCUSDT', 'long']]);
  });

  it('11. a planned re-entry is lost to a kill, and to its deadline when the position has not closed in time', async () => {
    const killed = setupDyn();
    const engine = new TraderEngine(killed.setup.config, killed.setup.deps);
    await engine.start(T);
    await openLong(killed.setup, engine);
    killed.setup.setScoreOutcomes([scored(T, 'BTCUSDT', -9, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(killed.setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(killed.setup, engine, T + BAR + 76_000, [101.0, 101.2]);
    killed.setup.store.state.killed = true;
    await tickAt(killed.setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    expect(p1aAudit(killed.setup, 'entry_lost').map((a) => a.detail.cause)).toEqual(['kill']);
    expect(killed.setup.store.positions.filter((p) => p.book === 'p1a' && p.side === 'short')).toEqual([]);

    const late = setupDyn();
    const engine2 = new TraderEngine(late.setup.config, late.setup.deps);
    await engine2.start(T);
    await openLong(late.setup, engine2);
    late.setup.setScoreOutcomes([scored(T, 'BTCUSDT', -9, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(late.setup, engine2, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(late.setup, engine2, T + BAR + 76_000, [101.0, 101.2]);
    // No tick until after the deadline (the signal close plus 10 minutes).
    await tickAt(late.setup, engine2, T + BAR + 600_001, [101.0, 101.2]);
    expect(p1aAudit(late.setup, 'entry_lost').map((a) => a.detail.cause)).toEqual(['re-entry deadline passed']);
  });

  it('12. a stop beyond the liquidation price is refused before any order: stop_beyond_liquidation', async () => {
    const { setup } = setupDyn(DYN, new Map([['BTCUSDT', unit(0.99)], ['ETHUSDT', null], ['SOLUSDT', null]]));
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    // A short at 1x liquidates near twice its price (99.95 * 2 / 1.01 = 197.9): a 99% stop lies beyond it.
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', -9, 99.95), scored(T - BAR, 'ETHUSDT', 0, 50), scored(T - BAR, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + 75_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 76_000, [99.8, 100.0]);
    const skips = (p1aAudit(setup, 'evaluate')[0].detail as { skips: Array<{ symbol: string; reason: string }> }).skips;
    expect(skips).toContainEqual({ symbol: 'BTCUSDT', reason: 'stop_beyond_liquidation', score: -9 });
    expect(p1aOrders(setup)).toEqual([]);
  });

  it('13. one reading window per coin per bar is read for every trend book, and a failed read is shared: no book decides on that coin', async () => {
    const { setup } = setupDyn();
    const [control, managed, manual] = setup.config.books;
    // A second tail book (market) ranking the same reading over the same window.
    setup.config = { ...setup.config, books: [control, managed, { ...control, book: 't80', rule: { ...DYN, book: 't80', managed: undefined, ruleId: 'static-test' } }, manual] };
    setup.store.rejectOnListReadingWindowSymbol = 'ETHUSDT';
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await openLong(setup, engine);
    const reads = setup.store.callHistory.filter((c) => c.method === 'listReadingWindow').map((c) => (c.args as { symbol: string }).symbol);
    expect(reads.sort()).toEqual(['BTCUSDT', 'ETHUSDT', 'SOLUSDT']);
    for (const book of ['p1a', 't80']) {
      const row = setup.store.audit.find((a) => a.book === book && a.kind === 'evaluate')!.detail as { tail: { windowReadFailed: string[] } };
      expect(row.tail.windowReadFailed).toEqual(['ETHUSDT']);
    }
    // The static book entered BTC at market, the managed one by limit.
    expect(setup.store.positions.filter((p) => p.book === 't80').map((p) => p.symbol)).toEqual(['BTCUSDT']);
  });
});

describe('engine version 3: a re-entry waits for the close', () => {
  it('15. a tick before the cancel has landed finds the position still open: the re-entry waits and is entered once the position has closed', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', -9, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]); // the cancel is asked, it lands at + 76_100
    await tickAt(setup, engine, T + BAR + 76_050, [101.0, 101.2]); // the position is still open: wait
    expect(position.status).toBe('open');
    expect(p1aAudit(setup, 'entry_lost')).toEqual([]);
    expect(setup.store.positions.filter((p) => p.book === 'p1a' && p.side === 'short')).toEqual([]);
    await tickAt(setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    expect(position.status).toBe('closed');
    expect(setup.store.positions.filter((p) => p.book === 'p1a' && p.side === 'short' && p.status === 'open')).toHaveLength(1);
  });
});

describe('engine version 3: guards found in review', () => {
  it('16. a flatten drops a planned re-entry: entry_lost with cause flatten, and no position after flatten_done', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', -9, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]); // re-entry planned, exit cancel asked
    setup.store.state.flattenRequestedAt = T + BAR + 76_500;
    await tickAt(setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 78_000, [101.0, 101.2]);
    expect(position.status).toBe('closed');
    expect(p1aAudit(setup, 'entry_lost').map((a) => a.detail.cause)).toEqual(['flatten']);
    expect(setup.store.audit.filter((a) => a.kind === 'flatten_done')).toHaveLength(1);
    expect(setup.store.positions.filter((p) => p.book === 'p1a' && p.status === 'open')).toEqual([]);
  });

  it('17. no second exit for one position: an information exit is not decided while the time-stop exit rests, and a stop and a time stop on one tick close once', async () => {
    const a = setupDyn();
    const engine = new TraderEngine(a.setup.config, a.setup.deps);
    await engine.start(T);
    await openLong(a.setup, engine);
    await tickAt(a.setup, engine, T + 6 * BAR, [101.0, 101.2]); // the time-stop exit rests
    await tickAt(a.setup, engine, T + 6 * BAR + 1000, [101.0, 101.2]);
    // The bar of the time stop: reading -5 is inside the 60th percentile (an information exit) but no signal.
    a.setup.setScoreOutcomes([scored(T + 5 * BAR, 'BTCUSDT', -5, 101), scored(T + 5 * BAR, 'ETHUSDT', 0, 50), scored(T + 5 * BAR, 'SOLUSDT', 0, 20)]);
    await tickAt(a.setup, engine, T + 6 * BAR + 75_000, [101.0, 101.2]);
    await tickAt(a.setup, engine, T + 6 * BAR + 76_000, [101.0, 101.2]);
    expect(p1aOrders(a.setup).filter((o) => o.role === 'exit')).toHaveLength(1);
    const detail = (p1aAudit(a.setup, 'evaluate').at(-1)!.detail as { tail: { exits: Array<{ why: string }> } }).tail.exits;
    expect(detail).toMatchObject([{ decision: 'hold', why: 'exit_pending' }]);

    const b = setupDyn();
    const engine2 = new TraderEngine(b.setup.config, b.setup.deps);
    await engine2.start(T);
    const position = await openLong(b.setup, engine2);
    // At the time stop the bid is already below the stop: the stop closes it, no limit exit is placed.
    const report = await tickAt(b.setup, engine2, T + 6 * BAR, [97.0, 97.1]);
    expect(report.exits).toBe(1);
    expect(position.exitReason).toBe('protective stop');
    expect(p1aOrders(b.setup).filter((o) => o.role === 'exit').map((o) => o.type)).toEqual(['market']);
  });

  it('18. an information exit refused at placement is recorded as exit_lost; a failed window reads window_failed', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 1, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    // The evaluation tick has no new BTC quote: the touch is 1 bar old, the limit is refused (no fresh quote).
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + BAR + 76_000 });
    await engine.tick(T + BAR + 81_000);
    await engine.idle();
    expect(position.status).toBe('open');
    expect(p1aAudit(setup, 'exit_lost').map((a) => a.detail)).toEqual([
      { orderId: null, positionId: position.positionId, reason: 'reading fell back: 1.00 < 60th pct 1.40', cause: 'limit exit rejected: no_fresh_quote' },
    ]);

    // A failed window read on the next bar: the information exit holds and says why.
    const failed = setupDyn();
    const engine2 = new TraderEngine(failed.setup.config, failed.setup.deps);
    await engine2.start(T);
    const pos2 = await openLong(failed.setup, engine2);
    failed.setup.store.rejectOnListReadingWindowSymbol = 'BTCUSDT';
    failed.setup.setScoreOutcomes([scored(T, 'BTCUSDT', 1, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(failed.setup, engine2, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(failed.setup, engine2, T + BAR + 76_000, [101.0, 101.2]);
    const exits = (p1aAudit(failed.setup, 'evaluate').at(-1)!.detail as { tail: { exits: unknown[] } }).tail.exits;
    expect(exits).toMatchObject([{ positionId: pos2.positionId, reading: 1, decision: 'hold', why: 'window_failed' }]);
    expect(pos2.status).toBe('open');
    expect(p1aOrders(failed.setup).filter((o) => o.role === 'exit')).toEqual([]);
  });

  it('19. a kill while an information exit rests: exit_cancelled with trigger info and exit_lost', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 1, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]); // the information exit rests
    setup.store.state.killed = true;
    await tickAt(setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 78_000, [101.0, 101.2]);
    expect(p1aAudit(setup, 'exit_cancelled').map((a) => a.detail)).toMatchObject([{ cause: 'kill', trigger: 'info' }]);
    expect(p1aAudit(setup, 'exit_lost').map((a) => a.detail.cause)).toEqual(['kill']);
    expect(position.status).toBe('open');
  });

  it('20. the other books do not wait for the stop units: the control enters on the evaluation tick while the units are still being asked', async () => {
    const { setup } = setupDyn();
    let release: (v: StopUnitsResult) => void = () => {};
    setup.deps = { ...setup.deps, stopUnits: () => new Promise<StopUnitsResult>((resolve) => { release = resolve; }) };
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 8, 100.05), scored(T - BAR, 'ETHUSDT', 0, 50), scored(T - BAR, 'SOLUSDT', 0, 20)].map((o) => ({ ...o, score: o.symbol === 'BTCUSDT' ? 40 : 0 })));
    setup.quotesMap.set('BTCUSDT', { bid: 100.0, ask: 100.2, t: T + 75_000 });
    await engine.tick(T + 75_000);
    // The scores are in, the units are not: nothing is evaluated yet, for any book.
    await new Promise((r) => setTimeout(r, 0));
    setup.quotesMap.set('BTCUSDT', { bid: 100.0, ask: 100.2, t: T + 76_000 });
    await engine.tick(T + 76_000);
    expect(setup.store.positions.filter((p) => p.book === 'control')).toEqual([]);
    release({ units: new Map([['BTCUSDT', unit(0.02)]]), missing: [] });
    await engine.idle();
    setup.quotesMap.set('BTCUSDT', { bid: 100.0, ask: 100.2, t: T + 77_000 });
    await engine.tick(T + 77_000);
    await engine.idle();
    expect(setup.store.positions.filter((p) => p.book === 'control').map((p) => p.symbol)).toEqual(['BTCUSDT']);
  });
});

describe('engine version 3: more guards', () => {
  it('21. a coin whose exit is already being cancelled for its stop is not planned for a re-entry: position_open', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    await tickAt(setup, engine, T + 6 * BAR, [101.0, 101.2]); // the time-stop exit rests
    await tickAt(setup, engine, T + 6 * BAR + 1000, [101.0, 101.2]);
    setup.setScoreOutcomes([scored(T + 5 * BAR, 'BTCUSDT', 8, 101.1), scored(T + 5 * BAR, 'ETHUSDT', 0, 50), scored(T + 5 * BAR, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + 6 * BAR + 75_000, [101.0, 101.2]);
    // On the evaluation tick the bid is below the stop: step 6 asks the cancel for the stop before step 8 decides.
    await tickAt(setup, engine, T + 6 * BAR + 76_000, [97.9, 98.0]);
    expect(p1aAudit(setup, 'reentry_planned')).toEqual([]);
    const skips = (p1aAudit(setup, 'evaluate').at(-1)!.detail as { skips: Array<{ symbol: string; reason: string }> }).skips;
    expect(skips).toContainEqual({ symbol: 'BTCUSDT', reason: 'position_open', score: 8 });
    await tickAt(setup, engine, T + 6 * BAR + 77_000, [97.9, 98.0]);
    expect(position.exitReason).toBe('protective stop');
    expect(setup.store.positions.filter((p) => p.book === 'p1a' && p.status === 'open')).toEqual([]);
  });

  it('22. an information exit whose limit expires on the tick a kill is seen is lost to the kill, with no market close', async () => {
    const { setup } = setupDyn();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const position = await openLong(setup, engine);
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 1, 101), scored(T, 'ETHUSDT', 0, 50), scored(T, 'SOLUSDT', 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    setup.store.state.killed = true;
    await tickAt(setup, engine, T + BAR + 76_000 + 900_000, [100.9, 101.0]);
    expect(p1aOrders(setup).filter((o) => o.role === 'exit').map((o) => [o.type, o.status])).toEqual([['limit', 'expired']]);
    expect(p1aAudit(setup, 'exit_lost').map((a) => a.detail.cause)).toEqual(['kill']);
    expect(position.status).toBe('open');
  });
});

describe('engine version 3: a seeded managed position', () => {
  it('14. a position without a stop price is never stopped (a book that gained a stop later)', async () => {
    const { setup } = setupDyn();
    const seeded: TraderPositionRecord = {
      positionId: 'seed-1',
      book: 'p1a',
      engineVersion: 2,
      ruleId: DYN.ruleId,
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - BAR,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 10 * BAR, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    };
    setup.store.positions.push(seeded);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await tickAt(setup, engine, T + 1000, [50, 50.1]);
    expect(setup.store.positions[0].status).toBe('open');
  });
});
