// @vitest-environment node
/**
 * Engine version 7: an order is stamped and priced at the moment it is SENT, and a limit order's
 * arrival is judged on the first quote the feed really received at or after its arrival time.
 *
 * The harness gives the engine what production gives it: a send clock that moves while a tick awaits
 * the store (every store call costs `step` ms), a quote that is stamped with the clock at the moment
 * it is read, and a tape of receipts written every 100 ms of that clock. With no clock and no tape
 * (every other test file, and the golden record) the engine behaves as version 6.
 */
import { describe, expect, it } from 'vitest';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { makeTestSetup } from '@/test/trader-engine-fakes';
import { ReceiptTape } from './arrival-tape';
import { TraderEngine, type EngineDeps } from './engine';
import { PaperBroker } from './paper-broker';
import type { MarkQuote } from './engine-account';
import type { PerpScoreOutcome } from './perp-score';
import { STF_RULE, STFD_RULE } from './rules-flip';
import type { BookRuleConfig } from './rules-tail';
import type { StopUnit } from './stop-unit';
import type { StopUnitsResult } from './stop-units';

const BAR = 14_400_000;
const T = Date.UTC(2026, 10, 16, 0); // close of the signal bar
const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'];
const EVAL = T + 76_000; // the tick that evaluates the bar

const scored = (symbol: string, trend: number, dir: 1 | -1, close: number, barT = T - BAR): PerpScoreOutcome => ({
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
    { category: 'momentum', score: 5, weight: 0.18 },
  ],
  inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
  supertrendDir: dir,
});

/** BTC turns up (long signal for the flip rules), the other two coins do not turn. */
const btcLong = (close = 100.05): PerpScoreOutcome[] => [scored('BTCUSDT', 8, 1, close), scored('ETHUSDT', 0, 1, 50), scored('SOLUSDT', 0, 1, 20)];

interface Opts {
  /** No send clock and no tape: the engine of version 6. */
  v6?: boolean;
  /** Coins the feed never writes to the tape (a quiet book). */
  quiet?: string[];
  /** Receipts carry no exchange time. */
  noExch?: boolean;
  /** From this time on the process is busy: every frame is handled this many ms after the venue made it. */
  stall?: { from: number; ms: number };
}

function harness(rules: BookRuleConfig[], opts: Opts = {}) {
  const setup = makeTestSetup();
  const [control, manual] = setup.config.books;
  setup.config = { ...setup.config, books: [...rules.map((rule) => ({ ...control, book: rule.book, rule })), manual] };
  for (const [symbol, dir] of [['BTCUSDT', -1], ['ETHUSDT', 1], ['SOLUSDT', 1]] as const) {
    setup.store.readings.push({ symbol, interval: '4h', kind: 'supertrend', scorerVersion: SCORER_CONFIG_VERSION, barT: T - 2 * BAR, value: dir, source: 'seed', candles: 500, createdAt: T - 1 });
  }
  const clock = { t: 0, step: 0 };
  const tape = new ReceiptTape();
  // Prices by symbol: a list of [from time, bid, ask], the last one at or before t holds.
  const prices = new Map<string, Array<[number, number, number]>>([
    ['BTCUSDT', [[0, 100.0, 100.2]]],
    ['ETHUSDT', [[0, 50.0, 50.1]]],
    ['SOLUSDT', [[0, 20.0, 20.1]]],
  ]);
  const priceAt = (symbol: string, t: number): { bid: number; ask: number } => {
    const list = prices.get(symbol)!;
    let cur = list[0];
    for (const p of list) if (p[0] <= t) cur = p;
    return { bid: cur[1], ask: cur[2] };
  };
  let taped: number | null = null;
  const quiet = new Set(opts.quiet ?? []);
  /** The feed: one receipt per coin every 100 ms of the clock, up to t. */
  /** When the frame the venue made at r is handled. */
  const handledAt = (r: number) => r + (opts.stall && r >= opts.stall.from ? opts.stall.ms : 0);
  const feedUpTo = (t: number) => {
    // Before the first tick the clock stands at 0: the feed starts with the first real time. A long
    // pause between two ticks is not replayed frame by frame: the tape keeps 30 seconds anyway.
    if (t < T - BAR) return;
    let r = taped === null ? Math.floor(t / 100) * 100 : Math.max(taped + 100, Math.floor(t / 100) * 100 - 40_000);
    for (; handledAt(r) <= t; r += 100) {
      for (const symbol of SYMBOLS) {
        if (quiet.has(symbol)) continue;
        tape.record(symbol, { ...priceAt(symbol, r), recv: handledAt(r), exch: opts.noExch ? null : r - 20 });
      }
      taped = r;
    }
  };
  let quoteFails: (symbol: string) => boolean = () => false;
  const quote = (symbol: string): MarkQuote | null => {
    feedUpTo(clock.t);
    if (quoteFails(symbol)) return null;
    return { ...priceAt(symbol, clock.t), t: clock.t };
  };
  // Every store call takes `step` ms of the send clock.
  const store = new Proxy(setup.store, {
    get(target, prop, receiver) {
      const value = Reflect.get(target, prop, receiver);
      if (typeof value !== 'function') return value;
      return (...args: unknown[]) => {
        clock.t += clock.step;
        feedUpTo(clock.t);
        return (value as (...a: unknown[]) => unknown).apply(target, args);
      };
    },
  });
  const deps: EngineDeps = {
    ...setup.deps,
    store,
    quote,
    stopUnits: async (): Promise<StopUnitsResult> => ({
      units: new Map<string, StopUnit | null>(SYMBOLS.map((s) => [s, { pct: 0.02, medianTrueRangePct: 0.01, ranges: 1000, flooredOrCapped: false }])),
      missing: [],
    }),
    ...(opts.v6 ? {} : { clock: () => clock.t, arrivals: tape }),
  };
  const engine = new TraderEngine(setup.config, deps);
  /** One tick that starts at t (default: one second after the clock). */
  const tick = async (t = clock.t + 1000, step = 0) => {
    clock.t = t;
    clock.step = step;
    feedUpTo(t);
    const report = await engine.tick(t);
    await engine.idle();
    clock.step = 0;
    return { report, start: t, end: clock.t };
  };
  /** Scores the bar, then evaluates it in a tick whose store calls take `step` ms each. */
  const evaluate = async (outcomes: PerpScoreOutcome[], step: number) => {
    setup.setScoreOutcomes(outcomes);
    await tick(T + 75_000);
    const res = await tick(EVAL, step);
    setup.setScoreOutcomes([]);
    return res;
  };
  const orders = (book: string) => setup.store.orders.filter((o) => o.book === book);
  const events = (name: string) => setup.logs.filter((l) => l.data.event === name).map((l) => l.data);
  return {
    setup,
    engine,
    deps,
    config: setup.config,
    clock,
    tape,
    tick,
    evaluate,
    orders,
    events,
    setPrice: (symbol: string, from: number, bid: number, ask: number) => prices.get(symbol)!.push([from, bid, ask]),
    failQuotes: (fn: (symbol: string) => boolean) => {
      quoteFails = fn;
    },
  };
}

