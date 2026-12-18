/**
 * Trader engine: the long-lived paper trading service process around TraderEngine.
 *
 * This process connects to MongoDB, reads venue symbol filters from Binance Futures,
 * opens the perpetual order book stream (BinanceFeed, @depth5@100ms on fstream),
 * builds the engine with version 1 configuration and ticks once per interval.
 *
 * It is a paper trader: it places no order on any venue, holds no key, has no API key,
 * no signing code and no order endpoint.
 *
 * Started with:
 *   node_modules/.bin/tsx scripts/ops/trader-engine.ts
 *
 * Environment variables:
 *   MONGODB_URI              required, database connection string
 *   TRADER_BINANCE_WS_URL    default wss://fstream.binance.com/public (must start with wss:// or ws://)
 *   TRADER_TICK_MS           default 1000, whole number 250 to 5000
 *
 * Database access:
 *   Writes only the trader* collections (traderaccounts, traderorders, traderfills,
 *   traderpositions, traderfunding, traderscores, traderstate, traderaudit).
 *   Reads historicalsnapshots, signaltemplates and globalsignals. Automatic index and collection
 *   creation is switched off, so registering the models it only reads sends nothing to them.
 */

import { randomUUID } from 'node:crypto';
import mongoose from 'mongoose';
import { connectDB } from '@/lib/mongodb';
import { fetchFundingRate, fetchPerpExchangeInfo } from '@/lib/binance-futures';
import { parseVenueFilters, type ParsedVenueFilter } from '@/lib/venue-filters';
import { DEFAULT_BINANCE_WS_URL, BinanceFeed } from '@/lib/tape-recorder/binance-ws';
import { tapeSocketFactory, type TapeWebSocketConstructor } from '@/lib/tape-recorder/socket';
import type { TapeMarket, TapeSocketFactory, QuoteState } from '@/lib/tape-recorder/types';
import { BINANCE_FUTURES_MAKER_FEE, BINANCE_FUTURES_TAKER_FEE } from '@/lib/backtest/cost-model';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { CONTROL_RULE } from '@/lib/trader/rules';
import { ENGINE_VERSION } from '@/lib/trader/version';
import { PaperBroker, type BrokerConfig } from '@/lib/trader/paper-broker';
import { ReceiptTape } from '@/lib/trader/arrival-tape';
import type { MarkQuote } from '@/lib/trader/engine-account';
import {
  TraderEngine,
  EngineLeaseHeldError,
  EngineLeaseLostError,
  type EngineConfig,
  type EngineDeps,
} from '@/lib/trader/engine';
import { readSpotScores, scorePerpBars } from '@/lib/trader/perp-score';
import * as store from '@/lib/trader/store';
import { ensureReadingIndexes, getReading, insertReading, listReadingWindow } from '@/lib/trader/readings-store';
import {
  MT90_RULE,
  MT90D_RULE,
  P1A_RULE,
  PC90_RULE,
  PC90D_RULE,
  T80_RULE,
  T80D_RULE,
  T80E_RULE,
  T80T_RULE,
  T80X_RULE,
  PC90P_RULE,
  T80EP_RULE,
} from '@/lib/trader/rules-tail';
import { STF_RULE, STFD_RULE } from '@/lib/trader/rules-flip';
import { perpStopUnits } from '@/lib/trader/stop-units';
import { ensureTraderIndexes } from '@/lib/trader/store';

export interface TraderEnv {
  mongoUri: string;
  binanceWsUrl: string;
  tickMs: number;
}

/**
 * The slowest tick a limit order survives when the tick rule judges its arrival (the fallback, for a
 * coin whose receipts cannot, and the rule of the engine before version 7): the next tick's quote must
 * come within the broker's arrival gap after the order's latency, with a second to spare for a slow
 * tick. An order judged on a receipt (engine version 7) does not depend on the tick's cadence.
 */
export function maxTraderTickMs(): number {
  return TRADER_BROKER_CONFIG.maxArrivalGapMs - TRADER_BROKER_CONFIG.ackLatencyMs - 1000;
}

