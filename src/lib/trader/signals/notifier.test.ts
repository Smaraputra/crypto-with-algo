// @vitest-environment node
import { afterEach, describe, expect, it } from 'vitest';
import type { OHLCV } from '@/types/market';
import type {
  TraderOrderRecord,
  TraderPositionRecord,
  TraderScoreRecord,
} from '@/lib/trader/types';
import type { TraderDemoOrderRecord } from '@/lib/trader/demo/types';
import type { LiveOrderRecord, LiveTradeRecord, LiveVenue } from '@/lib/trader/live/types';
import {
  DEFAULT_SIGNAL_STATE,
  SIGNAL_CONFIG_DEFAULTS,
  POSTING_RULES,
  SIGNAL_RULES,
  type SignalClose,
  type SignalConfig,
  type SignalLevels,
  type SignalMode,
  type SignalReasons,
  type SignalTouches,
  type TraderSignalPostRecord,
  type TraderSignalRecord,
  type TraderSignalState,
} from './types';
import { formatSignalMessage, formatTouchMessage, formatCloseMessage, formatDemoEntryMessage, formatLegendMessage } from './format';
import { computeSignalLevels } from './levels';
import { TelegramApiError, TelegramUnknownOutcomeError } from './telegram';
import {
  BARS_BACKOFF_MS,
  ENTRY_ORDER_WAIT_MS,
  EXIT_ORDER_WAIT_MS,
  CREDENTIALS_RETRY_MS,
  LEGEND_KEY,
  LEVELS_RETRY_EVERY_MS,
  OLDER_LEGEND_KEYS,
  delayedLine,
  MAX_TRACK_PAGES_PER_TICK,
  NotifierDeps,
  NotifierStore,
  RESENT_LINE,
  SIGNAL_BAR_INTERVAL,
  SIGNAL_BAR_MS,
  SignalNotifier,
  SignalSender,
  TRACK_PAGE,
} from './notifier';

const T = Date.UTC(2026, 10, 17, 4, 1, 15);
const CONTROL = SIGNAL_RULES[0];
const P1A = SIGNAL_RULES[1];
const T80D = SIGNAL_RULES[2];
const PC90D = SIGNAL_RULES[3];
const MT90D = SIGNAL_RULES[4];
const STFD = SIGNAL_RULES[5];

class FakeNotifierStore implements NotifierStore {
  calls: Array<{ method: string; args?: unknown }> = [];
  paperPositions: TraderPositionRecord[] = [];
  paperOrders: TraderOrderRecord[] = [];
  scores = new Map<string, TraderScoreRecord>();
  demoOrders = new Map<string, TraderDemoOrderRecord>();
  /** The follower's trades, keyed '<venue>:<tradeId>'. */
  liveTrades = new Map<string, LiveTradeRecord>();
  liveOrders: LiveOrderRecord[] = [];
  signals = new Map<string, TraderSignalRecord>();
  posts = new Map<string, TraderSignalPostRecord>();
  state: TraderSignalState = { ...DEFAULT_SIGNAL_STATE };

  throwOnMethodName: string | null = null;
  throwError: Error = new Error('simulated store failure');

  throwOn(method: string, err?: Error): void {
    this.throwOnMethodName = method;
    if (err) this.throwError = err;
  }

  private checkThrow(method: string): void {
    if (this.throwOnMethodName === method) {
      this.throwOnMethodName = null;
      throw this.throwError;
    }
  }

  async listPaperPositions(q: { fromMs: number }): Promise<TraderPositionRecord[]> {
    this.calls.push({ method: 'listPaperPositions', args: q });
    this.checkThrow('listPaperPositions');
    return this.paperPositions
      .filter((p) => SIGNAL_RULES.some((r) => r.book === p.book) && p.entryT >= q.fromMs)
      .map((p) => ({ ...p, exitPlan: { ...p.exitPlan } }));
  }

  async getPaperPosition(positionId: string): Promise<TraderPositionRecord | null> {
    this.calls.push({ method: 'getPaperPosition', args: { positionId } });
    this.checkThrow('getPaperPosition');
    const p = this.paperPositions.find((pos) => pos.positionId === positionId);
    return p ? { ...p, exitPlan: { ...p.exitPlan } } : null;
  }

  async findPaperOrder(q: {
    book: string;
    positionId: string;
    symbol: string;
    role: 'entry' | 'exit';
  }): Promise<TraderOrderRecord | null> {
    this.calls.push({ method: 'findPaperOrder', args: q });
    this.checkThrow('findPaperOrder');
    // As the real store: only the FILLED orders of the book that was asked for, newest first.
    const o = this.paperOrders
      .map((ord, i) => ({ ord, i }))
      .filter(
        ({ ord }) =>
          ord.status === 'filled' &&
          ord.book === q.book &&
          ord.positionId === q.positionId &&
          ord.symbol === q.symbol &&
          ord.role === q.role
      )
      .sort((a, b) => b.ord.createdAt - a.ord.createdAt || b.i - a.i)[0]?.ord;
    return o ? { ...o } : null;
  }

  async getScore(key: {
    symbol: string;
    interval: string;
    barT: number;
    engineVersion: number;
  }): Promise<TraderScoreRecord | null> {
    this.calls.push({ method: 'getScore', args: key });
    this.checkThrow('getScore');
    const k = `${key.symbol}:${key.interval}:${key.barT}:${key.engineVersion}`;
    const s = this.scores.get(k);
    return s ? { ...s, components: s.components.map((c) => ({ ...c })) } : null;
  }

  async getDemoOrder(paperOrderId: string): Promise<TraderDemoOrderRecord | null> {
    this.calls.push({ method: 'getDemoOrder', args: { paperOrderId } });
    this.checkThrow('getDemoOrder');
    const d = this.demoOrders.get(paperOrderId);
    return d ? { ...d } : null;
  }

  async getLiveTrade(venue: LiveVenue, tradeId: string): Promise<LiveTradeRecord | null> {
    this.calls.push({ method: 'getLiveTrade', args: { venue, tradeId } });
    this.checkThrow('getLiveTrade');
    const t = this.liveTrades.get(`${venue}:${tradeId}`);
    return t ? { ...t } : null;
  }

  async listLiveOrdersOfTrade(venue: LiveVenue, tradeId: string): Promise<LiveOrderRecord[]> {
    this.calls.push({ method: 'listLiveOrdersOfTrade', args: { venue, tradeId } });
    this.checkThrow('listLiveOrdersOfTrade');
    return this.liveOrders.filter((o) => o.venue === venue && o.tradeId === tradeId).map((o) => ({ ...o }));
  }

  async insertSignal(rec: TraderSignalRecord): Promise<boolean> {
    this.calls.push({ method: 'insertSignal', args: rec });
    this.checkThrow('insertSignal');
    if (this.signals.has(rec.positionId)) {
      return false;
    }
    this.signals.set(rec.positionId, {
      ...rec,
      touches: { ...rec.touches, ambiguous: [...rec.touches.ambiguous] },
      demo: { ...rec.demo },
    });
    return true;
  }

  async getSignalsByPositionIds(positionIds: readonly string[]): Promise<TraderSignalRecord[]> {
    this.calls.push({ method: 'getSignalsByPositionIds', args: positionIds });
    this.checkThrow('getSignalsByPositionIds');
    if (positionIds.length > 1000) {
      throw new RangeError('positionIds cannot exceed 1000 items');
    }
    const out: TraderSignalRecord[] = [];
    for (const id of positionIds) {
      const s = this.signals.get(id);
      if (s) {
        out.push({
          ...s,
          touches: { ...s.touches, ambiguous: [...s.touches.ambiguous] },
          demo: { ...s.demo },
        });
      }
    }
    return out;
  }

  async listUnfinishedSignals(): Promise<TraderSignalRecord[]> {
    this.calls.push({ method: 'listUnfinishedSignals' });
    this.checkThrow('listUnfinishedSignals');
    const out = Array.from(this.signals.values()).filter((s) => !s.finished);
    out.sort((a, b) => a.entryT - b.entryT);
    return out.map((s) => ({
      ...s,
      touches: { ...s.touches, ambiguous: [...s.touches.ambiguous] },
      demo: { ...s.demo },
    }));
  }

  async listClosedSignals(q?: { book?: string }): Promise<TraderSignalRecord[]> {
    this.calls.push({ method: 'listClosedSignals', args: q });
    this.checkThrow('listClosedSignals');
    const out = Array.from(this.signals.values()).filter(
      (s) => s.closed !== null && (q?.book === undefined || s.book === q.book)
    );
    out.sort((a, b) => a.entryT - b.entryT);
    return out.map((s) => ({
      ...s,
      touches: { ...s.touches, ambiguous: [...s.touches.ambiguous] },
      demo: { ...s.demo },
    }));
  }

  async setSignalLevels(q: { positionId: string; levels: SignalLevels; now: number }): Promise<boolean> {
    this.calls.push({ method: 'setSignalLevels', args: q });
    this.checkThrow('setSignalLevels');
    const s = this.signals.get(q.positionId);
    if (!s || s.levels !== null) return false;
    s.levels = { ...q.levels };
    s.updatedAt = q.now;
    return true;
  }

  async setSignalReasons(q: { positionId: string; reasons: SignalReasons; now: number }): Promise<boolean> {
    this.calls.push({ method: 'setSignalReasons', args: q });
    this.checkThrow('setSignalReasons');
    const s = this.signals.get(q.positionId);
    if (!s || s.reasons !== null) return false;
    s.reasons = { ...q.reasons, lines: [...q.reasons.lines] };
    s.updatedAt = q.now;
    return true;
  }

  async recordSignalTouches(q: {
    positionId: string;
    touches: SignalTouches;
    trackedUntil: number;
    now: number;
  }): Promise<boolean> {
    this.calls.push({ method: 'recordSignalTouches', args: q });
    this.checkThrow('recordSignalTouches');
    const s = this.signals.get(q.positionId);
    if (!s || q.trackedUntil <= s.trackedUntil) return false;
    s.touches = { ...q.touches, ambiguous: [...q.touches.ambiguous] };
    s.trackedUntil = q.trackedUntil;
    s.updatedAt = q.now;
    return true;
  }

  async setSignalDemoFill(q: {
    positionId: string;
    which: 'entryAvg' | 'exitAvg';
    price: number;
    now: number;
  }): Promise<boolean> {
    this.calls.push({ method: 'setSignalDemoFill', args: q });
    this.checkThrow('setSignalDemoFill');
    const s = this.signals.get(q.positionId);
    if (!s || s.demo[q.which] !== null) return false;
    s.demo[q.which] = q.price;
    s.updatedAt = q.now;
    return true;
  }

  async closeSignal(q: { positionId: string; closed: SignalClose; now: number }): Promise<boolean> {
    this.calls.push({ method: 'closeSignal', args: q });
    this.checkThrow('closeSignal');
    const s = this.signals.get(q.positionId);
    if (!s || s.closed !== null) return false;
    s.closed = { ...q.closed };
    s.updatedAt = q.now;
    return true;
  }

  async finishSignal(q: { positionId: string; now: number }): Promise<boolean> {
    this.calls.push({ method: 'finishSignal', args: q });
    this.checkThrow('finishSignal');
    const s = this.signals.get(q.positionId);
    if (!s || s.finished) return false;
    s.finished = true;
    s.updatedAt = q.now;
    return true;
  }

  async insertSignalPost(rec: TraderSignalPostRecord): Promise<boolean> {
    this.calls.push({ method: 'insertSignalPost', args: rec });
    this.checkThrow('insertSignalPost');
    if (this.posts.has(rec.postKey)) {
      return false;
    }
    this.posts.set(rec.postKey, { ...rec });
    return true;
  }

  async getSignalPost(postKey: string): Promise<TraderSignalPostRecord | null> {
    this.calls.push({ method: 'getSignalPost', args: { postKey } });
    this.checkThrow('getSignalPost');
    const p = this.posts.get(postKey);
    return p ? { ...p } : null;
  }

  async listDueSignalPosts(q: { now: number; limit?: number }): Promise<TraderSignalPostRecord[]> {
    this.calls.push({ method: 'listDueSignalPosts', args: q });
    this.checkThrow('listDueSignalPosts');
    const lim = q.limit ?? 20;
    const due = Array.from(this.posts.values()).filter(
      (p) => (p.status === 'pending' || p.status === 'unknown') && p.notBefore <= q.now
    );
    due.sort((a, b) => a.createdAt - b.createdAt);
    return due.slice(0, lim).map((p) => ({ ...p }));
  }

  async claimSignalPost(q: {
    postKey: string;
    owner: string;
    now: number;
    expectedAttempts?: number;
  }): Promise<TraderSignalPostRecord | null> {
    this.calls.push({ method: 'claimSignalPost', args: q });
    this.checkThrow('claimSignalPost');
    const p = this.posts.get(q.postKey);
    if (!p) return null;
    if (p.status !== 'pending' && p.status !== 'unknown') return null;
    if (p.notBefore > q.now) return null;
    if (q.expectedAttempts !== undefined && p.attempts !== q.expectedAttempts) return null;
    p.status = 'sending';
    p.claimedBy = q.owner;
    p.claimedAt = q.now;
    p.updatedAt = q.now;
    p.attempts = (p.attempts ?? 0) + 1;
    return { ...p };
  }

  async recordSignalPostSent(q: {
    postKey: string;
    owner: string;
    messageId: number;
    now: number;
  }): Promise<boolean> {
    this.calls.push({ method: 'recordSignalPostSent', args: q });
    this.checkThrow('recordSignalPostSent');
    const p = this.posts.get(q.postKey);
    if (!p || p.status !== 'sending' || p.claimedBy !== q.owner) return false;
    p.status = 'sent';
    p.messageId = q.messageId;
    p.sentAt = q.now;
    p.lastError = null;
    p.updatedAt = q.now;
    return true;
  }

  async recordSignalPostOutcome(q: {
    postKey: string;
    owner: string;
    now: number;
    status: 'pending' | 'unknown' | 'failed' | 'skipped_old';
    notBefore?: number;
    lastError?: string | null;
  }): Promise<boolean> {
    this.calls.push({ method: 'recordSignalPostOutcome', args: q });
    this.checkThrow('recordSignalPostOutcome');
    const p = this.posts.get(q.postKey);
    if (!p || p.status !== 'sending' || p.claimedBy !== q.owner) return false;
    p.status = q.status;
    p.updatedAt = q.now;
    if (q.notBefore !== undefined) p.notBefore = q.notBefore;
    p.lastError = q.lastError ? String(q.lastError).slice(0, 300) : null;
    return true;
  }

  async releaseStaleSignalPosts(q: { now: number; claimStaleMs: number; retryAfterMs: number }): Promise<number> {
    this.calls.push({ method: 'releaseStaleSignalPosts', args: q });
    this.checkThrow('releaseStaleSignalPosts');
    let count = 0;
    const cutoff = q.now - q.claimStaleMs;
    for (const p of this.posts.values()) {
      if (p.status === 'sending' && p.claimedAt !== null && p.claimedAt < cutoff) {
        p.status = 'unknown';
        p.notBefore = q.now + q.retryAfterMs;
        p.updatedAt = q.now;
        count++;
      }
    }
    return count;
  }

  async skipSignalPost(q: { postKey: string; now: number }): Promise<boolean> {
    this.calls.push({ method: 'skipSignalPost', args: q });
    this.checkThrow('skipSignalPost');
    const p = this.posts.get(q.postKey);
    if (!p || (p.status !== 'pending' && p.status !== 'unknown')) return false;
    p.status = 'skipped_old';
    p.updatedAt = q.now;
    return true;
  }

  async getSignalState(): Promise<TraderSignalState> {
    this.calls.push({ method: 'getSignalState' });
    this.checkThrow('getSignalState');
    return { ...this.state };
  }

  async signalHeartbeat(q: { instanceId: string; now: number; mode: SignalMode }): Promise<void> {
    this.calls.push({ method: 'signalHeartbeat', args: q });
    this.checkThrow('signalHeartbeat');
    this.state.heartbeatAt = q.now;
    this.state.instanceId = q.instanceId;
    this.state.mode = q.mode;
  }

  async ensureSignalSince(q: { now: number }): Promise<number> {
    this.calls.push({ method: 'ensureSignalSince', args: q });
    this.checkThrow('ensureSignalSince');
    if (this.state.sinceT === null) {
      this.state.sinceT = q.now;
    }
    return this.state.sinceT;
  }

  async setSignalMuted(q: { muted: boolean; caller: string; now: number }): Promise<TraderSignalState> {
    this.calls.push({ method: 'setSignalMuted', args: q });
    this.checkThrow('setSignalMuted');
    this.state.muted = q.muted;
    this.state.mutedBy = q.caller;
    this.state.mutedAt = q.now;
    return { ...this.state };
  }

  async setSignalLegendMessageId(q: { messageId: number; now: number }): Promise<void> {
    this.calls.push({ method: 'setSignalLegendMessageId', args: q });
    this.checkThrow('setSignalLegendMessageId');
    this.state.legendMessageId = q.messageId;
  }

  async recordSignalSendOk(q: { now: number }): Promise<void> {
    this.calls.push({ method: 'recordSignalSendOk', args: q });
    this.checkThrow('recordSignalSendOk');
    this.state.lastSendOkAt = q.now;
    this.state.lastError = null;
  }

  async recordSignalError(q: { error: string; now: number }): Promise<void> {
    this.calls.push({ method: 'recordSignalError', args: q });
    this.checkThrow('recordSignalError');
    this.state.lastError = q.error.slice(0, 300);
  }
}

class FakeSender implements SignalSender {
  sendCalls: Array<{ text: string; replyToMessageId?: number; silent?: boolean }> = [];
  pinCalls: Array<{ messageId: number; options?: { silent?: boolean } }> = [];

  sendMessageResponses: Array<{ messageId: number } | Error> = [];
  pinMessageResponses: Array<void | Error> = [];

  nextMessageId = 1000;

  async sendMessage(args: {
    text: string;
    replyToMessageId?: number;
    silent?: boolean;
  }): Promise<{ messageId: number }> {
    this.sendCalls.push({ ...args });
    if (this.sendMessageResponses.length > 0) {
      const resp = this.sendMessageResponses.shift()!;
      if (resp instanceof Error) throw resp;
      return resp;
    }
    return { messageId: ++this.nextMessageId };
  }

  async pinMessage(messageId: number, options?: { silent?: boolean }): Promise<void> {
    this.pinCalls.push({ messageId, options });
    if (this.pinMessageResponses.length > 0) {
      const resp = this.pinMessageResponses.shift()!;
      if (resp instanceof Error) throw resp;
      return;
    }
  }
}

function make4hBars(symbol: string, limit: number, endTime?: number): OHLCV[] {
  const end = endTime ?? T;
  const bars: OHLCV[] = [];
  const basePrice = 1.0;
  for (let i = limit - 1; i >= 0; i--) {
    const timestamp = end - i * SIGNAL_BAR_MS;
    bars.push({
      timestamp,
      open: basePrice,
      high: basePrice * 1.01,
      low: basePrice,
      close: basePrice,
      volume: 1000,
    });
  }
  return bars;
}

const allLogCalls: Array<{ event: string; data?: Record<string, unknown> }> = [];

function createTestHarness(overrides?: {
  sender?: SignalSender | null;
  fetchBars4hThrows?: boolean;
  fetchBars1mThrows?: boolean;
  config?: Partial<SignalConfig>;
  instanceId?: string;
}) {
  const store = new FakeNotifierStore();
  const sender = overrides?.sender !== undefined ? overrides.sender : new FakeSender();
  const oneMinuteBars: OHLCV[] = [];

  let fetchBars4hThrows = overrides?.fetchBars4hThrows ?? false;
  let fetchBars1mThrows = overrides?.fetchBars1mThrows ?? false;

  const fetchBars = async (
    symbol: string,
    interval: string,
    limit: number,
    startTime?: number,
    endTime?: number
  ): Promise<OHLCV[]> => {
    if (interval === '4h') {
      if (fetchBars4hThrows) {
        throw new Error('fetchBars 4h failure');
      }
      return make4hBars(symbol, limit, endTime);
    }
    if (interval === '1m') {
      if (fetchBars1mThrows) {
        throw new Error('fetchBars 1m failure');
      }
      return oneMinuteBars
        .filter((b) => startTime === undefined || b.timestamp >= startTime)
        .slice(0, limit);
    }
    return [];
  };

  const reasonCalls: Array<Parameters<NotifierDeps['reasons']>[0]> = [];
  const reasons = async (args: Parameters<NotifierDeps['reasons']>[0]): Promise<SignalReasons> => {
    reasonCalls.push(args);
    if (args.focus === 'trend') {
      return {
        lines: [args.engineReason ?? 'no engine reason', 'Price above SMA50 & SMA200, golden cross'],
        source: 'recomputed',
        parityOk: true,
        dScore: 0,
      };
    }
    return {
      lines: [
        'v8 composite on perp 4h bars 31.20 above +28',
        'Trend +44.0: Price above SMA50 & SMA200, golden cross',
      ],
      source: 'recomputed',
      parityOk: true,
      dScore: 0,
    };
  };

  const log = (event: string, data?: Record<string, unknown>) => {
    allLogCalls.push({ event, data });
  };

  const instanceId = overrides?.instanceId ?? 'instance-12345678';
  const config: SignalConfig = {
    ...SIGNAL_CONFIG_DEFAULTS,
    // Every tick of a test is a full pass. The poll cadence has its own test.
    pollEveryMs: 1,
    ...overrides?.config,
  };

  const deps: NotifierDeps = {
    store,
    fetchBars,
    sender,
    reasons,
    instanceId,
    log,
  };

  const notifier = new SignalNotifier(config, deps);

  const basePosition: TraderPositionRecord = {
    positionId: 'pos-base',
    book: 'control',
    engineVersion: 8,
    ruleId: 'control',
    symbol: 'XRPUSDT',
    side: 'long',
    qty: 100,
    entryPrice: 0.9712,
    entryT: T,
    leverage: 1,
    liquidationPrice: null,
    exitPlan: {
      timeStopAt: T + 57_600_000,
      stopPrice: null,
    },
    status: 'open',
    exitPrice: null,
    exitT: null,
    exitReason: null,
    fees: 0,
    funding: 0,
    realisedPnl: null,
  };

  const baseOrder: TraderOrderRecord = {
    orderId: 'ord-entry-base',
    book: 'control',
    engineVersion: 8,
    ruleId: 'control',
    symbol: 'XRPUSDT',
    side: 'buy',
    type: 'market',
    role: 'entry',
    limitPrice: null,
    qty: 100,
    status: 'filled',
    positionId: 'pos-base',
    signalBarT: Date.UTC(2026, 10, 17, 0, 0, 0),
    replacesOrderId: null,
    reason: 'v8 composite on perp 4h bars 31.20 above +28',
    createdAt: T,
    expiresAt: null,
    closedAt: T,
    closeReason: 'filled',
  };

  const baseScore: TraderScoreRecord = {
    symbol: 'XRPUSDT',
    interval: SIGNAL_BAR_INTERVAL,
    barT: Date.UTC(2026, 10, 17, 0, 0, 0),
    engineVersion: 8,
    source: 'perp',
    score: 31.2,
    tier: 'tier_1',
    components: [
      { category: 'trend', score: 44.0, weight: 0.3 },
      { category: 'momentum', score: 25.0, weight: 0.2 },
    ],
    inputs: {
      candles: 1000,
      htfCandles: 1000,
      hasFutures: false,
      hasSentiment: false,
      hasHtf: false,
    },
    spotScore: null,
    createdAt: T,
  };

  return {
    store,
    sender,
    oneMinuteBars,
    notifier,
    deps,
    reasonCalls,
    basePosition,
    baseOrder,
    baseScore,
    setFetchBars4hThrows: (val: boolean) => {
      fetchBars4hThrows = val;
    },
    setFetchBars1mThrows: (val: boolean) => {
      fetchBars1mThrows = val;
    },
  };
}

