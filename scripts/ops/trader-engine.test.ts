import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import {
  maxTraderTickMs,
  readTraderEnv,
  traderMarkets,
  TRADER_BROKER_CONFIG,
  traderEngineConfig,
  toMarkQuote,
  startLoop,
  startWithLease,
  newEngineInstanceId,
  createTickErrorHandler,
  releaseOnStop,
  stopEngine,
} from './trader-engine';
import { CONTROL_RULE } from '@/lib/trader/rules';
import { MT90D_RULE, MT90_RULE, P1A_RULE, PC90D_RULE, PC90P_RULE, PC90_RULE, T80D_RULE, T80E_RULE, T80EP_RULE, T80T_RULE, T80X_RULE, T80_RULE } from '@/lib/trader/rules-tail';
import { STFD_RULE, STF_RULE } from '@/lib/trader/rules-flip';
import { ENGINE_VERSION } from '@/lib/trader/version';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { PaperBroker } from '@/lib/trader/paper-broker';
import { EngineLeaseHeldError, EngineLeaseLostError, TraderEngine, type EngineDeps } from '@/lib/trader/engine';
import type { QuoteState } from '@/lib/tape-recorder/types';
import { DEFAULT_BINANCE_WS_URL } from '@/lib/tape-recorder/binance-ws';

describe('readTraderEnv', () => {
  it('throws when MONGODB_URI is missing or empty', () => {
    expect(() => readTraderEnv({})).toThrow(/MONGODB_URI/);
    expect(() => readTraderEnv({ MONGODB_URI: '' })).toThrow(/MONGODB_URI/);
    expect(() => readTraderEnv({ MONGODB_URI: '   ' })).toThrow(/MONGODB_URI/);
  });

  it('applies defaults when only MONGODB_URI is provided', () => {
    const env = readTraderEnv({ MONGODB_URI: 'mongodb://localhost:27017/db' });
    expect(env.mongoUri).toBe('mongodb://localhost:27017/db');
    expect(env.binanceWsUrl).toBe(DEFAULT_BINANCE_WS_URL);
    expect(env.tickMs).toBe(1000);
  });

  it('throws on invalid TRADER_TICK_MS values (100, 6000, abc)', () => {
    expect(() =>
      readTraderEnv({ MONGODB_URI: 'mongodb://localhost:27017/db', TRADER_TICK_MS: '100' })
    ).toThrow();
    expect(() =>
      readTraderEnv({ MONGODB_URI: 'mongodb://localhost:27017/db', TRADER_TICK_MS: '6000' })
    ).toThrow();
    expect(() =>
      readTraderEnv({ MONGODB_URI: 'mongodb://localhost:27017/db', TRADER_TICK_MS: 'abc' })
    ).toThrow();
  });

  it('accepts valid TRADER_TICK_MS between 250 and 5000', () => {
    const env = readTraderEnv({
      MONGODB_URI: 'mongodb://localhost:27017/db',
      TRADER_TICK_MS: '500',
    });
    expect(env.tickMs).toBe(500);
  });

  it('caps TRADER_TICK_MS where a limit order still arrives: 3000 ms gap minus 150 ms latency minus 1000 ms is 1850', () => {
    expect(maxTraderTickMs()).toBe(1850);
    expect(readTraderEnv({ MONGODB_URI: 'mongodb://localhost:27017/db', TRADER_TICK_MS: '1850' }).tickMs).toBe(1850);
    expect(() => readTraderEnv({ MONGODB_URI: 'mongodb://localhost:27017/db', TRADER_TICK_MS: '1851' })).toThrow(
      'TRADER_TICK_MS must be 250 to 1850, got 1851'
    );
  });

  it('throws when TRADER_BINANCE_WS_URL does not start with ws:// or wss://', () => {
    expect(() =>
      readTraderEnv({
        MONGODB_URI: 'mongodb://localhost:27017/db',
        TRADER_BINANCE_WS_URL: 'http://x',
      })
    ).toThrow();
  });

  it('accepts valid TRADER_BINANCE_WS_URL', () => {
    const env = readTraderEnv({
      MONGODB_URI: 'mongodb://localhost:27017/db',
      TRADER_BINANCE_WS_URL: 'wss://example.com/ws',
    });
    expect(env.binanceWsUrl).toBe('wss://example.com/ws');
  });

  it('never contains the URI value in any error message', () => {
    const secretUri = 'mongodb://secret_user:super_secret_password@cluster.mongodb.net/test';
    try {
      readTraderEnv({
        MONGODB_URI: secretUri,
        TRADER_TICK_MS: 'abc',
      });
      expect.unreachable('expected readTraderEnv to throw');
    } catch (err) {
      expect((err as Error).message).not.toContain(secretUri);
      expect((err as Error).message).not.toContain('super_secret_password');
    }

    try {
      readTraderEnv({
        MONGODB_URI: secretUri,
        TRADER_BINANCE_WS_URL: 'http://invalid',
      });
      expect.unreachable('expected readTraderEnv to throw');
    } catch (err) {
      expect((err as Error).message).not.toContain(secretUri);
      expect((err as Error).message).not.toContain('super_secret_password');
    }
  });
});

