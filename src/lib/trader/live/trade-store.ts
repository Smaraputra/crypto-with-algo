import { TraderLiveTrade } from '@/lib/models/trader-live-trade';
import { assertSymbol } from '@/lib/trader/store';
import { assertUniqueIndexes, type RequiredIndex } from './index-check';
import {
  LIVE_ACTIVE_PHASES,
  LIVE_CLOSE_CAUSES,
  LIVE_END_REASONS,
  LIVE_PHASES,
  LIVE_VENUES,
  type LiveCloseCause,
  type LiveEndReason,
  type LivePhase,
  type LiveTradeRecord,
  type LiveTradeResult,
  type LiveTradeStop,
  type LiveVenue,
} from './types';

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

function assertVenue(venue: unknown): LiveVenue {
  if (typeof venue !== 'string' || !(LIVE_VENUES as readonly string[]).includes(venue)) {
    throw new RangeError(`venue must be one of ${LIVE_VENUES.join(', ')}`);
  }
  return venue as LiveVenue;
}

function assertTradeId(name: string, tradeId: unknown): string {
  if (typeof tradeId !== 'string' || !UUID_REGEX.test(tradeId)) {
    throw new RangeError(`${name} must match /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/`);
  }
  return tradeId;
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

function mapLiveTrade(doc: LiveTradeRecord): LiveTradeRecord {
  return {
    venue: doc.venue,
    tradeId: doc.tradeId,
    book: doc.book,
    ruleId: doc.ruleId,
    engineVersion: doc.engineVersion,
    symbol: doc.symbol,
    side: doc.side,
    paper: {
      entryPrice: doc.paper.entryPrice,
      entryT: doc.paper.entryT,
      qty: doc.paper.qty,
      stopPrice: doc.paper.stopPrice,
      signalBarT: doc.paper.signalBarT ?? null,
      reason: doc.paper.reason ?? null,
    },
    active: Boolean(doc.active),
    phase: doc.phase,
    endReason: doc.endReason ?? null,
    plan: doc.plan
      ? {
          touch: doc.plan.touch,
          stopPrice: doc.plan.stopPrice,
          stopDistance: doc.plan.stopDistance,
          buffer: doc.plan.buffer,
          required: doc.plan.required,
          mmr: doc.plan.mmr,
          bracketMaxLeverage: doc.plan.bracketMaxLeverage,
          bracketNotionalCap: doc.plan.bracketNotionalCap,
          leverage: doc.plan.leverage,
          availableBalance: doc.plan.availableBalance,
          marginInUse: doc.plan.marginInUse,
          sizingBalance: doc.plan.sizingBalance,
          baseMargin: doc.plan.baseMargin,
          recoveryNotional: doc.plan.recoveryNotional,
          margin: doc.plan.margin,
          capped: Boolean(doc.plan.capped),
          notional: doc.plan.notional,
          qty: doc.plan.qty,
        }
      : null,
    recovery: doc.recovery
      ? {
          fromTradeId: doc.recovery.fromTradeId,
          loss: doc.recovery.loss,
        }
      : null,
    leverageConfirmed: doc.leverageConfirmed ?? null,
    leverageConfirmedAt: doc.leverageConfirmedAt ?? null,
    entry: doc.entry
      ? {
          qty: doc.entry.qty,
          avgPrice: doc.entry.avgPrice,
          t: doc.entry.t,
        }
      : null,
    stop: doc.stop
      ? {
          clientAlgoId: doc.stop.clientAlgoId,
          algoId: doc.stop.algoId ?? null,
          triggerPrice: doc.stop.triggerPrice,
          qty: doc.stop.qty,
          seq: doc.stop.seq,
          confirmedAt: doc.stop.confirmedAt ?? null,
        }
      : null,
    venueLiqPrice: doc.venueLiqPrice ?? null,
    closeCause: doc.closeCause ?? null,
    closeStartedAt: doc.closeStartedAt ?? null,
    flatAt: doc.flatAt ?? null,
    closeSeq: doc.closeSeq ?? null,
    result: doc.result
      ? {
          pnl: doc.result.pnl,
          commission: doc.result.commission,
          funding: doc.result.funding,
          net: doc.result.net,
          fills: doc.result.fills,
          unmatchedFills: doc.result.unmatchedFills,
          fundingMissing: Boolean(doc.result.fundingMissing),
          readAt: doc.result.readAt,
        }
      : null,
    createdAt: doc.createdAt,
    updatedAt: doc.updatedAt,
  };
}

export async function ensureLiveTradeIndexes(): Promise<void> {
  await TraderLiveTrade.createIndexes();
}

/** The unique indexes the rules of this store rest on. */
export const LIVE_TRADE_REQUIRED_INDEXES: readonly RequiredIndex[] = [
  { key: { venue: 1, tradeId: 1 } },
  { key: { venue: 1, symbol: 1 }, partial: { active: true } },
  { key: { venue: 1, 'recovery.fromTradeId': 1 }, partial: { 'recovery.fromTradeId': { $type: 'string' } } },
  { key: { venue: 1, closeSeq: 1 }, partial: { closeSeq: { $type: 'number' } } },
];

/**
 * Throws unless the collection really has every unique index of LIVE_TRADE_REQUIRED_INDEXES.
 * The follower calls it after ensureLiveTradeIndexes and does not run without it: without those
 * indexes two active trades on one coin can both be inserted.
 */
export async function assertLiveTradeIndexes(): Promise<void> {
  await assertUniqueIndexes(TraderLiveTrade, LIVE_TRADE_REQUIRED_INDEXES);
}

/**
 * The moves a trade may make. A finished trade (closed or ended) never moves again. A trade ends
 * as "never opened" only before it held anything. `protected` goes back to `open` when its stop
 * was lost, so that the next stop is placed.
 */
export const LIVE_PHASE_MOVES: Readonly<Record<LivePhase, readonly LivePhase[]>> = {
  planned: ['entering', 'ended'],
  entering: ['open', 'ended'],
  open: ['protected', 'closing'],
  protected: ['open', 'closing'],
  closing: ['closed'],
  closed: [],
  ended: [],
};

/** Why an insert did not happen. */
export type LiveTradeInsert = 'inserted' | 'exists' | 'coin_taken' | 'recovery_taken';

export async function insertLiveTrade(rec: LiveTradeRecord): Promise<LiveTradeInsert> {
  assertVenue(rec?.venue);
  assertTradeId('tradeId', rec?.tradeId);
  assertSymbol(rec?.symbol);

  if (!rec?.phase || !(LIVE_PHASES as readonly string[]).includes(rec.phase)) {
    throw new RangeError(`phase must be one of ${LIVE_PHASES.join(', ')}`);
  }

  // A row is born planned (it claims its coin) or ended (a skipped entry, kept for the record).
  if (rec.phase !== 'planned' && rec.phase !== 'ended') {
    throw new RangeError('a trade row is inserted as planned or ended');
  }

  if (rec.active !== LIVE_ACTIVE_PHASES.includes(rec.phase)) {
    throw new RangeError(`active flag (${rec.active}) does not match phase (${rec.phase})`);
  }

  if (rec.phase === 'ended') {
    if (rec.endReason === null || !(LIVE_END_REASONS as readonly string[]).includes(rec.endReason)) {
      throw new RangeError('ended phase requires a non-null endReason');
    }
  } else {
    if (rec.endReason !== null) {
      throw new RangeError('non-ended phase must have endReason null');
    }
  }

  if (rec.closeSeq !== null) {
    throw new RangeError('closeSeq must be null on insert');
  }

  if (rec.result !== null) {
    throw new RangeError('result must be null on insert');
  }

  if (rec.flatAt !== null) {
    throw new RangeError('flatAt must be null on insert');
  }

  if (rec.recovery !== null) {
    if (typeof rec.recovery !== 'object' || Array.isArray(rec.recovery)) {
      throw new RangeError('recovery must be an object or null');
    }
    // A row that never trades must not use up the loss it would have won back.
    if (rec.phase === 'ended') {
      throw new RangeError('an ended row carries no recovery');
    }
    assertTradeId('recovery.fromTradeId', rec.recovery.fromTradeId);
    if (typeof rec.recovery.loss !== 'number' || !Number.isFinite(rec.recovery.loss) || rec.recovery.loss <= 0) {
      throw new RangeError('recovery.loss must be a finite number above 0');
    }
  }

  assertFiniteNumber('createdAt', rec.createdAt);
  assertFiniteNumber('updatedAt', rec.updatedAt);

  try {
    await TraderLiveTrade.create(rec);
    return 'inserted';
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      // MongoDB names the FIRST index an insert breaks, so one reason is reported even when the row
      // collides on its coin and on its recovery loss together. Every reason means "not inserted",
      // and the second collision shows when the caller tries again.
      const keyPattern = (err as { keyPattern?: Record<string, unknown> }).keyPattern;
      if (keyPattern) {
        if ('tradeId' in keyPattern) {
          return 'exists';
        }
        if ('symbol' in keyPattern) {
          return 'coin_taken';
        }
        if ('recovery.fromTradeId' in keyPattern) {
          return 'recovery_taken';
        }
      }
    }
    throw err;
  }
}

