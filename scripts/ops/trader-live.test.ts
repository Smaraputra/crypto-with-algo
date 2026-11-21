// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  readLiveEnv,
  liveWiring,
  risingClock,
  runLivePreflight,
  runLiveService,
  LEASE_FRESH_MS,
  TICK_STUCK_MS,
  type LiveEnv,
  type LiveServiceDeps,
  type LiveClient,
} from './trader-live';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { VenueConfigError } from '@/lib/execution/binance-venue-core';
import { defaultLiveState, type LiveState, type LiveVenue } from '@/lib/trader/live/types';
import type { TickReport } from '@/lib/trader/live/follower';
import type { ParsedVenueFilter } from '@/lib/venue-filters';

const FAKE_API_KEY = 'TEST_BINANCE_LIVE_KEY_SECRET_ABCD1234';
const FAKE_API_SECRET = 'TEST_BINANCE_LIVE_SECRET_SECRET_WXYZ9876';

interface Harness {
  env: LiveEnv;
  deps: LiveServiceDeps;
  fakeClient: LiveClient;
  logs: Array<{ event: string; [key: string]: unknown }>;
  makeClientCalls: Array<{ venue: LiveVenue; writesEnabled: boolean; now: () => number }>;
  makePassCalls: Array<{
    venue: LiveVenue;
    client: LiveClient;
    wiring: ReturnType<typeof liveWiring>;
    instanceId: string;
    now: () => number;
  }>;
  heartbeatCalls: Array<{
    venue: LiveVenue;
    instanceId: string;
    now: number;
    enabled: boolean;
    clockOffsetMs: number | null;
  }>;
  passCalls: number;
  stop: () => void;
  setPassImpl: (fn: () => Promise<TickReport>) => void;
}

