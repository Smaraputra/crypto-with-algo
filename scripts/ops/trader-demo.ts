/**
 * Trader demo follower service: long-running process around DemoFollower.
 *
 * This process connects to MongoDB, reads venue symbol filters from the Binance USDT-M DEMO venue,
 * runs account preflight checks, builds the demo follower and ticks once per interval.
 *
 * It is the process that USES the Binance DEMO API key. Its client can reach no venue but the DEMO
 * host, and it sends no order unless TRADER_DEMO_ENABLED is exactly the string 'true'.
 * Without a key it idles: it keeps its heartbeat and touches no venue.
 *
 * Started with:
 *   node_modules/.bin/tsx scripts/ops/trader-demo.ts
 *
 * Environment variables:
 *   MONGODB_URI               required, database connection string
 *   BINANCE_DEMO_API_KEY      demo venue API key
 *   BINANCE_DEMO_API_SECRET   demo venue API secret
 *   TRADER_DEMO_ENABLED       exactly 'true' to enable writes, anything else is dry run
 *   TRADER_DEMO_TICK_MS       default 1000, whole number 250 to 60000
 */

import { randomUUID } from 'node:crypto';
import mongoose from 'mongoose';
import { connectDB } from '@/lib/mongodb';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { ENGINE_VERSION } from '@/lib/trader/version';
import {
  BinanceDemoClient,
  type DemoVenueFilter,
} from '@/lib/execution/binance-demo';
import {
  DemoFollower,
  type FollowerConfig,
  type FollowerStore,
  type FollowerVenue,
} from '@/lib/trader/demo/follower';
import {
  DEMO_BOOK,
  DEMO_CONFIG_DEFAULTS,
} from '@/lib/trader/demo/types';
import * as demoStore from '@/lib/trader/demo/store';
import { ensureDemoIndexes } from '@/lib/trader/demo/store';
import * as traderStore from '@/lib/trader/store';
import { listFills, listOrders, listPositions } from '@/lib/trader/store';

export interface DemoEnv {
  /** True only when TRADER_DEMO_ENABLED is exactly the string 'true'. */
  enabled: boolean;
  hasKeys: boolean;
  /** TRADER_DEMO_TICK_MS, a whole number from 250 to 60000, default 1000. Anything else throws a RangeError naming the variable (never its value when it is not a number). */
  tickMs: number;
}

export function readDemoEnv(env: Record<string, string | undefined> = process.env): DemoEnv {
  const enabled = env.TRADER_DEMO_ENABLED === 'true';
  const apiKey = env.BINANCE_DEMO_API_KEY;
  const apiSecret = env.BINANCE_DEMO_API_SECRET;
  const hasKeys = Boolean(apiKey && apiSecret && apiKey.length > 0 && apiSecret.length > 0);

  const rawTick = env.TRADER_DEMO_TICK_MS;
  let tickMs = 1000;
  if (rawTick !== undefined && rawTick !== '') {
    if (!/^\d+$/.test(rawTick)) {
      throw new RangeError('TRADER_DEMO_TICK_MS must be a whole number from 250 to 60000');
    }
    const val = Number(rawTick);
    if (val < 250 || val > 60000) {
      throw new RangeError('TRADER_DEMO_TICK_MS must be a whole number from 250 to 60000');
    }
    tickMs = val;
  }

  return { enabled, hasKeys, tickMs };
}

/**
 * The follower's limits: DEMO_CONFIG_DEFAULTS, the 10 coins of SIGNAL_SYMBOLS as allowedSymbols,
 * claimStaleMs 60_000, settleMs 5_000, maxSendDelayMs 5_000, orphanHaltMs 600_000, and
 * lookbackMs 7 days (7 * 86_400_000, overriding the default of 48 hours: a paper exit must still be
 * found after a weekend of downtime or of a halt).
 */
export function demoFollowerConfig(enabled: boolean): FollowerConfig {
  return {
    ...DEMO_CONFIG_DEFAULTS,
    allowedSymbols: [...SIGNAL_SYMBOLS],
    enabled,
    claimStaleMs: 60_000,
    settleMs: 5_000,
    maxSendDelayMs: 5_000,
    orphanHaltMs: 600_000,
    lookbackMs: 7 * 86_400_000,
  };
}

/**
 * Every switch that decides whether this process may write to the venue, derived in ONE place from
 * the environment: the client's own refusal of writes, the follower's dry run, and the preflight's
 * account setup. All three are on only when TRADER_DEMO_ENABLED is exactly 'true'.
 */
export function demoWiring(env: DemoEnv): {
  clientOptions: { writesEnabled: boolean };
  followerConfig: FollowerConfig;
  preflightEnabled: boolean;
} {
  const on = env.enabled === true;
  return {
    clientOptions: { writesEnabled: on },
    followerConfig: demoFollowerConfig(on),
    preflightEnabled: on,
  };
}