export async function getLiveTrade(venue: LiveVenue, tradeId: string): Promise<LiveTradeRecord | null> {
  assertVenue(venue);
  assertTradeId('tradeId', tradeId);
  const doc = await TraderLiveTrade.findOne({ venue, tradeId }).lean();
  return doc ? mapLiveTrade(doc as unknown as LiveTradeRecord) : null;
}

/** The ids of `tradeIds` that already have a row on this venue. */
export async function existingLiveTradeIds(venue: LiveVenue, tradeIds: readonly string[]): Promise<string[]> {
  assertVenue(venue);
  if (!Array.isArray(tradeIds)) {
    throw new RangeError('tradeIds must be an array');
  }
  if (tradeIds.length === 0) {
    return [];
  }
  for (const id of tradeIds) {
    assertTradeId('tradeId', id);
  }
  const docs = await TraderLiveTrade.find({ venue, tradeId: { $in: tradeIds } }, { tradeId: 1 }).lean();
  const existingSet = new Set(docs.map((d) => d.tradeId));
  const seen = new Set<string>();
  const result: string[] = [];
  for (const id of tradeIds) {
    if (existingSet.has(id) && !seen.has(id)) {
      seen.add(id);
      result.push(id);
    }
  }
  return result;
}

/** Rows with active true, oldest first (createdAt ascending). */
export async function listActiveLiveTrades(venue: LiveVenue): Promise<LiveTradeRecord[]> {
  assertVenue(venue);
  const docs = await TraderLiveTrade.find({ venue, active: true }).sort({ createdAt: 1 }).lean();
  return docs.map((d) => mapLiveTrade(d as unknown as LiveTradeRecord));
}

