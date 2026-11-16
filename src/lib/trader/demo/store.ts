import { TraderDemoOrder } from '@/lib/models/trader-demo-order';
import { TraderDemoStateModel } from '@/lib/models/trader-demo-state';
import { assertId, assertSymbol, normalizeLimit } from '@/lib/trader/store';
import {
  DEFAULT_DEMO_STATE,
  DEMO_FLATTEN_RESULTS,
  DEMO_ORDER_STATUSES,
  TRADER_DEMO_STATE_KEY,
  type DemoFlattenResult,
  type DemoMismatch,
  type DemoOrderStatus,
  type TraderDemoOrderRecord,
  type TraderDemoState,
} from './types';

const IDENTIFIER_REGEX = /^[A-Za-z0-9-]{8,64}$/;

function assertFiniteNumber(name: string, value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new RangeError(`${name} must be a finite number`);
  }
  return value;
}

function assertOwnerOrInstanceId(name: string, value: unknown): string {
  if (typeof value !== 'string' || !IDENTIFIER_REGEX.test(value)) {
    throw new RangeError(`${name} must match /^[A-Za-z0-9-]{8,64}$/`);
  }
  return value;
}

function assertReasonOrCaller(name: string, value: unknown): string {
  if (typeof value !== 'string' || value.length < 1 || value.length > 64) {
    throw new RangeError(`${name} must be a non-empty string of at most 64 characters`);
  }
  return value;
}

function assertMismatches(mismatches: unknown): DemoMismatch[] {
  if (!Array.isArray(mismatches)) {
    throw new RangeError('mismatches must be an array');
  }
  for (const m of mismatches) {
    if (!m || typeof m !== 'object') {
      throw new RangeError('mismatch entry must be an object');
    }
    const rec = m as Record<string, unknown>;
    assertSymbol(rec.symbol);
    assertFiniteNumber('mismatch.expected', rec.expected);
    assertFiniteNumber('mismatch.actual', rec.actual);
  }
  return mismatches as DemoMismatch[];
}

function isDuplicateKeyError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  return (err as { code?: number }).code === 11000;
}

function mapDemoOrder(doc: TraderDemoOrderRecord): TraderDemoOrderRecord {
  return {
    paperOrderId: doc.paperOrderId,
    paperPositionId: doc.paperPositionId,
    book: doc.book,
    engineVersion: doc.engineVersion,
    symbol: doc.symbol,
    side: doc.side,
    role: doc.role,
    clientOrderId: doc.clientOrderId,
    paperQty: doc.paperQty,
    paperPrice: doc.paperPrice,
    paperT: doc.paperT,
    qty: doc.qty ?? null,
    reduceOnly: Boolean(doc.reduceOnly),
    status: doc.status,
    reason: doc.reason ?? null,
    venueCode: doc.venueCode ?? null,
    venueOrderId: doc.venueOrderId ?? null,
    venueStatus: doc.venueStatus ?? null,
    executedQty: doc.executedQty ?? null,
    avgPrice: doc.avgPrice ?? null,
    commission: doc.commission ?? null,
    venueBid: doc.venueBid ?? null,
    venueAsk: doc.venueAsk ?? null,
    attempts: doc.attempts ?? 0,
    claimedBy: doc.claimedBy ?? null,
    claimedAt: doc.claimedAt ?? null,
    sentAt: doc.sentAt ?? null,
    venueT: doc.venueT ?? null,
    late: Boolean(doc.late),
    createdAt: doc.createdAt,
    updatedAt: doc.updatedAt,
  };
}

