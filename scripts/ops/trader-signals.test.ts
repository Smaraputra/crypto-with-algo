// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  readSignalsEnv,
  signalNotifierConfig,
  parseSignalsArgs,
  buildNotifierStore,
  buildReasonsFor,
  notifierDeps,
  runService,
  runSendTest,
  TICK_STUCK_MS,
  TELEGRAM_RETRY_MS,
  type ServiceDeps,
  type ServiceSender,
  type ServiceNotifier,
  type SendTestDeps,
} from './trader-signals';
import {
  CREDENTIALS_RETRY_MS,
} from '@/lib/trader/signals/notifier';
import {
  SIGNAL_CONFIG_DEFAULTS,
  type SignalMode,
  type TraderSignalPostRecord,
} from '@/lib/trader/signals/types';
import {
  TelegramApiError,
  TelegramUnknownOutcomeError,
} from '@/lib/trader/signals/telegram';
import { formatTestMessage } from '@/lib/trader/signals/format';
import { ENGINE_VERSION } from '@/lib/trader/version';
import * as binanceFutures from '@/lib/binance-futures';
import * as traderStore from '@/lib/trader/store';
import * as demoStore from '@/lib/trader/demo/store';
import * as liveTradeStore from '@/lib/trader/live/trade-store';
import * as liveOrderStore from '@/lib/trader/live/order-store';
import * as signalsStore from '@/lib/trader/signals/store';
import * as compositeReasons from '@/lib/trader/signals/reasons';
import * as trendReasons from '@/lib/trader/signals/reasons-trend';
import * as price4Reasons from '@/lib/trader/signals/reasons-price4';
import type { TraderOrderRecord, TraderPositionRecord } from '@/lib/trader/types';

const FAKE_TOKEN = 'bot1234567:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';
const FORBIDDEN_KEYS = ['token', 'chatId', 'chat_id', 'text'];

const allLoggedLines: Array<{ event: string; data?: Record<string, unknown> }> = [];
const allPrintedLines: string[] = [];