describe('engine version 7: the send time', () => {
  it('1. an order placed in a long tick carries the moment it was sent, not the time the tick started: the limit rests from then, and the audit rows keep the tick time', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    const res = await h.evaluate(btcLong(), 200);
    // The tick took seconds.
    expect(res.end - EVAL).toBeGreaterThan(3_000);
    const [entry] = h.orders('stfd');
    expect(entry).toMatchObject({ type: 'limit', role: 'entry', status: 'resting', limitPrice: 100.0 });
    expect(entry.createdAt).toBeGreaterThan(EVAL);
    expect(entry.createdAt).toBeLessThanOrEqual(res.end);
    expect(entry.expiresAt).toBe(entry.createdAt + 900_000);
    expect(h.setup.deps.broker.resting()).toMatchObject([{ orderId: entry.orderId, createdAt: entry.createdAt, arrived: false }]);
    // The audit trail still says which tick decided it.
    const audit = h.setup.store.audit.filter((a) => a.book === 'stfd');
    expect(audit.map((a) => [a.kind, a.t])).toEqual([
      ['evaluate', EVAL],
      ['order_placed', EVAL],
    ]);
  });

  it('2. a market order is priced on the market at its send: the static twin fills at the quote of that moment, and its fill, order and position carry the send time', async () => {
    const h = harness([STF_RULE]);
    await h.engine.start(T);
    // The price moves up half a second into the evaluating tick.
    h.setPrice('BTCUSDT', EVAL + 500, 101.0, 101.2);
    const res = await h.evaluate(btcLong(), 200);
    const [order] = h.orders('stf');
    expect(order).toMatchObject({ type: 'market', status: 'filled' });
    expect(order.createdAt).toBeGreaterThan(EVAL + 500);
    expect(order.createdAt).toBeLessThanOrEqual(res.end);
    const [fill] = h.setup.store.fills.filter((f) => f.book === 'stf');
    expect(fill.t).toBe(order.createdAt);
    expect(fill.price).toBeCloseTo(101.2 * 1.0002, 10);
    expect([fill.bid, fill.ask]).toEqual([101.0, 101.2]);
    const [position] = h.setup.store.positions.filter((p) => p.book === 'stf');
    expect(position).toMatchObject({ side: 'long', entryT: order.createdAt });
    expect(position.entryPrice).toBeCloseTo(101.2 * 1.0002, 10);

    // The engine of version 6 on the same market: priced on the quote of the tick's start.
    const old = harness([STF_RULE], { v6: true });
    await old.engine.start(T);
    old.setPrice('BTCUSDT', EVAL + 500, 101.0, 101.2);
    await old.evaluate(btcLong(), 200);
    const [oldFill] = old.setup.store.fills.filter((f) => f.book === 'stf');
    expect(oldFill.t).toBe(EVAL);
    expect(oldFill.price).toBeCloseTo(100.2 * 1.0002, 10);
  });

  it('3. a limit entry is clamped to the touch of its send: after the bid fell during the tick the limit is the new bid, and a market that crossed it is refused as would_cross', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    // Reference 100.05 floors to 100.0. The bid falls to 99.5 before the send: the limit is 99.5.
    h.setPrice('BTCUSDT', EVAL + 500, 99.5, 99.7);
    await h.evaluate(btcLong(), 200);
    const [entry] = h.orders('stfd');
    expect(entry).toMatchObject({ type: 'limit', status: 'resting', limitPrice: 99.5 });
    expect(entry.reason).toMatch(/\(limit clamped to the touch\)$/);
  });

  it('4. without a newer quote at the send the order goes out as in version 6: on the stored quote, at the tick time', async () => {
    const h = harness([STF_RULE, STFD_RULE]);
    await h.engine.start(T);
    h.setup.setScoreOutcomes(btcLong());
    await h.tick(T + 75_000);
    // From the evaluating tick on, the feed gives no quote of BTC when it is read again.
    let reads = 0;
    h.failQuotes((symbol) => symbol === 'BTCUSDT' && ++reads > 1);
    const res = await h.tick(EVAL, 200);
    expect(res.end - EVAL).toBeGreaterThan(1_000);
    const [market] = h.orders('stf');
    const [limit] = h.orders('stfd');
    expect(market).toMatchObject({ type: 'market', status: 'filled', createdAt: EVAL });
    expect(h.setup.store.fills.find((f) => f.orderId === market.orderId)).toMatchObject({ t: EVAL });
    expect(limit).toMatchObject({ type: 'limit', status: 'resting', createdAt: EVAL, expiresAt: EVAL + 900_000 });
  });

  it('5. a clock that is behind the tick, or that throws, never moves an order back: it is stamped with the tick time', async () => {
    for (const bad of [() => EVAL - 5_000, () => Number.NaN, () => { throw new Error('no clock'); }]) {
      const h = harness([STF_RULE]);
      (h.engine as unknown as { deps: EngineDeps }).deps.clock = bad;
      await h.engine.start(T);
      await h.evaluate(btcLong(), 200);
      const [order] = h.orders('stf');
      expect(order).toMatchObject({ status: 'filled', createdAt: EVAL });
    }
  });
});