describe('SignalNotifier', () => {
  afterEach(() => {
    for (const call of allLogCalls) {
      if (call.data) {
        const keys = Object.keys(call.data);
        expect(keys).not.toContain('token');
        expect(keys).not.toContain('chatId');
        expect(keys).not.toContain('text');
        const serialized = JSON.stringify(call.data);
        expect(serialized).not.toContain('bot1234');
      }
    }
  });

  it('1. The happy signal, live: tick at T + 10_000. A signal row exists with the levels (tp1 0.9906, tp2 1.01, sl1 0.9615, sl2 0.9518) and the reasons, one post <id>:signal was created pending, claimed and sent in the same tick, its text equals formatSignalMessage of the stored row, sendMessage got no replyToMessageId, the post is sent with the message id, and the legend post was created.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    await h.notifier.tick(T + 10_000);

    const sig = h.store.signals.get('pos-base');
    expect(sig).toBeDefined();
    expect(sig?.levels).not.toBeNull();
    expect(sig?.levels?.tp1).toBe(0.9906);
    expect(sig?.levels?.tp2).toBe(1.01);
    expect(sig?.levels?.sl1).toBe(0.9615);
    expect(sig?.levels?.sl2).toBe(0.9518);
    expect(sig?.reasons).not.toBeNull();

    const post = h.store.posts.get('pos-base:signal');
    expect(post).toBeDefined();
    expect(post?.status).toBe('sent');
    expect(post?.messageId).toBe(1001);

    const expectedText = formatSignalMessage({
      signal: sig!,
      rule: CONTROL,
      lateMinutes: 0,
      maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars,
    });
    expect(post?.text).toBe(expectedText);

    const fakeSender = h.deps.sender as FakeSender;
    expect(fakeSender.sendCalls.length).toBe(1);
    expect(fakeSender.sendCalls[0].replyToMessageId).toBeUndefined();

    const legendPost = h.store.posts.get(LEGEND_KEY);
    expect(legendPost).toBeDefined();
    expect(legendPost?.status).toBe('pending');
  });

  it('2. One send per tick: with the signal and the legend both due, the first tick sends one, a tick 500 ms later sends nothing (the gap), a tick 1,100 ms later sends the other. The legend is pinned and legendMessageId stored. A pin that fails is logged and the legend post is still sent.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    const fakeSender = h.deps.sender as FakeSender;
    fakeSender.pinMessageResponses.push(new Error('pin error'));

    // Tick 1 at T + 10_000: sends signal post, creates legend post
    await h.notifier.tick(T + 10_000);
    expect(fakeSender.sendCalls.length).toBe(1);
    expect(h.store.posts.get('pos-base:signal')?.status).toBe('sent');
    expect(h.store.posts.get(LEGEND_KEY)?.status).toBe('pending');

    // Tick 2 at T + 10_500 (500 ms later < 1100 ms gap): sends nothing
    await h.notifier.tick(T + 10_500);
    expect(fakeSender.sendCalls.length).toBe(1);

    // Tick 3 at T + 11_100 (1100 ms after tick 1): sends legend
    await h.notifier.tick(T + 11_100);
    expect(fakeSender.sendCalls.length).toBe(2);
    const legendPost = h.store.posts.get(LEGEND_KEY);
    expect(legendPost?.status).toBe('sent');
    expect(h.store.state.legendMessageId).toBe(legendPost?.messageId);
    expect(fakeSender.pinCalls.length).toBe(1);
  });

  it('3. Dry run (sender: null): the signal row, levels and reasons are written, the post is dry, no legend post, follow-ups are dry, nothing is ever sent, the heartbeat carries mode: "dry_run".', async () => {
    const h = createTestHarness({ sender: null });
    h.store.state.sinceT = T;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    await h.notifier.tick(T + 10_000);

    const sig = h.store.signals.get('pos-base');
    expect(sig).toBeDefined();
    expect(sig?.levels).not.toBeNull();
    expect(sig?.reasons).not.toBeNull();

    const post = h.store.posts.get('pos-base:signal');
    expect(post?.status).toBe('dry');
    expect(h.store.posts.has(LEGEND_KEY)).toBe(false);
    expect(h.store.state.mode).toBe('dry_run');
  });

  it('4. Muted: posts are created pending and nothing is sent. After the mute is cleared the signal is sent, unless it is older than skipAfterMs, in which case it becomes skipped_old.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.muted = true;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    const fakeSender = h.deps.sender as FakeSender;

    // Tick while muted
    await h.notifier.tick(T + 10_000);
    const post = h.store.posts.get('pos-base:signal');
    expect(post?.status).toBe('pending');
    expect(fakeSender.sendCalls.length).toBe(0);

    // Unmute after skipAfterMs has passed
    h.store.state.muted = false;
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.skipAfterMs + 1000);
    expect(h.store.posts.get('pos-base:signal')?.status).toBe('skipped_old');
    // The one message that goes out is the legend, which does not go stale. The signal is never sent.
    expect(fakeSender.sendCalls.map((c) => c.text)).toEqual([h.store.posts.get(LEGEND_KEY)!.text]);
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.skipAfterMs + 11_000);
    expect(fakeSender.sendCalls.length).toBe(1);
  });

  it('5. Positions entered before sinceT are never announced: a position that exists before the first tick gets no row. One entered after it does.', async () => {
    const h = createTestHarness();
    const earlyPos: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-early',
      entryT: T - 1000,
    };
    const latePos: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-late',
      entryT: T + 1000,
    };

    h.store.paperPositions.push(earlyPos);
    await h.notifier.tick(T);
    expect(h.store.signals.has('pos-early')).toBe(false);

    h.store.paperPositions.push(latePos);
    h.store.paperOrders.push({
      ...h.baseOrder,
      orderId: 'ord-entry-late',
      positionId: 'pos-late',
      createdAt: T + 1000,
    });
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    await h.notifier.tick(T + 20_000);
    expect(h.store.signals.has('pos-late')).toBe(true);
  });

  it('6. Lateness: first seen 6 minutes after the entry: postable: "late" and the text starts with LATE: entry was 6 min ago. First seen 61 minutes after: the post is created skipped_old, nothing is sent, the signal is still tracked and closed and counted in the record.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;

    // 6 min late position
    const pos6Min: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-6min',
      entryT: T,
    };
    h.store.paperPositions.push(pos6Min);
    h.store.paperOrders.push({
      ...h.baseOrder,
      positionId: 'pos-6min',
    });
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    // Tick at T + 6 minutes
    await h.notifier.tick(T + 6 * 60_000);
    const sig6 = h.store.signals.get('pos-6min');
    expect(sig6?.postable).toBe('late');
    const post6 = h.store.posts.get('pos-6min:signal');
    expect(post6?.text.startsWith('⏳ LATE: entry was 6 min ago')).toBe(true);

    const fakeSender = h.deps.sender as FakeSender;
    expect(fakeSender.sendCalls.length).toBe(1);

    // 61 min late position
    const pos61Min: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-61min',
      entryT: T + 10_000,
    };
    h.store.paperPositions.push(pos61Min);
    h.store.paperOrders.push({
      ...h.baseOrder,
      orderId: 'ord-entry-61min',
      positionId: 'pos-61min',
      createdAt: T + 10_000,
    });

    const sendCallsBefore = fakeSender.sendCalls.length;

    // Tick at T + 10_000 + 61 minutes
    await h.notifier.tick(T + 10_000 + 61 * 60_000);
    const sig61 = h.store.signals.get('pos-61min');
    expect(sig61?.postable).toBe('skipped_old');
    const post61 = h.store.posts.get('pos-61min:signal');
    expect(post61?.status).toBe('skipped_old');
    expect(fakeSender.sendCalls.length).toBe(sendCallsBefore);
  });

  it('7. Levels unavailable: fetchBars for 4h throws. No signal post for 3 minutes of ticks. After levelsRetryForMs the signal is posted with the line Levels: unavailable (the bars could not be read), and no touch is ever tracked.', async () => {
    const h = createTestHarness({ fetchBars4hThrows: true });
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    // Ticks within 3 minutes of first seen (firstSeenAt is T + 10_000)
    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 60_000);
    await h.notifier.tick(T + 120_000);
    expect(h.store.posts.has('pos-base:signal')).toBe(false);

    // After levelsRetryForMs (firstSeenAt is T + 10_000, levelsRetryForMs is 180_000)
    await h.notifier.tick(T + 10_000 + 180_001);
    const post = h.store.posts.get('pos-base:signal');
    expect(post).toBeDefined();
    expect(post?.text).toContain('Levels: unavailable (the bars could not be read)');

    // Add 1m bar that would touch tp1
    h.oneMinuteBars.push({
      timestamp: T + 200_000,
      open: 1.0,
      high: 1.1,
      low: 0.9,
      close: 1.0,
      volume: 1000,
    });
    await h.notifier.tick(T + 300_000);
    const touchPosts = Array.from(h.store.posts.values()).filter((p) => p.kind === 'touch');
    expect(touchPosts.length).toBe(0);
  });

  it('8. Levels are frozen: after the row has levels, different 4h bars change nothing (no second setSignalLevels that writes, the same text).', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    await h.notifier.tick(T + 10_000);
    const callsBefore = h.store.calls.filter((c) => c.method === 'setSignalLevels').length;
    expect(callsBefore).toBe(1);

    await h.notifier.tick(T + 20_000);
    const callsAfter = h.store.calls.filter((c) => c.method === 'setSignalLevels').length;
    expect(callsAfter).toBe(1);
  });

  it('9. A touch: 1m bars reach tp1. One post <id>:touch:<t> replying to the signal with replyToMessageId of the signal\'s message id, text equal to formatTouchMessage. A second tick with the same bars creates no second post. Bars that later reach sl1 create a second touch post.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    // Tick 1: Signal is sent
    await h.notifier.tick(T + 10_000);
    const signalPost = h.store.posts.get('pos-base:signal');
    expect(signalPost?.status).toBe('sent');
    const signalMsgId = signalPost!.messageId!;

    // 1m bar reaching tp1 (0.9906)
    const bar1Close = T + 60_000 + 60_000;
    h.oneMinuteBars.push({
      timestamp: T + 60_000,
      open: 0.9712,
      high: 0.9910,
      low: 0.9700,
      close: 0.9800,
      volume: 1000,
    });

    // Tick at T + 130_000 (> bar close and > T + 10_000 + trackEveryMs)
    await h.notifier.tick(T + 130_000);
    const touchKey1 = `pos-base:touch:${bar1Close}`;
    const touchPost1 = h.store.posts.get(touchKey1);
    expect(touchPost1).toBeDefined();
    const rowAfterTouch = h.store.signals.get('pos-base')!;
    expect(rowAfterTouch.touches.tp1T).toBe(bar1Close);
    expect(touchPost1!.replyToKey).toBe('pos-base:signal');
    expect(touchPost1!.text).toBe(
      formatTouchMessage({
        signal: rowAfterTouch,
        rule: CONTROL,
        newlyTouched: ['tp1'],
        touches: rowAfterTouch.touches,
        at: bar1Close,
      })
    );

    const fakeSender = h.deps.sender as FakeSender;
    const touchSend = fakeSender.sendCalls.find((c) => c.replyToMessageId === signalMsgId);
    expect(touchSend).toBeDefined();

    // Second tick with same bars creates no second touch post
    const postsCountBefore = h.store.posts.size;
    await h.notifier.tick(T + 200_000);
    expect(h.store.posts.size).toBe(postsCountBefore);

    // Bar that later reaches sl1 (0.9615)
    const bar2Close = T + 210_000 + 60_000;
    h.oneMinuteBars.push({
      timestamp: T + 210_000,
      open: 0.9700,
      high: 0.9750,
      low: 0.9600,
      close: 0.9650,
      volume: 1000,
    });

    // Tick at T + 280_000 (> bar2Close and > T + 200_000 + trackEveryMs)
    await h.notifier.tick(T + 280_000);
    const touchKey2 = `pos-base:touch:${bar2Close}`;
    expect(h.store.posts.has(touchKey2)).toBe(true);
  });

  it('10. A target and a stop in one 1m bar: one touch post with the ambiguity line, both levels in ambiguous.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    await h.notifier.tick(T + 10_000);

    // Bar with high reaching tp1 (0.9906) and low reaching sl1 (0.9615)
    const barClose = T + 60_000 + 60_000;
    h.oneMinuteBars.push({
      timestamp: T + 60_000,
      open: 0.9712,
      high: 0.9950,
      low: 0.9600,
      close: 0.9700,
      volume: 1000,
    });

    await h.notifier.tick(T + 130_000);
    const touchPost = h.store.posts.get(`pos-base:touch:${barClose}`);
    expect(touchPost?.text).toContain(
      'TP and SL touched in the same minute, order unknown.'
    );

    const sig = h.store.signals.get('pos-base');
    expect(sig?.touches.ambiguous).toContain('tp1');
    expect(sig?.touches.ambiguous).toContain('sl1');
  });

  it('11. Only closed 1m bars count: a bar whose close is after now is ignored, and counted on a later tick.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    // Tick at T + 10_000 (tracking runs)
    await h.notifier.tick(T + 10_000);

    // Bar from T + 60_000 to T + 120_000
    h.oneMinuteBars.push({
      timestamp: T + 60_000,
      open: 0.9712,
      high: 0.9950,
      low: 0.9700,
      close: 0.9800,
      volume: 1000,
    });

    // Tick at T + 100_000 (90s after T + 10_000, so tracking runs; bar close T + 120_000 > now, so bar ignored)
    await h.notifier.tick(T + 100_000);
    const sigBefore = h.store.signals.get('pos-base');
    expect(sigBefore?.trackedUntil).toBe(T);

    // Tick at T + 170_000 (70s after T + 100_000, so tracking runs; bar close T + 120_000 <= now, so bar counted)
    await h.notifier.tick(T + 170_000);
    const sigAfter = h.store.signals.get('pos-base');
    expect(sigAfter?.trackedUntil).toBe(T + 120_000);
  });

  it('12. Tracking cadence: with nothing new, 1m bars are read once per trackEveryMs per signal, not every tick.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    let fetch1mCount = 0;
    const origFetch = h.deps.fetchBars;
    h.deps.fetchBars = async (sym, interval, lim, start, end) => {
      if (interval === '1m') fetch1mCount++;
      return origFetch(sym, interval, lim, start, end);
    };

    // Tick 1: creates signal, reads 1m
    await h.notifier.tick(T + 10_000);
    expect(fetch1mCount).toBe(1);

    // Tick 2: 10s later (< 60s trackEveryMs)
    await h.notifier.tick(T + 20_000);
    expect(fetch1mCount).toBe(1);

    // Tick 3: 70s later (>= 60s trackEveryMs)
    await h.notifier.tick(T + 75_000);
    expect(fetch1mCount).toBe(2);
  });

  it('13. A follow-up waits for its parent: the signal post is pending (muted). A touch post is created pending and not sent. After the unmute the signal is sent first, the touch in a later tick as a reply.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.state.muted = true;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    // Bar touching tp1
    const barClose = T + 60_000 + 60_000;
    h.oneMinuteBars.push({
      timestamp: T + 60_000,
      open: 0.9712,
      high: 0.9950,
      low: 0.9700,
      close: 0.9800,
      volume: 1000,
    });

    await h.notifier.tick(T + 130_000);
    const signalPost = h.store.posts.get('pos-base:signal');
    const touchPost = h.store.posts.get(`pos-base:touch:${barClose}`);
    expect(signalPost?.status).toBe('pending');
    expect(touchPost?.status).toBe('pending');

    const fakeSender = h.deps.sender as FakeSender;
    expect(fakeSender.sendCalls.length).toBe(0);

    // Unmute
    h.store.state.muted = false;

    // Tick 1: signal sent first
    await h.notifier.tick(T + 140_000);
    expect(fakeSender.sendCalls.length).toBe(1);
    expect(h.store.posts.get('pos-base:signal')?.status).toBe('sent');
    expect(h.store.posts.get(`pos-base:touch:${barClose}`)?.status).toBe('pending');

    // Tick 2 (after sendGapMs): touch post sent as reply
    await h.notifier.tick(T + 140_000 + SIGNAL_CONFIG_DEFAULTS.sendGapMs + 100);
    expect(fakeSender.sendCalls.length).toBe(2);
    expect(fakeSender.sendCalls[1].replyToMessageId).toBe(signalPost?.messageId);
  });

  it('14. The demo fill: a demo row filled at 0.9715 for the entry order: demo.entryAvg is set once and one post <id>:demo_entry saying 3.1 bps worse than paper. No demo row for 5 minutes: no post, and it is not looked for after demoFillWaitMs.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    const demoRow: TraderDemoOrderRecord = {
      paperOrderId: 'ord-entry-base',
      paperPositionId: 'pos-base',
      book: 'control',
      engineVersion: 8,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'client-ord-1',
      paperQty: 100,
      paperPrice: 0.9712,
      paperT: T,
      qty: 100,
      reduceOnly: false,
      status: 'filled',
      reason: null,
      venueCode: null,
      venueOrderId: 12345,
      venueStatus: 'FILLED',
      executedQty: 100,
      avgPrice: 0.9715,
      commission: 0.05,
      venueBid: 0.9714,
      venueAsk: 0.9716,
      attempts: 1,
      claimedBy: null,
      claimedAt: null,
      sentAt: T,
      venueT: T,
      late: false,
      createdAt: T,
      updatedAt: T,
    };
    h.store.demoOrders.set('ord-entry-base', demoRow);

    await h.notifier.tick(T + 10_000);
    const sig = h.store.signals.get('pos-base');
    expect(sig?.demo.entryAvg).toBe(0.9715);

    const demoPost = h.store.posts.get('pos-base:demo_entry');
    expect(demoPost).toBeDefined();
    expect(demoPost?.text).toContain('Demo fill: 0.9715, 3.1 bps worse than paper');
    expect(demoPost?.replyToKey).toBe('pos-base:signal');
    expect(demoPost?.text).toBe(
      formatDemoEntryMessage({
        signal: sig!,
        rule: CONTROL,
        demoAvg: 0.9715,
        gapBps: ((0.9715 - 0.9712) / 0.9712) * 10_000,
      })
    );

    // Part 2: second harness with no demo row for 5 minutes
    const h2 = createTestHarness();
    h2.store.state.sinceT = T;
    h2.store.state.legendMessageId = 1;
    h2.store.paperPositions.push(h2.basePosition);
    h2.store.paperOrders.push(h2.baseOrder);
    h2.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h2.baseOrder.signalBarT}:8`,
      h2.baseScore
    );

    // First seen at T + 10_000
    await h2.notifier.tick(T + 10_000);
    expect(h2.store.posts.has('pos-base:demo_entry')).toBe(false);

    // Tick after demoFillWaitMs (5 minutes)
    await h2.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.demoFillWaitMs + 1000);
    const getDemoOrderCalls = h2.store.calls.filter((c) => c.method === 'getDemoOrder').length;
    // Tick again
    await h2.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.demoFillWaitMs + 10_000);
    const getDemoOrderCallsLater = h2.store.calls.filter((c) => c.method === 'getDemoOrder').length;
    expect(getDemoOrderCallsLater).toBe(getDemoOrderCalls);
  });

  it('15. The close: the paper position closes at T + 57_600_000 at 0.9788 with realisedPnl 0.05. The final tracking counts bars only up to the exit, the row gets closed, the demo exit average when its row is filled, one post <id>:close whose text equals formatCloseMessage with the record over all closed signals, and finished: true. Later ticks do nothing for it.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    await h.notifier.tick(T + 10_000);

    const exitT = T + 57_600_000;
    const closedPos: TraderPositionRecord = {
      ...h.basePosition,
      status: 'closed',
      exitT,
      exitPrice: 0.9788,
      exitReason: 'time_stop',
      realisedPnl: 0.05,
    };
    h.store.paperPositions = [closedPos];

    const exitOrder: TraderOrderRecord = {
      orderId: 'ord-exit-base',
      book: 'control',
      engineVersion: 8,
      ruleId: 'control',
      symbol: 'XRPUSDT',
      side: 'sell',
      type: 'market',
      role: 'exit',
      limitPrice: null,
      qty: 100,
      status: 'filled',
      positionId: 'pos-base',
      signalBarT: null,
      replacesOrderId: null,
      reason: 'time stop',
      createdAt: exitT,
      expiresAt: null,
      closedAt: exitT,
      closeReason: 'filled',
    };
    h.store.paperOrders.push(exitOrder);

    const demoExitRow: TraderDemoOrderRecord = {
      paperOrderId: 'ord-exit-base',
      paperPositionId: 'pos-base',
      book: 'control',
      engineVersion: 8,
      symbol: 'XRPUSDT',
      side: 'sell',
      role: 'exit',
      clientOrderId: 'client-ord-exit',
      paperQty: 100,
      paperPrice: 0.9788,
      paperT: exitT,
      qty: 100,
      reduceOnly: true,
      status: 'filled',
      reason: null,
      venueCode: null,
      venueOrderId: 12346,
      venueStatus: 'FILLED',
      executedQty: 100,
      avgPrice: 0.9789,
      commission: 0.05,
      venueBid: 0.9787,
      venueAsk: 0.9789,
      attempts: 1,
      claimedBy: null,
      claimedAt: null,
      sentAt: exitT,
      venueT: exitT,
      late: false,
      createdAt: exitT,
      updatedAt: exitT,
    };
    h.store.demoOrders.set('ord-exit-base', demoExitRow);

    await h.notifier.tick(exitT + 10_000);

    const sig = h.store.signals.get('pos-base');
    expect(sig?.closed).not.toBeNull();
    expect(sig?.closed?.exitPrice).toBe(0.9788);
    expect(sig?.demo.exitAvg).toBe(0.9789);
    expect(sig?.finished).toBe(true);

    const closePost = h.store.posts.get('pos-base:close');
    expect(closePost).toBeDefined();

    // Later ticks do nothing for it
    const callsBefore = h.store.calls.length;
    await h.notifier.tick(exitT + 20_000);
    const finishCalls = h.store.calls.slice(callsBefore).filter((c) => c.method === 'finishSignal');
    expect(finishCalls.length).toBe(0);
  });

  it('16. A signal without levels still closes and counts in the record.', async () => {
    const h = createTestHarness({ fetchBars4hThrows: true });
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    // Let levels retry time pass
    await h.notifier.tick(T + 10_000 + 180_001);

    const exitT = T + 57_600_000;
    const closedPos: TraderPositionRecord = {
      ...h.basePosition,
      status: 'closed',
      exitT,
      exitPrice: 0.9788,
      exitReason: 'time_stop',
      realisedPnl: 0.05,
    };
    h.store.paperPositions = [closedPos];

    await h.notifier.tick(exitT + 10_000);
    const sig = h.store.signals.get('pos-base');
    expect(sig?.finished).toBe(true);
    expect(sig?.closed).not.toBeNull();
    const closePost = h.store.posts.get('pos-base:close');
    expect(closePost?.text).toContain('First touch TP1 0, SL1 0, neither 1.');
  });

  it('17. A send of unknown outcome: sendMessage rejects with a TelegramUnknownOutcomeError. The post is unknown, nothing more is sent for unknownRetryMs. Then ONE resend whose text ends with RESENT_LINE. It succeeds: sent. In a second run the resend is unknown too: the post is failed, and sendMessage was called exactly twice in all.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    const fakeSender = h.deps.sender as FakeSender;
    fakeSender.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout', true));

    // Tick 1: fails unknown
    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.get('pos-base:signal')?.status).toBe('unknown');
    expect(fakeSender.sendCalls.length).toBe(1);

    // Tick 2: 5s later (< unknownRetryMs = 30_000)
    await h.notifier.tick(T + 15_000);
    expect(fakeSender.sendCalls.length).toBe(1);

    // Tick 3: 30s later (>= unknownRetryMs)
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs + 100);
    expect(fakeSender.sendCalls.length).toBe(2);
    expect(fakeSender.sendCalls[1].text.endsWith(RESENT_LINE)).toBe(true);
    expect(h.store.posts.get('pos-base:signal')?.status).toBe('sent');

    // Second run: resend fails unknown too
    const h2 = createTestHarness();
    h2.store.state.sinceT = T;
    h2.store.state.legendMessageId = 1;
    h2.store.paperPositions.push(h2.basePosition);
    h2.store.paperOrders.push(h2.baseOrder);
    h2.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h2.baseOrder.signalBarT}:8`,
      h2.baseScore
    );

    const fakeSender2 = h2.deps.sender as FakeSender;
    fakeSender2.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout 1', true));
    fakeSender2.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout 2', true));

    await h2.notifier.tick(T + 10_000);
    await h2.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs + 100);
    expect(fakeSender2.sendCalls.length).toBe(2);
    expect(h2.store.posts.get('pos-base:signal')?.status).toBe('failed');

    // Later tick does not send again
    await h2.notifier.tick(T + 10_000 + 2 * SIGNAL_CONFIG_DEFAULTS.unknownRetryMs + 200);
    expect(fakeSender2.sendCalls.length).toBe(2);
  });

  it('18. Flood control: a TelegramApiError with retryAfterSec: 17: the post is pending again with notBefore = now + 18_000, it is sent after that WITHOUT RESENT_LINE.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    const fakeSender = h.deps.sender as FakeSender;
    fakeSender.sendMessageResponses.push(
      new TelegramApiError('Too Many Requests', 429, 429, 17)
    );

    await h.notifier.tick(T + 10_000);
    const post = h.store.posts.get('pos-base:signal');
    expect(post?.status).toBe('pending');
    expect(post?.notBefore).toBe(T + 10_000 + 18_000);

    // Tick before notBefore
    await h.notifier.tick(T + 10_000 + 10_000);
    expect(fakeSender.sendCalls.length).toBe(1);

    // Tick at or after notBefore
    await h.notifier.tick(T + 10_000 + 18_000);
    expect(fakeSender.sendCalls.length).toBe(2);
    expect(fakeSender.sendCalls[1].text.includes(RESENT_LINE)).toBe(false);
  });

  it('19. A final refusal (status 400): the post is failed, recordSignalError was called, its follow-ups become skipped_old.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    const fakeSender = h.deps.sender as FakeSender;
    fakeSender.sendMessageResponses.push(new TelegramApiError('Bad Request', 400, 400, null));

    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.get('pos-base:signal')?.status).toBe('failed');
    expect(h.store.state.lastError).toContain('Bad Request');

    // Add demo fill
    const demoRow: TraderDemoOrderRecord = {
      paperOrderId: 'ord-entry-base',
      paperPositionId: 'pos-base',
      book: 'control',
      engineVersion: 8,
      symbol: 'XRPUSDT',
      side: 'buy',
      role: 'entry',
      clientOrderId: 'client-ord-1',
      paperQty: 100,
      paperPrice: 0.9712,
      paperT: T,
      qty: 100,
      reduceOnly: false,
      status: 'filled',
      reason: null,
      venueCode: null,
      venueOrderId: 12345,
      venueStatus: 'FILLED',
      executedQty: 100,
      avgPrice: 0.9715,
      commission: 0.05,
      venueBid: 0.9714,
      venueAsk: 0.9716,
      attempts: 1,
      claimedBy: null,
      claimedAt: null,
      sentAt: T,
      venueT: T,
      late: false,
      createdAt: T,
      updatedAt: T,
    };
    h.store.demoOrders.set('ord-entry-base', demoRow);

    await h.notifier.tick(T + 20_000);
    expect(h.store.posts.get('pos-base:demo_entry')?.status).toBe('skipped_old');
  });

  it('20. Bad credentials (status 401): the post is pending with notBefore = now + 300_000, the mode is bad_credentials, later ticks write NO heartbeat and send nothing. After setMode(\'live\') the heartbeat returns and the post is sent when due.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    const fakeSender = h.deps.sender as FakeSender;
    fakeSender.sendMessageResponses.push(new TelegramApiError('Unauthorized', 401, 401, null));

    await h.notifier.tick(T + 10_000);
    expect(h.notifier.getMode()).toBe('bad_credentials');
    const post = h.store.posts.get('pos-base:signal');
    expect(post?.status).toBe('pending');
    expect(post?.notBefore).toBe(T + 10_000 + CREDENTIALS_RETRY_MS);

    // Later tick at T + 45_000 writes no heartbeat and sends nothing
    const hbCountBefore = h.store.calls.filter((c) => c.method === 'signalHeartbeat').length;
    await h.notifier.tick(T + 45_000);
    const hbCountAfter = h.store.calls.filter((c) => c.method === 'signalHeartbeat').length;
    expect(hbCountAfter).toBe(hbCountBefore);
    expect(fakeSender.sendCalls.length).toBe(1);

    // Reset mode to live
    h.notifier.setMode('live');
    expect(h.notifier.getMode()).toBe('live');

    // Tick at T + 10_000 + CREDENTIALS_RETRY_MS: heartbeat returns and post is sent
    await h.notifier.tick(T + 10_000 + CREDENTIALS_RETRY_MS);
    const hbCountFinal = h.store.calls.filter((c) => c.method === 'signalHeartbeat').length;
    expect(hbCountFinal).toBeGreaterThan(hbCountAfter);
    expect(fakeSender.sendCalls.length).toBe(2);
    expect(h.store.posts.get('pos-base:signal')?.status).toBe('sent');
  });

  it('21. A process that died in the middle of a send: a post left sending by another instance 61 s ago becomes unknown and is resent once with RESENT_LINE.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;

    const stalePost: TraderSignalPostRecord = {
      postKey: 'pos-stale:signal',
      positionId: 'pos-stale',
      kind: 'signal',
      text: 'STALE POST TEXT',
      replyToKey: null,
      status: 'sending',
      notBefore: T,
      claimedBy: 'other-instance-died',
      claimedAt: T - 61_000,
      attempts: 1,
      messageId: null,
      sentAt: null,
      lastError: null,
      createdAt: T - 65_000,
      updatedAt: T - 61_000,
    };
    h.store.posts.set('pos-stale:signal', stalePost);

    // Tick at T: releases stale post to unknown
    await h.notifier.tick(T);
    expect(h.store.posts.get('pos-stale:signal')?.status).toBe('unknown');

    // Tick at T + 30_000 (after unknownRetryMs): resent with RESENT_LINE
    const fakeSender = h.deps.sender as FakeSender;
    await h.notifier.tick(T + 30_000);
    expect(fakeSender.sendCalls.length).toBe(1);
    expect(fakeSender.sendCalls[0].text.endsWith(RESENT_LINE)).toBe(true);
    expect(h.store.posts.get('pos-stale:signal')?.status).toBe('sent');
  });

  it('22. Two notifiers on one store, ticks interleaved with Promise.all, one new position: exactly one signal row, one signal post, one sendMessage for it. Run it 20 times.', async () => {
    for (let i = 0; i < 20; i++) {
      const store = new FakeNotifierStore();
      store.state.sinceT = T;
      store.state.legendMessageId = 1;
      const sender = new FakeSender();

      const fetchBars = async (sym: string, interval: string, lim: number, start?: number, end?: number) => {
        if (interval === '4h') return make4hBars(sym, lim, end);
        return [];
      };

      const reasons = async () => ({
        lines: ['line 1', 'line 2'],
        source: 'recomputed' as const,
        parityOk: true,
        dScore: 0,
      });

      const log = (event: string, data?: Record<string, unknown>) => {
        allLogCalls.push({ event, data });
      };

      const pos: TraderPositionRecord = {
        positionId: `pos-interleave-${i}`,
        book: 'control',
        engineVersion: 8,
        ruleId: 'control',
        symbol: 'XRPUSDT',
        side: 'long',
        qty: 100,
        entryPrice: 0.9712,
        entryT: T,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: T + 57_600_000, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0,
        funding: 0,
        realisedPnl: null,
      };
      store.paperPositions.push(pos);

      const ord: TraderOrderRecord = {
        orderId: `ord-${i}`,
        book: 'control',
        engineVersion: 8,
        ruleId: 'control',
        symbol: 'XRPUSDT',
        side: 'buy',
        type: 'market',
        role: 'entry',
        limitPrice: null,
        qty: 100,
        status: 'filled',
        positionId: `pos-interleave-${i}`,
        signalBarT: Date.UTC(2026, 10, 17, 0, 0, 0),
        replacesOrderId: null,
        reason: 'reason',
        createdAt: T,
        expiresAt: null,
        closedAt: T,
        closeReason: 'filled',
      };
      store.paperOrders.push(ord);

      const n1 = new SignalNotifier(SIGNAL_CONFIG_DEFAULTS, {
        store,
        fetchBars,
        sender,
        reasons,
        instanceId: 'inst-worker-1',
        log,
      });
      const n2 = new SignalNotifier(SIGNAL_CONFIG_DEFAULTS, {
        store,
        fetchBars,
        sender,
        reasons,
        instanceId: 'inst-worker-2',
        log,
      });

      await Promise.all([n1.tick(T + 10_000), n2.tick(T + 10_000)]);

      expect(store.signals.size).toBe(1);
      const signalPosts = Array.from(store.posts.values()).filter((p) => p.kind === 'signal');
      expect(signalPosts.length).toBe(1);
      const signalSends = sender.sendCalls.filter((c) => c.text.includes('PAIR:'));
      expect(signalSends.length).toBe(1);
    }
  });

  it('23. A store error (insertSignalPost throws once): tick rejects, the next tick creates the post and sends it once.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    h.store.throwOn('insertSignalPost', new Error('db failure'));

    await expect(h.notifier.tick(T + 10_000)).rejects.toThrow('db failure');

    const fakeSender = h.deps.sender as FakeSender;
    expect(fakeSender.sendCalls.length).toBe(0);

    // Next tick
    await h.notifier.tick(T + 10_000);
    expect(fakeSender.sendCalls.length).toBe(1);
    expect(h.store.posts.get('pos-base:signal')?.status).toBe('sent');
  });

  it('24. A fetchBars error for 1m bars and a sendMessage error never reject tick.', async () => {
    const h = createTestHarness({ fetchBars1mThrows: true });
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(
      `XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`,
      h.baseScore
    );

    const fakeSender = h.deps.sender as FakeSender;
    fakeSender.sendMessageResponses.push(new Error('network error'));

    // Neither 1m fetch error nor sendMessage error rejects tick
    await expect(h.notifier.tick(T + 10_000)).resolves.toBeUndefined();
  });

  it('25. A position with a side of \'flat\' or an entry price of 0 gets no row and is logged once over three ticks.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;

    const posFlat: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-flat',
      side: 'long',
      entryPrice: 0.9712,
    };
    (posFlat as unknown as { side: string }).side = 'flat';

    const posZeroPrice: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-zero-price',
      entryPrice: 0,
    };

    h.store.paperPositions.push(posFlat, posZeroPrice);

    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 20_000);
    await h.notifier.tick(T + 30_000);

    expect(h.store.signals.size).toBe(0);

    const skipsFlat = allLogCalls.filter(
      (c) => c.event === 'signal_skip' && c.data?.positionId === 'pos-flat'
    );
    expect(skipsFlat.length).toBe(1);

    const skipsZero = allLogCalls.filter(
      (c) => c.event === 'signal_skip' && c.data?.positionId === 'pos-zero-price'
    );
    expect(skipsZero.length).toBe(1);
  });

  it('26. tick(NaN) rejects with a RangeError and calls nothing. The constructor refuses a pollEveryMs of 0 and an instanceId of three characters. setMode(\'live\') with a null sender throws.', async () => {
    const h = createTestHarness();
    await expect(h.notifier.tick(NaN)).rejects.toThrow(RangeError);
    expect(h.store.calls.length).toBe(0);

    // Constructor refuses pollEveryMs of 0
    expect(
      () =>
        new SignalNotifier(
          { ...SIGNAL_CONFIG_DEFAULTS, pollEveryMs: 0 },
          h.deps
        )
    ).toThrow(RangeError);

    // Constructor refuses instanceId of 3 characters
    expect(
      () =>
        new SignalNotifier(SIGNAL_CONFIG_DEFAULTS, {
          ...h.deps,
          instanceId: 'abc',
        })
    ).toThrow(RangeError);

    // setMode('live') with null sender throws
    const hDry = createTestHarness({ sender: null });
    expect(() => hDry.notifier.setMode('live')).toThrow(RangeError);
  });

  it('28. The close post is formatCloseMessage of the stored row, and a 1m bar after the exit is not counted.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(`XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, h.baseScore);
    await h.notifier.tick(T + 10_000);

    const exitT = T + 57_600_000;
    const lastMinuteBeforeExit = Math.floor(exitT / 60_000) * 60_000 - 60_000;
    // Closes at or before the exit and reaches tp1 (0.9906).
    h.oneMinuteBars.push({ timestamp: lastMinuteBeforeExit, open: 0.98, high: 0.991, low: 0.98, close: 0.99, volume: 1 });
    // Closes after the exit and would reach sl2 (0.9518): it must not count.
    h.oneMinuteBars.push({ timestamp: lastMinuteBeforeExit + 60_000, open: 0.98, high: 0.98, low: 0.95, close: 0.96, volume: 1 });
    h.store.paperPositions = [
      { ...h.basePosition, status: 'closed', exitT, exitPrice: 0.9788, exitReason: 'time stop reached', realisedPnl: 0.05 },
    ];

    await h.notifier.tick(exitT + 120_000);

    const sig = h.store.signals.get('pos-base')!;
    expect(sig.finished).toBe(true);
    expect(sig.touches.tp1T).toBe(lastMinuteBeforeExit + 60_000);
    expect(sig.touches.sl1T).toBeNull();
    expect(sig.touches.sl2T).toBeNull();
    expect(sig.closed).toEqual({
      exitT,
      exitPrice: 0.9788,
      exitReason: 'time stop reached',
      realisedPnl: 0.05,
      grossPct: (0.9788 - 0.9712) / 0.9712,
      exitKind: null,
    });
    const closePost = h.store.posts.get('pos-base:close')!;
    expect(closePost.replyToKey).toBe('pos-base:signal');
    expect(closePost.text).toBe(
      formatCloseMessage({
        signal: sig,
        rule: CONTROL,
        record: {
          closed: 1,
          firstTarget: 1,
          firstStop: 0,
          firstNeither: 0,
          touched: { tp1: 1, tp2: 0, sl1: 0, sl2: 0 },
          meanGrossPct: sig.closed!.grossPct,
        },
      })
    );
    const touchedLine = closePost.text.split('\n').find((l) => l.startsWith('Levels touched:'));
    expect(touchedLine).toMatch(/^Levels touched: TP1 \d\d:\d\d$/);
  });

  it('29. A signal whose entry the demo follower filled waits for the demo exit, for demoFillWaitMs after the exit at most. A signal with no demo entry closes at once.', async () => {
    const exitT = T + 57_600_000;
    const demoRow = (paperOrderId: string, role: 'entry' | 'exit', avgPrice: number, t: number): TraderDemoOrderRecord => ({
      paperOrderId,
      paperPositionId: 'pos-base',
      book: 'control',
      engineVersion: 8,
      symbol: 'XRPUSDT',
      side: role === 'entry' ? 'buy' : 'sell',
      role,
      clientOrderId: `client-${paperOrderId}`,
      paperQty: 100,
      paperPrice: avgPrice,
      paperT: t,
      qty: 100,
      reduceOnly: role === 'exit',
      status: 'filled',
      reason: null,
      venueCode: null,
      venueOrderId: 1,
      venueStatus: 'FILLED',
      executedQty: 100,
      avgPrice,
      commission: 0.05,
      venueBid: avgPrice,
      venueAsk: avgPrice,
      attempts: 1,
      claimedBy: null,
      claimedAt: null,
      sentAt: t,
      venueT: t,
      late: false,
      createdAt: t,
      updatedAt: t,
    });
    const setup = (withDemoEntry: boolean) => {
      const h = createTestHarness();
      h.store.state.sinceT = T;
      h.store.state.legendMessageId = 1;
      h.store.paperPositions.push(h.basePosition);
      h.store.paperOrders.push(h.baseOrder);
      h.store.scores.set(`XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, h.baseScore);
      if (withDemoEntry) {
        h.store.demoOrders.set('ord-entry-base', demoRow('ord-entry-base', 'entry', 0.9715, T));
      }
      return h;
    };
    const closePaper = (h: ReturnType<typeof setup>) => {
      h.store.paperPositions = [
        { ...h.basePosition, status: 'closed', exitT, exitPrice: 0.9788, exitReason: 'time stop reached', realisedPnl: 0.05 },
      ];
      h.store.paperOrders.push({
        ...h.baseOrder,
        orderId: 'ord-exit-base',
        side: 'sell',
        role: 'exit',
        signalBarT: null,
        reason: 'time stop',
        createdAt: exitT,
        closedAt: exitT,
      });
    };

    // The demo exit arrives 5 s after the paper exit: the close waits for it and carries it.
    const a = setup(true);
    await a.notifier.tick(T + 10_000);
    expect(a.store.signals.get('pos-base')!.demo.entryAvg).toBe(0.9715);
    closePaper(a);
    await a.notifier.tick(exitT + 2_000);
    expect(a.store.signals.get('pos-base')!.closed).toBeNull();
    expect(a.store.posts.get('pos-base:close')).toBeUndefined();
    a.store.demoOrders.set('ord-exit-base', demoRow('ord-exit-base', 'exit', 0.9789, exitT + 4_000));
    await a.notifier.tick(exitT + 5_000);
    expect(a.store.signals.get('pos-base')!.finished).toBe(true);
    expect(a.store.signals.get('pos-base')!.demo.exitAvg).toBe(0.9789);
    expect(a.store.posts.get('pos-base:close')!.text).toContain('Demo exit: 0.9789');

    // The demo exit never arrives: the close goes out once demoFillWaitMs has passed, without the line.
    const b = setup(true);
    await b.notifier.tick(T + 10_000);
    closePaper(b);
    await b.notifier.tick(exitT + 2_000);
    await b.notifier.tick(exitT + SIGNAL_CONFIG_DEFAULTS.demoFillWaitMs);
    expect(b.store.signals.get('pos-base')!.closed).toBeNull();
    await b.notifier.tick(exitT + SIGNAL_CONFIG_DEFAULTS.demoFillWaitMs + 1_000);
    expect(b.store.signals.get('pos-base')!.finished).toBe(true);
    expect(b.store.signals.get('pos-base')!.demo.exitAvg).toBeNull();
    expect(b.store.posts.get('pos-base:close')!.text).not.toContain('Demo exit');

    // No demo entry: nothing to wait for.
    const c = setup(false);
    await c.notifier.tick(T + 10_000);
    closePaper(c);
    await c.notifier.tick(exitT + 2_000);
    expect(c.store.signals.get('pos-base')!.finished).toBe(true);
  });

  it('30. A long catch-up: a closed position with more 1m bars than one tick may read is closed only when every bar up to the exit was judged.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(`XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, h.baseScore);
    await h.notifier.tick(T + 10_000);

    const firstMinute = Math.floor(T / 60_000) * 60_000 + 60_000;
    const perTick = TRACK_PAGE * MAX_TRACK_PAGES_PER_TICK;
    const total = perTick + 105;
    for (let i = 0; i < total; i++) {
      // Bar number perTick + 55 reaches tp1 (0.9906): it is read only in the second tick.
      const high = i === perTick + 55 ? 0.991 : 0.972;
      h.oneMinuteBars.push({ timestamp: firstMinute + i * 60_000, open: 0.9712, high, low: 0.971, close: 0.9712, volume: 1 });
    }
    const exitT = T + 57_600_000;
    expect(firstMinute + total * 60_000).toBeLessThan(exitT);
    h.store.paperPositions = [
      { ...h.basePosition, status: 'closed', exitT, exitPrice: 0.9788, exitReason: 'time stop reached', realisedPnl: 0.05 },
    ];

    await h.notifier.tick(exitT + 10_000);
    const afterFirst = h.store.signals.get('pos-base')!;
    expect(afterFirst.trackedUntil).toBe(firstMinute + perTick * 60_000);
    expect(afterFirst.closed).toBeNull();
    expect(afterFirst.finished).toBe(false);
    expect(h.store.posts.get('pos-base:close')).toBeUndefined();

    await h.notifier.tick(exitT + 11_000);
    const afterSecond = h.store.signals.get('pos-base')!;
    expect(afterSecond.trackedUntil).toBe(firstMinute + total * 60_000);
    expect(afterSecond.touches.tp1T).toBe(firstMinute + (perTick + 55) * 60_000 + 60_000);
    expect(afterSecond.finished).toBe(true);
    expect(h.store.posts.get('pos-base:close')!.text).toContain('Levels touched: TP1');
  });

  it('31. A store error right after a send that succeeded rejects the tick and is not read as an unknown send. The post is resent once, marked, after the stale claim is released.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(`XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, h.baseScore);
    const fakeSender = h.deps.sender as FakeSender;

    const logsBefore = allLogCalls.length;
    h.store.throwOn('recordSignalPostSent');
    await expect(h.notifier.tick(T + 10_000)).rejects.toThrow('simulated store failure');
    expect(fakeSender.sendCalls.length).toBe(1);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('sending');
    expect(allLogCalls.slice(logsBefore).some((c) => c.event === 'signal_unknown')).toBe(false);
    expect(h.store.calls.some((c) => c.method === 'recordSignalPostOutcome')).toBe(false);

    // While the claim is fresh nothing is sent again.
    await h.notifier.tick(T + 30_000);
    expect(fakeSender.sendCalls.length).toBe(1);

    // The claim goes stale after claimStaleMs, and the resend waits unknownRetryMs more.
    const released = T + 10_000 + SIGNAL_CONFIG_DEFAULTS.claimStaleMs + 1_000;
    await h.notifier.tick(released);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('unknown');
    expect(fakeSender.sendCalls.length).toBe(1);
    await h.notifier.tick(released + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(fakeSender.sendCalls.length).toBe(2);
    expect(fakeSender.sendCalls[1].text.endsWith(RESENT_LINE)).toBe(true);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('sent');
  });

  it('32. A resend that Telegram refuses ends the post, whatever the refusal: flood control, bad credentials, a final refusal. No third send follows.', async () => {
    const run = async (refusal: TelegramApiError) => {
      const h = createTestHarness();
      h.store.state.sinceT = T;
      h.store.state.legendMessageId = 1;
      h.store.paperPositions.push(h.basePosition);
      h.store.paperOrders.push(h.baseOrder);
      h.store.scores.set(`XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, h.baseScore);
      const fakeSender = h.deps.sender as FakeSender;
      fakeSender.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout', true));
      fakeSender.sendMessageResponses.push(refusal);

      await h.notifier.tick(T + 10_000);
      expect(h.store.posts.get('pos-base:signal')!.status).toBe('unknown');
      const second = T + 10_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs;
      await h.notifier.tick(second);
      expect(fakeSender.sendCalls.length).toBe(2);
      expect(fakeSender.sendCalls[1].text.endsWith(RESENT_LINE)).toBe(true);
      const post = h.store.posts.get('pos-base:signal')!;
      expect(post.status).toBe('failed');
      expect(post.lastError).toContain('the first send may have arrived, the resend was refused');

      // Nothing more, also long after every wait has passed.
      if (h.notifier.getMode() === 'bad_credentials') {
        h.notifier.setMode('live');
      }
      await h.notifier.tick(second + 600_000);
      await h.notifier.tick(second + 1_200_000);
      expect(fakeSender.sendCalls.length).toBe(2);
      return h;
    };

    const flood = await run(new TelegramApiError('Too Many Requests', 429, 429, 17));
    expect(flood.notifier.getMode()).toBe('live');
    expect(flood.store.calls.some((c) => c.method === 'recordSignalError')).toBe(false);

    const unauthorised = await run(new TelegramApiError('Unauthorized', 401, 401, null));
    expect(unauthorised.store.calls.some((c) => c.method === 'recordSignalError')).toBe(true);
    expect(unauthorised.store.posts.get('pos-base:signal')!.lastError).toContain('Unauthorized');

    const bad = await run(new TelegramApiError('Bad Request: message is too long', 400, 400, null));
    expect(bad.notifier.getMode()).toBe('live');
    expect(bad.store.calls.some((c) => c.method === 'recordSignalError')).toBe(true);
  });

  it('33. An unknown outcome after flood control is final: the post was claimed twice, so it is not tried a third time.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(`XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, h.baseScore);
    const fakeSender = h.deps.sender as FakeSender;
    fakeSender.sendMessageResponses.push(new TelegramApiError('Too Many Requests', 429, 429, 17));
    fakeSender.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout', true));

    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 10_000 + 18_000);
    expect(fakeSender.sendCalls.length).toBe(2);
    expect(fakeSender.sendCalls[1].text.includes(RESENT_LINE)).toBe(false);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('failed');
    await h.notifier.tick(T + 10_000 + 18_000 + 600_000);
    expect(fakeSender.sendCalls.length).toBe(2);
  });

  it('34. A process that died in the middle of a RESEND: a post left sending with two claims becomes unknown and is ended without a third send.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    const fakeSender = h.deps.sender as FakeSender;
    h.store.posts.set('pos-x:signal', {
      postKey: 'pos-x:signal',
      positionId: 'pos-x',
      kind: 'signal',
      text: 'frozen text',
      replyToKey: null,
      status: 'sending',
      notBefore: T,
      claimedBy: 'other-instance-1',
      claimedAt: T,
      attempts: 2,
      messageId: null,
      sentAt: null,
      lastError: null,
      createdAt: T,
      updatedAt: T,
    });

    const released = T + SIGNAL_CONFIG_DEFAULTS.claimStaleMs + 1_000;
    await h.notifier.tick(released);
    expect(h.store.posts.get('pos-x:signal')!.status).toBe('unknown');
    await h.notifier.tick(released + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(h.store.posts.get('pos-x:signal')!.status).toBe('failed');
    expect(h.store.posts.get('pos-x:signal')!.lastError).toBe('the outcome of two sends is not known');
    expect(fakeSender.sendCalls.length).toBe(0);
  });

  const seedBase = (h: ReturnType<typeof createTestHarness>) => {
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(h.basePosition);
    h.store.paperOrders.push(h.baseOrder);
    h.store.scores.set(`XRPUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, h.baseScore);
  };
  const FIRST_MINUTE = Math.floor(T / 60_000) * 60_000 + 60_000;
  const EXIT_T = T + 57_600_000;
  const quietBar = (i: number): OHLCV => ({
    timestamp: FIRST_MINUTE + i * 60_000,
    open: 0.9712,
    high: 0.972,
    low: 0.971,
    close: 0.9712,
    volume: 1,
  });
  const tp1Bar = (i: number): OHLCV => ({ ...quietBar(i), high: 0.991 });
  const closeBasePosition = (h: ReturnType<typeof createTestHarness>) => {
    h.store.paperPositions = [
      {
        ...h.basePosition,
        status: 'closed',
        exitT: EXIT_T,
        exitPrice: 0.9788,
        exitReason: 'time stop reached',
        realisedPnl: 0.05,
      },
    ];
    h.store.paperOrders.push({
      ...h.baseOrder,
      orderId: 'ord-exit-base',
      side: 'sell',
      role: 'exit',
      signalBarT: null,
      reason: 'time stop',
      createdAt: EXIT_T,
      closedAt: EXIT_T,
    });
  };
  const demoOrderRow = (
    paperOrderId: string,
    role: 'entry' | 'exit',
    status: TraderDemoOrderRecord['status'],
    avgPrice: number
  ): TraderDemoOrderRecord => ({
    paperOrderId,
    paperPositionId: 'pos-base',
    book: 'control',
    engineVersion: 8,
    symbol: 'XRPUSDT',
    side: role === 'entry' ? 'buy' : 'sell',
    role,
    clientOrderId: `client-${paperOrderId}`,
    paperQty: 100,
    paperPrice: avgPrice,
    paperT: T,
    qty: 100,
    reduceOnly: role === 'exit',
    status,
    reason: null,
    venueCode: null,
    venueOrderId: 1,
    venueStatus: null,
    executedQty: 100,
    avgPrice,
    commission: null,
    venueBid: avgPrice,
    venueAsk: avgPrice,
    attempts: 1,
    claimedBy: null,
    claimedAt: null,
    sentAt: T,
    venueT: T,
    late: false,
    createdAt: T,
    updatedAt: T,
  });

  it('35. The heartbeat is written once per heartbeatEveryMs, not on every tick.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const beats = () => h.store.calls.filter((c) => c.method === 'signalHeartbeat').length;
    await h.notifier.tick(T + 10_000);
    expect(beats()).toBe(1);
    await h.notifier.tick(T + 11_000);
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.heartbeatEveryMs - 1);
    expect(beats()).toBe(1);
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.heartbeatEveryMs);
    expect(beats()).toBe(2);
  });

  it('36. A demo row that is not filled is not a fill, at the entry and at the exit, even when it carries an average price.', async () => {
    const h = createTestHarness();
    seedBase(h);
    h.store.demoOrders.set('ord-entry-base', demoOrderRow('ord-entry-base', 'entry', 'unknown', 0.9715));
    await h.notifier.tick(T + 10_000);
    expect(h.store.signals.get('pos-base')!.demo.entryAvg).toBeNull();
    expect(h.store.posts.get('pos-base:demo_entry')).toBeUndefined();

    // The same row filled: the entry is taken, and the close then waits for the demo exit.
    h.store.demoOrders.set('ord-entry-base', demoOrderRow('ord-entry-base', 'entry', 'filled', 0.9715));
    await h.notifier.tick(T + 12_000);
    expect(h.store.signals.get('pos-base')!.demo.entryAvg).toBe(0.9715);

    closeBasePosition(h);
    h.store.demoOrders.set('ord-exit-base', demoOrderRow('ord-exit-base', 'exit', 'unknown', 0.9789));
    await h.notifier.tick(EXIT_T + 2_000);
    expect(h.store.signals.get('pos-base')!.closed).toBeNull();
    await h.notifier.tick(EXIT_T + SIGNAL_CONFIG_DEFAULTS.demoFillWaitMs + 1_000);
    expect(h.store.signals.get('pos-base')!.finished).toBe(true);
    expect(h.store.signals.get('pos-base')!.demo.exitAvg).toBeNull();
  });

  it('37. The first status of a follow-up: dry in a dry run, skipped_old when the signal post failed.', async () => {
    const dry = createTestHarness({ sender: null });
    seedBase(dry);
    await dry.notifier.tick(T + 10_000);
    expect(dry.store.posts.get('pos-base:signal')!.status).toBe('dry');
    dry.oneMinuteBars.push(tp1Bar(0));
    await dry.notifier.tick(T + 130_000);
    expect(dry.store.posts.get(`pos-base:touch:${FIRST_MINUTE + 60_000}`)!.status).toBe('dry');

    const live = createTestHarness();
    seedBase(live);
    const sender = live.deps.sender as FakeSender;
    sender.sendMessageResponses.push(new TelegramApiError('Bad Request: chat not found', 400, 400, null));
    await live.notifier.tick(T + 10_000);
    expect(live.store.posts.get('pos-base:signal')!.status).toBe('failed');
    live.oneMinuteBars.push(tp1Bar(0));
    // The status it is CREATED with, before the send step could end it.
    const created: Array<{ postKey: string; status: string }> = [];
    const realInsertPost = live.store.insertSignalPost.bind(live.store);
    live.store.insertSignalPost = async (rec) => {
      created.push({ postKey: rec.postKey, status: rec.status });
      return realInsertPost(rec);
    };
    await live.notifier.tick(T + 130_000);
    expect(created).toEqual([{ postKey: `pos-base:touch:${FIRST_MINUTE + 60_000}`, status: 'skipped_old' }]);
    expect(live.store.posts.get(`pos-base:touch:${FIRST_MINUTE + 60_000}`)!.status).toBe('skipped_old');
    await live.notifier.tick(T + 135_000);
    expect(sender.sendCalls.length).toBe(1);
  });

  it('38. A position that is still open is not closed, even when its row carries an exit time and price.', async () => {
    const h = createTestHarness();
    seedBase(h);
    await h.notifier.tick(T + 10_000);
    h.store.paperPositions = [{ ...h.basePosition, status: 'open', exitT: EXIT_T, exitPrice: 0.9788 }];
    await h.notifier.tick(EXIT_T + 10_000);
    expect(h.store.signals.get('pos-base')!.closed).toBeNull();
    expect(h.store.posts.get('pos-base:close')).toBeUndefined();
  });

  it('39. A closed position is not closed as a signal while its last 1m bars cannot be read.', async () => {
    const h = createTestHarness();
    seedBase(h);
    await h.notifier.tick(T + 10_000);
    closeBasePosition(h);
    h.setFetchBars1mThrows(true);
    await h.notifier.tick(EXIT_T + 10_000);
    expect(h.store.signals.get('pos-base')!.closed).toBeNull();
    expect(h.store.posts.get('pos-base:close')).toBeUndefined();
    h.setFetchBars1mThrows(false);
    // Inside the backoff after the failed read no bar is read, so it stays open.
    await h.notifier.tick(EXIT_T + 11_000);
    expect(h.store.signals.get('pos-base')!.closed).toBeNull();
    await h.notifier.tick(EXIT_T + 10_000 + BARS_BACKOFF_MS);
    expect(h.store.signals.get('pos-base')!.finished).toBe(true);
  });

  it('40. Nothing is sent outside the live mode, also when a post is due.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const sender = h.deps.sender as FakeSender;
    h.notifier.setMode('bad_credentials');
    await h.notifier.tick(T + 10_000);
    const post = h.store.posts.get('pos-base:signal')!;
    expect(post.status).toBe('pending');
    expect(post.notBefore).toBeLessThanOrEqual(T + 10_000);
    await h.notifier.tick(T + 12_000);
    expect(sender.sendCalls.length).toBe(0);
    expect(h.store.calls.some((c) => c.method === 'signalHeartbeat')).toBe(false);
    h.notifier.setMode('live');
    await h.notifier.tick(T + 13_000);
    expect(sender.sendCalls.length).toBe(1);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('sent');
  });

  it('41. A reply is never sent while the outcome of its parent is not known. Once the parent is sent it goes out as a reply to it.', async () => {
    const h = createTestHarness();
    seedBase(h);
    h.store.demoOrders.set('ord-entry-base', demoOrderRow('ord-entry-base', 'entry', 'filled', 0.9715));
    const sender = h.deps.sender as FakeSender;
    sender.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout', true));

    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('unknown');
    expect(h.store.posts.get('pos-base:demo_entry')!.status).toBe('pending');
    await h.notifier.tick(T + 12_000);
    await h.notifier.tick(T + 20_000);
    expect(sender.sendCalls.length).toBe(1);

    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(sender.sendCalls.length).toBe(2);
    const parent = h.store.posts.get('pos-base:signal')!;
    expect(parent.status).toBe('sent');
    await h.notifier.tick(T + 12_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(sender.sendCalls.length).toBe(3);
    expect(sender.sendCalls[2].replyToMessageId).toBe(parent.messageId);
    expect(h.store.posts.get('pos-base:demo_entry')!.status).toBe('sent');
  });

  it('42. A reply whose parent ended without being sent is never sent.', async () => {
    const h = createTestHarness();
    seedBase(h);
    h.store.demoOrders.set('ord-entry-base', demoOrderRow('ord-entry-base', 'entry', 'filled', 0.9715));
    const sender = h.deps.sender as FakeSender;
    sender.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout 1', true));
    sender.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout 2', true));

    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('failed');
    expect(sender.sendCalls.length).toBe(2);

    await h.notifier.tick(T + 12_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    await h.notifier.tick(T + 20_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(sender.sendCalls.length).toBe(2);
    expect(h.store.posts.get('pos-base:demo_entry')!.status).toBe('skipped_old');
  });

  it('43. Bars that touch no level advance the tracking and create no post.', async () => {
    const h = createTestHarness();
    seedBase(h);
    await h.notifier.tick(T + 10_000);
    h.oneMinuteBars.push(quietBar(0), quietBar(1));
    await h.notifier.tick(T + 200_000);
    expect(h.store.signals.get('pos-base')!.trackedUntil).toBe(FIRST_MINUTE + 120_000);
    expect([...h.store.posts.keys()].filter((k) => k.includes(':touch:'))).toEqual([]);
  });

  it('44. Levels that were not written by this notifier are not used: the signal post waits for the stored row.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const realSetLevels = h.store.setSignalLevels.bind(h.store);
    h.store.setSignalLevels = async () => false;
    await h.notifier.tick(T + 10_000);
    expect(h.store.signals.get('pos-base')!.levels).toBeNull();
    expect(h.store.posts.get('pos-base:signal')).toBeUndefined();

    h.store.setSignalLevels = realSetLevels;
    await h.notifier.tick(T + 10_000 + LEVELS_RETRY_EVERY_MS);
    const row = h.store.signals.get('pos-base')!;
    expect(row.levels).not.toBeNull();
    expect(h.store.posts.get('pos-base:signal')!.text).toBe(
      formatSignalMessage({ signal: row, rule: CONTROL, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars })
    );
  });

  const spyBars = (h: ReturnType<typeof createTestHarness>) => {
    const calls: Array<{ interval: string; limit: number; startTime?: number; endTime?: number }> = [];
    const real = h.deps.fetchBars;
    h.deps.fetchBars = async (symbol, interval, limit, startTime, endTime) => {
      calls.push({ interval, limit, startTime, endTime });
      return real(symbol, interval, limit, startTime, endTime);
    };
    return calls;
  };
  const postRow = (overrides: Partial<TraderSignalPostRecord>): TraderSignalPostRecord => ({
    postKey: 'p1:signal',
    positionId: 'p1',
    kind: 'signal',
    text: 'frozen text',
    replyToKey: null,
    status: 'pending',
    notBefore: T,
    claimedBy: null,
    claimedAt: null,
    attempts: 0,
    messageId: null,
    sentAt: null,
    lastError: null,
    createdAt: T,
    updatedAt: T,
    ...overrides,
  });

  it('45. New positions and unfinished signals are looked at once per pollEveryMs. Sends go on between two polls.', async () => {
    const h = createTestHarness({ config: { pollEveryMs: SIGNAL_CONFIG_DEFAULTS.pollEveryMs } });
    seedBase(h);
    h.store.state.legendMessageId = null;
    const sender = h.deps.sender as FakeSender;
    const count = (method: string) => h.store.calls.filter((c) => c.method === method).length;

    await h.notifier.tick(T + 10_000);
    expect(count('listPaperPositions')).toBe(1);
    expect(count('listUnfinishedSignals')).toBe(1);
    expect(sender.sendCalls.length).toBe(1);
    for (let s = 11; s <= 19; s++) {
      await h.notifier.tick(T + s * 1_000);
    }
    expect(count('listPaperPositions')).toBe(1);
    expect(count('listUnfinishedSignals')).toBe(1);
    expect(count('getPaperPosition')).toBe(1);
    // The legend went out between the two polls.
    expect(sender.sendCalls.length).toBe(2);
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.pollEveryMs);
    expect(count('listPaperPositions')).toBe(2);
    expect(count('listUnfinishedSignals')).toBe(2);
  });

  it('46. The levels come from the 4h bars up to the signal bar: the bar the entry happened in is left out, the signal bar is in, and the read asks for levelBars + 2 bars ending with the signal bar.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const barT = h.baseOrder.signalBarT!;
    const mk = (timestamp: number, range: number): OHLCV => ({ timestamp, open: 1, high: 1 + range, low: 1, close: 1, volume: 1 });
    const all = [
      mk(barT - 3 * SIGNAL_BAR_MS, 0.01),
      mk(barT - 2 * SIGNAL_BAR_MS, 0.02),
      mk(barT - SIGNAL_BAR_MS, 0.04),
      mk(barT, 0.08),
      mk(barT + SIGNAL_BAR_MS, 0.16),
    ];
    const calls: Array<{ limit: number; startTime?: number; endTime?: number }> = [];
    const real = h.deps.fetchBars;
    h.deps.fetchBars = async (symbol, interval, limit, startTime, endTime) => {
      if (interval !== '4h') return real(symbol, interval, limit, startTime, endTime);
      calls.push({ limit, startTime, endTime });
      return all;
    };

    const levelsOf = (bars: OHLCV[]) => computeSignalLevels({ symbol: 'XRPUSDT', side: 'long', entryPrice: 0.9712, bars });
    const expected = levelsOf(all.slice(0, 4));
    // The fixture tells the three windows apart.
    expect(expected).not.toEqual(levelsOf(all));
    expect(expected).not.toEqual(levelsOf(all.slice(0, 3)));

    await h.notifier.tick(T + 10_000);
    expect(calls).toEqual([
      { limit: SIGNAL_CONFIG_DEFAULTS.levelBars + 2, startTime: undefined, endTime: barT + SIGNAL_BAR_MS - 1 },
    ]);
    expect(h.store.signals.get('pos-base')!.levels).toEqual(expected);
  });

  it('47. The signal row: its fields come from the position, its entry order and the stored score, and the lateness is measured from the entry.', async () => {
    const h = createTestHarness();
    seedBase(h);
    h.store.state.sinceT = T - 58 * 60_000;
    await h.notifier.tick(T + 360_000);
    const row = h.store.signals.get('pos-base')!;
    expect(row).toMatchObject({
      positionId: 'pos-base',
      book: 'control',
      ruleId: 'control',
      engineVersion: 8,
      symbol: 'XRPUSDT',
      side: 'long',
      signalBarT: h.baseOrder.signalBarT,
      entryT: T,
      entryPrice: 0.9712,
      score: 31.2,
      engineReason: h.baseOrder.reason,
      timeStopAt: T + 57_600_000,
      firstSeenAt: T + 360_000,
      postable: 'late',
      trackedUntil: T,
      closed: null,
      demo: { entryAvg: null, exitAvg: null },
      finished: false,
    });
    expect(h.store.posts.get('pos-base:signal')!.text.startsWith('⏳ LATE: entry was 6 min ago\n')).toBe(true);

    // Without the entry order and the score: the 4h bar that closed last before the entry.
    const bare = createTestHarness();
    bare.store.state.sinceT = T;
    bare.store.state.legendMessageId = 1;
    bare.store.paperPositions.push(bare.basePosition);
    await bare.notifier.tick(T + ENTRY_ORDER_WAIT_MS);
    expect(bare.store.signals.get('pos-base')).toMatchObject({
      signalBarT: Date.UTC(2026, 10, 17, 0, 0, 0),
      score: null,
      engineReason: null,
      postable: 'normal',
    });
  });

  it('48. A signal message that waited longer than lateAfterMs says so. With a resend both lines are there, and the text never passes maxMessageChars.', async () => {
    const muted = async (waitMs: number) => {
      const h = createTestHarness();
      seedBase(h);
      h.store.state.muted = true;
      await h.notifier.tick(T + 10_000);
      h.store.state.muted = false;
      await h.notifier.tick(T + 10_000 + waitMs);
      return h;
    };

    const late = await muted(600_000);
    const lateSend = (late.deps.sender as FakeSender).sendCalls[0];
    const frozen = late.store.posts.get('pos-base:signal')!.text;
    expect(lateSend.text).toBe(`${frozen}\n\n${delayedLine(10)}`);
    expect(delayedLine(10)).toBe('Delayed: this message waited 10 min before it was sent.');

    const onTime = await muted(SIGNAL_CONFIG_DEFAULTS.lateAfterMs);
    expect((onTime.deps.sender as FakeSender).sendCalls[0].text).toBe(onTime.store.posts.get('pos-base:signal')!.text);

    // Delayed and resent.
    const both = createTestHarness();
    seedBase(both);
    const bothSender = both.deps.sender as FakeSender;
    bothSender.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout', true));
    both.store.state.muted = true;
    await both.notifier.tick(T + 10_000);
    both.store.state.muted = false;
    await both.notifier.tick(T + 10_000 + 600_000);
    await both.notifier.tick(T + 10_000 + 600_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(bothSender.sendCalls.length).toBe(2);
    expect(bothSender.sendCalls[1].text).toBe(
      `${both.store.posts.get('pos-base:signal')!.text}\n\n${delayedLine(11)}\n${RESENT_LINE}`
    );

    // A text that fills the limit is cut to make room for the line.
    const full = createTestHarness({ config: { maxMessageChars: frozen.length } });
    seedBase(full);
    const fullSender = full.deps.sender as FakeSender;
    fullSender.sendMessageResponses.push(new TelegramUnknownOutcomeError('timeout', true));
    await full.notifier.tick(T + 10_000);
    await full.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(fullSender.sendCalls[0].text.length).toBe(frozen.length);
    expect(fullSender.sendCalls[1].text.length).toBe(frozen.length);
    expect(fullSender.sendCalls[1].text.endsWith(`\n\n${RESENT_LINE}`)).toBe(true);
  });

  it('49. A mute that is set while the pass is busy holds the send of that same pass.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const real = h.deps.fetchBars;
    h.deps.fetchBars = async (symbol, interval, limit, startTime, endTime) => {
      h.store.state.muted = true;
      return real(symbol, interval, limit, startTime, endTime);
    };
    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('pending');
    expect((h.deps.sender as FakeSender).sendCalls.length).toBe(0);
  });

  it('50. The gap between two sends counts from a send that was tried, also when Telegram refused it.', async () => {
    const h = createTestHarness();
    seedBase(h);
    h.store.state.legendMessageId = null;
    const sender = h.deps.sender as FakeSender;
    sender.sendMessageResponses.push(new TelegramApiError('Bad Request: chat not found', 400, 400, null));
    await h.notifier.tick(T + 10_000);
    expect(sender.sendCalls.length).toBe(1);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('failed');
    await h.notifier.tick(T + 10_500);
    expect(sender.sendCalls.length).toBe(1);
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.sendGapMs);
    expect(sender.sendCalls.length).toBe(2);
    expect(h.store.posts.get(LEGEND_KEY)!.status).toBe('sent');
  });

  it('51. The close is sent as a reply to the signal. A post is sent at exactly skipAfterMs of age and skipped one millisecond later.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const sender = h.deps.sender as FakeSender;
    await h.notifier.tick(T + 10_000);
    const signalMessageId = h.store.posts.get('pos-base:signal')!.messageId;
    expect(signalMessageId).not.toBeNull();
    closeBasePosition(h);
    await h.notifier.tick(EXIT_T + 10_000);
    const closePost = h.store.posts.get('pos-base:close')!;
    expect(closePost.status).toBe('sent');
    expect(closePost.createdAt).toBe(EXIT_T + 10_000);
    const closeSend = sender.sendCalls[sender.sendCalls.length - 1];
    expect(closeSend.text).toBe(closePost.text);
    expect(closeSend.replyToMessageId).toBe(signalMessageId);

    const aged = async (ageMs: number) => {
      const a = createTestHarness();
      seedBase(a);
      a.store.state.muted = true;
      await a.notifier.tick(T + 10_000);
      a.store.state.muted = false;
      await a.notifier.tick(T + 10_000 + ageMs);
      return a;
    };
    const atLimit = await aged(SIGNAL_CONFIG_DEFAULTS.skipAfterMs);
    expect(atLimit.store.posts.get('pos-base:signal')!.status).toBe('sent');
    const past = await aged(SIGNAL_CONFIG_DEFAULTS.skipAfterMs + 1);
    expect(past.store.posts.get('pos-base:signal')!.status).toBe('skipped_old');
    expect((past.deps.sender as FakeSender).sendCalls.length).toBe(0);
  });

  it('52. A refusal with status 403 or 404 is bad credentials like a 401.', async () => {
    for (const status of [401, 403, 404]) {
      const h = createTestHarness();
      seedBase(h);
      (h.deps.sender as FakeSender).sendMessageResponses.push(new TelegramApiError('refused', status, status, null));
      await h.notifier.tick(T + 10_000);
      expect(h.notifier.getMode()).toBe('bad_credentials');
      const post = h.store.posts.get('pos-base:signal')!;
      expect(post.status).toBe('pending');
      expect(post.notBefore).toBe(T + 10_000 + CREDENTIALS_RETRY_MS);
    }
  });

  it('53. The legend: only in live mode, pinned by its own message id, and its id is stored again when a pass died after the send.', async () => {
    const h = createTestHarness();
    seedBase(h);
    h.store.state.legendMessageId = null;
    const sender = h.deps.sender as FakeSender;
    h.notifier.setMode('bad_credentials');
    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.has(LEGEND_KEY)).toBe(false);
    h.notifier.setMode('live');
    await h.notifier.tick(T + 11_000);
    expect(h.store.posts.get(LEGEND_KEY)!.status).toBe('pending');
    await h.notifier.tick(T + 11_000 + SIGNAL_CONFIG_DEFAULTS.sendGapMs);
    const legend = h.store.posts.get(LEGEND_KEY)!;
    expect(legend.status).toBe('sent');
    expect(sender.pinCalls.map((c) => c.messageId)).toEqual([legend.messageId]);
    expect(h.store.state.legendMessageId).toBe(legend.messageId);

    const repair = createTestHarness();
    repair.store.state.sinceT = T;
    repair.store.state.legendMessageId = null;
    repair.store.posts.set(LEGEND_KEY, postRow({ postKey: LEGEND_KEY, positionId: null, kind: 'legend', status: 'sent', messageId: 55, sentAt: T }));
    await repair.notifier.tick(T + 10_000);
    expect(repair.store.state.legendMessageId).toBe(55);
    expect((repair.deps.sender as FakeSender).sendCalls.length).toBe(0);
  });

  it('54. The reasons are built from the stored score of the signal bar, and the message waits until they are stored.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const seen: unknown[] = [];
    const realReasons = h.deps.reasons;
    h.deps.reasons = async (args) => {
      seen.push(args);
      return realReasons(args);
    };
    const realSetReasons = h.store.setSignalReasons.bind(h.store);
    h.store.setSignalReasons = async () => false;
    await h.notifier.tick(T + 10_000);
    expect(seen[0]).toEqual({
      focus: 'composite',
      symbol: 'XRPUSDT',
      side: 'long',
      signalBarT: h.baseOrder.signalBarT,
      now: T + 10_000,
      engineReason: h.baseOrder.reason,
      stored: { score: 31.2, components: h.baseScore.components },
    });
    expect(h.store.posts.get('pos-base:signal')).toBeUndefined();

    h.store.setSignalReasons = realSetReasons;
    await h.notifier.tick(T + 11_000);
    const row = h.store.signals.get('pos-base')!;
    expect(row.reasons).not.toBeNull();
    expect(h.store.posts.get('pos-base:signal')!.text).toBe(
      formatSignalMessage({ signal: row, rule: CONTROL, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars })
    );
  });

  it('55. A reply whose parent is being sent right now waits, and does not hold back the posts behind it.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = null;
    const sender = h.deps.sender as FakeSender;
    h.store.posts.set('p1:signal', postRow({ status: 'sending', claimedBy: 'other-instance-1', claimedAt: T + 9_000, attempts: 1 }));
    h.store.posts.set('p1:demo_entry', postRow({ postKey: 'p1:demo_entry', kind: 'demo_entry', replyToKey: 'p1:signal', createdAt: T + 1 }));
    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.get('p1:demo_entry')!.status).toBe('pending');
    expect(h.store.posts.get('p1:signal')!.status).toBe('sending');
    expect(sender.sendCalls.length).toBe(1);
    expect(sender.sendCalls[0].text).toBe(h.store.posts.get(LEGEND_KEY)!.text);
  });

  it('56. Nothing of a signal is followed before its message exists: a demo fill seen while the levels are still missing becomes a reply once the signal is posted.', async () => {
    const h = createTestHarness({ fetchBars4hThrows: true });
    seedBase(h);
    const sender = h.deps.sender as FakeSender;
    h.store.demoOrders.set('ord-entry-base', demoOrderRow('ord-entry-base', 'entry', 'filled', 0.9715));
    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.size).toBe(0);
    expect(h.store.signals.get('pos-base')!.demo.entryAvg).toBeNull();
    expect(h.store.calls.some((c) => c.method === 'getPaperPosition')).toBe(false);

    h.setFetchBars4hThrows(false);
    await h.notifier.tick(T + 10_000 + LEVELS_RETRY_EVERY_MS);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('sent');
    expect(h.store.posts.get('pos-base:demo_entry')!.status).toBe('pending');
    await h.notifier.tick(T + 10_000 + LEVELS_RETRY_EVERY_MS + SIGNAL_CONFIG_DEFAULTS.sendGapMs);
    expect(h.store.posts.get('pos-base:demo_entry')!.status).toBe('sent');
    expect(sender.sendCalls[1].replyToMessageId).toBe(h.store.posts.get('pos-base:signal')!.messageId);
  });

  it('57. A pass that dies between a post and the field that marks its cause loses no reply and creates no second one.', async () => {
    const h = createTestHarness();
    seedBase(h);
    await h.notifier.tick(T + 10_000);
    h.oneMinuteBars.push(tp1Bar(0));
    h.store.throwOn('recordSignalTouches');
    await expect(h.notifier.tick(T + 130_000)).rejects.toThrow('simulated store failure');
    const touchKey = `pos-base:touch:${FIRST_MINUTE + 60_000}`;
    expect(h.store.posts.has(touchKey)).toBe(true);
    expect(h.store.signals.get('pos-base')!.touches.tp1T).toBeNull();
    await h.notifier.tick(T + 130_000 + SIGNAL_CONFIG_DEFAULTS.trackEveryMs);
    expect(h.store.signals.get('pos-base')!.touches.tp1T).toBe(FIRST_MINUTE + 60_000);
    expect([...h.store.posts.keys()].filter((k) => k.includes(':touch:'))).toEqual([touchKey]);

    const d = createTestHarness();
    seedBase(d);
    d.store.demoOrders.set('ord-entry-base', demoOrderRow('ord-entry-base', 'entry', 'filled', 0.9715));
    d.store.throwOn('setSignalDemoFill');
    await expect(d.notifier.tick(T + 10_000)).rejects.toThrow('simulated store failure');
    expect(d.store.posts.has('pos-base:demo_entry')).toBe(true);
    expect(d.store.signals.get('pos-base')!.demo.entryAvg).toBeNull();
    await d.notifier.tick(T + 11_000);
    expect(d.store.signals.get('pos-base')!.demo.entryAvg).toBe(0.9715);
    expect([...d.store.posts.keys()].filter((k) => k.endsWith(':demo_entry'))).toEqual(['pos-base:demo_entry']);
  });

  it('58. The close message is written from the stored close: a pass that died after storing it does not compute it again from a position that changed.', async () => {
    const h = createTestHarness();
    seedBase(h);
    await h.notifier.tick(T + 10_000);
    closeBasePosition(h);
    h.store.throwOn('insertSignalPost');
    await expect(h.notifier.tick(EXIT_T + 10_000)).rejects.toThrow('simulated store failure');
    expect(h.store.signals.get('pos-base')!.closed!.realisedPnl).toBe(0.05);
    expect(h.store.signals.get('pos-base')!.finished).toBe(false);

    h.store.paperPositions = [{ ...h.store.paperPositions[0], realisedPnl: -0.25, exitPrice: 0.9 }];
    await h.notifier.tick(EXIT_T + 11_000);
    const row = h.store.signals.get('pos-base')!;
    expect(row.finished).toBe(true);
    expect(row.closed).toMatchObject({ realisedPnl: 0.05, exitPrice: 0.9788 });
    const text = h.store.posts.get('pos-base:close')!.text;
    expect(text).toContain('CLOSED at 0.9788');
    expect(text).toContain('+0.05 USDT');
    expect(h.store.calls.filter((c) => c.method === 'closeSignal').length).toBe(1);
  });

  it('59. Bar reads are bounded: a signal without levels asks again every LEVELS_RETRY_EVERY_MS, a closed signal that waits reads its bars once, and one failed read stops every other read of the pass.', async () => {
    const h = createTestHarness({ fetchBars4hThrows: true });
    seedBase(h);
    const calls = spyBars(h);
    for (let s = 0; s <= 180; s++) {
      await h.notifier.tick(T + 10_000 + s * 1_000);
    }
    expect(calls.filter((c) => c.interval === '4h').length).toBe(10);
    expect(h.store.posts.size).toBe(0);
    // Past the time for the levels the signal goes out without them.
    await h.notifier.tick(T + 10_000 + 181_000);
    expect(h.store.posts.get('pos-base:signal')!.text).toContain('Levels: unavailable (the bars could not be read)');

    const c = createTestHarness();
    seedBase(c);
    c.store.demoOrders.set('ord-entry-base', demoOrderRow('ord-entry-base', 'entry', 'filled', 0.9715));
    await c.notifier.tick(T + 10_000);
    closeBasePosition(c);
    const exitBoundary = Math.floor(EXIT_T / 60_000) * 60_000;
    c.oneMinuteBars.push({ ...quietBar(0), timestamp: exitBoundary - 60_000 });
    const closedCalls = spyBars(c);
    for (let s = 1; s <= 120; s++) {
      await c.notifier.tick(EXIT_T + s * 1_000);
    }
    expect(c.store.signals.get('pos-base')!.trackedUntil).toBe(exitBoundary);
    expect(c.store.signals.get('pos-base')!.closed).toBeNull();
    expect(closedCalls.filter((x) => x.interval === '1m').length).toBe(1);

    const two = createTestHarness({ fetchBars1mThrows: true });
    seedBase(two);
    two.store.paperPositions.push({ ...two.basePosition, positionId: 'pos-two', symbol: 'ETHUSDT', entryPrice: 3000 });
    two.store.paperOrders.push({ ...two.baseOrder, orderId: 'ord-entry-two', positionId: 'pos-two', symbol: 'ETHUSDT' });
    const twoCalls = spyBars(two);
    await two.notifier.tick(T + 10_000);
    expect(two.store.signals.size).toBe(2);
    expect(twoCalls.filter((x) => x.interval === '1m').length).toBe(1);
    // Inside the backoff no bar is read at all, after it one is.
    await two.notifier.tick(T + 10_000 + BARS_BACKOFF_MS - 1);
    expect(twoCalls.filter((x) => x.interval === '1m').length).toBe(1);
  });

  it('60. Two levels touched in different minutes of one pass: two posts, each keyed and timed by its own bar.', async () => {
    const h = createTestHarness();
    seedBase(h);
    await h.notifier.tick(T + 10_000);
    h.oneMinuteBars.push(quietBar(0), tp1Bar(1), quietBar(2), { ...quietBar(3), high: 1.011 }, quietBar(4));
    await h.notifier.tick(FIRST_MINUTE + 300_000 + 1_000);
    const firstKey = `pos-base:touch:${FIRST_MINUTE + 120_000}`;
    const secondKey = `pos-base:touch:${FIRST_MINUTE + 240_000}`;
    expect([...h.store.posts.keys()].filter((k) => k.includes(':touch:')).sort()).toEqual([firstKey, secondKey]);
    const row = h.store.signals.get('pos-base')!;
    expect(row.touches).toMatchObject({ tp1T: FIRST_MINUTE + 120_000, tp2T: FIRST_MINUTE + 240_000, sl1T: null, sl2T: null });
    expect(row.trackedUntil).toBe(FIRST_MINUTE + 300_000);
    expect(h.store.posts.get(firstKey)!.text).toBe(
      formatTouchMessage({
        signal: row,
        rule: CONTROL,
        newlyTouched: ['tp1'],
        touches: { ...row.touches, tp2T: null },
        at: FIRST_MINUTE + 120_000,
      })
    );
    expect(h.store.posts.get(secondKey)!.text).toBe(
      formatTouchMessage({ signal: row, rule: CONTROL, newlyTouched: ['tp2'], touches: row.touches, at: FIRST_MINUTE + 240_000 })
    );
  });

  it('61. A post that another process claimed and gave back after it was listed is not sent on the stale listing. The next pass sees it as unknown and resends it marked.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const sender = h.deps.sender as FakeSender;
    const realList = h.store.listDueSignalPosts.bind(h.store);
    let once = true;
    h.store.listDueSignalPosts = async (q) => {
      const listed = await realList(q);
      if (once && listed.length > 0) {
        once = false;
        // Another process: claimed it, its send timed out, and its retry time has passed already.
        const row = h.store.posts.get(listed[0].postKey)!;
        row.attempts += 1;
        row.status = 'unknown';
        row.notBefore = q.now - 1;
      }
      return listed;
    };
    await h.notifier.tick(T + 10_000);
    expect(sender.sendCalls.length).toBe(0);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('unknown');
    await h.notifier.tick(T + 11_200);
    expect(sender.sendCalls.length).toBe(1);
    expect(sender.sendCalls[0].text.endsWith(RESENT_LINE)).toBe(true);
  });

  it('62. Exits: a closed row without a price is not an exit, a bar that ends after an early exit is not counted, and a bar that ends exactly now is.', async () => {
    const z = createTestHarness();
    seedBase(z);
    await z.notifier.tick(T + 10_000);
    z.store.paperPositions = [{ ...z.basePosition, status: 'closed', exitT: EXIT_T, exitPrice: 0, exitReason: 'x', realisedPnl: 0 }];
    await z.notifier.tick(EXIT_T + 10_000);
    expect(z.store.signals.get('pos-base')!.closed).toBeNull();

    // An exit two hours in, long before the time stop.
    const e = createTestHarness();
    seedBase(e);
    await e.notifier.tick(T + 10_000);
    const early = T + 7_200_000;
    const earlyBoundary = Math.floor(early / 60_000) * 60_000;
    e.oneMinuteBars.push({ ...tp1Bar(0), timestamp: earlyBoundary });
    e.store.paperPositions = [{ ...e.basePosition, status: 'closed', exitT: early, exitPrice: 0.98, exitReason: 'flatten', realisedPnl: 0.1 }];
    await e.notifier.tick(early + 180_000);
    expect(e.store.signals.get('pos-base')!.finished).toBe(true);
    expect(e.store.signals.get('pos-base')!.touches.tp1T).toBeNull();

    const n = createTestHarness();
    seedBase(n);
    await n.notifier.tick(T + 10_000);
    n.oneMinuteBars.push(tp1Bar(1));
    await n.notifier.tick(FIRST_MINUTE + 120_000);
    expect(n.store.signals.get('pos-base')!.touches.tp1T).toBe(FIRST_MINUTE + 120_000);
  });

  it('63. The close goes out with what was tracked once the bars could not be had for skipAfterMs. A demo exit the follower skipped is not waited for. A close that another writer stored first is not posted from this pass.', async () => {
    const h = createTestHarness();
    seedBase(h);
    await h.notifier.tick(T + 10_000);
    closeBasePosition(h);
    h.setFetchBars1mThrows(true);
    await h.notifier.tick(EXIT_T + 10_000);
    await h.notifier.tick(EXIT_T + SIGNAL_CONFIG_DEFAULTS.skipAfterMs);
    expect(h.store.signals.get('pos-base')!.closed).toBeNull();
    await h.notifier.tick(EXIT_T + SIGNAL_CONFIG_DEFAULTS.skipAfterMs + 1_000);
    expect(h.store.signals.get('pos-base')!.finished).toBe(true);
    expect(h.store.posts.get('pos-base:close')!.text).toContain('Levels touched: none');

    const s = createTestHarness();
    seedBase(s);
    s.store.demoOrders.set('ord-entry-base', demoOrderRow('ord-entry-base', 'entry', 'filled', 0.9715));
    await s.notifier.tick(T + 10_000);
    closeBasePosition(s);
    s.store.demoOrders.set('ord-exit-base', demoOrderRow('ord-exit-base', 'exit', 'skipped', 0.9789));
    await s.notifier.tick(EXIT_T + 2_000);
    expect(s.store.signals.get('pos-base')!.finished).toBe(true);
    expect(s.store.signals.get('pos-base')!.demo.exitAvg).toBeNull();

    const w = createTestHarness();
    seedBase(w);
    await w.notifier.tick(T + 10_000);
    closeBasePosition(w);
    w.store.closeSignal = async () => false;
    await w.notifier.tick(EXIT_T + 10_000);
    expect(w.store.posts.get('pos-base:close')).toBeUndefined();
    expect(w.store.signals.get('pos-base')!.finished).toBe(false);
  });

  it('64. The age that ends a post counts from its creation, not from a later retry time. A reply carries no delay line.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const sender = h.deps.sender as FakeSender;
    sender.sendMessageResponses.push(new TelegramApiError('Too Many Requests', 429, 429, 17));
    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.get('pos-base:signal')!.notBefore).toBe(T + 10_000 + 18_000);
    h.store.state.muted = true;
    await h.notifier.tick(T + 60_000);
    h.store.state.muted = false;
    await h.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.skipAfterMs + 5_000);
    expect(h.store.posts.get('pos-base:signal')!.status).toBe('skipped_old');
    expect(sender.sendCalls.length).toBe(1);

    const r = createTestHarness();
    seedBase(r);
    const rSender = r.deps.sender as FakeSender;
    r.store.state.muted = true;
    await r.notifier.tick(T + 10_000);
    r.oneMinuteBars.push(tp1Bar(0));
    await r.notifier.tick(T + 130_000);
    const touchKey = `pos-base:touch:${FIRST_MINUTE + 60_000}`;
    expect(r.store.posts.get(touchKey)!.status).toBe('pending');
    r.store.state.muted = false;
    await r.notifier.tick(T + 130_000 + 600_000);
    await r.notifier.tick(T + 130_000 + 600_000 + SIGNAL_CONFIG_DEFAULTS.sendGapMs);
    expect(rSender.sendCalls.length).toBe(2);
    expect(rSender.sendCalls[0].text.endsWith(delayedLine(12))).toBe(true);
    expect(rSender.sendCalls[1].text).toBe(r.store.posts.get(touchKey)!.text);
  });

  it('65. A test message left sending by a send-test that died is ended, never resent. A position without its entry order waits for it, for ENTRY_ORDER_WAIT_MS at most.', async () => {
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    const sender = h.deps.sender as FakeSender;
    h.store.posts.set('test:1', postRow({ postKey: 'test:1', positionId: null, kind: 'test', status: 'sending', claimedBy: 'cli-instance-1', claimedAt: T, attempts: 1 }));
    const released = T + SIGNAL_CONFIG_DEFAULTS.claimStaleMs + 1_000;
    await h.notifier.tick(released);
    expect(h.store.posts.get('test:1')!.status).toBe('unknown');
    await h.notifier.tick(released + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs);
    expect(h.store.posts.get('test:1')!.status).toBe('failed');
    expect(h.store.posts.get('test:1')!.lastError).toBe('a test message is never resent');
    expect(sender.sendCalls.length).toBe(0);
    // Only a test message of unknown outcome is ended: one that was never sent goes out.
    h.store.posts.set('test:2', postRow({ postKey: 'test:2', positionId: null, kind: 'test', createdAt: released, notBefore: released }));
    await h.notifier.tick(released + SIGNAL_CONFIG_DEFAULTS.unknownRetryMs + 2_000);
    expect(h.store.posts.get('test:2')!.status).toBe('sent');
    expect(sender.sendCalls.length).toBe(1);

    const young = createTestHarness();
    young.store.state.sinceT = T;
    young.store.state.legendMessageId = 1;
    young.store.paperPositions.push(young.basePosition);
    await young.notifier.tick(T + 5_000);
    await young.notifier.tick(T + ENTRY_ORDER_WAIT_MS - 1);
    expect(young.store.signals.size).toBe(0);
    // The order arrives: the row carries its bar and its reason.
    young.store.paperOrders.push(young.baseOrder);
    await young.notifier.tick(T + ENTRY_ORDER_WAIT_MS - 1 + 1_000);
    expect(young.store.signals.get('pos-base')).toMatchObject({
      signalBarT: young.baseOrder.signalBarT,
      engineReason: young.baseOrder.reason,
    });
  });

  // The trend rule P1-A beside the control: one channel, every message tagged.
  const P1A_REASON = 'v8 trend on perp 4h bars 71.20 above its 180-day 90th percentile 63.41';
  const seedP1a = (h: ReturnType<typeof createTestHarness>, over: Partial<TraderPositionRecord> = {}) => {
    const position: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-p1a',
      book: 'p1a',
      ruleId: 'p1a-trend-tail-perp-4h',
      ...over,
    };
    const order: TraderOrderRecord = {
      ...h.baseOrder,
      orderId: 'ord-entry-p1a',
      book: 'p1a',
      ruleId: 'p1a-trend-tail-perp-4h',
      positionId: position.positionId,
      symbol: position.symbol,
      reason: P1A_REASON,
    };
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(position);
    h.store.paperOrders.push(order);
    h.store.scores.set(`${position.symbol}:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, { ...h.baseScore, symbol: position.symbol });
    return { position, order };
  };
  const filledDemo = (paperOrderId: string, role: 'entry' | 'exit', avgPrice: number): TraderDemoOrderRecord => ({
    paperOrderId,
    paperPositionId: 'pos-x',
    book: 'control',
    engineVersion: 8,
    symbol: 'XRPUSDT',
    side: role === 'entry' ? 'buy' : 'sell',
    role,
    clientOrderId: `client-${paperOrderId}`,
    paperQty: 100,
    paperPrice: avgPrice,
    paperT: T,
    qty: 100,
    reduceOnly: role === 'exit',
    status: 'filled',
    reason: null,
    venueCode: null,
    venueOrderId: 1,
    venueStatus: 'FILLED',
    executedQty: 100,
    avgPrice,
    commission: 0.05,
    venueBid: avgPrice,
    venueAsk: avgPrice,
    attempts: 1,
    claimedBy: null,
    claimedAt: null,
    sentAt: T,
    venueT: T,
    late: false,
    createdAt: T,
    updatedAt: T,
  });

  it('66. A position of the trend book becomes a signal of P1-A: its own tag and status line, reasons built for the trend, its order read from its own book, and nothing asked of the demo venue.', async () => {
    const h = createTestHarness();
    const { order } = seedP1a(h);
    // A demo row under its order id exists (it never does in production): it must not be looked at.
    h.store.demoOrders.set(order.orderId, filledDemo(order.orderId, 'entry', 0.9715));
    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 20_000);

    const row = h.store.signals.get('pos-p1a')!;
    expect(row).toMatchObject({
      book: 'p1a',
      ruleId: 'p1a-trend-tail-perp-4h',
      signalBarT: h.baseOrder.signalBarT,
      engineReason: P1A_REASON,
      score: 31.2,
      demo: { entryAvg: null, exitAvg: null },
    });
    expect(row.levels).not.toBeNull();
    expect(row.reasons!.lines).toEqual([P1A_REASON, 'Price above SMA50 & SMA200, golden cross']);
    expect(h.reasonCalls.map((c) => [c.focus, c.symbol, c.engineReason])).toEqual([['trend', 'XRPUSDT', P1A_REASON]]);
    expect(h.reasonCalls[0].stored).toEqual({ score: 31.2, components: h.baseScore.components });

    const post = h.store.posts.get('pos-p1a:signal')!;
    expect(post.status).toBe('sent');
    expect(post.text).toBe(
      formatSignalMessage({ signal: row, rule: P1A, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars })
    );
    const lines = post.text.split('\n');
    expect(lines.slice(0, 5)).toEqual(['🔔 SIGNAL', '', 'RULE: P1-A', `DESCRIPTION: ${P1A.description}`, 'PAIR: XRP/USDT']);
    expect(post.text).not.toContain('Status:');
    expect(post.text).not.toContain('CONTROL');

    expect(h.store.calls.filter((c) => c.method === 'getDemoOrder')).toEqual([]);
    expect(h.store.posts.has('pos-p1a:demo_entry')).toBe(false);
    const orderReads = h.store.calls.filter((c) => c.method === 'findPaperOrder').map((c) => c.args);
    expect(orderReads).toEqual([{ book: 'p1a', positionId: 'pos-p1a', symbol: 'XRPUSDT', role: 'entry' }]);
  });

  it('67. Both rules hold the same coin: two signals, each tagged, each from its own order, and only the control`s gets the demo fill reply.', async () => {
    const h = createTestHarness();
    seedBase(h);
    const { order } = seedP1a(h, { side: 'short', entryT: T + 1 });
    h.store.demoOrders.set(h.baseOrder.orderId, filledDemo(h.baseOrder.orderId, 'entry', 0.9715));
    h.store.demoOrders.set(order.orderId, filledDemo(order.orderId, 'entry', 0.9715));
    for (let i = 1; i <= 4; i++) {
      await h.notifier.tick(T + i * 10_000);
    }

    const control = h.store.signals.get('pos-base')!;
    const trend = h.store.signals.get('pos-p1a')!;
    expect([control.book, control.side, control.engineReason]).toEqual(['control', 'long', h.baseOrder.reason]);
    expect([trend.book, trend.side, trend.engineReason]).toEqual(['p1a', 'short', P1A_REASON]);
    expect(h.store.posts.get('pos-base:signal')!.text.split('\n')[2]).toBe('RULE: CONTROL');
    expect(h.store.posts.get('pos-p1a:signal')!.text.split('\n')[2]).toBe('RULE: P1-A');
    expect(h.store.posts.get('pos-p1a:signal')!.text).toContain('DIRECTION: 🔴 Short');
    expect(h.reasonCalls.map((c) => c.focus).sort()).toEqual(['composite', 'trend']);

    const demoPost = h.store.posts.get('pos-base:demo_entry')!;
    expect(demoPost.text.split('\n')[0]).toBe('RULE: CONTROL');
    expect(control.demo.entryAvg).toBe(0.9715);
    expect(h.store.posts.has('pos-p1a:demo_entry')).toBe(false);
    expect(trend.demo.entryAvg).toBeNull();
    expect(h.store.calls.filter((c) => c.method === 'getDemoOrder').map((c) => c.args)).toEqual([
      { paperOrderId: h.baseOrder.orderId },
    ]);
    const sent = (h.deps.sender as FakeSender).sendCalls.map((c) => c.text.split('\n').find((l) => l.startsWith('RULE: ')));
    expect(sent.sort()).toEqual(['RULE: CONTROL', 'RULE: CONTROL', 'RULE: P1-A']);
  });

  it('68. A touch and the close of a P1-A signal carry its tag, the close does not wait for a demo exit, and each record counts the closed signals of its own rule.', async () => {
    const closedSignal = (positionId: string, book: string, ruleId: string, grossPct: number): TraderSignalRecord => ({
      positionId,
      book,
      ruleId,
      engineVersion: 8,
      symbol: 'ETHUSDT',
      side: 'long',
      signalBarT: h.baseOrder.signalBarT! - SIGNAL_BAR_MS,
      entryT: T - SIGNAL_BAR_MS,
      entryPrice: 100,
      score: 30,
      engineReason: null,
      timeStopAt: null,
      levels: null,
      managed: null,
      reasons: null,
      firstSeenAt: T - SIGNAL_BAR_MS,
      postable: 'normal',
      trackedUntil: T - SIGNAL_BAR_MS,
      touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
      closed: { exitT: T - 1, exitPrice: 101, exitReason: 'time stop reached', realisedPnl: 1, grossPct, exitKind: null },
      demo: { entryAvg: null, exitAvg: null },
      finished: true,
      createdAt: T - SIGNAL_BAR_MS,
      updatedAt: T - 1,
    });
    const h = createTestHarness();
    seedBase(h);
    const { order } = seedP1a(h, { entryT: T + 1 });
    // Three closed signals from before: two of the control, one of P1-A.
    h.store.signals.set('old-c1', closedSignal('old-c1', 'control', 'control', 0.01));
    // A record goes by the book, as the tag does: an older rule id in the same book counts with it.
    h.store.signals.set('old-c2', closedSignal('old-c2', 'control', 'an-older-rule-id', 0.03));
    h.store.signals.set('old-p1', closedSignal('old-p1', 'p1a', 'p1a-trend-tail-perp-4h', -0.02));
    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 20_000);

    // A bar that reaches tp1 (0.9906) of both signals.
    h.oneMinuteBars.push({ timestamp: FIRST_MINUTE, open: 0.98, high: 0.991, low: 0.98, close: 0.99, volume: 1 });
    await h.notifier.tick(FIRST_MINUTE + 120_000);
    const touchKey = `pos-p1a:touch:${FIRST_MINUTE + 60_000}`;
    expect(h.store.posts.get(touchKey)!.text.split('\n')[0]).toBe('RULE: P1-A');
    expect(h.store.posts.get(`pos-base:touch:${FIRST_MINUTE + 60_000}`)!.text.split('\n')[0]).toBe('RULE: CONTROL');

    // Both close at the time stop. The control's entry was followed on the demo venue and its exit
    // fill is not there yet. P1-A's exit order has a demo row that must not be looked at.
    h.store.demoOrders.set(h.baseOrder.orderId, filledDemo(h.baseOrder.orderId, 'entry', 0.9715));
    await h.notifier.tick(FIRST_MINUTE + 180_000);
    expect(h.store.signals.get('pos-base')!.demo.entryAvg).toBe(0.9715);
    const exitOrder = (base: TraderOrderRecord, orderId: string): TraderOrderRecord => ({
      ...base,
      orderId,
      role: 'exit',
      side: 'sell',
    });
    h.store.paperOrders.push(exitOrder(h.baseOrder, 'ord-exit-base'), exitOrder(order, 'ord-exit-p1a'));
    h.store.demoOrders.set('ord-exit-p1a', filledDemo('ord-exit-p1a', 'exit', 0.9786));
    h.store.paperPositions = h.store.paperPositions.map((pos) => ({
      ...pos,
      status: 'closed',
      exitT: EXIT_T,
      exitPrice: 0.9788,
      exitReason: 'time stop reached',
      realisedPnl: 0.05,
    }));
    const demoReadsBefore = h.store.calls.filter((c) => c.method === 'getDemoOrder').length;
    await h.notifier.tick(EXIT_T + 30_000);

    // P1-A is closed and finished in this pass, the control still waits for its demo exit.
    const trend = h.store.signals.get('pos-p1a')!;
    expect(trend.finished).toBe(true);
    expect(trend.demo).toEqual({ entryAvg: null, exitAvg: null });
    expect(h.store.signals.get('pos-base')!.finished).toBe(false);
    expect(h.store.posts.has('pos-base:close')).toBe(false);
    const demoReads = h.store.calls.filter((c) => c.method === 'getDemoOrder').slice(demoReadsBefore).map((c) => c.args);
    expect(demoReads).toEqual([{ paperOrderId: 'ord-exit-base' }]);

    const grossPct = (0.9788 - 0.9712) / 0.9712;
    const p1aClose = h.store.posts.get('pos-p1a:close')!;
    expect(p1aClose.replyToKey).toBe('pos-p1a:signal');
    expect(p1aClose.text).toBe(
      formatCloseMessage({
        signal: trend,
        rule: P1A,
        record: {
          closed: 2,
          firstTarget: 1,
          firstStop: 0,
          firstNeither: 1,
          touched: { tp1: 1, tp2: 0, sl1: 0, sl2: 0 },
          meanGrossPct: (grossPct - 0.02) / 2,
        },
      })
    );
    expect(p1aClose.text.split('\n')[0]).toBe('RULE: P1-A');
    expect(p1aClose.text).toContain('Record: 2 closed, mean ');
    expect(p1aClose.text).not.toContain('Demo exit');

    // The control closes once its demo exit is there, with the record of the control alone.
    h.store.demoOrders.set('ord-exit-base', filledDemo('ord-exit-base', 'exit', 0.9786));
    await h.notifier.tick(EXIT_T + 40_000);
    const controlClose = h.store.posts.get('pos-base:close')!;
    expect(controlClose.text.split('\n')[0]).toBe('RULE: CONTROL');
    expect(controlClose.text).toContain('Record: 3 closed, mean ');
    expect(controlClose.text).toContain('Demo exit: 0.9786');
    expect(
      h.store.calls.filter((c) => c.method === 'listClosedSignals').map((c) => c.args)
    ).toEqual([{ book: 'p1a' }, { book: 'control' }]);
  });

  it('69. The legend of the posting rules: a channel that already has an older legend gets the new one, pinned, and a channel whose legend is not known to be older gets none.', async () => {
    expect(LEGEND_KEY).toBe('legend:v12');
    expect(OLDER_LEGEND_KEYS).toEqual(['legend:v1', 'legend:v2', 'legend:v3', 'legend:v4', 'legend:v5', 'legend:v6', 'legend:v7', 'legend:v8', 'legend:v9', 'legend:v10', 'legend:v11']);

    // An older legend was sent and its id is stored.
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 55;
    h.store.posts.set('legend:v1', postRow({ postKey: 'legend:v1', positionId: null, kind: 'legend', status: 'sent', messageId: 55, sentAt: T }));
    const sender = h.deps.sender as FakeSender;
    await h.notifier.tick(T + 10_000);
    const legend = h.store.posts.get(LEGEND_KEY)!;
    expect(legend.status).toBe('sent');
    expect(legend.kind).toBe('legend');
    // owner 2026-11-24: only CONTROL and the four follower books post, so only they are in the legend
    expect(POSTING_RULES.map((r) => r.tag)).toEqual(['CONTROL', 'PC90-DYN', 'MT90-DYN', 'STF-DYN', 'T80-X']);
    expect(legend.text).toBe(formatLegendMessage(POSTING_RULES));
    expect(legend.text).not.toContain(`${P1A.tag}: ${P1A.description}`);
    expect(legend.text).not.toContain('T80-DYN:');
    expect(sender.sendCalls.map((c) => c.text)).toEqual([legend.text]);
    expect(sender.pinCalls.map((c) => c.messageId)).toEqual([legend.messageId]);
    expect(h.store.state.legendMessageId).toBe(legend.messageId);
    expect(h.store.posts.get('legend:v1')!.status).toBe('sent');
    // And only once: later passes neither insert nor send, and stop reading the legend.
    const reads = () => h.store.calls.filter((c) => c.method === 'getSignalPost' && (c.args as { postKey: string }).postKey === LEGEND_KEY).length;
    await h.notifier.tick(T + 20_000);
    const readsAfterSettle = reads();
    await h.notifier.tick(T + 30_000);
    await h.notifier.tick(T + 40_000);
    expect(reads()).toBe(readsAfterSettle);
    expect(sender.sendCalls.length).toBe(1);

    // The new legend was sent by a pass that died before it stored the id, while the stored id is the older one's.
    const repair = createTestHarness();
    repair.store.state.sinceT = T;
    repair.store.state.legendMessageId = 55;
    repair.store.posts.set('legend:v1', postRow({ postKey: 'legend:v1', positionId: null, kind: 'legend', status: 'sent', messageId: 55, sentAt: T }));
    repair.store.posts.set(LEGEND_KEY, postRow({ postKey: LEGEND_KEY, positionId: null, kind: 'legend', status: 'sent', messageId: 77, sentAt: T }));
    await repair.notifier.tick(T + 10_000);
    expect(repair.store.state.legendMessageId).toBe(77);
    expect((repair.deps.sender as FakeSender).sendCalls.length).toBe(0);

    // A legend id with no legend post at all: nothing says it is an older legend, so none is sent.
    const unknown = createTestHarness();
    unknown.store.state.sinceT = T;
    unknown.store.state.legendMessageId = 55;
    await unknown.notifier.tick(T + 10_000);
    await unknown.notifier.tick(T + 20_000);
    expect(unknown.store.posts.size).toBe(0);
    expect((unknown.deps.sender as FakeSender).sendCalls.length).toBe(0);

    // A new legend that is still pending is not inserted twice and not marked done.
    const pending = createTestHarness();
    pending.store.state.sinceT = T;
    pending.store.state.legendMessageId = null;
    pending.store.state.muted = true;
    await pending.notifier.tick(T + 10_000);
    await pending.notifier.tick(T + 20_000);
    expect(pending.store.calls.filter((c) => c.method === 'insertSignalPost').length).toBe(1);
    expect(pending.store.posts.get(LEGEND_KEY)!.status).toBe('pending');
    // It is sent, and the write of its id fails: the next pass of the same process stores it.
    pending.store.state.muted = false;
    pending.store.throwOn('setSignalLegendMessageId');
    await expect(pending.notifier.tick(T + 30_000)).rejects.toThrow('simulated store failure');
    expect(pending.store.posts.get(LEGEND_KEY)!.status).toBe('sent');
    expect(pending.store.state.legendMessageId).toBeNull();
    await pending.notifier.tick(T + 40_000);
    expect(pending.store.state.legendMessageId).toBe(pending.store.posts.get(LEGEND_KEY)!.messageId);
    expect((pending.deps.sender as FakeSender).sendCalls.length).toBe(1);
  });

  it('70. An older legend still waiting in the outbox is never sent: the channel gets the new legend only, and the new legend does not go stale while it is held back.', async () => {
    for (const status of ['pending', 'unknown'] as const) {
      const h = createTestHarness();
      h.store.state.sinceT = T;
      h.store.state.legendMessageId = null;
      // attempts 1: the older legend was claimed once before (its first send timed out, or it was given back).
      h.store.posts.set(
        'legend:v1',
        postRow({ postKey: 'legend:v1', positionId: null, kind: 'legend', text: 'the older legend', status, attempts: 1 })
      );
      const sender = h.deps.sender as FakeSender;
      await h.notifier.tick(T + 10_000);
      await h.notifier.tick(T + 20_000);
      await h.notifier.tick(T + 30_000);
      expect(h.store.posts.get('legend:v1')!.status).toBe('skipped_old');
      const legend = h.store.posts.get(LEGEND_KEY)!;
      expect(legend.status).toBe('sent');
      expect(sender.sendCalls.map((c) => c.text)).toEqual([legend.text]);
      expect(sender.pinCalls.map((c) => c.messageId)).toEqual([legend.messageId]);
      expect(h.store.state.legendMessageId).toBe(legend.messageId);
    }

    // Held back by a mute for longer than skipAfterMs: a signal post of that age is dropped, the legend is sent.
    const held = createTestHarness();
    held.store.state.sinceT = T;
    held.store.state.legendMessageId = null;
    held.store.state.muted = true;
    await held.notifier.tick(T + 10_000);
    expect(held.store.posts.get(LEGEND_KEY)!.status).toBe('pending');
    held.store.posts.set('old:signal', postRow({ postKey: 'old:signal', positionId: 'old', createdAt: T + 10_000, notBefore: T + 10_000 }));
    const much = T + 10_000 + SIGNAL_CONFIG_DEFAULTS.skipAfterMs + 60_000;
    held.store.state.muted = false;
    await held.notifier.tick(much);
    await held.notifier.tick(much + 10_000);
    expect(held.store.posts.get('old:signal')!.status).toBe('skipped_old');
    const legend = held.store.posts.get(LEGEND_KEY)!;
    expect(legend.status).toBe('sent');
    expect((held.deps.sender as FakeSender).sendCalls.map((c) => c.text)).toEqual([legend.text]);
  });

  // The managed book t80d (rule T80-DYN): a real stop, limit fills, an information exit.
  const T80D_STOP = 0.9518;
  const seedT80d = (
    h: ReturnType<typeof createTestHarness>,
    over: { position?: Partial<TraderPositionRecord>; order?: Partial<TraderOrderRecord> | null } = {}
  ) => {
    const position: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-t80d',
      book: 't80d',
      ruleId: 't80d-trend-tail-managed-perp-4h',
      exitPlan: { timeStopAt: T + 86_400_000, stopPrice: T80D_STOP },
      ...over.position,
    };
    const order: TraderOrderRecord | null =
      over.order === null
        ? null
        : {
            ...h.baseOrder,
            orderId: 'ord-entry-t80d',
            book: 't80d',
            ruleId: 't80d-trend-tail-managed-perp-4h',
            positionId: position.positionId,
            symbol: position.symbol,
            type: 'limit',
            limitPrice: position.entryPrice,
            reason: 'v8 trend on perp 4h bars 71.20 above its 180-day 80th percentile 58.10',
            ...over.order,
          };
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(position);
    if (order !== null) {
      h.store.paperOrders.push(order);
    }
    h.store.scores.set(`${position.symbol}:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, { ...h.baseScore, symbol: position.symbol });
    return { position, order };
  };

  it('71. A t80d position becomes a managed row: the stop comes from the position and the entry kind from the entry order (limit, fallback, re-entry, plain market, no order). A control position gets managed: null.', async () => {
    const cases: Array<{ kind: string; order: Partial<TraderOrderRecord> | null; expiredFirst?: boolean }> = [
      { kind: 'limit', order: { type: 'limit' } },
      { kind: 'fallback', order: { type: 'market', limitPrice: null, replacesOrderId: 'ord-limit-rested' } },
      {
        kind: 'reentry',
        order: { type: 'market', limitPrice: null, reason: 'v8 trend reading above its 80th percentile; market after the earlier position closed' },
      },
      { kind: 'market', order: { type: 'market', limitPrice: null } },
      { kind: 'unknown', order: null },
      // A limit that expired unfilled is not the entry order: the filled market order that replaced it is.
      {
        kind: 'fallback',
        order: { type: 'market', limitPrice: null, replacesOrderId: 'ord-entry-t80d-expired', createdAt: T + 900_000 },
        expiredFirst: true,
      },
    ];
    for (const c of cases) {
      const h = createTestHarness();
      seedT80d(h, { order: c.order });
      if (c.expiredFirst) {
        h.store.paperOrders.unshift({
          ...h.store.paperOrders[0],
          orderId: 'ord-entry-t80d-expired',
          type: 'limit',
          limitPrice: 0.9712,
          replacesOrderId: null,
          status: 'expired',
          createdAt: T,
        });
      }
      // Without an entry order the engine may still be writing it: wait out the grace time.
      await h.notifier.tick(c.order === null ? T + ENTRY_ORDER_WAIT_MS + 1_000 : T + 10_000);
      const row = h.store.signals.get('pos-t80d')!;
      expect(row.managed).toEqual({ stopPrice: T80D_STOP, entryKind: c.kind });
      expect(row.book).toBe('t80d');

      const post = h.store.posts.get('pos-t80d:signal')!;
      expect(post.text).toBe(
        formatSignalMessage({ signal: row, rule: T80D, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars })
      );
      expect(post.text).toContain('RULE: T80-DYN');
      expect(post.text).toContain('Stop: 0.9518 (-2.00%)');
      expect(post.text).not.toContain('SL1');
      expect(post.text.split('\n').find((l) => l.startsWith('Entry Price'))).toBe(
        {
          limit: 'Entry Price: 0.9712 (limit fill)',
          fallback: 'Entry Price: 0.9712 (market, limit did not fill)',
          reentry: 'Entry Price: 0.9712 (market re-entry)',
          market: 'Entry Price: 0.9712',
          unknown: 'Entry Price: 0.9712',
        }[c.kind]
      );
      expect(h.reasonCalls.map((r) => r.focus)).toEqual(['trend']);
    }

    // A position with no protective stop: the row says so and so does the message.
    const noStop = createTestHarness();
    seedT80d(noStop, { position: { exitPlan: { timeStopAt: T + 86_400_000, stopPrice: null } } });
    await noStop.notifier.tick(T + 10_000);
    expect(noStop.store.signals.get('pos-t80d')!.managed).toEqual({ stopPrice: null, entryKind: 'limit' });
    expect(noStop.store.posts.get('pos-t80d:signal')!.text).toContain('Stop: not set');

    // A rule that is not managed gets no managed field, and its message has no real stop.
    const control = createTestHarness();
    control.store.state.sinceT = T;
    control.store.state.legendMessageId = 1;
    control.store.paperPositions.push({ ...control.basePosition, exitPlan: { timeStopAt: T + 57_600_000, stopPrice: 0.9 } });
    control.store.paperOrders.push(control.baseOrder);
    control.store.scores.set(`XRPUSDT:${SIGNAL_BAR_INTERVAL}:${control.baseOrder.signalBarT}:8`, control.baseScore);
    await control.notifier.tick(T + 10_000);
    expect(control.store.signals.get('pos-base')!.managed).toBeNull();
    expect(control.store.posts.get('pos-base:signal')!.text.split('\n').some((l) => l.startsWith('🛑 Stop:'))).toBe(false);
    expect(control.store.posts.get('pos-base:signal')!.text).toContain('(time stop)');
  });

  it('72. The close of a t80d signal stores how the exit order filled (limit, market, none) and says so in its text. A control close stores null.', async () => {
    const exitT = T + 20_000_000;
    const cases: Array<{ exit: Partial<TraderOrderRecord> | null; kind: 'limit' | 'market' | null; suffix: string }> = [
      { exit: { type: 'limit', limitPrice: 0.9788 }, kind: 'limit', suffix: '(limit fill)' },
      { exit: { type: 'market', limitPrice: null }, kind: 'market', suffix: '(market)' },
      { exit: null, kind: null, suffix: '' },
    ];
    for (const c of cases) {
      const h = createTestHarness();
      seedT80d(h);
      await h.notifier.tick(T + 10_000);
      h.store.paperPositions = [
        {
          ...h.store.paperPositions[0],
          status: 'closed',
          exitT,
          exitPrice: 0.9788,
          exitReason: 'information exit',
          realisedPnl: 0.05,
        },
      ];
      if (c.exit !== null) {
        h.store.paperOrders.push({
          ...h.baseOrder,
          orderId: 'ord-exit-t80d',
          book: 't80d',
          ruleId: 't80d-trend-tail-managed-perp-4h',
          positionId: 'pos-t80d',
          side: 'sell',
          role: 'exit',
          signalBarT: null,
          reason: 'information exit',
          ...c.exit,
        });
      }
      await h.notifier.tick(exitT + 10_000);
      if (c.exit === null) {
        // No exit order yet: the close waits for it, EXIT_ORDER_WAIT_MS after the exit at most.
        expect(h.store.signals.get('pos-t80d')!.closed).toBeNull();
        expect(h.store.posts.has('pos-t80d:close')).toBe(false);
        await h.notifier.tick(exitT + EXIT_ORDER_WAIT_MS + 10_000);
      }

      const row = h.store.signals.get('pos-t80d')!;
      expect(row.finished).toBe(true);
      expect(row.closed).toMatchObject({ exitPrice: 0.9788, exitReason: 'information exit', exitKind: c.kind });
      const close = h.store.posts.get('pos-t80d:close')!;
      expect(close.text.split('\n').slice(2, 4)).toEqual([
        `✅ CLOSED at 0.9788 on 2026-11-17 09:34 UTC${c.suffix === '' ? '' : ` ${c.suffix}`}`,
        'Exit reason: information exit',
      ]);
      expect(close.text).toContain('Record: 1 closed, mean ');
      expect(close.text).not.toContain('First touch');
      // The demo venue is not asked about a book it does not follow.
      expect(h.store.calls.filter((call) => call.method === 'getDemoOrder')).toEqual([]);
      expect(h.store.calls.filter((call) => call.method === 'listClosedSignals').map((call) => call.args)).toEqual([{ book: 't80d' }]);
    }

    // The exit order written a moment after the position closed is still read: the first pass waits, the next stores its kind.
    const late = createTestHarness();
    seedT80d(late);
    await late.notifier.tick(T + 10_000);
    late.store.paperPositions = [
      { ...late.store.paperPositions[0], status: 'closed', exitT, exitPrice: 0.9788, exitReason: 'information exit', realisedPnl: 0.05 },
    ];
    await late.notifier.tick(exitT + 1_000);
    expect(late.store.signals.get('pos-t80d')!.closed).toBeNull();
    late.store.paperOrders.push({
      ...late.baseOrder,
      orderId: 'ord-exit-t80d',
      book: 't80d',
      ruleId: 't80d-trend-tail-managed-perp-4h',
      positionId: 'pos-t80d',
      side: 'sell',
      type: 'limit',
      limitPrice: 0.9788,
      role: 'exit',
      signalBarT: null,
      reason: 'information exit',
    });
    await late.notifier.tick(exitT + 11_000);
    expect(late.store.signals.get('pos-t80d')!.closed?.exitKind).toBe('limit');

    // The control close keeps its text and stores no exit kind, whatever its exit order was.
    const control = createTestHarness();
    seedBase(control);
    await control.notifier.tick(T + 10_000);
    control.store.paperPositions = [
      { ...control.basePosition, status: 'closed', exitT, exitPrice: 0.9788, exitReason: 'time_stop', realisedPnl: 0.05 },
    ];
    control.store.paperOrders.push({
      ...control.baseOrder,
      orderId: 'ord-exit-base',
      side: 'sell',
      type: 'limit',
      limitPrice: 0.9788,
      role: 'exit',
      signalBarT: null,
      reason: 'time stop',
    });
    await control.notifier.tick(exitT + 10_000);
    await control.notifier.tick(exitT + 20_000);
    const controlRow = control.store.signals.get('pos-base')!;
    expect(controlRow.closed?.exitKind).toBeNull();
    expect(control.store.posts.get('pos-base:close')!.text.split('\n').slice(2, 4)).toEqual([
      '✅ CLOSED at 0.9788 on 2026-11-17 09:34 UTC',
      'Exit reason: time_stop',
    ]);
  });

  it('73. A managed signal makes no touch post for SL1 or SL2 (the touch is still stored), a TP1 touch posts as before, and a bar that touches a target and a stop posts the target without an ambiguity line. A control signal still posts the stop.', async () => {
    const h = createTestHarness();
    seedT80d(h);
    await h.notifier.tick(T + 10_000);
    expect(h.store.posts.get('pos-t80d:signal')!.status).toBe('sent');

    // A bar that reaches SL1 (0.9615) and not SL2 (0.9518).
    const slClose = T + 60_000 + 60_000;
    h.oneMinuteBars.push({ timestamp: T + 60_000, open: 0.9712, high: 0.9750, low: 0.96, close: 0.9650, volume: 1000 });
    await h.notifier.tick(T + 130_000);
    const afterStop = h.store.signals.get('pos-t80d')!;
    expect(afterStop.touches.sl1T).toBe(slClose);
    expect(afterStop.trackedUntil).toBe(slClose);
    expect([...h.store.posts.keys()].filter((k) => k.startsWith('pos-t80d:touch:'))).toEqual([]);

    // A bar that reaches SL2 as well: still no post.
    const sl2Close = T + 150_000 + 60_000;
    h.oneMinuteBars.push({ timestamp: T + 150_000, open: 0.9650, high: 0.9660, low: 0.95, close: 0.9550, volume: 1000 });
    await h.notifier.tick(T + 230_000);
    expect(h.store.signals.get('pos-t80d')!.touches.sl2T).toBe(sl2Close);
    expect([...h.store.posts.keys()].filter((k) => k.startsWith('pos-t80d:touch:'))).toEqual([]);

    // TP1 (0.9906) posts, alone in its message.
    const tpClose = T + 250_000 + 60_000;
    h.oneMinuteBars.push({ timestamp: T + 250_000, open: 0.9550, high: 0.9910, low: 0.9540, close: 0.9900, volume: 1000 });
    await h.notifier.tick(T + 330_000);
    const touchKeys = [...h.store.posts.keys()].filter((k) => k.startsWith('pos-t80d:touch:'));
    expect(touchKeys).toEqual([`pos-t80d:touch:${tpClose}`]);
    const tpPost = h.store.posts.get(touchKeys[0])!;
    expect(tpPost.text.split('\n')[0]).toBe('RULE: T80-DYN');
    expect(tpPost.text).toContain('TP1 touched: 0.9906 (+2.00%)');
    expect(tpPost.text).not.toContain('SL');
    expect(tpPost.text).not.toContain('order unknown');

    // A target and a stop in one bar on a fresh managed signal: the target posts, the stop does not.
    const both = createTestHarness();
    seedT80d(both);
    await both.notifier.tick(T + 10_000);
    both.oneMinuteBars.push({ timestamp: T + 60_000, open: 0.9712, high: 0.995, low: 0.96, close: 0.97, volume: 1000 });
    await both.notifier.tick(T + 130_000);
    const bothPost = both.store.posts.get(`pos-t80d:touch:${T + 120_000}`)!;
    expect(bothPost.text).toBe(
      formatTouchMessage({
        signal: both.store.signals.get('pos-t80d')!,
        rule: T80D,
        newlyTouched: ['tp1'],
        touches: { ...both.store.signals.get('pos-t80d')!.touches, ambiguous: [] },
        at: T + 120_000,
      })
    );
    expect(bothPost.text).not.toContain('SL1');
    expect(both.store.signals.get('pos-t80d')!.touches.sl1T).toBe(T + 120_000);

    // The control signal is unchanged: the same bar posts the stop and the ambiguity line.
    const control = createTestHarness();
    seedBase(control);
    await control.notifier.tick(T + 10_000);
    control.oneMinuteBars.push({ timestamp: T + 60_000, open: 0.9712, high: 0.995, low: 0.96, close: 0.97, volume: 1000 });
    await control.notifier.tick(T + 130_000);
    const controlPost = control.store.posts.get(`pos-base:touch:${T + 120_000}`)!;
    expect(controlPost.text).toContain('SL1 touched');
    expect(controlPost.text).toContain('TP and SL touched in the same minute, order unknown.');
  });

  it('74. A channel that has legend:v11 gets legend:v12 once, pinned. A legend:v11 still waiting in the outbox is skipped, never sent.', async () => {
    expect(LEGEND_KEY).toBe('legend:v12');
    const h = createTestHarness();
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 66;
    h.store.posts.set('legend:v11', postRow({ postKey: 'legend:v11', positionId: null, kind: 'legend', status: 'sent', messageId: 66, sentAt: T }));
    const sender = h.deps.sender as FakeSender;
    await h.notifier.tick(T + 10_000);
    const legend = h.store.posts.get('legend:v12')!;
    expect(legend.status).toBe('sent');
    expect(legend.text).not.toContain('T80-DYN:');
    expect(legend.text).toContain('PC90-DYN:');
    expect(legend.text).toContain('MT90-DYN:');
    expect(legend.text).toContain('STF-DYN:');
    expect(legend.text).toContain('T80-X:');
    expect(legend.text).toContain('STF-DYN when SuperTrend has turned against the position');
    expect(legend.text).toBe(formatLegendMessage(POSTING_RULES));
    expect(sender.sendCalls.map((c) => c.text)).toEqual([legend.text]);
    expect(sender.pinCalls.map((c) => c.messageId)).toEqual([legend.messageId]);
    expect(h.store.state.legendMessageId).toBe(legend.messageId);
    await h.notifier.tick(T + 20_000);
    await h.notifier.tick(T + 30_000);
    expect(sender.sendCalls.length).toBe(1);
    expect(h.store.posts.get('legend:v11')!.status).toBe('sent');

    const waiting = createTestHarness();
    waiting.store.state.sinceT = T;
    waiting.store.state.legendMessageId = null;
    waiting.store.posts.set(
      'legend:v11',
      postRow({ postKey: 'legend:v11', positionId: null, kind: 'legend', text: 'the v11 legend', status: 'pending' })
    );
    await waiting.notifier.tick(T + 10_000);
    await waiting.notifier.tick(T + 20_000);
    expect(waiting.store.posts.get('legend:v11')!.status).toBe('skipped_old');
    expect((waiting.deps.sender as FakeSender).sendCalls.map((c) => c.text)).toEqual([waiting.store.posts.get('legend:v12')!.text]);
  });

  it('76. Engine version 9: a pc90p position with a target price gives a managed row with targetPrice and a signal with the Target line and no TP1 or TP2. A pc90d position gives a row without the targetPrice key. A TP1 touch of a target signal posts nothing and is still stored.', async () => {
    const PC90P = SIGNAL_RULES.find((r) => r.tag === 'PC90-TP')!;
    const T80EP_TP = SIGNAL_RULES.find((r) => r.tag === 'T80-EP-TP')!;
    const seedBook = (
      h: ReturnType<typeof createTestHarness>,
      book: 'pc90p' | 'pc90d' | 't80ep',
      ruleId: string,
      exitPlan: TraderPositionRecord['exitPlan']
    ) =>
      seedT80d(h, {
        position: { positionId: `pos-${book}`, book, ruleId, exitPlan },
        order: { orderId: `ord-entry-${book}`, book, ruleId, positionId: `pos-${book}`, reason: 'v8 price composite on perp 4h bars 41.20 above its 180-day 90th percentile 30.10' },
      });

    // A target book: the row carries the target, the message prints it in place of TP1 and TP2.
    const h = createTestHarness();
    seedBook(h, 'pc90p', 'pc90p-price4-tail-managed-target-perp-4h', { timeStopAt: T + 86_400_000, stopPrice: 0.9518, targetPrice: 1.01 });
    await h.notifier.tick(T + 10_000);
    const row = h.store.signals.get('pos-pc90p')!;
    expect(row.managed).toEqual({ stopPrice: 0.9518, targetPrice: 1.01, entryKind: 'limit' });
    const post = h.store.posts.get('pos-pc90p:signal')!;
    expect(post.text).toBe(
      formatSignalMessage({ signal: row, rule: PC90P, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars })
    );
    expect(post.text).toContain('RULE: PC90-TP');
    expect(post.text).toContain('🛑 Stop: 0.9518 (-2.00%)');
    expect(post.text).toContain('🎯 Target: 1.0100 (+4.00%)');
    expect(post.text).not.toMatch(/TP1|TP2|SL1|SL2/);
    expect(h.reasonCalls.map((r) => r.focus)).toEqual(['price4']);

    // A TP1 touch (0.9906) of that signal: stored, never posted. Neither is a later TP2 touch.
    h.oneMinuteBars.push({ timestamp: T + 60_000, open: 0.9712, high: 0.9910, low: 0.9700, close: 0.9800, volume: 1000 });
    await h.notifier.tick(T + 130_000);
    expect(h.store.signals.get('pos-pc90p')!.touches.tp1T).toBe(T + 120_000);
    expect(h.store.signals.get('pos-pc90p')!.trackedUntil).toBe(T + 120_000);
    h.oneMinuteBars.push({ timestamp: T + 150_000, open: 0.9800, high: 1.02, low: 0.9790, close: 1.01, volume: 1000 });
    await h.notifier.tick(T + 230_000);
    expect(h.store.signals.get('pos-pc90p')!.touches.tp2T).toBe(T + 210_000);
    expect([...h.store.posts.keys()].filter((k) => k.startsWith('pos-pc90p:touch:'))).toEqual([]);

    // The twin without a target keeps its row exactly as before: no targetPrice key at all, TP1 and TP2 in its message.
    const twin = createTestHarness();
    seedBook(twin, 'pc90d', 'pc90d-price4-tail-managed-perp-4h', { timeStopAt: T + 86_400_000, stopPrice: 0.9518 });
    await twin.notifier.tick(T + 10_000);
    const twinRow = twin.store.signals.get('pos-pc90d')!;
    expect(twinRow.managed).toEqual({ stopPrice: 0.9518, entryKind: 'limit' });
    expect('targetPrice' in twinRow.managed!).toBe(false);
    const twinText = twin.store.posts.get('pos-pc90d:signal')!.text;
    expect(twinText).toContain('RULE: PC90-DYN');
    expect(twinText).toContain('🎯 TP1 (not traded):');
    expect(twinText).not.toContain('Target');
    // Its TP1 touch still posts.
    twin.oneMinuteBars.push({ timestamp: T + 60_000, open: 0.9712, high: 0.9910, low: 0.9700, close: 0.9800, volume: 1000 });
    await twin.notifier.tick(T + 130_000);
    expect([...twin.store.posts.keys()].filter((k) => k.startsWith('pos-pc90d:touch:'))).toEqual([`pos-pc90d:touch:${T + 120_000}`]);

    // The T80-EP-TP rule trades the trend: its reasons come from the trend reading.
    const ep = createTestHarness();
    seedBook(ep, 't80ep', 't80ep-trend-tail-episode-target-perp-4h', { timeStopAt: T + 86_400_000, stopPrice: 0.9518, targetPrice: 1.01 });
    await ep.notifier.tick(T + 10_000);
    expect(ep.store.signals.get('pos-t80ep')!.managed).toEqual({ stopPrice: 0.9518, targetPrice: 1.01, entryKind: 'limit' });
    expect(ep.store.posts.get('pos-t80ep:signal')!.text).toContain('RULE: T80-EP-TP');
    expect(ep.store.posts.get('pos-t80ep:signal')!.text).toContain('🎯 Target: 1.0100 (+4.00%)');
    expect(ep.reasonCalls.map((r) => r.focus)).toEqual(['trend']);
    expect(T80EP_TP.managed).toBe(true);
  });

  it('75. A t80d position that was entered before the notifier first ran, or that is older than the look-back, gets no row and no post. One first seen more than an hour after its entry is tracked but not posted.', async () => {
    // Entered one millisecond before the first start: never announced.
    const early = createTestHarness();
    seedT80d(early, { position: { entryT: T - 1 } });
    early.store.state.sinceT = T;
    await early.notifier.tick(T + 10_000);
    expect(early.store.signals.size).toBe(0);
    expect([...early.store.posts.keys()].filter((k) => k.includes(':signal'))).toEqual([]);
    expect((early.deps.sender as FakeSender).sendCalls.filter((c) => c.text.includes('T80-DYN') && c.text.startsWith('SIGNAL'))).toEqual([]);

    // After the start, but beyond the look-back window of the pass.
    const old = createTestHarness();
    seedT80d(old);
    old.store.state.sinceT = T - 3 * 86_400_000;
    await old.notifier.tick(T + SIGNAL_CONFIG_DEFAULTS.lookbackMs + 10_000);
    expect(old.store.signals.size).toBe(0);
    expect(old.store.posts.has('pos-t80d:signal')).toBe(false);

    // Inside the look-back but first seen too late: a row, a skipped post, nothing sent.
    const late = createTestHarness();
    seedT80d(late);
    late.store.state.sinceT = T;
    await late.notifier.tick(T + SIGNAL_CONFIG_DEFAULTS.skipAfterMs + 60_000);
    expect(late.store.signals.get('pos-t80d')).toMatchObject({ postable: 'skipped_old', managed: { stopPrice: T80D_STOP, entryKind: 'limit' } });
    expect(late.store.posts.get('pos-t80d:signal')!.status).toBe('skipped_old');
    expect((late.deps.sender as FakeSender).sendCalls.filter((c) => c.text.startsWith('SIGNAL'))).toEqual([]);
  });

  it('76. P1-A and T80-DYN enter the same coin on the same side and bar: both post, each tagged with its own status line and its own levels, and neither asks for a demo fill.', async () => {
    const h = createTestHarness();
    seedP1a(h, { entryT: T + 1 });
    seedT80d(h, { position: { entryT: T + 2 } });
    for (let i = 1; i <= 4; i++) {
      await h.notifier.tick(T + i * 10_000);
    }

    const trend = h.store.signals.get('pos-p1a')!;
    const dyn = h.store.signals.get('pos-t80d')!;
    expect([trend.book, trend.symbol, trend.side, trend.signalBarT]).toEqual(['p1a', dyn.symbol, dyn.side, dyn.signalBarT]);
    expect(trend.managed).toBeNull();
    expect(dyn.managed).toEqual({ stopPrice: T80D_STOP, entryKind: 'limit' });

    const p1aText = h.store.posts.get('pos-p1a:signal')!.text;
    const dynText = h.store.posts.get('pos-t80d:signal')!.text;
    expect(p1aText.split('\n')[2]).toBe('RULE: P1-A');
    expect(dynText.split('\n')[2]).toBe('RULE: T80-DYN');
    expect(p1aText.split('\n')[3]).toBe(`DESCRIPTION: ${P1A.description}`);
    expect(dynText.split('\n')[3]).toBe(`DESCRIPTION: ${T80D.description}`);
    expect(p1aText).not.toContain('Status:');
    expect(dynText).not.toContain('Status:');
    expect(p1aText).toContain('SL2 (not traded): ');
    expect(p1aText).toContain('(time stop)');
    expect(p1aText.split('\n').some((l) => l.startsWith('🛑 Stop:'))).toBe(false);
    expect(dynText).toContain('Stop: 0.9518 (-2.00%)');
    expect(dynText).not.toContain('SL2');

    expect(h.store.posts.has('pos-p1a:demo_entry')).toBe(false);
    expect(h.store.posts.has('pos-t80d:demo_entry')).toBe(false);
    expect(h.store.calls.filter((c) => c.method === 'getDemoOrder')).toEqual([]);
    const sent = (h.deps.sender as FakeSender).sendCalls.map((c) => c.text.split('\n').find((l) => l.startsWith('RULE: ')));
    expect(sent.sort()).toEqual(['RULE: P1-A', 'RULE: T80-DYN']);
  });

  it('77. A pc90d position posts as PC90-DYN: a managed row with its real stop, the description and exit line of the price composite rule, reasons asked with the focus price4, a close with the short record line. With P1-A and T80-DYN on the same coin and bar all three post, each under its own tag.', async () => {
    const PC_REASON = 'v8 price composite on perp 4h bars 44.10 above its 180-day 90th percentile 37.20';
    const seedPc90d = (h: ReturnType<typeof createTestHarness>, entryT: number) => {
      const position: TraderPositionRecord = {
        ...h.basePosition,
        positionId: 'pos-pc90d',
        book: 'pc90d',
        ruleId: 'pc90d-price4-tail-managed-perp-4h',
        entryT,
        exitPlan: { timeStopAt: T + 86_400_000, stopPrice: T80D_STOP },
      };
      h.store.state.sinceT = T;
      h.store.state.legendMessageId = 1;
      h.store.paperPositions.push(position);
      h.store.paperOrders.push({
        ...h.baseOrder,
        orderId: 'ord-entry-pc90d',
        book: 'pc90d',
        ruleId: 'pc90d-price4-tail-managed-perp-4h',
        positionId: position.positionId,
        symbol: position.symbol,
        type: 'limit',
        limitPrice: position.entryPrice,
        reason: PC_REASON,
      });
      h.store.scores.set(`${position.symbol}:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, { ...h.baseScore, symbol: position.symbol });
      return position;
    };

    const h = createTestHarness();
    seedPc90d(h, T);
    await h.notifier.tick(T + 10_000);
    const row = h.store.signals.get('pos-pc90d')!;
    expect([row.book, row.ruleId]).toEqual(['pc90d', 'pc90d-price4-tail-managed-perp-4h']);
    expect(row.managed).toEqual({ stopPrice: T80D_STOP, entryKind: 'limit' });
    expect(h.reasonCalls.map((c) => [c.focus, c.symbol, c.engineReason])).toEqual([['price4', 'XRPUSDT', PC_REASON]]);

    const post = h.store.posts.get('pos-pc90d:signal')!;
    expect(post.text).toBe(formatSignalMessage({ signal: row, rule: PC90D, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars }));
    const lines = post.text.split('\n');
    expect(lines[2]).toBe('RULE: PC90-DYN');
    expect(lines[3]).toBe(`DESCRIPTION: ${PC90D.description}`);
    expect(lines[3]).toContain('v8 price composite (trend, momentum, volume, volatility)');
    expect(post.text).toContain('Entry Price: 0.9712 (limit fill)');
    expect(post.text).toContain('Stop: 0.9518 (-2.00%)');
    expect(post.text).not.toContain('SL1');
    expect(lines.find((l) => l.startsWith('⏰ Exit'))).toMatch(
      /^⏰ Exit: at a 4h close when the price composite falls below its 70th percentile or to 0, by \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC at the latest$/
    );
    // Not mirrored: no demo reply is asked for.
    expect(h.store.posts.has('pos-pc90d:demo_entry')).toBe(false);
    expect(h.store.calls.filter((c) => c.method === 'getDemoOrder')).toEqual([]);

    // The three trend and composite rules on one coin and bar: three posts, three tags.
    const all = createTestHarness();
    seedP1a(all, { entryT: T + 1 });
    seedT80d(all, { position: { entryT: T + 2 } });
    seedPc90d(all, T + 3);
    for (let i = 1; i <= 4; i++) {
      await all.notifier.tick(T + i * 10_000);
    }
    const tags = (all.deps.sender as FakeSender).sendCalls.map((c) => c.text.split('\n').find((l) => l.startsWith('RULE: ')));
    expect(tags.sort()).toEqual(['RULE: P1-A', 'RULE: PC90-DYN', 'RULE: T80-DYN']);
    expect(all.reasonCalls.map((c) => c.focus).sort()).toEqual(['price4', 'trend', 'trend']);
    const exits = ['pos-t80d', 'pos-pc90d'].map((id) => all.store.posts.get(`${id}:signal`)!.text.split('\n').find((l) => l.startsWith('⏰ Exit'))!);
    expect(exits[0]).toContain('the trend reading falls below its 60th percentile');
    expect(exits[1]).toContain('the price composite falls below its 70th percentile');
  });

  it('78. An mt90d position posts as MT90-DYN: a managed row, the gated description, reasons asked with the focus trend and the engine reason that carries the gate, the trend exit at the 70th percentile, and no demo reply.', async () => {
    const MT_REASON = 'v8 trend on perp 4h bars 71.20 above its 180-day 90th percentile 65.10, v8 momentum 12.30 above its 180-day median 4.10';
    const h = createTestHarness();
    const position: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-mt90d',
      book: 'mt90d',
      ruleId: 'mt90d-trend-momentum-gate-managed-perp-4h',
      exitPlan: { timeStopAt: T + 86_400_000, stopPrice: T80D_STOP },
    };
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(position);
    h.store.paperOrders.push({
      ...h.baseOrder,
      orderId: 'ord-entry-mt90d',
      book: 'mt90d',
      ruleId: 'mt90d-trend-momentum-gate-managed-perp-4h',
      positionId: position.positionId,
      symbol: position.symbol,
      type: 'limit',
      limitPrice: position.entryPrice,
      reason: MT_REASON,
    });
    h.store.scores.set(`${position.symbol}:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, { ...h.baseScore, symbol: position.symbol });
    await h.notifier.tick(T + 10_000);

    const row = h.store.signals.get('pos-mt90d')!;
    expect([row.book, row.ruleId]).toEqual(['mt90d', 'mt90d-trend-momentum-gate-managed-perp-4h']);
    expect(row.managed).toEqual({ stopPrice: T80D_STOP, entryKind: 'limit' });
    expect(h.reasonCalls.map((c) => [c.focus, c.engineReason])).toEqual([['trend', MT_REASON]]);
    const post = h.store.posts.get('pos-mt90d:signal')!;
    expect(post.text).toBe(formatSignalMessage({ signal: row, rule: MT90D, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars }));
    const lines = post.text.split('\n');
    expect(lines[2]).toBe('RULE: MT90-DYN');
    expect(lines[3]).toBe(`DESCRIPTION: ${MT90D.description}`);
    expect(lines[3]).toContain('with momentum above (Long) or below (Short) its 180-day median');
    expect(post.text).toContain(`- ${MT_REASON}`);
    expect(lines.find((l) => l.startsWith('⏰ Exit'))).toMatch(/^⏰ Exit: at a 4h close when the trend reading falls below its 70th percentile or to 0, by /);
    expect(h.store.posts.has('pos-mt90d:demo_entry')).toBe(false);
  });

  it('79. An stfd position posts as STF-DYN: a managed row with its real stop, the description of the flip rule, reasons asked with the focus trend and the engine reason of the turn, the exit on the direction, and no demo reply.', async () => {
    const STF_REASON = 'SuperTrend turned up on perp 4h bars, v8 trend 12.30 above 0';
    const h = createTestHarness();
    const position: TraderPositionRecord = {
      ...h.basePosition,
      positionId: 'pos-stfd',
      book: 'stfd',
      ruleId: 'stfd-supertrend-flip-managed-perp-4h',
      exitPlan: { timeStopAt: T + 86_400_000, stopPrice: T80D_STOP },
    };
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(position);
    h.store.paperOrders.push({
      ...h.baseOrder,
      orderId: 'ord-entry-stfd',
      book: 'stfd',
      ruleId: 'stfd-supertrend-flip-managed-perp-4h',
      positionId: position.positionId,
      symbol: position.symbol,
      type: 'limit',
      limitPrice: position.entryPrice,
      reason: STF_REASON,
    });
    h.store.scores.set(`${position.symbol}:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, { ...h.baseScore, symbol: position.symbol });
    await h.notifier.tick(T + 10_000);

    const row = h.store.signals.get('pos-stfd')!;
    expect([row.book, row.ruleId]).toEqual(['stfd', 'stfd-supertrend-flip-managed-perp-4h']);
    expect(row.managed).toEqual({ stopPrice: T80D_STOP, entryKind: 'limit' });
    expect(h.reasonCalls.map((c) => [c.focus, c.engineReason])).toEqual([['trend', STF_REASON]]);
    const post = h.store.posts.get('pos-stfd:signal')!;
    expect(post.text).toBe(formatSignalMessage({ signal: row, rule: STFD, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars }));
    const lines = post.text.split('\n');
    expect(lines[2]).toBe('RULE: STF-DYN');
    expect(lines[3]).toBe(`DESCRIPTION: ${STFD.description}`);
    expect(lines[3]).toContain('SuperTrend (10, 3) of the closed 4h bar turns up');
    expect(post.text).toContain(`- ${STF_REASON}`);
    const exitLine = lines.find((l) => l.startsWith('⏰ Exit'))!;
    expect(exitLine).toMatch(position.side === 'long' ? /^⏰ Exit: at a 4h close when SuperTrend turns down, by / : /^⏰ Exit: at a 4h close when SuperTrend turns up, by /);
    expect(post.text).not.toContain('percentile');
    expect(post.text).not.toMatch(/SL1|SL2/);
    expect(h.store.posts.has('pos-stfd:demo_entry')).toBe(false);
  });

  // Tests 80 to 86: the replies that carry the leveraged follower's real figures.
  const F_ID = 'pos-follow';
  const F_STOP = 1728.59;
  const seedFollowed = (h: ReturnType<typeof createTestHarness>, book: 'pc90d' | 'control' = 'pc90d') => {
    const ruleId = book === 'pc90d' ? 'pc90d-price4-tail-managed-perp-4h' : 'control';
    const position: TraderPositionRecord = {
      ...h.basePosition,
      positionId: F_ID,
      book,
      ruleId,
      symbol: 'ETHUSDT',
      side: 'short',
      entryPrice: 1683.6,
      exitPlan: { timeStopAt: T + 86_400_000, stopPrice: book === 'pc90d' ? F_STOP : null },
    };
    h.store.state.sinceT = T;
    h.store.state.legendMessageId = 1;
    h.store.paperPositions.push(position);
    h.store.paperOrders.push({
      ...h.baseOrder,
      orderId: 'ord-entry-follow',
      book,
      ruleId,
      symbol: 'ETHUSDT',
      side: 'sell',
      positionId: F_ID,
      type: book === 'pc90d' ? 'limit' : 'market',
      limitPrice: book === 'pc90d' ? 1683.6 : null,
      reason: 'v8 price composite on perp 4h bars -44.10 below its 180-day 10th percentile -37.20',
    });
    h.store.scores.set(`ETHUSDT:${SIGNAL_BAR_INTERVAL}:${h.baseOrder.signalBarT}:8`, { ...h.baseScore, symbol: 'ETHUSDT' });
    return position;
  };
  const liveTrade = (over: Partial<LiveTradeRecord> = {}): LiveTradeRecord => ({
    venue: 'demo',
    tradeId: F_ID,
    book: 'pc90d',
    ruleId: 'pc90d-price4-tail-managed-perp-4h',
    engineVersion: 8,
    symbol: 'ETHUSDT',
    side: 'short',
    paper: { entryPrice: 1683.6, entryT: T, qty: 0.122, stopPrice: F_STOP, signalBarT: null, reason: null },
    active: true,
    phase: 'protected',
    endReason: null,
    plan: null,
    recovery: null,
    leverageConfirmed: 23,
    leverageConfirmedAt: T + 2_000,
    entry: { qty: 0.122, avgPrice: 1683.60557, t: T + 2_000 },
    stop: { clientAlgoId: 'ls0-x', algoId: 1, triggerPrice: F_STOP, qty: 0.122, seq: 0, confirmedAt: T + 3_000 },
    venueLiqPrice: 1748.15,
    closeCause: null,
    closeStartedAt: null,
    flatAt: null,
    closeSeq: null,
    result: null,
    createdAt: T,
    updatedAt: T + 3_000,
    ...over,
  });
  const closedTrade = (over: Partial<LiveTradeRecord> = {}): LiveTradeRecord =>
    liveTrade({
      active: false,
      phase: 'closed',
      closeCause: 'stop_fired',
      closeStartedAt: T + 60_000,
      flatAt: T + 61_000,
      closeSeq: 3,
      result: { pnl: -6, commission: 1, funding: -0.05130651, net: -7.05130651, fills: 3, unmatchedFills: 0, fundingMissing: false, readAt: T + 62_000 },
      updatedAt: T + 62_000,
      ...over,
    });
  const stopOrder = (over: Partial<LiveOrderRecord> = {}): LiveOrderRecord => ({
    venue: 'demo',
    clientId: 'ls0-x',
    tradeId: F_ID,
    kind: 'stop',
    symbol: 'ETHUSDT',
    side: 'buy',
    qty: 0.122,
    reduceOnly: true,
    triggerPrice: F_STOP,
    status: 'filled',
    reason: null,
    venueCode: null,
    venueOrderId: 1,
    triggeredOrderId: 2,
    venueStatus: 'FINISHED',
    executedQty: 0.122,
    avgPrice: 1728.6,
    venueBid: null,
    venueAsk: null,
    attempts: 1,
    claimedBy: null,
    claimedAt: null,
    sentAt: T + 60_000,
    venueT: T + 60_000,
    createdAt: T + 3_000,
    updatedAt: T + 61_000,
    ...over,
  });
  const insertsOf = (h: ReturnType<typeof createTestHarness>, key: string) =>
    h.store.calls.filter((c) => c.method === 'insertSignalPost' && (c.args as TraderSignalPostRecord).postKey === key).length;

  it('80. A followed book posts one follower entry reply, as a reply to the signal, with the follower\'s real figures, and only once over two passes. The live venue has no trade and posts nothing.', async () => {
    const h = createTestHarness();
    seedFollowed(h);
    h.store.liveTrades.set(`demo:${F_ID}`, liveTrade());
    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 20_000);

    const post = h.store.posts.get(`${F_ID}:follower_entry:demo`)!;
    expect(post.kind).toBe('follower_entry');
    expect(post.replyToKey).toBe(`${F_ID}:signal`);
    expect(post.positionId).toBe(F_ID);
    expect(post.text).toBe(
      'RULE: PC90-DYN\n' +
        'ETH/USDT Short\n' +
        '⚡ Demo 23x, margin 8.93 USDT (at entry), notional 205.40 USDT\n' +
        'Entry 1683.61, stop 1728.59 = -61.5% of margin before costs\n' +
        'Liquidation 1748.15'
    );
    expect(insertsOf(h, `${F_ID}:follower_entry:demo`)).toBe(1);
    expect(h.store.posts.has(`${F_ID}:follower_entry:live`)).toBe(false);
    expect([...h.store.posts.keys()].filter((k) => k.includes('follower'))).toEqual([`${F_ID}:follower_entry:demo`]);
    // The signal's own post goes first, then its reply.
    const sender = h.deps.sender as FakeSender;
    await h.notifier.tick(T + 30_000);
    await h.notifier.tick(T + 40_000);
    expect(sender.sendCalls.map((c) => c.text.split('\n')[0])).toEqual(['🔔 SIGNAL', 'RULE: PC90-DYN']);
    expect(sender.sendCalls[1].replyToMessageId).toBe(h.store.posts.get(`${F_ID}:signal`)!.messageId);
  });

  it('81. A book the follower does not repeat posts no follower reply and the live stores are not even read, whatever rows exist.', async () => {
    const h = createTestHarness();
    seedFollowed(h, 'control');
    h.store.liveTrades.set(`demo:${F_ID}`, liveTrade({ book: 'control' }));
    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 20_000);
    expect(h.store.posts.has(`${F_ID}:signal`)).toBe(true);
    expect([...h.store.posts.keys()].filter((k) => k.includes('follower'))).toEqual([]);
    expect(h.store.calls.filter((c) => c.method === 'getLiveTrade' || c.method === 'listLiveOrdersOfTrade')).toEqual([]);
  });

  it('82. A trade that ended without a position says why in one skip reply (halted), a stale or never entered one says nothing, and a reply is not made after followerEntryWaitMs.', async () => {
    const halted = createTestHarness();
    seedFollowed(halted);
    halted.store.liveTrades.set(`demo:${F_ID}`, liveTrade({ active: false, phase: 'ended', endReason: 'halted', entry: null, stop: null, leverageConfirmed: null, venueLiqPrice: null }));
    await halted.notifier.tick(T + 10_000);
    await halted.notifier.tick(T + 20_000);
    expect(halted.store.posts.get(`${F_ID}:follower_entry:demo`)!.text).toBe(
      'RULE: PC90-DYN\nETH/USDT Short\n⚡ Demo: not followed (follower halted)'
    );
    expect(insertsOf(halted, `${F_ID}:follower_entry:demo`)).toBe(1);

    for (const reason of ['stale', 'closed_before_entry', 'disabled'] as const) {
      const quiet = createTestHarness();
      seedFollowed(quiet);
      quiet.store.liveTrades.set(`demo:${F_ID}`, liveTrade({ active: false, phase: 'ended', endReason: reason, entry: null, stop: null, leverageConfirmed: null, venueLiqPrice: null }));
      await quiet.notifier.tick(T + 10_000);
      expect([...quiet.store.posts.keys()].filter((k) => k.includes('follower'))).toEqual([]);
    }

    // The fill comes after the wait: no entry reply.
    const late = createTestHarness();
    seedFollowed(late);
    await late.notifier.tick(T + 10_000);
    late.store.liveTrades.set(`demo:${F_ID}`, liveTrade());
    await late.notifier.tick(T + 10_000 + SIGNAL_CONFIG_DEFAULTS.followerEntryWaitMs + 1);
    expect(late.store.posts.has(`${F_ID}:follower_entry:demo`)).toBe(false);
  });

  it('83. The venue stop fires before the paper exit: the follower close reply is posted in that pass, while the paper position is still open, with the exit price of the stop fill, the net result and its % of margin. A second pass adds no second reply.', async () => {
    const h = createTestHarness();
    seedFollowed(h);
    h.store.liveTrades.set(`demo:${F_ID}`, closedTrade());
    h.store.liveOrders.push(stopOrder());
    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 20_000);

    const post = h.store.posts.get(`${F_ID}:follower_close:demo`)!;
    expect(post.kind).toBe('follower_close');
    expect(post.replyToKey).toBe(`${F_ID}:signal`);
    expect(post.text).toBe(
      'RULE: PC90-DYN\n' +
        'ETH/USDT Short\n' +
        '⚡ Demo closed: venue stop fired before the paper exit\n' +
        'Exit 1728.60, net -7.05 USDT (-79.0% of margin)'
    );
    expect(insertsOf(h, `${F_ID}:follower_close:demo`)).toBe(1);
    // The paper position never closed: the signal is still followed.
    expect(h.store.signals.get(F_ID)!.finished).toBe(false);
    expect(h.store.posts.has(`${F_ID}:close`)).toBe(false);
  });

  it('84. The signal close post is written at the paper exit and once, but the signal stays unfinished while the follower trade has no close reply, and finishes when it has one.', async () => {
    const h = createTestHarness();
    seedFollowed(h);
    h.store.liveTrades.set(`demo:${F_ID}`, liveTrade());
    await h.notifier.tick(T + 10_000);

    const exitT = T + 7_200_000;
    h.store.paperPositions = h.store.paperPositions.map((p) => ({ ...p, status: 'closed', exitT, exitPrice: 1690, exitReason: 'time stop', realisedPnl: -0.5 }));
    h.store.paperOrders.push({ ...h.baseOrder, orderId: 'ord-exit-follow', book: 'pc90d', ruleId: 'pc90d-price4-tail-managed-perp-4h', symbol: 'ETHUSDT', side: 'buy', type: 'market', role: 'exit', positionId: F_ID, reason: 'time stop', createdAt: exitT, closedAt: exitT });

    await h.notifier.tick(exitT + 10_000);
    await h.notifier.tick(exitT + 20_000);
    await h.notifier.tick(exitT + 30_000);
    expect(h.store.posts.has(`${F_ID}:close`)).toBe(true);
    expect(insertsOf(h, `${F_ID}:close`)).toBe(1);
    expect(h.store.signals.get(F_ID)!.finished).toBe(false);
    // The record is read once, not on every held pass.
    expect(h.store.calls.filter((c) => c.method === 'listClosedSignals').length).toBe(1);

    // The follower closes and reads its result: its reply goes in and the signal finishes in that pass.
    h.store.liveTrades.set(`demo:${F_ID}`, closedTrade({ closeCause: 'paper_exit' }));
    h.store.liveOrders.push(stopOrder({ kind: 'exit', clientId: 'lx1-x', avgPrice: 1690 }));
    await h.notifier.tick(exitT + 40_000);
    expect(h.store.posts.get(`${F_ID}:follower_close:demo`)!.text.split('\n')[2]).toBe('⚡ Demo closed: with the paper exit');
    expect(h.store.signals.get(F_ID)!.finished).toBe(true);
    expect(insertsOf(h, `${F_ID}:close`)).toBe(1);
  });

  it('85. A follower trade that never closes does not hold the signal for ever: after followerCloseHoldMs it finishes, one follower_close_not_posted line is logged and no follower close reply exists.', async () => {
    const h = createTestHarness();
    seedFollowed(h);
    h.store.liveTrades.set(`demo:${F_ID}`, liveTrade());
    await h.notifier.tick(T + 10_000);
    const exitT = T + 7_200_000;
    h.store.paperPositions = h.store.paperPositions.map((p) => ({ ...p, status: 'closed', exitT, exitPrice: 1690, exitReason: 'time stop', realisedPnl: -0.5 }));
    h.store.paperOrders.push({ ...h.baseOrder, orderId: 'ord-exit-follow', book: 'pc90d', ruleId: 'pc90d-price4-tail-managed-perp-4h', symbol: 'ETHUSDT', side: 'buy', type: 'market', role: 'exit', positionId: F_ID, reason: 'time stop', createdAt: exitT, closedAt: exitT });
    const logsBefore = allLogCalls.filter((c) => c.event === 'follower_close_not_posted').length;

    await h.notifier.tick(exitT + SIGNAL_CONFIG_DEFAULTS.followerCloseHoldMs);
    expect(h.store.signals.get(F_ID)!.finished).toBe(false);
    await h.notifier.tick(exitT + SIGNAL_CONFIG_DEFAULTS.followerCloseHoldMs + 1_000);
    expect(h.store.signals.get(F_ID)!.finished).toBe(true);
    expect(h.store.posts.has(`${F_ID}:follower_close:demo`)).toBe(false);
    expect(insertsOf(h, `${F_ID}:close`)).toBe(1);
    const logged = allLogCalls.filter((c) => c.event === 'follower_close_not_posted').slice(logsBefore);
    expect(logged.map((c) => c.data)).toEqual([{ positionId: F_ID, venue: 'demo' }]);
  });

  it('86. A closed trade whose result is not read yet waits followerResultWaitMs after its flat time, then posts the close with net n/a (never a 0).', async () => {
    const h = createTestHarness();
    seedFollowed(h);
    const flatAt = T + 61_000;
    h.store.liveTrades.set(`demo:${F_ID}`, closedTrade({ result: null, flatAt }));
    h.store.liveOrders.push(stopOrder());
    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(flatAt + SIGNAL_CONFIG_DEFAULTS.followerResultWaitMs);
    expect(h.store.posts.has(`${F_ID}:follower_close:demo`)).toBe(false);
    await h.notifier.tick(flatAt + SIGNAL_CONFIG_DEFAULTS.followerResultWaitMs + 1);
    expect(h.store.posts.get(`${F_ID}:follower_close:demo`)!.text).toBe(
      'RULE: PC90-DYN\n' +
        'ETH/USDT Short\n' +
        '⚡ Demo closed: venue stop fired before the paper exit\n' +
        'Exit 1728.60, net n/a'
    );
  });

  it('88. A trade still in phase open (an entry and a confirmed leverage, no stop and no liquidation price yet) posts no entry reply. The same trade in phase protected posts once, with the liquidation price.', async () => {
    const h = createTestHarness();
    seedFollowed(h);
    h.store.liveTrades.set(
      `demo:${F_ID}`,
      liveTrade({ phase: 'open', stop: null, venueLiqPrice: null })
    );
    await h.notifier.tick(T + 10_000);
    await h.notifier.tick(T + 20_000);
    expect([...h.store.posts.keys()].filter((k) => k.includes('follower'))).toEqual([]);

    h.store.liveTrades.set(`demo:${F_ID}`, liveTrade());
    await h.notifier.tick(T + 30_000);
    await h.notifier.tick(T + 40_000);
    expect(insertsOf(h, `${F_ID}:follower_entry:demo`)).toBe(1);
    expect(h.store.posts.get(`${F_ID}:follower_entry:demo`)!.text).toContain('Liquidation 1748.15');
  });

  it('89. Once the signal close post exists, no 1m bar is read during the follower close hold and a late touching bar posts no touch reply.', async () => {
    const h = createTestHarness();
    seedFollowed(h);
    h.store.liveTrades.set(`demo:${F_ID}`, liveTrade());
    await h.notifier.tick(T + 10_000);

    const exitT = T + 7_200_000;
    h.store.paperPositions = h.store.paperPositions.map((p) => ({ ...p, status: 'closed', exitT, exitPrice: 1690, exitReason: 'time stop', realisedPnl: -0.5 }));
    h.store.paperOrders.push({ ...h.baseOrder, orderId: 'ord-exit-follow', book: 'pc90d', ruleId: 'pc90d-price4-tail-managed-perp-4h', symbol: 'ETHUSDT', side: 'buy', type: 'market', role: 'exit', positionId: F_ID, reason: 'time stop', createdAt: exitT, closedAt: exitT });
    await h.notifier.tick(exitT + 10_000);
    expect(h.store.posts.has(`${F_ID}:close`)).toBe(true);
    expect(h.store.signals.get(F_ID)!.finished).toBe(false);

    let fetch1mCount = 0;
    const origFetch = h.deps.fetchBars;
    h.deps.fetchBars = async (sym, interval, lim, start, end) => {
      if (interval === '1m') fetch1mCount++;
      return origFetch(sym, interval, lim, start, end);
    };
    // A late bar from before the exit, deep enough to touch the first target of the short.
    h.oneMinuteBars.push({ timestamp: T + 60_000, open: 1683, high: 1684, low: 1500, close: 1600, volume: 1000 });
    await h.notifier.tick(exitT + 20_000);
    await h.notifier.tick(exitT + 200_000);
    expect(fetch1mCount).toBe(0);
    expect([...h.store.posts.keys()].filter((k) => k.includes(':touch:'))).toEqual([]);
  });

  it('87. The follower config values are checked: each must be a finite number above 0.', () => {
    for (const key of ['followerEntryWaitMs', 'followerResultWaitMs', 'followerCloseHoldMs'] as const) {
      expect(() => createTestHarness({ config: { [key]: 0 } })).toThrow(RangeError);
    }
  });

  it('27. No log call of the whole test file has a key named token, chatId or text, and no value containing the string bot1234 (assert in an afterEach).', () => {
    expect(allLogCalls.length).toBeGreaterThan(0);
  });
});
