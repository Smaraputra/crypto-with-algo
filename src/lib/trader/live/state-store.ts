import { TraderLiveStateModel } from '@/lib/models/trader-live-state';
import { assertUniqueIndexes, type RequiredIndex } from './index-check';
import { assertSymbol } from '@/lib/trader/store';
import {
  LIVE_FINDING_KINDS,
  LIVE_FLATTEN_RESULTS,
  LIVE_HALT_REASONS,
  LIVE_VENUES,
  defaultLiveState,
  liveStateKey,
  type LiveFinding,
  type LiveFlattenResult,
  type LiveHaltReason,
  type LiveState,
  type LiveVenue,
} from './types';

const IDENTIFIER_REGEX = /^[A-Za-z0-9-]{8,64}$/;

function assertVenue(venue: unknown): LiveVenue {
  if (typeof venue !== 'string' || !(LIVE_VENUES as readonly string[]).includes(venue)) {
    throw new RangeError(`venue must be one of ${LIVE_VENUES.join(', ')}`);
  }
  return venue as LiveVenue;
}

function assertInstanceId(instanceId: unknown): string {
  if (typeof instanceId !== 'string' || !IDENTIFIER_REGEX.test(instanceId)) {
    throw new RangeError('instanceId must match /^[A-Za-z0-9-]{8,64}$/');
  }
  return instanceId;
}

function assertCaller(caller: unknown): string {
  if (typeof caller !== 'string' || caller.length < 1 || caller.length > 64) {
    throw new RangeError('caller must be a non-empty string of at most 64 characters');
  }
  return caller;
}

function assertFiniteNumber(name: string, value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new RangeError(`${name} must be a finite number`);
  }
  return value;
}

function isDuplicateKeyError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  return (err as { code?: number }).code === 11000;
}

function defaultStateOnInsert(venue: LiveVenue, exclude: readonly (keyof LiveState)[]): Partial<LiveState> {
  const def = defaultLiveState(venue);
  const out: Partial<LiveState> = { ...def };
  for (const key of exclude) {
    delete out[key];
  }
  return out;
}

function mapLiveState(doc: Partial<LiveState>, venue: LiveVenue): LiveState {
  const def = defaultLiveState(venue);
  return {
    key: doc.key ?? def.key,
    venue: (doc.venue ?? venue) as LiveVenue,
    halted: Boolean(doc.halted),
    haltReason: doc.haltReason ?? null,
    haltedAt: doc.haltedAt ?? null,
    changedBy: doc.changedBy ?? null,
    changedAt: doc.changedAt ?? null,
    heartbeatAt: doc.heartbeatAt ?? null,
    instanceId: doc.instanceId ?? null,
    enabled: typeof doc.enabled === 'boolean' ? doc.enabled : null,
    lastReconcileAt: doc.lastReconcileAt ?? null,
    lastReconcileOk: typeof doc.lastReconcileOk === 'boolean' ? doc.lastReconcileOk : null,
    lastFindings: Array.isArray(doc.lastFindings)
      ? doc.lastFindings.map((f: LiveFinding) => ({
          kind: f.kind,
          symbol: f.symbol,
          detail: f.detail,
        }))
      : [],
    nakedSymbols: Array.isArray(doc.nakedSymbols) ? [...doc.nakedSymbols] : [],
    closeSeqCounter: doc.closeSeqCounter ?? def.closeSeqCounter,
    clockOffsetMs:
      typeof doc.clockOffsetMs === 'number' && Number.isFinite(doc.clockOffsetMs)
        ? doc.clockOffsetMs
        : null,
    flattenRequestedAt: doc.flattenRequestedAt ?? null,
    flattenRequestedBy: doc.flattenRequestedBy ?? null,
    flattenHandledAt: doc.flattenHandledAt ?? null,
    flattenResult: doc.flattenResult ?? null,
  };
}

/** The unique index that keeps one state row per venue. */
export const LIVE_STATE_REQUIRED_INDEXES: readonly RequiredIndex[] = [{ key: { key: 1 } }];

/** Throws unless the collection really has the unique index on key. Without it two state rows can exist, and the counter of finished trades can hand out a number twice. */
export async function assertLiveStateIndexes(): Promise<void> {
  await assertUniqueIndexes(TraderLiveStateModel, LIVE_STATE_REQUIRED_INDEXES);
}

export async function ensureLiveStateIndexes(): Promise<void> {
  await TraderLiveStateModel.createIndexes();
}

/** The state row of the venue, or defaultLiveState(venue) when none exists. */
export async function getLiveState(venue: LiveVenue): Promise<LiveState> {
  assertVenue(venue);
  const key = liveStateKey(venue);
  const docs = await TraderLiveStateModel.find({ key }).sort({ _id: 1 }).limit(50).lean();
  if (docs.length === 0) {
    return defaultLiveState(venue);
  }
  const states = docs.map((d) => mapLiveState(d as unknown as LiveState, venue));
  const state = states[0];
  if (!state.halted) {
    const halted = states.find((s) => s.halted);
    if (halted) {
      return { ...state, halted: true, haltReason: halted.haltReason, haltedAt: halted.haltedAt };
    }
  }
  return state;
}

