import { TraderLiveOrder } from '@/lib/models/trader-live-order';
import { assertSymbol } from '@/lib/trader/store';
import { assertUniqueIndexes, type RequiredIndex } from './index-check';
import {
  LIVE_ORDER_STATUSES,
  LIVE_VENUES,
  type LiveOrderRecord,
  type LiveOrderStatus,
  type LiveVenue,
} from './types';

/** Statuses that can still change. */
export const LIVE_ORDER_OPEN_STATUSES: readonly LiveOrderStatus[] = ['pending', 'unknown', 'working'];

const CLIENT_ID_REGEX = /^[.A-Z:/a-z0-9_-]{1,36}$/;
const TRADE_ID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const OWNER_REGEX = /^[A-Za-z0-9-]{8,64}$/;

function assertVenue(venue: unknown): LiveVenue {
  if (typeof venue !== 'string' || !(LIVE_VENUES as readonly string[]).includes(venue)) {
    throw new RangeError(`venue must be one of ${LIVE_VENUES.join(', ')}`);
  }
  return venue as LiveVenue;
}

function assertClientId(clientId: unknown): string {
  if (typeof clientId !== 'string' || !CLIENT_ID_REGEX.test(clientId)) {
    throw new RangeError('clientId must match /^[.A-Z:/a-z0-9_-]{1,36}$/');
  }
  return clientId;
}

function assertTradeId(tradeId: unknown): string {
  if (typeof tradeId !== 'string' || !TRADE_ID_REGEX.test(tradeId)) {
    throw new RangeError('tradeId must match /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/');
  }
  return tradeId;
}

function assertOwner(owner: unknown): string {
  if (typeof owner !== 'string' || !OWNER_REGEX.test(owner)) {
    throw new RangeError('owner must match /^[A-Za-z0-9-]{8,64}$/');
  }
  return owner;
}

function assertFiniteNumber(name: string, value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new RangeError(`${name} must be a finite number`);
  }
  return value;
}

function assertClaimStaleMs(claimStaleMs: unknown): number {
  if (typeof claimStaleMs !== 'number' || !Number.isFinite(claimStaleMs) || claimStaleMs <= 0) {
    throw new RangeError('claimStaleMs must be a finite number above 0');
  }
  return claimStaleMs;
}

function isDuplicateKeyError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  return (err as { code?: number }).code === 11000;
}

function mapLiveOrder(doc: LiveOrderRecord): LiveOrderRecord {
  return {
    venue: doc.venue,
    clientId: doc.clientId,
    tradeId: doc.tradeId,
    kind: doc.kind,
    symbol: doc.symbol,
    side: doc.side,
    qty: doc.qty,
    reduceOnly: Boolean(doc.reduceOnly),
    triggerPrice: doc.triggerPrice ?? null,
    status: doc.status,
    reason: doc.reason ?? null,
    venueCode: doc.venueCode ?? null,
    venueOrderId: doc.venueOrderId ?? null,
    triggeredOrderId: doc.triggeredOrderId ?? null,
    venueStatus: doc.venueStatus ?? null,
    executedQty: doc.executedQty ?? null,
    avgPrice: doc.avgPrice ?? null,
    venueBid: doc.venueBid ?? null,
    venueAsk: doc.venueAsk ?? null,
    attempts: doc.attempts ?? 0,
    claimedBy: doc.claimedBy ?? null,
    claimedAt: doc.claimedAt ?? null,
    sentAt: doc.sentAt ?? null,
    venueT: doc.venueT ?? null,
    createdAt: doc.createdAt,
    updatedAt: doc.updatedAt,
  };
}

export async function ensureLiveOrderIndexes(): Promise<void> {
  await TraderLiveOrder.createIndexes();
}

/** The unique index the at-most-once rule rests on: one row per venue and client id. */
export const LIVE_ORDER_REQUIRED_INDEXES: readonly RequiredIndex[] = [{ key: { venue: 1, clientId: 1 } }];

/**
 * Throws unless the collection really has the unique index on venue and client id. Without it two
 * rows can exist for one client id, and each can be claimed: two sends of one order.
 */
export async function assertLiveOrderIndexes(): Promise<void> {
  await assertUniqueIndexes(TraderLiveOrder, LIVE_ORDER_REQUIRED_INDEXES);
}

