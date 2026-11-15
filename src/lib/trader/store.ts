import { TraderAudit } from '@/lib/models/trader-audit';
import { TraderFill } from '@/lib/models/trader-fill';
import { TraderOrder } from '@/lib/models/trader-order';
import { TraderPosition } from '@/lib/models/trader-position';
import { TraderState } from '@/lib/models/trader-state';
import {
  DEFAULT_ENGINE_STATE,
  ORDER_STATUSES,
  POSITION_STATUSES,
  TRADER_BOOKS,
  TRADER_STATE_KEY,
  type OrderStatus,
  type PositionStatus,
  type TraderAuditRecord,
  type TraderBook,
  type TraderEngineState,
  type TraderExitPlan,
  type TraderFillRecord,
  type TraderOrderRecord,
  type TraderPositionRecord,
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

const AUDIT_KIND_REGEX = /^[a-z0-9_]{1,64}$/;

function assertAuditKind(value: unknown): string {
  if (typeof value !== 'string' || !AUDIT_KIND_REGEX.test(value)) {
    throw new RangeError(`kind must match /^[a-z0-9_]{1,64}$/, got ${formatValueType(value)}`);
  }
  return value;
}

/** Throws unless plan is a plain object with exactly timeStopAt (null or finite) and stopPrice (null or finite and above 0). */
function assertExitPlan(plan: unknown): TraderExitPlan {
  if (plan === null || typeof plan !== 'object' || Array.isArray(plan)) {
    throw new TypeError(`exitPlan must be an object, got ${plan === null ? 'null' : typeof plan}`);
  }
  const keys = Object.keys(plan);
  if (keys.length !== 2 || !keys.includes('timeStopAt') || !keys.includes('stopPrice')) {
    throw new TypeError('exitPlan must have exactly the fields timeStopAt and stopPrice');
  }
  const { timeStopAt, stopPrice } = plan as { timeStopAt: unknown; stopPrice: unknown };
  if (timeStopAt !== null && (typeof timeStopAt !== 'number' || !Number.isFinite(timeStopAt))) {
    throw new RangeError('exitPlan.timeStopAt must be null or a finite number');
  }
  if (stopPrice !== null && (typeof stopPrice !== 'number' || !Number.isFinite(stopPrice) || stopPrice <= 0)) {
    throw new RangeError('exitPlan.stopPrice must be null or a finite number above 0');
  }
  return plan as TraderExitPlan;
}

const CHANGED_BY_REGEX = /^[A-Za-z0-9._:-]{1,64}$/;
const STATE_BOOLEAN_KEYS = ['paused', 'killed'] as const;
const STATE_NUMBER_KEYS = [
  'changedAt',
  'evaluateNowRequestedAt',
  'flattenRequestedAt',
  'heartbeatAt',
  'engineVersion',
] as const;

/**
 * Throws unless patch holds only known state fields of the right type. The key of the single row can
 * never be patched: a renamed row would read back as the default state, which is not killed.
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
    exitPlan: {
      timeStopAt: doc.exitPlan?.timeStopAt ?? null,
      stopPrice: doc.exitPlan?.stopPrice ?? null,
    },
    status: doc.status,
    exitPrice: doc.exitPrice ?? null,
    exitT: doc.exitT ?? null,
    exitReason: doc.exitReason ?? null,
    fees: doc.fees ?? 0,
    funding: doc.funding ?? 0,
    realisedPnl: doc.realisedPnl ?? null,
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
    heartbeatAt: doc.heartbeatAt ?? null,
    engineVersion: doc.engineVersion ?? null,
  };
}

/** Builds every index of the five models (createIndexes on each). */
export async function ensureTraderIndexes(): Promise<void> {
  await Promise.all([
    TraderOrder.createIndexes(),
    TraderFill.createIndexes(),
    TraderPosition.createIndexes(),
    TraderAudit.createIndexes(),
    TraderState.createIndexes(),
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
  patch: Partial<Omit<TraderEngineState, 'key'>>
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
