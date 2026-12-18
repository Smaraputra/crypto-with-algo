import { TraderAccount } from '@/lib/models/trader-account';
import { TraderAudit } from '@/lib/models/trader-audit';
import { TraderFill } from '@/lib/models/trader-fill';
import { TraderFunding } from '@/lib/models/trader-funding';
import { TraderOrder } from '@/lib/models/trader-order';
import { TraderPosition } from '@/lib/models/trader-position';
import { TraderScore } from '@/lib/models/trader-score';
import { TraderState } from '@/lib/models/trader-state';
import {
  DEFAULT_ENGINE_STATE,
  FUNDING_MARK_SOURCES,
  ORDER_STATUSES,
  POSITION_SIDES,
  POSITION_STATUSES,
  TRADER_BOOKS,
  TRADER_STATE_KEY,
  type OrderStatus,
  type PositionSide,
  type PositionStatus,
  type TraderAccountRecord,
  type TraderAuditRecord,
  type TraderBook,
  type TraderEngineState,
  type TraderExitPlan,
  type TraderFillRecord,
  type TraderFundingRecord,
  type TraderOrderRecord,
  type TraderPositionRecord,
  type TraderScoreRecord,
  type TraderStatePatch,
} from './types';

export class DuplicateRecordError extends Error {
  readonly collection: string;
  readonly id: string;
  constructor(collection: string, id: string) {
    super(`Duplicate record in ${collection}: ${id}`);
    this.name = 'DuplicateRecordError';
    this.collection = collection;
    this.id = id;
  }
}

export const DEFAULT_LIST_LIMIT = 200;
export const MAX_LIST_LIMIT = 1000;

export function normalizeLimit(limit?: number): number {
  if (limit === undefined || !Number.isFinite(limit)) {
    return DEFAULT_LIST_LIMIT;
  }
  const floored = Math.floor(limit);
  if (floored < 1) return 1;
  if (floored > MAX_LIST_LIMIT) return MAX_LIST_LIMIT;
  return floored;
}

/** updateOne skips schema validators, so numbers written by an update are checked here. */
function assertFinite(name: string, value: number): void {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new Error(`trader store: ${name} must be a finite number`);
  }
}

/** For error messages: a string is quoted and cut to 40 characters, anything else is named by its type, never printed. */
function formatValueType(value: unknown): string {
  return typeof value === 'string' ? JSON.stringify(value.slice(0, 40)) : typeof value;
}

/** Throws a TypeError unless value is a string of 1 to 128 characters. Returns the value. */
export function assertId(name: string, value: unknown): string {
  if (typeof value !== 'string' || value.length < 1 || value.length > 128) {
    throw new TypeError(`${name} must be a string of 1 to 128 characters, got ${formatValueType(value)}`);
  }
  return value;
}

/** Throws a RangeError unless value is one of TRADER_BOOKS. Returns the value. */
export function assertBook(value: unknown): TraderBook {
  if (typeof value !== 'string' || !(TRADER_BOOKS as readonly string[]).includes(value)) {
    throw new RangeError(`book must be one of ${TRADER_BOOKS.join(', ')}, got ${formatValueType(value)}`);
  }
  return value as TraderBook;
}

const SYMBOL_REGEX = /^[A-Z0-9]{2,30}$/;

/** Throws a RangeError unless value is a string matching /^[A-Z0-9]{2,30}$/. Returns the value. */
export function assertSymbol(value: unknown): string {
  if (typeof value !== 'string' || !SYMBOL_REGEX.test(value)) {
    throw new RangeError(`symbol must match /^[A-Z0-9]{2,30}$/, got ${formatValueType(value)}`);
  }
  return value;
}

const DAY_KEY_REGEX = /^\d{4}-\d{2}-\d{2}$/;

function assertDayKey(dayKey: unknown): string {
  if (typeof dayKey !== 'string' || !DAY_KEY_REGEX.test(dayKey)) {
    throw new RangeError(`dayKey must match YYYY-MM-DD, got ${formatValueType(dayKey)}`);
  }
  return dayKey;
}

const INTERVAL_REGEX = /^[0-9]{1,2}[mhdw]$/;

function assertInterval(value: unknown): string {
  if (typeof value !== 'string' || !INTERVAL_REGEX.test(value)) {
    throw new RangeError(`interval must match /^[0-9]{1,2}[mhdw]$/, got ${formatValueType(value)}`);
  }
  return value;
}

function assertOrderStatus(value: unknown): OrderStatus {
  if (typeof value !== 'string' || !(ORDER_STATUSES as readonly string[]).includes(value)) {
    throw new RangeError(`status must be one of ${ORDER_STATUSES.join(', ')}, got ${formatValueType(value)}`);
  }
  return value as OrderStatus;
}

function assertPositionStatus(value: unknown): PositionStatus {
  if (typeof value !== 'string' || !(POSITION_STATUSES as readonly string[]).includes(value)) {
    throw new RangeError(`status must be one of ${POSITION_STATUSES.join(', ')}, got ${formatValueType(value)}`);
  }
  return value as PositionStatus;
}

function assertPositionSide(value: unknown): PositionSide {
  if (typeof value !== 'string' || !(POSITION_SIDES as readonly string[]).includes(value)) {
    throw new RangeError(`side must be one of ${POSITION_SIDES.join(', ')}, got ${formatValueType(value)}`);
  }
  return value as PositionSide;
}

const AUDIT_KIND_REGEX = /^[a-z0-9_]{1,64}$/;

function assertAuditKind(value: unknown): string {
  if (typeof value !== 'string' || !AUDIT_KIND_REGEX.test(value)) {
    throw new RangeError(`kind must match /^[a-z0-9_]{1,64}$/, got ${formatValueType(value)}`);
  }
  return value;
}