describe('engine version 7: the arrival of a limit order', () => {
  it('6. after a tick of several seconds the order arrives on the receipt that followed its send: no arrival_gap, one order_arrival line, and the engine of version 6 rejects the same order', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    const res = await h.evaluate(btcLong(), 400);
    expect(res.end - EVAL).toBeGreaterThan(8_000);
    const [entry] = h.orders('stfd');
    const liveAt = entry.createdAt + 100; // ackLatencyMs of the test broker
    await h.tick();
    expect(h.setup.deps.broker.resting()).toMatchObject([{ orderId: entry.orderId, arrived: true }]);
    expect(h.events('order_arrival')).toEqual([
      { event: 'order_arrival', orderId: entry.orderId, symbol: 'BTCUSDT', liveAt, receiptT: Math.ceil(liveAt / 100) * 100, handledLateMs: 0, outcome: 'arrived' },
    ]);
    expect(h.orders('stfd')).toHaveLength(1);
    expect(entry.status).toBe('resting');

    // Version 6: stamped with the tick's start and judged on the next tick's quote, the same order is
    // an arrival_gap, replaced by a market entry.
    const old = harness([STFD_RULE], { v6: true });
    await old.engine.start(T);
    await old.evaluate(btcLong(), 400);
    await old.tick();
    expect(old.orders('stfd').map((o) => [o.type, o.status, o.closeReason])).toEqual([
      ['limit', 'rejected', 'arrival_gap'],
      ['market', 'filled', 'filled'],
    ]);
  });

  it('7. the arrival never fills: the order fills only on a later tick quote one price tick through its limit, as a maker, with its stop set from the fill', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    await h.evaluate(btcLong(), 200);
    const [entry] = h.orders('stfd');
    // The market trades through the limit of 100.0 right after the arrival: the tape holds it, the
    // tick's own quote is what fills.
    const after = h.clock.t + 500;
    h.setPrice('BTCUSDT', after, 99.7, 99.8);
    const first = await h.tick(after + 500);
    expect(h.events('order_arrival')).toMatchObject([{ orderId: entry.orderId, outcome: 'arrived' }]);
    expect(first.report.entries).toBe(1);
    expect(entry.status).toBe('filled');
    const [fill] = h.setup.store.fills.filter((f) => f.book === 'stfd');
    expect(fill).toMatchObject({ liquidity: 'maker', price: 100.0, t: first.start });
    const [position] = h.setup.store.positions.filter((p) => p.book === 'stfd');
    expect(position).toMatchObject({ entryPrice: 100.0, exitPlan: { stopPrice: 98 } });
  });

  it('8. a receipt on which the post-only order would match rejects it as would_cross at the receipt time, and the market fallback follows', async () => {
    // A first, identical run tells when the order is sent (the harness is deterministic).
    const probe = harness([STFD_RULE]);
    await probe.engine.start(T);
    await probe.evaluate(btcLong(), 200);
    const sentAt = probe.orders('stfd')[0].createdAt;

    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    // The ask comes down to the limit after the send and before the order reaches the venue (100 ms later).
    h.setPrice('BTCUSDT', sentAt + 50, 99.9, 100.0);
    await h.evaluate(btcLong(), 200);
    const [entry] = h.orders('stfd');
    expect(entry).toMatchObject({ createdAt: sentAt, limitPrice: 100.0, status: 'resting' });
    await h.tick();
    expect(h.events('order_arrival')).toMatchObject([{ orderId: entry.orderId, outcome: 'would_cross', receiptT: Math.ceil((sentAt + 100) / 100) * 100 }]);
    expect(h.orders('stfd').map((o) => [o.type, o.status, o.closeReason])).toEqual([
      ['limit', 'rejected', 'would_cross'],
      ['market', 'filled', 'filled'],
    ]);
    expect(h.orders('stfd')[1].replacesOrderId).toBe(entry.orderId);
    expect(entry.closedAt).toBe(Math.ceil((sentAt + 100) / 100) * 100);
  });

  it('9. a quiet coin has no receipt after the arrival time: the order arrives on the next tick quote as in version 6, with no order_arrival line', async () => {
    const h = harness([STFD_RULE], { quiet: ['BTCUSDT'] });
    await h.engine.start(T);
    const res = await h.evaluate(btcLong(), 20);
    const [entry] = h.orders('stfd');
    expect(entry.createdAt).toBeGreaterThan(EVAL);
    expect(res.end - entry.createdAt).toBeLessThan(1_500);
    await h.tick();
    expect(h.events('order_arrival')).toEqual([]);
    expect(h.events('arrival_not_from_receipt')).toEqual([]);
    expect(h.setup.deps.broker.resting()).toMatchObject([{ orderId: entry.orderId, arrived: true }]);
  });

  it('10. a quiet coin whose order went out early in a long tick still ends in arrival_gap: without a receipt the doubt goes against the order', async () => {
    // The dynamic book decides first, the static one after it: the rest of the tick runs on.
    const h = harness([STFD_RULE, STF_RULE], { quiet: ['BTCUSDT'] });
    await h.engine.start(T);
    const res = await h.evaluate(btcLong(), 600);
    const [entry] = h.orders('stfd');
    expect(res.end - entry.createdAt).toBeGreaterThan(3_100);
    await h.tick();
    expect(h.orders('stfd').map((o) => [o.type, o.status, o.closeReason])).toEqual([
      ['limit', 'rejected', 'arrival_gap'],
      ['market', 'filled', 'filled'],
    ]);
  });

  it('11. receipts without a venue time cannot be placed in time: one warning names the order, and the tick rule judges it', async () => {
    const h = harness([STFD_RULE], { noExch: true });
    await h.engine.start(T);
    await h.evaluate(btcLong(), 20);
    const [entry] = h.orders('stfd');
    await h.tick();
    await h.tick();
    expect(h.events('order_arrival')).toEqual([]);
    expect(h.events('arrival_not_from_receipt')).toEqual([
      { event: 'arrival_not_from_receipt', orderId: entry.orderId, symbol: 'BTCUSDT', liveAt: entry.createdAt + 100, why: 'no_exchange_time' },
    ]);
    expect(h.setup.deps.broker.resting()).toMatchObject([{ orderId: entry.orderId, arrived: true }]);
  });

  it('17. a frame that comes seconds late: the order still arrives at the time the venue made the frame, the line says how late it was handled, and a price that moved in between is seen at its own time', async () => {
    // First, an identical run without the stall tells when the order is sent.
    const probe = harness([STFD_RULE]);
    await probe.engine.start(T);
    await probe.evaluate(btcLong(), 100);
    const sentAt = probe.orders('stfd')[0].createdAt;
    const liveAt = sentAt + 100;
    const venueT = Math.ceil(liveAt / 100) * 100; // the first frame the venue made at or after the arrival

    // From the evaluating tick on, every frame is handled 2 s after the venue made it.
    const h = harness([STFD_RULE], { stall: { from: EVAL, ms: 2_000 } });
    await h.engine.start(T);
    // The ask falls onto the limit one second AFTER the order reached the venue: it must not reject the order.
    h.setPrice('BTCUSDT', venueT + 1_000, 99.9, 100.0);
    await h.evaluate(btcLong(), 100);
    const [entry] = h.orders('stfd');
    expect(entry).toMatchObject({ createdAt: sentAt, status: 'resting', limitPrice: 100.0 });
    // The tick after the frame of the arrival has been handled (2 s late).
    await h.tick(venueT + 2_100);
    expect(h.events('order_arrival')).toEqual([
      { event: 'order_arrival', orderId: entry.orderId, symbol: 'BTCUSDT', liveAt, receiptT: venueT, handledLateMs: 2_000, outcome: 'arrived' },
    ]);
    expect(entry.status).toBe('resting');
    expect(h.setup.deps.broker.resting()).toMatchObject([{ orderId: entry.orderId, arrived: true }]);
  });

  it('12. a tape that throws is logged and the tick rule judges the order', async () => {
    const h = harness([STFD_RULE]);
    (h.engine as unknown as { deps: EngineDeps }).deps.arrivals = {
      arrivalQuote: () => {
        throw new Error('tape down');
      },
    };
    await h.engine.start(T);
    await h.evaluate(btcLong(), 20);
    const [entry] = h.orders('stfd');
    await h.tick();
    expect(h.events('arrival_read_failed')).toMatchObject([{ orderId: entry.orderId, symbol: 'BTCUSDT' }]);
    expect(h.setup.deps.broker.resting()).toMatchObject([{ orderId: entry.orderId, arrived: true }]);
  });
});

