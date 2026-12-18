/**
 * Trader signals service: long-running process around SignalNotifier,
 * and send-test subcommand that sends one test message to the private channel.
 *
 * Started with (an argument is required, so a bare call can never start a second notifier):
 *   node_modules/.bin/tsx scripts/ops/trader-signals.ts service
 *   node_modules/.bin/tsx scripts/ops/trader-signals.ts send-test
 *
 * Environment variables:
 *   MONGODB_URI                 required, database connection string
 *   TELEGRAM_BOT_TOKEN          bot token
 *   TELEGRAM_SIGNAL_CHAT_ID     channel chat id
 *   TRADER_SIGNALS_TICK_MS      default 1000, whole number 250 to 60000
 *   NODE_DEBUG                  must not be set when using Telegram credentials
 */

import { randomUUID } from 'node:crypto';
import mongoose from 'mongoose';
import { connectDB } from '@/lib/mongodb';
import { fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import { ENGINE_VERSION } from '@/lib/trader/version';
import * as traderStore from '@/lib/trader/store';
import * as demoStore from '@/lib/trader/demo/store';
import { getLiveTrade } from '@/lib/trader/live/trade-store';
import { listLiveOrdersOfTrade } from '@/lib/trader/live/order-store';
import * as signalsStore from '@/lib/trader/signals/store';
import {
  CREDENTIALS_RETRY_MS,
  SignalNotifier,
  type NotifierDeps,
  type NotifierStore,
  type SignalSender,
} from '@/lib/trader/signals/notifier';
import {
  POSTING_RULES,
  SIGNAL_RULES,
  SIGNAL_CALLER,
  SIGNAL_CONFIG_DEFAULTS,
  type SignalConfig,
  type SignalMode,
  type TraderSignalPostRecord,
} from '@/lib/trader/signals/types';
import {
  isTelegramRefusal,
  telegramFromEnv,
} from '@/lib/trader/signals/telegram';
import * as compositeReasons from '@/lib/trader/signals/reasons';
import * as trendReasons from '@/lib/trader/signals/reasons-trend';
import * as price4Reasons from '@/lib/trader/signals/reasons-price4';
import type { TraderPositionRecord } from '@/lib/trader/types';
import { formatTestMessage } from '@/lib/trader/signals/format';

export interface SignalsEnv {
  /** TRADER_SIGNALS_TICK_MS, a whole number from 250 to 60000, default 1000. Anything else throws a RangeError naming the variable (never its value). */
  tickMs: number;
  /** True when NODE_DEBUG is set to anything that is not empty. Fetch debugging prints request addresses, and a Telegram address holds the token. */
  nodeDebug: boolean;
}

export function readSignalsEnv(env: Record<string, string | undefined> = process.env): SignalsEnv {
  const rawTick = env.TRADER_SIGNALS_TICK_MS;
  let tickMs = 1000;
  if (rawTick !== undefined && rawTick !== '') {
    if (!/^\d+$/.test(rawTick)) {
      throw new RangeError('TRADER_SIGNALS_TICK_MS must be a whole number from 250 to 60000');
    }
    const val = Number(rawTick);
    if (val < 250 || val > 60000) {
      throw new RangeError('TRADER_SIGNALS_TICK_MS must be a whole number from 250 to 60000');
    }
    tickMs = val;
  }
  const nodeDebug = Boolean(env.NODE_DEBUG && env.NODE_DEBUG.length > 0);
  return { tickMs, nodeDebug };
}

/** The notifier limits: SIGNAL_CONFIG_DEFAULTS, unchanged. One place, so a test can pin it. */
export function signalNotifierConfig(): SignalConfig {
  return { ...SIGNAL_CONFIG_DEFAULTS };
}

/**
 * 'service' for exactly ['service'], 'send-test' for exactly ['send-test']. Anything else, no
 * argument included, throws a RangeError whose message is the usage line: a bare call inside the
 * running container must not start a second notifier beside the first.
 */
export function parseSignalsArgs(argv: readonly string[]): 'service' | 'send-test' {
  if (argv.length === 1 && argv[0] === 'service') {
    return 'service';
  }
  if (argv.length === 1 && argv[0] === 'send-test') {
    return 'send-test';
  }
  throw new RangeError('Usage: trader-signals.ts service | send-test');
}

/** The reasons of a signal, built for what its rule reads: the trend alone, the four price categories of the price composite, or the v8 composite. */
export function buildReasonsFor(input: Parameters<NotifierDeps['reasons']>[0]): ReturnType<NotifierDeps['reasons']> {
  const { focus, ...args } = input;
  if (focus === 'trend') {
    return trendReasons.buildTrendReasons(args);
  }
  if (focus === 'price4') {
    return price4Reasons.buildPrice4Reasons(args);
  }
  return compositeReasons.buildSignalReasons(args);
}

/** The paper reads, the demo read, the follower's two read-only reads and the signal store bound into the notifier store interface. */
export function buildNotifierStore(): NotifierStore {
  return {
    listPaperPositions: async (q) => {
      // One read per POSTING book (owner 2026-11-24: the other rules post no new signal), in the order of
      // SIGNAL_RULES, then oldest entry first. Signals already posted for the other books keep their replies:
      // they are tracked from the stored signal rows, not from this read.
      const positions: TraderPositionRecord[] = [];
      for (const rule of POSTING_RULES) {
        positions.push(
          ...(await traderStore.listPositions({
            book: rule.book,
            fromMs: q.fromMs,
            limit: 1000,
          }))
        );
      }
      return positions.sort((a, b) => a.entryT - b.entryT);
    },
    getPaperPosition: traderStore.getPosition,
    findPaperOrder: async (q) => {
      // Only the books that post: an order is looked for in its position's own book.
      const rule = SIGNAL_RULES.find((r) => r.book === q.book);
      if (!rule) {
        return null;
      }
      const orders = await traderStore.listOrders({
        book: rule.book,
        symbol: q.symbol,
        status: 'filled',
        limit: 1000,
      });
      return orders.find((o) => o.positionId === q.positionId && o.role === q.role) ?? null;
    },
    getScore: traderStore.getScore,
    getDemoOrder: demoStore.getDemoOrder,
    getLiveTrade,
    listLiveOrdersOfTrade,
    insertSignal: signalsStore.insertSignal,
    getSignalsByPositionIds: signalsStore.getSignalsByPositionIds,
    listUnfinishedSignals: signalsStore.listUnfinishedSignals,
    listClosedSignals: signalsStore.listClosedSignals,
    setSignalLevels: signalsStore.setSignalLevels,
    setSignalReasons: signalsStore.setSignalReasons,
    recordSignalTouches: signalsStore.recordSignalTouches,
    setSignalDemoFill: signalsStore.setSignalDemoFill,
    closeSignal: signalsStore.closeSignal,
    finishSignal: signalsStore.finishSignal,
    insertSignalPost: signalsStore.insertSignalPost,
    getSignalPost: signalsStore.getSignalPost,
    listDueSignalPosts: signalsStore.listDueSignalPosts,
    claimSignalPost: signalsStore.claimSignalPost,
    recordSignalPostSent: signalsStore.recordSignalPostSent,
    recordSignalPostOutcome: signalsStore.recordSignalPostOutcome,
    releaseStaleSignalPosts: signalsStore.releaseStaleSignalPosts,
    skipSignalPost: signalsStore.skipSignalPost,
    getSignalState: signalsStore.getSignalState,
    signalHeartbeat: signalsStore.signalHeartbeat,
    ensureSignalSince: signalsStore.ensureSignalSince,
    setSignalLegendMessageId: signalsStore.setSignalLegendMessageId,
    recordSignalSendOk: signalsStore.recordSignalSendOk,
    recordSignalError: signalsStore.recordSignalError,
  };
}

/** A Telegram client as the service needs it. TelegramClient satisfies it. */
export type ServiceSender = SignalSender & {
  getMe(): Promise<{ id: number; username: string | null }>;
  /** Resolves when the bot can see the configured chat. */
  checkChat(): Promise<void>;
};

/** Refusals that say the token, the chat id or the bot's place in the chat is wrong. Waiting 30 s does not change them. */
const CREDENTIAL_STATUSES: readonly number[] = [400, 401, 403, 404];

export interface ServiceNotifier {
  tick(now: number): Promise<void>;
  getMode(): SignalMode;
  setMode(mode: SignalMode): void;
}

export interface ServiceDeps {
  log: (event: string, data?: Record<string, unknown>) => void;
  connect(): Promise<void>;
  disconnect(): Promise<void>;
  ensureIndexes(): Promise<void>;
  /** The sender from the environment: a client, or the reason there is none. */
  makeSender(): { sender: ServiceSender | null; reason: 'missing' | 'invalid' | null };
  makeNotifier(config: SignalConfig, parts: { sender: ServiceSender | null; instanceId: string }): ServiceNotifier;
  getState(): Promise<{ mode: SignalMode | null; muted: boolean }>;
  /** Wall clock, epoch ms. */
  now(): number;
  /** A clock that never jumps, ms. */
  monotonicMs(): number;
  newInstanceId(): string;
  /** Registers the stop handler (SIGTERM and SIGINT in production). Called once. */
  onStop(handler: () => void): void;
}

export const TICK_STUCK_MS = 120_000;
export const TELEGRAM_RETRY_MS = 30_000;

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

/** The whole life of the service. Resolves with the process exit code. */
export async function runService(env: SignalsEnv, deps: ServiceDeps): Promise<number> {
  deps.log('starting', { tickMs: env.tickMs, nodeDebug: env.nodeDebug });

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
    const error = (err instanceof Error ? err.message : String(err)).slice(0, 300);
    deps.log('start-error', { error });
    return 1;
  }

  try {
    await deps.ensureIndexes();
  } catch (err) {
    const error = (err instanceof Error ? err.message : String(err)).slice(0, 300);
    deps.log('indexes-failed', { error });
    await deps.disconnect().catch(() => {});
    return 1;
  }

  const instanceId = deps.newInstanceId();

  let sender: ServiceSender | null = null;
  if (env.nodeDebug) {
    deps.log('node-debug-set');
    while (!stop.requested) {
      await sleepInterruptible(30_000);
    }
    await deps.disconnect().catch(() => {});
    return 0;
  }

  const made = deps.makeSender();
  if (made.reason === 'invalid') {
    deps.log('credentials-invalid');
    while (!stop.requested) {
      await sleepInterruptible(30_000);
    }
    await deps.disconnect().catch(() => {});
    return 0;
  }

  if (made.reason === 'missing' || !made.sender) {
    deps.log('dry-run');
    sender = null;
  } else {
    sender = made.sender;
    while (!stop.requested) {
      try {
        // The token, then the chat: getMe alone would pass for a bot that is not in the channel.
        const me = await sender.getMe();
        await sender.checkChat();
        deps.log('credentials-ok', { username: me.username });
        break;
      } catch (err) {
        if (stop.requested) break;
        if (isTelegramRefusal(err) && err.retryAfterSec === null && CREDENTIAL_STATUSES.includes(err.status)) {
          deps.log('credentials-refused', {
            status: err.status,
            error: (err.message ?? String(err)).slice(0, 300),
          });
          await sleepInterruptible(CREDENTIALS_RETRY_MS);
        } else {
          deps.log('telegram-unreachable', {
            error: (err instanceof Error ? err.message : String(err)).slice(0, 300),
          });
          await sleepInterruptible(TELEGRAM_RETRY_MS);
        }
      }
    }

    if (stop.requested) {
      await deps.disconnect().catch(() => {});
      return 0;
    }
  }

  if (stop.requested) {
    await deps.disconnect().catch(() => {});
    return 0;
  }

  const notifier = deps.makeNotifier(signalNotifierConfig(), { sender, instanceId });
  deps.log('running', { mode: notifier.getMode() });

  let inFlightPromise: Promise<void> | null = null;
  let running = false;
  let tickStartedMono: number | null = null;
  let lastStatusAt = 0;
  const lastErrorLogByMsg = new Map<string, number>();
  let lastCredentialCheck: number | null = null;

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
          try {
            await withTimeout(deps.disconnect(), 5_000, 'disconnect');
          } catch {
            // dead database cannot hold the exit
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
        if (
          notifier.getMode() === 'bad_credentials' &&
          sender !== null &&
          (lastCredentialCheck === null || deps.monotonicMs() - lastCredentialCheck >= CREDENTIALS_RETRY_MS)
        ) {
          lastCredentialCheck = deps.monotonicMs();
          try {
            const me = await sender.getMe();
            await sender.checkChat();
            notifier.setMode('live');
            deps.log('credentials-ok', { username: me.username });
            lastCredentialCheck = null;
          } catch (meErr) {
            if (isTelegramRefusal(meErr) && meErr.retryAfterSec === null && CREDENTIAL_STATUSES.includes(meErr.status)) {
              deps.log('credentials-refused', {
                status: meErr.status,
                error: (meErr.message ?? String(meErr)).slice(0, 300),
              });
            } else {
              deps.log('telegram-unreachable', {
                error: (meErr instanceof Error ? meErr.message : String(meErr)).slice(0, 300),
              });
            }
          }
        }
        await notifier.tick(deps.now());
      } catch (err) {
        const error = (err instanceof Error ? err.message : String(err)).slice(0, 300);
        const at = deps.now();
        const lastErrAt = lastErrorLogByMsg.get(error) ?? 0;
        if (at - lastErrAt >= 60_000) {
          if (lastErrorLogByMsg.size >= 100) lastErrorLogByMsg.clear();
          lastErrorLogByMsg.set(error, at);
          deps.log('tick-error', { error });
        }
      }
      const at = deps.now();
      if (at - lastStatusAt >= 5 * 60 * 1000) {
        lastStatusAt = at;
        try {
          const st = await deps.getState();
          deps.log('status', {
            mode: st.mode,
            muted: st.muted,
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
    if (inFlightPromise) {
      try {
        await withTimeout(inFlightPromise, 20_000, 'in-flight tick');
      } catch {
        // The tick in flight did not finish in time.
      }
    }
    await deps.disconnect().catch(() => {});
    return 0;
  })();

  return Promise.race([normalStopPromise, watchdogPromise]);
}

export interface SendTestDeps {
  print: (line: string) => void;
  connect(): Promise<void>;
  disconnect(): Promise<void>;
  makeSender(): { sender: ServiceSender | null; reason: 'missing' | 'invalid' | null };
  insertSignalPost: typeof import('@/lib/trader/signals/store').insertSignalPost;
  recordSignalPostSent: typeof import('@/lib/trader/signals/store').recordSignalPostSent;
  recordSignalPostOutcome: typeof import('@/lib/trader/signals/store').recordSignalPostOutcome;
  appendAudit: typeof import('@/lib/trader/store').appendAudit;
  now(): number;
  newInstanceId(): string;
}

/** Sends one test message. Resolves with the exit code: 0 sent, 1 failed, 2 no usable credentials. */
export async function runSendTest(env: SignalsEnv, deps: SendTestDeps): Promise<number> {
  if (env.nodeDebug) {
    deps.print(
      JSON.stringify({
        ok: false,
        step: 'credentials',
        error: 'NODE_DEBUG is set: unset it, a Telegram address holds the token',
      })
    );
    return 2;
  }

  const made = deps.makeSender();
  if (made.reason === 'missing') {
    deps.print(
      JSON.stringify({
        ok: false,
        step: 'credentials',
        error: 'TELEGRAM_BOT_TOKEN and TELEGRAM_SIGNAL_CHAT_ID are not both set',
      })
    );
    return 2;
  }
  if (made.reason === 'invalid') {
    deps.print(
      JSON.stringify({
        ok: false,
        step: 'credentials',
        error: 'TELEGRAM_BOT_TOKEN or TELEGRAM_SIGNAL_CHAT_ID has an unexpected form',
      })
    );
    return 2;
  }
  if (!made.sender) {
    deps.print(
      JSON.stringify({
        ok: false,
        step: 'credentials',
        error: 'TELEGRAM_BOT_TOKEN and TELEGRAM_SIGNAL_CHAT_ID are not both set',
      })
    );
    return 2;
  }

  const sender = made.sender;

  try {
    await deps.connect();
  } catch (err) {
    const error = (err instanceof Error ? err.message : String(err)).slice(0, 300);
    deps.print(JSON.stringify({ ok: false, step: 'connect', error }));
    return 1;
  }

  try {
    let me: { id: number; username: string | null };
    try {
      me = await sender.getMe();
    } catch (err) {
      const error = (err instanceof Error ? err.message : String(err)).slice(0, 300);
      deps.print(JSON.stringify({ ok: false, step: 'getMe', error }));
      return 1;
    }

    const now = deps.now();
    const owner = deps.newInstanceId();
    const postKey = `test:${now}`;
    const text = formatTestMessage(now);
    const postRow: TraderSignalPostRecord = {
      postKey,
      positionId: null,
      kind: 'test',
      text,
      replyToKey: null,
      status: 'sending',
      notBefore: now,
      claimedBy: owner,
      claimedAt: now,
      attempts: 1,
      messageId: null,
      sentAt: null,
      lastError: null,
      createdAt: now,
      updatedAt: now,
    };

    const inserted = await deps.insertSignalPost(postRow);
    if (!inserted) {
      deps.print(
        JSON.stringify({
          ok: false,
          step: 'insert',
          error: 'a test post with this key exists, try again',
        })
      );
      return 1;
    }

    // Only the send itself is inside the try: a store error after a send that succeeded must not
    // be reported as a send of unknown outcome.
    let result: { messageId: number } | null = null;
    let sendError: unknown = null;
    try {
      result = await sender.sendMessage({ text });
    } catch (err) {
      sendError = err ?? new Error('sendMessage rejected without a reason');
    }

    if (result === null) {
      if (isTelegramRefusal(sendError)) {
        const error = (sendError.message ?? String(sendError)).slice(0, 300);
        await deps.recordSignalPostOutcome({
          postKey,
          owner,
          now: deps.now(),
          status: 'failed',
          lastError: error,
        });
        deps.print(JSON.stringify({ ok: false, step: 'sendMessage', error }));
        return 1;
      }
      await deps.recordSignalPostOutcome({
        postKey,
        owner,
        now: deps.now(),
        status: 'failed',
        lastError: 'the outcome of the test send is not known',
      });
      deps.print(
        JSON.stringify({
          ok: false,
          step: 'sendMessage',
          error: 'outcome unknown: look at the channel',
        })
      );
      return 1;
    }

    // The message is on the channel from here on, whatever the bookkeeping does.
    try {
      const recorded = await deps.recordSignalPostSent({
        postKey,
        owner,
        messageId: result.messageId,
        now: deps.now(),
      });
      if (!recorded) {
        throw new Error('the post row was no longer claimed by this run');
      }
      await deps.appendAudit({
        t: now,
        kind: 'signals_send_test',
        caller: SIGNAL_CALLER,
        engineVersion: ENGINE_VERSION,
        book: null,
        symbol: null,
        detail: { postKey, messageId: result.messageId },
      });
    } catch (err) {
      const error = (err instanceof Error ? err.message : String(err)).slice(0, 300);
      deps.print(JSON.stringify({ ok: true, bot: me.username, messageId: result.messageId, recorded: false, error }));
      return 1;
    }
    deps.print(
      JSON.stringify({
        ok: true,
        bot: me.username,
        messageId: result.messageId,
      })
    );
    return 0;
  } catch (err) {
    // A store error on the way: still exactly one line.
    const error = (err instanceof Error ? err.message : String(err)).slice(0, 300);
    deps.print(JSON.stringify({ ok: false, step: 'store', error }));
    return 1;
  } finally {
    await deps.disconnect().catch(() => {});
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

/** What the production notifier runs on: the stores, the perpetual klines, the reasons of both rules. */
export function notifierDeps(
  parts: { sender: SignalSender | null; instanceId: string },
  log: (event: string, data?: Record<string, unknown>) => void
): NotifierDeps {
  return {
    store: buildNotifierStore(),
    fetchBars: fetchPerpKlinesOhlcv,
    sender: parts.sender,
    reasons: buildReasonsFor,
    instanceId: parts.instanceId,
    log,
  };
}

export function productionDeps(
  logger: (event: string, data?: Record<string, unknown>) => void = makeLogger()
): ServiceDeps {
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
    ensureIndexes: async () => {
      await signalsStore.ensureSignalIndexes();
    },
    makeSender: () => {
      const made = telegramFromEnv(process.env);
      return { sender: made.client, reason: made.reason };
    },
    makeNotifier: (config, parts) => {
      return new SignalNotifier(config, notifierDeps(parts, log));
    },
    getState: async () => {
      const st = await signalsStore.getSignalState();
      return {
        mode: st.mode,
        muted: st.muted,
      };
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

export function productionSendTestDeps(): SendTestDeps {
  return {
    print: (line: string) => {
      process.stdout.write(`${line}\n`);
    },
    connect: async () => {
      mongoose.set('autoIndex', false);
      mongoose.set('autoCreate', false);
      await connectDB();
    },
    disconnect: async () => {
      await mongoose.disconnect();
    },
    makeSender: () => {
      const made = telegramFromEnv(process.env);
      return { sender: made.client, reason: made.reason };
    },
    insertSignalPost: signalsStore.insertSignalPost,
    recordSignalPostSent: signalsStore.recordSignalPostSent,
    recordSignalPostOutcome: signalsStore.recordSignalPostOutcome,
    appendAudit: traderStore.appendAudit,
    now: () => Date.now(),
    newInstanceId: () => randomUUID(),
  };
}

export async function main(argv: readonly string[] = process.argv.slice(2)): Promise<number> {
  let mode: 'service' | 'send-test';
  let env: SignalsEnv;
  try {
    mode = parseSignalsArgs(argv);
    env = readSignalsEnv(process.env);
  } catch (err) {
    // A wrong call or a wrong setting: the usage or the variable's name, and code 2.
    console.error((err instanceof Error ? err.message : String(err)).slice(0, 300));
    return 2;
  }
  if (mode === 'send-test') {
    return runSendTest(env, productionSendTestDeps());
  }
  return runService(env, productionDeps());
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((err) => {
      const msg = (err instanceof Error ? err.message : String(err)).slice(0, 300);
      console.error(JSON.stringify({ event: 'fatal', error: msg }));
      process.exit(1);
    });
}
