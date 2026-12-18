/**
 * The in-memory engine store and the standard engine setup shared by the trader engine tests
 * (`engine.test.ts`, `engine-golden.test.ts`). Moved out of `engine.test.ts` unchanged.
 */
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import { DuplicateRecordError } from '@/lib/trader/store';
import { PaperBroker } from '@/lib/trader/paper-broker';
import { CONTROL_RULE } from '@/lib/trader/rules';
import {
  DEFAULT_ENGINE_STATE,
  type OrderStatus,
  type PositionStatus,
  type TraderAccountRecord,
  type TraderAuditRecord,
  type TraderBook,
  type TraderEngineState,
  type TraderFillRecord,
  type TraderFundingRecord,
  type TraderOrderRecord,
  type TraderPositionRecord,
  type TraderReadingRecord,
  type TraderScoreRecord,
  type TraderStatePatch,
  TraderExitPlan,
} from '@/lib/trader/types';
import type { EngineConfig, EngineDeps, EngineStore } from '@/lib/trader/engine';
import type { FundingRow } from '@/lib/trader/funding';
import type { PerpScoreOutcome } from '@/lib/trader/perp-score';
import type { MarkQuote } from '@/lib/trader/engine-account';

export class FakeEngineStore implements EngineStore {
  state: TraderEngineState = { ...DEFAULT_ENGINE_STATE };
  positions: TraderPositionRecord[] = [];
  orders: TraderOrderRecord[] = [];
  fills: TraderFillRecord[] = [];
  audit: TraderAuditRecord[] = [];
  funding: TraderFundingRecord[] = [];
  scores: TraderScoreRecord[] = [];
  readings: TraderReadingRecord[] = [];
  accounts = new Map<TraderBook, TraderAccountRecord>();
  patchAccountDayCalls: Array<{ book: TraderBook; patch: Record<string, unknown> }> = [];
  closePositionCalls: Array<{ positionId: string; patch: Record<string, unknown> }> = [];
  callHistory: Array<{ method: string; args?: unknown }> = [];

  throwOnGetEngineState = false;
  throwOnListPositionsBook: TraderBook | null = null;
  throwOnInsertOrder = false;

  private rejectRules = new Map<string, { once: boolean; error: Error }>();
  private methodCallCounts = new Map<string, number>();
  private nthCallRejections = new Map<string, { n: number; error: Error }>();
  rejectOnceOnPatchStateField: string | null = null;
  rejectOnAppendAuditKind: string | null = null;
  rejectOnInsertScoreSymbol: string | null = null;
  rejectOnListReadingWindowSymbol: string | null = null;

  rejectOnce(method: string, error: Error = new Error(`simulated failure on ${method}`)): void {
    this.rejectRules.set(method, { once: true, error });
  }

  rejectAlways(method: string, error: Error = new Error(`simulated failure on ${method}`)): void {
    this.rejectRules.set(method, { once: false, error });
  }

  rejectOnNthCall(method: string, n: number, error: Error = new Error(`simulated failure on call ${n} of ${method}`)): void {
    this.nthCallRejections.set(method, { n, error });
  }

  clearFailures(): void {
    this.rejectRules.clear();
    this.methodCallCounts.clear();
    this.nthCallRejections.clear();
    this.callHistory = [];
    this.rejectOnceOnPatchStateField = null;
    this.rejectOnAppendAuditKind = null;
    this.rejectOnInsertScoreSymbol = null;
    this.rejectOnListReadingWindowSymbol = null;
    this.throwOnGetEngineState = false;
    this.throwOnListPositionsBook = null;
    this.throwOnInsertOrder = false;
  }

  private checkFailure(method: string, args?: unknown): void {
    this.callHistory.push({ method, args });
    const count = (this.methodCallCounts.get(method) ?? 0) + 1;
    this.methodCallCounts.set(method, count);

    const nth = this.nthCallRejections.get(method);
    if (nth && nth.n === count) {
      throw nth.error;
    }

    const rule = this.rejectRules.get(method);
    if (rule) {
      if (rule.once) {
        this.rejectRules.delete(method);
      }
      throw rule.error;
    }
  }

