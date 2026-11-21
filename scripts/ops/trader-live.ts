/**
 * Trader live follower service: long-running process around followerTick.
 *
 * This process connects to MongoDB, reads venue symbol filters and brackets,
 * runs account preflight checks, holds a distributed lease and ticks once per interval.
 *
 * It is the process that USES the Binance API key for demo or live trading.
 *
 * Started with:
 *   node_modules/.bin/tsx scripts/ops/trader-live.ts
 *
 * Environment variables:
 *   MONGODB_URI                   required, database connection string
 *   TRADER_LIVE_VENUE             'demo' or 'live', unset idles
 *   TRADER_LIVE_ENABLED           exactly 'true' to enable writes, anything else is dry run
 *   TRADER_LIVE_TICK_MS           default 2000, whole number 500 to 10000
 *   TRADER_LIVE_BALANCE_CAP       default 100, number above 0 and at most 100
 *   TRADER_LIVE_MAX_WALLET_USDT   default 150, number above 0 and at most 100000
 */

import { randomUUID } from 'node:crypto';
import mongoose from 'mongoose';
import { connectDB } from '@/lib/mongodb';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { ENGINE_VERSION } from '@/lib/trader/version';
import { VenueTransport } from '@/lib/execution/binance-venue-core';
import { VenueReads } from '@/lib/execution/binance-venue-reads';
import { VenueWrites } from '@/lib/execution/binance-venue-writes';
import { followerTick, type TickReport } from '@/lib/trader/live/follower';
import { newFollowerMemory, type FollowerDeps } from '@/lib/trader/live/follower-common';
import {
  firstBracket,
  paperPort,
  storePort,
  venuePort,
  type VenueReadsLike,
  type VenueWritesLike,
} from '@/lib/trader/live/adapters';
import type { MarketPort } from '@/lib/trader/live/ports';
import {
  LIVE_CALLER,
  LIVE_CONFIG_DEFAULTS,
  type LiveConfig,
  type LiveHaltReason,
  type LiveState,
  type LiveVenue,
} from '@/lib/trader/live/types';
import {
  assertLiveSizingConfig,
  LIVE_BALANCE_CAP_CEILING,
  LIVE_SIZING_DEFAULTS,
  type LiveSizingConfig,
} from '@/lib/trader/live/sizing';
import { TRADE_CONFIG_DEFAULTS, type TradeConfig } from '@/lib/trader/live/trade-common';
import {
  assertLiveTradeIndexes,
  ensureLiveTradeIndexes,
  listActiveLiveTrades,
} from '@/lib/trader/live/trade-store';
import {
  assertLiveOrderIndexes,
  ensureLiveOrderIndexes,
} from '@/lib/trader/live/order-store';
import {
  assertLiveStateIndexes,
  ensureLiveStateIndexes,
  getLiveState,
  haltLive,
  liveHeartbeat,
} from '@/lib/trader/live/state-store';
import { appendAudit } from '@/lib/trader/store';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { LiveBracket } from '@/lib/trader/live/plan';

export interface LiveEnv {
  /** TRADER_LIVE_VENUE: exactly 'demo' or 'live'. Unset or empty: null (the service idles). Any other value throws a RangeError naming the variable. */
  venue: LiveVenue | null;
  /** True only when TRADER_LIVE_ENABLED is exactly the string 'true'. Anything else is a dry run. */
  enabled: boolean;
  /** TRADER_LIVE_TICK_MS, a whole number from 500 to 10000, default 2000. Anything else throws a RangeError naming the variable. */
  tickMs: number;
  /** TRADER_LIVE_BALANCE_CAP, a number above 0 and at most LIVE_BALANCE_CAP_CEILING, default LIVE_BALANCE_CAP_CEILING. Anything else throws a RangeError naming the variable. */
  balanceCap: number;
  /** TRADER_LIVE_MAX_WALLET_USDT, a number above 0 and at most 100000, default 150. Anything else throws a RangeError naming the variable. */
  maxWalletUsdt: number;
}

