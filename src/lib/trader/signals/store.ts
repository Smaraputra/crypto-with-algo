import { TraderSignal } from '@/lib/models/trader-signal';
import { TraderSignalPost } from '@/lib/models/trader-signal-post';
import { TraderSignalStateModel } from '@/lib/models/trader-signal-state';
import { assertId, normalizeLimit } from '@/lib/trader/store';
import {
  DEFAULT_SIGNAL_STATE,
  SIGNAL_LEVEL_KEYS,
  SIGNAL_MODES,
  SIGNAL_POST_STATUSES,
  TRADER_SIGNAL_STATE_KEY,
  type SignalClose,
  type SignalEntryKind,
  type SignalLevels,
  type SignalManaged,
  type SignalMode,
  type SignalPostStatus,
  type SignalReasons,
  type SignalTouches,
  type TraderSignalPostRecord,
  type TraderSignalRecord,
  type TraderSignalState,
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

function assertCaller(name: string, value: unknown): string {
  if (typeof value !== 'string' || value.length < 1 || value.length > 64) {
    throw new RangeError(`${name} must be a string of 1 to 64 characters`);
  }
  return value;
}

function assertMessageId(name: string, value: unknown): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value <= 0) {
    throw new RangeError(`${name} must be a whole number above 0`);
  }
  return value;
}

function assertPositivePrice(name: string, value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) {
    throw new RangeError(`${name} must be a finite number above 0`);
  }
  return value;
}

function assertFinitePercentage(name: string, value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new RangeError(`${name} must be a finite number`);
  }
  return value;
}

function assertMode(value: unknown): SignalMode {
  if (typeof value !== 'string' || !(SIGNAL_MODES as readonly string[]).includes(value)) {
    throw new RangeError(`mode must be one of ${SIGNAL_MODES.join(', ')}`);
  }
  return value as SignalMode;
}

function assertLevels(levels: unknown): SignalLevels {
  if (!levels || typeof levels !== 'object') {
    throw new RangeError('levels must be an object');
  }
  const l = levels as Record<string, unknown>;
  assertFinitePercentage('levels.unitPct', l.unitPct);
  assertFinitePercentage('levels.sl1Pct', l.sl1Pct);
  assertFinitePercentage('levels.sl2Pct', l.sl2Pct);
  assertFinitePercentage('levels.tp1Pct', l.tp1Pct);
  assertFinitePercentage('levels.tp2Pct', l.tp2Pct);
  if (typeof l.flooredOrCapped !== 'boolean') {
    throw new RangeError('levels.flooredOrCapped must be a boolean');
  }
  if (typeof l.bars !== 'number' || !Number.isInteger(l.bars) || l.bars < 1) {
    throw new RangeError('levels.bars must be a positive integer');
  }
  if (typeof l.tick !== 'number' || !Number.isFinite(l.tick) || l.tick <= 0) {
    throw new RangeError('levels.tick must be a positive finite number');
  }
  assertPositivePrice('levels.tp1', l.tp1);
  assertPositivePrice('levels.tp2', l.tp2);
  assertPositivePrice('levels.sl1', l.sl1);
  assertPositivePrice('levels.sl2', l.sl2);
  return levels as SignalLevels;
}

function assertReasons(reasons: unknown): SignalReasons {
  if (!reasons || typeof reasons !== 'object') {
    throw new RangeError('reasons must be an object');
  }
  const r = reasons as Record<string, unknown>;
  if (!Array.isArray(r.lines)) {
    throw new RangeError('reasons.lines must be an array');
  }
  for (const line of r.lines) {
    if (typeof line !== 'string') {
      throw new RangeError('reasons.lines member must be a string');
    }
  }
  if (r.source !== 'recomputed' && r.source !== 'categories') {
    throw new RangeError("reasons.source must be 'recomputed' or 'categories'");
  }
  if (r.parityOk !== null && typeof r.parityOk !== 'boolean') {
    throw new RangeError('reasons.parityOk must be a boolean or null');
  }
  if (r.dScore !== null && (typeof r.dScore !== 'number' || !Number.isFinite(r.dScore))) {
    throw new RangeError('reasons.dScore must be a finite number or null');
  }
  return reasons as SignalReasons;
}

