// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  runService,
  productionDeps,
  TICK_STUCK_MS,
  type DemoEnv,
  type ServiceDeps,
  type ServiceVenue,
} from './trader-demo';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import type { DemoVenueFilter } from '@/lib/execution/binance-demo';
import type { FollowerConfig } from '@/lib/trader/demo/follower';

const FAKE_API_KEY = 'TEST_BINANCE_DEMO_KEY_SECRET_ABCD1234';
const FAKE_API_SECRET = 'TEST_BINANCE_DEMO_SECRET_SECRET_WXYZ9876';

// A fake env object that is never passed anywhere, containing secrets to check against
const fakeEnvObject = {
  BINANCE_DEMO_API_KEY: FAKE_API_KEY,
  BINANCE_DEMO_API_SECRET: FAKE_API_SECRET,
};

interface Harness {
  env: DemoEnv;
  deps: ServiceDeps;
  fakeVenue: ServiceVenue;
  fakeFollower: { tick: ReturnType<typeof vi.fn> };
  logs: Array<{ event: string; [key: string]: unknown }>;
  makeClientCalls: Array<{ writesEnabled: boolean }>;
  makeFollowerCalls: Array<{
    config: FollowerConfig;
    parts: { venue: ServiceVenue; filters: () => ReadonlyMap<string, DemoVenueFilter>; instanceId: string };
  }>;
  heartbeatCalls: Array<{ instanceId: string; now: number; enabled: boolean }>;
  tickCalls: Array<{ now: number }>;
  stop: () => void;
}

let activeHarnessLogs: Array<{ event: string; [key: string]: unknown }> = [];

function harness(
  envOver?: Partial<DemoEnv>,
  over?: Partial<ServiceDeps>,
  venueOver?: Partial<ServiceVenue>
): Harness {
  const env: DemoEnv = {
    enabled: false,
    hasKeys: true,
    tickMs: 1000,
    ...envOver,
  };

  const logs: Array<{ event: string; [key: string]: unknown }> = [];
  activeHarnessLogs = logs;

  const makeClientCalls: Array<{ writesEnabled: boolean }> = [];
  const makeFollowerCalls: Array<{
    config: FollowerConfig;
    parts: { venue: ServiceVenue; filters: () => ReadonlyMap<string, DemoVenueFilter>; instanceId: string };
  }> = [];
  const heartbeatCalls: Array<{ instanceId: string; now: number; enabled: boolean }> = [];
  const tickCalls: Array<{ now: number }> = [];

  const defaultFilters = new Map<string, DemoVenueFilter>([
    [
      'BTCUSDT',
      {
        symbol: 'BTCUSDT',
        status: 'TRADING',
        stepSize: 0.001,
        minQty: 0.001,
        minNotional: 5,
        tickSize: 0.1,
      },
    ],
  ]);

  const fakeVenue: ServiceVenue = {
    permissions: vi.fn().mockResolvedValue({ canTrade: true, feeTier: 0, multiAssetsMargin: false }),
    isOneWayMode: vi.fn().mockResolvedValue(true),
    openPositions: vi.fn().mockResolvedValue([]),
    setMarginType: vi.fn().mockResolvedValue(undefined),
    setLeverage: vi.fn().mockResolvedValue(undefined),
    venueFilters: vi.fn().mockResolvedValue(defaultFilters),
    marketOrder: vi.fn(),
    orderByClientId: vi.fn(),
    openOrders: vi.fn().mockResolvedValue([]),
    openAlgoOrders: vi.fn().mockResolvedValue([]),
    orderTrades: vi.fn().mockResolvedValue([]),
    bookTicker: vi.fn().mockResolvedValue({ bid: 50000, ask: 50001, time: Date.now() }),
    ...venueOver,
  };

  const fakeFollower = {
    tick: vi.fn().mockImplementation(async (now: number) => {
      tickCalls.push({ now });
    }),
  };

  let stopHandler: (() => void) | null = null;

  const deps: ServiceDeps = {
    log: vi.fn((event: string, data?: Record<string, unknown>) => {
      logs.push({ event, ...(data ?? {}) });
    }),
    connect: vi.fn().mockResolvedValue(undefined),
    disconnect: vi.fn().mockResolvedValue(undefined),
    ensureIndexes: vi.fn().mockResolvedValue(undefined),
    makeClient: vi.fn().mockImplementation((opts: { writesEnabled: boolean }) => {
      makeClientCalls.push(opts);
      return fakeVenue;
    }),
    heartbeat: vi.fn().mockImplementation(async (q) => {
      heartbeatCalls.push(q);
    }),
    getState: vi.fn().mockResolvedValue({
      enabled: false,
      halted: false,
      lastReconcileOk: true,
    }),
    makeFollower: vi.fn().mockImplementation((config, parts) => {
      makeFollowerCalls.push({ config, parts });
      return fakeFollower;
    }),
    now: () => Date.now(),
    monotonicMs: () => Date.now(),
    newInstanceId: () => 'test-instance-id-12345',
    onStop: vi.fn().mockImplementation((handler: () => void) => {
      stopHandler = handler;
    }),
    ...over,
  };

  return {
    env,
    deps,
    fakeVenue,
    fakeFollower,
    logs,
    makeClientCalls,
    makeFollowerCalls,
    heartbeatCalls,
    tickCalls,
    stop: () => {
      stopHandler?.();
    },
  };
}