describe('traderMarkets', () => {
  it('converts symbol list to tape market format', () => {
    expect(traderMarkets(['BTCUSDT', 'ETHUSDT'])).toEqual([
      { coin: 'BTC', lighterMarketId: 0, binanceSymbol: 'BTCUSDT' },
      { coin: 'ETH', lighterMarketId: 0, binanceSymbol: 'ETHUSDT' },
    ]);
  });

  it('throws for symbols that do not end in USDT', () => {
    expect(() => traderMarkets(['BTC'])).toThrow(/USDT/);
    expect(() => traderMarkets(['BTCUSD'])).toThrow(/USDT/);
    expect(() => traderMarkets(['USDT'])).toThrow(/USDT/);
    expect(() => traderMarkets(['SOLUSDC'])).toThrow(/USDT/);
  });
});

describe('traderEngineConfig and TRADER_BROKER_CONFIG', () => {
  it('has sixteen books in the order control, p1a, t80, t80d, pc90, pc90d, mt90, mt90d, stf, stfd, t80t, t80e, t80x, pc90p, t80ep, manual: each rule trades its own book with the control`s balance, margin and caps', () => {
    const config = traderEngineConfig();
    expect(config.books.map((b) => b.book)).toEqual([
      'control',
      'p1a',
      't80',
      't80d',
      'pc90',
      'pc90d',
      'mt90',
      'mt90d',
      'stf',
      'stfd',
      't80t',
      't80e',
      't80x',
      'pc90p',
      't80ep',
      'manual',
    ]);

    expect(config.books[0].startBalance).toBe(1000);
    expect(config.books[0].margin.leverage).toBe(1);
    expect(config.books[0].rule).toEqual(CONTROL_RULE);

    expect(config.books[1].rule).toEqual(P1A_RULE);
    expect(config.books[1].rule?.book).toBe('p1a');
    expect(config.books[1].startBalance).toBe(config.books[0].startBalance);
    expect(config.books[1].margin).toEqual(config.books[0].margin);
    expect(config.books[1].caps).toEqual(config.books[0].caps);

    // The T80 twins: the static before the dynamic, each in its own account with the control's terms.
    expect(config.books[2].rule).toEqual(T80_RULE);
    expect(config.books[3].rule).toEqual(T80D_RULE);
    // The PC90 twins (engine version 4): the static before the dynamic, after the T80 twins.
    expect(config.books[4].rule).toEqual(PC90_RULE);
    expect(config.books[5].rule).toEqual(PC90D_RULE);
    // The MT90 twins (engine version 5): the static before the dynamic, after the PC90 twins.
    expect(config.books[6].rule).toEqual(MT90_RULE);
    expect(config.books[7].rule).toEqual(MT90D_RULE);
    // The STF twins (engine version 6): the static before the dynamic, after the MT90 twins.
    expect(config.books[8].rule).toEqual(STF_RULE);
    expect(config.books[9].rule).toEqual(STFD_RULE);
    // Engine version 8: t80t (trailing), t80e (episode), t80x (both).
    expect(config.books[10].rule).toEqual(T80T_RULE);
    expect(config.books[11].rule).toEqual(T80E_RULE);
    expect(config.books[12].rule).toEqual(T80X_RULE);
    // Engine version 9: pc90p (pc90d plus a target), t80ep (t80e plus a target).
    expect(config.books[13].rule).toEqual(PC90P_RULE);
    expect(config.books[14].rule).toEqual(T80EP_RULE);
    for (const i of [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]) {
      expect(config.books[i].rule?.book).toBe(config.books[i].book);
      expect(config.books[i].startBalance).toBe(config.books[0].startBalance);
      expect(config.books[i].margin).toEqual(config.books[0].margin);
      expect(config.books[i].caps).toEqual(config.books[0].caps);
    }

    // The manual book comes last and has no rule.
    expect(config.books[15].book).toBe('manual');
    expect(config.books[15].startBalance).toBe(1000);
    expect(config.books[15].margin.leverage).toBe(1);
    expect(config.books[15].rule).toBeNull();

    expect(config.engineVersion).toBe(ENGINE_VERSION);
    expect(config.symbols).toEqual([...SIGNAL_SYMBOLS]);
    expect(config.interval).toBe(CONTROL_RULE.interval);
  });

  it('the production broker config: 150 ms to reach the venue, an arrival judged on a quote at most 3 s later, an empty book', () => {
    expect(TRADER_BROKER_CONFIG).toMatchObject({ marketSlippageBps: 2, quoteStaleMs: 1500, ackLatencyMs: 150, maxFutureSkewMs: 100, maxArrivalGapMs: 3000 });
    expect(new PaperBroker(TRADER_BROKER_CONFIG).resting()).toEqual([]);
  });

  it('instantiates TraderEngine with fake deps and PaperBroker without throwing', () => {
    const broker = new PaperBroker(TRADER_BROKER_CONFIG);
    expect(broker).toBeDefined();

    const fakeDeps: EngineDeps = {
      store: {
        getEngineState: vi.fn(),
        patchEngineState: vi.fn(),
        acquireEngineLease: vi.fn(),
        renewEngineLease: vi.fn(),
        releaseEngineLease: vi.fn(),
        listPositions: vi.fn(),
        listClosedPositions: vi.fn(),
        listOrders: vi.fn(),
        closeOrder: vi.fn(),
        initAccount: vi.fn(),
        patchAccountDay: vi.fn(),
        sumRealised: vi.fn(),
        insertScore: vi.fn(),
        getScore: vi.fn(),
        setScoreSpot: vi.fn(),
        insertReading: vi.fn(),
        getReading: vi.fn(),
        listReadingWindow: vi.fn(),
        insertOrder: vi.fn(),
        insertFill: vi.fn(),
        patchPosition: vi.fn(),
        insertAudit: vi.fn(),
        insertFunding: vi.fn(),
        listFundingSince: vi.fn(),
      } as unknown as EngineDeps['store'],
      broker,
      quote: vi.fn(),
      scoreBars: vi.fn(),
      spotScores: vi.fn(),
      fetchFunding: vi.fn(),
      filters: () => new Map(),
      newId: () => 'fake-id',
      instanceId: 'engine-fake-0001',
      sleep: vi.fn(),
      log: vi.fn(),
      stopUnits: vi.fn(),
    };

    expect(() => new TraderEngine(traderEngineConfig(), fakeDeps)).not.toThrow();
    // The managed book has a protective stop: without the stop units the engine refuses to start.
    expect(() => new TraderEngine(traderEngineConfig(), { ...fakeDeps, stopUnits: undefined })).toThrow(
      'book t80d has a protective stop and the engine has no stopUnits dependency'
    );
  });
});