  async acquireEngineLease(args: { owner: string; now: number; staleMs: number }): Promise<boolean> {
    this.checkFailure('acquireEngineLease', args);
    const { owner, now, staleMs } = args;
    if (typeof owner !== 'string' || !/^[A-Za-z0-9-]{8,64}$/.test(owner)) {
      throw new RangeError('owner must match /^[A-Za-z0-9-]{8,64}$/');
    }
    if (typeof now !== 'number' || !Number.isFinite(now)) {
      throw new RangeError('now must be a finite number');
    }
    if (typeof staleMs !== 'number' || !Number.isFinite(staleMs) || staleMs <= 0) {
      throw new RangeError('staleMs must be a finite number > 0');
    }

    const { leaseOwner, leaseAt, heartbeatAt } = this.state;
    const isOwner = leaseOwner === owner;
    const leaseStaleOrNull = leaseOwner === null || leaseOwner === undefined || leaseAt === null || (now - leaseAt > staleMs);
    const heartbeatStaleOrNull = heartbeatAt === null || heartbeatAt === undefined || (now - heartbeatAt > staleMs);
    const canTakeover = leaseStaleOrNull && heartbeatStaleOrNull;

    if (isOwner || canTakeover) {
      this.state.leaseOwner = owner;
      this.state.leaseAt = now;
      return true;
    }
    return false;
  }

  async renewEngineLease(args: { owner: string; now: number; engineVersion: number }): Promise<boolean> {
    this.checkFailure('renewEngineLease', args);
    const { owner, now, engineVersion } = args;
    if (typeof owner !== 'string' || !/^[A-Za-z0-9-]{8,64}$/.test(owner)) {
      throw new RangeError('owner must match /^[A-Za-z0-9-]{8,64}$/');
    }
    if (typeof now !== 'number' || !Number.isFinite(now)) {
      throw new RangeError('now must be a finite number');
    }
    if (typeof engineVersion !== 'number' || !Number.isFinite(engineVersion) || engineVersion <= 0) {
      throw new RangeError('engineVersion must be a positive finite number');
    }

    if (this.state.leaseOwner !== owner) {
      return false;
    }
    this.state.heartbeatAt = now;
    this.state.leaseAt = now;
    this.state.engineVersion = engineVersion;
    return true;
  }

  async releaseEngineLease(args: { owner: string; heartbeatAt: number | null }): Promise<boolean> {
    this.checkFailure('releaseEngineLease', args);
    const { owner, heartbeatAt } = args;
    if (typeof owner !== 'string' || !/^[A-Za-z0-9-]{8,64}$/.test(owner)) {
      throw new RangeError('owner must match /^[A-Za-z0-9-]{8,64}$/');
    }
    if (heartbeatAt !== null && (typeof heartbeatAt !== 'number' || !Number.isFinite(heartbeatAt))) {
      throw new RangeError('heartbeatAt must be null or a finite number');
    }
    if (this.state.leaseOwner === owner && this.state.heartbeatAt === heartbeatAt) {
      this.state.leaseOwner = null;
      this.state.leaseAt = null;
      this.state.heartbeatAt = null;
      return true;
    }
    return false;
  }

  async getEngineState(): Promise<TraderEngineState> {
    this.checkFailure('getEngineState');
    if (this.throwOnGetEngineState) {
      throw new Error('database failure on getEngineState');
    }
    return { ...this.state };
  }