/** Reads MONGODB_URI (required), TRADER_BINANCE_WS_URL (default DEFAULT_BINANCE_WS_URL, must start with wss:// or ws://) and TRADER_TICK_MS (default 1000, whole number 250 to maxTraderTickMs(), 1850). */
export function readTraderEnv(env: Record<string, string | undefined> = process.env): TraderEnv {
  const mongoUri = env.MONGODB_URI?.trim();
  if (!mongoUri) {
    throw new Error('MONGODB_URI is required');
  }

  const rawWsUrl = env.TRADER_BINANCE_WS_URL?.trim();
  const binanceWsUrl = rawWsUrl || DEFAULT_BINANCE_WS_URL;
  if (!/^wss?:\/\//.test(binanceWsUrl)) {
    throw new Error(`TRADER_BINANCE_WS_URL must start with wss:// or ws://, got "${binanceWsUrl}"`);
  }

  const rawTick = env.TRADER_TICK_MS?.trim();
  let tickMs = 1000;
  if (rawTick) {
    if (!/^\d+$/.test(rawTick)) {
      throw new Error(`TRADER_TICK_MS must be a whole number, got "${rawTick}"`);
    }
    const val = Number(rawTick);
    if (val < 250 || val > maxTraderTickMs()) {
      throw new Error(`TRADER_TICK_MS must be 250 to ${maxTraderTickMs()}, got ${val}`);
    }
    tickMs = val;
  }

  return { mongoUri, binanceWsUrl, tickMs };
}

/** The feed markets of the signal coins: coin is the symbol without its USDT suffix, binanceSymbol the symbol, lighterMarketId 0 (unused by the Binance feed). */
export function traderMarkets(symbols: readonly string[]): TapeMarket[] {
  return symbols.map((symbol) => {
    if (!symbol.endsWith('USDT') || symbol.length <= 4) {
      throw new Error(`Symbol must end with USDT, got "${symbol}"`);
    }
    const coin = symbol.slice(0, -4);
    return {
      coin,
      lighterMarketId: 0,
      binanceSymbol: symbol,
    };
  });
}

export const TRADER_BROKER_CONFIG: BrokerConfig = {
  makerFee: BINANCE_FUTURES_MAKER_FEE,
  takerFee: BINANCE_FUTURES_TAKER_FEE,
  marketSlippageBps: 2,
  quoteStaleMs: 1500,
  ackLatencyMs: 150,
  maxFutureSkewMs: 100,
  maxArrivalGapMs: 3000,
};