describe('toMarkQuote', () => {
  const baseValidState: QuoteState = {
    ok: true,
    bid: 100,
    ask: 101,
    bidSz: 1,
    askSz: 1,
    rt100: null,
    rt1000: null,
    rt5000: null,
    rt20000: null,
    exch: 890,
    recv: 900,
  };

  it('does not stamp a book as current when that symbol has been quiet too long', () => {
    // Other symbols keep the stream alive (streamAliveAt is fresh), this one last changed 59 s ago.
    const quiet = { ...baseValidState, recv: 1_000 };
    expect(toMarkQuote(quiet, 60_000, 59_900, 2000)).toEqual({ bid: 100, ask: 101, t: 1_000 });
    // Exactly at the limit it is still current, one millisecond past it is not.
    expect(toMarkQuote({ ...baseValidState, recv: 50_000 }, 60_000, 59_900, 2000)?.t).toBe(60_000);
    expect(toMarkQuote({ ...baseValidState, recv: 49_999 }, 60_000, 59_900, 2000)?.t).toBe(49_999);
    // The limit is a parameter.
    expect(toMarkQuote({ ...baseValidState, recv: 58_000 }, 60_000, 59_900, 2000, 1_000)?.t).toBe(58_000);
  });

  it('returns null when state is null or ok is false', () => {
    expect(toMarkQuote(null, 1000, 950, 2000)).toBeNull();
    expect(toMarkQuote({ ...baseValidState, ok: false }, 1000, 950, 2000)).toBeNull();
  });

  it('returns null when bid or ask is null or not finite', () => {
    expect(toMarkQuote({ ...baseValidState, bid: null }, 1000, 950, 2000)).toBeNull();
    expect(toMarkQuote({ ...baseValidState, ask: null }, 1000, 950, 2000)).toBeNull();
    expect(toMarkQuote({ ...baseValidState, bid: NaN }, 1000, 950, 2000)).toBeNull();
    expect(toMarkQuote({ ...baseValidState, ask: Infinity }, 1000, 950, 2000)).toBeNull();
  });

  it('returns null when bid <= 0 or ask <= bid', () => {
    expect(toMarkQuote({ ...baseValidState, bid: 0 }, 1000, 950, 2000)).toBeNull();
    expect(toMarkQuote({ ...baseValidState, bid: -1 }, 1000, 950, 2000)).toBeNull();
    expect(toMarkQuote({ ...baseValidState, bid: 100, ask: 100 }, 1000, 950, 2000)).toBeNull();
    expect(toMarkQuote({ ...baseValidState, bid: 101, ask: 100 }, 1000, 950, 2000)).toBeNull();
  });

  it('returns null when recv is null', () => {
    expect(toMarkQuote({ ...baseValidState, recv: null }, 1000, 950, 2000)).toBeNull();
  });

  it('returns now when stream is alive within aliveWithinMs', () => {
    expect(toMarkQuote(baseValidState, 1000, 950, 2000)).toEqual({
      bid: 100,
      ask: 101,
      t: 1000,
    });
  });

  it('returns recv when streamAliveAt is null or older than aliveWithinMs', () => {
    expect(toMarkQuote(baseValidState, 1000, null, 2000)).toEqual({
      bid: 100,
      ask: 101,
      t: 900,
    });
    expect(toMarkQuote(baseValidState, 1000 + 2001, 1000, 2000)).toEqual({
      bid: 100,
      ask: 101,
      t: 900,
    });
  });
});

