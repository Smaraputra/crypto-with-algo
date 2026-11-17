import { TraderReading } from '@/lib/models/trader-reading';
import { intervalToMs } from '@/lib/intervals';
import {
  READING_KINDS,
  READING_SOURCES,
  type ReadingKind,
  type ReadingSource,
  type TraderReadingRecord,
} from './types';

export interface ReadingKey {
  symbol: string;
  interval: string;
  kind: ReadingKind;
  scorerVersion: number;
}

/** The most bars one window read may span. */
export const MAX_READING_WINDOW_BARS = 5000;

const SYMBOL_REGEX = /^[A-Z0-9]{2,30}$/;
const INTERVAL_REGEX = /^[0-9]{1,2}[mhdw]$/;

function formatValueType(value: unknown): string {
  return typeof value === 'string' ? JSON.stringify(value.slice(0, 40)) : typeof value;
}

function assertSymbol(value: unknown): string {
  if (typeof value !== 'string' || !SYMBOL_REGEX.test(value)) {
    throw new RangeError(`symbol must match /^[A-Z0-9]{2,30}$/, got ${formatValueType(value)}`);
  }
  return value;
}

function assertInterval(value: unknown): string {
  if (typeof value !== 'string' || !INTERVAL_REGEX.test(value)) {
    throw new RangeError(`interval must match /^[0-9]{1,2}[mhdw]$/, got ${formatValueType(value)}`);
  }
  return value;
}

function assertKind(value: unknown): ReadingKind {
  if (typeof value !== 'string' || !(READING_KINDS as readonly string[]).includes(value)) {
    throw new RangeError(`kind must be one of ${READING_KINDS.join(', ')}, got ${formatValueType(value)}`);
  }
  return value as ReadingKind;
}

function assertSource(value: unknown): ReadingSource {
  if (typeof value !== 'string' || !(READING_SOURCES as readonly string[]).includes(value)) {
    throw new RangeError(`source must be one of ${READING_SOURCES.join(', ')}, got ${formatValueType(value)}`);
  }
  return value as ReadingSource;
}

function assertPositiveInt(name: string, value: unknown): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 1) {
    throw new RangeError(`${name} must be a whole number of 1 or more, got ${formatValueType(value)}`);
  }
  return value;
}

function assertFiniteNumber(name: string, value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new RangeError(`${name} must be a finite number, got ${formatValueType(value)}`);
  }
  return value;
}

function getIntervalMs(interval: string): number {
  try {
    return intervalToMs(interval);
  } catch {
    throw new RangeError(`interval ${interval} is not supported`);
  }
}

function isDuplicateKeyError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  return (err as { code?: number }).code === 11000;
}

function mapReading(doc: TraderReadingRecord): TraderReadingRecord {
  return {
    symbol: doc.symbol,
    interval: doc.interval,
    barT: doc.barT,
    kind: doc.kind,
    scorerVersion: doc.scorerVersion,
    value: doc.value,
    source: doc.source,
    candles: doc.candles,
    createdAt: doc.createdAt,
  };
}

/** Builds the collection's indexes. */
export async function ensureReadingIndexes(): Promise<void> {
  await TraderReading.createIndexes();
}

/** Writes one reading. Returns false, and writes nothing, when a row for (symbol, interval, kind, scorerVersion, barT) exists. Never updates. */
export async function insertReading(rec: TraderReadingRecord): Promise<boolean> {
  const symbol = assertSymbol(rec?.symbol);
  const interval = assertInterval(rec?.interval);
  const barT = assertFiniteNumber('barT', rec?.barT);
  const kind = assertKind(rec?.kind);
  const scorerVersion = assertPositiveInt('scorerVersion', rec?.scorerVersion);
  const value = assertFiniteNumber('value', rec?.value);
  const source = assertSource(rec?.source);
  const candles = assertPositiveInt('candles', rec?.candles);
  const createdAt = assertFiniteNumber('createdAt', rec?.createdAt);

  const intervalMs = getIntervalMs(interval);
  if (barT % intervalMs !== 0) {
    throw new RangeError(`barT must be on the ${interval} grid`);
  }

  try {
    await TraderReading.create({
      symbol,
      interval,
      barT,
      kind,
      scorerVersion,
      value,
      source,
      candles,
      createdAt,
    });
    return true;
  } catch (err) {
    if (isDuplicateKeyError(err)) {
      return false;
    }
    throw err;
  }
}

export async function getReading(key: ReadingKey & { barT: number }): Promise<TraderReadingRecord | null> {
  const symbol = assertSymbol(key?.symbol);
  const interval = assertInterval(key?.interval);
  const kind = assertKind(key?.kind);
  const scorerVersion = assertPositiveInt('scorerVersion', key?.scorerVersion);
  const barT = assertFiniteNumber('barT', key?.barT);

  const doc = await TraderReading.findOne({
    symbol,
    interval,
    kind,
    scorerVersion,
    barT,
  }).lean();

  return doc ? mapReading(doc as unknown as TraderReadingRecord) : null;
}

/**
 * Every stored reading with fromBarT <= barT <= toBarT, oldest first. No row cap: the range bounds it.
 * Throws a RangeError when the range spans more than MAX_READING_WINDOW_BARS bars of the interval.
 */
export async function listReadingWindow(
  q: ReadingKey & { fromBarT: number; toBarT: number }
): Promise<Array<{ barT: number; value: number }>> {
  const symbol = assertSymbol(q?.symbol);
  const interval = assertInterval(q?.interval);
  const kind = assertKind(q?.kind);
  const scorerVersion = assertPositiveInt('scorerVersion', q?.scorerVersion);
  const fromBarT = assertFiniteNumber('fromBarT', q?.fromBarT);
  const toBarT = assertFiniteNumber('toBarT', q?.toBarT);

  if (fromBarT > toBarT) {
    throw new RangeError(`fromBarT (${fromBarT}) cannot be greater than toBarT (${toBarT})`);
  }

  const intervalMs = getIntervalMs(interval);
  const span = (toBarT - fromBarT) / intervalMs + 1;
  if (span > MAX_READING_WINDOW_BARS) {
    throw new RangeError(
      `reading window spans ${span} bars, exceeding MAX_READING_WINDOW_BARS of ${MAX_READING_WINDOW_BARS}`
    );
  }

  const docs = await TraderReading.find(
    {
      symbol,
      interval,
      kind,
      scorerVersion,
      barT: { $gte: fromBarT, $lte: toBarT },
    },
    { _id: 0, barT: 1, value: 1 }
  )
    .sort({ barT: 1 })
    .lean();

  return docs.map((d) => ({ barT: d.barT, value: d.value }));
}

/** Stored readings per source for a key, over every barT. */
export async function countReadings(key: ReadingKey): Promise<{ engine: number; seed: number }> {
  const symbol = assertSymbol(key?.symbol);
  const interval = assertInterval(key?.interval);
  const kind = assertKind(key?.kind);
  const scorerVersion = assertPositiveInt('scorerVersion', key?.scorerVersion);

  const [engine, seed] = await Promise.all([
    TraderReading.countDocuments({ symbol, interval, kind, scorerVersion, source: 'engine' }),
    TraderReading.countDocuments({ symbol, interval, kind, scorerVersion, source: 'seed' }),
  ]);

  return { engine, seed };
}