export async function countActiveLiveTrades(venue: LiveVenue): Promise<number> {
  assertVenue(venue);
  return TraderLiveTrade.countDocuments({ venue, active: true });
}

/** Newest first (createdAt descending). `limit` defaults to 100 and is at most 1000. */
export async function listLiveTrades(q: {
  venue: LiveVenue;
  fromMs?: number;
  toMs?: number;
  limit?: number;
}): Promise<LiveTradeRecord[]> {
  assertVenue(q?.venue);
  if (q.fromMs !== undefined) {
    assertFiniteNumber('fromMs', q.fromMs);
  }
  if (q.toMs !== undefined) {
    assertFiniteNumber('toMs', q.toMs);
  }
  let limit = 100;
  if (q.limit !== undefined) {
    if (typeof q.limit !== 'number' || !Number.isInteger(q.limit) || q.limit < 1 || q.limit > 1000) {
      throw new RangeError('limit must be a whole number between 1 and 1000');
    }
    limit = q.limit;
  }
  const filter: Record<string, unknown> = { venue: q.venue };
  if (q.fromMs !== undefined || q.toMs !== undefined) {
    const timeCond: Record<string, number> = {};
    if (q.fromMs !== undefined) timeCond.$gte = q.fromMs;
    if (q.toMs !== undefined) timeCond.$lt = q.toMs;
    filter.createdAt = timeCond;
  }
  const docs = await TraderLiveTrade.find(filter).sort({ createdAt: -1 }).limit(limit).lean();
  return docs.map((d) => mapLiveTrade(d as unknown as LiveTradeRecord));
}