export function traderEngineConfig(): EngineConfig {
  return {
    engineVersion: ENGINE_VERSION,
    symbols: [...SIGNAL_SYMBOLS],
    interval: CONTROL_RULE.interval,
    books: [
      {
        book: 'control',
        startBalance: 1000,
        // The maintenance margin rate is one flat model rate set above the venue's first-bracket rates for these coins, so the model liquidates no later than the venue would. The books run at 1x by the owner's decision of 2026-11-15.
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: CONTROL_RULE,
      },
      {
        // The trend rule P1-A (engine version 2). It failed its pre-registered test and runs by the
        // owner's override of 2026-11-17 as a forward record. Same balance, margin and caps as the
        // control, in its own account. It comes after the control, so the control's entries of a
        // bar are placed first.
        book: 'p1a',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: P1A_RULE,
      },
      {
        // Engine version 3, the static twin T80 (owner request of 2026-11-18): the 4h trend rule at the
        // 80th and 20th percentiles, traded as the control. Unvalidated, run by the owner's override as a
        // forward record paired with its dynamic twin.
        book: 't80',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: T80_RULE,
      },
      {
        // The dynamic twin T80-DYN: the same signal, a limit entry at the signal close and limit exits
        // at the touch (15 minutes, then market), a protective stop, an information exit, at most 24
        // hours. It comes after its static twin.
        book: 't80d',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: T80D_RULE,
      },
      {
        // Engine version 4, the static twin PC90 (owner go of 2026-11-18): the price composite price4
        // at its 90th and 10th percentiles, traded as the control. Unvalidated, run by the owner's
        // override as a forward record paired with its dynamic twin.
        book: 'pc90',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: PC90_RULE,
      },
      {
        // The dynamic twin PC90-DYN: the same signal with the managed plan of version 3 (limit entry,
        // protective stop, information exit at the 70th and 30th percentiles, at most 24 hours). It
        // comes after its static twin.
        book: 'pc90d',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: PC90D_RULE,
      },
      {
        // Engine version 5, the static twin MT90 (owner go of 2026-11-18): P1-A's trend tail, entered
        // only when the momentum reading is above (long) or below (short) its own median, traded as
        // the control. Unvalidated, run by the owner's override as a forward record paired with its
        // dynamic twin.
        book: 'mt90',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: MT90_RULE,
      },
      {
        // The dynamic twin MT90-DYN: the same signal and gate with the managed plan of version 3 (limit
        // entry, protective stop, information exit on the trend at the 70th and 30th percentiles, at
        // most 24 hours). It comes after its static twin.
        book: 'mt90d',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: MT90D_RULE,
      },
      {
        // Engine version 6, the static twin STF (owner go of 2026-11-18): a turn of the SuperTrend
        // direction with the trend reading on the side of the new direction, traded as the control.
        // Unvalidated, run by the owner's override as a forward record paired with its dynamic twin.
        book: 'stf',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: STF_RULE,
      },
      {
        // The dynamic twin STF-DYN: the same signal with the managed plan of version 3 and a direction
        // exit (the position leaves when the direction turns against it), at most 24 hours. It comes
        // after its static twin.
        book: 'stfd',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: STFD_RULE,
      },
      {
        // Engine version 8 (owner override of 2026-11-21, a forward record that validates nothing):
        // t80d with a trailing stop. Paired with t80d, which is unchanged.
        book: 't80t',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: T80T_RULE,
      },
      {
        // Engine version 8: t80d with one entry per signal episode. Paired with t80d.
        book: 't80e',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: T80E_RULE,
      },
      {
        // Engine version 8: t80d with both the trailing stop and one entry per episode. The book the
        // leveraged follower follows in place of t80d.
        book: 't80x',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: T80X_RULE,
      },
      {
        // Engine version 9: pc90d plus a take-profit at the stop's distance.
        book: 'pc90p',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: PC90P_RULE,
      },
      {
        // Engine version 9: t80e plus a take-profit at the stop's distance, no trail.
        book: 't80ep',
        startBalance: 1000,
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: T80EP_RULE,
      },
      {
        book: 'manual',
        startBalance: 1000,
        // The maintenance margin rate is one flat model rate set above the venue's first-bracket rates for these coins, so the model liquidates no later than the venue would. The books run at 1x by the owner's decision of 2026-11-15.
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 250,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        rule: null,
      },
    ],
    evaluateDelayMs: 75_000,
    maxMarkAgeMs: 5_000,
    fundingEveryMs: 300_000,
    heartbeatEveryMs: 60_000,
    leaseStaleMs: 180_000,
    lateFundingWindowMs: 86_400_000,
    accountPersistEveryMs: 60_000,
    spotScoreWindowMs: 1_800_000,
  };
}

/**
 * The engine's quote of a symbol from the feed state, or null.
 * A depth stream pushes only when the book changes, so a quiet book is still the current book while
 * the stream is alive. streamAliveAt is the engine clock when the stream last delivered any frame.
 */
export function toMarkQuote(
  state: QuoteState | null,
  now: number,
  streamAliveAt: number | null,
  aliveWithinMs: number,
  quietWithinMs: number = QUIET_BOOK_MS
): MarkQuote | null {
  if (!state || !state.ok) return null;
  const { bid, ask, recv } = state;
  if (bid === null || ask === null || recv === null) return null;
  if (!Number.isFinite(bid) || !Number.isFinite(ask)) return null;
  if (bid <= 0 || ask <= bid) return null;
  const isStreamAlive =
    streamAliveAt !== null &&
    now >= streamAliveAt &&
    now - streamAliveAt <= aliveWithinMs;
  // The stream being alive is known from ANY symbol's frames. One coin whose book has not changed
  // for longer than quietWithinMs is not trusted as current on that evidence: it keeps its own
  // receipt time, and the engine's age limits then refuse it.
  const isQuietTooLong = now - recv > quietWithinMs;
  const t = isStreamAlive && !isQuietTooLong ? now : recv;
  return { bid, ask, t };
}