describe('engine version 7: orders that end', () => {
  /** A long of the dynamic book, filled as a maker at 100.0. */
  async function openLong(h: ReturnType<typeof harness>) {
    await h.engine.start(T);
    await h.evaluate(btcLong(), 200);
    const after = h.clock.t + 500;
    h.setPrice('BTCUSDT', after, 99.7, 99.8);
    await h.tick(after + 500);
    h.setPrice('BTCUSDT', h.clock.t + 100, 101.0, 101.2);
    await h.tick();
    return h.setup.store.positions.find((p) => p.book === 'stfd')!;
  }

  it('13. an exit placed and cancelled in one tick: the cancel never precedes the order, the order ends cancelled after its own send, and the reversal follows at market', async () => {
    const h = harness([STFD_RULE]);
    const long = await openLong(h);
    expect(long).toMatchObject({ side: 'long', status: 'open', entryPrice: 100.0 });
    // The next bar turns down with the trend below 0: the direction exit rests, and the short signal cancels it in the same tick.
    h.setup.setScoreOutcomes([scored('BTCUSDT', -4, -1, 101, T), scored('ETHUSDT', 0, 1, 50, T), scored('SOLUSDT', 0, 1, 20, T)]);
    await h.tick(T + BAR + 75_000);
    const evalTick = await h.tick(T + BAR + 76_000, 200);
    h.setup.setScoreOutcomes([]);
    const exit = h.orders('stfd').find((o) => o.role === 'exit')!;
    expect(exit).toMatchObject({ type: 'limit', status: 'resting', reason: 'direction turned: SuperTrend down' });
    expect(exit.createdAt).toBeGreaterThan(evalTick.start);
    expect(h.setup.store.audit.filter((a) => a.kind === 'reentry_planned')).toHaveLength(1);
    // The cancel lands after the order's own send, never before it.
    expect(h.setup.deps.broker.cancelPending(exit.orderId)).toBe(true);
    const next = await h.tick();
    expect(exit).toMatchObject({ status: 'cancelled', closeReason: 'cancelled: signal' });
    expect(exit.closedAt!).toBeGreaterThanOrEqual(exit.createdAt + 100);
    expect(next.report.exits).toBe(1);
    expect(next.report.entries).toBe(1);
    expect(long).toMatchObject({ status: 'closed', exitReason: 'direction turned: SuperTrend down' });
    const short = h.setup.store.positions.find((p) => p.book === 'stfd' && p.status === 'open')!;
    expect(short.side).toBe('short');
    // Every row of the book is in time order: nothing closed before it was created.
    for (const o of h.orders('stfd')) {
      expect(o.closedAt === null || o.closedAt >= o.createdAt).toBe(true);
    }
  });

  it('14. a market fallback is refused when its SEND would be at or after its deadline, although the tick started before it', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    await h.evaluate(btcLong(), 0);
    const [entry] = h.orders('stfd');
    // The limit never fills. The next tick starts 100 ms before the fallback deadline
    // (signal close + 10 minutes + the 15 minutes of rest) and runs long.
    const deadline = T + 600_000 + 900_000;
    await h.tick(deadline - 100, 200);
    expect(entry).toMatchObject({ status: 'expired' });
    expect(h.orders('stfd')).toHaveLength(1);
    expect(h.setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => (a.detail as { cause: string }).cause)).toEqual(['fallback deadline passed']);

    // Version 6 on the same ticks enters at market: its clock is the tick's start, before the deadline.
    const old = harness([STFD_RULE], { v6: true });
    await old.engine.start(T);
    await old.evaluate(btcLong(), 0);
    await old.tick(deadline - 100, 200);
    expect(old.orders('stfd').map((o) => [o.type, o.status])).toEqual([
      ['limit', 'expired'],
      ['market', 'filled'],
    ]);
  });

  it('15. a kill after the send: an order that had arrived and is then traded through fills as a maker before its cancel lands, and nothing is entered afterwards', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    await h.evaluate(btcLong(), 200);
    const [entry] = h.orders('stfd');
    h.setup.store.state.killed = true;
    const after = h.clock.t + 500;
    h.setPrice('BTCUSDT', after, 99.7, 99.8);
    await h.tick(after + 500);
    // It arrived on a receipt before the price fell, so the fall is a fill of an order already at the venue.
    expect(h.events('order_arrival')).toMatchObject([{ orderId: entry.orderId, outcome: 'arrived' }]);
    expect(entry.status).toBe('filled');
    expect(h.orders('stfd')).toHaveLength(1);

    // An order that has NOT been traded through is cancelled by the kill and never replaced.
    const calm = harness([STFD_RULE]);
    await calm.engine.start(T);
    await calm.evaluate(btcLong(), 200);
    const [resting] = calm.orders('stfd');
    calm.setup.store.state.killed = true;
    await calm.tick();
    await calm.tick();
    expect(resting).toMatchObject({ status: 'cancelled' });
    expect(calm.orders('stfd')).toHaveLength(1);
    expect(calm.setup.store.positions.filter((p) => p.book === 'stfd')).toEqual([]);
  });

  it('16. a restart: a new engine with a new broker finds nothing to judge on the old tape, and the limit order of the stopped engine is closed as lost', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    await h.evaluate(btcLong(), 200);
    const [entry] = h.orders('stfd');
    expect(entry.status).toBe('resting');
    expect(h.tape.size('BTCUSDT')).toBeGreaterThan(0);
    await h.engine.release();
    const broker = new PaperBroker({ makerFee: 0.0002, takerFee: 0.0005, marketSlippageBps: 2, quoteStaleMs: 5000, ackLatencyMs: 100, maxFutureSkewMs: 100, maxArrivalGapMs: 3000 });
    const second = new TraderEngine(h.config, { ...h.deps, broker, instanceId: 'engine-test-0002' });
    const restartAt = h.clock.t + 200_000;
    h.clock.t = restartAt;
    await second.start(restartAt);
    expect(entry).toMatchObject({ status: 'cancelled', closeReason: 'engine restart' });
    h.clock.t = restartAt + 1_000;
    await second.tick(restartAt + 1_000);
    await second.idle();
    expect(h.events('order_arrival')).toEqual([]);
    expect(broker.resting()).toEqual([]);
    expect(broker.pendingArrivals()).toEqual([]);
    expect(h.orders('stfd')).toHaveLength(1);
  });
});