/** Rows with a closeSeq, the latest closeSeq first, at most `limit` (1 to 200). */
export async function listFinishedLiveTrades(venue: LiveVenue, limit: number): Promise<LiveTradeRecord[]> {
  assertVenue(venue);
  if (typeof limit !== 'number' || !Number.isInteger(limit) || limit < 1 || limit > 200) {
    throw new RangeError('limit must be a whole number between 1 and 200');
  }
  const docs = await TraderLiveTrade.find({ venue, closeSeq: { $ne: null } })
    .sort({ closeSeq: -1 })
    .limit(limit)
    .lean();
  return docs.map((d) => mapLiveTrade(d as unknown as LiveTradeRecord));
}

/** Rows in phase 'closed' whose result is null, oldest flatAt first. */
export async function listLiveTradesWithoutResult(venue: LiveVenue): Promise<LiveTradeRecord[]> {
  assertVenue(venue);
  const docs = await TraderLiveTrade.find({ venue, phase: 'closed', result: null })
    .sort({ flatAt: 1 })
    .lean();
  return docs.map((d) => mapLiveTrade(d as unknown as LiveTradeRecord));
}

/** Every `recovery.fromTradeId` of this venue's rows. */
export async function listRecoveredTradeIds(venue: LiveVenue): Promise<string[]> {
  assertVenue(venue);
  const docs = await TraderLiveTrade.find(
    { venue, 'recovery.fromTradeId': { $type: 'string' } },
    { recovery: 1 }
  ).lean();
  return docs
    .map((d) => d.recovery?.fromTradeId)
    .filter((id): id is string => typeof id === 'string');
}

/** The fields a transition may set. Nothing else can be written through transitionLiveTrade. */
export interface LiveTradePatch {
  phase?: LivePhase;
  endReason?: LiveEndReason | null;
  leverageConfirmed?: number | null;
  leverageConfirmedAt?: number | null;
  entry?: { qty: number; avgPrice: number; t: number } | null;
  stop?: LiveTradeStop | null;
  venueLiqPrice?: number | null;
  closeCause?: LiveCloseCause | null;
  closeStartedAt?: number | null;
  flatAt?: number | null;
  closeSeq?: number | null;
}

const ALLOWED_LIVE_PATCH_KEYS = new Set([
  'phase',
  'endReason',
  'leverageConfirmed',
  'leverageConfirmedAt',
  'entry',
  'stop',
  'venueLiqPrice',
  'closeCause',
  'closeStartedAt',
  'flatAt',
  'closeSeq',
]);

/**
 * Changes a trade in ONE atomic update that matches only while the row's phase is one of `from`.
 * Returns the updated row, or null when no row matched (another pass moved it on).
 */