describe('scripts/ops/trader-demo-service.test.ts', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    activeHarnessLogs = [];
  });

  afterEach(() => {
    // Test 17 check on every test run
    const forbiddenKeyPatterns = [/apikey/i, /secret/i, /signature/i, /^uri$/i];
    for (const logLine of activeHarnessLogs) {
      const keys = Object.keys(logLine);
      for (const key of keys) {
        for (const pattern of forbiddenKeyPatterns) {
          expect(key).not.toMatch(pattern);
        }
      }
      const serialized = JSON.stringify(logLine);
      expect(serialized).not.toContain(fakeEnvObject.BINANCE_DEMO_API_KEY);
      expect(serialized).not.toContain(fakeEnvObject.BINANCE_DEMO_API_SECRET);
    }
    vi.useRealTimers();
  });

  it('1. Dry run wiring: with enabled: false, makeClient is called once with { writesEnabled: false }, makeFollower once with a config whose enabled is false, and no setMarginType or setLeverage call is made. After stop() the promise resolves 0', async () => {
    const h = harness({ enabled: false });
    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    expect(h.deps.makeClient).toHaveBeenCalledTimes(1);
    expect(h.makeClientCalls).toEqual([{ writesEnabled: false }]);
    expect(h.deps.makeFollower).toHaveBeenCalledTimes(1);
    expect(h.makeFollowerCalls[0].config.enabled).toBe(false);

    expect(h.fakeVenue.setMarginType).not.toHaveBeenCalled();
    expect(h.fakeVenue.setLeverage).not.toHaveBeenCalled();

    h.stop();
    const exitCode = await p;
    expect(exitCode).toBe(0);
  });

  it('2. Enabled wiring: with enabled: true, makeClient gets { writesEnabled: true }, the follower config has enabled true, and setMarginType then setLeverage are called for each of the 10 SIGNAL_SYMBOLS (the fake venue holds no position)', async () => {
    const callOrder: string[] = [];
    const h = harness(
      { enabled: true },
      undefined,
      {
        setMarginType: vi.fn().mockImplementation(async (s, m) => {
          callOrder.push(`setMarginType:${s}:${m}`);
        }),
        setLeverage: vi.fn().mockImplementation(async (s, lev) => {
          callOrder.push(`setLeverage:${s}:${lev}`);
        }),
      }
    );

    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    expect(h.deps.makeClient).toHaveBeenCalledTimes(1);
    expect(h.makeClientCalls).toEqual([{ writesEnabled: true }]);
    expect(h.deps.makeFollower).toHaveBeenCalledTimes(1);
    expect(h.makeFollowerCalls[0].config.enabled).toBe(true);

    expect(h.fakeVenue.setMarginType).toHaveBeenCalledTimes(10);
    expect(h.fakeVenue.setLeverage).toHaveBeenCalledTimes(10);

    const expectedCalls: string[] = [];
    for (const sym of SIGNAL_SYMBOLS) {
      expectedCalls.push(`setMarginType:${sym}:ISOLATED`);
      expectedCalls.push(`setLeverage:${sym}:1`);
    }
    expect(callOrder).toEqual(expectedCalls);

    h.stop();
    const exitCode = await p;
    expect(exitCode).toBe(0);
  });

  it('3. No key: with hasKeys: false, makeClient is never called, connect and ensureIndexes are called once, the log has no-keys, heartbeat is called with enabled: false at once and again after 30 s and after 60 s, the returned promise is still pending after 5 minutes, and after stop() it resolves 0 with disconnect called once. No venue method was called', async () => {
    const h = harness({ hasKeys: false });
    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    expect(h.deps.makeClient).not.toHaveBeenCalled();
    expect(h.deps.connect).toHaveBeenCalledTimes(1);
    expect(h.deps.ensureIndexes).toHaveBeenCalledTimes(1);
    expect(h.logs.some((l) => l.event === 'no-keys')).toBe(true);

    expect(h.heartbeatCalls).toHaveLength(1);
    expect(h.heartbeatCalls[0]).toEqual({
      instanceId: 'test-instance-id-12345',
      now: Date.now(),
      enabled: false,
    });

    await vi.advanceTimersByTimeAsync(30_000);
    expect(h.heartbeatCalls).toHaveLength(2);
    expect(h.heartbeatCalls[1].enabled).toBe(false);

    await vi.advanceTimersByTimeAsync(30_000);
    expect(h.heartbeatCalls).toHaveLength(3);
    expect(h.heartbeatCalls[2].enabled).toBe(false);

    // After 5 minutes total:
    await vi.advanceTimersByTimeAsync(4 * 60 * 1000);
    let resolved = false;
    p.then(() => {
      resolved = true;
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(resolved).toBe(false);

    h.stop();
    const exitCode = await p;
    expect(exitCode).toBe(0);
    expect(h.deps.disconnect).toHaveBeenCalledTimes(1);

    expect(h.fakeVenue.permissions).not.toHaveBeenCalled();
    expect(h.fakeVenue.isOneWayMode).not.toHaveBeenCalled();
    expect(h.fakeVenue.openPositions).not.toHaveBeenCalled();
    expect(h.fakeVenue.venueFilters).not.toHaveBeenCalled();
    expect(h.fakeVenue.setMarginType).not.toHaveBeenCalled();
    expect(h.fakeVenue.setLeverage).not.toHaveBeenCalled();
  });

  it('4. The loop: after the start, advancing 3,500 ms gives 3 tick calls (tickMs 1000)', async () => {
    const h = harness({ tickMs: 1000 });
    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    expect(h.tickCalls).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(3500);
    expect(h.tickCalls).toHaveLength(3);

    h.stop();
    await p;
  });

  it('5. No overlap: a tick that returns a promise the test resolves later: advancing 5,000 ms gives exactly 1 tick call. After the test resolves it and advances 1,000 ms more: 2 calls', async () => {
    let resolveTick: (() => void) | null = null;
    let tickCount = 0;
    const h = harness();
    h.fakeFollower.tick.mockImplementation(() => {
      tickCount++;
      if (tickCount === 1) {
        return new Promise<void>((r) => {
          resolveTick = r;
        });
      }
      return Promise.resolve();
    });

    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    await vi.advanceTimersByTimeAsync(5000);
    expect(h.fakeFollower.tick).toHaveBeenCalledTimes(1);

    resolveTick!();
    await vi.advanceTimersByTimeAsync(1000);
    expect(h.fakeFollower.tick).toHaveBeenCalledTimes(2);

    h.stop();
    await p;
  });

  it('6. The time is read at the call: deps.now returns the fake Date.now(). Record Date.now() inside the fake tick: each tick(now) argument equals the Date.now() at that call (not the time of an earlier timer firing). Make getState slow (resolves after 300 ms) at the moment the 5 minute status line is due, and assert the tick right after still gets the current time', async () => {
    const tickTimeRecords: Array<{ argNow: number; insideNow: number }> = [];
    const h = harness();
    h.fakeFollower.tick.mockImplementation(async (now: number) => {
      tickTimeRecords.push({ argNow: now, insideNow: Date.now() });
    });

    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    // Initial ticks run normally
    await vi.advanceTimersByTimeAsync(10_000);

    // Make getState slow right before the 5 minute status line is due
    let getStateSlowCalled = false;
    (h.deps.getState as ReturnType<typeof vi.fn>).mockImplementation(async () => {
      getStateSlowCalled = true;
      await new Promise((r) => setTimeout(r, 300));
      return { enabled: false, halted: false, lastReconcileOk: true };
    });

    // Advance 300_000 ms more (reaching 310_000 ms total, well past the 5 minute mark from the initial tick)
    await vi.advanceTimersByTimeAsync(300_000);
    expect(getStateSlowCalled).toBe(true);

    // Advance 1000 ms more so the next tick runs
    await vi.advanceTimersByTimeAsync(1000);

    expect(tickTimeRecords.length).toBeGreaterThanOrEqual(2);
    for (const rec of tickTimeRecords) {
      expect(rec.argNow).toBe(rec.insideNow);
    }

    const lastTick = tickTimeRecords[tickTimeRecords.length - 1];
    expect(lastTick.argNow).toBe(Date.now());

    h.stop();
    await p;
  });

  it('7. A rejected tick: tick rejects with new Error("boom") every time. Over 130 s the log has tick-error exactly 3 times (at most once per 60 s for the same message), each with error: "boom", and the loop keeps calling tick', async () => {
    const h = harness();
    let calls = 0;
    h.fakeFollower.tick.mockImplementation(async () => {
      calls++;
      throw new Error('boom');
    });

    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    await vi.advanceTimersByTimeAsync(130_000);

    const tickErrorLogs = h.logs.filter((l) => l.event === 'tick-error');
    expect(tickErrorLogs).toHaveLength(3);
    for (const log of tickErrorLogs) {
      expect(log.error).toBe('boom');
    }
    expect(calls).toBe(130);

    h.stop();
    await p;
  });

  it('8. A stop waits for the tick in flight: with a tick pending, stop() then advancing 10 s: the promise has NOT resolved and disconnect is not called. Resolving the tick: it resolves 0 and disconnect was called once. In a second case the tick never resolves: after stop() and 20 s the promise resolves 0', async () => {
    // Case 1: tick resolves after delay
    let resolveTick: (() => void) | null = null;
    const h1 = harness();
    h1.fakeFollower.tick.mockImplementation(() => {
      return new Promise<void>((r) => {
        resolveTick = r;
      });
    });

    const p1 = runService(h1.env, h1.deps);
    await vi.advanceTimersByTimeAsync(1000); // tick starts

    h1.stop();
    await vi.advanceTimersByTimeAsync(10_000);

    expect(h1.deps.disconnect).not.toHaveBeenCalled();
    let p1Resolved = false;
    p1.then(() => {
      p1Resolved = true;
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(p1Resolved).toBe(false);

    resolveTick!();
    await vi.advanceTimersByTimeAsync(0);
    const code1 = await p1;
    expect(code1).toBe(0);
    expect(h1.deps.disconnect).toHaveBeenCalledTimes(1);

    // Case 2: tick never resolves, stop timeout after 20s
    const h2 = harness();
    h2.fakeFollower.tick.mockImplementation(() => new Promise<void>(() => {}));

    const p2 = runService(h2.env, h2.deps);
    await vi.advanceTimersByTimeAsync(1000); // tick starts

    h2.stop();
    await vi.advanceTimersByTimeAsync(19_999);
    let p2Resolved = false;
    p2.then(() => {
      p2Resolved = true;
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(p2Resolved).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    const code2 = await p2;
    expect(code2).toBe(0);
    expect(h2.deps.disconnect).toHaveBeenCalledTimes(1);
  });

  it('9. A second stop signal does nothing more (the stop handler called twice: one stopping log line, one disconnect)', async () => {
    const h = harness();
    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    h.stop();
    h.stop();

    const code = await p;
    expect(code).toBe(0);

    const stoppingLogs = h.logs.filter((l) => l.event === 'stopping');
    expect(stoppingLogs).toHaveLength(1);
    expect(h.deps.disconnect).toHaveBeenCalledTimes(1);
  });

  it('10. Index failure: ensureIndexes rejects: the log has indexes-failed, disconnect is called, the promise resolves 1, makeClient is never called', async () => {
    const h = harness({}, {
      ensureIndexes: vi.fn().mockRejectedValue(new Error('mongodb index failed')),
    });

    const p = runService(h.env, h.deps);
    const code = await p;

    expect(code).toBe(1);
    expect(h.logs.some((l) => l.event === 'indexes-failed' && l.error === 'mongodb index failed')).toBe(true);
    expect(h.deps.disconnect).toHaveBeenCalledTimes(1);
    expect(h.deps.makeClient).not.toHaveBeenCalled();
  });

  it('11. Connect failure: connect rejects: the log has start-error, the promise resolves 1', async () => {
    const h = harness({}, {
      connect: vi.fn().mockRejectedValue(new Error('mongodb connect error')),
    });

    const p = runService(h.env, h.deps);
    const code = await p;

    expect(code).toBe(1);
    expect(h.logs.some((l) => l.event === 'start-error' && l.error === 'mongodb connect error')).toBe(true);
    expect(h.deps.ensureIndexes).not.toHaveBeenCalled();
    expect(h.deps.makeClient).not.toHaveBeenCalled();
  });

  it('12. Filters retry: venueFilters rejects twice then answers: the log has filters-failed twice, the calls are 30 s apart, no tick before the third call, and a stop() during the wait resolves 0 without waiting the 30 s', async () => {
    const filterMap = new Map<string, DemoVenueFilter>();
    const venueFilters = vi
      .fn()
      .mockRejectedValueOnce(new Error('filters err 1'))
      .mockRejectedValueOnce(new Error('filters err 2'))
      .mockResolvedValue(filterMap);

    const h1 = harness({}, undefined, { venueFilters });
    const p1 = runService(h1.env, h1.deps);

    // Call 1 fails at t=0
    await vi.advanceTimersByTimeAsync(0);
    expect(venueFilters).toHaveBeenCalledTimes(1);
    expect(h1.tickCalls).toHaveLength(0);

    // 30s later: Call 2 fails
    await vi.advanceTimersByTimeAsync(30_000);
    expect(venueFilters).toHaveBeenCalledTimes(2);
    expect(h1.tickCalls).toHaveLength(0);

    // 30s later: Call 3 succeeds
    await vi.advanceTimersByTimeAsync(30_000);
    expect(venueFilters).toHaveBeenCalledTimes(3);

    // Loop can now tick
    await vi.advanceTimersByTimeAsync(1000);
    expect(h1.tickCalls).toHaveLength(1);

    const failedLogs = h1.logs.filter((l) => l.event === 'filters-failed');
    expect(failedLogs).toHaveLength(2);

    h1.stop();
    await p1;

    // Part 2: stop during the 30s wait resolves 0 immediately without waiting
    const venueFiltersForever = vi.fn().mockRejectedValue(new Error('filters down'));
    const h2 = harness({}, undefined, { venueFilters: venueFiltersForever });
    const p2 = runService(h2.env, h2.deps);

    await vi.advanceTimersByTimeAsync(0);
    expect(venueFiltersForever).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(5000); // 5s into 30s wait
    h2.stop();

    const code2 = await p2;
    expect(code2).toBe(0);
  });

  it('13. Preflight retry: permissions answers canTrade: false twice, then good: preflight-failed is logged twice with the reason cannot_trade, the tries are 30 s apart, heartbeat is NOT called while it fails, and makeFollower is called only after it passes', async () => {
    const permissions = vi
      .fn()
      .mockResolvedValueOnce({ canTrade: false, feeTier: 0, multiAssetsMargin: false })
      .mockResolvedValueOnce({ canTrade: false, feeTier: 0, multiAssetsMargin: false })
      .mockResolvedValue({ canTrade: true, feeTier: 0, multiAssetsMargin: false });

    const h = harness({}, undefined, { permissions });
    const p = runService(h.env, h.deps);

    await vi.advanceTimersByTimeAsync(0);
    expect(permissions).toHaveBeenCalledTimes(1);
    expect(h.deps.heartbeat).not.toHaveBeenCalled();
    expect(h.deps.makeFollower).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(30_000);
    expect(permissions).toHaveBeenCalledTimes(2);
    expect(h.deps.heartbeat).not.toHaveBeenCalled();
    expect(h.deps.makeFollower).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(30_000);
    expect(permissions).toHaveBeenCalledTimes(3);
    expect(h.deps.makeFollower).toHaveBeenCalledTimes(1);

    const preflightFailedLogs = h.logs.filter((l) => l.event === 'preflight-failed');
    expect(preflightFailedLogs).toHaveLength(2);
    expect(preflightFailedLogs[0].reason).toBe('cannot_trade');
    expect(preflightFailedLogs[1].reason).toBe('cannot_trade');

    h.stop();
    await p;
  });

  it('14. The status line: after 5 minutes of ticking the log has a status event with enabled, halted, lastReconcileOk from getState, and a rejecting getState does not stop the loop', async () => {
    const h = harness();
    (h.deps.getState as ReturnType<typeof vi.fn>).mockResolvedValue({
      enabled: true,
      halted: false,
      lastReconcileOk: true,
    });

    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    await vi.advanceTimersByTimeAsync(5 * 60 * 1000);

    const statusLogs = h.logs.filter((l) => l.event === 'status');
    expect(statusLogs).toHaveLength(1);
    expect(statusLogs[0]).toEqual(
      expect.objectContaining({
        event: 'status',
        enabled: true,
        halted: false,
        lastReconcileOk: true,
      })
    );

    // Rejecting getState does not stop the loop
    (h.deps.getState as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('status db timeout'));
    await vi.advanceTimersByTimeAsync(5 * 60 * 1000);

    const ticksBefore = h.tickCalls.length;
    await vi.advanceTimersByTimeAsync(5000);
    expect(h.tickCalls.length).toBeGreaterThan(ticksBefore);

    h.stop();
    await p;
  });

  it('15. The watchdog: a tick that never resolves, monotonicMs following the fake timers: at 120 s nothing yet, shortly after 121 s the log has tick-stuck once, disconnect was called, and the promise resolves 1 although the tick is still pending. A disconnect that never resolves does not hold the exit longer than 5 s', async () => {
    // Case 1: watchdog triggers at 120_000 ms age
    const h1 = harness();
    h1.fakeFollower.tick.mockImplementation(() => new Promise<void>(() => {}));

    const p1 = runService(h1.env, h1.deps);
    await vi.advanceTimersByTimeAsync(1000); // tick starts at t=1000ms

    // At 120 s total (119_000 ms elapsed since tick start):
    await vi.advanceTimersByTimeAsync(119_000);
    expect(h1.logs.some((l) => l.event === 'tick-stuck')).toBe(false);
    expect(h1.deps.disconnect).not.toHaveBeenCalled();

    // At 121 s (121_000 ms elapsed since tick start, shortly after 120 s stuck threshold):
    await vi.advanceTimersByTimeAsync(2000);
    const stuckLogs = h1.logs.filter((l) => l.event === 'tick-stuck');
    expect(stuckLogs).toHaveLength(1);
    expect(stuckLogs[0].ms).toBeGreaterThan(TICK_STUCK_MS);
    expect(h1.deps.disconnect).toHaveBeenCalledTimes(1);

    const code1 = await p1;
    expect(code1).toBe(1);

    // Case 2: disconnect hangs, withTimeout(..., 5000, ...) bounds the exit
    const h2 = harness({}, {
      disconnect: vi.fn().mockImplementation(() => new Promise<void>(() => {})),
    });
    h2.fakeFollower.tick.mockImplementation(() => new Promise<void>(() => {}));

    const p2 = runService(h2.env, h2.deps);
    await vi.advanceTimersByTimeAsync(1000); // tick starts

    await vi.advanceTimersByTimeAsync(121_000); // triggers watchdog
    expect(h2.logs.some((l) => l.event === 'tick-stuck')).toBe(true);
    expect(h2.deps.disconnect).toHaveBeenCalledTimes(1);

    let p2Resolved = false;
    p2.then(() => {
      p2Resolved = true;
    });
    await vi.advanceTimersByTimeAsync(4999);
    expect(p2Resolved).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    const code2 = await p2;
    expect(code2).toBe(1);
  });

  it('16. The filter refresh: after 1 hour venueFilters is called again, a rejecting refresh logs filter-refresh-failed and the follower\'s filters() still returns the earlier map', async () => {
    const initialMap = new Map<string, DemoVenueFilter>([
      [
        'BTCUSDT',
        {
          symbol: 'BTCUSDT',
          status: 'TRADING',
          stepSize: 0.001,
          minQty: 0.001,
          minNotional: 5,
          tickSize: 0.1,
        },
      ],
    ]);
    const venueFilters = vi.fn().mockResolvedValue(initialMap);
    const h = harness({}, undefined, { venueFilters });

    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    expect(h.makeFollowerCalls).toHaveLength(1);
    const followerFiltersFn = h.makeFollowerCalls[0].parts.filters;
    expect(followerFiltersFn()).toBe(initialMap);

    // Make next refresh reject
    venueFilters.mockRejectedValue(new Error('network glitch'));
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000);

    expect(venueFilters).toHaveBeenCalledTimes(2);
    expect(h.logs.some((l) => l.event === 'filter-refresh-failed' && l.error === 'network glitch')).toBe(true);
    expect(followerFiltersFn()).toBe(initialMap);

    // Next refresh succeeds with a new map
    const updatedMap = new Map<string, DemoVenueFilter>([
      [
        'ETHUSDT',
        {
          symbol: 'ETHUSDT',
          status: 'TRADING',
          stepSize: 0.01,
          minQty: 0.01,
          minNotional: 5,
          tickSize: 0.01,
        },
      ],
    ]);
    venueFilters.mockResolvedValue(updatedMap);
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000);

    expect(venueFilters).toHaveBeenCalledTimes(3);
    expect(followerFiltersFn()).toBe(updatedMap);

    h.stop();
    await p;
  });

  it('17. No log line of the whole test file has a key named apiKey, secret, signature or uri, and none contains the strings of two fake key values the harness puts into a fake process.env-like object it never passes anywhere (assert in an afterEach)', async () => {
    const prod = productionDeps();
    expect(typeof prod.connect).toBe('function');
    const h = harness();
    const p = runService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(1000);
    h.stop();
    await p;
    // The assertions run in afterEach across every single test in this file.
  });
});