export function readLiveEnv(env: Record<string, string | undefined> = process.env): LiveEnv {
  const rawVenue = env.TRADER_LIVE_VENUE;
  let venue: LiveVenue | null = null;
  if (rawVenue === undefined || rawVenue === '') {
    venue = null;
  } else if (rawVenue === 'demo' || rawVenue === 'live') {
    venue = rawVenue;
  } else {
    throw new RangeError('Invalid TRADER_LIVE_VENUE');
  }

  const enabled = env.TRADER_LIVE_ENABLED === 'true';

  const rawTick = env.TRADER_LIVE_TICK_MS;
  let tickMs = 2000;
  if (rawTick !== undefined && rawTick !== '') {
    if (!/^\d+$/.test(rawTick)) {
      throw new RangeError('Invalid TRADER_LIVE_TICK_MS');
    }
    const val = Number(rawTick);
    if (val < 500 || val > 10000) {
      throw new RangeError('Invalid TRADER_LIVE_TICK_MS');
    }
    tickMs = val;
  }

  const rawCap = env.TRADER_LIVE_BALANCE_CAP;
  let balanceCap = LIVE_BALANCE_CAP_CEILING;
  if (rawCap !== undefined && rawCap !== '') {
    if (!/^\d+(\.\d+)?$/.test(rawCap)) {
      throw new RangeError('Invalid TRADER_LIVE_BALANCE_CAP');
    }
    const val = Number(rawCap);
    if (!Number.isFinite(val) || val <= 0 || val > LIVE_BALANCE_CAP_CEILING) {
      throw new RangeError('Invalid TRADER_LIVE_BALANCE_CAP');
    }
    balanceCap = val;
  }

  const rawWallet = env.TRADER_LIVE_MAX_WALLET_USDT;
  let maxWalletUsdt = 150;
  if (rawWallet !== undefined && rawWallet !== '') {
    if (!/^\d+(\.\d+)?$/.test(rawWallet)) {
      throw new RangeError('Invalid TRADER_LIVE_MAX_WALLET_USDT');
    }
    const val = Number(rawWallet);
    if (!Number.isFinite(val) || val <= 0 || val > 100000) {
      throw new RangeError('Invalid TRADER_LIVE_MAX_WALLET_USDT');
    }
    maxWalletUsdt = val;
  }

  return { venue, enabled, tickMs, balanceCap, maxWalletUsdt };
}

/** Every switch that decides what this process may do, derived in ONE place. */
export function liveWiring(env: LiveEnv): {
  /** The venue client refuses every write unless this is true. */
  transportOptions: { writesEnabled: boolean };
  /** The pass sends nothing that adds exposure unless this is true. */
  enabled: boolean;
  live: LiveConfig;
  sizing: LiveSizingConfig;
  config: TradeConfig;
} {
  const on = env.enabled === true;
  const live: LiveConfig = {
    ...LIVE_CONFIG_DEFAULTS,
    allowedSymbols: [...SIGNAL_SYMBOLS],
    heartbeatEveryMs: 10_000,
  };
  const sizing: LiveSizingConfig = {
    ...LIVE_SIZING_DEFAULTS,
    balanceCap: env.balanceCap,
  };
  assertLiveSizingConfig(sizing);
  const config: TradeConfig = {
    ...TRADE_CONFIG_DEFAULTS,
  };

  return {
    transportOptions: { writesEnabled: on },
    enabled: on,
    live,
    sizing,
    config,
  };
}

export function risingClock(now: () => number): () => number {
  let last = -Infinity;
  return () => {
    const cur = now();
    const next = cur > last ? cur : last + 1;
    last = next;
    return next;
  };
}

export const LEASE_FRESH_MS = 30_000;
export const TICK_STUCK_MS = 120_000;

export type PreflightResult = { ok: true } | { ok: false; reason: string; detail: string };