describe('startLoop', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('calls fn once per interval', async () => {
    const calls: number[] = [];
    let fakeNow = 1000;
    const fn = vi.fn(async (now: number) => {
      calls.push(now);
    });
    const onError = vi.fn();
    const loop = startLoop(fn, {
      intervalMs: 1000,
      now: () => fakeNow,
      onError,
    });

    expect(calls).toHaveLength(0);

    fakeNow = 2000;
    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    expect(calls).toEqual([2000]);

    fakeNow = 3000;
    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    expect(calls).toEqual([2000, 3000]);

    await loop.stop();
  });

  it('does not overlap runs and skips intervals when a run is still going', async () => {
    let resolveRun: (() => void) | null = null;
    const runStarts: number[] = [];
    let fakeNow = 1000;
    const slowFn = vi.fn((now: number) => {
      runStarts.push(now);
      return new Promise<void>((resolve) => {
        resolveRun = resolve;
      });
    });
    const loop = startLoop(slowFn, {
      intervalMs: 1000,
      now: () => fakeNow,
      onError: vi.fn(),
    });

    // Interval 1: run 1 starts
    fakeNow = 2000;
    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    expect(runStarts).toEqual([2000]);

    // Interval 2, 3, 4: in-flight run is not finished, so calls are skipped
    fakeNow = 3000;
    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    fakeNow = 4000;
    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    fakeNow = 5000;
    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    expect(runStarts).toEqual([2000]);

    // Finish run 1
    resolveRun!();
    await Promise.resolve();
    await Promise.resolve();

    // Next interval runs fn
    fakeNow = 6000;
    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    expect(runStarts).toEqual([2000, 6000]);

    // Finish run 2 before stop
    resolveRun!();
    await Promise.resolve();

    await loop.stop();
  });

  it('routes fn error to onError and continues looping', async () => {
    const errors: unknown[] = [];
    let callCount = 0;
    const failFn = vi.fn(async () => {
      callCount++;
      if (callCount === 1) {
        throw new Error('tick boom');
      }
    });
    const loop = startLoop(failFn, {
      intervalMs: 1000,
      now: () => 12345,
      onError: (err) => errors.push(err),
    });

    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    await Promise.resolve();
    expect(errors).toHaveLength(1);
    expect((errors[0] as Error).message).toBe('tick boom');

    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    await Promise.resolve();
    expect(callCount).toBe(2);

    await loop.stop();
  });

  it('waits for run in flight on stop and triggers no further calls', async () => {
    let resolveRun: (() => void) | null = null;
    let runFinished = false;
    const inFlightFn = vi.fn(() => {
      return new Promise<void>((resolve) => {
        resolveRun = () => {
          runFinished = true;
          resolve();
        };
      });
    });
    const loop = startLoop(inFlightFn, {
      intervalMs: 1000,
      now: () => 12345,
      onError: vi.fn(),
    });

    vi.advanceTimersByTime(1000);
    await Promise.resolve();
    expect(inFlightFn).toHaveBeenCalledTimes(1);

    let stopResolved = false;
    const stopPromise = loop.stop().then(() => {
      stopResolved = true;
    });

    await Promise.resolve();
    expect(stopResolved).toBe(false);
    expect(runFinished).toBe(false);

    resolveRun!();
    await stopPromise;
    expect(stopResolved).toBe(true);
    expect(runFinished).toBe(true);

    vi.advanceTimersByTime(5000);
    await Promise.resolve();
    expect(inFlightFn).toHaveBeenCalledTimes(1);
  });
});