export async function transitionLiveTrade(q: {
  venue: LiveVenue;
  tradeId: string;
  from: readonly LivePhase[];
  patch: LiveTradePatch;
  now: number;
}): Promise<LiveTradeRecord | null> {
  assertVenue(q?.venue);
  assertTradeId('tradeId', q?.tradeId);
  assertFiniteNumber('now', q?.now);

  if (!Array.isArray(q?.from) || q.from.length === 0) {
    throw new RangeError('from must be a non-empty array of phases');
  }
  for (const f of q.from) {
    if (!(LIVE_PHASES as readonly string[]).includes(f)) {
      throw new RangeError(`from contains an invalid phase: ${String(f)}`);
    }
    // A finished trade never changes again through a transition (its result is written apart).
    if (f === 'closed' || f === 'ended') {
      throw new RangeError(`a ${f} trade does not change`);
    }
  }

  if (!q?.patch || typeof q.patch !== 'object' || Array.isArray(q.patch)) {
    throw new RangeError('patch must be an object');
  }
  const keys = Object.keys(q.patch);
  if (keys.length === 0) {
    throw new RangeError('patch must not be empty');
  }
  for (const k of keys) {
    if (!ALLOWED_LIVE_PATCH_KEYS.has(k)) {
      throw new RangeError(`Unknown or disallowed patch key: ${k}`);
    }
  }

  const p = q.patch;

  if (p.phase !== undefined) {
    if (!(LIVE_PHASES as readonly string[]).includes(p.phase)) {
      throw new RangeError(`phase must be one of ${LIVE_PHASES.join(', ')}`);
    }
    for (const f of q.from) {
      if (f !== p.phase && !LIVE_PHASE_MOVES[f as LivePhase].includes(p.phase)) {
        throw new RangeError(`a trade does not move from ${f} to ${p.phase}`);
      }
    }
  }
  // The number and the flat time of a finished trade are written in the move into closed and at no other time.
  if (p.phase !== 'closed' && (p.flatAt !== undefined || p.closeSeq !== undefined)) {
    throw new RangeError('flatAt and closeSeq are written only in the move into closed');
  }

  if (p.phase === 'ended') {
    if (
      p.endReason === undefined ||
      p.endReason === null ||
      !(LIVE_END_REASONS as readonly string[]).includes(p.endReason)
    ) {
      throw new RangeError('phase ended requires a non-null endReason');
    }
  } else {
    if (p.endReason !== undefined && p.endReason !== null) {
      throw new RangeError('endReason is allowed only when phase is ended');
    }
  }

  if (p.closeSeq !== undefined && p.closeSeq !== null) {
    if (typeof p.closeSeq !== 'number' || !Number.isInteger(p.closeSeq) || p.closeSeq <= 0) {
      throw new RangeError('closeSeq must be a whole number above 0');
    }
    if (p.phase !== 'closed') {
      throw new RangeError('closeSeq requires phase to be closed');
    }
  }

  // A trade is closed only together with its number and the time the venue was read flat: the
  // recovery rule orders finished trades by that number, and a closed row without one would be
  // invisible to it.
  if (p.phase === 'closed') {
    if (typeof p.closeSeq !== 'number' || !Number.isInteger(p.closeSeq) || p.closeSeq <= 0) {
      throw new RangeError('phase closed requires a closeSeq');
    }
    if (typeof p.flatAt !== 'number' || !Number.isFinite(p.flatAt)) {
      throw new RangeError('phase closed requires a flatAt');
    }
  }

  if (p.closeCause !== undefined && p.closeCause !== null) {
    if (!(LIVE_CLOSE_CAUSES as readonly string[]).includes(p.closeCause)) {
      throw new RangeError(`closeCause must be one of ${LIVE_CLOSE_CAUSES.join(', ')}`);
    }
  }

  if (p.leverageConfirmed !== undefined && p.leverageConfirmed !== null) {
    assertFiniteNumber('leverageConfirmed', p.leverageConfirmed);
  }
  if (p.leverageConfirmedAt !== undefined && p.leverageConfirmedAt !== null) {
    assertFiniteNumber('leverageConfirmedAt', p.leverageConfirmedAt);
  }
  if (p.venueLiqPrice !== undefined && p.venueLiqPrice !== null) {
    assertFiniteNumber('venueLiqPrice', p.venueLiqPrice);
  }
  if (p.closeStartedAt !== undefined && p.closeStartedAt !== null) {
    assertFiniteNumber('closeStartedAt', p.closeStartedAt);
  }
  if (p.flatAt !== undefined && p.flatAt !== null) {
    assertFiniteNumber('flatAt', p.flatAt);
  }

  if (p.entry !== undefined && p.entry !== null) {
    if (typeof p.entry !== 'object' || Array.isArray(p.entry)) {
      throw new RangeError('entry must be an object or null');
    }
    if (!(assertFiniteNumber('entry.qty', p.entry.qty) > 0)) {
      throw new RangeError('entry.qty must be above 0');
    }
    if (!(assertFiniteNumber('entry.avgPrice', p.entry.avgPrice) > 0)) {
      throw new RangeError('entry.avgPrice must be above 0');
    }
    assertFiniteNumber('entry.t', p.entry.t);
  }

  if (p.stop !== undefined && p.stop !== null) {
    if (typeof p.stop !== 'object' || Array.isArray(p.stop)) {
      throw new RangeError('stop must be an object or null');
    }
    if (typeof p.stop.clientAlgoId !== 'string' || p.stop.clientAlgoId.length === 0) {
      throw new RangeError('stop.clientAlgoId must be a non-empty string');
    }
    if (p.stop.algoId !== null && p.stop.algoId !== undefined) {
      if (!Number.isSafeInteger(p.stop.algoId) || p.stop.algoId <= 0) {
        throw new RangeError('stop.algoId must be a whole number above 0 or null');
      }
    }
    assertFiniteNumber('stop.triggerPrice', p.stop.triggerPrice);
    assertFiniteNumber('stop.qty', p.stop.qty);
    if (typeof p.stop.seq !== 'number' || !Number.isInteger(p.stop.seq) || p.stop.seq < 0) {
      throw new RangeError('stop.seq must be a whole number of at least 0');
    }
    if (p.stop.confirmedAt !== null && p.stop.confirmedAt !== undefined) {
      assertFiniteNumber('stop.confirmedAt', p.stop.confirmedAt);
    }
  }

  const updateSet: Record<string, unknown> = {
    ...p,
    updatedAt: q.now,
  };
  if (p.phase !== undefined) {
    updateSet.active = LIVE_ACTIVE_PHASES.includes(p.phase);
  }

  const filter: Record<string, unknown> = {
    venue: q.venue,
    tradeId: q.tradeId,
    phase: { $in: q.from },
  };
  if (p.phase === 'ended') {
    // "Never opened" is true only for a trade without a fill: a trade that holds a position can
    // never be ended, which would free its coin for a second trade.
    filter.entry = null;
    // A trade that never traded gives the loss it meant to win back free again.
    updateSet.recovery = null;
  }

  const doc = await TraderLiveTrade.findOneAndUpdate(filter, { $set: updateSet }, { returnDocument: 'after' }).lean();

  return doc ? mapLiveTrade(doc as unknown as LiveTradeRecord) : null;
}