export async function runLivePreflight(parts: {
  venue: LiveVenue;
  enabled: boolean;
  maxWalletUsdt: number;
  symbols: readonly string[];
  reads: Pick<VenueReads, 'account' | 'isOneWayMode' | 'symbolConfig' | 'openPositions'>;
  writes: Pick<VenueWrites, 'setIsolatedMargin'>;
  syncClock(): Promise<number>;
  otherVenueActive(): Promise<number>;
  log: (event: string, data?: Record<string, unknown>) => void;
  shouldStop(): boolean;
}): Promise<PreflightResult> {
  // 1. otherVenueActive() above 0: other_venue_active
  try {
    const active = await parts.otherVenueActive();
    if (active > 0) {
      return {
        ok: false,
        reason: 'other_venue_active',
        detail: 'Other venue has active trades',
      };
    }
  } catch (err) {
    return {
      ok: false,
      reason: 'other_venue_active',
      detail: (err instanceof Error ? err.message : String(err)).slice(0, 300),
    };
  }

  // 2. syncClock(): absolute offset above 1000 ms, or throw: clock
  try {
    const offset = await parts.syncClock();
    if (Math.abs(offset) > 1000) {
      return {
        ok: false,
        reason: 'clock',
        detail: `Clock offset ${offset} ms exceeds 1000 ms limit`,
      };
    }
  } catch (err) {
    return {
      ok: false,
      reason: 'clock',
      detail: (err instanceof Error ? err.message : String(err)).slice(0, 300),
    };
  }

  // 3. account()
  let acc: Awaited<ReturnType<typeof parts.reads.account>>;
  try {
    acc = await parts.reads.account();
  } catch (err) {
    return {
      ok: false,
      reason: 'cannot_trade',
      detail: (err instanceof Error ? err.message : String(err)).slice(0, 300),
    };
  }

  if (acc.canTrade !== true) {
    return {
      ok: false,
      reason: 'cannot_trade',
      detail: 'Account canTrade is not true',
    };
  }
  if (acc.multiAssetsMargin !== false) {
    return {
      ok: false,
      reason: 'multi_asset_mode',
      detail: 'Account multiAssetsMargin is not false',
    };
  }
  if (acc.feeBurn !== false) {
    return {
      ok: false,
      reason: 'fee_burn',
      detail: 'Account feeBurn is not false',
    };
  }

  // 4. Only for venue === 'live': totalWalletBalance
  if (parts.venue === 'live') {
    if (
      typeof acc.totalWalletBalance !== 'number' ||
      !Number.isFinite(acc.totalWalletBalance) ||
      acc.totalWalletBalance > parts.maxWalletUsdt
    ) {
      return {
        ok: false,
        reason: 'wallet_too_large',
        detail: `Wallet balance exceeds maxWalletUsdt of ${parts.maxWalletUsdt}`,
      };
    }
  }

  // 5. isOneWayMode() !== true: hedge_mode
  try {
    const oneWay = await parts.reads.isOneWayMode();
    if (oneWay !== true) {
      return {
        ok: false,
        reason: 'hedge_mode',
        detail: 'One-way mode is not enabled',
      };
    }
  } catch (err) {
    return {
      ok: false,
      reason: 'hedge_mode',
      detail: (err instanceof Error ? err.message : String(err)).slice(0, 300),
    };
  }

  // 6. Margin mode
  let positions: Array<{ symbol: string }>;
  try {
    positions = await parts.reads.openPositions();
  } catch (err) {
    return {
      ok: false,
      reason: 'margin_mode',
      detail: (err instanceof Error ? err.message : String(err)).slice(0, 300),
    };
  }
  const held = new Set(positions.map((p) => p.symbol));

  for (const symbol of parts.symbols) {
    if (parts.shouldStop()) {
      return {
        ok: false,
        reason: 'stopped',
        detail: 'Preflight stopped',
      };
    }
    let cfg: { symbol: string; marginType: string } | null;
    try {
      cfg = await parts.reads.symbolConfig(symbol);
    } catch (err) {
      return {
        ok: false,
        reason: 'margin_mode',
        detail: (err instanceof Error ? err.message : String(err)).slice(0, 300),
      };
    }
    if (cfg === null) {
      continue;
    }
    if (cfg.marginType === 'ISOLATED') {
      continue;
    }
    if (held.has(symbol)) {
      return {
        ok: false,
        reason: 'cross_margin_held',
        detail: `Symbol ${symbol} has open position on cross margin`,
      };
    }
    if (parts.enabled) {
      try {
        await parts.writes.setIsolatedMargin(symbol);
      } catch (err) {
        return {
          ok: false,
          reason: 'margin_mode',
          detail: (err instanceof Error ? err.message : String(err)).slice(0, 300),
        };
      }
    } else {
      parts.log('preflight-cross-margin', { symbol });
    }
  }

  return { ok: true };
}