describe('startWithLease and traderEngineConfig (Brief 16 Part D)', () => {
  it('1. traderEngineConfig().leaseStaleMs is 180_000 and at least twice heartbeatEveryMs', () => {
    const config = traderEngineConfig();
    expect(config.leaseStaleMs).toBe(180_000);
    expect(config.leaseStaleMs).toBeGreaterThanOrEqual(2 * config.heartbeatEveryMs);
  });

  it('2. startWithLease: start succeeds at once (true, one call, no sleep, no log)', async () => {
    let startCalls = 0;
    const fakeEngine = {
      start: async () => {
        startCalls++;
      },
    };
    const sleepCalls: number[] = [];
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];

    const res = await startWithLease(fakeEngine, {
      now: () => 1000,
      sleep: async (ms) => {
        sleepCalls.push(ms);
      },
      isStopping: () => false,
      log: (event, data) => logs.push({ event, data }),
      retryMs: 15_000,
      logEveryMs: 60_000,
    });

    expect(res).toBe(true);
    expect(startCalls).toBe(1);
    expect(sleepCalls).toHaveLength(0);
    expect(logs).toHaveLength(0);
  });

  it('3. Held twice then free: true after three start calls, two sleeps of retryMs, lease-held logged once', async () => {
    let startCalls = 0;
    let clock = 1000;
    const fakeEngine = {
      start: async () => {
        startCalls++;
        if (startCalls <= 2) {
          throw new EngineLeaseHeldError('held');
        }
      },
    };
    const sleepCalls: number[] = [];
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];

    const res = await startWithLease(fakeEngine, {
      now: () => clock,
      sleep: async (ms) => {
        sleepCalls.push(ms);
        clock += ms;
      },
      isStopping: () => false,
      log: (event, data) => logs.push({ event, data }),
      retryMs: 15_000,
      logEveryMs: 60_000,
    });

    expect(res).toBe(true);
    expect(startCalls).toBe(3);
    expect(sleepCalls).toEqual([15_000, 15_000]);
    expect(logs.map((l) => l.event)).toEqual(['lease-held']);
  });

  it('4. Held for longer than logEveryMs (advance the fake clock in sleep): lease-held is logged again', async () => {
    let startCalls = 0;
    let clock = 1000;
    const fakeEngine = {
      start: async () => {
        startCalls++;
        if (startCalls <= 3) {
          throw new EngineLeaseHeldError('held');
        }
      },
    };
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];

    const res = await startWithLease(fakeEngine, {
      now: () => clock,
      sleep: async () => {
        clock += 70_000; // advance clock by more than logEveryMs (60_000)
      },
      isStopping: () => false,
      log: (event, data) => logs.push({ event, data }),
      retryMs: 15_000,
      logEveryMs: 60_000,
    });

    expect(res).toBe(true);
    expect(startCalls).toBe(4);
    expect(logs.filter((l) => l.event === 'lease-held').length).toBeGreaterThanOrEqual(2);
  });

  it('5. isStopping turns true during the first sleep: returns false, start was called once', async () => {
    let startCalls = 0;
    let stopping = false;
    const fakeEngine = {
      start: async () => {
        startCalls++;
        throw new EngineLeaseHeldError('held');
      },
    };
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];

    const res = await startWithLease(fakeEngine, {
      now: () => 1000,
      sleep: async () => {
        stopping = true;
      },
      isStopping: () => stopping,
      log: (event, data) => logs.push({ event, data }),
      retryMs: 15_000,
      logEveryMs: 60_000,
    });

    expect(res).toBe(false);
    expect(startCalls).toBe(1);
  });

  it('6. start throws a plain Error: startWithLease rejects with it, no sleep', async () => {
    let sleepCalled = false;
    const fakeEngine = {
      start: async () => {
        throw new Error('database connection exploded');
      },
    };

    await expect(
      startWithLease(fakeEngine, {
        now: () => 1000,
        sleep: async () => {
          sleepCalled = true;
        },
        isStopping: () => false,
        log: () => {},
        retryMs: 15_000,
        logEveryMs: 60_000,
      })
    ).rejects.toThrow('database connection exploded');

    expect(sleepCalled).toBe(false);
  });
});