  async patchEngineState(patch: TraderStatePatch): Promise<TraderEngineState> {
    this.checkFailure('patchEngineState', patch);

    if (patch === null || typeof patch !== 'object' || Array.isArray(patch)) {
      throw new TypeError('engine state patch must be an object');
    }

    const allowed = new Set([
      'paused',
      'killed',
      'changedBy',
      'changedAt',
      'evaluateNowRequestedAt',
      'flattenRequestedAt',
      'flattenHandledAt',
      'lastEvaluatedBarT',
    ]);

    const booleanKeys = ['paused', 'killed'];
    const numberKeys = [
      'changedAt',
      'evaluateNowRequestedAt',
      'flattenRequestedAt',
      'flattenHandledAt',
      'lastEvaluatedBarT',
    ];

    const record = patch as Record<string, unknown>;
    for (const key of Object.keys(record)) {
      if (!allowed.has(key)) {
        throw new RangeError(`engine state patch has an unknown field ${JSON.stringify(key.slice(0, 40))}`);
      }
      const val = record[key];
      if (booleanKeys.includes(key)) {
        if (typeof val !== 'boolean') {
          throw new RangeError(`${key} must be a boolean`);
        }
      } else if (numberKeys.includes(key)) {
        if (val !== null && (typeof val !== 'number' || !Number.isFinite(val))) {
          throw new RangeError(`${key} must be null or a finite number`);
        }
      }
    }

    if (this.rejectOnceOnPatchStateField && this.rejectOnceOnPatchStateField in record) {
      this.rejectOnceOnPatchStateField = null;
      throw new Error('simulated failure on patchEngineState field');
    }

    this.state = { ...this.state, ...patch };
    return { ...this.state };
  }

  async listPositions(q: { book: TraderBook; status: PositionStatus; limit?: number }): Promise<TraderPositionRecord[]> {
    this.checkFailure('listPositions', q);
    if (this.throwOnListPositionsBook === q.book) {
      throw new Error(`database failure on listPositions for book ${q.book}`);
    }
    const filtered = this.positions.filter((p) => p.book === q.book && p.status === q.status);
    const limit = q.limit ?? 200;
    return filtered.slice(0, limit).map((p) => ({ ...p }));
  }

  async listOpenPositionBooks(): Promise<string[]> {
    this.checkFailure('listOpenPositionBooks');
    return [...new Set(this.positions.filter((p) => p.status === 'open').map((p) => p.book as string))].sort();
  }

  async listClosedPositions(q: { book: TraderBook; fromMs: number; toMs: number }): Promise<TraderPositionRecord[]> {
    this.checkFailure('listClosedPositions', q);
    return this.positions
      .filter((p) => p.book === q.book && p.status === 'closed' && p.exitT !== null && p.exitT >= q.fromMs && p.exitT < q.toMs)
      .sort((a, b) => (a.exitT ?? 0) - (b.exitT ?? 0))
      .map((p) => ({ ...p }));
  }

  async listOrders(q: { status: OrderStatus; limit?: number }): Promise<TraderOrderRecord[]> {
    this.checkFailure('listOrders', q);
    const filtered = this.orders.filter((o) => o.status === q.status);
    const limit = q.limit ?? 200;
    return filtered.slice(0, limit).map((o) => ({ ...o }));
  }

  async closeOrder(
    orderId: string,
    patch: { status: Exclude<OrderStatus, 'resting'>; closedAt: number; closeReason: string; positionId?: string }
  ): Promise<boolean> {
    this.checkFailure('closeOrder', { orderId, patch });
    const order = this.orders.find((o) => o.orderId === orderId);
    if (!order || order.status !== 'resting') {
      return false;
    }
    order.status = patch.status;
    order.closedAt = patch.closedAt;
    order.closeReason = patch.closeReason;
    if (patch.positionId !== undefined) {
      order.positionId = patch.positionId;
    }
    return true;
  }

  async initAccount(rec: TraderAccountRecord): Promise<TraderAccountRecord> {
    this.checkFailure('initAccount', rec);
    const existing = this.accounts.get(rec.book);
    if (existing) {
      return { ...existing };
    }
    const saved = { ...rec };
    this.accounts.set(rec.book, saved);
    return { ...saved };
  }

  async patchAccountDay(
    book: TraderBook,
    patch: { dayKey: string; equityAtDayStart: number; dayLowEquity: number; updatedAt: number }
  ): Promise<boolean> {
    this.checkFailure('patchAccountDay', { book, patch });
    const account = this.accounts.get(book);
    if (!account) {
      return false;
    }
    this.patchAccountDayCalls.push({ book, patch: { ...patch } });
    account.dayKey = patch.dayKey;
    account.equityAtDayStart = patch.equityAtDayStart;
    account.dayLowEquity = patch.dayLowEquity;
    account.updatedAt = patch.updatedAt;
    return true;
  }