export interface LiveClient {
  reads:
    | VenueReads
    | (VenueReadsLike &
        Pick<VenueReads, 'venueFilters' | 'leverageBrackets' | 'isOneWayMode' | 'account'>);
  writes: VenueWritesLike;
  syncClock(): Promise<number>;
  clockOffsetMs(): number | null;
  pause(): { reason: 'rate_limit' | 'banned'; until: number } | null;
}

export interface LiveServiceDeps {
  log: (event: string, data?: Record<string, unknown>) => void;
  connect(): Promise<void>;
  disconnect(): Promise<void>;
  /** Builds the indexes of the three stores AND reads them back. It throws when one is missing. */
  ensureAndAssertIndexes(): Promise<void>;
  /** Null when the venue's key pair is not configured. It throws VenueConfigError when both pairs are. */
  makeClient(venue: LiveVenue, options: { writesEnabled: boolean; now: () => number }): LiveClient | null;
  getState(venue: LiveVenue): Promise<LiveState>;
  heartbeat(q: {
    venue: LiveVenue;
    instanceId: string;
    now: number;
    enabled: boolean;
    clockOffsetMs: number | null;
  }): Promise<void>;
  halt(q: { venue: LiveVenue; reason: LiveHaltReason; now: number }): Promise<boolean>;
  countActiveTrades(venue: LiveVenue): Promise<number>;
  /** One pass. Built by the service from the client and the wiring (see productionDeps). */
  makePass(parts: {
    venue: LiveVenue;
    client: LiveClient;
    wiring: ReturnType<typeof liveWiring>;
    instanceId: string;
    now: () => number;
    market: MarketPort;
  }): () => Promise<TickReport>;
  now(): number;
  monotonicMs(): number;
  newInstanceId(): string;
  onStop(handler: () => void): void;
}

function withTimeout<T>(promise: Promise<T>, ms: number, what: string): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`${what} timed out after ${ms} ms`)), ms);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (err) => {
        clearTimeout(timer);
        reject(err);
      }
    );
  });
}

function makeLogger() {
  return (event: string, data?: Record<string, unknown>) => {
    try {
      const line = { ...(data ?? {}), t: Date.now(), event };
      process.stdout.write(`${JSON.stringify(line)}\n`);
    } catch {
      // A log line that cannot be written must never stop the loop
    }
  };
}