describe('newEngineInstanceId', () => {
  it('returns a valid uuid string matching /^[A-Za-z0-9-]{8,64}$/', () => {
    const id1 = newEngineInstanceId();
    const id2 = newEngineInstanceId();
    expect(id1).toMatch(/^[A-Za-z0-9-]{8,64}$/);
    expect(id2).toMatch(/^[A-Za-z0-9-]{8,64}$/);
    expect(id1).not.toBe(id2);
  });
});

describe('createTickErrorHandler', () => {
  it('logs tick-error and does not call onLeaseLost for non-lease errors', () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const onLeaseLost = vi.fn();
    const handler = createTickErrorHandler({
      log: (event, data) => logs.push({ event, data }),
      onLeaseLost,
    });

    handler(new Error('network glitch'));
    expect(logs).toEqual([{ event: 'tick-error', data: { error: 'network glitch' } }]);
    expect(onLeaseLost).not.toHaveBeenCalled();
  });

  it('handles EngineLeaseLostError: logs lease-lost and calls onLeaseLost once, ignores subsequent errors', () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const onLeaseLost = vi.fn();
    const handler = createTickErrorHandler({
      log: (event, data) => logs.push({ event, data }),
      onLeaseLost,
    });

    // First lease lost error
    handler(new EngineLeaseLostError('lease gone'));
    expect(logs).toEqual([{ event: 'lease-lost', data: undefined }]);
    expect(onLeaseLost).toHaveBeenCalledTimes(1);

    // Second lease lost error: ignored
    handler(new EngineLeaseLostError('lease gone again'));
    expect(logs).toHaveLength(1);
    expect(onLeaseLost).toHaveBeenCalledTimes(1);

    // Non-lease error after lease lost: ignored
    handler(new Error('subsequent tick failure'));
    expect(logs).toHaveLength(1);
    expect(onLeaseLost).toHaveBeenCalledTimes(1);
  });
});

describe('releaseOnStop', () => {
  it('logs lease-released when release resolves true', async () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const engine = {
      release: vi.fn().mockResolvedValue(true),
    };

    await releaseOnStop(engine, {
      log: (event, data) => logs.push({ event, data }),
      timeoutMs: 1000,
    });

    expect(engine.release).toHaveBeenCalledTimes(1);
    expect(logs).toEqual([{ event: 'lease-released', data: undefined }]);
  });

  it('does not log lease-released or release-error when release resolves false', async () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const engine = {
      release: vi.fn().mockResolvedValue(false),
    };

    await releaseOnStop(engine, {
      log: (event, data) => logs.push({ event, data }),
      timeoutMs: 1000,
    });

    expect(engine.release).toHaveBeenCalledTimes(1);
    expect(logs).toHaveLength(0);
  });

  it('logs release-error when release rejects, does not throw', async () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const engine = {
      release: vi.fn().mockRejectedValue(new Error('store unavailable')),
    };

    await expect(
      releaseOnStop(engine, {
        log: (event, data) => logs.push({ event, data }),
        timeoutMs: 1000,
      })
    ).resolves.not.toThrow();

    expect(logs).toEqual([{ event: 'lease-release-error', data: { error: 'store unavailable' } }]);
  });

  it('logs release-error on timeout when release hangs past timeoutMs, does not throw', async () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const engine = {
      release: () => new Promise<boolean>(() => {}), // never settles
    };

    await expect(
      releaseOnStop(engine, {
        log: (event, data) => logs.push({ event, data }),
        timeoutMs: 50,
      })
    ).resolves.not.toThrow();

    expect(logs).toHaveLength(1);
    expect(logs[0].event).toBe('lease-release-error');
    expect((logs[0].data as Record<string, unknown>).error).toContain('timed out after 50 ms');
  });
});

