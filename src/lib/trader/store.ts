import { TraderAudit } from '@/lib/models/trader-audit';
import { TraderFill } from '@/lib/models/trader-fill';
import { TraderOrder } from '@/lib/models/trader-order';
import { TraderPosition } from '@/lib/models/trader-position';
import { TraderState } from '@/lib/models/trader-state';
import {
  DEFAULT_ENGINE_STATE,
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
  if (q?.book) filter.book = q.book;
  if (q?.symbol) filter.symbol = q.symbol;
  if (q?.status) filter.status = q.status;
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
  if (q?.book) filter.book = q.book;
  if (q?.symbol) filter.symbol = q.symbol;
  if (q?.orderId) filter.orderId = q.orderId;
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
  if (patch.fees !== undefined) assertFinite('fees', patch.fees);
  if (patch.funding !== undefined) assertFinite('funding', patch.funding);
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
  if (q?.book) filter.book = q.book;
  if (q?.symbol) filter.symbol = q.symbol;
  if (q?.status) filter.status = q.status;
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
  const filter = {
    book: q.book,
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
  await TraderAudit.create(row);
}

export async function listAudit(q?: {
  kind?: string;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderAuditRecord[]> {
  const filter: Record<string, unknown> = {};
  if (q?.kind) filter.kind = q.kind;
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
  if (typeof orderId !== 'string' || orderId.length === 0) {
    throw new TypeError('orderId must be a non-empty string');
  }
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