/** Runs fn every intervalMs, never two at once (a run that is still going makes the next one skip), until stop() is called. stop() resolves when the run in flight, if any, has ended. */
export function startLoop(
  fn: (now: number) => Promise<void>,
  opts: { intervalMs: number; now: () => number; onError: (err: unknown) => void }
): { stop: () => Promise<void> } {
  let stopped = false;
  let running = false;
  let inFlightPromise: Promise<void> | null = null;

  const timer = setInterval(() => {
    if (stopped || running) return;
    running = true;
    const currentPromise = (async () => {
      try {
        await fn(opts.now());
      } catch (err) {
        try {
          opts.onError(err);
        } catch {
          // onError must not throw out of the interval callback
        }
      } finally {
        running = false;
        inFlightPromise = null;
      }
    })();
    inFlightPromise = currentPromise;
  }, opts.intervalMs);

  return {
    async stop() {
      stopped = true;
      clearInterval(timer);
      if (inFlightPromise) {
        await inFlightPromise;
      }
    },
  };
}

/**
 * Starts the engine, waiting while another engine holds the lease. True once started, false when
 * `isStopping()` turned true while waiting. Any error other than EngineLeaseHeldError is thrown.
 */
export async function startWithLease(
  engine: { start: (now: number) => Promise<void> },
  opts: {
    now: () => number;
    sleep: (ms: number) => Promise<void>;
    isStopping: () => boolean;
    log: (event: string, data?: Record<string, unknown>) => void;
    retryMs: number;
    logEveryMs: number;
  }
): Promise<boolean> {
  let lastLoggedAt = -Infinity;
  while (!opts.isStopping()) {
    try {
      await engine.start(opts.now());
      return true;
    } catch (err) {
      if (err instanceof EngineLeaseHeldError) {
        const currentTime = opts.now();
        if (currentTime - lastLoggedAt >= opts.logEveryMs) {
          opts.log('lease-held');
          lastLoggedAt = currentTime;
        }
        await opts.sleep(opts.retryMs);
      } else {
        throw err;
      }
    }
  }
  return false;
}

const FUNDING_FETCH_TIMEOUT_MS = 15_000;
/** A tick that runs longer than this is logged as slow-tick: orders placed in it go out that much after it started. */
export const SLOW_TICK_MS = 2_000;

/**
 * The socket factory the trader hands to its feed: every message goes to the feed's own handler
 * first, then `afterFrame` runs. The feed (shared code with the tape recorder) is not changed, the
 * trader only looks at it after each frame. A throw of `afterFrame` never reaches the socket.
 */
export function observingSocketFactory(inner: TapeSocketFactory, afterFrame: () => void): TapeSocketFactory {
  return (url, handlers) =>
    inner(url, {
      ...handlers,
      onMessage: (data) => {
        handlers.onMessage(data);
        try {
          afterFrame();
        } catch {
          // An observer must never break the feed.
        }
      },
    });
}

/**
 * What runs after each frame (engine version 7). When the feed counted the frame (one of a closed
 * connection is not counted), `onAlive` gets the receipt clock, and every symbol whose book was
 * written by a newer frame is put on the receipt tape with the feed's own receipt and exchange
 * times. The engine judges a limit order's arrival on that tape, and prices an order at its send on
 * a quote that `onAlive` keeps current through a long tick.
 */
export function receiptRecorder(args: {
  /** Null until the feed exists (the factory is built before it). */
  feed: () => { counters: { frames: number }; quote: (coin: string) => QuoteState | null } | null;
  symbols: readonly string[];
  tape: ReceiptTape;
  now: () => number;
  onAlive: (t: number) => void;
}): () => void {
  let lastFrames: number | null = null;
  const lastRecv = new Map<string, number>();
  const lastExch = new Map<string, number | null>();
  return () => {
    const feed = args.feed();
    if (feed === null) return;
    if (lastFrames !== null && feed.counters.frames === lastFrames) return;
    lastFrames = feed.counters.frames;
    args.onAlive(args.now());
    for (const symbol of args.symbols) {
      const state = feed.quote(symbol.replace(/USDT$/, ''));
      if (state === null || !state.ok || state.recv === null || state.bid === null || state.ask === null) continue;
      // Several frames of one coin can be handled in one millisecond (a backlog delivered at once):
      // each has its own venue time, so a changed venue time is a new frame too.
      if (lastRecv.get(symbol) === state.recv && lastExch.get(symbol) === state.exch) continue;
      lastRecv.set(symbol, state.recv);
      lastExch.set(symbol, state.exch);
      args.tape.record(symbol, { bid: state.bid, ask: state.ask, recv: state.recv, exch: state.exch });
    }
  };
}