/** Inserts a row. False when a row with that venue and client id exists already. */
export async function insertLiveOrder(rec: LiveOrderRecord): Promise<boolean> {
  if (!rec || typeof rec !== 'object') {
    throw new RangeError('rec must be an object');
  }
  assertVenue(rec.venue);
  assertClientId(rec.clientId);
  assertTradeId(rec.tradeId);
  assertSymbol(rec.symbol);

  if (rec.status !== 'pending') {
    throw new RangeError('status must be pending');
  }
  if (rec.attempts !== 0) {
    throw new RangeError('attempts must be 0');
  }
  if (rec.sentAt !== null) {
    throw new RangeError('sentAt must be null');
  }
  if (rec.claimedBy !== null) {
    throw new RangeError('claimedBy must be null');
  }
  if (rec.claimedAt !== null) {
    throw new RangeError('claimedAt must be null');
  }
  if (typeof rec.qty !== 'number' || !Number.isFinite(rec.qty) || rec.qty <= 0) {
    throw new RangeError('qty must be finite and above 0');
  }

  if (rec.kind === 'entry') {
    if (rec.reduceOnly !== false) {
      throw new RangeError('kind entry needs reduceOnly false');
    }
    if (rec.triggerPrice !== null) {
      throw new RangeError('kind entry needs triggerPrice null');
    }
  } else if (rec.kind === 'exit' || rec.kind === 'flatten') {
    if (rec.reduceOnly !== true) {
      throw new RangeError(`kind ${rec.kind} needs reduceOnly true`);
    }
    if (rec.triggerPrice !== null) {
      throw new RangeError(`kind ${rec.kind} needs triggerPrice null`);
    }
  } else if (rec.kind === 'stop') {
    if (rec.reduceOnly !== true) {
      throw new RangeError('kind stop needs reduceOnly true');
    }
    if (typeof rec.triggerPrice !== 'number' || !Number.isFinite(rec.triggerPrice) || rec.triggerPrice <= 0) {
      throw new RangeError('kind stop needs a finite triggerPrice above 0');
    }
  } else {
    throw new RangeError('unknown order kind');
  }

  try {
    await TraderLiveOrder.create(rec);
    return true;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      return false;
    }
    throw err;
  }
}

export async function getLiveOrder(venue: LiveVenue, clientId: string): Promise<LiveOrderRecord | null> {
  assertVenue(venue);
  assertClientId(clientId);
  const doc = await TraderLiveOrder.findOne({ venue, clientId }).lean();
  return doc ? mapLiveOrder(doc as unknown as LiveOrderRecord) : null;
}

/** Rows of one trade, oldest first (createdAt ascending). */
export async function listLiveOrdersOfTrade(venue: LiveVenue, tradeId: string): Promise<LiveOrderRecord[]> {
  assertVenue(venue);
  assertTradeId(tradeId);
  const docs = await TraderLiveOrder.find({ venue, tradeId }).sort({ createdAt: 1 }).lean();
  return docs.map((d) => mapLiveOrder(d as unknown as LiveOrderRecord));
}

/** Rows whose status is pending, unknown or working, oldest first. */
export async function listOpenLiveOrders(venue: LiveVenue): Promise<LiveOrderRecord[]> {
  assertVenue(venue);
  const docs = await TraderLiveOrder.find({
    venue,
    status: { $in: LIVE_ORDER_OPEN_STATUSES },
  })
    .sort({ createdAt: 1 })
    .lean();
  return docs.map((d) => mapLiveOrder(d as unknown as LiveOrderRecord));
}

/**
 * Takes the right to SEND a row, in ONE atomic update. It succeeds only when ALL hold: the status is
 * 'pending', `sentAt` is null, `attempts` is 0, and the claim is free (`claimedBy` null), this
 * owner's, or stale (`claimedAt` older than `now - claimStaleMs`). On success it sets
 * `claimedBy = owner`, `claimedAt = now`, `sentAt = now`, `attempts = 1`, `updatedAt = now` and
 * returns the updated row. Otherwise null, and nothing is written. A row is sent at most once.
 */