function createFakeClient(): LiveClient {
  const defaultFilters = new Map<string, ParsedVenueFilter>([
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

  return {
    reads: {
      account: vi.fn().mockResolvedValue({
        canTrade: true,
        feeTier: 0,
        feeBurn: false,
        multiAssetsMargin: false,
        totalWalletBalance: 100,
        totalMarginBalance: 100,
        availableBalance: 100,
      }),
      isOneWayMode: vi.fn().mockResolvedValue(true),
      openPositions: vi.fn().mockResolvedValue([]),
      openOrders: vi.fn().mockResolvedValue([]),
      openAlgoOrders: vi.fn().mockResolvedValue([]),
      symbolConfig: vi.fn().mockResolvedValue({
        symbol: 'BTCUSDT',
        marginType: 'ISOLATED',
        leverage: 1,
        maxNotionalValue: null,
      }),
      venueFilters: vi.fn().mockResolvedValue(defaultFilters),
      leverageBrackets: vi.fn().mockResolvedValue([
        {
          bracket: 1,
          initialLeverage: 30,
          notionalCap: 50000,
          maintMarginRatio: 0.005,
          notionalFloor: 0,
        },
      ]),
      bookTicker: vi.fn().mockResolvedValue({ bid: 50000, ask: 50001, time: Date.now() }),
      orderByClientId: vi.fn().mockResolvedValue(null),
      algoOrderByClientId: vi.fn().mockResolvedValue(null),
      userTrades: vi.fn().mockResolvedValue([]),
      forceOrders: vi.fn().mockResolvedValue([]),
      fundingIncome: vi.fn().mockResolvedValue([]),
    },
    writes: {
      marketOrder: vi.fn(),
      stopMarketOrder: vi.fn(),
      cancelAlgoOrder: vi.fn(),
      setIsolatedMargin: vi.fn().mockResolvedValue('unchanged'),
      setLeverage: vi.fn().mockResolvedValue({ leverage: 1, maxNotionalValue: null }),
      cancelAllOpenOrders: vi.fn(),
    },
    syncClock: vi.fn().mockResolvedValue(0),
    clockOffsetMs: vi.fn().mockReturnValue(0),
    pause: vi.fn().mockReturnValue(null),
  };
}

function buildHarness(
  envOver?: Partial<LiveEnv>,
  depsOver?: Partial<LiveServiceDeps>,
  clientOver?: Partial<LiveClient>
): Harness {
  const env: LiveEnv = {
    venue: 'live',
    enabled: false,
    tickMs: 2000,
    balanceCap: 100,
    maxWalletUsdt: 150,
    ...envOver,
  };

  const logs: Array<{ event: string; [key: string]: unknown }> = [];

  const fakeClient = createFakeClient();
  if (clientOver) {
    Object.assign(fakeClient, clientOver);
  }

  const makeClientCalls: Array<{ venue: LiveVenue; writesEnabled: boolean; now: () => number }> = [];
  const makePassCalls: Array<{
    venue: LiveVenue;
    client: LiveClient;
    wiring: ReturnType<typeof liveWiring>;
    instanceId: string;
    now: () => number;
  }> = [];
  const heartbeatCalls: Array<{
    venue: LiveVenue;
    instanceId: string;
    now: number;
    enabled: boolean;
    clockOffsetMs: number | null;
  }> = [];

  let passCalls = 0;
  let currentPassImpl: () => Promise<TickReport> = async () => ({
    ok: true,
    active: 0,
    planned: 0,
    skipped: 0,
    results: 0,
    findings: [],
    naked: [],
    flatten: null,
  });

  let stopHandler: (() => void) | null = null;
  const stateStore = new Map<string, LiveState>();

  const deps: LiveServiceDeps = {
    log: vi.fn((event: string, data?: Record<string, unknown>) => {
      logs.push({ event, ...(data ?? {}) });
    }),
    connect: vi.fn().mockResolvedValue(undefined),
    disconnect: vi.fn().mockResolvedValue(undefined),
    ensureAndAssertIndexes: vi.fn().mockResolvedValue(undefined),
    makeClient: vi.fn().mockImplementation((venue: LiveVenue, opts: { writesEnabled: boolean; now: () => number }) => {
      makeClientCalls.push({ venue, ...opts });
      return fakeClient;
    }),
    getState: vi.fn().mockImplementation(async (venue: LiveVenue) => {
      const existing = stateStore.get(venue);
      if (existing) return existing;
      const def = defaultLiveState(venue);
      stateStore.set(venue, def);
      return def;
    }),
    heartbeat: vi.fn().mockImplementation(async (q) => {
      heartbeatCalls.push(q);
      const cur = stateStore.get(q.venue) ?? defaultLiveState(q.venue);
      stateStore.set(q.venue, {
        ...cur,
        heartbeatAt: q.now,
        instanceId: q.instanceId,
        enabled: q.enabled,
        clockOffsetMs: q.clockOffsetMs,
      });
    }),
    halt: vi.fn().mockImplementation(async (q) => {
      const cur = stateStore.get(q.venue) ?? defaultLiveState(q.venue);
      stateStore.set(q.venue, {
        ...cur,
        halted: true,
        haltReason: q.reason,
        haltedAt: q.now,
      });
      return true;
    }),
    countActiveTrades: vi.fn().mockResolvedValue(0),
    makePass: vi.fn().mockImplementation((parts) => {
      makePassCalls.push(parts);
      return async () => {
        passCalls++;
        return currentPassImpl();
      };
    }),
    now: () => Date.now(),
    monotonicMs: () => Date.now(),
    newInstanceId: () => 'instance-test-1',
    onStop: vi.fn().mockImplementation((handler: () => void) => {
      stopHandler = handler;
    }),
    ...depsOver,
  };

  return {
    env,
    deps,
    fakeClient,
    logs,
    makeClientCalls,
    makePassCalls,
    heartbeatCalls,
    get passCalls() {
      return passCalls;
    },
    stop: () => {
      stopHandler?.();
    },
    setPassImpl: (fn: () => Promise<TickReport>) => {
      currentPassImpl = fn;
    },
  };
}

describe('scripts/ops/trader-live.test.ts', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('1. readLiveEnv: no venue by default, the two venue words, and any other word is refused without echoing it', () => {
    const defaults = readLiveEnv({});
    expect(defaults).toEqual({
      venue: null,
      enabled: false,
      tickMs: 2000,
      balanceCap: 100,
      maxWalletUsdt: 150,
    });

    const demoParsed = readLiveEnv({ TRADER_LIVE_VENUE: 'demo' });
    expect(demoParsed.venue).toBe('demo');

    const liveParsed = readLiveEnv({ TRADER_LIVE_VENUE: 'live' });
    expect(liveParsed.venue).toBe('live');

    for (const invalid of ['Live', 'prod', ' demo']) {
      try {
        readLiveEnv({ TRADER_LIVE_VENUE: invalid });
        expect.unreachable('expected readLiveEnv to throw RangeError');
      } catch (err) {
        expect(err).toBeInstanceOf(RangeError);
        const msg = (err as Error).message;
        expect(msg).toContain('TRADER_LIVE_VENUE');
        expect(msg).not.toContain(invalid);
      }
    }
  });

  it('2. readLiveEnv: enabled only for the exact word true', () => {
    expect(readLiveEnv({ TRADER_LIVE_ENABLED: 'true' }).enabled).toBe(true);
    expect(readLiveEnv({ TRADER_LIVE_ENABLED: 'TRUE' }).enabled).toBe(false);
    expect(readLiveEnv({ TRADER_LIVE_ENABLED: '1' }).enabled).toBe(false);
    expect(readLiveEnv({ TRADER_LIVE_ENABLED: 'yes' }).enabled).toBe(false);
    expect(readLiveEnv({ TRADER_LIVE_ENABLED: ' true' }).enabled).toBe(false);
    expect(readLiveEnv({ TRADER_LIVE_ENABLED: '' }).enabled).toBe(false);
    expect(readLiveEnv({ TRADER_LIVE_ENABLED: undefined }).enabled).toBe(false);
  });

  it('3. readLiveEnv: the number variables and their bounds', () => {
    for (const invalid of ['499', '10001', '2e3', 'abc']) {
      try {
        readLiveEnv({ TRADER_LIVE_TICK_MS: invalid });
        expect.unreachable('expected TRADER_LIVE_TICK_MS to throw');
      } catch (err) {
        expect(err).toBeInstanceOf(RangeError);
        const msg = (err as Error).message;
        expect(msg).toContain('TRADER_LIVE_TICK_MS');
        expect(msg).not.toContain(invalid);
      }
    }

    expect(readLiveEnv({ TRADER_LIVE_BALANCE_CAP: '100' }).balanceCap).toBe(100);
    for (const invalid of ['100.01', '0', '-5']) {
      try {
        readLiveEnv({ TRADER_LIVE_BALANCE_CAP: invalid });
        expect.unreachable('expected TRADER_LIVE_BALANCE_CAP to throw');
      } catch (err) {
        expect(err).toBeInstanceOf(RangeError);
        const msg = (err as Error).message;
        expect(msg).toContain('TRADER_LIVE_BALANCE_CAP');
        expect(msg).not.toContain(invalid);
      }
    }

    for (const invalid of ['0', '100001']) {
      try {
        readLiveEnv({ TRADER_LIVE_MAX_WALLET_USDT: invalid });
        expect.unreachable('expected TRADER_LIVE_MAX_WALLET_USDT to throw');
      } catch (err) {
        expect(err).toBeInstanceOf(RangeError);
        const msg = (err as Error).message;
        expect(msg).toContain('TRADER_LIVE_MAX_WALLET_USDT');
        expect(msg).not.toContain(invalid);
      }
    }
  });

  it('4. liveWiring: one switch for the client\'s writes and the pass, the owner\'s limits, and the cap from the environment', () => {
    const disabledEnv: LiveEnv = {
      venue: 'live',
      enabled: false,
      tickMs: 2000,
      balanceCap: 80,
      maxWalletUsdt: 150,
    };
    const disabledWiring = liveWiring(disabledEnv);
    expect(disabledWiring.transportOptions.writesEnabled).toBe(false);
    expect(disabledWiring.enabled).toBe(false);
    expect(disabledWiring.live.maxCoins).toBe(5);
    expect(disabledWiring.live.maxEntryLagMs).toBe(30000);
    expect(disabledWiring.live.maxEntriesPerDay).toBe(40);
    expect(disabledWiring.live.allowedSymbols).toEqual([...SIGNAL_SYMBOLS]);
    expect(disabledWiring.sizing.maxLeverage).toBe(30);
    expect(disabledWiring.sizing.baseMarginFraction).toBe(0.1);
    expect(disabledWiring.sizing.maxMarginFraction).toBe(0.2);
    expect(disabledWiring.sizing.balanceCap).toBe(80);

    const enabledEnv: LiveEnv = {
      venue: 'live',
      enabled: true,
      tickMs: 2000,
      balanceCap: 50,
      maxWalletUsdt: 150,
    };
    const enabledWiring = liveWiring(enabledEnv);
    expect(enabledWiring.transportOptions.writesEnabled).toBe(true);
    expect(enabledWiring.enabled).toBe(true);
    expect(enabledWiring.sizing.balanceCap).toBe(50);
  });

  it('5. risingClock never repeats and never goes back', () => {
    const sourceValues = [100, 100, 100, 99, 250];
    let i = 0;
    const sourceNow = () => sourceValues[i++];
    const clock = risingClock(sourceNow);

    const results = [clock(), clock(), clock(), clock(), clock()];
    expect(results).toEqual([100, 101, 102, 103, 250]);
  });

  it('6. preflight: every refusal by its reason, in order', async () => {
    // 1. other_venue_active
    const fakeClient = createFakeClient();
    const resOtherActive = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: fakeClient.reads,
      writes: fakeClient.writes,
      syncClock: fakeClient.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(1),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resOtherActive).toEqual({
      ok: false,
      reason: 'other_venue_active',
      detail: expect.any(String),
    });
    expect(fakeClient.syncClock).not.toHaveBeenCalled();
    expect(fakeClient.reads.account).not.toHaveBeenCalled();

    // 2. clock (offset 1001, and a throw)
    const resClockHigh = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: fakeClient.reads,
      writes: fakeClient.writes,
      syncClock: vi.fn().mockResolvedValue(1001),
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resClockHigh).toEqual({
      ok: false,
      reason: 'clock',
      detail: expect.any(String),
    });

    const resClockThrow = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: fakeClient.reads,
      writes: fakeClient.writes,
      syncClock: vi.fn().mockRejectedValue(new Error('clock sync failed')),
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resClockThrow).toEqual({
      ok: false,
      reason: 'clock',
      detail: 'clock sync failed',
    });

    // 3. cannot_trade
    const clientCannotTrade = createFakeClient();
    (clientCannotTrade.reads.account as ReturnType<typeof vi.fn>).mockResolvedValue({
      canTrade: false,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 100,
    });
    const resCannotTrade = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: clientCannotTrade.reads,
      writes: clientCannotTrade.writes,
      syncClock: clientCannotTrade.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resCannotTrade.ok).toBe(false);
    if (!resCannotTrade.ok) expect(resCannotTrade.reason).toBe('cannot_trade');

    // multi_asset_mode
    const clientMultiAsset = createFakeClient();
    (clientMultiAsset.reads.account as ReturnType<typeof vi.fn>).mockResolvedValue({
      canTrade: true,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: true,
      totalWalletBalance: 100,
    });
    const resMultiAsset = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: clientMultiAsset.reads,
      writes: clientMultiAsset.writes,
      syncClock: clientMultiAsset.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resMultiAsset.ok).toBe(false);
    if (!resMultiAsset.ok) expect(resMultiAsset.reason).toBe('multi_asset_mode');

    // fee_burn
    const clientFeeBurn = createFakeClient();
    (clientFeeBurn.reads.account as ReturnType<typeof vi.fn>).mockResolvedValue({
      canTrade: true,
      feeTier: 0,
      feeBurn: true,
      multiAssetsMargin: false,
      totalWalletBalance: 100,
    });
    const resFeeBurn = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: clientFeeBurn.reads,
      writes: clientFeeBurn.writes,
      syncClock: clientFeeBurn.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resFeeBurn.ok).toBe(false);
    if (!resFeeBurn.ok) expect(resFeeBurn.reason).toBe('fee_burn');

    // 4. wallet_too_large on live with 150.01 (and 150 passes)
    const clientWalletOver = createFakeClient();
    (clientWalletOver.reads.account as ReturnType<typeof vi.fn>).mockResolvedValue({
      canTrade: true,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 150.01,
    });
    const resWalletOver = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: clientWalletOver.reads,
      writes: clientWalletOver.writes,
      syncClock: clientWalletOver.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resWalletOver.ok).toBe(false);
    if (!resWalletOver.ok) expect(resWalletOver.reason).toBe('wallet_too_large');

    const clientWalletExact = createFakeClient();
    (clientWalletExact.reads.account as ReturnType<typeof vi.fn>).mockResolvedValue({
      canTrade: true,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 150,
    });
    const resWalletExact = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: clientWalletExact.reads,
      writes: clientWalletExact.writes,
      syncClock: clientWalletExact.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resWalletExact).toEqual({ ok: true });

    // 5. hedge_mode
    const clientHedge = createFakeClient();
    (clientHedge.reads.isOneWayMode as ReturnType<typeof vi.fn>).mockResolvedValue(false);
    const resHedge = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: clientHedge.reads,
      writes: clientHedge.writes,
      syncClock: clientHedge.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resHedge.ok).toBe(false);
    if (!resHedge.ok) expect(resHedge.reason).toBe('hedge_mode');

    // 6. cross_margin_held
    const clientCrossHeld = createFakeClient();
    (clientCrossHeld.reads.openPositions as ReturnType<typeof vi.fn>).mockResolvedValue([
      { symbol: 'BTCUSDT', positionAmt: 1 },
    ]);
    (clientCrossHeld.reads.symbolConfig as ReturnType<typeof vi.fn>).mockResolvedValue({
      symbol: 'BTCUSDT',
      marginType: 'CROSSED',
      leverage: 1,
      maxNotionalValue: null,
    });
    const resCrossHeld = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: clientCrossHeld.reads,
      writes: clientCrossHeld.writes,
      syncClock: clientCrossHeld.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resCrossHeld.ok).toBe(false);
    if (!resCrossHeld.ok) expect(resCrossHeld.reason).toBe('cross_margin_held');
  });

  it('7. preflight: the demo venue\'s wallet is not checked', async () => {
    const fakeClient = createFakeClient();
    (fakeClient.reads.account as ReturnType<typeof vi.fn>).mockResolvedValue({
      canTrade: true,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 5000,
    });

    const res = await runLivePreflight({
      venue: 'demo',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['BTCUSDT'],
      reads: fakeClient.reads,
      writes: fakeClient.writes,
      syncClock: fakeClient.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(res).toEqual({ ok: true });
  });

  it('8. preflight: a flat coin on cross margin is set to isolated only when enabled, and a coin the venue reports nothing for is skipped', async () => {
    // Enabled: setIsolatedMargin called once
    const clientEnabled = createFakeClient();
    (clientEnabled.reads.symbolConfig as ReturnType<typeof vi.fn>).mockResolvedValue({
      symbol: 'ETHUSDT',
      marginType: 'CROSSED',
      leverage: 1,
      maxNotionalValue: null,
    });
    const resEnabled = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['ETHUSDT'],
      reads: clientEnabled.reads,
      writes: clientEnabled.writes,
      syncClock: clientEnabled.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resEnabled).toEqual({ ok: true });
    expect(clientEnabled.writes.setIsolatedMargin).toHaveBeenCalledWith('ETHUSDT');
    expect(clientEnabled.writes.setIsolatedMargin).toHaveBeenCalledTimes(1);

    // Dry run: not called, preflight-cross-margin logged, passes
    const clientDryRun = createFakeClient();
    const logSpy = vi.fn();
    (clientDryRun.reads.symbolConfig as ReturnType<typeof vi.fn>).mockResolvedValue({
      symbol: 'ETHUSDT',
      marginType: 'CROSSED',
      leverage: 1,
      maxNotionalValue: null,
    });
    const resDry = await runLivePreflight({
      venue: 'live',
      enabled: false,
      maxWalletUsdt: 150,
      symbols: ['ETHUSDT'],
      reads: clientDryRun.reads,
      writes: clientDryRun.writes,
      syncClock: clientDryRun.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: logSpy,
      shouldStop: () => false,
    });
    expect(resDry).toEqual({ ok: true });
    expect(clientDryRun.writes.setIsolatedMargin).not.toHaveBeenCalled();
    expect(logSpy).toHaveBeenCalledWith('preflight-cross-margin', { symbol: 'ETHUSDT' });

    // A null config: skipped, no call
    const clientNullCfg = createFakeClient();
    (clientNullCfg.reads.symbolConfig as ReturnType<typeof vi.fn>).mockResolvedValue(null);
    const resNull = await runLivePreflight({
      venue: 'live',
      enabled: true,
      maxWalletUsdt: 150,
      symbols: ['ETHUSDT'],
      reads: clientNullCfg.reads,
      writes: clientNullCfg.writes,
      syncClock: clientNullCfg.syncClock,
      otherVenueActive: vi.fn().mockResolvedValue(0),
      log: vi.fn(),
      shouldStop: () => false,
    });
    expect(resNull).toEqual({ ok: true });
    expect(clientNullCfg.writes.setIsolatedMargin).not.toHaveBeenCalled();
  });

  it('9. no venue: the service idles with no database, no client and no heartbeat', async () => {
    const h = buildHarness({ venue: null });
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(100);

    expect(h.deps.connect).not.toHaveBeenCalled();
    expect(h.deps.makeClient).not.toHaveBeenCalled();
    expect(h.deps.heartbeat).not.toHaveBeenCalled();
    expect(h.logs.some((l) => l.event === 'no-venue')).toBe(true);

    h.stop();
    await vi.advanceTimersByTimeAsync(0);
    const code = await p;
    expect(code).toBe(0);
  });

  it('10. indexes that cannot be built or read back end the service before any pass', async () => {
    const h = buildHarness(
      {},
      {
        ensureAndAssertIndexes: vi.fn().mockRejectedValue(new Error('Index assertion failed')),
      }
    );
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    const code = await p;
    expect(code).toBe(1);
    expect(h.logs.some((l) => l.event === 'indexes-failed')).toBe(true);
    expect(h.deps.makeClient).not.toHaveBeenCalled();
    expect(h.deps.makePass).not.toHaveBeenCalled();
    expect(h.passCalls).toBe(0);
    expect(h.deps.disconnect).toHaveBeenCalled();
  });

  it('11. both key pairs present ends the service, and no key idles without a heartbeat', async () => {
    // Both key pairs present -> VenueConfigError -> exit 1, client-config-error logged
    const hBothKeys = buildHarness(
      {},
      {
        makeClient: vi.fn().mockImplementation(() => {
          throw new VenueConfigError('both venue key pairs are present');
        }),
      }
    );
    const pBoth = runLiveService(hBothKeys.env, hBothKeys.deps);
    await vi.advanceTimersByTimeAsync(0);
    const codeBoth = await pBoth;
    expect(codeBoth).toBe(1);
    expect(
      hBothKeys.logs.some(
        (l) => l.event === 'client-config-error' && l.error === 'both venue key pairs are present'
      )
    ).toBe(true);
    expect(hBothKeys.deps.disconnect).toHaveBeenCalled();

    // No key -> returns null -> no-keys logged, no heartbeat, no pass, idles
    const hNoKeys = buildHarness(
      {},
      {
        makeClient: vi.fn().mockReturnValue(null),
      }
    );
    const pNoKeys = runLiveService(hNoKeys.env, hNoKeys.deps);
    await vi.advanceTimersByTimeAsync(100);

    expect(hNoKeys.logs.some((l) => l.event === 'no-keys')).toBe(true);
    expect(hNoKeys.deps.heartbeat).not.toHaveBeenCalled();
    expect(hNoKeys.deps.makePass).not.toHaveBeenCalled();

    hNoKeys.stop();
    await vi.advanceTimersByTimeAsync(0);
    const codeNoKeys = await pNoKeys;
    expect(codeNoKeys).toBe(0);
  });

  it('12. a fresh lease of another instance holds the start, and a stale one does not', async () => {
    // Part A: fresh lease 29_999 ms old -> lease-held logged, no preflight call, no pass
    const now = Date.now();
    const hFresh = buildHarness(
      {},
      {
        getState: vi.fn().mockResolvedValue({
          ...defaultLiveState('live'),
          instanceId: 'other-instance-id',
          heartbeatAt: now - (LEASE_FRESH_MS - 1),
        }),
      }
    );
    const pFresh = runLiveService(hFresh.env, hFresh.deps);
    await vi.advanceTimersByTimeAsync(0);

    expect(
      hFresh.logs.some((l) => l.event === 'lease-held' && l.by === 'other-instance-id')
    ).toBe(true);
    expect(hFresh.fakeClient.reads.account).not.toHaveBeenCalled();
    expect(hFresh.passCalls).toBe(0);

    hFresh.stop();
    await vi.advanceTimersByTimeAsync(10_000);
    await pFresh;

    // Part B: stale lease 30_000 ms old -> goes on to preflight and pass
    const hStale = buildHarness(
      {},
      {
        getState: vi.fn().mockResolvedValue({
          ...defaultLiveState('live'),
          instanceId: 'other-instance-id',
          heartbeatAt: now - LEASE_FRESH_MS,
        }),
      }
    );
    const pStale = runLiveService(hStale.env, hStale.deps);
    await vi.advanceTimersByTimeAsync(0);

    expect(hStale.fakeClient.reads.account).toHaveBeenCalled();
    expect(hStale.deps.makePass).toHaveBeenCalled();

    hStale.stop();
    await vi.advanceTimersByTimeAsync(2000);
    await pStale;
  });

  it('13. no heartbeat and no pass while the preflight fails, and both start once it passes', async () => {
    let syncCallCount = 0;
    const client = createFakeClient();
    (client.syncClock as ReturnType<typeof vi.fn>).mockImplementation(async () => {
      syncCallCount++;
      if (syncCallCount <= 2) {
        return 1500; // fails clock check (> 1000)
      }
      return 0; // passes on 3rd attempt
    });

    const h = buildHarness({}, {}, client);
    const p = runLiveService(h.env, h.deps);

    // Initial preflight check fails
    await vi.advanceTimersByTimeAsync(0);
    expect(
      h.logs.filter((l) => l.event === 'preflight-failed' && l.reason === 'clock').length
    ).toBe(1);
    expect(h.heartbeatCalls.length).toBe(0);
    expect(h.passCalls).toBe(0);

    // After 30s: 2nd preflight attempt fails
    await vi.advanceTimersByTimeAsync(30_000);
    expect(
      h.logs.filter((l) => l.event === 'preflight-failed' && l.reason === 'clock').length
    ).toBe(2);
    expect(h.heartbeatCalls.length).toBe(0);
    expect(h.passCalls).toBe(0);

    // After another 30s: 3rd preflight attempt passes!
    await vi.advanceTimersByTimeAsync(30_000);
    expect(h.heartbeatCalls.length).toBeGreaterThanOrEqual(1);

    // Pass starts on beat
    await vi.advanceTimersByTimeAsync(h.env.tickMs);
    expect(h.passCalls).toBeGreaterThanOrEqual(1);

    h.stop();
    await vi.advanceTimersByTimeAsync(0);
    await p;
  });

  it('14. the pass runs on the beat, one at a time, with one rising clock shared by the client and the pass', async () => {
    const h = buildHarness({ tickMs: 2000 });
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    expect(h.makeClientCalls.length).toBe(1);
    expect(h.makePassCalls.length).toBe(1);
    // The venue client gets the RAW clock (it must see a step of the system clock to measure its
    // offset anew). The pass gets the rising clock, which the venue adapter shares with it.
    expect(h.makeClientCalls[0].now).toBe(h.deps.now);
    expect(h.makePassCalls[0].now).not.toBe(h.deps.now);
    const a = h.makePassCalls[0].now();
    const b = h.makePassCalls[0].now();
    expect(b).toBeGreaterThan(a);

    // 3 beats run 3 passes
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(1);
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(2);
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(3);

    // A pass that has not resolved makes the next beat skip
    let resolvePass: () => void = () => {};
    h.setPassImpl(
      () =>
        new Promise((resolve) => {
          resolvePass = () =>
            resolve({
              ok: true,
              active: 0,
              planned: 0,
              skipped: 0,
              results: 0,
              findings: [],
              naked: [],
              flatten: null,
            });
        })
    );

    // Next beat starts hanging pass
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(4);

    // Another beat while pass is still in flight: pass is NOT called again
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(4);

    // Reset pass implementation to resolve immediately for future passes
    h.setPassImpl(async () => ({
      ok: true,
      active: 0,
      planned: 0,
      skipped: 0,
      results: 0,
      findings: [],
      naked: [],
      flatten: null,
    }));

    // Resolve pass
    resolvePass();
    await vi.advanceTimersByTimeAsync(0);

    // After resolving, next beat calls pass
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(5);

    h.stop();
    await vi.advanceTimersByTimeAsync(0);
    await p;
  });

  it('15. the heartbeat is written every heartbeatEveryMs, also after a pass that could not read the venue', async () => {
    const h = buildHarness({ tickMs: 2000 });
    // Pass reports ok: false
    h.setPassImpl(async () => ({
      ok: false,
      active: 0,
      planned: 0,
      skipped: 0,
      results: 0,
      findings: [],
      naked: [],
      flatten: null,
    }));

    (h.fakeClient.clockOffsetMs as ReturnType<typeof vi.fn>).mockReturnValue(42);

    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    // First heartbeat written at step 8
    expect(h.heartbeatCalls.length).toBe(1);
    expect(h.heartbeatCalls[0]).toEqual({
      venue: 'live',
      instanceId: 'instance-test-1',
      now: expect.any(Number),
      enabled: false,
      clockOffsetMs: 42,
    });

    // Advance 10s (heartbeatEveryMs = 10_000)
    await vi.advanceTimersByTimeAsync(10_000);
    expect(h.heartbeatCalls.length).toBe(2);
    expect(h.heartbeatCalls[1]).toEqual({
      venue: 'live',
      instanceId: 'instance-test-1',
      now: expect.any(Number),
      enabled: false,
      clockOffsetMs: 42,
    });

    // Advance another 10s
    await vi.advanceTimersByTimeAsync(10_000);
    expect(h.heartbeatCalls.length).toBe(3);

    h.stop();
    await vi.advanceTimersByTimeAsync(0);
    await p;
  });

  it('16. losing the lease stops the service before another pass', async () => {
    let tickCount = 0;
    const h = buildHarness(
      { tickMs: 2000 },
      {
        getState: vi.fn().mockImplementation(async (venue) => {
          if (tickCount >= 2) {
            return {
              ...defaultLiveState(venue),
              instanceId: 'new-master-instance',
              heartbeatAt: Date.now(),
            };
          }
          return defaultLiveState(venue);
        }),
      }
    );

    h.setPassImpl(async () => {
      tickCount++;
      return {
        ok: true,
        active: 0,
        planned: 0,
        skipped: 0,
        results: 0,
        findings: [],
        naked: [],
        flatten: null,
      };
    });

    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    // Pass 1
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(1);

    // Pass 2
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(2);

    // Pass 3 check: lease is lost to new-master-instance
    await vi.advanceTimersByTimeAsync(2000);
    const code = await p;
    expect(code).toBe(1);
    expect(
      h.logs.some((l) => l.event === 'lease-lost' && l.by === 'new-master-instance')
    ).toBe(true);
    expect(h.passCalls).toBe(2);
    expect(h.deps.disconnect).toHaveBeenCalled();
  });

  it('17. a ban halts the follower once per ban', async () => {
    let pauseState: { reason: 'rate_limit' | 'banned'; until: number } | null = null;
    const client = createFakeClient();
    (client.pause as ReturnType<typeof vi.fn>).mockImplementation(() => pauseState);

    const h = buildHarness({ tickMs: 2000 }, {}, client);
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    // 1. rate_limit pause halts nothing
    pauseState = { reason: 'rate_limit', until: 5000 };
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.deps.halt).not.toHaveBeenCalled();

    // 2. banned pause halts once
    pauseState = { reason: 'banned', until: 50_000 };
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.deps.halt).toHaveBeenCalledTimes(1);
    expect(h.deps.halt).toHaveBeenCalledWith({
      venue: 'live',
      reason: 'rate_banned',
      now: expect.any(Number),
    });
    expect(
      h.logs.filter((l) => l.event === 'rate-banned' && l.until === 50_000).length
    ).toBe(1);

    // Next two beats with same ban pause: halt not called again
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.deps.halt).toHaveBeenCalledTimes(1);
    expect(
      h.logs.filter((l) => l.event === 'rate-banned' && l.until === 50_000).length
    ).toBe(1);

    h.stop();
    await vi.advanceTimersByTimeAsync(0);
    await p;
  });

  it('18. a pass that throws is logged and the next beat runs', async () => {
    let throwCount = 0;
    const h = buildHarness({ tickMs: 2000 });
    h.setPassImpl(async () => {
      throwCount++;
      throw new Error('transient venue network error');
    });

    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    // Beat 1: throws, logged as tick-error
    await vi.advanceTimersByTimeAsync(2000);
    expect(throwCount).toBe(1);
    expect(
      h.logs.filter(
        (l) => l.event === 'tick-error' && l.error === 'transient venue network error'
      ).length
    ).toBe(1);

    // Beat 2: throws same error, throttled (not logged again within 1 minute)
    await vi.advanceTimersByTimeAsync(2000);
    expect(throwCount).toBe(2);
    expect(
      h.logs.filter(
        (l) => l.event === 'tick-error' && l.error === 'transient venue network error'
      ).length
    ).toBe(1);

    h.stop();
    await vi.advanceTimersByTimeAsync(0);
    await p;
  });

  it('19. a stuck pass ends the process with code 1 after TICK_STUCK_MS', async () => {
    let monoOffset = 0;
    const h = buildHarness(
      { tickMs: 2000 },
      {
        monotonicMs: () => Date.now() + monoOffset,
      }
    );

    // Pass hangs indefinitely
    h.setPassImpl(() => new Promise(() => {}));

    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    // First beat starts the hanging pass
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(1);

    // Advance time past TICK_STUCK_MS
    monoOffset = TICK_STUCK_MS + 1000;
    await vi.advanceTimersByTimeAsync(2000);

    const code = await p;
    expect(code).toBe(1);
    expect(h.logs.some((l) => l.event === 'tick-stuck')).toBe(true);
    expect(h.deps.disconnect).toHaveBeenCalled();
  });

  it('20. a stop waits for the pass in flight and ends with 0', async () => {
    let resolvePass: () => void = () => {};
    const h = buildHarness({ tickMs: 2000 });
    h.setPassImpl(
      () =>
        new Promise((resolve) => {
          resolvePass = () =>
            resolve({
              ok: true,
              active: 0,
              planned: 0,
              skipped: 0,
              results: 0,
              findings: [],
              naked: [],
              flatten: null,
            });
        })
    );

    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    // Beat starts pass
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(1);

    // Stop requested while pass is running
    h.stop();
    expect(h.logs.some((l) => l.event === 'stopping')).toBe(true);

    // Pass finishes
    resolvePass();
    await vi.advanceTimersByTimeAsync(0);

    const code = await p;
    expect(code).toBe(0);
    expect(h.deps.disconnect).toHaveBeenCalled();
  });

  it('21. the wiring line shows how the process was built', async () => {
    const h = buildHarness({
      venue: 'live',
      enabled: true,
      tickMs: 2000,
      balanceCap: 100,
    });
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    const timingLog = h.logs.find((l) => l.event === 'send-timing');
    expect(timingLog).toBeDefined();
    expect(timingLog).toMatchObject({
      event: 'send-timing',
      risingClock: true,
      sharedClock: true,
      venue: 'live',
      enabled: true,
      writesEnabled: true,
    });

    h.stop();
    await vi.advanceTimersByTimeAsync(0);
    await p;
  });

  it('22. no log line carries a key', async () => {
    const h = buildHarness(
      { venue: 'live', enabled: true },
      {
        makeClient: vi.fn().mockImplementation(() => {
          return createFakeClient();
        }),
      }
    );

    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);

    // Verify all logged lines
    for (const logLine of h.logs) {
      const serialized = JSON.stringify(logLine);
      expect(serialized).not.toContain(FAKE_API_KEY);
      expect(serialized).not.toContain(FAKE_API_SECRET);
    }

    h.stop();
    await vi.advanceTimersByTimeAsync(0);
    await p;

    // And readLiveEnv given extra unknown variables returns an object with exactly its five fields
    const parsed = readLiveEnv({
      EXTRA_UNKNOWN_VAR: 'some_val',
      ANOTHER_SECRET: 'secret_123',
    });
    const keys = Object.keys(parsed).sort();
    expect(keys).toEqual(['balanceCap', 'enabled', 'maxWalletUsdt', 'tickMs', 'venue']);
  });

  // ---- Added by the reviewer. ----

  it('23. reviewer: a state row that cannot be read is not a free lease: that beat runs no pass, and the next one does', async () => {
    let fail = false;
    const h = buildHarness(
      { tickMs: 2000 },
      {
        getState: vi.fn().mockImplementation(async (venue: LiveVenue) => {
          if (fail) throw new Error('database gone');
          return defaultLiveState(venue);
        }),
      }
    );
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(1);

    fail = true;
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(1);
    expect(h.logs.filter((l) => l.event === 'state-unreadable')).toHaveLength(1);
    expect(h.logs.some((l) => l.event === 'lease-lost')).toBe(false);

    fail = false;
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(2);

    h.stop();
    expect(await p).toBe(0);
  });

  it('24. reviewer: the lease is asked again after the preflight, so an instance that started meanwhile is not run over', async () => {
    let other: { instanceId: string; heartbeatAt: number } | null = null;
    let active = 1;
    const h = buildHarness(
      { tickMs: 2000 },
      {
        getState: vi.fn().mockImplementation(async (venue: LiveVenue) => ({
          ...defaultLiveState(venue),
          ...(other ?? {}),
        })),
        // The preflight fails once (the other venue still has a trade), then passes.
        countActiveTrades: vi.fn().mockImplementation(async () => active),
      }
    );
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);
    expect(h.logs.filter((l) => l.event === 'preflight-failed')).toHaveLength(1);
    expect(h.logs.some((l) => l.event === 'lease-held')).toBe(false);

    // While this instance waits for its preflight, another one takes the lease.
    other = { instanceId: 'other-instance', heartbeatAt: Date.now() + 29_000 };
    active = 0;
    await vi.advanceTimersByTimeAsync(30_000);
    expect(h.logs.some((l) => l.event === 'lease-held' && l.by === 'other-instance')).toBe(true);
    expect(h.heartbeatCalls).toHaveLength(0);
    expect(h.passCalls).toBe(0);
    expect(h.logs.some((l) => l.event === 'send-timing')).toBe(false);

    // Its heartbeat goes stale: this instance starts.
    await vi.advanceTimersByTimeAsync(40_000);
    expect(h.heartbeatCalls.length).toBeGreaterThanOrEqual(1);
    expect(h.heartbeatCalls[0].instanceId).toBe('instance-test-1');
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBeGreaterThanOrEqual(1);

    h.stop();
    expect(await p).toBe(0);
  });

  it('25. reviewer: a clock that runs behind by more than a second fails the preflight like one that runs ahead', async () => {
    const base = {
      venue: 'demo' as const,
      enabled: false,
      maxWalletUsdt: 150,
      symbols: [] as string[],
      reads: {
        account: async () => ({ canTrade: true, feeTier: 0, feeBurn: false, multiAssetsMargin: false, totalWalletBalance: 100, totalMarginBalance: 100, availableBalance: 100 }),
        isOneWayMode: async () => true,
        symbolConfig: async () => null,
        openPositions: async () => [],
      },
      writes: { setIsolatedMargin: async () => 'unchanged' as const },
      otherVenueActive: async () => 0,
      log: () => {},
      shouldStop: () => false,
    };
    expect(await runLivePreflight({ ...base, syncClock: async () => -1001 })).toMatchObject({ ok: false, reason: 'clock' });
    expect(await runLivePreflight({ ...base, syncClock: async () => -1000 })).toEqual({ ok: true });
    expect(await runLivePreflight({ ...base, syncClock: async () => 1000 })).toEqual({ ok: true });
  });

  it('26. reviewer: the lease is held for less than LEASE_FRESH_MS, the service does not wait for its own lease, and the preflight asks about the OTHER venue', async () => {
    // A heartbeat exactly LEASE_FRESH_MS old is stale.
    const stale = buildHarness(
      { venue: 'live', tickMs: 2000 },
      {
        getState: vi.fn().mockImplementation(async (venue: LiveVenue) => ({
          ...defaultLiveState(venue),
          instanceId: 'other-instance',
          heartbeatAt: Date.now() - 30_000,
        })),
      }
    );
    const p1 = runLiveService(stale.env, stale.deps);
    await vi.advanceTimersByTimeAsync(0);
    expect(stale.logs.some((l) => l.event === 'lease-held' || l.event === 'lease-lost')).toBe(false);
    expect(stale.heartbeatCalls.length).toBe(1);
    expect(stale.deps.countActiveTrades).toHaveBeenCalledWith('demo');
    expect(stale.deps.countActiveTrades).not.toHaveBeenCalledWith('live');
    stale.stop();
    await p1;

    // Its own fresh lease does not hold it.
    const own = buildHarness(
      { venue: 'demo', tickMs: 2000 },
      {
        getState: vi.fn().mockImplementation(async (venue: LiveVenue) => ({
          ...defaultLiveState(venue),
          instanceId: 'instance-test-1',
          heartbeatAt: Date.now(),
        })),
      }
    );
    const p2 = runLiveService(own.env, own.deps);
    await vi.advanceTimersByTimeAsync(0);
    expect(own.logs.some((l) => l.event === 'lease-held')).toBe(false);
    await vi.advanceTimersByTimeAsync(2000);
    expect(own.passCalls).toBe(1);
    expect(own.deps.countActiveTrades).toHaveBeenCalledWith('live');
    own.stop();
    await p2;
  });

  it('27. reviewer: the heartbeat has its own timer, so a pass that takes longer than the lease stays fresh does not let the lease go stale', async () => {
    const h = buildHarness({ tickMs: 2000 });
    // A pass that takes 45 s.
    h.setPassImpl(
      () =>
        new Promise<TickReport>((resolve) => {
          setTimeout(() => resolve({ ok: true, active: 0, planned: 0, skipped: 0, results: 0, findings: [], naked: [], flatten: null }), 45_000);
        })
    );
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);
    expect(h.heartbeatCalls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(2000);
    expect(h.passCalls).toBe(1);
    await vi.advanceTimersByTimeAsync(40_000);
    // Still inside the one long pass, and four more heartbeats were written, 10 s apart.
    expect(h.passCalls).toBe(1);
    expect(h.heartbeatCalls.length).toBe(5);
    const times = h.heartbeatCalls.map((c) => c.now);
    for (let i = 1; i < times.length; i++) {
      expect(times[i] - times[i - 1]).toBeLessThanOrEqual(10_000);
    }
    h.stop();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(await p).toBe(0);
    const after = h.heartbeatCalls.length;
    await vi.advanceTimersByTimeAsync(30_000);
    expect(h.heartbeatCalls.length).toBe(after);
  });

  it('28. reviewer: the heartbeat timer writes nothing once another instance holds the lease', async () => {
    let other: { instanceId: string; heartbeatAt: number } | null = null;
    const h = buildHarness(
      { tickMs: 10_000 },
      {
        getState: vi.fn().mockImplementation(async (venue: LiveVenue) => ({ ...defaultLiveState(venue), ...(other ?? {}) })),
      }
    );
    const p = runLiveService(h.env, h.deps);
    await vi.advanceTimersByTimeAsync(0);
    expect(h.heartbeatCalls).toHaveLength(1);
    other = { instanceId: 'other-instance', heartbeatAt: Date.now() + 9_000 };
    await vi.advanceTimersByTimeAsync(10_000);
    expect(h.heartbeatCalls).toHaveLength(1);
    expect(await p).toBe(1);
    expect(h.logs.some((l) => l.event === 'lease-lost')).toBe(true);
  });
});