function mapDemoState(doc: TraderDemoState): TraderDemoState {
  return {
    key: TRADER_DEMO_STATE_KEY,
    halted: Boolean(doc.halted),
    haltReason: doc.haltReason ?? null,
    haltedAt: doc.haltedAt ?? null,
    changedBy: doc.changedBy ?? null,
    changedAt: doc.changedAt ?? null,
    heartbeatAt: doc.heartbeatAt ?? null,
    instanceId: doc.instanceId ?? null,
    enabled: doc.enabled ?? null,
    lastReconcileAt: doc.lastReconcileAt ?? null,
    lastReconcileOk: doc.lastReconcileOk ?? null,
    lastMismatches: Array.isArray(doc.lastMismatches)
      ? doc.lastMismatches.map((m: DemoMismatch) => ({
          symbol: m.symbol,
          expected: m.expected,
          actual: m.actual,
        }))
      : [],
    flattenRequestedAt: doc.flattenRequestedAt ?? null,
    flattenRequestedBy: doc.flattenRequestedBy ?? null,
    flattenHandledAt: doc.flattenHandledAt ?? null,
    flattenResult:
      typeof doc.flattenResult === 'string' &&
      (DEMO_FLATTEN_RESULTS as readonly string[]).includes(doc.flattenResult)
        ? (doc.flattenResult as DemoFlattenResult)
        : null,
  };
}

export async function ensureDemoIndexes(): Promise<void> {
  await Promise.all([
    TraderDemoOrder.createIndexes(),
    TraderDemoStateModel.createIndexes(),
  ]);
}

/** Inserts a row. False when a row for that paper order (or that client order id) already exists: another pass or another follower has it. */
export async function insertDemoOrder(rec: TraderDemoOrderRecord): Promise<boolean> {
  assertId('paperOrderId', rec.paperOrderId);
  assertId('paperPositionId', rec.paperPositionId);
  assertId('clientOrderId', rec.clientOrderId);
  assertSymbol(rec.symbol);
  try {
    await TraderDemoOrder.create(rec);
    return true;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      return false;
    }
    throw err;
  }
}

export async function getDemoOrder(paperOrderId: string): Promise<TraderDemoOrderRecord | null> {
  assertId('paperOrderId', paperOrderId);
  const doc = await TraderDemoOrder.findOne({ paperOrderId }).lean();
  return doc ? mapDemoOrder(doc as unknown as TraderDemoOrderRecord) : null;
}

/** Rows for these paper orders, in no particular order. An empty list gives an empty list without a query. At most 1000 ids, more is a RangeError. */
export async function getDemoOrdersByPaperIds(paperOrderIds: readonly string[]): Promise<TraderDemoOrderRecord[]> {
  if (!Array.isArray(paperOrderIds)) {
    throw new RangeError('paperOrderIds must be an array');
  }
  if (paperOrderIds.length > 1000) {
    throw new RangeError(`paperOrderIds cannot exceed 1000 items, got ${paperOrderIds.length}`);
  }
  if (paperOrderIds.length === 0) {
    return [];
  }
  for (const id of paperOrderIds) {
    assertId('paperOrderId', id);
  }
  const docs = await TraderDemoOrder.find({ paperOrderId: { $in: paperOrderIds } }).lean();
  return docs.map((d) => mapDemoOrder(d as unknown as TraderDemoOrderRecord));
}

/** The entry row of a paper position, or null. */
export async function findDemoEntry(paperPositionId: string): Promise<TraderDemoOrderRecord | null> {
  assertId('paperPositionId', paperPositionId);
  const doc = await TraderDemoOrder.findOne({ paperPositionId, role: 'entry' }).lean();
  return doc ? mapDemoOrder(doc as unknown as TraderDemoOrderRecord) : null;
}

/** Rows that are pending or unknown, oldest first (createdAt ascending), at most 200. */
export async function listOpenDemoOrders(): Promise<TraderDemoOrderRecord[]> {
  const docs = await TraderDemoOrder.find({ status: { $in: ['pending', 'unknown'] as const } })
    .sort({ createdAt: 1 })
    .limit(200)
    .lean();
  return docs.map((d) => mapDemoOrder(d as unknown as TraderDemoOrderRecord));
}