export async function claimLiveSend(q: {
  venue: LiveVenue;
  clientId: string;
  owner: string;
  now: number;
  claimStaleMs: number;
}): Promise<LiveOrderRecord | null> {
  assertVenue(q?.venue);
  assertClientId(q?.clientId);
  assertOwner(q?.owner);
  assertFiniteNumber('now', q?.now);
  assertClaimStaleMs(q?.claimStaleMs);

  const staleCutoff = q.now - q.claimStaleMs;
  const doc = await TraderLiveOrder.findOneAndUpdate(
    {
      venue: q.venue,
      clientId: q.clientId,
      status: 'pending',
      sentAt: null,
      attempts: 0,
      $or: [
        { claimedBy: null },
        { claimedBy: q.owner },
        { claimedAt: { $lt: staleCutoff } },
      ],
    },
    {
      $set: {
        claimedBy: q.owner,
        claimedAt: q.now,
        sentAt: q.now,
        attempts: 1,
        updatedAt: q.now,
      },
    },
    { returnDocument: 'after' }
  ).lean();

  return doc ? mapLiveOrder(doc as unknown as LiveOrderRecord) : null;
}

/**
 * Gives back the right to send, in ONE atomic update, for a send that never left this process: the
 * venue client refused it before any request was made (a pause, a clock it does not trust, writes
 * switched off). It succeeds only for the OWNER of the claim, on a row that is still pending, was
 * claimed once and holds no venue order id. It sets `sentAt = null`, `attempts = 0`,
 * `reason = 'not_sent'` and the code, and keeps the claim. The same client id can then be sent
 * later, so a refusal inside the process never uses up one of a trade's orders.
 *
 * It must NEVER be called for a request that may have reached the venue.
 */