describe('engine version 7: the send time in detail', () => {
  const depsOf = (h: ReturnType<typeof harness>) => (h.engine as unknown as { deps: EngineDeps }).deps;
  /** Wraps the feed's quote of BTCUSDT: f gets the real quote and the number of reads since the last reset. */
  function shapeQuote(h: ReturnType<typeof harness>, f: (q: MarkQuote, read: number) => MarkQuote) {
    const deps = depsOf(h);
    const real = deps.quote;
    let reads = 0;
    deps.quote = (symbol) => {
      const q = real(symbol);
      if (symbol !== 'BTCUSDT' || q === null) return q;
      reads += 1;
      return f(q, reads);
    };
    return { reset: () => (reads = 0) };
  }
  /** Scores the bar in the tick before, then runs the evaluating tick with the shaped quote counted from its start. */
  async function evaluateShaped(h: ReturnType<typeof harness>, shaped: { reset: () => number }, step: number, at = EVAL) {
    h.setup.setScoreOutcomes(btcLong());
    await h.tick(T + 75_000);
    shaped.reset();
    const res = await h.tick(at, step);
    h.setup.setScoreOutcomes([]);
    return res;
  }

  it('18. without a send clock nothing is read again at the send: a market order is priced on the quote the tick stored, not on a newer one the feed holds', async () => {
    const h = harness([STF_RULE], { v6: true });
    await h.engine.start(T);
    const shaped = shapeQuote(h, (q, n) => (n === 1 ? { ...q, t: q.t - 300 } : { bid: 101.0, ask: 101.2, t: q.t - 100 }));
    await evaluateShaped(h, shaped, 0);
    const [fill] = h.setup.store.fills.filter((f) => f.book === 'stf');
    expect(fill.price).toBeCloseTo(100.2 * 1.0002, 10);
    expect(fill.t).toBe(EVAL);
  });

  it('19. a feed that fails when the quote is read again at the send does not stop the order: it goes out at the tick time on the stored quote', async () => {
    const h = harness([STF_RULE]);
    await h.engine.start(T);
    const shaped = shapeQuote(h, (q, n) => {
      if (n > 1) throw new Error('feed down');
      return q;
    });
    await evaluateShaped(h, shaped, 200);
    const [order] = h.orders('stf');
    expect(order).toMatchObject({ type: 'market', status: 'filled', createdAt: EVAL });
    expect(h.setup.store.fills.find((f) => f.orderId === order.orderId)).toMatchObject({ t: EVAL });
  });

  it('20. a quote the feed stamped a little after the send clock is priced at the send, one stamped before the send keeps its own time, and one older than the tick never moves the order before the tick', async () => {
    // After: the clock was read, then the feed handled a frame 30 ms later.
    const after = harness([STF_RULE]);
    await after.engine.start(T);
    after.setPrice('BTCUSDT', EVAL + 500, 101.0, 101.2);
    await evaluateShaped(after, shapeQuote(after, (q) => ({ ...q, t: q.t + 30 })), 200);
    const [late] = after.orders('stf');
    expect(late.createdAt).toBeGreaterThan(EVAL + 500);
    expect(after.setup.store.fills.find((f) => f.orderId === late.orderId)!.price).toBeCloseTo(101.2 * 1.0002, 10);
    expect(after.setup.deps.broker.lastQuote('BTCUSDT')!.t).toBe(late.createdAt);

    // Before: the newest frame is 150 ms old at the send. The broker holds it with that time.
    const before = harness([STF_RULE]);
    await before.engine.start(T);
    await evaluateShaped(before, shapeQuote(before, (q) => ({ ...q, t: q.t - 150 })), 200);
    const [early] = before.orders('stf');
    expect(early.createdAt).toBeGreaterThan(EVAL);
    expect(before.setup.deps.broker.lastQuote('BTCUSDT')!.t).toBe(early.createdAt - 150);

    // Older than the tick and never newer: no newer quote, the order goes out at the tick time.
    const old = harness([STF_RULE]);
    await old.engine.start(T);
    await evaluateShaped(old, shapeQuote(old, (q) => ({ ...q, t: EVAL - 150 })), 200);
    const [same] = old.orders('stf');
    expect(same.createdAt).toBe(EVAL);
    expect(old.setup.store.fills.find((f) => f.orderId === same.orderId)).toMatchObject({ t: EVAL });
  });

  it('21. two orders of one coin in one tick: when the feed has nothing newer for the second, it goes out at the time of the quote the first one stored, but never at a time after its own send', async () => {
    const run = async (x1: number, x2: number) => {
      const h = harness([STFD_RULE, STF_RULE]);
      await h.engine.start(T);
      let calls = 0;
      depsOf(h).clock = () => (++calls === 1 ? x1 : x2);
      // The first read is the tick's own. The reads at the sends give the same time x1 every time.
      const shaped = shapeQuote(h, (q, n) => (n === 1 ? q : { ...q, t: x1 }));
      await evaluateShaped(h, shaped, 0);
      return { limit: h.orders('stfd')[0], market: h.orders('stf')[0], calls };
    };
    const x1 = EVAL + 700;
    // The second send is later: it is stamped with the quote's time x1, not with its own clock.
    const later = await run(x1, x1 + 200);
    expect(later.limit.createdAt).toBe(x1);
    expect(later.market).toMatchObject({ status: 'filled', createdAt: x1 });
    // The second send is at the very moment of the quote.
    const equal = await run(x1, x1);
    expect(equal.market).toMatchObject({ status: 'filled', createdAt: x1 });
    // The clock stepped back between the two sends (still after the tick started): the second send keeps the time of
    // the first, so it is not stamped before the quote the first one stored and the broker does not refuse it.
    const back = await run(x1, EVAL + 500);
    expect(back.limit.createdAt).toBe(x1);
    expect(back.market).toMatchObject({ status: 'filled', createdAt: x1 });
  });

  it('21b. the send clock never runs backwards inside a tick, and a wrong reading does not outlive its tick', async () => {
    const h = harness([STFD_RULE, STF_RULE]);
    await h.engine.start(T);
    const readings = [EVAL + 90_000, EVAL + 300, Number.NaN, EVAL + 90_500, EVAL + 60_100, EVAL + 60_050];
    depsOf(h).clock = () => readings.shift() as number;
    const sendClock = (now: number) => (h.engine as unknown as { sendClock(n: number): number }).sendClock(now);
    expect(sendClock(EVAL)).toBe(EVAL + 90_000);
    expect(sendClock(EVAL)).toBe(EVAL + 90_000); // the clock read EVAL + 300
    expect(sendClock(EVAL)).toBe(EVAL + 90_000); // the clock read NaN
    expect(sendClock(EVAL)).toBe(EVAL + 90_500);
    // The next tick starts from its own clock, not from the last send of the tick before (which lies after it).
    expect(sendClock(EVAL + 60_000)).toBe(EVAL + 60_100);
    expect(sendClock(EVAL + 60_000)).toBe(EVAL + 60_100); // the clock read EVAL + 60_050
    depsOf(h).clock = () => EVAL + 1_000;
    expect(sendClock(EVAL + 120_000)).toBe(EVAL + 120_000); // a clock behind the tick: the tick's time
  });

  const ACK = 100; // ackLatencyMs of the test broker
  /** The cancel asked of the order lands exactly ACK ms after `at`: the broker answers only then. */
  function expectCancelAt(h: ReturnType<typeof harness>, orderId: string, at: number, name = 'cancel') {
    const broker = h.setup.deps.broker;
    expect(broker.cancelPending(orderId), name).toBe(true);
    expect(broker.onTime(at + ACK - 1), name).toEqual([]);
    expect(broker.onTime(at + ACK), name).toEqual([{ kind: 'cancelled', orderId, t: at + ACK }]);
  }
  async function restEntry(h: ReturnType<typeof harness>) {
    await h.engine.start(T);
    await h.evaluate(btcLong(), 200);
    return h.orders('stfd')[0];
  }

  it('22. a cancel asked in a tick counts from the send clock when that is later than the tick, and from the tick when the clock is behind, not a number or not finite', async () => {
    for (const [name, clockAt, landsAt] of [
      ['ahead', (now: number) => now + 5_000, (now: number) => now + 5_000],
      ['behind', (now: number) => now - 4_000, (now: number) => now],
      ['NaN', () => Number.NaN, (now: number) => now],
      ['infinite', () => Number.POSITIVE_INFINITY, (now: number) => now],
    ] as const) {
      const h = harness([STFD_RULE]);
      const entry = await restEntry(h);
      h.setup.store.state.killed = true;
      const now = h.clock.t + 20_000;
      depsOf(h).clock = () => clockAt(now);
      await h.tick(now);
      expectCancelAt(h, entry.orderId, landsAt(now), name);
    }
  });

  it('23. an operator flatten cancels a resting entry from the send clock, and closes an open position at market stamped at the send', async () => {
    const resting = harness([STFD_RULE]);
    const entry = await restEntry(resting);
    const now = resting.clock.t + 20_000;
    resting.setup.store.state.flattenRequestedAt = now;
    depsOf(resting).clock = () => now + 5_000;
    await resting.tick(now);
    expectCancelAt(resting, entry.orderId, now + 5_000);

    const open = harness([STFD_RULE]);
    await open.engine.start(T);
    await open.evaluate(btcLong(), 200);
    const after = open.clock.t + 500;
    open.setPrice('BTCUSDT', after, 99.7, 99.8);
    await open.tick(after + 500);
    expect(open.setup.store.positions.find((p) => p.book === 'stfd')).toMatchObject({ status: 'open' });
    const start = open.clock.t + 1_000;
    open.setup.store.state.flattenRequestedAt = start;
    const res = await open.tick(start, 200);
    const exit = open.orders('stfd').find((o) => o.role === 'exit')!;
    expect(exit).toMatchObject({ type: 'market', status: 'filled', reason: 'operator flatten' });
    expect(exit.createdAt).toBeGreaterThan(start);
    expect(exit.createdAt).toBeLessThanOrEqual(res.end);
    expect(open.setup.store.fills.find((f) => f.orderId === exit.orderId)).toMatchObject({ t: exit.createdAt });
  });

  it('24. an order of the broker that the engine does not track is cancelled from the send clock', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    await h.tick();
    h.setup.deps.broker.place(
      { orderId: 'ghost', symbol: 'BTCUSDT', side: 'buy', type: 'limit', limitPrice: 99.0, qty: 1, tickSize: 0.1, expiresAt: null },
      h.clock.t
    );
    const now = h.clock.t + 1_000;
    depsOf(h).clock = () => now + 5_000;
    await h.tick(now);
    expect(h.events('untracked_order_cancel')).toEqual([{ event: 'untracked_order_cancel', orderId: 'ghost' }]);
    expectCancelAt(h, 'ghost', now + 5_000);
  });

  /** A long of the dynamic book, open, and a bar that turns its SuperTrend down with the trend above 0: a resting limit exit and no short. */
  async function restingExit(h: ReturnType<typeof harness>) {
    await h.engine.start(T);
    await h.evaluate(btcLong(), 200);
    const after = h.clock.t + 500;
    h.setPrice('BTCUSDT', after, 99.7, 99.8);
    await h.tick(after + 500);
    h.setPrice('BTCUSDT', h.clock.t + 100, 101.0, 101.2);
    await h.tick();
    h.setup.setScoreOutcomes([scored('BTCUSDT', 3, -1, 101, T), scored('ETHUSDT', 0, 1, 50, T), scored('SOLUSDT', 0, 1, 20, T)]);
    await h.tick(T + BAR + 75_000);
    const res = await h.tick(T + BAR + 76_000, 200);
    h.setup.setScoreOutcomes([]);
    const exit = h.orders('stfd').find((o) => o.role === 'exit')!;
    return { exit, res };
  }

  it('25. a kill cancels a resting exit from the send clock', async () => {
    const h = harness([STFD_RULE]);
    const { exit } = await restingExit(h);
    expect(exit).toMatchObject({ type: 'limit', status: 'resting', reason: 'direction turned: SuperTrend down' });
    h.setup.store.state.killed = true;
    const now = h.clock.t + 10_000;
    depsOf(h).clock = () => now + 5_000;
    await h.tick(now);
    expectCancelAt(h, exit.orderId, now + 5_000);
  });

  it('26. every kind of exit a long tick sends is stamped at its send: the protective stop, the time stop, and the market order that replaces a limit exit that expired', async () => {
    // The protective stop of the dynamic book, fired at market on a price below the stop.
    const stop = harness([STFD_RULE]);
    await stop.engine.start(T);
    await stop.evaluate(btcLong(), 200);
    const after = stop.clock.t + 500;
    stop.setPrice('BTCUSDT', after, 99.7, 99.8);
    await stop.tick(after + 500);
    stop.setPrice('BTCUSDT', stop.clock.t + 100, 97.0, 97.2);
    const stopTick = await stop.tick(stop.clock.t + 1_000, 200);
    const stopExit = stop.orders('stfd').find((o) => o.role === 'exit')!;
    expect(stopExit).toMatchObject({ type: 'market', status: 'filled' });
    expect(stopExit.createdAt).toBeGreaterThan(stopTick.start);
    expect(stopExit.createdAt).toBeLessThanOrEqual(stopTick.end);

    // The time stop of the static book, 16 hours after its entry bar opened.
    const time = harness([STF_RULE]);
    await time.engine.start(T);
    await time.evaluate(btcLong(), 200);
    const timeTick = await time.tick(T + 16 * 3_600_000 + 5_000, 200);
    const timeExit = time.orders('stf').find((o) => o.role === 'exit')!;
    expect(timeExit).toMatchObject({ type: 'market', status: 'filled' });
    expect(timeExit.createdAt).toBeGreaterThan(timeTick.start);
    expect(time.setup.store.fills.find((f) => f.orderId === timeExit.orderId)).toMatchObject({ t: timeExit.createdAt });

    // A limit exit that rests its 15 minutes unfilled is replaced by a market order sent in the tick that finds it expired.
    const rest = harness([STFD_RULE]);
    const { exit } = await restingExit(rest);
    const expiredTick = await rest.tick(exit.expiresAt! + 1_000, 200);
    const replacement = rest.orders('stfd').find((o) => o.replacesOrderId === exit.orderId)!;
    expect(exit.status).toBe('expired');
    expect(replacement).toMatchObject({ type: 'market', role: 'exit', status: 'filled' });
    expect(replacement.createdAt).toBeGreaterThan(expiredTick.start);
    expect(replacement.createdAt).toBeLessThanOrEqual(expiredTick.end);
  });

  it('27. the market entry that replaces an expired limit entry is stamped at its send', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    await h.evaluate(btcLong(), 0);
    const [entry] = h.orders('stfd');
    const res = await h.tick(entry.expiresAt! + 1_000, 200);
    const market = h.orders('stfd').find((o) => o.replacesOrderId === entry.orderId)!;
    expect(entry.status).toBe('expired');
    expect(market).toMatchObject({ type: 'market', role: 'entry', status: 'filled' });
    expect(market.createdAt).toBeGreaterThan(res.start);
    expect(market.createdAt).toBeLessThanOrEqual(res.end);
    expect(h.setup.store.fills.find((f) => f.orderId === market.orderId)).toMatchObject({ t: market.createdAt });
  });

  it('28. the fallback deadline is judged at the send: a send at the deadline is refused, one a millisecond before it is not', async () => {
    const deadline = T + 600_000 + 900_000;
    const run = async (sendAt: number) => {
      const h = harness([STFD_RULE]);
      await h.engine.start(T);
      await h.evaluate(btcLong(), 0);
      depsOf(h).clock = () => sendAt;
      // The reads at the send carry the send time, so the order is priced and stamped at exactly that moment.
      shapeQuote(h, (q, n) => (n === 1 ? q : { ...q, t: sendAt }));
      await h.tick(deadline - 1_000);
      return h;
    };
    const atDeadline = await run(deadline);
    expect(atDeadline.orders('stfd')).toHaveLength(1);
    expect(atDeadline.setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => (a.detail as { cause: string }).cause)).toEqual(['fallback deadline passed']);
    const before = await run(deadline - 1);
    expect(before.orders('stfd').map((o) => [o.type, o.status, o.createdAt])).toEqual([
      ['limit', 'expired', expect.any(Number)],
      ['market', 'filled', deadline - 1],
    ]);
  });

  it('29. a rejection on a receipt is written at the tick time in the audit trail, and a limit order the engine judges on the tick that starts exactly at its arrival time is judged on the receipt', async () => {
    const h = harness([STFD_RULE]);
    await h.engine.start(T);
    await h.evaluate(btcLong(), 0);
    const [entry] = h.orders('stfd');
    expect(entry.createdAt).toBe(EVAL);
    // The ask comes down to the limit right after the send: the receipt at the arrival time is marketable.
    h.setPrice('BTCUSDT', EVAL + 50, 99.9, 100.0);
    const arrivalTick = EVAL + 100;
    await h.tick(arrivalTick);
    expect(h.events('order_arrival')).toMatchObject([{ orderId: entry.orderId, liveAt: arrivalTick, receiptT: arrivalTick, outcome: 'would_cross' }]);
    const rejected = h.setup.store.audit.filter((a) => a.kind === 'order_rejected' && a.book === 'stfd');
    expect(rejected.map((a) => a.t)).toEqual([arrivalTick]);
  });

  it('30. an order that no receipt can place in time is reported once, however many ticks it stays unjudged, and with no tape at all nothing is reported', async () => {
    const h = harness([STFD_RULE], { noExch: true });
    await h.engine.start(T);
    await h.evaluate(btcLong(), 20);
    const [entry] = h.orders('stfd');
    // The feed gives no quote to a tick any more, so the tick rule cannot judge the order either.
    h.failQuotes(() => true);
    await h.tick();
    await h.tick();
    await h.tick();
    expect(h.setup.deps.broker.resting()).toMatchObject([{ orderId: entry.orderId, arrived: false }]);
    expect(h.events('arrival_not_from_receipt')).toEqual([
      { event: 'arrival_not_from_receipt', orderId: entry.orderId, symbol: 'BTCUSDT', liveAt: entry.createdAt + 100, why: 'no_exchange_time' },
    ]);

    // The engine of version 6 has no tape: an order that rests there is judged on the tick rule and nothing about arrivals is logged.
    const old = harness([STFD_RULE], { v6: true });
    await old.engine.start(T);
    await old.evaluate(btcLong(), 0);
    await old.tick();
    await old.tick();
    expect(old.setup.deps.broker.resting()).toMatchObject([{ arrived: true }]);
    expect(old.events('arrival_read_failed')).toEqual([]);
    expect(old.events('arrival_not_from_receipt')).toEqual([]);
    expect(old.events('order_arrival')).toEqual([]);
  });

  /** A long of the dynamic book, then a bar that turns down with the trend below 0: the exit rests and the short is planned for after its cancel. */
  async function plannedReentry(h: ReturnType<typeof harness>) {
    await h.engine.start(T);
    await h.evaluate(btcLong(), 200);
    const after = h.clock.t + 500;
    h.setPrice('BTCUSDT', after, 99.7, 99.8);
    await h.tick(after + 500);
    h.setPrice('BTCUSDT', h.clock.t + 100, 101.0, 101.2);
    await h.tick();
    h.setup.setScoreOutcomes([scored('BTCUSDT', -4, -1, 101, T), scored('ETHUSDT', 0, 1, 50, T), scored('SOLUSDT', 0, 1, 20, T)]);
    await h.tick(T + BAR + 75_000);
    await h.tick(T + BAR + 76_000, 200);
    h.setup.setScoreOutcomes([]);
    expect(h.setup.store.audit.filter((a) => a.kind === 'reentry_planned')).toHaveLength(1);
  }
  const REENTRY_DEADLINE = T + BAR + 600_000;
  const entriesOf = (h: ReturnType<typeof harness>) => h.orders('stfd').filter((o) => o.role === 'entry');

  it('31. the re-entry after a cancelled exit is stamped at its send', async () => {
    const h = harness([STFD_RULE]);
    await plannedReentry(h);
    const res = await h.tick(h.clock.t + 1_000, 200);
    const reentry = entriesOf(h)[1];
    expect(reentry).toMatchObject({ type: 'market', status: 'filled' });
    expect(reentry.createdAt).toBeGreaterThan(res.start);
    expect(reentry.createdAt).toBeLessThanOrEqual(res.end);
    expect(h.setup.store.positions.find((p) => p.book === 'stfd' && p.side === 'short')).toMatchObject({ entryT: reentry.createdAt });
  });

  it('32. the re-entry deadline is judged at the send: a send after it is refused although the tick started before it, a send at it is not', async () => {
    const lostCauses = (h: ReturnType<typeof harness>) => h.setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => (a.detail as { cause: string }).cause);
    // The tick starts 100 ms before the deadline and runs long.
    const late = harness([STFD_RULE]);
    await plannedReentry(late);
    await late.tick(REENTRY_DEADLINE - 100, 200);
    expect(entriesOf(late)).toHaveLength(1);
    expect(lostCauses(late)).toContain('re-entry deadline passed');
    expect(late.setup.store.positions.filter((p) => p.book === 'stfd' && p.side === 'short')).toEqual([]);

    // The send is exactly at the deadline: the order still goes out.
    const exact = harness([STFD_RULE]);
    await plannedReentry(exact);
    depsOf(exact).clock = () => REENTRY_DEADLINE;
    shapeQuote(exact, (q, n) => (n === 1 ? q : { ...q, t: REENTRY_DEADLINE }));
    await exact.tick(REENTRY_DEADLINE - 1_000);
    expect(entriesOf(exact).map((o) => [o.status, o.createdAt])).toEqual([['filled', expect.any(Number)], ['filled', REENTRY_DEADLINE]]);
    expect(lostCauses(exact)).not.toContain('re-entry deadline passed');
  });
});