function assertTouches(touches: unknown): SignalTouches {
  if (!touches || typeof touches !== 'object') {
    throw new RangeError('touches must be an object');
  }
  const t = touches as Record<string, unknown>;
  for (const key of ['tp1T', 'tp2T', 'sl1T', 'sl2T'] as const) {
    const v = t[key];
    if (v !== null && (typeof v !== 'number' || !Number.isFinite(v))) {
      throw new RangeError(`touches.${key} must be null or finite`);
    }
  }
  if (!Array.isArray(t.ambiguous)) {
    throw new RangeError('touches.ambiguous must be an array');
  }
  for (const k of t.ambiguous as unknown[]) {
    if (typeof k !== 'string' || !(SIGNAL_LEVEL_KEYS as readonly string[]).includes(k)) {
      throw new RangeError(`touches.ambiguous member must be one of ${SIGNAL_LEVEL_KEYS.join(', ')}`);
    }
  }
  return touches as SignalTouches;
}

function assertClose(closed: unknown): SignalClose {
  if (!closed || typeof closed !== 'object') {
    throw new RangeError('closed must be an object');
  }
  const c = closed as Record<string, unknown>;
  assertFiniteNumber('closed.exitT', c.exitT);
  assertPositivePrice('closed.exitPrice', c.exitPrice);
  if (c.exitReason !== null && typeof c.exitReason !== 'string') {
    throw new RangeError('closed.exitReason must be a string or null');
  }
  // Null means not measured; any other value must be a finite number.
  if (c.realisedPnl !== null) assertFiniteNumber('closed.realisedPnl', c.realisedPnl);
  if (c.grossPct !== null) assertFinitePercentage('closed.grossPct', c.grossPct);
  if (c.exitKind !== undefined && c.exitKind !== null && c.exitKind !== 'limit' && c.exitKind !== 'market') {
    throw new RangeError("closed.exitKind must be 'limit', 'market' or null");
  }
  return closed as SignalClose;
}

const ENTRY_KINDS: readonly SignalEntryKind[] = ['limit', 'fallback', 'reentry', 'market', 'unknown'];

/** A row's `managed` field: null, or the stop price (null or above 0) and a known entry kind. Else a RangeError. */
function assertManaged(managed: unknown): SignalManaged | null {
  if (managed === null || managed === undefined) {
    return null;
  }
  if (typeof managed !== 'object') {
    throw new RangeError('managed must be an object or null');
  }
  const m = managed as Record<string, unknown>;
  if (m.stopPrice !== null && m.stopPrice !== undefined && (typeof m.stopPrice !== 'number' || !Number.isFinite(m.stopPrice) || m.stopPrice <= 0)) {
    throw new RangeError('managed.stopPrice must be null or a finite number above 0');
  }
  if (m.targetPrice !== null && m.targetPrice !== undefined && (typeof m.targetPrice !== 'number' || !Number.isFinite(m.targetPrice) || m.targetPrice <= 0)) {
    throw new RangeError('managed.targetPrice must be absent, null or a finite number above 0');
  }
  if (typeof m.entryKind !== 'string' || !(ENTRY_KINDS as readonly string[]).includes(m.entryKind)) {
    throw new RangeError(`managed.entryKind must be one of ${ENTRY_KINDS.join(', ')}`);
  }
  return managed as SignalManaged;
}

function isDuplicateKeyError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  return (err as { code?: number }).code === 11000;
}