export async function releaseLiveSend(q: {
  venue: LiveVenue;
  clientId: string;
  owner: string;
  now: number;
  venueCode: number | null;
}): Promise<boolean> {
  assertVenue(q?.venue);
  assertClientId(q?.clientId);
  assertOwner(q?.owner);
  assertFiniteNumber('now', q?.now);
  if (q.venueCode !== null && !(typeof q.venueCode === 'number' && Number.isFinite(q.venueCode))) {
    throw new RangeError('venueCode must be a finite number or null');
  }

  const res = await TraderLiveOrder.updateOne(
    {
      venue: q.venue,
      clientId: q.clientId,
      status: 'pending',
      claimedBy: q.owner,
      attempts: 1,
      sentAt: { $ne: null },
      venueOrderId: null,
    },
    {
      $set: {
        sentAt: null,
        attempts: 0,
        reason: 'not_sent',
        venueCode: q.venueCode,
        claimedAt: q.now,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/**
 * Takes over an open row to RESOLVE it (after a restart the rows of the old instance have no owner
 * that still runs). ONE atomic update that succeeds only when the status is pending, unknown or
 * working and the claim is free, this owner's, or stale. It sets `claimedBy`, `claimedAt` and
 * `updatedAt` and NOTHING else: never `sentAt`, never `attempts`.
 */
export async function takeLiveOrder(q: {
  venue: LiveVenue;
  clientId: string;
  owner: string;
  now: number;
  claimStaleMs: number;
}): Promise<LiveOrderRecord | null> {
  assertVenue(q?.venue);
  assertClientId(q?.clientId);
  assertOwner(q?.owner);
  assertFiniteNumber('now', q?.now);
  assertClaimStaleMs(q?.claimStaleMs);

  const staleCutoff = q.now - q.claimStaleMs;
  const doc = await TraderLiveOrder.findOneAndUpdate(
    {
      venue: q.venue,
      clientId: q.clientId,
      status: { $in: LIVE_ORDER_OPEN_STATUSES },
      $or: [
        { claimedBy: null },
        { claimedBy: q.owner },
        { claimedAt: { $lt: staleCutoff } },
      ],
    },
    {
      $set: {
        claimedBy: q.owner,
        claimedAt: q.now,
        updatedAt: q.now,
      },
    },
    { returnDocument: 'after' }
  ).lean();

  return doc ? mapLiveOrder(doc as unknown as LiveOrderRecord) : null;
}

/** The fields a result may set. Nothing else can be written through recordLiveOrderResult. */
export interface LiveOrderResultPatch {
  status?: LiveOrderStatus;
  reason?: string | null;
  venueCode?: number | null;
  venueOrderId?: number | null;
  triggeredOrderId?: number | null;
  venueStatus?: string | null;
  executedQty?: number | null;
  avgPrice?: number | null;
  venueBid?: number | null;
  venueAsk?: number | null;
  venueT?: number | null;
}

const ALLOWED_RESULT_PATCH_KEYS = new Set([
  'status',
  'reason',
  'venueCode',
  'venueOrderId',
  'triggeredOrderId',
  'venueStatus',
  'executedQty',
  'avgPrice',
  'venueBid',
  'venueAsk',
  'venueT',
]);

/**
 * Writes the outcome of a send or of a query, in ONE atomic update that succeeds only when the
 * status is pending, unknown or working AND `claimedBy` equals `owner`. False when no row matched.
 */
export async function recordLiveOrderResult(q: {
  venue: LiveVenue;
  clientId: string;
  owner: string;
  now: number;
  patch: LiveOrderResultPatch;
}): Promise<boolean> {
  assertVenue(q?.venue);
  assertClientId(q?.clientId);
  assertOwner(q?.owner);
  assertFiniteNumber('now', q?.now);

  if (!q?.patch || typeof q.patch !== 'object' || Array.isArray(q.patch)) {
    throw new RangeError('patch must be an object');
  }
  const keys = Object.keys(q.patch);
  if (keys.length === 0) {
    throw new RangeError('patch must not be empty');
  }
  for (const k of keys) {
    if (!ALLOWED_RESULT_PATCH_KEYS.has(k)) {
      throw new RangeError(`Unknown or disallowed patch key: ${k}`);
    }
  }

  const p = q.patch;
  if (p.status !== undefined) {
    if (p.status === 'pending') {
      throw new RangeError('status pending is not allowed in patch');
    }
    if (!(LIVE_ORDER_STATUSES as readonly string[]).includes(p.status)) {
      throw new RangeError(`status must be one of ${LIVE_ORDER_STATUSES.join(', ')}`);
    }
  }

  if (p.reason !== undefined && p.reason !== null) {
    if (typeof p.reason !== 'string' || p.reason.length < 1 || p.reason.length > 64) {
      throw new RangeError('reason must be a string of at most 64 characters');
    }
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

  if (p.triggeredOrderId !== undefined && p.triggeredOrderId !== null) {
    if (!Number.isSafeInteger(p.triggeredOrderId) || p.triggeredOrderId <= 0) {
      throw new RangeError('triggeredOrderId must be a whole number above 0 or null');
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
    const val = p[name];
    if (val !== undefined && val !== null && assertFiniteNumber(name, val) <= 0) {
      throw new RangeError(`${name} must be above 0 or null`);
    }
  }

  if (p.status === 'filled' || p.status === 'partial') {
    if (typeof p.executedQty !== 'number' || !(p.executedQty > 0)) {
      throw new RangeError(`a ${p.status} result needs an executedQty above 0`);
    }
    if (typeof p.avgPrice !== 'number' || !(p.avgPrice > 0)) {
      throw new RangeError(`a ${p.status} result needs an avgPrice above 0`);
    }
  }

  const filter: Record<string, unknown> = {
    venue: q.venue,
    clientId: q.clientId,
    status: { $in: LIVE_ORDER_OPEN_STATUSES },
    claimedBy: q.owner,
  };
  // A row that was never sent holds nothing on the venue. The only outcome it can be given is
  // "rejected" (it was given up). Anything else, a fill above all, needs a send.
  if (p.status !== 'rejected') {
    filter.sentAt = { $ne: null };
  }

  const res = await TraderLiveOrder.updateOne(filter, {
    $set: {
      ...p,
      // Every write of the owner renews its claim, so a stop that rests for hours stays its own.
      claimedAt: q.now,
      updatedAt: q.now,
    },
  });

  return res.matchedCount === 1;
}

/** How many ENTRY rows were sent with fromMs <= sentAt < toMs. */
export async function countLiveEntriesSent(q: { venue: LiveVenue; fromMs: number; toMs: number }): Promise<number> {
  assertVenue(q?.venue);
  assertFiniteNumber('fromMs', q?.fromMs);
  assertFiniteNumber('toMs', q?.toMs);
  if (q.fromMs > q.toMs) {
    throw new RangeError('fromMs must not be after toMs');
  }

  return TraderLiveOrder.countDocuments({
    venue: q.venue,
    kind: 'entry',
    sentAt: { $gte: q.fromMs, $lt: q.toMs },
  });
}