  async sumRealised(book: TraderBook): Promise<{ realisedPnl: number; closed: number }> {
    this.checkFailure('sumRealised', { book });
    const closedPositions = this.positions.filter((p) => p.book === book && p.status === 'closed');
    const realisedPnl = closedPositions.reduce((acc, p) => acc + (p.realisedPnl ?? 0), 0);
    return { realisedPnl, closed: closedPositions.length };
  }

  async insertScore(rec: TraderScoreRecord): Promise<boolean> {
    this.checkFailure('insertScore', rec);
    if (this.rejectOnInsertScoreSymbol && rec.symbol === this.rejectOnInsertScoreSymbol) {
      throw new Error(`simulated failure on insertScore for ${rec.symbol}`);
    }
    if (typeof rec.score !== 'number' || !Number.isFinite(rec.score)) {
      throw new RangeError('score must be a finite number');
    }
    const exists = this.scores.some(
      (s) => s.symbol === rec.symbol && s.interval === rec.interval && s.barT === rec.barT && s.engineVersion === rec.engineVersion
    );
    if (exists) {
      return false;
    }
    this.scores.push({ ...rec });
    return true;
  }

  async getScore(key: { symbol: string; interval: string; barT: number; engineVersion: number }): Promise<TraderScoreRecord | null> {
    this.checkFailure('getScore', key);
    const score = this.scores.find(
      (s) => s.symbol === key.symbol && s.interval === key.interval && s.barT === key.barT && s.engineVersion === key.engineVersion
    );
    return score ? { ...score } : null;
  }

  async insertReading(rec: TraderReadingRecord): Promise<boolean> {
    this.checkFailure('insertReading', rec);
    if (typeof rec.value !== 'number' || !Number.isFinite(rec.value)) {
      throw new RangeError('value must be a finite number');
    }
    const exists = this.readings.some(
      (r) =>
        r.symbol === rec.symbol &&
        r.interval === rec.interval &&
        r.kind === rec.kind &&
        r.scorerVersion === rec.scorerVersion &&
        r.barT === rec.barT
    );
    if (exists) {
      return false;
    }
    this.readings.push({ ...rec });
    return true;
  }

  async getReading(key: {
    symbol: string;
    interval: string;
    kind: string;
    scorerVersion: number;
    barT: number;
  }): Promise<TraderReadingRecord | null> {
    this.checkFailure('getReading', key);
    const found = this.readings.find(
      (r) =>
        r.symbol === key.symbol &&
        r.interval === key.interval &&
        r.kind === key.kind &&
        r.scorerVersion === key.scorerVersion &&
        r.barT === key.barT
    );
    return found ? { ...found } : null;
  }

  async listReadingWindow(q: {
    symbol: string;
    interval: string;
    kind: string;
    scorerVersion: number;
    fromBarT: number;
    toBarT: number;
  }): Promise<Array<{ barT: number; value: number }>> {
    this.checkFailure('listReadingWindow', q);
    if (this.rejectOnListReadingWindowSymbol === q.symbol) {
      throw new Error(`simulated failure on listReadingWindow for ${q.symbol}`);
    }
    return this.readings
      .filter(
        (r) =>
          r.symbol === q.symbol &&
          r.interval === q.interval &&
          r.kind === q.kind &&
          r.scorerVersion === q.scorerVersion &&
          r.barT >= q.fromBarT &&
          r.barT <= q.toBarT
      )
      .sort((a, b) => a.barT - b.barT)
      .map((r) => ({ barT: r.barT, value: r.value }));
  }

  async setScoreSpot(
    key: { symbol: string; interval: string; barT: number; engineVersion: number },
    spotScore: number
  ): Promise<boolean> {
    this.checkFailure('setScoreSpot', { key, spotScore });
    const score = this.scores.find(
      (s) => s.symbol === key.symbol && s.interval === key.interval && s.barT === key.barT && s.engineVersion === key.engineVersion
    );
    if (!score) {
      return false;
    }
    score.spotScore = spotScore;
    return true;
  }