function mapSignal(doc: TraderSignalRecord): TraderSignalRecord {
  return {
    positionId: doc.positionId,
    book: doc.book,
    ruleId: doc.ruleId,
    engineVersion: doc.engineVersion,
    symbol: doc.symbol,
    side: doc.side,
    signalBarT: doc.signalBarT,
    entryT: doc.entryT,
    entryPrice: doc.entryPrice,
    score: doc.score ?? null,
    engineReason: doc.engineReason ?? null,
    timeStopAt: doc.timeStopAt ?? null,
    levels: doc.levels
      ? {
          unitPct: doc.levels.unitPct,
          sl1Pct: doc.levels.sl1Pct,
          sl2Pct: doc.levels.sl2Pct,
          tp1Pct: doc.levels.tp1Pct,
          tp2Pct: doc.levels.tp2Pct,
          flooredOrCapped: Boolean(doc.levels.flooredOrCapped),
          bars: doc.levels.bars,
          tick: doc.levels.tick,
          tp1: doc.levels.tp1,
          tp2: doc.levels.tp2,
          sl1: doc.levels.sl1,
          sl2: doc.levels.sl2,
        }
      : null,
    managed: doc.managed
      ? {
          stopPrice: doc.managed.stopPrice ?? null,
          ...(typeof doc.managed.targetPrice === 'number' ? { targetPrice: doc.managed.targetPrice } : {}),
          entryKind: doc.managed.entryKind,
        }
      : null,
    reasons: doc.reasons
      ? {
          lines: [...doc.reasons.lines],
          source: doc.reasons.source,
          parityOk: doc.reasons.parityOk ?? null,
          dScore: doc.reasons.dScore ?? null,
        }
      : null,
    firstSeenAt: doc.firstSeenAt,
    postable: doc.postable,
    trackedUntil: doc.trackedUntil,
    touches: {
      tp1T: doc.touches?.tp1T ?? null,
      tp2T: doc.touches?.tp2T ?? null,
      sl1T: doc.touches?.sl1T ?? null,
      sl2T: doc.touches?.sl2T ?? null,
      ambiguous: doc.touches?.ambiguous ? [...doc.touches.ambiguous] : [],
    },
    closed: doc.closed
      ? {
          exitT: doc.closed.exitT,
          exitPrice: doc.closed.exitPrice,
          exitReason: doc.closed.exitReason ?? null,
          realisedPnl: doc.closed.realisedPnl,
          grossPct: doc.closed.grossPct,
          exitKind: doc.closed.exitKind ?? null,
        }
      : null,
    demo: {
      entryAvg: doc.demo?.entryAvg ?? null,
      exitAvg: doc.demo?.exitAvg ?? null,
    },
    finished: Boolean(doc.finished),
    createdAt: doc.createdAt,
    updatedAt: doc.updatedAt,
  };
}

function mapSignalPost(doc: TraderSignalPostRecord): TraderSignalPostRecord {
  return {
    postKey: doc.postKey,
    positionId: doc.positionId ?? null,
    kind: doc.kind,
    text: doc.text,
    replyToKey: doc.replyToKey ?? null,
    status: doc.status,
    notBefore: doc.notBefore,
    claimedBy: doc.claimedBy ?? null,
    claimedAt: doc.claimedAt ?? null,
    attempts: doc.attempts ?? 0,
    messageId: doc.messageId ?? null,
    sentAt: doc.sentAt ?? null,
    lastError: doc.lastError ?? null,
    createdAt: doc.createdAt,
    updatedAt: doc.updatedAt,
  };
}

function mapSignalState(doc: TraderSignalState): TraderSignalState {
  return {
    key: TRADER_SIGNAL_STATE_KEY,
    heartbeatAt: doc.heartbeatAt ?? null,
    instanceId: doc.instanceId ?? null,
    mode: doc.mode ?? null,
    muted: Boolean(doc.muted),
    mutedBy: doc.mutedBy ?? null,
    mutedAt: doc.mutedAt ?? null,
    sinceT: doc.sinceT ?? null,
    legendMessageId: doc.legendMessageId ?? null,
    lastSendOkAt: doc.lastSendOkAt ?? null,
    lastError: doc.lastError ?? null,
  };
}

async function applySignalStateUpdate(setFields: Record<string, unknown>): Promise<void> {
  const res = await TraderSignalStateModel.updateMany(
    { key: TRADER_SIGNAL_STATE_KEY },
    { $set: setFields }
  );
  if (res.matchedCount === 0) {
    const $setOnInsert = {
      ...DEFAULT_SIGNAL_STATE,
      ...setFields,
    };
    try {
      await TraderSignalStateModel.updateOne(
        { key: TRADER_SIGNAL_STATE_KEY },
        { $setOnInsert },
        { upsert: true }
      );
    } catch (err) {
      if (isDuplicateKeyError(err)) {
        await TraderSignalStateModel.updateMany(
          { key: TRADER_SIGNAL_STATE_KEY },
          { $set: setFields }
        );
      } else {
        throw err;
      }
    }
  }
}