/** Upserts the heartbeat: heartbeatAt = now, instanceId, enabled, clockOffsetMs. Touches no other field of an existing row. */
export async function liveHeartbeat(q: {
  venue: LiveVenue;
  instanceId: string;
  now: number;
  enabled: boolean;
  clockOffsetMs: number | null;
}): Promise<void> {
  assertVenue(q?.venue);
  assertInstanceId(q?.instanceId);
  assertFiniteNumber('now', q?.now);
  if (typeof q?.enabled !== 'boolean') {
    throw new RangeError('enabled must be a boolean');
  }
  if (q?.clockOffsetMs !== null && (typeof q?.clockOffsetMs !== 'number' || !Number.isFinite(q.clockOffsetMs))) {
    throw new RangeError('clockOffsetMs must be null or finite');
  }

  const key = liveStateKey(q.venue);
  const update = {
    $set: {
      heartbeatAt: q.now,
      instanceId: q.instanceId,
      enabled: q.enabled,
      clockOffsetMs: q.clockOffsetMs,
    },
    $setOnInsert: defaultStateOnInsert(q.venue, ['heartbeatAt', 'instanceId', 'enabled', 'clockOffsetMs']),
  };

  try {
    await TraderLiveStateModel.updateOne({ key }, update, { upsert: true });
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      await TraderLiveStateModel.updateOne({ key }, { $set: update.$set });
    } else {
      throw err;
    }
  }
}

/**
 * Halts. True when THIS call set the halt, false when the row was halted already (its first reason
 * and time stay). Done in the three plain steps of haltDemo, for the reason written there.
 */
export async function haltLive(q: {
  venue: LiveVenue;
  reason: LiveHaltReason;
  now: number;
}): Promise<boolean> {
  assertVenue(q?.venue);
  if (typeof q?.reason !== 'string' || !(LIVE_HALT_REASONS as readonly string[]).includes(q.reason)) {
    throw new RangeError(`reason must be one of ${LIVE_HALT_REASONS.join(', ')}`);
  }
  assertFiniteNumber('now', q?.now);

  const key = liveStateKey(q.venue);
  const $set = {
    halted: true,
    haltReason: q.reason,
    haltedAt: q.now,
  };

  const notHalted = { key, halted: { $ne: true } } as const;
  const first = await TraderLiveStateModel.updateOne(notHalted, { $set });
  if (first.matchedCount > 0) return true;

  try {
    const inserted = await TraderLiveStateModel.updateOne(
      { key },
      { $setOnInsert: { ...defaultStateOnInsert(q.venue, ['halted', 'haltReason', 'haltedAt']), ...$set } },
      { upsert: true }
    );
    if ((inserted.upsertedCount ?? 0) > 0) return true;
  } catch (err) {
    if (!isDuplicateKeyError(err)) throw err;
  }

  const last = await TraderLiveStateModel.updateOne(notHalted, { $set });
  return last.matchedCount > 0;
}

/** Clears the halt and records who did it: halted false, haltReason null, haltedAt null, changedBy = caller, changedAt = now. Returns the state after. */
export async function unhaltLive(q: {
  venue: LiveVenue;
  caller: string;
  now: number;
}): Promise<LiveState> {
  assertVenue(q?.venue);
  assertCaller(q?.caller);
  assertFiniteNumber('now', q?.now);

  const before = await getLiveState(q.venue);
  if (!before.halted) return before;

  const key = liveStateKey(q.venue);
  // Only the halt that was read is cleared: one set a moment later, for another reason, stays.
  await TraderLiveStateModel.updateMany(
    { key, halted: true, haltedAt: before.haltedAt, haltReason: before.haltReason },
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
  return getLiveState(q.venue);
}

/** Stores the outcome of a reconcile: lastReconcileAt = now, lastReconcileOk = ok, lastFindings = findings. */
export async function recordLiveReconcile(q: {
  venue: LiveVenue;
  now: number;
  ok: boolean;
  findings: readonly LiveFinding[];
}): Promise<void> {
  assertVenue(q?.venue);
  assertFiniteNumber('now', q?.now);
  if (typeof q?.ok !== 'boolean') {
    throw new RangeError('ok must be a boolean');
  }
  if (!Array.isArray(q?.findings)) {
    throw new RangeError('findings must be an array');
  }

  const mappedFindings: LiveFinding[] = [];
  for (const f of q.findings) {
    if (!f || typeof f !== 'object') {
      throw new RangeError('finding must be an object');
    }
    if (typeof f.kind !== 'string' || !(LIVE_FINDING_KINDS as readonly string[]).includes(f.kind)) {
      throw new RangeError(`finding kind must be one of ${LIVE_FINDING_KINDS.join(', ')}`);
    }
    assertSymbol(f.symbol);
    if (typeof f.detail !== 'string') {
      throw new RangeError('finding detail must be a string');
    }
    mappedFindings.push({
      kind: f.kind,
      symbol: f.symbol,
      detail: f.detail.slice(0, 300),
    });
  }

  const key = liveStateKey(q.venue);
  const update = {
    $set: {
      lastReconcileAt: q.now,
      lastReconcileOk: q.ok,
      lastFindings: mappedFindings,
    },
    $setOnInsert: defaultStateOnInsert(q.venue, ['lastReconcileAt', 'lastReconcileOk', 'lastFindings']),
  };

  try {
    await TraderLiveStateModel.updateOne({ key }, update, { upsert: true });
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      await TraderLiveStateModel.updateOne({ key }, { $set: update.$set });
    } else {
      throw err;
    }
  }
}