/** Throws unless plan is a plain object with timeStopAt (null or finite), stopPrice (null or finite and above 0), and optional trail and targetPrice (null or finite and above 0). */
function assertExitPlan(plan: unknown): TraderExitPlan {
  if (plan === null || typeof plan !== 'object' || Array.isArray(plan)) {
    throw new TypeError(`exitPlan must be an object, got ${plan === null ? 'null' : typeof plan}`);
  }
  const keys = Object.keys(plan);
  const hasTrail = 'trail' in (plan as object);
  const hasTarget = 'targetPrice' in (plan as object);
  const expectedLength = 2 + (hasTrail ? 1 : 0) + (hasTarget ? 1 : 0);
  if (
    keys.length !== expectedLength ||
    !keys.includes('timeStopAt') ||
    !keys.includes('stopPrice') ||
    (hasTrail && !keys.includes('trail')) ||
    (hasTarget && !keys.includes('targetPrice'))
  ) {
    throw new TypeError('exitPlan must have exactly the fields timeStopAt and stopPrice, and optionally trail and targetPrice');
  }
  const { timeStopAt, stopPrice } = plan as { timeStopAt: unknown; stopPrice: unknown };
  if (timeStopAt !== null && (typeof timeStopAt !== 'number' || !Number.isFinite(timeStopAt))) {
    throw new RangeError('exitPlan.timeStopAt must be null or a finite number');
  }
  if (stopPrice !== null && (typeof stopPrice !== 'number' || !Number.isFinite(stopPrice) || stopPrice <= 0)) {
    throw new RangeError('exitPlan.stopPrice must be null or a finite number above 0');
  }
  const targetPrice = (plan as { targetPrice?: unknown }).targetPrice;
  if (targetPrice !== undefined && targetPrice !== null && (typeof targetPrice !== 'number' || !Number.isFinite(targetPrice) || targetPrice <= 0)) {
    throw new RangeError('exitPlan.targetPrice must be null or a finite number above 0');
  }
  const trail = (plan as { trail?: unknown }).trail;
  if (trail !== undefined && trail !== null) {
    if (
      typeof trail !== 'object' ||
      Array.isArray(trail) ||
      Object.keys(trail).length !== 2 ||
      !('unit' in trail) ||
      !('best' in trail)
    ) {
      throw new RangeError('trail.unit and trail.best must be finite numbers above 0');
    }
    const { unit, best } = trail as { unit: unknown; best: unknown };
    if (
      typeof unit !== 'number' ||
      !Number.isFinite(unit) ||
      unit <= 0 ||
      typeof best !== 'number' ||
      !Number.isFinite(best) ||
      best <= 0
    ) {
      throw new RangeError('trail.unit and trail.best must be finite numbers above 0');
    }
  }
  return plan as TraderExitPlan;
}

const CHANGED_BY_REGEX = /^[A-Za-z0-9._:-]{1,64}$/;
const STATE_BOOLEAN_KEYS = ['paused', 'killed'] as const;
const STATE_NUMBER_KEYS = [
  'changedAt',
  'evaluateNowRequestedAt',
  'flattenRequestedAt',
  'flattenHandledAt',
  'lastEvaluatedBarT',
] as const;

/**
 * Throws unless patch holds only known state fields of the right type. The key of the single row can
 * never be patched: a renamed row would read back as the default state, which is not killed.
 * The heartbeat, the engine version and the lease are written only by the lease functions.
 */
function assertStatePatch(patch: unknown): void {
  if (patch === null || typeof patch !== 'object' || Array.isArray(patch)) {
    throw new TypeError('engine state patch must be an object');
  }
  const allowed = new Set<string>([...STATE_BOOLEAN_KEYS, ...STATE_NUMBER_KEYS, 'changedBy']);
  const record = patch as Record<string, unknown>;
  for (const key of Object.keys(record)) {
    if (!allowed.has(key)) {
      throw new RangeError(`engine state patch has an unknown field ${JSON.stringify(key.slice(0, 40))}`);
    }
    const value = record[key];
    if ((STATE_BOOLEAN_KEYS as readonly string[]).includes(key)) {
      if (typeof value !== 'boolean') throw new TypeError(`${key} must be a boolean`);
    } else if (key === 'changedBy') {
      if (value !== null && (typeof value !== 'string' || !CHANGED_BY_REGEX.test(value))) {
        throw new RangeError('changedBy must be null or a caller label');
      }
    } else if (value !== null && (typeof value !== 'number' || !Number.isFinite(value))) {
      throw new RangeError(`${key} must be null or a finite number`);
    }
  }
}

function isDuplicateKeyError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  return (err as { code?: number }).code === 11000;
}

function mapOrder(doc: TraderOrderRecord): TraderOrderRecord {
  return {
    orderId: doc.orderId,
    book: doc.book,
    engineVersion: doc.engineVersion,
    ruleId: doc.ruleId,
    symbol: doc.symbol,
    side: doc.side,
    type: doc.type,
    role: doc.role,
    limitPrice: doc.limitPrice ?? null,
    qty: doc.qty,
    status: doc.status,
    positionId: doc.positionId ?? null,
    signalBarT: doc.signalBarT ?? null,
    replacesOrderId: doc.replacesOrderId ?? null,
    reason: doc.reason,
    createdAt: doc.createdAt,
    expiresAt: doc.expiresAt ?? null,
    closedAt: doc.closedAt ?? null,
    closeReason: doc.closeReason ?? null,
  };
}

function mapFill(doc: TraderFillRecord): TraderFillRecord {
  return {
    fillId: doc.fillId,
    orderId: doc.orderId,
    book: doc.book,
    engineVersion: doc.engineVersion,
    symbol: doc.symbol,
    side: doc.side,
    price: doc.price,
    qty: doc.qty,
    fee: doc.fee,
    liquidity: doc.liquidity,
    t: doc.t,
    bid: doc.bid,
    ask: doc.ask,
  };
}

