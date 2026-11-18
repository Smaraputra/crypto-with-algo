// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { TraderEngine } from './engine';
import { PaperBroker } from './paper-broker';
import type { PerpScoreOutcome } from './perp-score';
import { P1A_RULE, type TailRuleConfig } from './rules-tail';
import type { TraderPositionRecord } from './types';

const BAR = 14_400_000;
const T = Date.UTC(2026, 10, 16, 0); // close of the signal bar
const barT = T - BAR;
const MANAGED: TailRuleConfig = { ...P1A_RULE, lookbackBars: 20, minReadings: 10, managed: { restMs: 900_000 } };

const scored = (symbol: string, trend: number, close: number): PerpScoreOutcome => ({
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

/** The control book, the managed book 'p1a', the manual book. Readings -10..9 before the signal bar: the 90th percentile is 7.1. */
function setupManaged() {
  const setup = makeTestSetup();
  const [control, manual] = setup.config.books;
  setup.config = { ...setup.config, books: [control, { ...control, book: 'p1a', rule: MANAGED }, manual] };
  for (const symbol of ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']) {
    for (let i = 0; i < 20; i++) {
      setup.store.readings.push({
        symbol,
        interval: '4h',
        kind: 'trend',
        scorerVersion: SCORER_CONFIG_VERSION,
        barT: barT - (i + 1) * BAR,
        value: i - 10,
        source: 'seed',
        candles: 500,
        createdAt: T - 1,
      });
    }
  }
  return setup;
}

/** BTC long signal (trend 8 above 7.1) with close 100.05; ETH and SOL inside. */
const OUT = [scored('BTCUSDT', 8, 100.05), scored('ETHUSDT', 0, 50), scored('SOLUSDT', 0, 20)];

/** One tick with BTC at bid/ask and fixed ETH and SOL quotes, then idle. */
async function tickAt(setup: ReturnType<typeof setupManaged>, engine: TraderEngine, t: number, bid: number, ask: number) {
  setup.quotesMap.set('BTCUSDT', { bid, ask, t });
  setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t });
  setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.1, t });
  const report = await engine.tick(t);
  await engine.idle();
  return report;
}