export async function listDemoOrders(q?: {
  status?: DemoOrderStatus;
  symbol?: string;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderDemoOrderRecord[]> {
  const filter: Record<string, unknown> = {};
  if (q?.status !== undefined) {
    if (!DEMO_ORDER_STATUSES.includes(q.status)) {
      throw new RangeError(`status must be one of ${DEMO_ORDER_STATUSES.join(', ')}`);
    }
    filter.status = q.status;
  }
  if (q?.symbol !== undefined) {
    filter.symbol = assertSymbol(q.symbol);
  }
  if (q?.fromMs !== undefined) {
    assertFiniteNumber('fromMs', q.fromMs);
  }
  if (q?.toMs !== undefined) {
    assertFiniteNumber('toMs', q.toMs);
  }
  if (q?.fromMs !== undefined || q?.toMs !== undefined) {
    const timeCond: Record<string, number> = {};
    if (q.fromMs !== undefined) timeCond.$gte = q.fromMs;
    if (q.toMs !== undefined) timeCond.$lt = q.toMs;
    filter.createdAt = timeCond;
  }
  const lim = normalizeLimit(q?.limit);
  const docs = await TraderDemoOrder.find(filter).sort({ createdAt: -1 }).limit(lim).lean();
  return docs.map((d) => mapDemoOrder(d as unknown as TraderDemoOrderRecord));
}

/**
 * Takes or renews the right to send a row, in ONE atomic update. It succeeds only when ALL hold:
 * the row is pending or unknown, its `attempts` equals `expectedAttempts`, and its claim is free
 * (`claimedBy` is null), or is this owner's, or is stale (`claimedAt` older than `now - claimStaleMs`).
 * On success it sets `claimedBy = owner`, `claimedAt = now`, `sentAt = now`, `updatedAt = now`, adds 1
 * to `attempts` and returns the updated row. Otherwise it returns null and writes nothing.
 */
export async function claimDemoSend(q: {
  paperOrderId: string;
  owner: string;
  now: number;
  claimStaleMs: number;
  expectedAttempts: number;
}): Promise<TraderDemoOrderRecord | null> {
  assertId('paperOrderId', q?.paperOrderId);
  assertOwnerOrInstanceId('owner', q?.owner);
  assertFiniteNumber('now', q?.now);
  if (typeof q?.claimStaleMs !== 'number' || !Number.isFinite(q.claimStaleMs) || q.claimStaleMs <= 0) {
    throw new RangeError('claimStaleMs must be a finite number above 0');
  }
  if (typeof q?.expectedAttempts !== 'number' || !Number.isInteger(q.expectedAttempts) || q.expectedAttempts < 0) {
    throw new RangeError('expectedAttempts must be a whole number of at least 0');
  }

  const staleCutoff = q.now - q.claimStaleMs;
  const update = {
    $set: {
      claimedBy: q.owner,
      claimedAt: q.now,
      sentAt: q.now,
      updatedAt: q.now,
    },
    $inc: { attempts: 1 },
  };

  const doc = await TraderDemoOrder.findOneAndUpdate(
    {
      paperOrderId: q.paperOrderId,
      status: { $in: ['pending', 'unknown'] as const },
      attempts: q.expectedAttempts,
      $or: [
        { claimedBy: null },
        { claimedBy: q.owner },
        { claimedAt: { $lt: staleCutoff } },
      ],
    },
    update,
    {
      returnDocument: 'after',
    }
  ).lean();
  return doc ? mapDemoOrder(doc as unknown as TraderDemoOrderRecord) : null;
}

/** The fields a result may set. Nothing else can be written through recordDemoResult. */
export interface DemoResultPatch {
  status?: DemoOrderStatus;
  reason?: string | null;
  venueCode?: number | null;
  venueOrderId?: number | null;
  venueStatus?: string | null;
  executedQty?: number | null;
  avgPrice?: number | null;
  venueBid?: number | null;
  venueAsk?: number | null;
  venueT?: number | null;
  late?: boolean;
}

const ALLOWED_PATCH_KEYS = new Set([
  'status',
  'reason',
  'venueCode',
  'venueOrderId',
  'venueStatus',
  'executedQty',
  'avgPrice',
  'venueBid',
  'venueAsk',
  'venueT',
  'late',
]);

/**
 * Writes the outcome of a send, in ONE atomic update that succeeds only when the row is pending or
 * unknown AND `claimedBy` equals `owner`. Sets the patch fields and `updatedAt = now`. A key outside
 * DemoResultPatch, a patch with no key, a value out of its range, or a `filled` or `partial` status
 * without an `executedQty` and an `avgPrice` above 0, is a RangeError before any write. False when no row matched.
 */
export async function recordDemoResult(q: {
  paperOrderId: string;
  owner: string;
  now: number;
  patch: DemoResultPatch;
}): Promise<boolean> {
  assertId('paperOrderId', q?.paperOrderId);
  assertOwnerOrInstanceId('owner', q?.owner);
  assertFiniteNumber('now', q?.now);

  if (!q?.patch || typeof q.patch !== 'object' || Array.isArray(q.patch)) {
    throw new RangeError('patch must be an object');
  }
  const keys = Object.keys(q.patch);
  if (keys.length === 0) {
    throw new RangeError('patch must not be empty');
  }
  for (const k of keys) {
    if (!ALLOWED_PATCH_KEYS.has(k)) {
      throw new RangeError(`Unknown or disallowed patch key: ${k}`);
    }
  }

  const p = q.patch;
  if (p.status !== undefined) {
    if (!DEMO_ORDER_STATUSES.includes(p.status)) {
      throw new RangeError(`status must be one of ${DEMO_ORDER_STATUSES.join(', ')}`);
    }
  }
  if (p.reason !== undefined && p.reason !== null) {
    assertReasonOrCaller('reason', p.reason);
  }
  if (p.venueCode !== undefined && p.venueCode !== null) {
    if (!Number.isSafeInteger(p.venueCode)) {
      throw new RangeError('venueCode must be a whole number or null');
    }
  }
  if (p.venueOrderId !== undefined && p.venueOrderId !== null) {
    if (!Number.isSafeInteger(p.venueOrderId) || p.venueOrderId <= 0) {
      throw new RangeError('venueOrderId must be a whole number above 0 or null');
    }
  }
  if (p.venueStatus !== undefined && p.venueStatus !== null) {
    if (typeof p.venueStatus !== 'string' || p.venueStatus.length > 32) {
      throw new RangeError('venueStatus must be a string of at most 32 characters or null');
    }
  }
  if (p.executedQty !== undefined && p.executedQty !== null) {
    if (assertFiniteNumber('executedQty', p.executedQty) < 0) {
      throw new RangeError('executedQty must be at least 0');
    }
  }
  for (const name of ['avgPrice', 'venueBid', 'venueAsk', 'venueT'] as const) {
    const value = p[name];
    if (value !== undefined && value !== null && assertFiniteNumber(name, value) <= 0) {
      throw new RangeError(`${name} must be above 0 or null`);
    }
  }
  // A fill is never stored without what the venue holds and what it paid: positions are summed from
  // executedQty, and the comparison with the paper fill needs the price.
  if (p.status === 'filled' || p.status === 'partial') {
    if (typeof p.executedQty !== 'number' || !(p.executedQty > 0)) {
      throw new RangeError(`a ${p.status} result needs an executedQty above 0`);
    }
    if (typeof p.avgPrice !== 'number' || !(p.avgPrice > 0)) {
      throw new RangeError(`a ${p.status} result needs an avgPrice above 0`);
    }
  }
  if (p.late !== undefined) {
    if (typeof p.late !== 'boolean') {
      throw new RangeError('late must be a boolean');
    }
  }

  const res = await TraderDemoOrder.updateOne(
    {
      paperOrderId: q.paperOrderId,
      status: { $in: ['pending', 'unknown'] as const },
      claimedBy: q.owner,
    },
    {
      $set: {
        ...p,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Stores the commission of a filled or partial row that has none yet (atomic, commission must be finite and at least 0). False when no row matched. */
export async function setDemoCommission(q: {
  paperOrderId: string;
  commission: number;
  now: number;
}): Promise<boolean> {
  assertId('paperOrderId', q?.paperOrderId);
  if (typeof q?.commission !== 'number' || !Number.isFinite(q.commission) || q.commission < 0) {
    throw new RangeError('commission must be a finite number at least 0');
  }
  assertFiniteNumber('now', q?.now);

  const res = await TraderDemoOrder.updateOne(
    {
      paperOrderId: q.paperOrderId,
      status: { $in: ['filled', 'partial'] as const },
      commission: null,
    },
    {
      $set: {
        commission: q.commission,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Filled or partial rows without a commission, created at or after `fromMs`, oldest first, at most 50. */
export async function listDemoOrdersMissingCommission(q: {
  fromMs: number;
}): Promise<TraderDemoOrderRecord[]> {
  assertFiniteNumber('fromMs', q?.fromMs);
  const docs = await TraderDemoOrder.find({
    status: { $in: ['filled', 'partial'] as const },
    commission: null,
    createdAt: { $gte: q.fromMs },
  })
    .sort({ createdAt: 1 })
    .limit(50)
    .lean();
  return docs.map((d) => mapDemoOrder(d as unknown as TraderDemoOrderRecord));
}

/**
 * What the follower's own rows say the venue holds: per symbol, the sum of `executedQty` over rows
 * whose `executedQty` is above 0, added for a buy and subtracted for a sell, by one aggregation.
 * Each sum is rounded to 8 decimals and symbols whose sum is 0 after rounding are left out. Sorted by symbol.
 */
export async function sumDemoPositions(): Promise<Array<{ symbol: string; qty: number }>> {
  const pipeline = [
    { $match: { executedQty: { $gt: 0 } } },
    {
      $group: {
        _id: '$symbol',
        totalQty: {
          $sum: {
            $cond: [{ $eq: ['$side', 'buy'] }, '$executedQty', { $multiply: [-1, '$executedQty'] }],
          },
        },
      },
    },
    { $sort: { _id: 1 as const } },
  ];
  const rows = await TraderDemoOrder.aggregate<{ _id: string; totalQty: number }>(pipeline);
  const result: Array<{ symbol: string; qty: number }> = [];
  for (const r of rows) {
    const rounded = Math.round(r.totalQty * 1e8) / 1e8;
    if (rounded !== 0) {
      result.push({ symbol: r._id, qty: rounded === 0 ? 0 : rounded });
    }
  }
  return result;
}

/**
 * The sends the daily cap counts: the SUM of `attempts` over rows whose `sentAt` lies in [fromMs, toMs).
 * Every claim adds one to `attempts`, so a row sent three times counts three. It is an upper bound of
 * the orders that reached the venue (a claim taken only to record a result counts too), never less,
 * except after an operator's unhalt, which starts the attempts of open rows again.
 */
export async function countDemoSends(q: { fromMs: number; toMs: number }): Promise<number> {
  assertFiniteNumber('fromMs', q?.fromMs);
  assertFiniteNumber('toMs', q?.toMs);
  if (q.fromMs > q.toMs) {
    throw new RangeError('fromMs must not be after toMs');
  }
  const rows = await TraderDemoOrder.aggregate<{ _id: null; total: number }>([
    { $match: { sentAt: { $gte: q.fromMs, $lt: q.toMs } } },
    { $group: { _id: null, total: { $sum: '$attempts' } } },
  ]);
  const total = rows[0]?.total ?? 0;
  if (!Number.isFinite(total)) {
    throw new RangeError('the attempts of the stored rows do not add up to a number');
  }
  return total;
}

/**
 * The state row, or DEFAULT_DEMO_STATE when none exists (nothing is written).
 * There is one row, kept so by the unique index on `key`. Should that index ever be missing and a
 * second row exist, the read fails closed: the oldest row is returned, and when ANY row is halted the
 * answer is halted, with that row's reason and time.
 */
export async function getDemoState(): Promise<TraderDemoState> {
  const docs = await TraderDemoStateModel.find({ key: TRADER_DEMO_STATE_KEY }).sort({ _id: 1 }).limit(50).lean();
  if (docs.length === 0) {
    return { ...DEFAULT_DEMO_STATE, lastMismatches: [] };
  }
  const states = docs.map((d) => mapDemoState(d as unknown as TraderDemoState));
  const state = states[0];
  if (!state.halted) {
    const halted = states.find((s) => s.halted);
    if (halted) {
      return { ...state, halted: true, haltReason: halted.haltReason, haltedAt: halted.haltedAt };
    }
  }
  return state;
}

/** Upserts the heartbeat: `heartbeatAt = now`, `instanceId`, `enabled`. Changes no other field. */
export async function demoHeartbeat(q: {
  instanceId: string;
  now: number;
  enabled: boolean;
}): Promise<void> {
  assertOwnerOrInstanceId('instanceId', q?.instanceId);
  assertFiniteNumber('now', q?.now);
  if (typeof q?.enabled !== 'boolean') {
    throw new RangeError('enabled must be a boolean');
  }

  const update = {
    $set: {
      heartbeatAt: q.now,
      instanceId: q.instanceId,
      enabled: q.enabled,
    },
    $setOnInsert: {
      key: TRADER_DEMO_STATE_KEY,
      halted: DEFAULT_DEMO_STATE.halted,
      haltReason: DEFAULT_DEMO_STATE.haltReason,
      haltedAt: DEFAULT_DEMO_STATE.haltedAt,
      changedBy: DEFAULT_DEMO_STATE.changedBy,
      changedAt: DEFAULT_DEMO_STATE.changedAt,
      lastReconcileAt: DEFAULT_DEMO_STATE.lastReconcileAt,
      lastReconcileOk: DEFAULT_DEMO_STATE.lastReconcileOk,
      lastMismatches: DEFAULT_DEMO_STATE.lastMismatches,
      flattenRequestedAt: null,
      flattenRequestedBy: null,
      flattenHandledAt: null,
      flattenResult: null,
    },
  };

  try {
    await TraderDemoStateModel.updateOne({ key: TRADER_DEMO_STATE_KEY }, update, { upsert: true });
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      await TraderDemoStateModel.updateOne({ key: TRADER_DEMO_STATE_KEY }, { $set: update.$set });
    } else {
      throw err;
    }
  }
}

/**
 * Halts the follower. Every step is one atomic write that changes the row only when it is not halted
 * yet, so the FIRST reason is kept. Sets `halted: true`, `haltReason`, `haltedAt = now` and, when given, `lastMismatches`.
 * True when this call halted it, false when it was halted already.
 */
export async function haltDemo(q: {
  reason: string;
  now: number;
  mismatches?: DemoMismatch[];
}): Promise<boolean> {
  assertReasonOrCaller('reason', q?.reason);
  assertFiniteNumber('now', q?.now);
  if (q.mismatches !== undefined) {
    assertMismatches(q.mismatches);
  }

  const $set: Record<string, unknown> = {
    halted: true,
    haltReason: q.reason,
    haltedAt: q.now,
  };
  if (q.mismatches !== undefined) {
    $set.lastMismatches = q.mismatches.map((m) => ({
      symbol: m.symbol,
      expected: m.expected,
      actual: m.actual,
    }));
  }

  const $setOnInsert: Record<string, unknown> = {
    key: TRADER_DEMO_STATE_KEY,
    changedBy: DEFAULT_DEMO_STATE.changedBy,
    changedAt: DEFAULT_DEMO_STATE.changedAt,
    heartbeatAt: DEFAULT_DEMO_STATE.heartbeatAt,
    instanceId: DEFAULT_DEMO_STATE.instanceId,
    enabled: DEFAULT_DEMO_STATE.enabled,
    lastReconcileAt: DEFAULT_DEMO_STATE.lastReconcileAt,
    lastReconcileOk: DEFAULT_DEMO_STATE.lastReconcileOk,
    flattenRequestedAt: null,
    flattenRequestedBy: null,
    flattenHandledAt: null,
    flattenResult: null,
  };
  if (q.mismatches === undefined) {
    $setOnInsert.lastMismatches = [];
  }

  // Three plain steps instead of one upsert filtered on `halted: false`: that upsert would INSERT a
  // second state row for a row that is already halted whenever the unique index on `key` is missing
  // (a CLI call before the follower ever ran, since the CLI creates no index).
  // Step 1: the row exists and is not halted.
  // `$ne: true` and not `false`: a row that lacks the field must be halted too.
  const notHalted = { key: TRADER_DEMO_STATE_KEY, halted: { $ne: true } } as const;
  const first = await TraderDemoStateModel.updateOne(notHalted, { $set });
  if (first.matchedCount > 0) return true;

  // Step 2: no row at all: insert it halted. An existing row matches the filter on `key`, so nothing
  // is inserted and nothing is changed.
  try {
    const inserted = await TraderDemoStateModel.updateOne(
      { key: TRADER_DEMO_STATE_KEY },
      { $setOnInsert: { ...$setOnInsert, ...$set } },
      { upsert: true }
    );
    if ((inserted.upsertedCount ?? 0) > 0) return true;
  } catch (err) {
    if (!isDuplicateKeyError(err)) throw err;
  }

  // Step 3: a row appeared between the two steps (a heartbeat, or another halt). Halt it if it is
  // not halted, otherwise the first reason stands.
  const last = await TraderDemoStateModel.updateOne(notHalted, { $set });
  return last.matchedCount > 0;
}

/**
 * Operator only. When the follower is halted: first sets `attempts: 0` on every pending or unknown
 * row (so each may be tried again), then clears the halt on every state row (`halted: false`,
 * `haltReason: null`, `haltedAt: null`, `changedBy = caller`, `changedAt = now`). Returns the new state.
 * When it is not halted nothing is written and the current state is returned.
 *
 * It does NOT touch `claimedBy`, `claimedAt` or `sentAt`. A claim may belong to a send that is in
 * flight, and clearing it would let a second follower send the same order. `sentAt` is how the
 * follower knows a row may have reached the venue and must be asked about before it is sent again:
 * `attempts` alone no longer says so after this reset.
 */
export async function unhaltDemo(q: { caller: string; now: number }): Promise<TraderDemoState> {
  assertReasonOrCaller('caller', q?.caller);
  assertFiniteNumber('now', q?.now);

  const before = await getDemoState();
  if (!before.halted) return before;

  // Rows first: while this runs the follower is still halted and takes no new claim.
  await TraderDemoOrder.updateMany({ status: { $in: ['pending', 'unknown'] } }, { $set: { attempts: 0 } });

  await TraderDemoStateModel.updateMany(
    { key: TRADER_DEMO_STATE_KEY },
    {
      $set: {
        halted: false,
        haltReason: null,
        haltedAt: null,
        changedBy: q.caller,
        changedAt: q.now,
      },
    }
  );
  return getDemoState();
}

/** Stores the last reconcile: `lastReconcileAt = now`, `lastReconcileOk = ok`, `lastMismatches`. Upsert. Never touches `halted`. */
export async function recordDemoReconcile(q: {
  now: number;
  ok: boolean;
  mismatches: DemoMismatch[];
}): Promise<void> {
  assertFiniteNumber('now', q?.now);
  if (typeof q?.ok !== 'boolean') {
    throw new RangeError('ok must be a boolean');
  }
  assertMismatches(q?.mismatches);

  const update = {
    $set: {
      lastReconcileAt: q.now,
      lastReconcileOk: q.ok,
      lastMismatches: q.mismatches.map((m) => ({
        symbol: m.symbol,
        expected: m.expected,
        actual: m.actual,
      })),
    },
    $setOnInsert: {
      key: TRADER_DEMO_STATE_KEY,
      halted: DEFAULT_DEMO_STATE.halted,
      haltReason: DEFAULT_DEMO_STATE.haltReason,
      haltedAt: DEFAULT_DEMO_STATE.haltedAt,
      changedBy: DEFAULT_DEMO_STATE.changedBy,
      changedAt: DEFAULT_DEMO_STATE.changedAt,
      heartbeatAt: DEFAULT_DEMO_STATE.heartbeatAt,
      instanceId: DEFAULT_DEMO_STATE.instanceId,
      enabled: DEFAULT_DEMO_STATE.enabled,
      flattenRequestedAt: null,
      flattenRequestedBy: null,
      flattenHandledAt: null,
      flattenResult: null,
    },
  };

  try {
    await TraderDemoStateModel.updateOne({ key: TRADER_DEMO_STATE_KEY }, update, { upsert: true });
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      await TraderDemoStateModel.updateOne({ key: TRADER_DEMO_STATE_KEY }, { $set: update.$set });
    } else {
      throw err;
    }
  }
}

/**
 * Records an operator's flatten request on every state row: `flattenRequestedAt = now`,
 * `flattenRequestedBy = caller`, `flattenHandledAt = null`, `flattenResult = null`. A request made
 * while an earlier one is pending replaces it. When no state row exists one is created (not halted,
 * with the defaults). Never touches `halted`, `haltReason`, `haltedAt`, `changedBy` or `changedAt`.
 * Returns the new state.
 */
export async function requestDemoFlatten(q: { caller: string; now: number }): Promise<TraderDemoState> {
  assertReasonOrCaller('caller', q?.caller);
  assertFiniteNumber('now', q?.now);

  const update = {
    $set: {
      flattenRequestedAt: q.now,
      flattenRequestedBy: q.caller,
      flattenHandledAt: null,
      flattenResult: null,
    },
  };

  const res = await TraderDemoStateModel.updateMany({ key: TRADER_DEMO_STATE_KEY }, update);
  if (res.matchedCount === 0) {
    const $setOnInsert = {
      key: TRADER_DEMO_STATE_KEY,
      halted: DEFAULT_DEMO_STATE.halted,
      haltReason: DEFAULT_DEMO_STATE.haltReason,
      haltedAt: DEFAULT_DEMO_STATE.haltedAt,
      changedBy: DEFAULT_DEMO_STATE.changedBy,
      changedAt: DEFAULT_DEMO_STATE.changedAt,
      heartbeatAt: DEFAULT_DEMO_STATE.heartbeatAt,
      instanceId: DEFAULT_DEMO_STATE.instanceId,
      enabled: DEFAULT_DEMO_STATE.enabled,
      lastReconcileAt: DEFAULT_DEMO_STATE.lastReconcileAt,
      lastReconcileOk: DEFAULT_DEMO_STATE.lastReconcileOk,
      lastMismatches: DEFAULT_DEMO_STATE.lastMismatches,
      flattenRequestedAt: q.now,
      flattenRequestedBy: q.caller,
      flattenHandledAt: null,
      flattenResult: null,
    };
    try {
      await TraderDemoStateModel.updateOne(
        { key: TRADER_DEMO_STATE_KEY },
        { $setOnInsert },
        { upsert: true }
      );
    } catch (err) {
      if (isDuplicateKeyError(err)) {
        await TraderDemoStateModel.updateMany({ key: TRADER_DEMO_STATE_KEY }, update);
      } else {
        throw err;
      }
    }
  }

  return getDemoState();
}

/**
 * Marks ONE flatten request as handled: `flattenHandledAt = now`, `flattenResult = result`, on every
 * state row whose `flattenRequestedAt` equals `requestedAt` and that has no handled time at or after
 * it. True when a row matched. A request that replaced the one the caller worked on is left pending:
 * it gets its own run. Never touches any other field.
 */
export async function markDemoFlattenHandled(q: {
  now: number;
  result: DemoFlattenResult;
  requestedAt: number;
}): Promise<boolean> {
  assertFiniteNumber('now', q?.now);
  assertFiniteNumber('requestedAt', q?.requestedAt);
  if (!DEMO_FLATTEN_RESULTS.includes(q?.result)) {
    throw new RangeError(`result must be one of ${DEMO_FLATTEN_RESULTS.join(', ')}`);
  }

  const filter = {
    key: TRADER_DEMO_STATE_KEY as typeof TRADER_DEMO_STATE_KEY,
    flattenRequestedAt: q.requestedAt,
    $or: [
      { flattenHandledAt: null },
      { $expr: { $lt: ['$flattenHandledAt', '$flattenRequestedAt'] } },
    ],
  };

  const update = {
    $set: {
      flattenHandledAt: q.now,
      flattenResult: q.result,
    },
  };

  const res = await TraderDemoStateModel.updateMany(filter, update);
  return res.matchedCount > 0;
}