function mapPosition(doc: TraderPositionRecord): TraderPositionRecord {
  const exitPlan: TraderExitPlan = {
    timeStopAt: doc.exitPlan?.timeStopAt ?? null,
    stopPrice: doc.exitPlan?.stopPrice ?? null,
  };
  if (
    doc.exitPlan?.trail !== undefined &&
    doc.exitPlan?.trail !== null &&
    typeof doc.exitPlan.trail === 'object'
  ) {
    exitPlan.trail = {
      unit: doc.exitPlan.trail.unit,
      best: doc.exitPlan.trail.best,
    };
  }
  if (typeof doc.exitPlan?.targetPrice === 'number') {
    exitPlan.targetPrice = doc.exitPlan.targetPrice;
  }
  return {
    positionId: doc.positionId,
    book: doc.book,
    engineVersion: doc.engineVersion,
    ruleId: doc.ruleId,
    symbol: doc.symbol,
    side: doc.side,
    qty: doc.qty,
    entryPrice: doc.entryPrice,
    entryT: doc.entryT,
    leverage: doc.leverage,
    liquidationPrice: doc.liquidationPrice ?? null,
    exitPlan,
    status: doc.status,
    exitPrice: doc.exitPrice ?? null,
    exitT: doc.exitT ?? null,
    exitReason: doc.exitReason ?? null,
    fees: doc.fees ?? 0,
    funding: doc.funding ?? 0,
    realisedPnl: doc.realisedPnl ?? null,
  };
}

function mapAccount(doc: TraderAccountRecord): TraderAccountRecord {
  return {
    book: doc.book,
    startBalance: doc.startBalance,
    leverage: doc.leverage,
    dayKey: doc.dayKey,
    equityAtDayStart: doc.equityAtDayStart,
    dayLowEquity: doc.dayLowEquity,
    updatedAt: doc.updatedAt,
  };
}

function mapFunding(doc: TraderFundingRecord): TraderFundingRecord {
  return {
    positionId: doc.positionId,
    book: doc.book,
    symbol: doc.symbol,
    fundingTime: doc.fundingTime,
    rate: doc.rate,
    markPrice: doc.markPrice,
    markSource: doc.markSource,
    side: doc.side,
    qty: doc.qty,
    amount: doc.amount,
    recordedAt: doc.recordedAt,
  };
}

function mapScore(doc: TraderScoreRecord): TraderScoreRecord {
  return {
    symbol: doc.symbol,
    interval: doc.interval,
    barT: doc.barT,
    engineVersion: doc.engineVersion,
    source: 'perp',
    score: doc.score,
    tier: doc.tier,
    components: Array.isArray(doc.components)
      ? doc.components.map((c) => ({
          category: c.category,
          score: c.score,
          weight: c.weight,
        }))
      : [],
    inputs: {
      candles: doc.inputs?.candles ?? 0,
      htfCandles: doc.inputs?.htfCandles ?? 0,
      hasFutures: doc.inputs?.hasFutures ?? false,
      hasSentiment: doc.inputs?.hasSentiment ?? false,
      hasHtf: doc.inputs?.hasHtf ?? false,
    },
    supertrendDir: doc.supertrendDir === 1 ? 1 : doc.supertrendDir === -1 ? -1 : null,
    spotScore: doc.spotScore ?? null,
    createdAt: doc.createdAt,
  };
}

function mapAudit(doc: TraderAuditRecord): TraderAuditRecord {
  return {
    t: doc.t,
    kind: doc.kind,
    caller: doc.caller,
    engineVersion: doc.engineVersion,
    book: doc.book ?? null,
    symbol: doc.symbol ?? null,
    detail:
      doc.detail && typeof doc.detail === 'object' && !Array.isArray(doc.detail)
        ? (doc.detail as Record<string, unknown>)
        : {},
  };
}

function mapState(doc: TraderEngineState): TraderEngineState {
  return {
    key: TRADER_STATE_KEY,
    // Fail closed: only a stored false reads as false. A null or missing flag (an update skips the
    // schema validators) reads as paused and killed, the same rule risk.ts applies.
    paused: doc.paused !== false,
    killed: doc.killed !== false,
    changedBy: doc.changedBy ?? null,
    changedAt: doc.changedAt ?? null,
    evaluateNowRequestedAt: doc.evaluateNowRequestedAt ?? null,
    flattenRequestedAt: doc.flattenRequestedAt ?? null,
    flattenHandledAt: doc.flattenHandledAt ?? null,
    lastEvaluatedBarT: doc.lastEvaluatedBarT ?? null,
    heartbeatAt: doc.heartbeatAt ?? null,
    engineVersion: doc.engineVersion ?? null,
    leaseOwner: doc.leaseOwner ?? null,
    leaseAt: doc.leaseAt ?? null,
  };
}

/** Builds every index of the models (createIndexes on each). */
export async function ensureTraderIndexes(): Promise<void> {
  await Promise.all([
    TraderOrder.createIndexes(),
    TraderFill.createIndexes(),
    TraderPosition.createIndexes(),
    TraderAudit.createIndexes(),
    TraderState.createIndexes(),
    TraderAccount.createIndexes(),
    TraderFunding.createIndexes(),
    TraderScore.createIndexes(),
  ]);
}

export async function insertOrder(rec: TraderOrderRecord): Promise<void> {
  assertBook(rec.book);
  assertSymbol(rec.symbol);
  // An id the read functions would refuse must never be stored: the row could not be closed.
  assertId('orderId', rec.orderId);
  if (rec.positionId !== null) assertId('positionId', rec.positionId);
  if (rec.replacesOrderId !== null) assertId('replacesOrderId', rec.replacesOrderId);
  try {
    await TraderOrder.create(rec);
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      throw new DuplicateRecordError('traderorders', rec.orderId);
    }
    throw err;
  }
}

export async function getOrder(orderId: string): Promise<TraderOrderRecord | null> {
  assertId('orderId', orderId);
  const doc = await TraderOrder.findOne({ orderId }).lean();
  return doc ? mapOrder(doc as unknown as TraderOrderRecord) : null;
}