  async insertPosition(rec: TraderPositionRecord): Promise<void> {
    this.checkFailure('insertPosition', rec);
    const duplicate = this.positions.some((p) => p.book === rec.book && p.symbol === rec.symbol && p.status === 'open');
    if (duplicate) {
      throw new DuplicateRecordError('traderpositions', `${rec.book}:${rec.symbol}`);
    }
    this.positions.push({ ...rec });
  }

  async insertOrder(rec: TraderOrderRecord): Promise<void> {
    this.checkFailure('insertOrder', rec);
    if (this.throwOnInsertOrder) {
      throw new Error('store failure on insertOrder');
    }
    this.orders.push({ ...rec });
  }

  async insertFill(rec: TraderFillRecord): Promise<void> {
    this.checkFailure('insertFill', rec);
    this.fills.push({ ...rec });
  }

  async closePosition(
    positionId: string,
    patch: {
      exitPrice: number;
      exitT: number;
      exitReason: string;
      fees: number;
      funding: number;
      realisedPnl: number;
    }
  ): Promise<boolean> {
    this.checkFailure('closePosition', { positionId, patch });
    this.closePositionCalls.push({ positionId, patch: { ...patch } });
    const pos = this.positions.find((p) => p.positionId === positionId && p.status === 'open');
    if (!pos) {
      return false;
    }
    pos.status = 'closed';
    pos.exitPrice = patch.exitPrice;
    pos.exitT = patch.exitT;
    pos.exitReason = patch.exitReason;
    pos.fees = patch.fees;
    pos.funding = patch.funding;
    pos.realisedPnl = patch.realisedPnl;
    return true;
  }

  async sumFunding(positionId: string): Promise<number> {
    this.checkFailure('sumFunding', { positionId });
    return this.funding.filter((f) => f.positionId === positionId).reduce((acc, f) => acc + f.amount, 0);
  }

  async appendAudit(row: TraderAuditRecord): Promise<void> {
    this.checkFailure('appendAudit', row);
    if (this.rejectOnAppendAuditKind && row.kind === this.rejectOnAppendAuditKind) {
      throw new Error(`simulated failure on appendAudit for kind ${row.kind}`);
    }
    this.audit.push({ ...row });
  }

  async insertFunding(rec: TraderFundingRecord): Promise<boolean> {
    this.checkFailure('insertFunding', rec);
    if (typeof rec.amount !== 'number' || !Number.isFinite(rec.amount)) {
      throw new RangeError('amount must be a finite number');
    }
    const exists = this.funding.some((f) => f.positionId === rec.positionId && f.fundingTime === rec.fundingTime);
    if (exists) {
      return false;
    }
    this.funding.push({ ...rec });
    return true;
  }

  async updateOpenPosition(positionId: string, patch: { funding?: number; exitPlan?: TraderExitPlan }): Promise<boolean> {
    this.checkFailure('updateOpenPosition', { positionId, patch });
    const pos = this.positions.find((p) => p.positionId === positionId && p.status === 'open');
    if (!pos) {
      return false;
    }
    if (patch.funding !== undefined) {
      pos.funding = patch.funding;
    }
    // Engine version 8: a trailing book stores its moved stop and its trail, as the real store does.
    if (patch.exitPlan !== undefined) {
      pos.exitPlan = { ...patch.exitPlan };
    }
    return true;
  }

  async applyLateFunding(positionId: string, amount: number): Promise<boolean> {
    this.checkFailure('applyLateFunding', { positionId, amount });
    const pos = this.positions.find((p) => p.positionId === positionId && p.status === 'closed');
    if (!pos) {
      return false;
    }
    pos.funding += amount;
    pos.realisedPnl = (pos.realisedPnl ?? 0) - amount;
    return true;
  }
}