describe('stopEngine', () => {
  it('1. stopEngine order: with spies that record their calls and a stop and an idle that resolve later, the recorded order is stop, idle, release, and release is not called before idle has resolved', async () => {
    const order: string[] = [];
    let idleResolved = false;
    let releaseCalledBeforeIdleResolved = false;

    const loop = {
      stop: vi.fn(async () => {
        order.push('stop');
        await new Promise((res) => setTimeout(res, 20));
      }),
    };

    const engine = {
      idle: vi.fn(async () => {
        order.push('idle');
        await new Promise((res) => setTimeout(res, 20));
        idleResolved = true;
      }),
      release: vi.fn(async () => {
        if (!idleResolved) {
          releaseCalledBeforeIdleResolved = true;
        }
        order.push('release');
        return true;
      }),
    };

    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    await stopEngine(loop, engine, {
      log: (event, data) => logs.push({ event, data }),
      releaseTimeoutMs: 1000,
    });

    expect(order).toEqual(['stop', 'idle', 'release']);
    expect(releaseCalledBeforeIdleResolved).toBe(false);
    expect(engine.release).toHaveBeenCalledTimes(1);
    expect(logs).toEqual([{ event: 'lease-released', data: undefined }]);
  });

  it('2. stopEngine(null, null, ...) resolves and logs nothing. With a loop and a null engine only stop is called', async () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    await expect(
      stopEngine(null, null, {
        log: (event, data) => logs.push({ event, data }),
        releaseTimeoutMs: 1000,
      })
    ).resolves.not.toThrow();
    expect(logs).toHaveLength(0);

    const loop = {
      stop: vi.fn().mockResolvedValue(undefined),
    };
    await expect(
      stopEngine(loop, null, {
        log: (event, data) => logs.push({ event, data }),
        releaseTimeoutMs: 1000,
      })
    ).resolves.not.toThrow();
    expect(loop.stop).toHaveBeenCalledTimes(1);
    expect(logs).toHaveLength(0);
  });

  it('3. release rejecting: stopEngine resolves, lease-release-error is logged', async () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const loop = {
      stop: vi.fn().mockResolvedValue(undefined),
    };
    const engine = {
      idle: vi.fn().mockResolvedValue(undefined),
      release: vi.fn().mockRejectedValue(new Error('mongo connection failed')),
    };

    await expect(
      stopEngine(loop, engine, {
        log: (event, data) => logs.push({ event, data }),
        releaseTimeoutMs: 1000,
      })
    ).resolves.not.toThrow();

    expect(logs).toEqual([{ event: 'lease-release-error', data: { error: 'mongo connection failed' } }]);
  });

  it('4. stop rejecting: stopEngine rejects with that error and release is NOT called (a loop that could not be stopped may still tick)', async () => {
    const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
    const loop = {
      stop: vi.fn().mockRejectedValue(new Error('loop stop failed')),
    };
    const engine = {
      idle: vi.fn().mockResolvedValue(undefined),
      release: vi.fn().mockResolvedValue(true),
    };

    await expect(
      stopEngine(loop, engine, {
        log: (event, data) => logs.push({ event, data }),
        releaseTimeoutMs: 1000,
      })
    ).rejects.toThrow('loop stop failed');

    expect(engine.release).not.toHaveBeenCalled();
    expect(logs).toHaveLength(0);
  });
});

describe('source check', () => {
  it('contains none of binance-demo, apiKey, signature, /fapi/v1/order', () => {
    const source = fs.readFileSync(path.resolve(__dirname, 'trader-engine.ts'), 'utf8');
    expect(source).not.toContain('binance-demo');
    expect(source).not.toContain('apiKey');
    expect(source).not.toContain('signature');
    expect(source).not.toContain('/fapi/v1/order');
  });
});