/** The paper reads and the demo store bound into the follower's store interface. */
export function buildFollowerStore(onTruncated?: () => void): FollowerStore {
  return {
    listPaperOrders: async (q) => {
      const orders = await listOrders({
        book: DEMO_BOOK,
        status: 'filled',
        fromMs: q.fromMs,
        limit: 1000,
      });
      if (orders.length === 1000 && onTruncated) {
        onTruncated();
      }
      return orders;
    },
    getPaperFill: async (orderId: string) => {
      const fills = await listFills({ orderId, limit: 1 });
      return fills[0] ?? null;
    },
    listPaperOpenSymbols: async () => {
      const positions = await listPositions({
        book: DEMO_BOOK,
        status: 'open',
        limit: 1000,
      });
      return Array.from(new Set(positions.map((p) => p.symbol)));
    },
    insertDemoOrder: demoStore.insertDemoOrder,
    getDemoOrdersByPaperIds: demoStore.getDemoOrdersByPaperIds,
    findDemoEntry: demoStore.findDemoEntry,
    listOpenDemoOrders: demoStore.listOpenDemoOrders,
    claimDemoSend: demoStore.claimDemoSend,
    recordDemoResult: demoStore.recordDemoResult,
    setDemoCommission: demoStore.setDemoCommission,
    listDemoOrdersMissingCommission: demoStore.listDemoOrdersMissingCommission,
    sumDemoPositions: demoStore.sumDemoPositions,
    countDemoSends: demoStore.countDemoSends,
    getDemoState: demoStore.getDemoState,
    demoHeartbeat: demoStore.demoHeartbeat,
    haltDemo: demoStore.haltDemo,
    recordDemoReconcile: demoStore.recordDemoReconcile,
    markDemoFlattenHandled: demoStore.markDemoFlattenHandled,
    appendAudit: traderStore.appendAudit,
  };
}

export interface PreflightVenue {
  permissions(): Promise<{ canTrade: boolean; feeTier: number; multiAssetsMargin: boolean }>;
  isOneWayMode(): Promise<boolean>;
  openPositions(): Promise<Array<{ symbol: string }>>;
  setMarginType(symbol: string, marginType: 'ISOLATED' | 'CROSSED'): Promise<void>;
  setLeverage(symbol: string, leverage: number): Promise<void>;
}

/**
 * Checks the account before the follower may send, and when `enabled` puts every allowed coin that
 * holds NO position on isolated margin at 1x (a coin that holds a position was set at an earlier
 * start, and the venue refuses the change while it is held). Never throws: a failure is a reason.
 */
export async function runPreflight(
  venue: PreflightVenue,
  opts: {
    enabled: boolean;
    symbols: readonly string[];
    log: (event: string, data?: Record<string, unknown>) => void;
    /** Asked before each coin: true ends the setup at once (a stop signal). */
    shouldStop?: () => boolean;
  }
): Promise<{ ok: true } | { ok: false; reason: 'cannot_trade' | 'multi_assets_margin' | 'hedge_mode' | 'venue_error' | 'margin_setup_failed'; detail: string }> {
  try {
    let perms: { canTrade: boolean; feeTier: number; multiAssetsMargin: boolean };
    try {
      perms = await venue.permissions();
    } catch (err) {
      return { ok: false, reason: 'venue_error', detail: err instanceof Error ? err.message : String(err) };
    }

    if (!perms.canTrade) {
      return { ok: false, reason: 'cannot_trade', detail: 'Account does not have trading permission' };
    }
    if (perms.multiAssetsMargin) {
      return { ok: false, reason: 'multi_assets_margin', detail: 'Multi-assets margin mode is not supported' };
    }

    let oneWay: boolean;
    try {
      oneWay = await venue.isOneWayMode();
    } catch (err) {
      return { ok: false, reason: 'venue_error', detail: err instanceof Error ? err.message : String(err) };
    }

    if (!oneWay) {
      return { ok: false, reason: 'hedge_mode', detail: 'Hedge mode is active; one-way mode is required' };
    }

    if (!opts.enabled) {
      return { ok: true };
    }

    let heldPositions: Array<{ symbol: string }>;
    try {
      heldPositions = await venue.openPositions();
    } catch (err) {
      return { ok: false, reason: 'venue_error', detail: err instanceof Error ? err.message : String(err) };
    }

    const heldSymbols = new Set(heldPositions.map((p) => p.symbol));

    for (const symbol of opts.symbols) {
      if (opts.shouldStop?.()) {
        return { ok: false, reason: 'venue_error', detail: 'stopped' };
      }
      if (heldSymbols.has(symbol)) {
        continue;
      }
      try {
        await venue.setMarginType(symbol, 'ISOLATED');
        await venue.setLeverage(symbol, 1);
      } catch (err) {
        return { ok: false, reason: 'margin_setup_failed', detail: err instanceof Error ? err.message : String(err) };
      }
    }

    return { ok: true };
  } catch (err) {
    return { ok: false, reason: 'venue_error', detail: err instanceof Error ? err.message : String(err) };
  }
}