export function makeFilterMap(symbols: readonly string[]): Map<string, ParsedVenueFilter> {
  const map = new Map<string, ParsedVenueFilter>();
  for (const sym of symbols) {
    map.set(sym, {
      symbol: sym,
      status: 'TRADING',
      stepSize: 0.001,
      minQty: 0.001,
      minNotional: 5,
      tickSize: 0.1,
    });
  }
  return map;
}

export function makeTestSetup() {
  const store = new FakeEngineStore();
  const broker = new PaperBroker({
    makerFee: 0.0002,
    takerFee: 0.0005,
    marketSlippageBps: 2,
    quoteStaleMs: 5000,
    ackLatencyMs: 100,
    maxFutureSkewMs: 100,
    maxArrivalGapMs: 3000,
  });

  const quotesMap = new Map<string, MarkQuote | null>();
  const logs: Array<{ event: string; data: Record<string, unknown> }> = [];
  let idCounter = 0;
  const newId = () => `id-${++idCounter}`;
  const sleep = async () => {};
  const log = (event: string, data: Record<string, unknown>) => {
    logs.push({ event, data });
  };

  let nextScoreOutcomes: PerpScoreOutcome[] = [];
  const scoreBarsCalls: Array<{ symbols: readonly string[]; barT: number; now: number }> = [];
  const scoreBars = async (args: { symbols: readonly string[]; barT: number; now: number }): Promise<PerpScoreOutcome[]> => {
    scoreBarsCalls.push(args);
    return [...nextScoreOutcomes];
  };

  const spotScoresCalls: Array<{ symbols: readonly string[]; barT: number }> = [];
  let nextSpotScores = new Map<string, number>();
  const spotScores = async (args: { symbols: readonly string[]; barT: number }): Promise<Map<string, number>> => {
    spotScoresCalls.push(args);
    return new Map(nextSpotScores);
  };

  const fetchFundingCalls: Array<{ symbol: string; startTime: number; endTime: number }> = [];
  let nextFundingRows: FundingRow[] = [];
  const fetchFunding = async (symbol: string, startTime: number, endTime: number): Promise<FundingRow[]> => {
    fetchFundingCalls.push({ symbol, startTime, endTime });
    return [...nextFundingRows];
  };

  const filterMap = makeFilterMap(['BTCUSDT', 'ETHUSDT', 'SOLUSDT']);
  const filters = () => filterMap;

  const deps: EngineDeps = {
    store,
    broker,
    quote: (symbol: string) => quotesMap.get(symbol) ?? null,
    scoreBars,
    spotScores,
    fetchFunding,
    filters,
    newId,
    instanceId: 'engine-test-0001',
    sleep,
    log,
  };

  const config: EngineConfig = {
    engineVersion: 1,
    symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'],
    books: [
      {
        book: 'control',
        startBalance: 1000,
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 200,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        rule: CONTROL_RULE,
      },
      {
        book: 'manual',
        startBalance: 1000,
        caps: {
          maxGrossExposure: 1,
          maxOrderNotional: 200,
          maxOpenPositions: 10,
          dailyLossStop: 0.05,
        },
        margin: {
          leverage: 1,
          maintenanceMarginRate: 0.01,
          liquidationFeeRate: 0.0125,
        },
        rule: null,
      },
    ],
    interval: '4h',
    evaluateDelayMs: 75_000,
    maxMarkAgeMs: 5_000,
    fundingEveryMs: 300_000,
    heartbeatEveryMs: 60_000,
    leaseStaleMs: 180_000,
    lateFundingWindowMs: 86_400_000,
    accountPersistEveryMs: 60_000,
    spotScoreWindowMs: 1_800_000,
  };

  return {
    store,
    broker,
    quotesMap,
    logs,
    newId,
    deps,
    config,
    scoreBarsCalls,
    spotScoresCalls,
    fetchFundingCalls,
    setScoreOutcomes: (outcomes: PerpScoreOutcome[]) => {
      nextScoreOutcomes = outcomes;
    },
    setSpotScores: (map: Map<string, number>) => {
      nextSpotScores = map;
    },
    setFundingRows: (rows: FundingRow[]) => {
      nextFundingRows = rows;
    },
  };
}