/** Moves an order out of 'resting'. Returns false, and writes nothing, when the order is missing or not resting. */
export async function closeOrder(
  orderId: string,
  patch: {
    status: Exclude<OrderStatus, 'resting'>;
    closedAt: number;
    closeReason: string;
    positionId?: string;
  }
): Promise<boolean> {
  assertId('orderId', orderId);
  if (patch.positionId !== undefined) {
    assertId('positionId', patch.positionId);
  }
  // Update queries skip schema validators, so the patch is checked here.
  if (assertOrderStatus(patch.status) === 'resting') {
    throw new RangeError('status of a closed order must not be resting');
  }
  assertFinite('closedAt', patch.closedAt);
  if (typeof patch.closeReason !== 'string' || patch.closeReason.length > 500) {
    throw new TypeError('closeReason must be a string of at most 500 characters');
  }
  const $set: Record<string, unknown> = {
    status: patch.status,
    closedAt: patch.closedAt,
    closeReason: patch.closeReason,
  };
  if (patch.positionId !== undefined) {
    $set.positionId = patch.positionId;
  }
  const res = await TraderOrder.updateOne({ orderId, status: 'resting' }, { $set });
  return res.matchedCount === 1;
}

export async function listOrders(q?: {
  book?: TraderBook;
  symbol?: string;
  status?: OrderStatus;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderOrderRecord[]> {
  const filter: Record<string, unknown> = {};
  if (q?.book !== undefined) {
    filter.book = assertBook(q.book);
  }
  if (q?.symbol !== undefined) {
    filter.symbol = assertSymbol(q.symbol);
  }
  if (q?.status !== undefined) {
    filter.status = assertOrderStatus(q.status);
  }
  if (q?.fromMs !== undefined) {
    assertFinite('fromMs', q.fromMs);
  }
  if (q?.toMs !== undefined) {
    assertFinite('toMs', q.toMs);
  }
  if (q?.fromMs !== undefined || q?.toMs !== undefined) {
    const timeCond: Record<string, number> = {};
    if (q.fromMs !== undefined) timeCond.$gte = q.fromMs;
    if (q.toMs !== undefined) timeCond.$lt = q.toMs;
    filter.createdAt = timeCond;
  }
  const lim = normalizeLimit(q?.limit);
  const docs = await TraderOrder.find(filter).sort({ createdAt: -1 }).limit(lim).lean();
  return docs.map((d) => mapOrder(d as unknown as TraderOrderRecord));
}

export async function insertFill(rec: TraderFillRecord): Promise<void> {
  assertBook(rec.book);
  assertSymbol(rec.symbol);
  assertId('fillId', rec.fillId);
  assertId('orderId', rec.orderId);
  try {
    await TraderFill.create(rec);
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      throw new DuplicateRecordError('traderfills', rec.fillId);
    }
    throw err;
  }
}

export async function listFills(q?: {
  book?: TraderBook;
  symbol?: string;
  orderId?: string;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderFillRecord[]> {
  const filter: Record<string, unknown> = {};
  if (q?.book !== undefined) {
    filter.book = assertBook(q.book);
  }
  if (q?.symbol !== undefined) {
    filter.symbol = assertSymbol(q.symbol);
  }
  if (q?.orderId !== undefined) {
    filter.orderId = assertId('orderId', q.orderId);
  }
  if (q?.fromMs !== undefined) {
    assertFinite('fromMs', q.fromMs);
  }
  if (q?.toMs !== undefined) {
    assertFinite('toMs', q.toMs);
  }
  if (q?.fromMs !== undefined || q?.toMs !== undefined) {
    const timeCond: Record<string, number> = {};
    if (q.fromMs !== undefined) timeCond.$gte = q.fromMs;
    if (q.toMs !== undefined) timeCond.$lt = q.toMs;
    filter.t = timeCond;
  }
  const lim = normalizeLimit(q?.limit);
  const docs = await TraderFill.find(filter).sort({ t: -1 }).limit(lim).lean();
  return docs.map((d) => mapFill(d as unknown as TraderFillRecord));
}

export async function insertPosition(rec: TraderPositionRecord): Promise<void> {
  assertBook(rec.book);
  assertSymbol(rec.symbol);
  assertId('positionId', rec.positionId);
  assertExitPlan(rec.exitPlan);
  assertFinite('leverage', rec.leverage);
  if (rec.leverage < 1) {
    throw new Error('trader store: leverage must be at least 1');
  }
  if (rec.liquidationPrice !== null) {
    assertFinite('liquidationPrice', rec.liquidationPrice);
    if (rec.liquidationPrice <= 0) {
      throw new Error('trader store: liquidationPrice must be above 0');
    }
  }
  try {
    await TraderPosition.create(rec);
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      const keyPattern = (err as { keyPattern?: Record<string, unknown> }).keyPattern;
      const id = keyPattern && 'positionId' in keyPattern ? rec.positionId : `${rec.book}:${rec.symbol}`;
      throw new DuplicateRecordError('traderpositions', id);
    }
    throw err;
  }
}

export async function getPosition(positionId: string): Promise<TraderPositionRecord | null> {
  assertId('positionId', positionId);
  const doc = await TraderPosition.findOne({ positionId }).lean();
  return doc ? mapPosition(doc as unknown as TraderPositionRecord) : null;
}

/** Changes an OPEN position. Returns false, and writes nothing, when it is missing or closed. */
export async function updateOpenPosition(
  positionId: string,
  patch: {
    fees?: number;
    funding?: number;
    exitPlan?: TraderExitPlan;
  }
): Promise<boolean> {
  assertId('positionId', positionId);
  if (patch.fees !== undefined) assertFinite('fees', patch.fees);
  if (patch.funding !== undefined) assertFinite('funding', patch.funding);
  if (patch.exitPlan !== undefined) assertExitPlan(patch.exitPlan);
  const $set: Record<string, unknown> = {};
  if (patch.fees !== undefined) $set.fees = patch.fees;
  if (patch.funding !== undefined) $set.funding = patch.funding;
  if (patch.exitPlan !== undefined) $set.exitPlan = patch.exitPlan;
  if (Object.keys($set).length === 0) {
    const existing = await TraderPosition.findOne({ positionId, status: 'open' }).lean();
    return existing !== null;
  }
  const res = await TraderPosition.updateOne({ positionId, status: 'open' }, { $set });
  return res.matchedCount === 1;
}

/** Closes an OPEN position. Returns false, and writes nothing, when it is missing or already closed. */
export async function closePosition(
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
  assertId('positionId', positionId);
  assertFinite('exitPrice', patch.exitPrice);
  if (patch.exitPrice <= 0) throw new Error('trader store: exitPrice must be above 0');
  assertFinite('exitT', patch.exitT);
  assertFinite('fees', patch.fees);
  assertFinite('funding', patch.funding);
  assertFinite('realisedPnl', patch.realisedPnl);
  const res = await TraderPosition.updateOne(
    { positionId, status: 'open' },
    {
      $set: {
        status: 'closed',
        exitPrice: patch.exitPrice,
        exitT: patch.exitT,
        exitReason: patch.exitReason,
        fees: patch.fees,
        funding: patch.funding,
        realisedPnl: patch.realisedPnl,
      },
    }
  );
  return res.matchedCount === 1;
}

/**
 * The distinct books that hold at least one open position, sorted. Read as stored, so a book this image
 * does not know (written by a newer engine version) is listed too.
 */
export async function listOpenPositionBooks(): Promise<string[]> {
  const books = await TraderPosition.distinct('book', { status: 'open' });
  return books.map((b) => String(b)).sort();
}

export async function listPositions(q?: {
  book?: TraderBook;
  symbol?: string;
  status?: PositionStatus;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderPositionRecord[]> {
  const filter: Record<string, unknown> = {};
  if (q?.book !== undefined) {
    filter.book = assertBook(q.book);
  }
  if (q?.symbol !== undefined) {
    filter.symbol = assertSymbol(q.symbol);
  }
  if (q?.status !== undefined) {
    filter.status = assertPositionStatus(q.status);
  }
  if (q?.fromMs !== undefined) {
    assertFinite('fromMs', q.fromMs);
  }
  if (q?.toMs !== undefined) {
    assertFinite('toMs', q.toMs);
  }
  if (q?.fromMs !== undefined || q?.toMs !== undefined) {
    const timeCond: Record<string, number> = {};
    if (q.fromMs !== undefined) timeCond.$gte = q.fromMs;
    if (q.toMs !== undefined) timeCond.$lt = q.toMs;
    filter.entryT = timeCond;
  }
  const lim = normalizeLimit(q?.limit);
  const docs = await TraderPosition.find(filter).sort({ entryT: -1 }).limit(lim).lean();
  return docs.map((d) => mapPosition(d as unknown as TraderPositionRecord));
}

/** Closed positions of a book with fromMs <= exitT < toMs, oldest first, at most MAX_LIST_LIMIT + 1 rows (the extra row lets a caller see that more exist). */
export async function listClosedPositions(q: {
  book: TraderBook;
  fromMs: number;
  toMs: number;
}): Promise<TraderPositionRecord[]> {
  const book = assertBook(q?.book);
  assertFinite('fromMs', q?.fromMs);
  assertFinite('toMs', q?.toMs);
  const filter = {
    book,
    status: 'closed' as const,
    exitT: { $gte: q.fromMs, $lt: q.toMs },
  };
  const docs = await TraderPosition.find(filter)
    .sort({ exitT: 1 })
    .limit(MAX_LIST_LIMIT + 1)
    .lean();
  return docs.map((d) => mapPosition(d as unknown as TraderPositionRecord));
}

export async function appendAudit(row: TraderAuditRecord): Promise<void> {
  if (row.book !== null) {
    assertBook(row.book);
  }
  if (row.symbol !== null) {
    assertSymbol(row.symbol);
  }
  assertAuditKind(row.kind);
  await TraderAudit.create(row);
}

export async function listAudit(q?: {
  kind?: string;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderAuditRecord[]> {
  const filter: Record<string, unknown> = {};
  if (q?.kind !== undefined) {
    filter.kind = assertAuditKind(q.kind);
  }
  if (q?.fromMs !== undefined) {
    assertFinite('fromMs', q.fromMs);
  }
  if (q?.toMs !== undefined) {
    assertFinite('toMs', q.toMs);
  }
  if (q?.fromMs !== undefined || q?.toMs !== undefined) {
    const timeCond: Record<string, number> = {};
    if (q.fromMs !== undefined) timeCond.$gte = q.fromMs;
    if (q.toMs !== undefined) timeCond.$lt = q.toMs;
    filter.t = timeCond;
  }
  const lim = normalizeLimit(q?.limit);
  const docs = await TraderAudit.find(filter).sort({ t: -1 }).limit(lim).lean();
  return docs.map((d) => mapAudit(d as unknown as TraderAuditRecord));
}

/**
 * Every row a pair report reads for the given books, with no row cap: entry orders created and
 * positions entered in [fromMs, toMs), exit orders created in [fromMs, toMs + exitGraceMs) (so a
 * position entered in the span is found closed), and the evaluate, entry_lost, risk_block,
 * entry_skipped and reentry_planned audit rows of [fromMs, toMs). Oldest first.
 */
export async function listPairRows(q: {
  books: readonly TraderBook[];
  fromMs: number;
  toMs: number;
  exitGraceMs: number;
}): Promise<{ orders: TraderOrderRecord[]; positions: TraderPositionRecord[]; audit: TraderAuditRecord[] }> {
  const books = q.books.map((b) => assertBook(b));
  assertFinite('fromMs', q.fromMs);
  assertFinite('toMs', q.toMs);
  assertFinite('exitGraceMs', q.exitGraceMs);
  const [entryDocs, exitDocs, positionDocs, auditDocs] = await Promise.all([
    TraderOrder.find({ book: { $in: books }, role: 'entry', createdAt: { $gte: q.fromMs, $lt: q.toMs } }).sort({ createdAt: 1 }).lean(),
    TraderOrder.find({ book: { $in: books }, role: 'exit', createdAt: { $gte: q.fromMs, $lt: q.toMs + q.exitGraceMs } })
      .sort({ createdAt: 1 })
      .lean(),
    TraderPosition.find({ book: { $in: books }, entryT: { $gte: q.fromMs, $lt: q.toMs } }).sort({ entryT: 1 }).lean(),
    TraderAudit.find({
      book: { $in: books },
      kind: { $in: ['evaluate', 'entry_lost', 'risk_block', 'entry_skipped', 'reentry_planned'] },
      t: { $gte: q.fromMs, $lt: q.toMs },
    })
      .sort({ t: 1 })
      .lean(),
  ]);
  return {
    orders: [...entryDocs, ...exitDocs].map((d) => mapOrder(d as unknown as TraderOrderRecord)),
    positions: positionDocs.map((d) => mapPosition(d as unknown as TraderPositionRecord)),
    audit: auditDocs.map((d) => mapAudit(d as unknown as TraderAuditRecord)),
  };
}

/** Audit rows whose detail.orderId equals orderId, oldest first, at most MAX_LIST_LIMIT. */
export async function listAuditForOrder(orderId: string): Promise<TraderAuditRecord[]> {
  assertId('orderId', orderId);
  const docs = await TraderAudit.find({ 'detail.orderId': orderId })
    .sort({ t: 1 })
    .limit(MAX_LIST_LIMIT)
    .lean();
  return docs.map((d) => mapAudit(d as unknown as TraderAuditRecord));
}

/** The stored state, or DEFAULT_ENGINE_STATE (a copy) when no row exists. Never writes. */
export async function getEngineState(): Promise<TraderEngineState> {
  const doc = await TraderState.findOne({ key: TRADER_STATE_KEY }).lean();
  if (!doc) {
    return { ...DEFAULT_ENGINE_STATE };
  }
  return mapState(doc as unknown as TraderEngineState);
}

/** Upserts the single row and returns the state after the change. */
export async function patchEngineState(
  patch: TraderStatePatch
): Promise<TraderEngineState> {
  assertStatePatch(patch);
  const update =
    Object.keys(patch).length > 0
      ? { $set: patch }
      : { $set: { key: TRADER_STATE_KEY } };
  const run = () =>
    TraderState.findOneAndUpdate(
      { key: TRADER_STATE_KEY },
      update,
      { upsert: true, returnDocument: 'after', setDefaultsOnInsert: true }
    ).lean();
  let doc;
  try {
    doc = await run();
  } catch (err) {
    // Two first writers can both take the upsert path. The loser hits the unique key, and by
    // then the row exists, so one retry is a plain update.
    if (!isDuplicateKeyError(err)) throw err;
    doc = await run();
  }
  return mapState(doc as unknown as TraderEngineState);
}

export const ENGINE_LEASE_OWNER_REGEX = /^[A-Za-z0-9-]{8,64}$/;

/**
 * Takes the single engine lease for `owner`, or keeps it. True when owner holds it after the call.
 * Never takes it from a live engine: a lease held by another owner is taken only when BOTH the
 * lease and the heartbeat are older than staleMs. A row with no lease owner (written by an engine
 * image from before the lease) is taken only when its heartbeat is null or older than staleMs.
 */
export async function acquireEngineLease(q: { owner: string; now: number; staleMs: number }): Promise<boolean> {
  if (typeof q?.owner !== 'string') {
    throw new TypeError(`owner must be a string matching ENGINE_LEASE_OWNER_REGEX, got ${formatValueType(q?.owner)}`);
  }
  if (!ENGINE_LEASE_OWNER_REGEX.test(q.owner)) {
    throw new RangeError(`owner must match /^[A-Za-z0-9-]{8,64}$/, got ${formatValueType(q.owner)}`);
  }
  if (typeof q?.now !== 'number' || !Number.isFinite(q.now)) {
    throw new RangeError(`now must be a finite number, got ${formatValueType(q?.now)}`);
  }
  if (typeof q?.staleMs !== 'number' || !Number.isFinite(q.staleMs) || q.staleMs <= 0) {
    throw new RangeError(`staleMs must be a finite number above 0, got ${formatValueType(q?.staleMs)}`);
  }

  const cutoff = q.now - q.staleMs;
  const filter: Record<string, unknown> = {
    key: TRADER_STATE_KEY,
    $or: [
      { leaseOwner: q.owner },
      {
        $and: [
          { $or: [{ leaseOwner: null }, { leaseAt: null }, { leaseAt: { $lt: cutoff } }] },
          { $or: [{ heartbeatAt: null }, { heartbeatAt: { $lt: cutoff } }] },
        ],
      },
    ],
  };
  const update = { $set: { leaseOwner: q.owner, leaseAt: q.now } };

  try {
    const doc = await TraderState.findOneAndUpdate(
      filter,
      update,
      { upsert: true, returnDocument: 'after', setDefaultsOnInsert: true }
    ).lean();
    return doc !== null;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      return false;
    }
    throw err;
  }
}

/**
 * The owner's heartbeat. Sets heartbeatAt, leaseAt and engineVersion in ONE conditional write, only
 * while owner still holds the lease. False when it does not (nothing is written, no row is created).
 */
export async function renewEngineLease(q: { owner: string; now: number; engineVersion: number }): Promise<boolean> {
  if (typeof q?.owner !== 'string') {
    throw new TypeError(`owner must be a string matching ENGINE_LEASE_OWNER_REGEX, got ${formatValueType(q?.owner)}`);
  }
  if (!ENGINE_LEASE_OWNER_REGEX.test(q.owner)) {
    throw new RangeError(`owner must match /^[A-Za-z0-9-]{8,64}$/, got ${formatValueType(q.owner)}`);
  }
  if (typeof q?.now !== 'number' || !Number.isFinite(q.now)) {
    throw new RangeError(`now must be a finite number, got ${formatValueType(q?.now)}`);
  }
  if (typeof q?.engineVersion !== 'number' || !Number.isFinite(q.engineVersion)) {
    throw new RangeError(`engineVersion must be a finite number, got ${formatValueType(q?.engineVersion)}`);
  }

  const res = await TraderState.updateOne(
    { key: TRADER_STATE_KEY, leaseOwner: q.owner },
    { $set: { heartbeatAt: q.now, leaseAt: q.now, engineVersion: q.engineVersion } }
  );
  return res.matchedCount === 1;
}

/**
 * Gives the lease back on a clean stop: clears leaseOwner, leaseAt and heartbeatAt in ONE conditional
 * write, only while owner still holds the lease and heartbeatAt matches the one this engine wrote last,
 * so the next engine can start at once. A heartbeat this engine did not write (an engine of an image
 * from before the lease is alive) is left alone and the answer is false. False when owner does not hold
 * it (nothing is written, no row is created).
 */
export async function releaseEngineLease(q: { owner: string; heartbeatAt: number | null }): Promise<boolean> {
  if (typeof q?.owner !== 'string') {
    throw new TypeError(`owner must be a string matching ENGINE_LEASE_OWNER_REGEX, got ${formatValueType(q?.owner)}`);
  }
  if (!ENGINE_LEASE_OWNER_REGEX.test(q.owner)) {
    throw new RangeError(`owner must match /^[A-Za-z0-9-]{8,64}$/, got ${formatValueType(q.owner)}`);
  }
  if (q?.heartbeatAt !== null && (typeof q?.heartbeatAt !== 'number' || !Number.isFinite(q.heartbeatAt))) {
    throw new RangeError(`heartbeatAt must be null or a finite number, got ${formatValueType(q?.heartbeatAt)}`);
  }

  const res = await TraderState.updateOne(
    { key: TRADER_STATE_KEY, leaseOwner: q.owner, heartbeatAt: q.heartbeatAt },
    { $set: { leaseOwner: null, leaseAt: null, heartbeatAt: null } }
  );
  return res.matchedCount === 1;
}

/** Exact number of orders of a book in a status. */
export async function countOrders(q: { book: TraderBook; status: OrderStatus }): Promise<number> {
  const book = assertBook(q?.book);
  const status = assertOrderStatus(q?.status);
  return TraderOrder.countDocuments({ book, status });
}

/** Exact number of positions of a book in a status. */
export async function countPositions(q: { book: TraderBook; status: PositionStatus }): Promise<number> {
  const book = assertBook(q?.book);
  const status = assertPositionStatus(q?.status);
  return TraderPosition.countDocuments({ book, status });
}

/** Inserts the account row of a book when none exists and returns the stored row either way. An existing row is never changed. */
export async function initAccount(rec: TraderAccountRecord): Promise<TraderAccountRecord> {
  assertBook(rec.book);
  assertFinite('startBalance', rec.startBalance);
  if (rec.startBalance <= 0) {
    throw new Error('trader store: startBalance must be above 0');
  }
  assertFinite('leverage', rec.leverage);
  if (rec.leverage < 1) {
    throw new Error('trader store: leverage must be at least 1');
  }
  assertDayKey(rec.dayKey);
  assertFinite('equityAtDayStart', rec.equityAtDayStart);
  assertFinite('dayLowEquity', rec.dayLowEquity);
  assertFinite('updatedAt', rec.updatedAt);

  const run = () =>
    TraderAccount.findOneAndUpdate(
      { book: rec.book },
      { $setOnInsert: { ...rec } },
      { upsert: true, returnDocument: 'after' }
    ).lean();

  let doc;
  try {
    doc = await run();
  } catch (err) {
    if (!isDuplicateKeyError(err)) throw err;
    doc = await run();
  }
  return mapAccount(doc as unknown as TraderAccountRecord);
}

export async function getAccount(book: TraderBook): Promise<TraderAccountRecord | null> {
  assertBook(book);
  const doc = await TraderAccount.findOne({ book }).lean();
  return doc ? mapAccount(doc as unknown as TraderAccountRecord) : null;
}

/** Sets the day fields of an existing account row. Returns false, and writes nothing, when the book has no row. */
export async function patchAccountDay(
  book: TraderBook,
  patch: { dayKey: string; equityAtDayStart: number; dayLowEquity: number; updatedAt: number }
): Promise<boolean> {
  assertBook(book);
  assertDayKey(patch.dayKey);
  assertFinite('equityAtDayStart', patch.equityAtDayStart);
  assertFinite('dayLowEquity', patch.dayLowEquity);
  assertFinite('updatedAt', patch.updatedAt);

  const res = await TraderAccount.updateOne(
    { book },
    {
      $set: {
        dayKey: patch.dayKey,
        equityAtDayStart: patch.equityAtDayStart,
        dayLowEquity: patch.dayLowEquity,
        updatedAt: patch.updatedAt,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Writes one funding row. Returns false, and writes nothing, when a row for (positionId, fundingTime) exists. */
export async function insertFunding(rec: TraderFundingRecord): Promise<boolean> {
  assertId('positionId', rec.positionId);
  assertBook(rec.book);
  assertSymbol(rec.symbol);
  assertFinite('fundingTime', rec.fundingTime);
  assertFinite('rate', rec.rate);
  assertFinite('markPrice', rec.markPrice);
  if (rec.markPrice <= 0) {
    throw new Error('trader store: markPrice must be above 0');
  }
  assertFinite('qty', rec.qty);
  if (rec.qty <= 0) {
    throw new Error('trader store: qty must be above 0');
  }
  assertFinite('amount', rec.amount);
  assertFinite('recordedAt', rec.recordedAt);
  if (!(FUNDING_MARK_SOURCES as readonly string[]).includes(rec.markSource)) {
    throw new RangeError(
      `markSource must be one of ${FUNDING_MARK_SOURCES.join(', ')}, got ${formatValueType(rec.markSource)}`
    );
  }
  assertPositionSide(rec.side);

  try {
    await TraderFunding.create(rec);
    return true;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      return false;
    }
    throw err;
  }
}

/** Newest first. */
export async function listFunding(q?: {
  positionId?: string;
  book?: TraderBook;
  symbol?: string;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderFundingRecord[]> {
  const filter: Record<string, unknown> = {};
  if (q?.positionId !== undefined) {
    filter.positionId = assertId('positionId', q.positionId);
  }
  if (q?.book !== undefined) {
    filter.book = assertBook(q.book);
  }
  if (q?.symbol !== undefined) {
    filter.symbol = assertSymbol(q.symbol);
  }
  if (q?.fromMs !== undefined) {
    assertFinite('fromMs', q.fromMs);
  }
  if (q?.toMs !== undefined) {
    assertFinite('toMs', q.toMs);
  }
  if (q?.fromMs !== undefined || q?.toMs !== undefined) {
    const timeCond: Record<string, number> = {};
    if (q.fromMs !== undefined) timeCond.$gte = q.fromMs;
    if (q.toMs !== undefined) timeCond.$lt = q.toMs;
    filter.fundingTime = timeCond;
  }
  const lim = normalizeLimit(q?.limit);
  const docs = await TraderFunding.find(filter).sort({ fundingTime: -1 }).limit(lim).lean();
  return docs.map((d) => mapFunding(d as unknown as TraderFundingRecord));
}

/** Sum of amount over the funding rows of one position (0 when none). */
export async function sumFunding(positionId: string): Promise<number> {
  assertId('positionId', positionId);
  const result = await TraderFunding.aggregate<{ total: number }>([
    { $match: { positionId } },
    { $group: { _id: null, total: { $sum: '$amount' } } },
  ]);
  return result[0]?.total ?? 0;
}

/** Adds a settlement that arrived after the position closed: funding += amount and realisedPnl -= amount on a CLOSED position. Returns false, and writes nothing, when it is missing or open, or when expectedFunding is given and the stored funding differs from it. */
export async function applyLateFunding(
  positionId: string,
  amount: number,
  expectedFunding?: number
): Promise<boolean> {
  assertId('positionId', positionId);
  assertFinite('amount', amount);
  const filter: Record<string, unknown> = { positionId, status: 'closed' };
  if (expectedFunding !== undefined) {
    // The caller computed amount from this stored total. When the row has moved on since the caller
    // read it, nothing is written, so one settlement can never be added twice from a stale read.
    assertFinite('expectedFunding', expectedFunding);
    filter.funding = expectedFunding;
  }
  const res = await TraderPosition.updateOne(filter, { $inc: { funding: amount, realisedPnl: -amount } });
  return res.matchedCount === 1;
}

/** Sum of realisedPnl over the closed positions of a book, and their count. */
export async function sumRealised(book: TraderBook): Promise<{ realisedPnl: number; closed: number }> {
  const b = assertBook(book);
  const result = await TraderPosition.aggregate<{ realisedPnl: number; closed: number }>([
    { $match: { book: b, status: 'closed' } },
    { $group: { _id: null, realisedPnl: { $sum: '$realisedPnl' }, closed: { $sum: 1 } } },
  ]);
  if (!result || result.length === 0) {
    return { realisedPnl: 0, closed: 0 };
  }
  return {
    realisedPnl: result[0].realisedPnl ?? 0,
    closed: result[0].closed ?? 0,
  };
}

/** Writes one score row. Returns false, and writes nothing, when a row for (symbol, interval, barT, engineVersion) exists. */
export async function insertScore(rec: TraderScoreRecord): Promise<boolean> {
  assertSymbol(rec.symbol);
  assertInterval(rec.interval);
  assertFinite('barT', rec.barT);
  assertFinite('engineVersion', rec.engineVersion);
  assertFinite('score', rec.score);
  assertFinite('createdAt', rec.createdAt);
  if (rec.spotScore !== null && rec.spotScore !== undefined) {
    assertFinite('spotScore', rec.spotScore);
  }
  if (rec.supertrendDir !== null && rec.supertrendDir !== undefined && rec.supertrendDir !== 1 && rec.supertrendDir !== -1) {
    throw new Error('trader store: supertrendDir must be null, 1 or -1');
  }
  try {
    await TraderScore.create(rec);
    return true;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      return false;
    }
    throw err;
  }
}

export async function getScore(key: {
  symbol: string;
  interval: string;
  barT: number;
  engineVersion: number;
}): Promise<TraderScoreRecord | null> {
  assertSymbol(key.symbol);
  assertInterval(key.interval);
  assertFinite('barT', key.barT);
  assertFinite('engineVersion', key.engineVersion);
  const doc = await TraderScore.findOne({
    symbol: key.symbol,
    interval: key.interval,
    barT: key.barT,
    engineVersion: key.engineVersion,
  }).lean();
  return doc ? mapScore(doc as unknown as TraderScoreRecord) : null;
}

/** Sets spotScore on an existing score row. Returns false when the row is missing. */
export async function setScoreSpot(
  key: { symbol: string; interval: string; barT: number; engineVersion: number },
  spotScore: number
): Promise<boolean> {
  assertSymbol(key.symbol);
  assertInterval(key.interval);
  assertFinite('barT', key.barT);
  assertFinite('engineVersion', key.engineVersion);
  assertFinite('spotScore', spotScore);
  const res = await TraderScore.updateOne(
    {
      symbol: key.symbol,
      interval: key.interval,
      barT: key.barT,
      engineVersion: key.engineVersion,
    },
    { $set: { spotScore } }
  );
  return res.matchedCount === 1;
}

/** Newest bar first. */
export async function listScores(q?: {
  symbol?: string;
  interval?: string;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderScoreRecord[]> {
  const filter: Record<string, unknown> = {};
  if (q?.symbol !== undefined) {
    filter.symbol = assertSymbol(q.symbol);
  }
  if (q?.interval !== undefined) {
    filter.interval = assertInterval(q.interval);
  }
  if (q?.fromMs !== undefined) {
    assertFinite('fromMs', q.fromMs);
  }
  if (q?.toMs !== undefined) {
    assertFinite('toMs', q.toMs);
  }
  if (q?.fromMs !== undefined || q?.toMs !== undefined) {
    const timeCond: Record<string, number> = {};
    if (q.fromMs !== undefined) timeCond.$gte = q.fromMs;
    if (q.toMs !== undefined) timeCond.$lt = q.toMs;
    filter.barT = timeCond;
  }
  const lim = normalizeLimit(q?.limit);
  const docs = await TraderScore.find(filter).sort({ barT: -1 }).limit(lim).lean();
  return docs.map((d) => mapScore(d as unknown as TraderScoreRecord));
}