function makeLogger() {
  return (event: string, data?: Record<string, unknown>) => {
    try {
      const line = { ...(data ?? {}), t: Date.now(), event };
      process.stdout.write(`${JSON.stringify(line)}\n`);
    } catch {
      // A log line that cannot be written must never stop the loop.
    }
  };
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

/** What the service needs from the venue client: the filters, the preflight calls, and whatever the follower uses. */
export type ServiceVenue = PreflightVenue & FollowerVenue & {
  venueFilters(): Promise<ReadonlyMap<string, DemoVenueFilter>>;
};

export interface ServiceDeps {
  log: (event: string, data?: Record<string, unknown>) => void;
  connect(): Promise<void>;
  disconnect(): Promise<void>;
  ensureIndexes(): Promise<void>;
  /** Null when no key is configured. */
  makeClient(options: { writesEnabled: boolean }): ServiceVenue | null;
  heartbeat(q: { instanceId: string; now: number; enabled: boolean }): Promise<void>;
  getState(): Promise<{ enabled: boolean | null; halted: boolean; lastReconcileOk: boolean | null }>;
  makeFollower(
    config: FollowerConfig,
    parts: { venue: ServiceVenue; filters: () => ReadonlyMap<string, DemoVenueFilter>; instanceId: string }
  ): { tick(now: number): Promise<void> };
  /** Wall clock, epoch ms. */
  now(): number;
  /** A clock that never jumps, ms. */
  monotonicMs(): number;
  newInstanceId(): string;
  /** Registers the stop handler (SIGTERM and SIGINT in production). Called once. */
  onStop(handler: () => void): void;
}

export const TICK_STUCK_MS = 120_000;

/** The whole life of the service. Resolves with the process exit code. */
export async function runService(env: DemoEnv, deps: ServiceDeps): Promise<number> {
  deps.log('starting', { enabled: env.enabled, hasKeys: env.hasKeys, tickMs: env.tickMs });

  // Stop signals are handled from here on, also while the start is still waiting for the venue.
  // An object, not a bare variable: the flag is set by the signal handler, and a loop that tests it
  // must be seen to test something that can change.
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

  try {
    await deps.connect();
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    deps.log('start-error', { error: msg });
    return 1;
  }

  try {
    await deps.ensureIndexes();
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    deps.log('indexes-failed', { error: msg });
    await deps.disconnect().catch(() => {});
    return 1;
  }

  const instanceId = deps.newInstanceId();
  const wiring = demoWiring(env);

  const client = env.hasKeys ? deps.makeClient(wiring.clientOptions) : null;
  if (!client) {
    // No key: nothing to follow with. The process stays up (an exit would make compose restart it
    // in a loop) and keeps its heartbeat, so the health route reads "running as configured". It
    // touches no venue.
    deps.log('no-keys');
    while (!stop.requested) {
      try {
        await deps.heartbeat({ instanceId, now: deps.now(), enabled: false });
      } catch (hbErr) {
        deps.log('heartbeat-failed', { error: (hbErr instanceof Error ? hbErr.message : String(hbErr)).slice(0, 300) });
      }
      await sleepInterruptible(30_000);
    }
    await deps.disconnect().catch(() => {});
    return 0;
  }

  // Step 5: venueFilters, retry first read every 30 s on failure
  let currentFilters: ReadonlyMap<string, DemoVenueFilter> | null = null;
  while (!stop.requested) {
    try {
      currentFilters = await client.venueFilters();
      break;
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      deps.log('filters-failed', { error: msg });
      await sleepInterruptible(30_000);
    }
  }

  if (stop.requested || !currentFilters) {
    await deps.disconnect().catch(() => {});
    return 0;
  }

  let filterRefreshTimer: NodeJS.Timeout | null = null;
  filterRefreshTimer = setInterval(async () => {
    try {
      currentFilters = await client.venueFilters();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      deps.log('filter-refresh-failed', { error: msg });
    }
  }, 60 * 60 * 1000);
  filterRefreshTimer.unref?.();

  // Step 6: Preflight until it passes. No heartbeat is written while it fails: a follower that
  // cannot pass its account check is not running, and the health route must show that.
  while (!stop.requested) {
    const preflightRes = await runPreflight(client, {
      enabled: wiring.preflightEnabled,
      symbols: SIGNAL_SYMBOLS,
      log: deps.log,
      shouldStop: () => stop.requested,
    });
    if (preflightRes.ok) {
      break;
    }
    if (stop.requested) {
      break;
    }
    deps.log('preflight-failed', { reason: preflightRes.reason, detail: preflightRes.detail.slice(0, 300) });
    await sleepInterruptible(30_000);
  }

  if (stop.requested) {
    if (filterRefreshTimer) clearInterval(filterRefreshTimer);
    await deps.disconnect().catch(() => {});
    return 0;
  }

  // Step 7: build follower
  const follower = deps.makeFollower(wiring.followerConfig, {
    venue: client,
    filters: () => currentFilters!,
    instanceId,
  });

  // Step 8: The loop
  let inFlightPromise: Promise<void> | null = null;
  let running = false;
  let tickStartedMono: number | null = null;
  let lastStatusAt = 0;
  const lastErrorLogByMsg = new Map<string, number>();

  let watchdogTriggered = false;
  let triggerWatchdog: ((code: number) => void) | null = null;
  const watchdogPromise = new Promise<number>((resolve) => {
    triggerWatchdog = resolve;
  });

  const loopTimer = setInterval(async () => {
    if (stop.requested || watchdogTriggered) return;
    if (running) {
      if (tickStartedMono !== null) {
        const age = deps.monotonicMs() - tickStartedMono;
        if (age > TICK_STUCK_MS) {
          watchdogTriggered = true;
          deps.log('tick-stuck', { ms: age });
          clearInterval(loopTimer);
          if (filterRefreshTimer) clearInterval(filterRefreshTimer);
          // Compose restarts the container, and the follower's rows make that restart safe
          // (a row that may be on the venue is asked about before it is sent again).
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
      try {
        // The follower stamps a send with this time and trusts "the venue has no such order" a
        // fixed time after it, so it is read right here and never before another await.
        await follower.tick(deps.now());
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
      const at = deps.now();
      if (at - lastStatusAt >= 5 * 60 * 1000) {
        lastStatusAt = at;
        try {
          const st = await deps.getState();
          deps.log('status', {
            enabled: st.enabled,
            halted: st.halted,
            lastReconcileOk: st.lastReconcileOk,
          });
        } catch {
          // A status line is a convenience: the next one comes in five minutes.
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
    if (filterRefreshTimer) clearInterval(filterRefreshTimer);
    if (inFlightPromise) {
      try {
        await withTimeout(inFlightPromise, 20_000, 'in-flight tick');
      } catch {
        // The tick in flight did not finish in time. Its row is claimed with its send time, so the
        // next start asks the venue before it sends anything again.
      }
    }
    await deps.disconnect().catch(() => {});
    return 0;
  })();

  return Promise.race([normalStopPromise, watchdogPromise]);
}

/** The real dependencies: mongoose, BinanceDemoClient.fromEnv, the demo store, DemoFollower, process signals. */
export function productionDeps(logger: (event: string, data?: Record<string, unknown>) => void = makeLogger()): ServiceDeps {
  const log = logger;
  return {
    log,
    connect: async () => {
      // Like the engine: this process sends no index or collection command of its own accord. The
      // demo collections' indexes are built explicitly below.
      mongoose.set('autoIndex', false);
      mongoose.set('autoCreate', false);
      await connectDB();
    },
    disconnect: async () => {
      await mongoose.disconnect();
    },
    ensureIndexes: async () => {
      await ensureDemoIndexes();
    },
    makeClient: (options: { writesEnabled: boolean }) => {
      return BinanceDemoClient.fromEnv(options);
    },
    heartbeat: async (q) => {
      await demoStore.demoHeartbeat(q);
    },
    getState: async () => {
      const st = await demoStore.getDemoState();
      return {
        enabled: st.enabled,
        halted: st.halted,
        lastReconcileOk: st.lastReconcileOk,
      };
    },
    makeFollower: (config, parts) => {
      let lastTruncatedLogAt = 0;
      const onTruncated = () => {
        const now = Date.now();
        if (now - lastTruncatedLogAt >= 60_000) {
          lastTruncatedLogAt = now;
          log('paper-orders-truncated');
        }
      };
      const store = buildFollowerStore(onTruncated);
      return new DemoFollower(config, {
        venue: parts.venue,
        store,
        filters: parts.filters,
        instanceId: parts.instanceId,
        engineVersion: ENGINE_VERSION,
        monotonicMs: () => performance.now(),
        newId: () => randomUUID(),
        log,
      });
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
  const env = readDemoEnv(process.env);
  return runService(env, productionDeps(log));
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