/** Writes the result ONCE: only while the phase is 'closed' and the result is null. False otherwise. */
export async function writeLiveTradeResult(q: {
  venue: LiveVenue;
  tradeId: string;
  result: LiveTradeResult;
  now: number;
}): Promise<boolean> {
  assertVenue(q?.venue);
  assertTradeId('tradeId', q?.tradeId);
  assertFiniteNumber('now', q?.now);

  if (!q?.result || typeof q.result !== 'object' || Array.isArray(q.result)) {
    throw new RangeError('result must be an object');
  }

  const r = q.result;
  assertFiniteNumber('result.pnl', r.pnl);
  assertFiniteNumber('result.commission', r.commission);
  assertFiniteNumber('result.funding', r.funding);
  assertFiniteNumber('result.net', r.net);
  assertFiniteNumber('result.readAt', r.readAt);

  if (typeof r.fills !== 'number' || !Number.isInteger(r.fills) || r.fills < 0) {
    throw new RangeError('result.fills must be a whole number of at least 0');
  }
  if (typeof r.unmatchedFills !== 'number' || !Number.isInteger(r.unmatchedFills) || r.unmatchedFills < 0) {
    throw new RangeError('result.unmatchedFills must be a whole number of at least 0');
  }
  if (typeof r.fundingMissing !== 'boolean') {
    throw new RangeError('result.fundingMissing must be a boolean');
  }
  // The net must be what its parts add up to: a result is never stored with a net of its own.
  if (!(Math.abs(r.net - (r.pnl - r.commission + r.funding)) <= 1e-9)) {
    throw new RangeError('result.net must equal pnl - commission + funding');
  }
  // Only the fields of a result are stored, whatever else the object carries.
  const stored: LiveTradeResult = {
    pnl: r.pnl,
    commission: r.commission,
    funding: r.funding,
    net: r.net,
    fills: r.fills,
    unmatchedFills: r.unmatchedFills,
    fundingMissing: r.fundingMissing,
    readAt: r.readAt,
  };

  const res = await TraderLiveTrade.updateOne(
    {
      venue: q.venue,
      tradeId: q.tradeId,
      phase: 'closed',
      result: null,
    },
    {
      $set: {
        result: stored,
        updatedAt: q.now,
      },
    }
  );
  return res.matchedCount === 1;
}