/** Stores the coins that hold a position without a confirmed stop (sorted, without repeats). */
export async function setLiveNaked(q: {
  venue: LiveVenue;
  symbols: readonly string[];
  now: number;
}): Promise<void> {
  assertVenue(q?.venue);
  assertFiniteNumber('now', q?.now);
  if (!Array.isArray(q?.symbols)) {
    throw new RangeError('symbols must be an array');
  }
  for (const s of q.symbols) {
    assertSymbol(s);
  }
  const uniqueSorted = Array.from(new Set(q.symbols)).sort();

  const key = liveStateKey(q.venue);
  const update = {
    $set: {
      nakedSymbols: uniqueSorted,
    },
    $setOnInsert: defaultStateOnInsert(q.venue, ['nakedSymbols']),
  };

  try {
    await TraderLiveStateModel.updateOne({ key }, update, { upsert: true });
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      await TraderLiveStateModel.updateOne({ key }, { $set: update.$set });
    } else {
      throw err;
    }
  }
}

/** Adds 1 to closeSeqCounter in ONE atomic upsert and returns the new value: 1 for the first finished trade of a venue. */
export async function nextLiveCloseSeq(q: { venue: LiveVenue; now: number }): Promise<number> {
  assertVenue(q?.venue);
  assertFiniteNumber('now', q?.now);

  const key = liveStateKey(q.venue);
  const setOnInsert = defaultStateOnInsert(q.venue, ['closeSeqCounter']);

  try {
    const doc = await TraderLiveStateModel.findOneAndUpdate(
      { key },
      {
        $inc: { closeSeqCounter: 1 },
        $setOnInsert: setOnInsert,
      },
      {
        upsert: true,
        returnDocument: 'after',
      }
    ).lean();

    return (doc as unknown as LiveState).closeSeqCounter;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      const doc = await TraderLiveStateModel.findOneAndUpdate(
        { key },
        { $inc: { closeSeqCounter: 1 } },
        { returnDocument: 'after' }
      ).lean();
      return (doc as unknown as LiveState).closeSeqCounter;
    }
    throw err;
  }
}

/** Records an operator's flatten request: flattenRequestedAt = now, flattenRequestedBy = caller, flattenHandledAt = null, flattenResult = null. Returns the state after. */
export async function requestLiveFlatten(q: {
  venue: LiveVenue;
  caller: string;
  now: number;
}): Promise<LiveState> {
  assertVenue(q?.venue);
  assertCaller(q?.caller);
  assertFiniteNumber('now', q?.now);

  const key = liveStateKey(q.venue);
  const $set = {
    flattenRequestedAt: q.now,
    flattenRequestedBy: q.caller,
    flattenHandledAt: null,
    flattenResult: null,
  };

  try {
    await TraderLiveStateModel.updateOne(
      { key },
      {
        $set,
        $setOnInsert: defaultStateOnInsert(q.venue, [
          'flattenRequestedAt',
          'flattenRequestedBy',
          'flattenHandledAt',
          'flattenResult',
        ]),
      },
      { upsert: true }
    );
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      await TraderLiveStateModel.updateOne({ key }, { $set });
    } else {
      throw err;
    }
  }

  return getLiveState(q.venue);
}

/**
 * Marks the pending flatten request as handled, in ONE atomic update that matches only while
 * `flattenRequestedAt` equals `requestedAt` and `flattenHandledAt` is null. False when no row
 * matched (a newer request arrived, or it was handled already).
 */
export async function markLiveFlattenHandled(q: {
  venue: LiveVenue;
  requestedAt: number;
  result: LiveFlattenResult;
  now: number;
}): Promise<boolean> {
  assertVenue(q?.venue);
  assertFiniteNumber('requestedAt', q?.requestedAt);
  if (typeof q?.result !== 'string' || !(LIVE_FLATTEN_RESULTS as readonly string[]).includes(q.result)) {
    throw new RangeError(`result must be one of ${LIVE_FLATTEN_RESULTS.join(', ')}`);
  }
  assertFiniteNumber('now', q?.now);

  const key = liveStateKey(q.venue);
  const res = await TraderLiveStateModel.updateOne(
    {
      key,
      flattenRequestedAt: q.requestedAt,
      flattenHandledAt: null,
    },
    {
      $set: {
        flattenHandledAt: q.now,
        flattenResult: q.result,
      },
    }
  );

  return res.matchedCount === 1;
}