describe('TraderEngine managed book tests', () => {
  it('1. Maker entry: after the opening, one p1a order: type: \'limit\', role: \'entry\', status: \'resting\', limitPrice 100, expiresAt T + 976_000, one order_placed audit row with referencePrice 100.05 and clamped: false, no position, setup.broker.resting() holds it. Arrival at T + 77_000, then a tick at T + 78_000 with bid 99.7 ask 99.8: that tick\'s report has entries 1, the order is filled with positionId set, one position long qty 1 entry 100, one fill liquidity: \'maker\' fee 0.02, setup.broker.resting() empty, and no log line with data.event pending_mismatch or untracked_order_cancel in the whole run.', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);

    const p1aOrders = setup.store.orders.filter((o) => o.book === 'p1a');
    expect(p1aOrders).toHaveLength(1);
    const limitOrder = p1aOrders[0];
    expect(limitOrder.type).toBe('limit');
    expect(limitOrder.role).toBe('entry');
    expect(limitOrder.status).toBe('resting');
    expect(limitOrder.limitPrice).toBe(100);
    expect(limitOrder.expiresAt).toBe(T + 976_000);

    const placedAudits = setup.store.audit.filter((a) => a.kind === 'order_placed' && a.book === 'p1a');
    expect(placedAudits).toHaveLength(1);
    expect(placedAudits[0].detail.referencePrice).toBe(100.05);
    expect(placedAudits[0].detail.clamped).toBe(false);

    expect(setup.store.positions.filter((p) => p.book === 'p1a')).toHaveLength(0);

    const restingOnBroker = setup.broker.resting();
    expect(restingOnBroker).toHaveLength(1);
    expect(restingOnBroker[0].orderId).toBe(limitOrder.orderId);

    // Arrival
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);

    // Fill
    const fillReport = await tickAt(setup, engine, T + 78_000, 99.7, 99.8);
    expect(fillReport.entries).toBe(1);

    expect(limitOrder.status).toBe('filled');
    expect(limitOrder.positionId).toBeTruthy();

    const p1aPositions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(p1aPositions).toHaveLength(1);
    const pos = p1aPositions[0];
    expect(pos.side).toBe('long');
    expect(pos.qty).toBe(1);
    expect(pos.entryPrice).toBe(100);
    expect(pos.positionId).toBe(limitOrder.positionId);

    const p1aFills = setup.store.fills.filter((f) => f.book === 'p1a');
    expect(p1aFills).toHaveLength(1);
    expect(p1aFills[0].liquidity).toBe('maker');
    expect(p1aFills[0].fee).toBe(0.02);

    expect(setup.broker.resting()).toHaveLength(0);

    const badLogs = setup.logs.filter(
      (l) => l.data?.event === 'pending_mismatch' || l.data?.event === 'untracked_order_cancel'
    );
    expect(badLogs).toHaveLength(0);
  });

  it('2. Expiry and market fallback: opening and arrival, then one tick at T + 976_000 with bid 100.3 ask 100.4. The limit is expired (closeReason: \'expired\'), an order_expired row, a market entry order filled with replacesOrderId the limit\'s id and a reason ending ; market after the limit rested 15 min unfilled, a position qty 0.995 entry 100.42008 (toBeCloseTo(100.42008, 10)), a fill liquidity: \'taker\', and that tick\'s report entries 1.', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);

    const limitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.type === 'limit')!;
    expect(limitOrder).toBeDefined();

    const report = await tickAt(setup, engine, T + 976_000, 100.3, 100.4);

    expect(limitOrder.status).toBe('expired');
    expect(limitOrder.closeReason).toBe('expired');

    const expiredAudits = setup.store.audit.filter((a) => a.kind === 'order_expired' && a.book === 'p1a');
    expect(expiredAudits).toHaveLength(1);
    expect(expiredAudits[0].detail.orderId).toBe(limitOrder.orderId);

    const marketOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.type === 'market')!;
    expect(marketOrder).toBeDefined();
    expect(marketOrder.status).toBe('filled');
    expect(marketOrder.replacesOrderId).toBe(limitOrder.orderId);
    expect(marketOrder.reason).toMatch(/; market after the limit rested 15 min unfilled$/);

    const p1aPositions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(p1aPositions).toHaveLength(1);
    const pos = p1aPositions[0];
    expect(pos.qty).toBe(0.995);
    expect(pos.entryPrice).toBeCloseTo(100.42008, 10);

    const p1aFills = setup.store.fills.filter((f) => f.book === 'p1a');
    expect(p1aFills).toHaveLength(1);
    expect(p1aFills[0].liquidity).toBe('taker');

    expect(report.entries).toBe(1);
  });

  it('3. Fallback deadline: opening only (no arrival tick), then the next tick at T + 1_500_000 (the signal bar close plus maxEntryDelayMs 600000 plus restMs 900000). The limit is expired, an entry_lost row with cause: \'fallback deadline passed\', no market order, no position.', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);

    const limitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.type === 'limit')!;
    expect(limitOrder).toBeDefined();

    await tickAt(setup, engine, T + 1_500_000, 100.0, 100.2);

    expect(limitOrder.status).toBe('expired');

    const lostAudits = setup.store.audit.filter((a) => a.kind === 'entry_lost' && a.book === 'p1a');
    expect(lostAudits).toHaveLength(1);
    expect(lostAudits[0].detail.cause).toBe('fallback deadline passed');

    const marketOrders = setup.store.orders.filter((o) => o.book === 'p1a' && o.type === 'market');
    expect(marketOrders).toHaveLength(0);

    const positions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(positions).toHaveLength(0);
  });

  it('4. Rejected on arrival: opening, then the next tick at T + 79_101 (more than 3000 ms after the order\'s arrival time T + 76_100) with the same quote. The limit is rejected with closeReason: \'arrival_gap\', an order_rejected row, and a market entry in the same tick whose reason ends ; market after the limit was rejected: arrival_gap.', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);

    const limitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.type === 'limit')!;
    expect(limitOrder).toBeDefined();

    await tickAt(setup, engine, T + 79_101, 100.0, 100.2);

    expect(limitOrder.status).toBe('rejected');
    expect(limitOrder.closeReason).toBe('arrival_gap');

    const rejectedAudits = setup.store.audit.filter((a) => a.kind === 'order_rejected' && a.book === 'p1a');
    expect(rejectedAudits).toHaveLength(1);

    const marketOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.type === 'market')!;
    expect(marketOrder).toBeDefined();
    expect(marketOrder.status).toBe('filled');
    expect(marketOrder.reason).toMatch(/; market after the limit was rejected: arrival_gap$/);
  });

  it('5. Pause: opening and arrival. Set setup.store.state.paused = true. A tick at T + 78_000: an info log pending_entry_cancel with cause: \'pause\', the order still resting. A tick at T + 79_000: the order cancelled with closeReason: \'cancelled: pause\', one entry_lost row with cause: \'pause\', no position, no market order.', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);

    setup.store.state.paused = true;

    await tickAt(setup, engine, T + 78_000, 100.0, 100.2);

    const infoCancelLog = setup.logs.find(
      (l) => l.event === 'info' && l.data?.event === 'pending_entry_cancel' && l.data?.cause === 'pause'
    );
    expect(infoCancelLog).toBeDefined();

    const limitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.type === 'limit')!;
    expect(limitOrder.status).toBe('resting');

    await tickAt(setup, engine, T + 79_000, 100.0, 100.2);

    expect(limitOrder.status).toBe('cancelled');
    expect(limitOrder.closeReason).toBe('cancelled: pause');

    const lostAudits = setup.store.audit.filter((a) => a.kind === 'entry_lost' && a.book === 'p1a');
    expect(lostAudits).toHaveLength(1);
    expect(lostAudits[0].detail.cause).toBe('pause');

    const positions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(positions).toHaveLength(0);

    const marketOrders = setup.store.orders.filter((o) => o.book === 'p1a' && o.type === 'market');
    expect(marketOrders).toHaveLength(0);
  });

  it('6. A fill inside the cancel latency counts: opening and arrival. Set paused, tick at T + 78_000 with bid 100.0 ask 100.2 (the cancel is asked and lands at T + 78_100). Tick at T + 78_050 with bid 99.7 ask 99.8: the order fills before the cancel lands. The position exists, the order is filled, no entry_lost row. A tick at T + 78_200 writes nothing more for the order (no cancelled row, the broker holds nothing).', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);

    setup.store.state.paused = true;
    await tickAt(setup, engine, T + 78_000, 100.0, 100.2);

    await tickAt(setup, engine, T + 78_050, 99.7, 99.8);

    const p1aPositions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(p1aPositions).toHaveLength(1);

    const limitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.type === 'limit')!;
    expect(limitOrder.status).toBe('filled');

    const lostAudits = setup.store.audit.filter((a) => a.kind === 'entry_lost' && a.book === 'p1a');
    expect(lostAudits).toHaveLength(0);

    await tickAt(setup, engine, T + 78_200, 99.7, 99.8);

    expect(limitOrder.status).toBe('filled');
    const cancelledOrders = setup.store.orders.filter((o) => o.book === 'p1a' && o.status === 'cancelled');
    expect(cancelledOrders).toHaveLength(0);
    expect(setup.broker.resting()).toHaveLength(0);
  });

  it('7. Kill: opening and arrival, a maker fill at T + 78_000 (bid 99.7 ask 99.8), then setup.setScoreOutcomes([]) and ticks at T + 4 * BAR (the time stop: a limit SELL rests at the ask 101.2 with bid 101.0 ask 101.2) and T + 4 * BAR + 1000 (arrival). Set killed = true, tick at T + 4 * BAR + 2000: log pending_exit_cancel with cause: \'kill\'. Tick at T + 4 * BAR + 3000: the exit order cancelled with closeReason: \'cancelled: kill\', one exit_cancelled row with cause: \'kill\' and trigger: \'time\', no exit_lost row, the position still open. Set killed = false, tick at T + 4 * BAR + 4000: a NEW limit exit order rests for the position (the time stop fires again).', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 78_000, 99.7, 99.8);

    setup.setScoreOutcomes([]);

    await tickAt(setup, engine, T + 4 * BAR, 101.0, 101.2);

    const firstExitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.role === 'exit')!;
    expect(firstExitOrder).toBeDefined();
    expect(firstExitOrder.type).toBe('limit');
    expect(firstExitOrder.side).toBe('sell');
    expect(firstExitOrder.limitPrice).toBe(101.2);
    expect(firstExitOrder.status).toBe('resting');

    await tickAt(setup, engine, T + 4 * BAR + 1000, 101.0, 101.2);

    setup.store.state.killed = true;
    await tickAt(setup, engine, T + 4 * BAR + 2000, 101.0, 101.2);

    const pendingExitCancelLog = setup.logs.find(
      (l) => l.data?.event === 'pending_exit_cancel' && l.data?.cause === 'kill'
    );
    expect(pendingExitCancelLog).toBeDefined();

    await tickAt(setup, engine, T + 4 * BAR + 3000, 101.0, 101.2);

    expect(firstExitOrder.status).toBe('cancelled');
    expect(firstExitOrder.closeReason).toBe('cancelled: kill');

    const exitCancelledAudits = setup.store.audit.filter(
      (a) => a.kind === 'exit_cancelled' && a.book === 'p1a'
    );
    expect(exitCancelledAudits).toHaveLength(1);
    expect(exitCancelledAudits[0].detail.cause).toBe('kill');
    expect(exitCancelledAudits[0].detail.trigger).toBe('time');

    const exitLostAudits = setup.store.audit.filter(
      (a) => a.kind === 'exit_lost' && a.book === 'p1a'
    );
    expect(exitLostAudits).toHaveLength(0);

    const p1aPositions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(p1aPositions).toHaveLength(1);
    expect(p1aPositions[0].status).toBe('open');

    setup.store.state.killed = false;
    await tickAt(setup, engine, T + 4 * BAR + 4000, 101.0, 101.2);

    const exitOrders = setup.store.orders.filter((o) => o.book === 'p1a' && o.role === 'exit');
    expect(exitOrders).toHaveLength(2);
    const newExitOrder = exitOrders[1];
    expect(newExitOrder.orderId).not.toBe(firstExitOrder.orderId);
    expect(newExitOrder.status).toBe('resting');
    expect(newExitOrder.type).toBe('limit');
  });

  it('8. Limit exit at the time stop: maker fill as in test 7, then ticks at T + 4 * BAR (bid 101.0 ask 101.2: one exit order type: \'limit\', role: \'exit\', limitPrice 101.2, reason: \'time stop reached\'), T + 4 * BAR + 1000 (same quote: still exactly one exit order, no second decision), T + 4 * BAR + 2000 (bid 101.4 ask 101.5): the position closed with exitPrice 101.2, exitReason: \'time stop reached\', realisedPnl toBeCloseTo(1.15976, 10), the exit fill liquidity: \'maker\' fee 0.02024, the report exits 1.', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 78_000, 99.7, 99.8);

    setup.setScoreOutcomes([]);

    await tickAt(setup, engine, T + 4 * BAR, 101.0, 101.2);

    const exitOrdersAtStop = setup.store.orders.filter((o) => o.book === 'p1a' && o.role === 'exit');
    expect(exitOrdersAtStop).toHaveLength(1);
    const exitOrder = exitOrdersAtStop[0];
    expect(exitOrder.type).toBe('limit');
    expect(exitOrder.role).toBe('exit');
    expect(exitOrder.limitPrice).toBe(101.2);
    expect(exitOrder.reason).toBe('time stop reached');

    await tickAt(setup, engine, T + 4 * BAR + 1000, 101.0, 101.2);

    const exitOrdersAtArrival = setup.store.orders.filter((o) => o.book === 'p1a' && o.role === 'exit');
    expect(exitOrdersAtArrival).toHaveLength(1);

    const fillReport = await tickAt(setup, engine, T + 4 * BAR + 2000, 101.4, 101.5);

    const p1aPositions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(p1aPositions).toHaveLength(1);
    const pos = p1aPositions[0];
    expect(pos.status).toBe('closed');
    expect(pos.exitPrice).toBe(101.2);
    expect(pos.exitReason).toBe('time stop reached');
    expect(pos.realisedPnl).toBeCloseTo(1.15976, 10);

    const p1aFills = setup.store.fills.filter((f) => f.book === 'p1a');
    expect(p1aFills).toHaveLength(2);
    const exitFill = p1aFills[1];
    expect(exitFill.liquidity).toBe('maker');
    expect(exitFill.fee).toBe(0.02024);

    expect(fillReport.exits).toBe(1);
  });

  it('9. Exit fallback: maker fill as in test 7, the limit exit at T + 4 * BAR and arrival at T + 4 * BAR + 1000 (bid 101.0 ask 101.2), then one tick at T + 4 * BAR + 900_000 with bid 100.9 ask 101.0: the exit limit expired, one market exit order with replacesOrderId the limit\'s id, the position closed with exitReason: \'time stop reached\' and a taker fill, and exactly two exit orders for the position in total (no new limit placed on that tick).', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 78_000, 99.7, 99.8);

    setup.setScoreOutcomes([]);

    await tickAt(setup, engine, T + 4 * BAR, 101.0, 101.2);
    await tickAt(setup, engine, T + 4 * BAR + 1000, 101.0, 101.2);

    const limitExitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.role === 'exit' && o.type === 'limit')!;
    expect(limitExitOrder).toBeDefined();

    await tickAt(setup, engine, T + 4 * BAR + 900_000, 100.9, 101.0);

    expect(limitExitOrder.status).toBe('expired');

    const marketExitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.role === 'exit' && o.type === 'market')!;
    expect(marketExitOrder).toBeDefined();
    expect(marketExitOrder.replacesOrderId).toBe(limitExitOrder.orderId);

    const p1aPositions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(p1aPositions).toHaveLength(1);
    const pos = p1aPositions[0];
    expect(pos.status).toBe('closed');
    expect(pos.exitReason).toBe('time stop reached');

    const p1aFills = setup.store.fills.filter((f) => f.book === 'p1a');
    const exitFill = p1aFills.find((f) => f.side === 'sell')!;
    expect(exitFill).toBeDefined();
    expect(exitFill.liquidity).toBe('taker');

    const allExitOrders = setup.store.orders.filter((o) => o.book === 'p1a' && o.role === 'exit');
    expect(allExitOrders).toHaveLength(2);
  });

  it('10. Time stop more than restMs ago goes straight to market: before engine.start(T), push into setup.store.positions this open position, then tick at T + 900_000 with bid 101.0 ask 101.2 (no score outcomes): one market exit order, no limit order, the position closed with exitReason: \'time stop reached\'.', async () => {
    const setup = setupManaged();
    setup.store.positions.push({
      positionId: 'old-pos',
      book: 'p1a',
      engineVersion: 3,
      ruleId: MANAGED.ruleId,
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 4 * BAR,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.02,
      funding: 0,
      realisedPnl: null,
    });

    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    await tickAt(setup, engine, T + 900_000, 101.0, 101.2);

    const p1aOrders = setup.store.orders.filter((o) => o.book === 'p1a');
    expect(p1aOrders).toHaveLength(1);
    const order = p1aOrders[0];
    expect(order.type).toBe('market');
    expect(order.role).toBe('exit');

    const limitOrders = setup.store.orders.filter((o) => o.book === 'p1a' && o.type === 'limit');
    expect(limitOrders).toHaveLength(0);

    const pos = setup.store.positions.find((p) => p.positionId === 'old-pos')!;
    expect(pos.status).toBe('closed');
    expect(pos.exitReason).toBe('time stop reached');
  });

  it('11. Flatten while an exit rests: maker fill and the limit exit at T + 4 * BAR as in test 8. Set setup.store.state.flattenRequestedAt = T + 4 * BAR + 500. Tick at T + 4 * BAR + 1000: log pending_exit_cancel with cause: \'flatten\', the position still open, no flatten_done row. Tick at T + 4 * BAR + 2000: the exit order cancelled with closeReason: \'cancelled: flatten\', a market exit with reason: \'operator flatten\', the position closed with exitReason: \'operator flatten\', the report flattened 1, a flatten_done row, and exactly two exit orders for the position.', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);

    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 78_000, 99.7, 99.8);

    setup.setScoreOutcomes([]);

    await tickAt(setup, engine, T + 4 * BAR, 101.0, 101.2);

    const limitExitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.role === 'exit' && o.type === 'limit')!;
    expect(limitExitOrder).toBeDefined();

    setup.store.state.flattenRequestedAt = T + 4 * BAR + 500;

    await tickAt(setup, engine, T + 4 * BAR + 1000, 101.0, 101.2);

    const cancelLog = setup.logs.find(
      (l) => l.data?.event === 'pending_exit_cancel' && l.data?.cause === 'flatten'
    );
    expect(cancelLog).toBeDefined();

    const pos = setup.store.positions.find((p) => p.book === 'p1a')!;
    expect(pos.status).toBe('open');

    const flattenDoneBefore = setup.store.audit.filter((a) => a.kind === 'flatten_done');
    expect(flattenDoneBefore).toHaveLength(0);

    const report = await tickAt(setup, engine, T + 4 * BAR + 2000, 101.0, 101.2);

    expect(limitExitOrder.status).toBe('cancelled');
    expect(limitExitOrder.closeReason).toBe('cancelled: flatten');

    const marketExitOrder = setup.store.orders.find((o) => o.book === 'p1a' && o.role === 'exit' && o.type === 'market')!;
    expect(marketExitOrder).toBeDefined();
    expect(marketExitOrder.reason).toBe('operator flatten');

    expect(pos.status).toBe('closed');
    expect(pos.exitReason).toBe('operator flatten');

    expect(report.flattened).toBe(1);

    const flattenDoneAfter = setup.store.audit.filter((a) => a.kind === 'flatten_done');
    expect(flattenDoneAfter).toHaveLength(1);

    const exitOrders = setup.store.orders.filter((o) => o.book === 'p1a' && o.role === 'exit');
    expect(exitOrders).toHaveLength(2);
  });

  it('12. Restart and untracked orders: (a) opening only, then a NEW engine (same store, makeTestSetup\'s deps with a NEW PaperBroker of the same config, instanceId \'engine-test-0002\') started at T + 200_000 after engine.release(): the limit row is cancelled with closeReason: \'engine restart\' and one entry_lost row with cause: \'engine restart\'. (b) In a fresh setup, place a limit order directly on setup.broker (an order the engine does not track: orderId \'foreign-1\', BUY BTCUSDT limit 99.0 qty 1 tick 0.1, after feeding it a quote), then tick: one untracked_order_cancel log, one pending_mismatch log, and on the next tick 101 ms or more later the broker holds nothing and an unexpected_broker_quote_events log names foreign-1.', async () => {
    // (a)
    const setupA = setupManaged();
    const engineA = new TraderEngine(setupA.config, setupA.deps);
    await engineA.start(T);
    setupA.setScoreOutcomes(OUT);

    await tickAt(setupA, engineA, T + 75_000, 100.0, 100.2);
    await tickAt(setupA, engineA, T + 76_000, 100.0, 100.2);

    const limitOrderA = setupA.store.orders.find((o) => o.book === 'p1a' && o.type === 'limit')!;
    expect(limitOrderA.status).toBe('resting');

    await engineA.release();

    const newBrokerA = new PaperBroker({
      makerFee: 0.0002,
      takerFee: 0.0005,
      marketSlippageBps: 2,
      quoteStaleMs: 5000,
      ackLatencyMs: 100,
      maxFutureSkewMs: 100,
      maxArrivalGapMs: 3000,
    });
    const depsA2 = { ...setupA.deps, broker: newBrokerA, instanceId: 'engine-test-0002' };
    const engineA2 = new TraderEngine(setupA.config, depsA2);
    await engineA2.start(T + 200_000);

    expect(limitOrderA.status).toBe('cancelled');
    expect(limitOrderA.closeReason).toBe('engine restart');

    const lostAuditsA = setupA.store.audit.filter((a) => a.kind === 'entry_lost' && a.book === 'p1a');
    expect(lostAuditsA).toHaveLength(1);
    expect(lostAuditsA[0].detail.cause).toBe('engine restart');

    // (b)
    const setupB = setupManaged();
    const engineB = new TraderEngine(setupB.config, setupB.deps);
    await engineB.start(T);

    setupB.broker.onQuote({ symbol: 'BTCUSDT', bid: 100.0, ask: 100.2, t: T + 1000 }, T + 1000);
    setupB.broker.place(
      {
        orderId: 'foreign-1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'limit',
        limitPrice: 99.0,
        qty: 1,
        tickSize: 0.1,
        expiresAt: null,
      },
      T + 1000
    );
    expect(setupB.broker.resting()).toHaveLength(1);

    await tickAt(setupB, engineB, T + 2000, 100.0, 100.2);

    const untrackedCancelLogs = setupB.logs.filter((l) => l.data?.event === 'untracked_order_cancel');
    expect(untrackedCancelLogs).toHaveLength(1);
    expect(untrackedCancelLogs[0].data.orderId).toBe('foreign-1');

    const pendingMismatchLogs = setupB.logs.filter((l) => l.data?.event === 'pending_mismatch');
    expect(pendingMismatchLogs).toHaveLength(1);

    await tickAt(setupB, engineB, T + 2200, 100.0, 100.2);

    expect(setupB.broker.resting()).toHaveLength(0);

    const unexpectedLogs = setupB.logs.filter((l) => l.data?.event === 'unexpected_broker_quote_events');
    expect(unexpectedLogs).toHaveLength(1);
    expect(JSON.stringify(unexpectedLogs[0].data)).toContain('foreign-1');
  });

  it('13. Validation: a managed rule with restMs 0, Number.NaN and 3_600_001 makes new TraderEngine(...) throw a RangeError; 3_600_000 does not.', () => {
    const setup = setupManaged();
    const [control, p1a, manual] = setup.config.books;

    const makeConfig = (restMs: number) => ({
      ...setup.config,
      books: [control, { ...p1a, rule: { ...MANAGED, managed: { restMs } } }, manual],
    });

    expect(() => new TraderEngine(makeConfig(0), setup.deps)).toThrow(RangeError);
    expect(() => new TraderEngine(makeConfig(Number.NaN), setup.deps)).toThrow(RangeError);
    expect(() => new TraderEngine(makeConfig(3_600_001), setup.deps)).toThrow(RangeError);
    expect(() => new TraderEngine(makeConfig(3_600_000), setup.deps)).not.toThrow();
  });

  it('14. Flatten while an entry rests: the entry is cancelled with cause flatten, the request stays open until the cancel lands, and nothing fills after flatten_done', async () => {
    const setup = setupManaged();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(OUT);
    await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
    await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
    const entry = setup.store.orders.find((o) => o.book === 'p1a' && o.role === 'entry')!;
    expect(entry.status).toBe('resting');

    setup.store.state.flattenRequestedAt = T + 76_500;
    await tickAt(setup, engine, T + 77_000, 100.0, 100.2);
    expect(setup.logs.some((l) => l.data.event === 'pending_entry_cancel' && l.data.cause === 'flatten')).toBe(true);
    expect(setup.store.audit.filter((a) => a.kind === 'flatten_done')).toHaveLength(0);
    expect(entry.status).toBe('resting');

    // The cancel landed at T + 77_100: a through quote now finds the order gone.
    await tickAt(setup, engine, T + 78_000, 99.7, 99.8);
    expect(entry.status).toBe('cancelled');
    expect(entry.closeReason).toBe('cancelled: flatten');
    expect(setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => a.detail.cause)).toEqual(['flatten']);
    expect(setup.store.audit.filter((a) => a.kind === 'flatten_done')).toHaveLength(1);
    expect(setup.store.positions.filter((p) => p.book === 'p1a')).toEqual([]);
    expect(setup.broker.resting()).toEqual([]);

    await tickAt(setup, engine, T + 79_000, 99.5, 99.6);
    expect(setup.store.positions.filter((p) => p.book === 'p1a')).toEqual([]);
  });

  describe('guards and retries the numbered tests leave open', () => {
    /** One tick with each coin's quote given, or kept as it was ('stale': no new quote this tick). */
    async function tickWith(
      setup: ReturnType<typeof setupManaged>,
      engine: TraderEngine,
      t: number,
      quotes: Record<string, [number, number] | 'stale'>
    ) {
      for (const [symbol, q] of Object.entries(quotes)) {
        if (q !== 'stale') setup.quotesMap.set(symbol, { bid: q[0], ask: q[1], t });
      }
      const report = await engine.tick(t);
      await engine.idle();
      return report;
    }

    /** A p1a position already open in the store before the engine starts. */
    const seeded = (symbol: string, side: 'long' | 'short', qty: number, entryPrice: number, over: Partial<TraderPositionRecord> = {}): TraderPositionRecord => ({
      positionId: `seed-${symbol}`,
      book: 'p1a',
      engineVersion: 2,
      ruleId: MANAGED.ruleId,
      symbol,
      side,
      qty,
      entryPrice,
      entryT: T - BAR,
      leverage: 1,
      liquidationPrice: side === 'short' ? (entryPrice * 2) / 1.01 : null,
      exitPlan: { timeStopAt: T + 100 * BAR, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
      ...over,
    });

    /** The p1a book with other caps. */
    const withCaps = (setup: ReturnType<typeof setupManaged>, caps: Partial<(typeof setup.config.books)[number]['caps']>) => {
      setup.config = {
        ...setup.config,
        books: setup.config.books.map((b) => (b.book === 'p1a' ? { ...b, caps: { ...b.caps, ...caps } } : b)),
      };
    };

    const ETH_SIGNAL = [scored('BTCUSDT', 0, 100), scored('ETHUSDT', 8, 50.05), scored('SOLUSDT', 0, 20)];

    it('15. A resting entry counts against the gross exposure cap: with a cap of 0.15 of equity the BTC limit (100) rests and the ETH entry (100 more) is blocked', async () => {
      const setup = setupManaged();
      withCaps(setup, { maxGrossExposure: 0.15 });
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      setup.setScoreOutcomes([scored('BTCUSDT', 8, 100.05), scored('ETHUSDT', 8, 50.05), scored('SOLUSDT', 0, 20)]);
      await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
      await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
      expect(setup.store.orders.filter((o) => o.book === 'p1a').map((o) => [o.symbol, o.status])).toEqual([['BTCUSDT', 'resting']]);
      const block = setup.store.audit.find((a) => a.book === 'p1a' && a.kind === 'risk_block');
      expect(block?.symbol).toBe('ETHUSDT');
      expect(block?.detail.reason).toBe('gross_exposure_cap');
    });

    it('16. A hit daily loss stop cancels a resting entry: a seeded SOL long falls 6% of equity while the ETH limit rests', async () => {
      const setup = setupManaged();
      setup.store.positions.push(seeded('SOLUSDT', 'long', 10, 20));
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      setup.setScoreOutcomes(ETH_SIGNAL);
      const calm = { BTCUSDT: [100, 100.2], ETHUSDT: [50, 50.1], SOLUSDT: [20, 20.1] } as Record<string, [number, number]>;
      await tickWith(setup, engine, T + 75_000, calm);
      await tickWith(setup, engine, T + 76_000, calm);
      expect(setup.store.orders.filter((o) => o.book === 'p1a').map((o) => [o.symbol, o.status])).toEqual([['ETHUSDT', 'resting']]);
      // SOL marked at 14.05: equity 1000 + 10 * (14.05 - 20) = 940.5, a loss of 5.95% against the 5% stop.
      await tickWith(setup, engine, T + 77_000, { ...calm, SOLUSDT: [14, 14.1] });
      expect(setup.logs.some((l) => l.data.event === 'pending_entry_cancel' && l.data.cause === 'daily loss stop')).toBe(true);
      await tickWith(setup, engine, T + 78_000, { ...calm, SOLUSDT: [14, 14.1] });
      expect(setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => a.detail.cause)).toEqual(['daily loss stop']);
      expect(setup.store.orders.find((o) => o.symbol === 'ETHUSDT')?.status).toBe('cancelled');
    });

    it('17. Gross exposure above the cap cancels a resting entry: a seeded SOL short rises while the ETH limit rests (cap 0.3, loss stop out of the way)', async () => {
      const setup = setupManaged();
      withCaps(setup, { maxGrossExposure: 0.3, dailyLossStop: 0.5 });
      setup.store.positions.push(seeded('SOLUSDT', 'short', 8, 20));
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      setup.setScoreOutcomes(ETH_SIGNAL);
      const calm = { BTCUSDT: [100, 100.2], ETHUSDT: [50, 50.1], SOLUSDT: [20, 20.1] } as Record<string, [number, number]>;
      await tickWith(setup, engine, T + 75_000, calm);
      await tickWith(setup, engine, T + 76_000, calm);
      expect(setup.store.orders.filter((o) => o.book === 'p1a').map((o) => [o.symbol, o.status])).toEqual([['ETHUSDT', 'resting']]);
      // SOL marked at 25.05: open notional 200.4 plus 100 resting is above 0.3 times equity 1000 - 8 * 5.05 = 959.6 (287.9).
      await tickWith(setup, engine, T + 77_000, { ...calm, SOLUSDT: [25, 25.1] });
      expect(setup.logs.some((l) => l.data.event === 'pending_entry_cancel' && l.data.cause === 'exposure cap')).toBe(true);
      await tickWith(setup, engine, T + 78_000, { ...calm, SOLUSDT: [25, 25.1] });
      expect(setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => a.detail.cause)).toEqual(['exposure cap']);
    });

    it('18. A liquidation cancels the resting exit of the position it closes', async () => {
      const setup = setupManaged();
      // A short whose time stop has passed: its limit exit (a buy at the bid) rests, then the price doubles.
      setup.store.positions.push(seeded('BTCUSDT', 'short', 1, 100, { exitPlan: { timeStopAt: T, stopPrice: null } }));
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      const calm = { BTCUSDT: [100, 100.2], ETHUSDT: [50, 50.1], SOLUSDT: [20, 20.1] } as Record<string, [number, number]>;
      await tickWith(setup, engine, T + 60_000, calm);
      const exit = setup.store.orders.find((o) => o.book === 'p1a' && o.role === 'exit')!;
      expect(exit).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 100 });
      const report = await tickWith(setup, engine, T + 61_000, { ...calm, BTCUSDT: [200, 200.2] });
      expect(report.liquidations).toBe(1);
      expect(setup.logs.some((l) => l.data.event === 'pending_exit_cancel' && l.data.cause === 'liquidation')).toBe(true);
      await tickWith(setup, engine, T + 62_000, { ...calm, BTCUSDT: [200, 200.2] });
      expect(exit.status).toBe('cancelled');
      expect(exit.closeReason).toBe('cancelled: liquidation');
      expect(setup.store.audit.find((a) => a.kind === 'exit_cancelled')?.detail).toMatchObject({ cause: 'liquidation', trigger: 'time' });
      expect(setup.store.positions.find((p) => p.positionId === 'seed-BTCUSDT')?.exitReason).toBe('liquidated');
      expect(setup.broker.resting()).toEqual([]);
    });

    it('19. A limit entry that expires on the tick a kill is seen is lost to the kill, with no market order', async () => {
      const setup = setupManaged();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      setup.setScoreOutcomes(OUT);
      await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
      await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
      await tickAt(setup, engine, T + 77_000, 100.0, 100.2);
      setup.store.state.killed = true;
      await tickAt(setup, engine, T + 976_000, 100.3, 100.4);
      const orders = setup.store.orders.filter((o) => o.book === 'p1a');
      expect(orders.map((o) => [o.type, o.status])).toEqual([['limit', 'expired']]);
      expect(setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => a.detail.cause)).toEqual(['kill']);
      expect(setup.store.positions.filter((p) => p.book === 'p1a')).toEqual([]);
    });

    it('20. A market close refused for want of a fresh quote is tried again on the next tick, with the limit it replaces named', async () => {
      const setup = setupManaged();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      setup.setScoreOutcomes(OUT);
      await tickAt(setup, engine, T + 75_000, 100.0, 100.2);
      await tickAt(setup, engine, T + 76_000, 100.0, 100.2);
      await tickAt(setup, engine, T + 77_000, 100.0, 100.2);
      await tickAt(setup, engine, T + 78_000, 99.7, 99.8);
      setup.setScoreOutcomes([]);
      await tickAt(setup, engine, T + 4 * BAR, 101.0, 101.2);
      await tickAt(setup, engine, T + 4 * BAR + 1000, 101.0, 101.2);
      const limit = setup.store.orders.find((o) => o.book === 'p1a' && o.role === 'exit')!;
      // The exit expires on a tick without a new BTC quote: the market close is refused (no fresh quote).
      await tickWith(setup, engine, T + 4 * BAR + 900_000, { BTCUSDT: 'stale', ETHUSDT: [50, 50.1], SOLUSDT: [20, 20.1] });
      expect(limit.status).toBe('expired');
      const position = setup.store.positions.find((p) => p.book === 'p1a')!;
      expect(position.status).toBe('open');
      expect(setup.store.orders.filter((o) => o.book === 'p1a' && o.role === 'exit')).toHaveLength(1);
      // The next tick has a fresh quote: the queued close goes through.
      await tickWith(setup, engine, T + 4 * BAR + 901_000, { BTCUSDT: [100.9, 101.0], ETHUSDT: [50, 50.1], SOLUSDT: [20, 20.1] });
      expect(position.status).toBe('closed');
      expect(position.exitReason).toBe('time stop reached');
      const exits = setup.store.orders.filter((o) => o.book === 'p1a' && o.role === 'exit');
      expect(exits.map((o) => [o.type, o.status, o.replacesOrderId])).toEqual([
        ['limit', 'expired', null],
        ['market', 'filled', limit.orderId],
      ]);
    });
  });
});