/** A book with no change for this long is not stamped as current, whatever the other symbols do. */
export const QUIET_BOOK_MS = 10_000;
const STATUS_EVERY_MS = 300_000;

/** Rejects when the promise has not settled within ms. The promise itself is not cancelled. */
export function withTimeout<T>(promise: Promise<T>, ms: number, what: string): Promise<T> {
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

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** A fresh id for this process's lease. Two processes never share one. */
export function newEngineInstanceId(): string {
  return randomUUID();
}

/**
 * The loop's error callback. The first EngineLeaseLostError logs 'lease-lost' and calls onLeaseLost
 * once. After that nothing is logged and nothing is called. Any other error before that logs 'tick-error'.
 */
export function createTickErrorHandler(opts: {
  log: (event: string, data?: Record<string, unknown>) => void;
  onLeaseLost: () => void;
}): (err: unknown) => void {
  let leaseLostHandled = false;
  return (err: unknown) => {
    if (err instanceof EngineLeaseLostError) {
      if (!leaseLostHandled) {
        leaseLostHandled = true;
        opts.log('lease-lost');
        opts.onLeaseLost();
      }
      return;
    }
    if (leaseLostHandled) {
      return;
    }
    opts.log('tick-error', { error: errorMessage(err) });
  };
}

/** Gives the lease back during shutdown, so the next engine can start at once. Never throws. */
export async function releaseOnStop(
  engine: { release: () => Promise<boolean> },
  opts: { log: (event: string, data?: Record<string, unknown>) => void; timeoutMs: number }
): Promise<void> {
  try {
    const released = await withTimeout(engine.release(), opts.timeoutMs, 'lease release');
    if (released) {
      opts.log('lease-released');
    }
  } catch (err) {
    opts.log('lease-release-error', { error: errorMessage(err) });
  }
}

/**
 * Stops the loop, waits for the passes in flight, then gives the lease back, in that order.
 * Never throws for the release (see releaseOnStop). A loop or engine that is null is skipped.
 */
export async function stopEngine(
  loop: { stop: () => Promise<void> } | null,
  engine: { idle: () => Promise<void>; release: () => Promise<boolean> } | null,
  opts: { log: (event: string, data?: Record<string, unknown>) => void; releaseTimeoutMs: number }
): Promise<void> {
  if (loop) {
    await loop.stop();
  }
  if (engine) {
    await engine.idle();
    await releaseOnStop(engine, { log: opts.log, timeoutMs: opts.releaseTimeoutMs });
  }
}

export async function main(): Promise<number> {
  const env = readTraderEnv();
  // This process only READS the production collections whose models it imports. Without this,
  // connecting would send index and collection commands to them.
  mongoose.set('autoIndex', false);
  mongoose.set('autoCreate', false);
  const Ctor = (globalThis as { WebSocket?: TapeWebSocketConstructor }).WebSocket;
  if (!Ctor) {
    throw new Error('No global WebSocket: the trader engine needs Node 22 or later');
  }

  // The feed logs (event, fields). The engine logs (level, { event, ...fields }). Both become one JSON
  // line with a single event name, and the engine's level is kept beside it.
  function log(first: string, data: Record<string, unknown> = {}): void {
    const line =
      typeof data.event === 'string'
        ? { t: new Date().toISOString(), level: first, ...data }
        : { t: new Date().toISOString(), event: first, ...data };
    console.log(JSON.stringify(line));
  }

  return new Promise<number>((resolve) => {
    let loopRef: { stop: () => Promise<void> } | null = null;
    let engineRef: TraderEngine | null = null;
    let feedRef: BinanceFeed | null = null;
    let filterRefreshTimer: NodeJS.Timeout | null = null;
    let dbConnected = false;
    let signalled = false;
    let stopping = false;
    let cleanupPromise: Promise<void> | null = null;

    // One cleanup per process: a second caller (a signal during a lost-lease shutdown, or the
    // reverse) waits for the first instead of disconnecting underneath it.
    function cleanup(): Promise<void> {
      stopping = true;
      if (!cleanupPromise) {
        cleanupPromise = runCleanup();
      }
      return cleanupPromise;
    }

    async function runCleanup(): Promise<void> {
      const loop = loopRef;
      const engine = engineRef;
      loopRef = null;
      engineRef = null;
      await stopEngine(loop, engine, { log, releaseTimeoutMs: 5_000 });
      if (filterRefreshTimer) {
        clearInterval(filterRefreshTimer);
        filterRefreshTimer = null;
      }
      if (feedRef) {
        feedRef.stop();
        feedRef = null;
      }
      if (dbConnected) {
        await mongoose.disconnect();
        dbConnected = false;
      }
    }

    const onSignal = (signal: NodeJS.Signals) => {
      if (signalled) {
        console.error(JSON.stringify({ event: 'forced-exit', signal }));
        process.exit(1);
      }
      signalled = true;
      cleanup().then(
        () => {
          removeListeners();
          resolve(0);
        },
        (err) => {
          log('stop-error', { error: errorMessage(err) });
          removeListeners();
          resolve(1);
        }
      );
    };

    function removeListeners(): void {
      process.removeListener('SIGTERM', onSignal);
      process.removeListener('SIGINT', onSignal);
    }

    process.on('SIGTERM', onSignal);
    process.on('SIGINT', onSignal);

    (async () => {
      try {
        await connectDB();
        dbConnected = true;
        await ensureTraderIndexes();
        // The readings history is not needed to trade. Its unique index is what makes a reading
        // write-once, so when the index cannot be built (duplicate rows from a write made without
        // it) the engine trades as before and appends no reading until an operator has repaired it.
        let appendReadings = true;
        try {
          await ensureReadingIndexes();
        } catch (err) {
          appendReadings = false;
          log('reading-indexes-failed', { error: errorMessage(err) });
        }

        let currentFilters: ReadonlyMap<string, ParsedVenueFilter> = parseVenueFilters(
          await fetchPerpExchangeInfo()
        );
        const FILTER_REFRESH_MS = 6 * 60 * 60 * 1000;
        filterRefreshTimer = setInterval(async () => {
          try {
            const raw = await fetchPerpExchangeInfo();
            currentFilters = parseVenueFilters(raw);
          } catch (err) {
            log('filters-refresh-error', { error: errorMessage(err) });
          }
        }, FILTER_REFRESH_MS);
        filterRefreshTimer.unref?.();

        const config: EngineConfig = { ...traderEngineConfig(), appendReadings };
        let streamAliveAt: number | null = null;
        // The feed's receipts of the last seconds, for the arrival of limit orders (engine version 7).
        const receiptTape = new ReceiptTape();
        let feedForReceipts: BinanceFeed | null = null;
        const feed = new BinanceFeed({
          markets: traderMarkets(config.symbols),
          baseUrl: env.binanceWsUrl,
          socketFactory: observingSocketFactory(
            tapeSocketFactory(Ctor),
            receiptRecorder({
              feed: () => feedForReceipts,
              symbols: config.symbols,
              tape: receiptTape,
              now: Date.now,
              // Kept current per frame: a quote read late in a long tick is then still stamped as live.
              onAlive: (t) => {
                streamAliveAt = t;
              },
            })
          ),
          now: Date.now,
          log,
          onGap: (gap) => log('feed-gap', gap),
          config: { symbolStaleMs: QUIET_BOOK_MS },
        });
        feedForReceipts = feed;
        feedRef = feed;
        feed.start();

        let lastFrames = feed.counters.frames;

        const deps: EngineDeps = {
          store: { ...store, insertReading, getReading, listReadingWindow },
          broker: new PaperBroker(TRADER_BROKER_CONFIG),
          quote: (symbol) =>
            toMarkQuote(
              feed.quote(symbol.replace(/USDT$/, '')),
              Date.now(),
              streamAliveAt,
              2000
            ),
          // Engine version 7: an order is stamped and priced when it is sent, and a limit order's
          // arrival is judged on the feed's own receipts.
          clock: Date.now,
          arrivals: receiptTape,
          scoreBars: (args) => scorePerpBars(args),
          // The protective stop distances of a bar for the managed book (version 3): one perp kline
          // request per coin, 250 ms apart, in the background scoring pass.
          stopUnits: (args) => perpStopUnits({ ...args, interval: CONTROL_RULE.interval, paceMs: 250 }),
          spotScores: readSpotScores,
          fetchFunding: async (symbol, startTime, endTime) => {
            // fetchFundingRate has no timeout of its own. A request that never answers would hold
            // the engine's single funding pass open forever, so it is bounded here.
            const rows = await withTimeout(
              fetchFundingRate(symbol, 1000, startTime, endTime),
              FUNDING_FETCH_TIMEOUT_MS,
              `funding history of ${symbol}`
            );
            return rows.map((r) => ({
              fundingTime: r.fundingTime,
              rate: r.fundingRate,
              markPrice: r.markPrice,
            }));
          },
          filters: () => currentFilters,
          newId: () => randomUUID(),
          instanceId: newEngineInstanceId(),
          sleep: (ms: number) => new Promise<void>((res) => setTimeout(res, ms)),
          log,
        };

        const engine = new TraderEngine(config, deps);
        // Read from the deps the engine was given, so the start log shows whether this process times its
        // orders at the send (engine version 7) or would fall back to the tick's clock.
        log('send-timing', { sendClock: deps.clock !== undefined, receiptTape: deps.arrivals !== undefined });
        engineRef = engine;

        const started = await startWithLease(engine, {
          now: Date.now,
          sleep: (ms) => new Promise<void>((res) => setTimeout(res, ms)),
          isStopping: () => stopping,
          log,
          retryMs: 15_000,
          logEveryMs: 60_000,
        });

        // A stop that began while start was in flight has already given the lease back.
        if (!started || stopping) {
          return;
        }

        let leaseLostHandled = false;
        const onLeaseLost = () => {
          if (leaseLostHandled) return;
          leaseLostHandled = true;
          // A pass that never settles must not hold a process that may no longer trade.
          const watchdog = setTimeout(() => {
            console.error(JSON.stringify({ event: 'forced-exit', reason: 'lease-lost' }));
            process.exit(1);
          }, 30_000);
          watchdog.unref?.();
          cleanup().then(
            () => {
              clearTimeout(watchdog);
              removeListeners();
              resolve(1);
            },
            (cleanErr) => {
              clearTimeout(watchdog);
              log('stop-error', { error: errorMessage(cleanErr) });
              removeListeners();
              resolve(1);
            }
          );
        };

        const onError = createTickErrorHandler({ log, onLeaseLost });

        let lastStatusAt = 0;
        const loop = startLoop(
          async (now) => {
            if (feed.counters.frames !== lastFrames) {
              lastFrames = feed.counters.frames;
              streamAliveAt = now;
            }
            const report = await engine.tick(now);
            const tookMs = Date.now() - now;
            const acted =
              report.entries > 0 ||
              report.exits > 0 ||
              report.liquidations > 0 ||
              report.flattened > 0 ||
              report.scoringStarted !== null ||
              report.evaluated !== null;
            // One line when the engine did something, and a status line every five minutes.
            if (acted || now - lastStatusAt >= STATUS_EVERY_MS) {
              lastStatusAt = now;
              log(acted ? 'tick' : 'status', { ...report, frames: feed.counters.frames, tookMs, usualLagMs: receiptTape.usualLagMs() });
            }
            // Orders placed in a long tick go out that much after it started: say so every time.
            if (tookMs > SLOW_TICK_MS) {
              log('slow-tick', { now, tookMs, evaluated: report.evaluated, entries: report.entries, exits: report.exits });
            }
          },
          { intervalMs: env.tickMs, now: Date.now, onError }
        );
        loopRef = loop;
      } catch (err) {
        log('start-error', { error: errorMessage(err) });
        await cleanup();
        removeListeners();
        resolve(1);
      }
    })();
  });
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((err) => {
      console.error(JSON.stringify({ event: 'fatal', error: errorMessage(err) }));
      process.exit(1);
    });
}
