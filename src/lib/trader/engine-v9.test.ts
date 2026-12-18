// @vitest-environment node
/**
 * Engine version 9: the take-profit of the books pc90p and t80ep. The target is the stop's mirror on the
 * profit side (engine.ts exitBook, execution.ts targetPriceOf), a full close at market. The pure parts
 * are pinned in rules-managed.test.ts and execution-writers.test.ts.
 */
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { TraderEngine } from './engine';
import { targetPriceOf } from './execution';
import type { PerpScoreOutcome } from './perp-score';
import { PC90D_RULE, PC90P_RULE, T80D_RULE, T80E_RULE, T80EP_RULE, type TailRuleConfig } from './rules-tail';
import type { StopUnit } from './stop-unit';
import type { StopUnitsResult } from './stop-units';
import type { ReadingKind } from './types';

const BAR = 14_400_000;
const T = Date.UTC(2026, 10, 16, 0); // close of the first signal bar
const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'];

/** The production rules over a 20-bar window. */
const SHORT = { lookbackBars: 20, minReadings: 10 };
const PCD: TailRuleConfig = { ...PC90D_RULE, ...SHORT };
const PCP: TailRuleConfig = { ...PC90P_RULE, ...SHORT };

/** A loosely typed argument of a wrapped fake store method, read by field name in these tests. */
type Loose = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

const unit = (pct: number): StopUnit => ({ pct, medianTrueRangePct: pct / 2, ranges: 1000, flooredOrCapped: false });

/** A score row with a trend and a price composite of one's choosing (see engine-v4.test.ts). */
const scored = (barT: number, symbol: string, trend: number, composite: number, close = 100): PerpScoreOutcome => ({
  status: 'scored',
  symbol,
  interval: '4h',
  barT,
  score: 0,
  tier: 'neutral',
  confidence: 0.5,
  close,
  components: [
    { category: 'trend', score: trend, weight: 0.27 },
    { category: 'momentum', score: 0, weight: 0.18 },
    { category: 'volume', score: 7 * composite - 3 * trend, weight: 0.09 },
    { category: 'volatility', score: 0, weight: 0.09 },
  ],
  inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
});

/** Price composite readings -20 to 18 in steps of 2 (90th percentile 14.2, 10th -16.2), trend -10 to 9. */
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

const quiet = (): PerpScoreOutcome[] => [scored(T - BAR, 'ETHUSDT', 0, 0, 50), scored(T - BAR, 'SOLUSDT', 0, 0, 20)];

/** BTC composite 15 is above its 90th percentile: a long. The limit fills as maker at 100 (stop 98, target 102). */
async function openLong(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine, book: string) {
  setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 0, 15, 100.05), ...quiet()]);
  await tickAt(setup, engine, T + 75_000, [100.0, 100.2]);
  await tickAt(setup, engine, T + 76_000, [100.0, 100.2]);
  await tickAt(setup, engine, T + 77_000, [100.0, 100.2]);
  await tickAt(setup, engine, T + 78_000, [99.7, 99.8]);
  setup.setScoreOutcomes([]);
  return setup.store.positions.find((p) => p.book === book && p.symbol === 'BTCUSDT')!;
}

/** BTC composite -25 is below its 10th percentile: a short. The limit fills as maker at 100 (stop 102, target 98). */
async function openShort(setup: ReturnType<typeof makeTestSetup>, engine: TraderEngine, book: string) {
  setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 0, -25, 99.95), ...quiet()]);
  await tickAt(setup, engine, T + 75_000, [99.8, 100.0]);
  await tickAt(setup, engine, T + 76_000, [99.8, 100.0]);
  await tickAt(setup, engine, T + 77_000, [99.8, 100.0]);
  await tickAt(setup, engine, T + 78_000, [100.2, 100.3]);
  setup.setScoreOutcomes([]);
  return setup.store.positions.find((p) => p.book === book && p.symbol === 'BTCUSDT')!;
}

const exitOrdersOf = (setup: ReturnType<typeof makeTestSetup>, book: string) =>
  setup.store.orders.filter((o) => o.book === book && o.role === 'exit');