describe('scripts/ops/trader-signals.ts', () => {
  afterEach(() => {
    for (const logItem of allLoggedLines) {
      if (logItem.data) {
        for (const key of FORBIDDEN_KEYS) {
          expect(key in logItem.data, `log data should not have key '${key}'`).toBe(false);
        }
        const str = JSON.stringify(logItem.data);
        expect(str).not.toContain(FAKE_TOKEN);
        expect(str).not.toContain('AAAAAAAA');
      }
    }

    for (const line of allPrintedLines) {
      expect(line).not.toContain(FAKE_TOKEN);
      expect(line).not.toContain('AAAAAAAA');
      try {
        const parsed = JSON.parse(line);
        if (parsed && typeof parsed === 'object') {
          for (const key of FORBIDDEN_KEYS) {
            expect(key in parsed, `printed line should not have key '${key}'`).toBe(false);
          }
        }
      } catch {
        // Not a JSON object
      }
    }

    allLoggedLines.length = 0;
    allPrintedLines.length = 0;
  });

  describe('test 1: readSignalsEnv', () => {
    it('1. readSignalsEnv: the default is 1000. 250 and 60000 are accepted. 249, 60001, abc, 1e3 and -5 each throw a RangeError whose message names TRADER_SIGNALS_TICK_MS and does not contain the value. nodeDebug is true for NODE_DEBUG of fetch, http,net and x, false when it is unset or empty.', () => {
      expect(readSignalsEnv({}).tickMs).toBe(1000);
      expect(readSignalsEnv({ TRADER_SIGNALS_TICK_MS: '' }).tickMs).toBe(1000);
      expect(readSignalsEnv({ TRADER_SIGNALS_TICK_MS: '250' }).tickMs).toBe(250);
      expect(readSignalsEnv({ TRADER_SIGNALS_TICK_MS: '60000' }).tickMs).toBe(60000);

      for (const bad of ['249', '60001', 'abc', '1e3', '-5']) {
        try {
          readSignalsEnv({ TRADER_SIGNALS_TICK_MS: bad });
          expect.unreachable(`Expected readSignalsEnv to throw RangeError for ${bad}`);
        } catch (err) {
          expect(err).toBeInstanceOf(RangeError);
          const msg = (err as Error).message;
          expect(msg).toContain('TRADER_SIGNALS_TICK_MS');
          expect(msg).not.toContain(bad);
        }
      }

      expect(readSignalsEnv({ NODE_DEBUG: 'fetch' }).nodeDebug).toBe(true);
      expect(readSignalsEnv({ NODE_DEBUG: 'http,net' }).nodeDebug).toBe(true);
      expect(readSignalsEnv({ NODE_DEBUG: 'x' }).nodeDebug).toBe(true);
      expect(readSignalsEnv({ NODE_DEBUG: '' }).nodeDebug).toBe(false);
      expect(readSignalsEnv({}).nodeDebug).toBe(false);
    });
  });

  describe('test 2: signalNotifierConfig', () => {
    it('2. signalNotifierConfig() deeply equals SIGNAL_CONFIG_DEFAULTS.', () => {
      expect(signalNotifierConfig()).toEqual(SIGNAL_CONFIG_DEFAULTS);
    });
  });

  describe('test 3: parseSignalsArgs', () => {
    it('3. parseSignalsArgs: [service] is service, [send-test] is send-test. No argument, [send-test, x], [service, x], [start] and [--help] each throw a RangeError with the usage line.', () => {
      expect(parseSignalsArgs(['service'])).toBe('service');
      expect(parseSignalsArgs(['send-test'])).toBe('send-test');

      for (const badArgs of [[], ['send-test', 'x'], ['service', 'x'], ['start'], ['--help'], ['']]) {
        expect(() => parseSignalsArgs(badArgs)).toThrow(RangeError);
        expect(() => parseSignalsArgs(badArgs)).toThrow('Usage: trader-signals.ts service | send-test');
      }
    });
  });

  describe('test 4: connect and ensureIndexes failures', () => {
    it('4. connect rejects: resolves 1, nothing else of deps but log and onStop was called. ensureIndexes rejects: resolves 1 and disconnect was called.', async () => {
      const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
      const log = (event: string, data?: Record<string, unknown>) => {
        logs.push({ event, data });
        allLoggedLines.push({ event, data });
      };

      const connectRejectDeps: ServiceDeps = {
        log,
        connect: vi.fn().mockRejectedValue(new Error('mongo connection failed')),
        disconnect: vi.fn().mockResolvedValue(undefined),
        ensureIndexes: vi.fn().mockResolvedValue(undefined),
        makeSender: vi.fn(),
        makeNotifier: vi.fn(),
        getState: vi.fn().mockResolvedValue({ mode: null, muted: false }),
        now: () => 1000,
        monotonicMs: () => 100,
        newInstanceId: () => 'inst-test-1234',
        onStop: vi.fn(),
      };

      const resConnect = await runService({ tickMs: 1000, nodeDebug: false }, connectRejectDeps);
      expect(resConnect).toBe(1);
      expect(logs.some((l) => l.event === 'start-error')).toBe(true);
      expect(connectRejectDeps.onStop).toHaveBeenCalledTimes(1);
      expect(connectRejectDeps.ensureIndexes).not.toHaveBeenCalled();
      expect(connectRejectDeps.makeSender).not.toHaveBeenCalled();
      expect(connectRejectDeps.makeNotifier).not.toHaveBeenCalled();
      expect(connectRejectDeps.disconnect).not.toHaveBeenCalled();

      logs.length = 0;
      const indexRejectDeps: ServiceDeps = {
        log,
        connect: vi.fn().mockResolvedValue(undefined),
        disconnect: vi.fn().mockResolvedValue(undefined),
        ensureIndexes: vi.fn().mockRejectedValue(new Error('index build failed')),
        makeSender: vi.fn(),
        makeNotifier: vi.fn(),
        getState: vi.fn().mockResolvedValue({ mode: null, muted: false }),
        now: () => 1000,
        monotonicMs: () => 100,
        newInstanceId: () => 'inst-test-1234',
        onStop: vi.fn(),
      };

      const resIndex = await runService({ tickMs: 1000, nodeDebug: false }, indexRejectDeps);
      expect(resIndex).toBe(1);
      expect(logs.some((l) => l.event === 'indexes-failed')).toBe(true);
      expect(indexRejectDeps.disconnect).toHaveBeenCalledTimes(1);
      expect(indexRejectDeps.makeSender).not.toHaveBeenCalled();
      expect(indexRejectDeps.makeNotifier).not.toHaveBeenCalled();
    });
  });

  describe('runService core behaviors', () => {
    beforeEach(() => {
      vi.useFakeTimers();
    });

    function createHarness(options?: {
      sender?: ServiceSender | null;
      senderReason?: 'missing' | 'invalid' | null;
      initialMode?: SignalMode;
      initialMuted?: boolean;
    }) {
      let wallTime = 1_000_000;
      let monoTime = 10_000;
      let currentMode: SignalMode = options?.initialMode ?? 'live';
      let currentMuted = options?.initialMuted ?? false;
      const ticksRecorded: number[] = [];
      const logs: Array<{ event: string; data?: Record<string, unknown> }> = [];
      let stopHandler: (() => void) | null = null;

      const log = (event: string, data?: Record<string, unknown>) => {
        logs.push({ event, data });
        allLoggedLines.push({ event, data });
      };

      const fakeNotifier: ServiceNotifier = {
        tick: vi.fn().mockImplementation(async (now: number) => {
          ticksRecorded.push(now);
        }),
        getMode: () => currentMode,
        setMode: vi.fn().mockImplementation((m: SignalMode) => {
          currentMode = m;
        }),
      };

      const makeNotifierMock = vi.fn().mockReturnValue(fakeNotifier);
      const makeSenderMock = vi.fn().mockReturnValue({
        sender: options?.sender !== undefined ? options.sender : null,
        reason: options?.senderReason !== undefined ? options.senderReason : null,
      });

      const deps: ServiceDeps = {
        log,
        connect: vi.fn().mockResolvedValue(undefined),
        disconnect: vi.fn().mockResolvedValue(undefined),
        ensureIndexes: vi.fn().mockResolvedValue(undefined),
        makeSender: makeSenderMock,
        makeNotifier: makeNotifierMock,
        getState: vi.fn().mockImplementation(async () => ({ mode: currentMode, muted: currentMuted })),
        now: () => wallTime,
        monotonicMs: () => monoTime,
        newInstanceId: () => 'inst-test-1234',
        onStop: (h) => {
          stopHandler = h;
        },
      };

      const advanceTime = async (ms: number) => {
        wallTime += ms;
        monoTime += ms;
        await vi.advanceTimersByTimeAsync(ms);
      };

      return {
        deps,
        logs,
        ticksRecorded,
        fakeNotifier,
        advanceTime,
        fireStop: () => {
          if (stopHandler) stopHandler();
        },
        setMode: (m: SignalMode) => {
          currentMode = m;
        },
        setMuted: (muted: boolean) => {
          currentMuted = muted;
        },
      };
    }

    it('5. Missing credentials: makeNotifier gets sender: null, ticks run with the values of deps.now(), getMe is never called, dry-run is logged. A stop resolves 0 and disconnects.', async () => {
      const harness = createHarness({ sender: null, senderReason: 'missing' });
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);

      await harness.advanceTime(0);
      expect(harness.logs.some((l) => l.event === 'dry-run')).toBe(true);
      expect(harness.deps.makeNotifier).toHaveBeenCalledWith(
        expect.anything(),
        expect.objectContaining({ sender: null, instanceId: 'inst-test-1234' })
      );

      await harness.advanceTime(1000);
      expect(harness.ticksRecorded).toContain(1001000);
      await harness.advanceTime(1000);
      expect(harness.ticksRecorded).toContain(1002000);

      harness.fireStop();
      await harness.advanceTime(0);
      const code = await runPromise;
      expect(code).toBe(0);
      expect(harness.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('6. Invalid credentials: credentials-invalid is logged, makeNotifier is never called, no tick runs over 10 minutes of fake time, and a stop resolves 0.', async () => {
      const harness = createHarness({ sender: null, senderReason: 'invalid' });
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);

      await harness.advanceTime(0);
      expect(harness.logs.some((l) => l.event === 'credentials-invalid')).toBe(true);

      // Over 10 minutes of fake time
      await harness.advanceTime(10 * 60 * 1000);
      expect(harness.deps.makeNotifier).not.toHaveBeenCalled();
      expect(harness.ticksRecorded).toHaveLength(0);

      harness.fireStop();
      await harness.advanceTime(0);
      const code = await runPromise;
      expect(code).toBe(0);
      expect(harness.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('7. nodeDebug true with a usable sender: makeSender is NEVER called, node-debug-set is logged, no notifier is built, a stop resolves 0.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 1, username: 'test_bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      const runPromise = runService({ tickMs: 1000, nodeDebug: true }, harness.deps);

      await harness.advanceTime(0);
      expect(harness.deps.makeSender).not.toHaveBeenCalled();
      expect(harness.logs.some((l) => l.event === 'node-debug-set')).toBe(true);
      expect(harness.deps.makeNotifier).not.toHaveBeenCalled();

      harness.fireStop();
      await harness.advanceTime(0);
      const code = await runPromise;
      expect(code).toBe(0);
      expect(harness.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('8. getMe resolves at the start: the notifier is built with that sender, credentials-ok and running are logged, ticks run.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 99, username: 'cool_bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);

      await harness.advanceTime(0);
      expect(fakeSender.getMe).toHaveBeenCalledTimes(1);
      expect(harness.logs.some((l) => l.event === 'credentials-ok' && (l.data as Record<string, unknown>)?.username === 'cool_bot')).toBe(true);
      expect(harness.logs.some((l) => l.event === 'running')).toBe(true);
      expect(harness.deps.makeNotifier).toHaveBeenCalledWith(
        expect.anything(),
        expect.objectContaining({ sender: fakeSender })
      );

      await harness.advanceTime(2000);
      expect(harness.ticksRecorded.length).toBeGreaterThanOrEqual(2);

      harness.fireStop();
      await harness.advanceTime(0);
      const code = await runPromise;
      expect(code).toBe(0);
    });

    it('9. getMe is refused with 401 at the start, then resolves: no notifier and no tick for CREDENTIALS_RETRY_MS, then getMe again, then the notifier is built. A stop fired during the wait resolves 0 at once and makeNotifier is never called.', async () => {
      // Part A: 401 refused, waits CREDENTIALS_RETRY_MS, then resolves
      const getMeMock = vi.fn()
        .mockRejectedValueOnce(new TelegramApiError('unauthorized', 401, null, null))
        .mockResolvedValueOnce({ id: 101, username: 'recovered_bot' });
      const fakeSender: ServiceSender = {
        getMe: getMeMock,
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);

      await harness.advanceTime(0);
      expect(getMeMock).toHaveBeenCalledTimes(1);
      expect(harness.logs.some((l) => l.event === 'credentials-refused')).toBe(true);
      expect(harness.deps.makeNotifier).not.toHaveBeenCalled();

      // Advance almost CREDENTIALS_RETRY_MS
      await harness.advanceTime(CREDENTIALS_RETRY_MS - 1000);
      expect(getMeMock).toHaveBeenCalledTimes(1);
      expect(harness.deps.makeNotifier).not.toHaveBeenCalled();

      // Reach CREDENTIALS_RETRY_MS
      await harness.advanceTime(1000);
      expect(getMeMock).toHaveBeenCalledTimes(2);
      expect(harness.deps.makeNotifier).toHaveBeenCalledTimes(1);

      harness.fireStop();
      await harness.advanceTime(0);
      expect(await runPromise).toBe(0);

      // Part B: stop fired during wait resolves 0 at once and makeNotifier is never called
      const fakeSenderB: ServiceSender = {
        getMe: vi.fn().mockRejectedValue(new TelegramApiError('unauthorized', 401, null, null)),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harnessB = createHarness({ sender: fakeSenderB, senderReason: null });
      const runPromiseB = runService({ tickMs: 1000, nodeDebug: false }, harnessB.deps);

      await harnessB.advanceTime(0);
      expect(harnessB.logs.some((l) => l.event === 'credentials-refused')).toBe(true);

      harnessB.fireStop();
      await harnessB.advanceTime(0);
      expect(await runPromiseB).toBe(0);
      expect(harnessB.deps.makeNotifier).not.toHaveBeenCalled();
      expect(harnessB.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('10. getMe rejects with a TelegramUnknownOutcomeError at the start: it is tried again after TELEGRAM_RETRY_MS (30 s), not after 5 minutes, and telegram-unreachable is logged.', async () => {
      const getMeMock = vi.fn()
        .mockRejectedValueOnce(new TelegramUnknownOutcomeError('network unreachable', false))
        .mockResolvedValueOnce({ id: 102, username: 'reconnected_bot' });
      const fakeSender: ServiceSender = {
        getMe: getMeMock,
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);

      await harness.advanceTime(0);
      expect(getMeMock).toHaveBeenCalledTimes(1);
      expect(harness.logs.some((l) => l.event === 'telegram-unreachable')).toBe(true);
      expect(harness.deps.makeNotifier).not.toHaveBeenCalled();

      // Advance less than TELEGRAM_RETRY_MS
      await harness.advanceTime(TELEGRAM_RETRY_MS - 1000);
      expect(getMeMock).toHaveBeenCalledTimes(1);

      // Reach TELEGRAM_RETRY_MS
      await harness.advanceTime(1000);
      expect(getMeMock).toHaveBeenCalledTimes(2);
      expect(harness.deps.makeNotifier).toHaveBeenCalledTimes(1);

      harness.fireStop();
      await harness.advanceTime(0);
      expect(await runPromise).toBe(0);
    });

    it('11. The notifier goes to bad_credentials in the middle of the run: getMe is called at once, then at most once per CREDENTIALS_RETRY_MS by the monotonic clock while it is refused, ticks go on meanwhile, and when it resolves setMode(live) is called exactly once. While the mode is live or dry_run, getMe is never called by the loop.', async () => {
      const getMeMock = vi.fn().mockResolvedValue({ id: 103, username: 'my_bot' });
      const fakeSender: ServiceSender = {
        getMe: getMeMock,
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null, initialMode: 'live' });
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);

      await harness.advanceTime(0);
      expect(getMeMock).toHaveBeenCalledTimes(1); // Startup check

      // Ticks in live mode: loop should not call getMe
      await harness.advanceTime(3000);
      expect(getMeMock).toHaveBeenCalledTimes(1);

      // Switch to dry_run mode: loop should not call getMe
      harness.setMode('dry_run');
      await harness.advanceTime(3000);
      expect(getMeMock).toHaveBeenCalledTimes(1);

      // Switch to bad_credentials mode: getMe refused at first
      harness.setMode('bad_credentials');
      getMeMock.mockRejectedValueOnce(new TelegramApiError('unauthorized', 401, null, null));

      // Next tick: getMe is called AT ONCE
      await harness.advanceTime(1000);
      expect(getMeMock).toHaveBeenCalledTimes(2);
      expect(harness.logs.some((l) => l.event === 'credentials-refused')).toBe(true);

      // Ticks continue while refused
      const tickCountBefore = harness.ticksRecorded.length;
      await harness.advanceTime(5000);
      expect(harness.ticksRecorded.length).toBe(tickCountBefore + 5);
      expect(getMeMock).toHaveBeenCalledTimes(2); // Still at most once per CREDENTIALS_RETRY_MS

      // Next call resolves
      getMeMock.mockResolvedValueOnce({ id: 103, username: 'my_bot' });
      await harness.advanceTime(CREDENTIALS_RETRY_MS);
      expect(getMeMock).toHaveBeenCalledTimes(3);
      expect(harness.fakeNotifier.setMode).toHaveBeenCalledWith('live');
      expect(harness.fakeNotifier.setMode).toHaveBeenCalledTimes(1);

      // Back in live mode: getMe is not called again
      await harness.advanceTime(5000);
      expect(getMeMock).toHaveBeenCalledTimes(3);

      harness.fireStop();
      await harness.advanceTime(0);
      expect(await runPromise).toBe(0);
    });

    it('12. A tick that rejects is logged as tick-error once per 60 s for the same message, and the loop goes on.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 104, username: 'bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      harness.fakeNotifier.tick = vi.fn().mockRejectedValue(new Error('transient tick database failure'));

      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);
      await harness.advanceTime(0);

      await harness.advanceTime(1000);
      const errLogs = harness.logs.filter((l) => l.event === 'tick-error');
      expect(errLogs).toHaveLength(1);

      // Within 60 s: subsequent ticks reject with same message, but no new log
      await harness.advanceTime(10_000);
      expect(harness.logs.filter((l) => l.event === 'tick-error')).toHaveLength(1);

      // At 60 s: logged again
      await harness.advanceTime(50_000);
      expect(harness.logs.filter((l) => l.event === 'tick-error')).toHaveLength(2);

      harness.fireStop();
      await harness.advanceTime(0);
      expect(await runPromise).toBe(0);
    });

    it('13. Ticks never overlap: while one tick promise is pending, three more intervals start no second tick.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 105, username: 'bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      let finishPendingTick: (() => void) | null = null;
      harness.fakeNotifier.tick = vi.fn().mockImplementation(() => {
        return new Promise<void>((res) => {
          finishPendingTick = res;
        });
      });

      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);
      await harness.advanceTime(0);

      // First tick starts
      await harness.advanceTime(1000);
      expect(harness.fakeNotifier.tick).toHaveBeenCalledTimes(1);

      // Three more intervals pass while first tick is pending
      await harness.advanceTime(3000);
      expect(harness.fakeNotifier.tick).toHaveBeenCalledTimes(1);

      // Finish first tick
      finishPendingTick!();
      await harness.advanceTime(1000);
      expect(harness.fakeNotifier.tick).toHaveBeenCalledTimes(2);

      finishPendingTick!();
      harness.fireStop();
      await harness.advanceTime(0);
      expect(await runPromise).toBe(0);
    });

    it('14. The watchdog: a tick pending for more than TICK_STUCK_MS by deps.monotonicMs() logs tick-stuck and resolves 1, with disconnect attempted.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 106, username: 'bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      harness.fakeNotifier.tick = vi.fn().mockImplementation(() => new Promise(() => {})); // Hangs forever

      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);
      await harness.advanceTime(0);

      // Start tick
      await harness.advanceTime(1000);
      expect(harness.fakeNotifier.tick).toHaveBeenCalledTimes(1);

      // Advance past TICK_STUCK_MS
      await harness.advanceTime(TICK_STUCK_MS + 2000);

      expect(harness.logs.some((l) => l.event === 'tick-stuck')).toBe(true);
      expect(harness.deps.disconnect).toHaveBeenCalled();
      const code = await runPromise;
      expect(code).toBe(1);
    });

    it('15. A stop: the pass in flight is awaited (it resolves 2 s later, then the service resolves 0), and one that never resolves is abandoned after 20 s. The stop handler fired twice logs stopping once.', async () => {
      // Part A: pass in flight resolves 2 s later
      const fakeSenderA: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 107, username: 'bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harnessA = createHarness({ sender: fakeSenderA, senderReason: null });
      let finishPassA: (() => void) | null = null;
      harnessA.fakeNotifier.tick = vi.fn().mockImplementation(() => {
        return new Promise<void>((res) => {
          finishPassA = res;
        });
      });

      const runPromiseA = runService({ tickMs: 1000, nodeDebug: false }, harnessA.deps);
      await harnessA.advanceTime(0);
      await harnessA.advanceTime(1000); // tick starts

      // Fire stop twice
      harnessA.fireStop();
      harnessA.fireStop();
      expect(harnessA.logs.filter((l) => l.event === 'stopping')).toHaveLength(1);

      // Pass resolves 2 s later
      setTimeout(() => finishPassA!(), 2000);
      await harnessA.advanceTime(2000);

      expect(await runPromiseA).toBe(0);
      expect(harnessA.deps.disconnect).toHaveBeenCalledTimes(1);

      // Part B: pass in flight never resolves, abandoned after 20 s
      const fakeSenderB: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 108, username: 'bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harnessB = createHarness({ sender: fakeSenderB, senderReason: null });
      harnessB.fakeNotifier.tick = vi.fn().mockImplementation(() => new Promise(() => {}));

      const runPromiseB = runService({ tickMs: 1000, nodeDebug: false }, harnessB.deps);
      await harnessB.advanceTime(0);
      await harnessB.advanceTime(1000); // tick starts

      harnessB.fireStop();
      // Advance 20 s
      await harnessB.advanceTime(20_000);

      expect(await runPromiseB).toBe(0);
      expect(harnessB.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('15b. getMe refused with 403 or 404 at the start is bad credentials too: it is tried again after CREDENTIALS_RETRY_MS, not after 30 s.', async () => {
      for (const status of [403, 404]) {
        const getMeMock = vi.fn()
          .mockRejectedValueOnce(new TelegramApiError('refused', status, null, null))
          .mockResolvedValueOnce({ id: 110, username: 'bot' });
        const fakeSender: ServiceSender = { getMe: getMeMock, sendMessage: vi.fn(), pinMessage: vi.fn(), checkChat: vi.fn().mockResolvedValue(undefined) };
        const harness = createHarness({ sender: fakeSender, senderReason: null });
        const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);

        await harness.advanceTime(0);
        expect(getMeMock).toHaveBeenCalledTimes(1);
        const refused = harness.logs.find((l) => l.event === 'credentials-refused');
        expect(refused?.data?.status).toBe(status);
        await harness.advanceTime(TELEGRAM_RETRY_MS);
        expect(getMeMock).toHaveBeenCalledTimes(1);
        await harness.advanceTime(CREDENTIALS_RETRY_MS - TELEGRAM_RETRY_MS);
        expect(getMeMock).toHaveBeenCalledTimes(2);
        expect(harness.deps.makeNotifier).toHaveBeenCalledTimes(1);

        harness.fireStop();
        await harness.advanceTime(0);
        expect(await runPromise).toBe(0);
      }
    });

    it('15c. A stop does not disconnect while the pass in flight is still running.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 111, username: 'bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      let finishPass: (() => void) | null = null;
      harness.fakeNotifier.tick = vi.fn().mockImplementation(
        () =>
          new Promise<void>((res) => {
            finishPass = res;
          })
      );
      let resolvedWith: number | null = null;
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps).then((code) => {
        resolvedWith = code;
        return code;
      });
      await harness.advanceTime(0);
      await harness.advanceTime(1000);
      expect(harness.fakeNotifier.tick).toHaveBeenCalledTimes(1);

      harness.fireStop();
      await harness.advanceTime(5_000);
      expect(harness.deps.disconnect).not.toHaveBeenCalled();
      expect(resolvedWith).toBeNull();
      // No new pass starts after the stop.
      expect(harness.fakeNotifier.tick).toHaveBeenCalledTimes(1);

      finishPass!();
      await harness.advanceTime(0);
      expect(await runPromise).toBe(0);
      expect(harness.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('15d. The chat is checked as well as the token: a bot that cannot see the channel is refused credentials at the start, for 403 and for 400.', async () => {
      for (const status of [403, 400]) {
        const checkChat = vi.fn()
          .mockRejectedValueOnce(new TelegramApiError('Forbidden: bot is not a member of the channel chat', status, null, null))
          .mockResolvedValueOnce(undefined);
        const getMe = vi.fn().mockResolvedValue({ id: 120, username: 'bot' });
        const fakeSender: ServiceSender = { getMe, checkChat, sendMessage: vi.fn(), pinMessage: vi.fn() };
        const harness = createHarness({ sender: fakeSender, senderReason: null });
        const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);

        await harness.advanceTime(0);
        expect(checkChat).toHaveBeenCalledTimes(1);
        expect(harness.logs.some((l) => l.event === 'credentials-refused')).toBe(true);
        expect(harness.logs.some((l) => l.event === 'credentials-ok')).toBe(false);
        expect(harness.deps.makeNotifier).not.toHaveBeenCalled();
        await harness.advanceTime(CREDENTIALS_RETRY_MS - 1000);
        expect(checkChat).toHaveBeenCalledTimes(1);
        await harness.advanceTime(1000);
        expect(checkChat).toHaveBeenCalledTimes(2);
        expect(harness.deps.makeNotifier).toHaveBeenCalledTimes(1);

        harness.fireStop();
        await harness.advanceTime(0);
        expect(await runPromise).toBe(0);
      }
    });

    it('15e. In the loop the mode goes back to live only when the token AND the chat pass. The recheck is spaced by the monotonic clock, CREDENTIALS_RETRY_MS apart, and a new episode is checked at once.', async () => {
      const getMe = vi.fn().mockResolvedValue({ id: 121, username: 'bot' });
      const checkChat = vi.fn().mockResolvedValue(undefined);
      const fakeSender: ServiceSender = { getMe, checkChat, sendMessage: vi.fn(), pinMessage: vi.fn() };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      // A wall clock that jumps an hour at every read: nothing here may be paced by it.
      let wall = 5_000_000_000;
      harness.deps.now = () => {
        wall += 3_600_000;
        return wall;
      };
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);
      await harness.advanceTime(0);
      expect(checkChat).toHaveBeenCalledTimes(1);

      // The bot was removed from the channel: the token still passes, the chat does not.
      checkChat.mockRejectedValue(new TelegramApiError('Forbidden: bot is not a member of the channel chat', 403, null, null));
      harness.setMode('bad_credentials');
      await harness.advanceTime(1000);
      expect(checkChat).toHaveBeenCalledTimes(2);
      expect(harness.fakeNotifier.setMode).not.toHaveBeenCalled();
      const ticksAtRefusal = harness.ticksRecorded.length;
      await harness.advanceTime(60_000);
      expect(checkChat).toHaveBeenCalledTimes(2);
      // The passes go on meanwhile (the notifier records and follows, and writes no heartbeat).
      expect(harness.ticksRecorded.length).toBeGreaterThan(ticksAtRefusal + 50);
      await harness.advanceTime(CREDENTIALS_RETRY_MS - 61_000);
      expect(checkChat).toHaveBeenCalledTimes(2);
      checkChat.mockResolvedValue(undefined);
      await harness.advanceTime(1000);
      expect(checkChat).toHaveBeenCalledTimes(3);
      expect(harness.fakeNotifier.setMode).toHaveBeenCalledTimes(1);
      expect(harness.fakeNotifier.setMode).toHaveBeenCalledWith('live');

      // A second episode right after: checked at once, not five minutes later.
      await harness.advanceTime(5_000);
      expect(checkChat).toHaveBeenCalledTimes(3);
      harness.setMode('bad_credentials');
      await harness.advanceTime(1000);
      expect(checkChat).toHaveBeenCalledTimes(4);

      harness.fireStop();
      await harness.advanceTime(0);
      expect(await runPromise).toBe(0);
    });

    it('15f. The watchdog reads the monotonic clock: a wall clock that jumps does not end a pass, and a stop waits the full 20 s for one that hangs.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 122, username: 'bot' }),
        checkChat: vi.fn().mockResolvedValue(undefined),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
      };
      const harness = createHarness({ sender: fakeSender, senderReason: null });
      let wall = 5_000_000_000;
      harness.deps.now = () => {
        wall += 3_600_000;
        return wall;
      };
      harness.fakeNotifier.tick = vi.fn().mockImplementation(() => new Promise(() => {}));
      let resolvedWith: number | null = null;
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps).then((code) => {
        resolvedWith = code;
        return code;
      });
      await harness.advanceTime(0);
      await harness.advanceTime(10_000);
      expect(harness.logs.some((l) => l.event === 'tick-stuck')).toBe(false);
      expect(resolvedWith).toBeNull();

      harness.fireStop();
      await harness.advanceTime(19_000);
      expect(resolvedWith).toBeNull();
      expect(harness.deps.disconnect).not.toHaveBeenCalled();
      await harness.advanceTime(1_000);
      expect(await runPromise).toBe(0);
    });

    it('15g. A state read that fails for the status line does not stop the loop, and a stop that arrives while the start is still connecting builds no notifier.', async () => {
      const harness = createHarness({ sender: null, senderReason: 'missing' });
      harness.deps.getState = vi.fn().mockRejectedValue(new Error('db down'));
      const runPromise = runService({ tickMs: 1000, nodeDebug: false }, harness.deps);
      await harness.advanceTime(0);
      await harness.advanceTime(6 * 60_000);
      expect(harness.deps.getState).toHaveBeenCalled();
      expect(harness.ticksRecorded.length).toBeGreaterThan(300);
      expect(harness.logs.some((l) => l.event === 'tick-error')).toBe(false);
      harness.fireStop();
      await harness.advanceTime(0);
      expect(await runPromise).toBe(0);

      const early = createHarness({ sender: null, senderReason: 'missing' });
      early.deps.connect = vi.fn().mockImplementation(async () => {
        early.fireStop();
      });
      expect(await runService({ tickMs: 1000, nodeDebug: false }, early.deps)).toBe(0);
      expect(early.deps.makeNotifier).not.toHaveBeenCalled();
      expect(early.logs.some((l) => l.event === 'running')).toBe(false);
      expect(early.deps.disconnect).toHaveBeenCalledTimes(1);
    });
  });

  describe('buildNotifierStore bindings', () => {
    it('16b. Every signal store function of the notifier is the store function of the same name, and the three direct reads are the trader and demo store functions.', () => {
      vi.restoreAllMocks();
      const store = buildNotifierStore();
      const names = [
        'insertSignal',
        'getSignalsByPositionIds',
        'listUnfinishedSignals',
        'listClosedSignals',
        'setSignalLevels',
        'setSignalReasons',
        'recordSignalTouches',
        'setSignalDemoFill',
        'closeSignal',
        'finishSignal',
        'insertSignalPost',
        'getSignalPost',
        'listDueSignalPosts',
        'claimSignalPost',
        'recordSignalPostSent',
        'recordSignalPostOutcome',
        'releaseStaleSignalPosts',
        'skipSignalPost',
        'getSignalState',
        'signalHeartbeat',
        'ensureSignalSince',
        'setSignalLegendMessageId',
        'recordSignalSendOk',
        'recordSignalError',
      ] as const;
      for (const name of names) {
        expect(store[name], name).toBe(signalsStore[name]);
      }
      expect(store.getPaperPosition).toBe(traderStore.getPosition);
      expect(store.getScore).toBe(traderStore.getScore);
      expect(store.getDemoOrder).toBe(demoStore.getDemoOrder);
      // The follower's two read-only reads.
      expect(store.getLiveTrade).toBe(liveTradeStore.getLiveTrade);
      expect(store.listLiveOrdersOfTrade).toBe(liveOrderStore.listLiveOrdersOfTrade);
      expect(Object.keys(store).sort()).toEqual(
        [
          ...names,
          'listPaperPositions',
          'getPaperPosition',
          'findPaperOrder',
          'getScore',
          'getDemoOrder',
          'getLiveTrade',
          'listLiveOrdersOfTrade',
        ].sort()
      );
    });
  });

  describe('test 16: buildNotifierStore', () => {
    it('16. buildNotifierStore (mock @/lib/trader/store, @/lib/trader/demo/store and @/lib/trader/signals/store with vi.mock, the way trader-demo.test.ts mocks its stores, or as plain spies if it does not): listPaperPositions({ fromMs: 5 }) calls listPositions with { book: control, fromMs: 5, limit: 1000 } and returns three positions oldest entryT first. findPaperOrder calls listOrders with { book: control, symbol, status: filled, limit: 1000 } and returns the row with the asked positionId AND role among rows that match only one of the two, and null when none matches.', async () => {
      const store = buildNotifierStore();

      const p1: TraderPositionRecord = {
        positionId: 'pos-1',
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        qty: 1,
        entryPrice: 50000,
        entryT: 300,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: 50000, stopPrice: 40000 },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0,
        funding: 0,
        realisedPnl: null,
      };
      const p2: TraderPositionRecord = { ...p1, positionId: 'pos-2', entryT: 100 };
      const p3: TraderPositionRecord = { ...p1, positionId: 'pos-3', entryT: 200 };

      // One read per rule book (the control, the trend rule, the managed trend rule, the managed composite rule, the managed gated trend rule), merged oldest entry first.
      const p4: TraderPositionRecord = { ...p1, positionId: 'pos-4', book: 'p1a', entryT: 250 };
      const p5: TraderPositionRecord = { ...p1, positionId: 'pos-5', book: 'p1a', entryT: 50 };
      const p6: TraderPositionRecord = { ...p1, positionId: 'pos-6', book: 't80d', entryT: 150 };
      const listPositionsSpy = vi
        .spyOn(traderStore, 'listPositions')
        .mockImplementation(async (q) =>
          q?.book === 'control' ? [p1, p3, p2] : q?.book === 'p1a' ? [p4, p5] : q?.book === 't80d' ? [p6] : []
        );
      const resPositions = await store.listPaperPositions({ fromMs: 5 });

      expect(listPositionsSpy.mock.calls).toEqual([
        [{ book: 'control', fromMs: 5, limit: 1000 }],
        [{ book: 'p1a', fromMs: 5, limit: 1000 }],
        [{ book: 't80d', fromMs: 5, limit: 1000 }],
        [{ book: 'pc90d', fromMs: 5, limit: 1000 }],
        [{ book: 'mt90d', fromMs: 5, limit: 1000 }],
        [{ book: 'stfd', fromMs: 5, limit: 1000 }],
        [{ book: 't80t', fromMs: 5, limit: 1000 }],
        [{ book: 't80e', fromMs: 5, limit: 1000 }],
        [{ book: 't80x', fromMs: 5, limit: 1000 }],
        [{ book: 'pc90p', fromMs: 5, limit: 1000 }],
        [{ book: 't80ep', fromMs: 5, limit: 1000 }],
      ]);
      expect(resPositions.map((p) => [p.positionId, p.entryT])).toEqual([
        ['pos-5', 50],
        ['pos-2', 100],
        ['pos-6', 150],
        ['pos-3', 200],
        ['pos-4', 250],
        ['pos-1', 300],
      ]);
      listPositionsSpy.mockRestore();

      const o1: TraderOrderRecord = {
        orderId: 'ord-1',
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'ETHUSDT',
        side: 'buy',
        type: 'market',
        role: 'exit', // matches posId, not role
        limitPrice: null,
        qty: 1,
        status: 'filled',
        positionId: 'pos-target',
        signalBarT: 100,
        replacesOrderId: null,
        reason: 'exit',
        createdAt: 100,
        expiresAt: null,
        closedAt: 100,
        closeReason: 'filled',
      };
      const o2: TraderOrderRecord = { ...o1, orderId: 'ord-2', positionId: 'pos-other', role: 'entry' }; // matches role, not posId
      const o3: TraderOrderRecord = { ...o1, orderId: 'ord-3', positionId: 'pos-target', role: 'entry' }; // matches both!

      const listOrdersSpy = vi.spyOn(traderStore, 'listOrders').mockResolvedValue([o1, o2, o3]);
      const resOrder = await store.findPaperOrder({ book: 'control', positionId: 'pos-target', symbol: 'ETHUSDT', role: 'entry' });
      expect(listOrdersSpy).toHaveBeenCalledWith({ book: 'control', symbol: 'ETHUSDT', status: 'filled', limit: 1000 });
      expect(resOrder?.orderId).toBe('ord-3');

      const resNotFound = await store.findPaperOrder({ book: 'control', positionId: 'pos-missing', symbol: 'ETHUSDT', role: 'entry' });
      expect(resNotFound).toBeNull();

      // An order is looked for in the book that was asked for, and only in a book that posts.
      listOrdersSpy.mockClear();
      await store.findPaperOrder({ book: 'p1a', positionId: 'pos-target', symbol: 'ETHUSDT', role: 'entry' });
      expect(listOrdersSpy.mock.calls).toEqual([[{ book: 'p1a', symbol: 'ETHUSDT', status: 'filled', limit: 1000 }]]);
      listOrdersSpy.mockClear();
      await store.findPaperOrder({ book: 't80d', positionId: 'pos-target', symbol: 'ETHUSDT', role: 'exit' });
      expect(listOrdersSpy.mock.calls).toEqual([[{ book: 't80d', symbol: 'ETHUSDT', status: 'filled', limit: 1000 }]]);
      listOrdersSpy.mockClear();
      expect(await store.findPaperOrder({ book: 'manual', positionId: 'pos-target', symbol: 'ETHUSDT', role: 'entry' })).toBeNull();
      expect(await store.findPaperOrder({ book: 'nonsense', positionId: 'pos-target', symbol: 'ETHUSDT', role: 'entry' })).toBeNull();
      expect(listOrdersSpy).not.toHaveBeenCalled();
      listOrdersSpy.mockRestore();

      // Check remaining delegations
      expect(store.getPaperPosition).toBe(traderStore.getPosition);
      expect(store.getScore).toBe(traderStore.getScore);
      expect(store.getDemoOrder).toBe(demoStore.getDemoOrder);
      expect(store.insertSignal).toBe(signalsStore.insertSignal);
    });
  });

  describe('runSendTest', () => {
    function createSendTestHarness(options?: {
      sender?: ServiceSender | null;
      senderReason?: 'missing' | 'invalid' | null;
    }) {
      const printed: string[] = [];
      const audits: Array<Parameters<typeof traderStore.appendAudit>[0]> = [];
      const insertedPosts: TraderSignalPostRecord[] = [];
      const sentRecords: Array<{ postKey: string; owner: string; messageId: number; now: number }> = [];
      const outcomeRecords: Array<{ postKey: string; owner: string; now: number; status: string; lastError?: string | null }> = [];

      const print = (line: string) => {
        printed.push(line);
        allPrintedLines.push(line);
      };

      const deps: SendTestDeps = {
        print,
        connect: vi.fn().mockResolvedValue(undefined),
        disconnect: vi.fn().mockResolvedValue(undefined),
        makeSender: vi.fn().mockReturnValue({
          sender: options?.sender !== undefined ? options.sender : null,
          reason: options?.senderReason !== undefined ? options.senderReason : null,
        }),
        insertSignalPost: vi.fn().mockImplementation(async (rec: TraderSignalPostRecord) => {
          insertedPosts.push(rec);
          return true;
        }),
        recordSignalPostSent: vi.fn().mockImplementation(async (args) => {
          sentRecords.push(args);
          return true;
        }),
        recordSignalPostOutcome: vi.fn().mockImplementation(async (args) => {
          outcomeRecords.push(args);
          return true;
        }),
        appendAudit: vi.fn().mockImplementation(async (audit) => {
          audits.push(audit);
        }),
        now: () => 1_700_000_000_000,
        newInstanceId: () => 'inst-test-send',
      };

      return {
        deps,
        printed,
        audits,
        insertedPosts,
        sentRecords,
        outcomeRecords,
      };
    }

    it('16c. buildReasonsFor: a signal of the trend rule gets the trend reasons, one of the price composite rule the price4 reasons, any other the composite reasons, each with the arguments it was given and without the focus.', async () => {
      const composite = { lines: ['composite'], source: 'recomputed' as const, parityOk: true, dScore: 0 };
      const trend = { lines: ['trend'], source: 'recomputed' as const, parityOk: true, dScore: 0 };
      const price4 = { lines: ['price4'], source: 'categories' as const, parityOk: null, dScore: null };
      const compositeSpy = vi.spyOn(compositeReasons, 'buildSignalReasons').mockResolvedValue(composite);
      const trendSpy = vi.spyOn(trendReasons, 'buildTrendReasons').mockResolvedValue(trend);
      const price4Spy = vi.spyOn(price4Reasons, 'buildPrice4Reasons').mockResolvedValue(price4);
      const args = {
        symbol: 'XRPUSDT',
        side: 'long' as const,
        signalBarT: 100,
        now: 200,
        engineReason: 'why',
        stored: { score: 3, components: [{ category: 'trend', score: 44, weight: 1 }] },
      };

      expect(await buildReasonsFor({ focus: 'trend', ...args })).toBe(trend);
      expect(trendSpy.mock.calls).toEqual([[args]]);
      expect(compositeSpy).not.toHaveBeenCalled();

      expect(await buildReasonsFor({ focus: 'composite', ...args })).toBe(composite);
      expect(compositeSpy.mock.calls).toEqual([[args]]);
      expect(trendSpy).toHaveBeenCalledTimes(1);
      expect(price4Spy).not.toHaveBeenCalled();

      expect(await buildReasonsFor({ focus: 'price4', ...args })).toBe(price4);
      expect(price4Spy.mock.calls).toEqual([[args]]);
      expect(trendSpy).toHaveBeenCalledTimes(1);
      expect(compositeSpy).toHaveBeenCalledTimes(1);

      compositeSpy.mockRestore();
      trendSpy.mockRestore();
      price4Spy.mockRestore();
    });

    it('16d. notifierDeps: the production notifier gets the reasons of both rules, the perpetual klines, and the sender, instance id and log it was handed.', () => {
      const log = vi.fn();
      const sender = { sendMessage: vi.fn(), pinMessage: vi.fn() };
      const deps = notifierDeps({ sender, instanceId: 'instance-12345678' }, log);
      expect(deps.reasons).toBe(buildReasonsFor);
      expect(deps.fetchBars).toBe(binanceFutures.fetchPerpKlinesOhlcv);
      expect(deps.sender).toBe(sender);
      expect(deps.instanceId).toBe('instance-12345678');
      expect(deps.log).toBe(log);
      expect(deps.store.listClosedSignals).toBe(signalsStore.listClosedSignals);
      expect(notifierDeps({ sender: null, instanceId: 'instance-12345678' }, log).sender).toBeNull();
    });

    it('17. runSendTest, missing credentials: one printed line with ok: false and step: credentials, resolves 2, connect never called. Invalid: the same with the other text. nodeDebug true: resolves 2 and makeSender is never called.', async () => {
      // Missing
      const hMissing = createSendTestHarness({ sender: null, senderReason: 'missing' });
      const resMissing = await runSendTest({ tickMs: 1000, nodeDebug: false }, hMissing.deps);
      expect(resMissing).toBe(2);
      expect(hMissing.printed).toHaveLength(1);
      const parsedMissing = JSON.parse(hMissing.printed[0]);
      expect(parsedMissing).toEqual({
        ok: false,
        step: 'credentials',
        error: 'TELEGRAM_BOT_TOKEN and TELEGRAM_SIGNAL_CHAT_ID are not both set',
      });
      expect(hMissing.deps.connect).not.toHaveBeenCalled();

      // Invalid
      const hInvalid = createSendTestHarness({ sender: null, senderReason: 'invalid' });
      const resInvalid = await runSendTest({ tickMs: 1000, nodeDebug: false }, hInvalid.deps);
      expect(resInvalid).toBe(2);
      expect(hInvalid.printed).toHaveLength(1);
      const parsedInvalid = JSON.parse(hInvalid.printed[0]);
      expect(parsedInvalid).toEqual({
        ok: false,
        step: 'credentials',
        error: 'TELEGRAM_BOT_TOKEN or TELEGRAM_SIGNAL_CHAT_ID has an unexpected form',
      });
      expect(hInvalid.deps.connect).not.toHaveBeenCalled();

      // nodeDebug true
      const hDebug = createSendTestHarness({
        sender: { getMe: vi.fn(), sendMessage: vi.fn(), pinMessage: vi.fn(), checkChat: vi.fn().mockResolvedValue(undefined) },
        senderReason: null,
      });
      const resDebug = await runSendTest({ tickMs: 1000, nodeDebug: true }, hDebug.deps);
      expect(resDebug).toBe(2);
      expect(hDebug.printed).toHaveLength(1);
      const parsedDebug = JSON.parse(hDebug.printed[0]);
      expect(parsedDebug).toEqual({
        ok: false,
        step: 'credentials',
        error: 'NODE_DEBUG is set: unset it, a Telegram address holds the token',
      });
      expect(hDebug.deps.makeSender).not.toHaveBeenCalled();
    });

    it('18. runSendTest, the happy path: getMe once, one row inserted with kind: test, status: sending, claimedBy the instance id, attempts: 1 and text equal to formatTestMessage(now), sendMessage called once with exactly { text }, recordSignalPostSent with the message id, one audit row with kind: signals_send_test, caller: signals and a detail of exactly { postKey, messageId }, one printed line equal to { ok: true, bot: my_test_bot, messageId: 77 }, resolves 0, disconnect called once.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 10, username: 'my_test_bot' }),
        sendMessage: vi.fn().mockResolvedValue({ messageId: 77 }),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const h = createSendTestHarness({ sender: fakeSender, senderReason: null });
      const code = await runSendTest({ tickMs: 1000, nodeDebug: false }, h.deps);

      expect(code).toBe(0);
      expect(fakeSender.getMe).toHaveBeenCalledTimes(1);
      expect(h.insertedPosts).toHaveLength(1);
      const post = h.insertedPosts[0];
      const now = 1_700_000_000_000;
      expect(post.kind).toBe('test');
      expect(post.status).toBe('sending');
      expect(post.claimedBy).toBe('inst-test-send');
      expect(post.attempts).toBe(1);
      expect(post.text).toBe(formatTestMessage(now));

      expect(fakeSender.sendMessage).toHaveBeenCalledWith({ text: formatTestMessage(now) });
      expect(fakeSender.sendMessage).toHaveBeenCalledTimes(1);

      expect(h.sentRecords).toHaveLength(1);
      expect(h.sentRecords[0].messageId).toBe(77);
      expect(h.sentRecords[0].postKey).toBe(`test:${now}`);

      expect(h.audits).toHaveLength(1);
      const audit = h.audits[0];
      expect(audit.kind).toBe('signals_send_test');
      expect(audit.caller).toBe('signals');
      expect(audit.detail).toEqual({ postKey: `test:${now}`, messageId: 77 });

      expect(h.printed).toHaveLength(1);
      expect(JSON.parse(h.printed[0])).toEqual({ ok: true, bot: 'my_test_bot', messageId: 77 });
      expect(h.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('18b. runSendTest, the message went out and the bookkeeping failed: the line says ok with recorded false, the code is 1, and the send is not reported as unknown.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 10, username: 'my_test_bot' }),
        sendMessage: vi.fn().mockResolvedValue({ messageId: 78 }),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const h = createSendTestHarness({ sender: fakeSender, senderReason: null });
      const outcome = vi.fn().mockResolvedValue(true);
      h.deps.recordSignalPostSent = vi.fn().mockRejectedValue(new Error('db down'));
      h.deps.recordSignalPostOutcome = outcome;
      const code = await runSendTest({ tickMs: 1000, nodeDebug: false }, h.deps);

      expect(code).toBe(1);
      expect(fakeSender.sendMessage).toHaveBeenCalledTimes(1);
      expect(outcome).not.toHaveBeenCalled();
      expect(h.printed).toHaveLength(1);
      expect(JSON.parse(h.printed[0])).toEqual({
        ok: true,
        bot: 'my_test_bot',
        messageId: 78,
        recorded: false,
        error: 'db down',
      });
      expect(h.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('18c. runSendTest, the exact row, the exact calls, and the paths around the store: an insert that throws, an outcome that cannot be written, and a row that was no longer claimed.', async () => {
      const now = 1_700_000_000_000;
      const mkSender = (send: unknown): ServiceSender => ({
        getMe: vi.fn().mockResolvedValue({ id: 10, username: 'my_test_bot' }),
        checkChat: vi.fn().mockResolvedValue(undefined),
        sendMessage: send as ServiceSender['sendMessage'],
        pinMessage: vi.fn(),
      });

      const ok = createSendTestHarness({ sender: mkSender(vi.fn().mockResolvedValue({ messageId: 79 })), senderReason: null });
      expect(await runSendTest({ tickMs: 1000, nodeDebug: false }, ok.deps)).toBe(0);
      expect(ok.insertedPosts).toEqual([
        {
          postKey: `test:${now}`,
          positionId: null,
          kind: 'test',
          text: formatTestMessage(now),
          replyToKey: null,
          status: 'sending',
          notBefore: now,
          claimedBy: 'inst-test-send',
          claimedAt: now,
          attempts: 1,
          messageId: null,
          sentAt: null,
          lastError: null,
          createdAt: now,
          updatedAt: now,
        },
      ]);
      expect(ok.sentRecords).toEqual([{ postKey: `test:${now}`, owner: 'inst-test-send', messageId: 79, now }]);
      expect(ok.audits).toEqual([
        {
          t: now,
          kind: 'signals_send_test',
          caller: 'signals',
          engineVersion: ENGINE_VERSION,
          book: null,
          symbol: null,
          detail: { postKey: `test:${now}`, messageId: 79 },
        },
      ]);
      // The audit row comes after the post is recorded as sent.
      const sentOrder = (ok.deps.recordSignalPostSent as ReturnType<typeof vi.fn>).mock.invocationCallOrder[0];
      const auditOrder = (ok.deps.appendAudit as ReturnType<typeof vi.fn>).mock.invocationCallOrder[0];
      expect(sentOrder).toBeLessThan(auditOrder);

      const refused = createSendTestHarness({
        sender: mkSender(vi.fn().mockRejectedValue(new TelegramApiError('sendMessage refused: Bad Request: chat not found', 400, 400, null))),
        senderReason: null,
      });
      expect(await runSendTest({ tickMs: 1000, nodeDebug: false }, refused.deps)).toBe(1);
      expect(refused.outcomeRecords).toEqual([
        {
          postKey: `test:${now}`,
          owner: 'inst-test-send',
          now,
          status: 'failed',
          lastError: 'sendMessage refused: Bad Request: chat not found',
        },
      ]);
      expect(refused.printed.map((l) => JSON.parse(l))).toEqual([
        { ok: false, step: 'sendMessage', error: 'sendMessage refused: Bad Request: chat not found' },
      ]);

      const insertThrows = createSendTestHarness({ sender: mkSender(vi.fn()), senderReason: null });
      insertThrows.deps.insertSignalPost = vi.fn().mockRejectedValue(new Error('x'.repeat(400)));
      expect(await runSendTest({ tickMs: 1000, nodeDebug: false }, insertThrows.deps)).toBe(1);
      expect(insertThrows.printed).toHaveLength(1);
      expect(JSON.parse(insertThrows.printed[0])).toEqual({ ok: false, step: 'store', error: 'x'.repeat(300) });
      expect(insertThrows.deps.disconnect).toHaveBeenCalledTimes(1);

      const outcomeThrows = createSendTestHarness({
        sender: mkSender(vi.fn().mockRejectedValue(new TelegramUnknownOutcomeError('timeout', true))),
        senderReason: null,
      });
      outcomeThrows.deps.recordSignalPostOutcome = vi.fn().mockRejectedValue(new Error('db down'));
      expect(await runSendTest({ tickMs: 1000, nodeDebug: false }, outcomeThrows.deps)).toBe(1);
      expect(outcomeThrows.printed.map((l) => JSON.parse(l))).toEqual([{ ok: false, step: 'store', error: 'db down' }]);

      const lostClaim = createSendTestHarness({ sender: mkSender(vi.fn().mockResolvedValue({ messageId: 80 })), senderReason: null });
      lostClaim.deps.recordSignalPostSent = vi.fn().mockResolvedValue(false);
      expect(await runSendTest({ tickMs: 1000, nodeDebug: false }, lostClaim.deps)).toBe(1);
      expect(lostClaim.audits).toEqual([]);
      expect(lostClaim.printed.map((l) => JSON.parse(l))).toEqual([
        { ok: true, bot: 'my_test_bot', messageId: 80, recorded: false, error: 'the post row was no longer claimed by this run' },
      ]);
    });

    it('19. runSendTest, getMe refused: resolves 1, nothing inserted, sendMessage never called, disconnect called.', async () => {
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockRejectedValue(new TelegramApiError('unauthorized', 401, null, null)),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const h = createSendTestHarness({ sender: fakeSender, senderReason: null });
      const code = await runSendTest({ tickMs: 1000, nodeDebug: false }, h.deps);

      expect(code).toBe(1);
      expect(h.insertedPosts).toHaveLength(0);
      expect(fakeSender.sendMessage).not.toHaveBeenCalled();
      expect(h.printed).toHaveLength(1);
      const parsed = JSON.parse(h.printed[0]);
      expect(parsed.ok).toBe(false);
      expect(parsed.step).toBe('getMe');
      expect(h.deps.disconnect).toHaveBeenCalledTimes(1);
    });

    it('20. runSendTest, sendMessage refused (a TelegramApiError with status 400): recordSignalPostOutcome with failed and the error message, resolves 1, no audit row. sendMessage of unknown outcome: failed with the outcome of the test send is not known, the printed error is outcome unknown: look at the channel, and sendMessage was called exactly once.', async () => {
      // Part A: refused
      const fakeSenderRefused: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 10, username: 'test_bot' }),
        sendMessage: vi.fn().mockRejectedValue(new TelegramApiError('chat not found', 400, null, null)),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const hRefused = createSendTestHarness({ sender: fakeSenderRefused, senderReason: null });
      const codeRefused = await runSendTest({ tickMs: 1000, nodeDebug: false }, hRefused.deps);

      expect(codeRefused).toBe(1);
      expect(hRefused.outcomeRecords).toHaveLength(1);
      expect(hRefused.outcomeRecords[0].status).toBe('failed');
      expect(hRefused.outcomeRecords[0].lastError).toContain('chat not found');
      expect(hRefused.audits).toHaveLength(0);

      // Part B: unknown outcome
      const fakeSenderUnknown: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 10, username: 'test_bot' }),
        sendMessage: vi.fn().mockRejectedValue(new TelegramUnknownOutcomeError('timeout after 10000ms', true)),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const hUnknown = createSendTestHarness({ sender: fakeSenderUnknown, senderReason: null });
      const codeUnknown = await runSendTest({ tickMs: 1000, nodeDebug: false }, hUnknown.deps);

      expect(codeUnknown).toBe(1);
      expect(fakeSenderUnknown.sendMessage).toHaveBeenCalledTimes(1);
      expect(hUnknown.outcomeRecords).toHaveLength(1);
      expect(hUnknown.outcomeRecords[0].status).toBe('failed');
      expect(hUnknown.outcomeRecords[0].lastError).toBe('the outcome of the test send is not known');
      expect(hUnknown.printed).toHaveLength(1);
      expect(JSON.parse(hUnknown.printed[0])).toEqual({
        ok: false,
        step: 'sendMessage',
        error: 'outcome unknown: look at the channel',
      });
      expect(hUnknown.audits).toHaveLength(0);
    });

    it('21. runSendTest, connect rejects: one printed line with step: connect, resolves 1. insertSignalPost answers false: step: insert, resolves 1, nothing sent.', async () => {
      // Connect rejects
      const fakeSender: ServiceSender = {
        getMe: vi.fn().mockResolvedValue({ id: 10, username: 'test_bot' }),
        sendMessage: vi.fn(),
        pinMessage: vi.fn(),
        checkChat: vi.fn().mockResolvedValue(undefined),
      };
      const hConn = createSendTestHarness({ sender: fakeSender, senderReason: null });
      hConn.deps.connect = vi.fn().mockRejectedValue(new Error('mongo down'));
      const codeConn = await runSendTest({ tickMs: 1000, nodeDebug: false }, hConn.deps);

      expect(codeConn).toBe(1);
      expect(hConn.printed).toHaveLength(1);
      expect(JSON.parse(hConn.printed[0])).toEqual({
        ok: false,
        step: 'connect',
        error: 'mongo down',
      });

      // Insert returns false
      const hInsert = createSendTestHarness({ sender: fakeSender, senderReason: null });
      hInsert.deps.insertSignalPost = vi.fn().mockResolvedValue(false);
      const codeInsert = await runSendTest({ tickMs: 1000, nodeDebug: false }, hInsert.deps);

      expect(codeInsert).toBe(1);
      expect(hInsert.printed).toHaveLength(1);
      expect(JSON.parse(hInsert.printed[0])).toEqual({
        ok: false,
        step: 'insert',
        error: 'a test post with this key exists, try again',
      });
      expect(fakeSender.sendMessage).not.toHaveBeenCalled();
    });
  });

  describe('test 22: leak prevention audit', () => {
    it('22. Over the whole test file (an afterEach): no logged or printed line has a key named token, chatId, chat_id or text, and none contains the fake token string or the substring AAAAAAAA.', () => {
      // This test confirms the afterEach check is in place and verifies an explicit check.
      expect(FORBIDDEN_KEYS).toEqual(['token', 'chatId', 'chat_id', 'text']);
      expect(FAKE_TOKEN).toBe('bot1234567:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA');
    });
  });
});
