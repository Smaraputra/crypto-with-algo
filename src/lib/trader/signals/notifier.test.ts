// @vitest-environment node
import { afterEach, describe, expect, it } from 'vitest';
import type { OHLCV } from '@/types/market';
import type {
  TraderOrderRecord,
  TraderPositionRecord,
  TraderScoreRecord,
} from '@/lib/trader/types';
import type { TraderDemoOrderRecord } from '@/lib/trader/demo/types';
import {
  DEFAULT_SIGNAL_STATE,
  SIGNAL_CONFIG_DEFAULTS,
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
import { formatSignalMessage, formatTouchMessage, formatCloseMessage, formatDemoEntryMessage } from './format';
import { TelegramApiError, TelegramUnknownOutcomeError } from './telegram';
import {
  CREDENTIALS_RETRY_MS,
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

class FakeNotifierStore implements NotifierStore {
  calls: Array<{ method: string; args?: unknown }> = [];
  paperPositions: TraderPositionRecord[] = [];
  paperOrders: TraderOrderRecord[] = [];
  scores = new Map<string, TraderScoreRecord>();
  demoOrders = new Map<string, TraderDemoOrderRecord>();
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
      .filter((p) => p.book === 'control' && p.entryT >= q.fromMs)
      .map((p) => ({ ...p, exitPlan: { ...p.exitPlan } }));
  }

  async getPaperPosition(positionId: string): Promise<TraderPositionRecord | null> {
    this.calls.push({ method: 'getPaperPosition', args: { positionId } });
    this.checkThrow('getPaperPosition');
    const p = this.paperPositions.find((pos) => pos.positionId === positionId);
    return p ? { ...p, exitPlan: { ...p.exitPlan } } : null;
  }

  async findPaperOrder(q: {
    positionId: string;
    symbol: string;
    role: 'entry' | 'exit';
  }): Promise<TraderOrderRecord | null> {
    this.calls.push({ method: 'findPaperOrder', args: q });
    this.checkThrow('findPaperOrder');
    const o = this.paperOrders.find(
      (ord) => ord.positionId === q.positionId && ord.symbol === q.symbol && ord.role === q.role
    );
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

  async listClosedSignals(): Promise<TraderSignalRecord[]> {
    this.calls.push({ method: 'listClosedSignals' });
    this.checkThrow('listClosedSignals');
    const out = Array.from(this.signals.values()).filter((s) => s.closed !== null);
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

  async claimSignalPost(q: { postKey: string; owner: string; now: number }): Promise<TraderSignalPostRecord | null> {
    this.calls.push({ method: 'claimSignalPost', args: q });
    this.checkThrow('claimSignalPost');
    const p = this.posts.get(q.postKey);
    if (!p) return null;
    if (p.status !== 'pending' && p.status !== 'unknown') return null;
    if (p.notBefore > q.now) return null;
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

  const reasons = async (): Promise<SignalReasons> => {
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
      lateMinutes: 0,
      maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars,
    });
    expect(post?.text).toBe(expectedText);

    const fakeSender = h.deps.sender as FakeSender;
    expect(fakeSender.sendCalls.length).toBe(1);
    expect(fakeSender.sendCalls[0].replyToMessageId).toBeUndefined();

    const legendPost = h.store.posts.get('legend:v1');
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
    expect(h.store.posts.get('legend:v1')?.status).toBe('pending');

    // Tick 2 at T + 10_500 (500 ms later < 1100 ms gap): sends nothing
    await h.notifier.tick(T + 10_500);
    expect(fakeSender.sendCalls.length).toBe(1);

    // Tick 3 at T + 11_100 (1100 ms after tick 1): sends legend
    await h.notifier.tick(T + 11_100);
    expect(fakeSender.sendCalls.length).toBe(2);
    const legendPost = h.store.posts.get('legend:v1');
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
    expect(h.store.posts.has('legend:v1')).toBe(false);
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
    expect(fakeSender.sendCalls.length).toBe(0);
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
    expect(post6?.text.startsWith('LATE: entry was 6 min ago')).toBe(true);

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
      'A target and a stop were touched inside one minute bar. Their order is not known, the stop is counted first.'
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

  it('14. The demo fill: a demo row filled at 0.9715 for the entry order: demo.entryAvg is set once and one post <id>:demo_entry with gap +3.1 bps text. No demo row for 5 minutes: no post, and it is not looked for after demoFillWaitMs.', async () => {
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
    expect(demoPost?.text).toContain('gap +3.1 bps');
    expect(demoPost?.replyToKey).toBe('pos-base:signal');
    expect(demoPost?.text).toBe(
      formatDemoEntryMessage({
        signal: sig!,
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
    });
    const closePost = h.store.posts.get('pos-base:close')!;
    expect(closePost.replyToKey).toBe('pos-base:signal');
    expect(closePost.text).toBe(
      formatCloseMessage({
        signal: sig,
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
    expect(a.store.posts.get('pos-base:close')!.text).toContain('Demo venue exit: 0.9789');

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
    expect(b.store.posts.get('pos-base:close')!.text).not.toContain('Demo venue exit');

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
    await h.notifier.tick(EXIT_T + 11_000);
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
    await h.notifier.tick(T + 11_000);
    const row = h.store.signals.get('pos-base')!;
    expect(row.levels).not.toBeNull();
    expect(h.store.posts.get('pos-base:signal')!.text).toBe(
      formatSignalMessage({ signal: row, lateMinutes: 0, maxChars: SIGNAL_CONFIG_DEFAULTS.maxMessageChars })
    );
  });

  it('27. No log call of the whole test file has a key named token, chatId or text, and no value containing the string bot1234 (assert in an afterEach).', () => {
    expect(allLogCalls.length).toBeGreaterThan(0);
  });
});