describe('engine version 9: the take-profit books', () => {
  it('1. a pc90p short filled at 100 with a stop distance of 2% has a target at 98 and a stop at 102, and a pc90d position of the same signal has no targetPrice key', async () => {
    const setup = setupBooks([PCD, PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    await openShort(setup, engine, 'pc90p');
    const p = setup.store.positions.find((x) => x.book === 'pc90p')!;
    const d = setup.store.positions.find((x) => x.book === 'pc90d')!;
    expect(p).toMatchObject({ side: 'short', entryPrice: 100, status: 'open' });
    expect(p.exitPlan).toEqual({ timeStopAt: T + 6 * BAR, stopPrice: 102, targetPrice: 98 });
    expect(d).toMatchObject({ side: 'short', entryPrice: 100, status: 'open' });
    expect(d.exitPlan).toEqual({ timeStopAt: T + 6 * BAR, stopPrice: 102 });
    expect('targetPrice' in d.exitPlan).toBe(false);
    // The entry fill's audit row carries the target of pc90p only.
    const fillRow = (book: string) => setup.store.audit.find((a) => a.kind === 'order_filled' && a.book === book && (a.detail as Loose).role === 'entry');
    expect((fillRow('pc90p')!.detail as Loose).targetPrice).toBe(98);
    expect('targetPrice' in (fillRow('pc90d')!.detail as Loose)).toBe(false);
  });

  it('2. a pc90p short: an ask of 98.1 does nothing, an ask of 98.0 closes at market as take profit with a profit, and pc90d on the same quotes stays open', async () => {
    const setup = setupBooks([PCD, PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openShort(setup, engine, 'pc90p');
    const d = setup.store.positions.find((x) => x.book === 'pc90d')!;

    const quiet1 = await tickAt(setup, engine, T + 79_000, [98.0, 98.1]);
    expect(quiet1.exits).toBe(0);
    expect(p.status).toBe('open');
    expect(exitOrdersOf(setup, 'pc90p')).toHaveLength(0);

    const hit = await tickAt(setup, engine, T + 80_000, [97.9, 98.0]);
    expect(hit.exits).toBe(1);
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('take profit');
    expect(p.realisedPnl).toBeGreaterThan(0);
    const exits = exitOrdersOf(setup, 'pc90p');
    expect(exits).toHaveLength(1);
    expect(exits[0]).toMatchObject({ type: 'market', reason: 'take profit', status: 'filled' });

    expect(d.status).toBe('open');
    expect(exitOrdersOf(setup, 'pc90d')).toHaveLength(0);
  });

  it('3. a pc90p long is the mirror on the bid: a bid of 101.9 does nothing, a bid of 102.0 closes at market as take profit', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openLong(setup, engine, 'pc90p');
    expect(p.exitPlan).toEqual({ timeStopAt: T + 6 * BAR, stopPrice: 98, targetPrice: 102 });

    await tickAt(setup, engine, T + 79_000, [101.9, 102.0]);
    expect(p.status).toBe('open');

    const hit = await tickAt(setup, engine, T + 80_000, [102.0, 102.1]);
    expect(hit.exits).toBe(1);
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('take profit');
    expect(p.realisedPnl).toBeGreaterThan(0);
    expect(exitOrdersOf(setup, 'pc90p')).toHaveLength(1);
  });

  it('4. a stop that is touched closes with the protective stop and is given no target exit: one exit order only', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openLong(setup, engine, 'pc90p');

    const report = await tickAt(setup, engine, T + 79_000, [97.9, 98.0]);
    expect(report.exits).toBe(1);
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('protective stop');
    const exits = exitOrdersOf(setup, 'pc90p');
    expect(exits).toHaveLength(1);
    expect(exits[0].reason).toBe('protective stop');
  });

  it('4b. a position whose stop and target are both touched by one quote (levels forced to cross) takes the stop and no target exit', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openLong(setup, engine, 'pc90p');
    p.exitPlan = { ...p.exitPlan, stopPrice: 101, targetPrice: 100 };

    const report = await tickAt(setup, engine, T + 79_000, [100.5, 100.6]);
    expect(report.exits).toBe(1);
    expect(p.exitReason).toBe('protective stop');
    const exits = exitOrdersOf(setup, 'pc90p');
    expect(exits).toHaveLength(1);
    expect(exits.some((o) => o.reason === 'take profit')).toBe(false);
    expect(setup.logs.some((l) => l.data.event === 'target_exit_not_closed' || l.data.event === 'target_exit_error')).toBe(false);
  });

  it('5. a target touched while a time-stop limit exit rests: the limit is cancelled with cause target and the one market close that follows is a take profit', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openLong(setup, engine, 'pc90p');
    expect(p.exitPlan.targetPrice).toBe(102);

    // The time stop: a limit sell rests at the ask 102.0 (the bid 101.9 is short of the target).
    await tickAt(setup, engine, T + 6 * BAR, [101.9, 102.0]);
    const limit = exitOrdersOf(setup, 'pc90p')[0];
    expect(limit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 102 });
    await tickAt(setup, engine, T + 6 * BAR + 1000, [101.9, 102.0]);
    expect(limit.status).toBe('resting');

    // The bid reaches the target, but is not through the limit: nothing fills, the target cancels the limit.
    await tickAt(setup, engine, T + 6 * BAR + 2000, [102.0, 102.1]);
    expect(p.status).toBe('open');
    expect(setup.logs.some((l) => l.data.event === 'pending_exit_cancel' && l.data.cause === 'target')).toBe(true);

    await tickAt(setup, engine, T + 6 * BAR + 3000, [102.0, 102.1]);
    expect(limit.status).toBe('cancelled');
    expect(limit.closeReason).toBe('cancelled: target');
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('take profit');
    const exits = exitOrdersOf(setup, 'pc90p');
    expect(exits).toHaveLength(2);
    expect(exits[1]).toMatchObject({ type: 'market', reason: 'take profit', replacesOrderId: limit.orderId });
  });

  it('6. killed: a touched target sends nothing and logs target_held_by_kill once a minute, and after the unkill the next touching quote closes it', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openShort(setup, engine, 'pc90p');

    setup.store.state.killed = true;
    await tickAt(setup, engine, T + 79_000, [97.9, 98.0]);
    await tickAt(setup, engine, T + 80_000, [97.8, 97.9]);
    expect(p.status).toBe('open');
    expect(exitOrdersOf(setup, 'pc90p')).toHaveLength(0);
    const held = setup.logs.filter((l) => l.data.event === 'target_held_by_kill');
    expect(held).toHaveLength(1);
    expect(held[0].data).toMatchObject({ book: 'pc90p', positionId: p.positionId, targetPrice: 98, touch: 98 });

    setup.store.state.killed = false;
    const report = await tickAt(setup, engine, T + 81_000, [97.8, 97.9]);
    expect(report.exits).toBe(1);
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('take profit');
  });

  it('7. a restart keeps the target: a stored position with a targetPrice is closed at the target by a new engine instance', async () => {
    const setup = setupBooks([PCP]);
    const engine1 = new TraderEngine(setup.config, setup.deps);
    await engine1.start(T);
    const p = await openShort(setup, engine1, 'pc90p');
    await tickAt(setup, engine1, T + 79_000, [98.4, 98.5]);
    expect(p.status).toBe('open');

    const engine2 = new TraderEngine(setup.config, setup.deps);
    await engine2.start(T + 80_000);
    const report = await tickAt(setup, engine2, T + 81_000, [97.9, 98.0]);
    expect(report.exits).toBe(1);
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('take profit');
  });

  it('8. the config of a target book is checked at construction', () => {
    const setup = setupBooks([]);
    const base = setup.config.books[0];
    const build = (rule: TailRuleConfig, deps = setup.deps) =>
      new TraderEngine({ ...setup.config, books: [{ ...base, book: rule.book, rule }] }, deps);
    const managed = PCP.managed!;

    // A target needs the protective stop.
    const noStop = { ...managed, stopUnits: undefined };
    expect(() => build({ ...PCP, managed: noStop })).toThrow(/book pc90p managed target needs a protective stop/);

    // A target and a trail cannot be combined.
    const withTrail = { ...managed, trail: { activateUnits: 2, distanceUnits: 2 } };
    expect(() => build({ ...PCP, managed: withTrail })).toThrow(/managed target and trail cannot be combined/);

    // Only 2 units exists.
    const threeUnits = { ...managed, target: { units: 3 as unknown as 2 } };
    expect(() => build({ ...PCP, managed: threeUnits })).toThrow(/managed target units must be 2/);

    // The real rules construct.
    expect(() => build(PC90P_RULE)).not.toThrow();
    expect(() => build(T80EP_RULE)).not.toThrow();
  });

  it('9. t80ep enters only the first signal of an episode, as t80e does, and its position has a targetPrice that t80e\'s lacks', async () => {
    const setup = makeTestSetup();
    const [control, manual] = setup.config.books;
    setup.config = {
      ...setup.config,
      symbols: ['BTCUSDT'],
      books: [control, { ...control, book: 't80e', rule: T80E_RULE }, { ...control, book: 't80ep', rule: T80EP_RULE }, manual],
    };
    // 600 trend readings; the newest is 0, inside the re-arm band, so the first signal is of a fresh episode.
    for (let i = 0; i < 600; i++) {
      setup.store.readings.push({
        symbol: 'BTCUSDT',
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
    setup.deps = {
      ...setup.deps,
      stopUnits: async (): Promise<StopUnitsResult> => ({ units: new Map([['BTCUSDT', unit(0.02)]]), missing: [] }),
    };
    const trendBar = (barT: number, trend: number): PerpScoreOutcome => ({
      status: 'scored',
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      score: 0,
      tier: 'neutral',
      confidence: 0.5,
      close: 100,
      components: [
        { category: 'trend', score: trend, weight: 0.4 },
        { category: 'momentum', score: 5, weight: 0.6 },
      ],
      inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
    });
    const at = async (t: number, bid: number, ask: number) => {
      setup.quotesMap.set('BTCUSDT', { bid, ask, t });
      await engine.tick(t);
      await engine.idle();
    };
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    // Bar 1: a short signal, both books enter and fill at 100.
    setup.setScoreOutcomes([trendBar(T, -8)]);
    await at(T + BAR + 75_000, 99.8, 100.0);
    await at(T + BAR + 76_000, 99.8, 100.0);
    await at(T + BAR + 77_000, 99.8, 100.0);
    await at(T + BAR + 78_000, 100.2, 100.3);
    setup.setScoreOutcomes([]);
    const e = setup.store.positions.find((p) => p.book === 't80e')!;
    const ep = setup.store.positions.find((p) => p.book === 't80ep')!;
    expect(e.status).toBe('open');
    expect(ep.status).toBe('open');
    expect(e.exitPlan.stopPrice).toBe(102);
    expect('targetPrice' in e.exitPlan).toBe(false);
    expect(ep.exitPlan).toMatchObject({ stopPrice: 102, targetPrice: 98 });

    // The stop takes both out.
    await at(T + BAR + 79_000, 101.9, 102.0);
    expect(e.exitReason).toBe('protective stop');
    expect(ep.exitReason).toBe('protective stop');

    // Bar 2 is still on: neither book enters again.
    setup.setScoreOutcomes([trendBar(T + BAR, -8)]);
    await at(T + 2 * BAR + 75_000, 99.8, 100.0);
    await at(T + 2 * BAR + 76_000, 99.8, 100.0);
    await at(T + 2 * BAR + 77_000, 99.8, 100.0);
    setup.setScoreOutcomes([]);
    expect(setup.store.orders.filter((o) => o.book === 't80ep' && o.role === 'entry')).toHaveLength(1);
    expect(setup.store.orders.filter((o) => o.book === 't80e' && o.role === 'entry')).toHaveLength(1);
    const rows = setup.store.audit.filter((a) => a.book === 't80ep' && a.kind === 'evaluate');
    expect((rows[1].detail as Loose).skips).toContainEqual(expect.objectContaining({ symbol: 'BTCUSDT', reason: 'not_fresh' }));
  });

  it('10. a book without a target never builds the set: a position of t80d carries no targetPrice and a touched price does nothing', async () => {
    const setup = setupBooks([{ ...T80D_RULE, ...SHORT }]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', -8, 0, 99.95), ...quiet()]);
    await tickAt(setup, engine, T + 75_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 76_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 77_000, [99.8, 100.0]);
    await tickAt(setup, engine, T + 78_000, [100.2, 100.3]);
    const p = setup.store.positions.find((x) => x.book === 't80d' && x.symbol === 'BTCUSDT')!;
    expect(p.exitPlan).toEqual({ timeStopAt: T + 6 * BAR, stopPrice: 102 });
    await tickAt(setup, engine, T + 79_000, [97.0, 97.1]);
    expect(p.status).toBe('open');
  });
  it('11. F3: a limit exit that expires inside the latency of a target cancel is followed by one market close, take profit', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openLong(setup, engine, 'pc90p');

    await tickAt(setup, engine, T + 6 * BAR, [101.9, 102.0]);
    const limit = exitOrdersOf(setup, 'pc90p')[0];
    expect(limit).toMatchObject({ type: 'limit', status: 'resting' });
    const rest = T + 6 * BAR + 900_000;

    // The target cancel is asked 50 ms before the order's own expiry, so the expiry lands first.
    await tickAt(setup, engine, T + 6 * BAR + 1000, [101.9, 102.0]);
    await tickAt(setup, engine, rest - 1000, [101.9, 102.0]);
    await tickAt(setup, engine, rest - 50, [102.0, 102.1]);
    expect(setup.logs.some((l) => l.data.event === 'pending_exit_cancel' && l.data.cause === 'target')).toBe(true);
    expect(p.status).toBe('open');
    await tickAt(setup, engine, rest + 10, [102.0, 102.1]);
    await tickAt(setup, engine, rest + 1000, [102.0, 102.1]);

    expect(limit.status).toBe('expired');
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('take profit');
    const exits = exitOrdersOf(setup, 'pc90p');
    expect(exits).toHaveLength(2);
    expect(exits[1]).toMatchObject({ type: 'market', reason: 'take profit', status: 'filled', replacesOrderId: limit.orderId });
  });

  it('12. F4: a target-cancelled information exit that meets a kill writes no exit_lost, logs target_blocked_by_kill and sends nothing, and after the unkill the position closes as take profit', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openLong(setup, engine, 'pc90p');

    // The composite falls back inside its 70th percentile at the next close: an information exit rests as a limit at the ask.
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 0, 1, 101.95), scored(T, 'ETHUSDT', 0, 0, 50), scored(T, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.9, 102.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.9, 102.2]);
    setup.setScoreOutcomes([]);
    const limit = exitOrdersOf(setup, 'pc90p')[0];
    expect(limit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 102.2 });
    expect(limit.reason).toMatch(/^reading fell back/);

    // The target is touched but not passed through: the target cancels the information exit.
    await tickAt(setup, engine, T + BAR + 77_000, [102.0, 102.3]);
    expect(setup.logs.some((l) => l.data.event === 'pending_exit_cancel' && l.data.cause === 'target')).toBe(true);

    // A kill is up when the cancel lands: nothing is sent and the exit is not recorded as lost.
    setup.store.state.killed = true;
    await tickAt(setup, engine, T + BAR + 78_000, [102.0, 102.3]);
    await tickAt(setup, engine, T + BAR + 79_000, [102.0, 102.3]);
    expect(p.status).toBe('open');
    expect(limit.status).toBe('cancelled');
    expect(exitOrdersOf(setup, 'pc90p')).toHaveLength(1);
    expect(setup.logs.some((l) => l.data.event === 'target_blocked_by_kill')).toBe(true);
    expect(setup.store.audit.some((a) => a.kind === 'exit_lost')).toBe(false);

    setup.store.state.killed = false;
    await tickAt(setup, engine, T + BAR + 80_000, [102.0, 102.3]);
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('take profit');
  });
  it('13. F5a: a market fallback entry (the limit rested unfilled) carries the target of its own fill', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes([scored(T - BAR, 'BTCUSDT', 0, 15, 100.05), ...quiet()]);
    // The limit buy rests at the bid 100.0 and the market never trades through it.
    await tickAt(setup, engine, T + 75_000, [100.0, 100.2]);
    await tickAt(setup, engine, T + 76_000, [100.5, 100.6]);
    await tickAt(setup, engine, T + 77_000, [100.5, 100.6]);
    await tickAt(setup, engine, T + 75_000 + 900_000 + 1000, [100.5, 100.6]);
    await tickAt(setup, engine, T + 75_000 + 900_000 + 2000, [100.5, 100.6]);
    setup.setScoreOutcomes([]);
    const entries = setup.store.orders.filter((o) => o.book === 'pc90p' && o.role === 'entry');
    expect(entries.map((o) => [o.type, o.status])).toEqual([['limit', 'expired'], ['market', 'filled']]);
    const p = setup.store.positions.find((x) => x.book === 'pc90p')!;
    expect(p.status).toBe('open');
    expect(p.entryPrice).toBeGreaterThan(100.5);
    expect(p.exitPlan.stopPrice as number).toBeLessThan(p.entryPrice);
    expect(p.exitPlan.targetPrice).toBe(targetPriceOf('long', p.entryPrice, 0.02, 0.1));
    expect(p.exitPlan.targetPrice as number).toBeGreaterThan(p.entryPrice);
  });

  it('14. F5b: a re-entry at market after a signal cancel carries the target of its own fill', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const first = await openLong(setup, engine, 'pc90p');
    // The composite crosses to -25: the long's information exit rests, the short signal plans a re-entry.
    setup.setScoreOutcomes([scored(T, 'BTCUSDT', 0, -25, 101), scored(T, 'ETHUSDT', 0, 0, 50), scored(T, 'SOLUSDT', 0, 0, 20)]);
    await tickAt(setup, engine, T + BAR + 75_000, [101.0, 101.2]);
    await tickAt(setup, engine, T + BAR + 76_000, [101.0, 101.2]);
    setup.setScoreOutcomes([]);
    expect(setup.store.audit.some((a) => a.kind === 'reentry_planned' && a.book === 'pc90p')).toBe(true);
    await tickAt(setup, engine, T + BAR + 77_000, [101.0, 101.2]);
    expect(first.status).toBe('closed');
    const second = setup.store.positions.find((x) => x.book === 'pc90p' && x.status === 'open')!;
    expect(second.side).toBe('short');
    const entries = setup.store.orders.filter((o) => o.book === 'pc90p' && o.role === 'entry');
    expect(entries[entries.length - 1]).toMatchObject({ type: 'market', status: 'filled' });
    expect(second.exitPlan.targetPrice).toBe(targetPriceOf('short', second.entryPrice, 0.02, 0.1));
    expect(second.exitPlan.targetPrice as number).toBeLessThan(second.entryPrice);
    expect(second.exitPlan.stopPrice as number).toBeGreaterThan(second.entryPrice);
  });

  it('15. F5c: a limit exit that fills inside the latency of a target cancel closes the position once, with its own reason and no market close', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openLong(setup, engine, 'pc90p');
    await tickAt(setup, engine, T + 6 * BAR, [101.9, 102.0]);
    const limit = exitOrdersOf(setup, 'pc90p')[0];
    expect(limit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 102 });
    await tickAt(setup, engine, T + 6 * BAR + 1000, [101.9, 102.0]);
    await tickAt(setup, engine, T + 6 * BAR + 2000, [102.0, 102.1]);
    expect(setup.logs.some((l) => l.data.event === 'pending_exit_cancel' && l.data.cause === 'target')).toBe(true);
    // The bid trades through the limit before the cancel lands.
    await tickAt(setup, engine, T + 6 * BAR + 2050, [102.5, 102.6]);
    await tickAt(setup, engine, T + 6 * BAR + 3000, [102.5, 102.6]);
    await tickAt(setup, engine, T + 6 * BAR + 4000, [102.5, 102.6]);
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('time stop reached');
    const exits = exitOrdersOf(setup, 'pc90p');
    expect(exits).toHaveLength(1);
    expect(exits[0]).toMatchObject({ type: 'limit', status: 'filled' });
    expect(setup.store.audit.filter((a) => a.kind === 'position_closed' && a.book === 'pc90p')).toHaveLength(1);
  });

  it('16. F6: two books that share a rule id are refused at construction', () => {
    const setup = setupBooks([]);
    const base = setup.config.books[0];
    const twice = () =>
      new TraderEngine(
        { ...setup.config, books: [{ ...base, book: 'pc90p', rule: PC90P_RULE }, { ...base, book: 'pc90d', rule: { ...PC90D_RULE, ruleId: PC90P_RULE.ruleId } }] },
        setup.deps
      );
    expect(twice).toThrow(RangeError);
    expect(twice).toThrow(`rule id ${PC90P_RULE.ruleId} is used by more than one book`);
  });

  it('17. F2 (known limit, pinned): a time-stop limit exit rejected would_cross while the bid is at the target closes by its market fallback with the time stop reason, not take profit, in one exit', async () => {
    const setup = setupBooks([PCP]);
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const p = await openLong(setup, engine, 'pc90p');
    await tickAt(setup, engine, T + 6 * BAR, [101.9, 102.0]);
    const limit = exitOrdersOf(setup, 'pc90p')[0];
    expect(limit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 102 });
    await tickAt(setup, engine, T + 6 * BAR + 50, [102.3, 102.4]);
    await tickAt(setup, engine, T + 6 * BAR + 1000, [102.3, 102.4]);
    expect(limit).toMatchObject({ status: 'rejected', closeReason: 'would_cross' });
    expect(p.status).toBe('closed');
    expect(p.exitReason).toBe('time stop reached');
    const exits = exitOrdersOf(setup, 'pc90p');
    expect(exits).toHaveLength(2);
    expect(exits[1]).toMatchObject({ type: 'market', status: 'filled', replacesOrderId: limit.orderId });
    expect(exits[1].reason).toBe('time stop reached');
    expect(exits.some((o) => o.reason === 'take profit')).toBe(false);
  });
});