export async function ensureSignalIndexes(): Promise<void> {
  await Promise.all([
    TraderSignal.createIndexes(),
    TraderSignalPost.createIndexes(),
    TraderSignalStateModel.createIndexes(),
  ]);
}

// ---- signals ----

/** False when a row for that position already exists. */
export async function insertSignal(rec: TraderSignalRecord): Promise<boolean> {
  assertId('positionId', rec?.positionId);
  assertManaged(rec?.managed);
  try {
    await TraderSignal.create(rec);
    return true;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      return false;
    }
    throw err;
  }
}

export async function getSignal(positionId: string): Promise<TraderSignalRecord | null> {
  assertId('positionId', positionId);
  const doc = await TraderSignal.findOne({ positionId }).lean();
  return doc ? mapSignal(doc as unknown as TraderSignalRecord) : null;
}

/** The rows of these positions (at most 1000 ids, else a RangeError). */
export async function getSignalsByPositionIds(positionIds: readonly string[]): Promise<TraderSignalRecord[]> {
  if (!Array.isArray(positionIds)) {
    throw new RangeError('positionIds must be an array');
  }
  if (positionIds.length > 1000) {
    throw new RangeError(`positionIds cannot exceed 1000 items, got ${positionIds.length}`);
  }
  if (positionIds.length === 0) {
    return [];
  }
  for (const id of positionIds) {
    assertId('positionId', id);
  }
  const docs = await TraderSignal.find({ positionId: { $in: positionIds } }).lean();
  return docs.map((d) => mapSignal(d as unknown as TraderSignalRecord));
}