export async function runLiveService(env: LiveEnv, deps: LiveServiceDeps): Promise<number> {
  deps.log('starting', {
    venue: env.venue,
    enabled: env.enabled,
    tickMs: env.tickMs,
    balanceCap: env.balanceCap,
  });

  const stop = { requested: false };
  let sleepResolve: (() => void) | null = null;
  let sleepTimer: NodeJS.Timeout | null = null;
  let signalStop: () => void = () => {};
  const stopRequested = new Promise<void>((res) => {
    signalStop = res;
  });

  const sleepInterruptible = (ms: number): Promise<void> => {
    if (stop.requested) return Promise.resolve();
    return new Promise<void>((res) => {
      sleepResolve = res;
      sleepTimer = setTimeout(() => {
        sleepResolve = null;
        sleepTimer = null;
        res();
      }, ms);
    });
  };

  const wakeSleep = () => {
    if (sleepTimer) {
      clearTimeout(sleepTimer);
      sleepTimer = null;
    }
    if (sleepResolve) {
      const r = sleepResolve;
      sleepResolve = null;
      r();
    }
  };

  const onSignal = () => {
    if (stop.requested) return;
    stop.requested = true;
    deps.log('stopping');
    wakeSleep();
    signalStop();
  };
  deps.onStop(onSignal);

  // Step 2: env.venue === null idles
  if (env.venue === null) {
    deps.log('no-venue');
    while (!stop.requested) {
      await sleepInterruptible(30_000);
    }
    return 0;
  }

  // Step 3: connect and indexes
  try {
    await deps.connect();
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    deps.log('start-error', { error: msg });
    return 1;
  }

  try {
    await deps.ensureAndAssertIndexes();
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    deps.log('indexes-failed', { error: msg });
    await deps.disconnect().catch(() => {});
    return 1;
  }

  // Step 4: client
  const clock = risingClock(deps.now);
  const instanceId = deps.newInstanceId();
  const wiring = liveWiring(env);

  let client: LiveClient | null;
  try {
    // The venue client gets the RAW clock: it signs requests with it and must see a step of the
    // system clock to measure its offset to the venue anew. The rising clock is for the pass and
    // the venue adapter, which only compare times with each other.
    client = deps.makeClient(env.venue, {
      writesEnabled: wiring.transportOptions.writesEnabled,
      now: deps.now,
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    deps.log('client-config-error', { error: msg });
    await deps.disconnect().catch(() => {});
    return 1;
  }

  if (!client) {
    deps.log('no-keys');
    while (!stop.requested) {
      await sleepInterruptible(30_000);
    }
    await deps.disconnect().catch(() => {});
    return 0;
  }

  // Step 5: Filters and brackets
  let currentFilters: ReadonlyMap<string, ParsedVenueFilter> | null = null;
  let currentBrackets: ReadonlyMap<string, LiveBracket> | null = null;
  const noBracketLogged = new Set<string>();

  const fetchMarket = async (isInitial: boolean) => {
    const filters = await client!.reads.venueFilters();
    const brackets = new Map<string, LiveBracket>();
    for (const symbol of wiring.live.allowedSymbols) {
      const venueBrackets = await client!.reads.leverageBrackets(symbol);
      const bracket = firstBracket(venueBrackets);
      if (bracket) {
        brackets.set(symbol, bracket);
      } else if (isInitial && !noBracketLogged.has(symbol)) {
        noBracketLogged.add(symbol);
        deps.log('no-bracket', { symbol });
      }
    }
    return { filters, brackets };
  };

  while (!stop.requested) {
    try {
      const data = await fetchMarket(true);
      currentFilters = data.filters;
      currentBrackets = data.brackets;
      break;
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      deps.log('filters-failed', { error: msg });
      await sleepInterruptible(30_000);
    }
  }

  if (stop.requested || !currentFilters || !currentBrackets) {
    await deps.disconnect().catch(() => {});
    return 0;
  }

  let marketRefreshTimer: NodeJS.Timeout | null = null;
  marketRefreshTimer = setInterval(async () => {
    try {
      const data = await fetchMarket(false);
      currentFilters = data.filters;
      currentBrackets = data.brackets;
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      deps.log('market-refresh-failed', { error: msg });
    }
  }, 60 * 60 * 1000);
  marketRefreshTimer.unref?.();

  const market: MarketPort = {
    filterOf(symbol: string): ParsedVenueFilter | undefined {
      return currentFilters?.get(symbol);
    },
    bracketOf(symbol: string): LiveBracket | undefined {
      return currentBrackets?.get(symbol);
    },
  };

  // Step 6: Lease check. One follower runs at a time: while another instance's heartbeat is fresh
  // this one waits. It is asked twice, before the preflight and again right before the first
  // heartbeat, because a preflight that fails can take minutes.
  const venueName: LiveVenue = env.venue;
  /** True while ANOTHER instance's heartbeat is younger than LEASE_FRESH_MS. One rule for the start and for every beat. */
  const heldByOther = (state: LiveState): boolean =>
    state.instanceId !== null &&
    state.instanceId !== instanceId &&
    state.heartbeatAt !== null &&
    deps.now() - state.heartbeatAt < LEASE_FRESH_MS;
  const waitForLease = async (): Promise<void> => {
    while (!stop.requested) {
      const state = await deps.getState(venueName);
      if (heldByOther(state)) {
        deps.log('lease-held', { by: state.instanceId });
        await sleepInterruptible(10_000);
      } else {
        break;
      }
    }
  };
  await waitForLease();

  if (stop.requested) {
    if (marketRefreshTimer) clearInterval(marketRefreshTimer);
    await deps.disconnect().catch(() => {});
    return 0;
  }

  // Step 7: Preflight
  const otherVenue: LiveVenue = env.venue === 'demo' ? 'live' : 'demo';
  while (!stop.requested) {
    const preflightRes = await runLivePreflight({
      venue: env.venue,
      enabled: wiring.enabled,
      maxWalletUsdt: env.maxWalletUsdt,
      symbols: wiring.live.allowedSymbols,
      reads: client.reads,
      writes: client.writes,
      syncClock: () => client!.syncClock(),
      otherVenueActive: () => deps.countActiveTrades(otherVenue),
      log: deps.log,
      shouldStop: () => stop.requested,
    });

    if (preflightRes.ok) {
      break;
    }
    if (stop.requested) {
      break;
    }
    deps.log('preflight-failed', {
      reason: preflightRes.reason,
      detail: preflightRes.detail.slice(0, 300),
    });
    await sleepInterruptible(30_000);
  }

  if (stop.requested) {
    if (marketRefreshTimer) clearInterval(marketRefreshTimer);
    await deps.disconnect().catch(() => {});
    return 0;
  }

  await waitForLease();
  if (stop.requested) {
    if (marketRefreshTimer) clearInterval(marketRefreshTimer);
    await deps.disconnect().catch(() => {});
    return 0;
  }

  // Step 8: send-timing and first heartbeat
  deps.log('send-timing', {
    risingClock: true,
    sharedClock: true,
    venue: env.venue,
    enabled: wiring.enabled,
    writesEnabled: wiring.transportOptions.writesEnabled,
  });

  try {
    await deps.heartbeat({
      venue: env.venue,
      instanceId,
      now: deps.now(),
      enabled: wiring.enabled,
      clockOffsetMs: client.clockOffsetMs(),
    });
  } catch {
    deps.log('heartbeat-failed');
  }

  // The heartbeat has a timer of its own: a pass can take longer than the lease stays fresh (every
  // venue call has its own timeout), and the lease must not look free while this instance works.
  // It is not written once another instance holds the lease.
  let heartbeatBusy = false;
  const heartbeatTimer = setInterval(async () => {
    if (stop.requested || heartbeatBusy) return;
    heartbeatBusy = true;
    try {
      const state = await deps.getState(venueName);
      if (!heldByOther(state)) {
        await deps.heartbeat({
          venue: venueName,
          instanceId,
          now: deps.now(),
          enabled: wiring.enabled,
          clockOffsetMs: client!.clockOffsetMs(),
        });
      }
    } catch {
      deps.log('heartbeat-failed');
    } finally {
      heartbeatBusy = false;
    }
  }, wiring.live.heartbeatEveryMs);
  heartbeatTimer.unref?.();

  const pass = deps.makePass({
    venue: env.venue,
    client,
    wiring,
    instanceId,
    now: clock,
    market,
  });

  // Step 9 & 10: The loop, watchdog, lease loss, ban, stop
  let inFlightPromise: Promise<void> | null = null;
  let running = false;
  let tickStartedMono: number | null = null;
  let lastStatusAt = 0;
  let lastNakedLogAt = 0;
  let lastReportedBanUntil: number | null = null;
  const lastErrorLogByMsg = new Map<string, number>();

  let watchdogTriggered = false;
  let triggerWatchdog: ((code: number) => void) | null = null;
  const watchdogPromise = new Promise<number>((resolve) => {
    triggerWatchdog = resolve;
  });

  let leaseLost = false;
  let triggerLeaseLost: ((code: number) => void) | null = null;
  const leaseLostPromise = new Promise<number>((resolve) => {
    triggerLeaseLost = resolve;
  });

  const loopTimer = setInterval(async () => {
    if (stop.requested || watchdogTriggered || leaseLost) return;
    if (running) {
      if (tickStartedMono !== null) {
        const age = deps.monotonicMs() - tickStartedMono;
        if (age > TICK_STUCK_MS) {
          watchdogTriggered = true;
          deps.log('tick-stuck', { ms: age });
          clearInterval(loopTimer);
          clearInterval(heartbeatTimer);
          if (marketRefreshTimer) clearInterval(marketRefreshTimer);
          try {
            await withTimeout(deps.disconnect(), 5_000, 'disconnect');
          } catch {
            // A dead database cannot hold the exit
          }
          triggerWatchdog!(1);
        }
      }
      return;
    }

    running = true;
    tickStartedMono = deps.monotonicMs();

    const p = (async () => {
      // Lease check first
      let state: LiveState;
      try {
        state = await deps.getState(env.venue!);
      } catch (err) {
        // Without the state row the lease is unknown, and an unknown lease is not a free one:
        // no pass runs on this beat.
        const msg = (err instanceof Error ? err.message : String(err)).slice(0, 300);
        const at = deps.now();
        const lastErrAt = lastErrorLogByMsg.get(`state:${msg}`) ?? 0;
        if (at - lastErrAt >= 60_000) {
          if (lastErrorLogByMsg.size >= 100) lastErrorLogByMsg.clear();
          lastErrorLogByMsg.set(`state:${msg}`, at);
          deps.log('state-unreadable', { error: msg });
        }
        return;
      }

      if (heldByOther(state)) {
        leaseLost = true;
        deps.log('lease-lost', { by: state.instanceId });
        clearInterval(loopTimer);
        clearInterval(heartbeatTimer);
        if (marketRefreshTimer) clearInterval(marketRefreshTimer);
        await deps.disconnect().catch(() => {});
        triggerLeaseLost!(1);
        return;
      }

      // Ban check
      const pStatus = client!.pause();
      if (pStatus !== null && pStatus.reason === 'banned') {
        if (lastReportedBanUntil !== pStatus.until) {
          lastReportedBanUntil = pStatus.until;
          try {
            await deps.halt({ venue: env.venue!, reason: 'rate_banned', now: deps.now() });
          } catch {
            // Handled
          }
          deps.log('rate-banned', { until: pStatus.until });
        }
      }

      // Pass
      let report: TickReport | null = null;
      try {
        report = await pass();
      } catch (err) {
        const msg = (err instanceof Error ? err.message : String(err)).slice(0, 300);
        const at = deps.now();
        const lastErrAt = lastErrorLogByMsg.get(msg) ?? 0;
        if (at - lastErrAt >= 60_000) {
          if (lastErrorLogByMsg.size >= 100) lastErrorLogByMsg.clear();
          lastErrorLogByMsg.set(msg, at);
          deps.log('tick-error', { error: msg });
        }
      }

      const now = deps.now();

      // Status line every 5 minutes
      if (report && now - lastStatusAt >= 5 * 60 * 1000) {
        lastStatusAt = now;
        deps.log('status', {
          venue: env.venue,
          enabled: wiring.enabled,
          halted: state.halted,
          haltReason: state.haltReason,
          active: report.active,
          naked: report.naked,
          findings: report.findings.length,
          lastReconcileOk: state.lastReconcileOk,
        });
      }

      // Naked coins line
      if (report && report.naked && report.naked.length > 0) {
        if (now - lastNakedLogAt >= 60_000) {
          lastNakedLogAt = now;
          deps.log('naked-coins', { naked: report.naked });
        }
      }
    })().finally(() => {
      running = false;
      tickStartedMono = null;
      inFlightPromise = null;
    });

    inFlightPromise = p;
  }, env.tickMs);

  const normalStopPromise = (async () => {
    await stopRequested;
    clearInterval(loopTimer);
    clearInterval(heartbeatTimer);
    if (marketRefreshTimer) clearInterval(marketRefreshTimer);
    if (inFlightPromise) {
      try {
        await withTimeout(inFlightPromise, 20_000, 'in-flight tick');
      } catch {
        // The tick in flight did not finish in time
      }
    }
    await deps.disconnect().catch(() => {});
    return 0;
  })();

  return Promise.race([normalStopPromise, watchdogPromise, leaseLostPromise]);
}

export function productionDeps(
  logger: (event: string, data?: Record<string, unknown>) => void = makeLogger()
): LiveServiceDeps {
  const log = logger;
  return {
    log,
    connect: async () => {
      mongoose.set('autoIndex', false);
      mongoose.set('autoCreate', false);
      await connectDB();
    },
    disconnect: async () => {
      await mongoose.disconnect();
    },
    ensureAndAssertIndexes: async () => {
      await ensureLiveTradeIndexes();
      await ensureLiveOrderIndexes();
      await ensureLiveStateIndexes();
      await assertLiveTradeIndexes();
      await assertLiveOrderIndexes();
      await assertLiveStateIndexes();
    },
    makeClient: (venue: LiveVenue, options: { writesEnabled: boolean; now: () => number }) => {
      const transport = VenueTransport.fromEnv(venue, process.env, {
        writesEnabled: options.writesEnabled,
        now: options.now,
      });
      if (!transport) return null;
      return {
        reads: new VenueReads(transport),
        writes: new VenueWrites(transport),
        syncClock: () => transport.syncClock(),
        clockOffsetMs: () => transport.clockOffsetMs(),
        pause: () => transport.pause(),
      };
    },
    getState: async (venue: LiveVenue) => {
      return getLiveState(venue);
    },
    heartbeat: async (q) => {
      await liveHeartbeat(q);
    },
    halt: async (q) => {
      return haltLive(q);
    },
    countActiveTrades: async (venue: LiveVenue) => {
      const trades = await listActiveLiveTrades(venue);
      return trades.length;
    },
    makePass: (parts) => {
      const venue = venuePort({
        venue: parts.venue,
        reads: parts.client.reads,
        writes: parts.client.writes,
        now: parts.now,
      });
      const store = storePort();
      const paper = paperPort();
      const followerDeps: FollowerDeps = {
        venue,
        store,
        paper,
        market: parts.market,
        live: parts.wiring.live,
        enabled: parts.wiring.enabled,
        sizing: parts.wiring.sizing,
        config: parts.wiring.config,
        owner: parts.instanceId,
        now: parts.now,
        log,
        stepOf: (symbol) => {
          const f = parts.market.filterOf(symbol);
          return f ? (f.marketStepSize ?? f.stepSize) : undefined;
        },
        audit: async (kind, symbol, detail) => {
          try {
            await appendAudit({
              t: parts.now(),
              kind,
              caller: LIVE_CALLER,
              engineVersion: ENGINE_VERSION,
              book: null,
              symbol,
              detail: { ...detail, venue: parts.venue },
            });
          } catch (err) {
            log('audit-failed', {
              error: err instanceof Error ? err.message : String(err),
            });
          }
        },
      };
      const memory = newFollowerMemory();
      return () => followerTick(followerDeps, memory);
    },
    now: () => Date.now(),
    monotonicMs: () => performance.now(),
    newInstanceId: () => randomUUID(),
    onStop: (handler: () => void) => {
      process.on('SIGTERM', handler);
      process.on('SIGINT', handler);
    },
  };
}

export async function main(): Promise<number> {
  const log = makeLogger();
  let env: LiveEnv;
  try {
    env = readLiveEnv(process.env);
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    log('fatal', { error: msg });
    return 1;
  }
  return runLiveService(env, productionDeps(log));
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((err) => {
      const msg = err instanceof Error ? err.message : String(err);
      console.error(JSON.stringify({ event: 'fatal', error: msg }));
      process.exit(1);
    });
}