/** Newest entry first. `limit` through normalizeLimit. */
export async function listSignals(q?: {
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<TraderSignalRecord[]> {
  const filter: Record<string, unknown> = {};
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
    filter.entryT = timeCond;
  }
  const lim = normalizeLimit(q?.limit);
  const docs = await TraderSignal.find(filter).sort({ entryT: -1 }).limit(lim).lean();
  return docs.map((d) => mapSignal(d as unknown as TraderSignalRecord));
}

/** Rows with `finished: false`, oldest entry first, at most 200. */
export async function listUnfinishedSignals(): Promise<TraderSignalRecord[]> {
  const docs = await TraderSignal.find({ finished: false })
    .sort({ entryT: 1 })
    .limit(200)
    .lean();
  return docs.map((d) => mapSignal(d as unknown as TraderSignalRecord));
}

const BOOK_REGEX = /^[A-Za-z0-9_-]{1,64}$/;

/** The most closed signals `listClosedSignals` reads. At this count a record covers the newest signals only. */
export const CLOSED_SIGNALS_READ_CAP = 5000;

/**
 * The rows with `closed` set, oldest first (for the running record). With `book` only the rows of
 * that book: a signal belongs to the rule of its book, and each rule's record counts its own
 * signals. Past CLOSED_SIGNALS_READ_CAP rows it is the NEWEST ones that are read, so the signal
 * that closed last is always counted.
 */
export async function listClosedSignals(q?: { book?: string }): Promise<TraderSignalRecord[]> {
  const filter: Record<string, unknown> = { closed: { $ne: null } };
  if (q?.book !== undefined) {
    if (typeof q.book !== 'string' || !BOOK_REGEX.test(q.book)) {
      throw new RangeError('book must match /^[A-Za-z0-9_-]{1,64}$/');
    }
    filter.book = q.book;
  }
  const docs = await TraderSignal.find(filter)
    .sort({ entryT: -1 })
    .limit(CLOSED_SIGNALS_READ_CAP)
    .lean();
  return docs.reverse().map((d) => mapSignal(d as unknown as TraderSignalRecord));
}

/** Sets the levels ONLY when the row has none. True when it wrote. */
export async function setSignalLevels(q: {
  positionId: string;
  levels: SignalLevels;
  now: number;
}): Promise<boolean> {
  assertId('positionId', q?.positionId);
  assertFiniteNumber('now', q?.now);
  assertLevels(q?.levels);

  const res = await TraderSignal.updateOne(
    { positionId: q.positionId, levels: null },
    {
      $set: {
        levels: q.levels,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Sets the reasons ONLY when the row has none. True when it wrote. */
export async function setSignalReasons(q: {
  positionId: string;
  reasons: SignalReasons;
  now: number;
}): Promise<boolean> {
  assertId('positionId', q?.positionId);
  assertFiniteNumber('now', q?.now);
  assertReasons(q?.reasons);

  const res = await TraderSignal.updateOne(
    { positionId: q.positionId, reasons: null },
    {
      $set: {
        reasons: q.reasons,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Writes the touches and `trackedUntil` ONLY when `trackedUntil` is greater than the stored one (tracking never goes back). True when it wrote. */
export async function recordSignalTouches(q: {
  positionId: string;
  touches: SignalTouches;
  trackedUntil: number;
  now: number;
}): Promise<boolean> {
  assertId('positionId', q?.positionId);
  assertFiniteNumber('trackedUntil', q?.trackedUntil);
  assertFiniteNumber('now', q?.now);
  assertTouches(q?.touches);

  const res = await TraderSignal.updateOne(
    { positionId: q.positionId, trackedUntil: { $lt: q.trackedUntil } },
    {
      $set: {
        touches: q.touches,
        trackedUntil: q.trackedUntil,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Sets one of the demo fills ONLY when that field is null. True when it wrote. */
export async function setSignalDemoFill(q: {
  positionId: string;
  which: 'entryAvg' | 'exitAvg';
  price: number;
  now: number;
}): Promise<boolean> {
  assertId('positionId', q?.positionId);
  assertFiniteNumber('now', q?.now);
  if (q?.which !== 'entryAvg' && q?.which !== 'exitAvg') {
    throw new RangeError("which must be 'entryAvg' or 'exitAvg'");
  }
  assertPositivePrice('price', q?.price);

  const res = await TraderSignal.updateOne(
    { positionId: q.positionId, [`demo.${q.which}`]: null },
    {
      $set: {
        [`demo.${q.which}`]: q.price,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Records the close ONLY when the row has none. True when it wrote. */
export async function closeSignal(q: {
  positionId: string;
  closed: SignalClose;
  now: number;
}): Promise<boolean> {
  assertId('positionId', q?.positionId);
  assertFiniteNumber('now', q?.now);
  assertClose(q?.closed);

  const res = await TraderSignal.updateOne(
    { positionId: q.positionId, closed: null },
    {
      $set: {
        closed: q.closed,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Sets `finished: true`. True when the row existed and was not finished. */
export async function finishSignal(q: { positionId: string; now: number }): Promise<boolean> {
  assertId('positionId', q?.positionId);
  assertFiniteNumber('now', q?.now);

  const res = await TraderSignal.updateOne(
    { positionId: q.positionId, finished: false },
    {
      $set: {
        finished: true,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

// ---- posts (the outbox) ----

/** False when a post with that key already exists: the caller did not create it and must not act on it. */
export async function insertSignalPost(rec: TraderSignalPostRecord): Promise<boolean> {
  assertId('postKey', rec?.postKey);
  try {
    await TraderSignalPost.create(rec);
    return true;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      return false;
    }
    throw err;
  }
}

export async function getSignalPost(postKey: string): Promise<TraderSignalPostRecord | null> {
  assertId('postKey', postKey);
  const doc = await TraderSignalPost.findOne({ postKey }).lean();
  return doc ? mapSignalPost(doc as unknown as TraderSignalPostRecord) : null;
}

/** Oldest first */
export async function listSignalPosts(q: { positionId: string }): Promise<TraderSignalPostRecord[]> {
  assertId('positionId', q?.positionId);
  const docs = await TraderSignalPost.find({ positionId: q.positionId })
    .sort({ createdAt: 1 })
    .lean();
  return docs.map((d) => mapSignalPost(d as unknown as TraderSignalPostRecord));
}

/** Posts whose status is 'pending' or 'unknown' and whose `notBefore` is at or before `now`, oldest `createdAt` first (posts of one instant in the order they were inserted), at most `limit` (default 20). */
export async function listDueSignalPosts(q: {
  now: number;
  limit?: number;
}): Promise<TraderSignalPostRecord[]> {
  assertFiniteNumber('now', q?.now);
  const lim = q?.limit !== undefined && Number.isFinite(q.limit) ? Math.max(1, Math.floor(q.limit)) : 20;
  const docs = await TraderSignalPost.find({
    status: { $in: ['pending', 'unknown'] },
    notBefore: { $lte: q.now },
  })
    .sort({ createdAt: 1, _id: 1 })
    .limit(lim)
    .lean();
  return docs.map((d) => mapSignalPost(d as unknown as TraderSignalPostRecord));
}

/**
 * Takes the right to send a post, in ONE atomic update that succeeds only when the status is
 * 'pending' or 'unknown' AND `notBefore <= now`. It sets status 'sending', `claimedBy`, `claimedAt`
 * and adds 1 to `attempts`. Returns the updated row, or null.
 *
 * With `expectedAttempts` the claim also needs `attempts` to equal it: a caller that decided from a
 * listed row claims that row and no later state of it (another process may have claimed and
 * released it in between, and then its status means something else).
 */
export async function claimSignalPost(q: {
  postKey: string;
  owner: string;
  now: number;
  expectedAttempts?: number;
}): Promise<TraderSignalPostRecord | null> {
  assertId('postKey', q?.postKey);
  assertOwnerOrInstanceId('owner', q?.owner);
  assertFiniteNumber('now', q?.now);
  if (
    q.expectedAttempts !== undefined &&
    (typeof q.expectedAttempts !== 'number' || !Number.isInteger(q.expectedAttempts) || q.expectedAttempts < 0)
  ) {
    throw new RangeError('expectedAttempts must be a whole number, 0 or above');
  }

  const doc = await TraderSignalPost.findOneAndUpdate(
    {
      postKey: q.postKey,
      status: { $in: ['pending', 'unknown'] },
      notBefore: { $lte: q.now },
      ...(q.expectedAttempts !== undefined ? { attempts: q.expectedAttempts } : {}),
    },
    {
      $set: {
        status: 'sending',
        claimedBy: q.owner,
        claimedAt: q.now,
        updatedAt: q.now,
      },
      $inc: { attempts: 1 },
    },
    { returnDocument: 'after' }
  ).lean();

  return doc ? mapSignalPost(doc as unknown as TraderSignalPostRecord) : null;
}

/** The send succeeded. Writes only when the row is 'sending' and claimed by `owner`: status 'sent', `messageId`, `sentAt`, `lastError: null`. */
export async function recordSignalPostSent(q: {
  postKey: string;
  owner: string;
  messageId: number;
  now: number;
}): Promise<boolean> {
  assertId('postKey', q?.postKey);
  assertOwnerOrInstanceId('owner', q?.owner);
  assertMessageId('messageId', q?.messageId);
  assertFiniteNumber('now', q?.now);

  const res = await TraderSignalPost.updateOne(
    {
      postKey: q.postKey,
      status: 'sending',
      claimedBy: q.owner,
    },
    {
      $set: {
        status: 'sent',
        messageId: q.messageId,
        sentAt: q.now,
        lastError: null,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/**
 * The send did not succeed. Writes only when the row is 'sending' and claimed by `owner`.
 * `status` is 'pending' (Telegram refused for now, try again at `notBefore`), 'unknown' (the outcome
 * is not known, try once more at `notBefore`), 'failed' or 'skipped_old' (final).
 * `notBefore` is required for 'pending' and 'unknown'. `lastError` is cut to 300 characters.
 */
export async function recordSignalPostOutcome(q: {
  postKey: string;
  owner: string;
  now: number;
  status: 'pending' | 'unknown' | 'failed' | 'skipped_old';
  notBefore?: number;
  lastError?: string | null;
}): Promise<boolean> {
  assertId('postKey', q?.postKey);
  assertOwnerOrInstanceId('owner', q?.owner);
  assertFiniteNumber('now', q?.now);

  const allowedStatuses = ['pending', 'unknown', 'failed', 'skipped_old'] as const;
  if (!allowedStatuses.includes(q?.status)) {
    throw new RangeError(`status must be one of ${allowedStatuses.join(', ')}`);
  }
  if (q.status === 'pending' || q.status === 'unknown') {
    if (q.notBefore === undefined || typeof q.notBefore !== 'number' || !Number.isFinite(q.notBefore)) {
      throw new RangeError(`notBefore is required for status '${q.status}'`);
    }
  }
  if (q.notBefore !== undefined) {
    assertFiniteNumber('notBefore', q.notBefore);
  }

  const lastError =
    q.lastError !== undefined && q.lastError !== null ? String(q.lastError).slice(0, 300) : null;

  const $set: Record<string, unknown> = {
    status: q.status,
    lastError,
    updatedAt: q.now,
  };
  if (q.notBefore !== undefined) {
    $set.notBefore = q.notBefore;
  }

  const res = await TraderSignalPost.updateOne(
    {
      postKey: q.postKey,
      status: 'sending',
      claimedBy: q.owner,
    },
    { $set }
  );
  return res.matchedCount === 1;
}

/**
 * A post that is still 'sending' with `claimedAt` older than `now - claimStaleMs` belongs to a
 * process that died in the middle of the call: its outcome is not known. Sets each such row to
 * 'unknown' with `notBefore = now + retryAfterMs`. Returns how many rows it changed.
 */
export async function releaseStaleSignalPosts(q: {
  now: number;
  claimStaleMs: number;
  retryAfterMs: number;
}): Promise<number> {
  assertFiniteNumber('now', q?.now);
  if (typeof q?.claimStaleMs !== 'number' || !Number.isFinite(q.claimStaleMs) || q.claimStaleMs <= 0) {
    throw new RangeError('claimStaleMs must be a finite number above 0');
  }
  if (typeof q?.retryAfterMs !== 'number' || !Number.isFinite(q.retryAfterMs) || q.retryAfterMs < 0) {
    throw new RangeError('retryAfterMs must be a finite number at least 0');
  }

  const staleCutoff = q.now - q.claimStaleMs;
  const res = await TraderSignalPost.updateMany(
    {
      status: 'sending',
      claimedAt: { $lt: staleCutoff },
    },
    {
      $set: {
        status: 'unknown',
        notBefore: q.now + q.retryAfterMs,
        updatedAt: q.now,
      },
    }
  );
  return res.modifiedCount;
}

/** Ends a post that was never claimed: 'pending' or 'unknown' becomes 'skipped_old'. True when it wrote. */
export async function skipSignalPost(q: { postKey: string; now: number }): Promise<boolean> {
  assertId('postKey', q?.postKey);
  assertFiniteNumber('now', q?.now);

  const res = await TraderSignalPost.updateOne(
    {
      postKey: q.postKey,
      status: { $in: ['pending', 'unknown'] },
    },
    {
      $set: {
        status: 'skipped_old',
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}

/** Count per status, every status present (0 when none). */
export async function countSignalPosts(): Promise<Record<SignalPostStatus, number>> {
  const counts = Object.fromEntries(
    SIGNAL_POST_STATUSES.map((status) => [status, 0])
  ) as Record<SignalPostStatus, number>;
  const rows = await TraderSignalPost.aggregate<{ _id: SignalPostStatus; count: number }>([
    { $group: { _id: '$status', count: { $sum: 1 } } },
  ]);
  for (const r of rows) {
    if (r._id in counts) {
      counts[r._id] = r.count;
    }
  }
  return counts;
}

// ---- state ----

/** The state, or DEFAULT_SIGNAL_STATE when no row exists (nothing is written). Reads every row of the key: the oldest row, and `muted` is true when ANY row is muted. */
export async function getSignalState(): Promise<TraderSignalState> {
  const docs = await TraderSignalStateModel.find({ key: TRADER_SIGNAL_STATE_KEY })
    .sort({ _id: 1 })
    .limit(50)
    .lean();
  if (docs.length === 0) {
    return { ...DEFAULT_SIGNAL_STATE };
  }
  const states = docs.map((d) => mapSignalState(d as unknown as TraderSignalState));
  const state = states[0];
  if (!state.muted) {
    const muted = states.find((s) => s.muted);
    if (muted) {
      return { ...state, muted: true, mutedBy: muted.mutedBy, mutedAt: muted.mutedAt };
    }
  }
  return state;
}

/** Upserts `heartbeatAt`, `instanceId`, `mode`. Never touches `muted`, `mutedBy`, `mutedAt`, `sinceT`, `legendMessageId`. */
export async function signalHeartbeat(q: {
  instanceId: string;
  now: number;
  mode: SignalMode;
}): Promise<void> {
  assertOwnerOrInstanceId('instanceId', q?.instanceId);
  assertFiniteNumber('now', q?.now);
  assertMode(q?.mode);

  await applySignalStateUpdate({
    heartbeatAt: q.now,
    instanceId: q.instanceId,
    mode: q.mode,
  });
}

/** Sets `sinceT = now` ONLY when it is null (creating the row when there is none). Returns the stored `sinceT`. */
export async function ensureSignalSince(q: { now: number }): Promise<number> {
  assertFiniteNumber('now', q?.now);

  await TraderSignalStateModel.updateMany(
    { key: TRADER_SIGNAL_STATE_KEY, sinceT: null },
    { $set: { sinceT: q.now } }
  );

  const existing = await TraderSignalStateModel.find({ key: TRADER_SIGNAL_STATE_KEY })
    .sort({ _id: 1 })
    .lean();
  if (existing.length === 0) {
    const $setOnInsert = {
      ...DEFAULT_SIGNAL_STATE,
      sinceT: q.now,
    };
    try {
      await TraderSignalStateModel.updateOne(
        { key: TRADER_SIGNAL_STATE_KEY },
        { $setOnInsert },
        { upsert: true }
      );
    } catch (err) {
      if (isDuplicateKeyError(err)) {
        await TraderSignalStateModel.updateMany(
          { key: TRADER_SIGNAL_STATE_KEY, sinceT: null },
          { $set: { sinceT: q.now } }
        );
      } else {
        throw err;
      }
    }
  }

  const state = await getSignalState();
  return state.sinceT!;
}

/** Mutes or unmutes on every state row (creating one when there is none): `muted`, `mutedBy = caller`, `mutedAt = now`. Returns the new state. */
export async function setSignalMuted(q: {
  muted: boolean;
  caller: string;
  now: number;
}): Promise<TraderSignalState> {
  if (typeof q?.muted !== 'boolean') {
    throw new RangeError('muted must be a boolean');
  }
  assertCaller('caller', q?.caller);
  assertFiniteNumber('now', q?.now);

  await applySignalStateUpdate({
    muted: q.muted,
    mutedBy: q.caller,
    mutedAt: q.now,
  });

  return getSignalState();
}

export async function setSignalLegendMessageId(q: {
  messageId: number;
  now: number;
}): Promise<void> {
  assertMessageId('messageId', q?.messageId);
  assertFiniteNumber('now', q?.now);

  await applySignalStateUpdate({
    legendMessageId: q.messageId,
  });
}

/** `lastSendOkAt = now`, `lastError = null`. */
export async function recordSignalSendOk(q: { now: number }): Promise<void> {
  assertFiniteNumber('now', q?.now);

  await applySignalStateUpdate({
    lastSendOkAt: q.now,
    lastError: null,
  });
}

/** `lastError` cut to 300 characters. */
export async function recordSignalError(q: { error: string; now: number }): Promise<void> {
  if (typeof q?.error !== 'string') {
    throw new RangeError('error must be a string');
  }
  assertFiniteNumber('now', q?.now);

  await applySignalStateUpdate({
    lastError: q.error.slice(0, 300),
  });
}
