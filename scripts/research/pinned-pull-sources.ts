/**
 * Source definitions for pinned one-time research pulls:
 * dvol (Deribit), cftc (CME COT), wiki (Wikipedia page views), candles (Coinbase & Upbit).
 */

export interface StoredResponse {
  url: string;
  requestedAt: number;
  receivedAt: number;
  status: number;
  body: string;
}

export interface Span {
  fromMs: number;
  toMsExclusive: number;
}

export interface UnitRowsResult {
  columns: string[];
  rows: string[][];
  keys: number[];
  problems: string[];
}

export interface PullSource {
  name: 'dvol' | 'cftc' | 'wiki' | 'candles';
  minGapMs: number;
  series: readonly string[];
  /** Unit ids of one series, in time order. Monthly units are 'YYYY-MM' for every month touching the span, others ['all']. */
  units(series: string, span: Span): string[];
  /** Performs the requests of one unit through `get` and returns them all. Throws on any failed check. */
  fetchUnit(
    series: string,
    unit: string,
    span: Span,
    get: (url: string, accept404?: boolean) => Promise<StoredResponse>
  ): Promise<StoredResponse[]>;
  columns(series: string): string[] | null;
  /** Rows of one unit from its stored responses only. `problems` non-empty fails the pull. */
  rows(series: string, unit: string, span: Span, responses: StoredResponse[]): UnitRowsResult;
}

const DAY_MS = 86_400_000;
const MINUTE_MS = 60_000;
const HOUR_MS = 3_600_000;

function compareStrings(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

function isFiniteNumber(val: unknown): val is number {
  return typeof val === 'number' && Number.isFinite(val);
}

/** True when `t` is a number from `from` to `to`, both ends included. */
function within(t: number, from: number, to: number): boolean {
  return Number.isFinite(t) && t >= from && t <= to;
}

function parseJsonStrict(body: string, label: string): unknown {
  try {
    return JSON.parse(body);
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    throw new Error(`${label}: invalid JSON (${msg})`);
  }
}

/** Formats UTC ms as a full ISO time. */
function isoTime(ms: number): string {
  return new Date(ms).toISOString();
}

/** The receipt time of a stored response as a full ISO time, for the fetched_at column. */
function fetchedAt(resp: StoredResponse): string {
  return isoTime(resp.receivedAt);
}

/** Parses YYYY-MM-DD as UTC midnight ms, rejecting invalid calendar dates like 2026-02-30. */
export function parseUtcDate(str: string): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(str);
  if (!match) return null;
  const y = Number(match[1]);
  const m = Number(match[2]);
  const d = Number(match[3]);
  const ms = Date.UTC(y, m - 1, d);
  const dt = new Date(ms);
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) {
    return null;
  }
  return ms;
}

/** Formats UTC ms as YYYY-MM-DD. */
export function formatUtcDate(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

/** Returns 'YYYY-MM' units in time order for every calendar month touching [fromMs, toMsExclusive). */
export function monthlyUnits(span: Span): string[] {
  if (span.toMsExclusive <= span.fromMs) return [];
  const start = new Date(span.fromMs);
  const lastInclusive = new Date(span.toMsExclusive - 1);
  let y = start.getUTCFullYear();
  let m = start.getUTCMonth();
  const endY = lastInclusive.getUTCFullYear();
  const endM = lastInclusive.getUTCMonth();

  const out: string[] = [];
  while (y < endY || (y === endY && m <= endM)) {
    out.push(`${y}-${String(m + 1).padStart(2, '0')}`);
    m++;
    if (m === 12) {
      m = 0;
      y++;
    }
  }
  return out;
}

/** Computes [windowStart, windowEnd) for a monthly unit 'YYYY-MM'. */
export function unitWindow(unit: string, span: Span): { windowStart: number; windowEnd: number } {
  const match = /^(\d{4})-(\d{2})$/.exec(unit);
  if (!match) {
    throw new Error(`Invalid monthly unit "${unit}"`);
  }
  const y = Number(match[1]);
  const m = Number(match[2]) - 1;
  if (m < 0 || m > 11) {
    throw new Error(`Invalid monthly unit "${unit}"`);
  }
  const monthStart = Date.UTC(y, m, 1);
  const nextMonthStart = Date.UTC(y, m + 1, 1);
  return {
    windowStart: Math.max(monthStart, span.fromMs),
    windowEnd: Math.min(nextMonthStart, span.toMsExclusive),
  };
}

/** Escapes a single CSV field per RFC 4180 rules. */
export function escapeCsvField(field: string): string {
  if (field.includes(',') || field.includes('"') || field.includes('\n') || field.includes('\r')) {
    return `"${field.replace(/"/g, '""')}"`;
  }
  return field;
}

/** Formats one CSV row with trailing LF. */
export function formatCsvRow(fields: readonly string[]): string {
  return fields.map(escapeCsvField).join(',') + '\n';
}

interface KeyedRow {
  key: number;
  row: string[];
  /** The part of the row a duplicate must match. Left out, the whole row is compared. A receipt time is not part of it. */
  identity?: string[];
}

function rowsEqual(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

/** Sorts keyed rows by key ascending, collapses identical duplicates, and records conflicting keys as problems. */
function sortAndDedupeByKey(
  items: KeyedRow[],
  keyLabel: (key: number) => string
): { rows: string[][]; keys: number[]; problems: string[] } {
  items.sort((a, b) => a.key - b.key);
  const rows: string[][] = [];
  const identities: string[][] = [];
  const keys: number[] = [];
  const problems: string[] = [];

  for (const item of items) {
    if (keys.length > 0 && keys[keys.length - 1] === item.key) {
      if (!rowsEqual(identities[identities.length - 1], item.identity ?? item.row)) {
        problems.push(`conflicting duplicate rows for key ${keyLabel(item.key)}`);
      }
      continue;
    }
    keys.push(item.key);
    rows.push(item.row);
    identities.push(item.identity ?? item.row);
  }

  return { rows, keys, problems };
}

// ---------------------------------------------------------------------------
// Source: dvol
// ---------------------------------------------------------------------------

const DVOL_SERIES = ['BTC', 'ETH'] as const;
const DVOL_COLUMNS = ['ts', 'iso', 'open', 'high', 'low', 'close', 'known_at', 'fetched_at'];

function parseDvolPayload(body: string): { data: [number, number, number, number, number][]; continuation: number | null } {
  const parsed = parseJsonStrict(body, 'dvol');
  if (!isPlainObject(parsed) || !isPlainObject(parsed.result) || !Array.isArray(parsed.result.data)) {
    throw new Error('dvol: missing result.data array');
  }
  const rows: [number, number, number, number, number][] = [];
  for (const entry of parsed.result.data) {
    if (!Array.isArray(entry) || entry.length !== 5 || !entry.every(isFiniteNumber)) {
      throw new Error('dvol: expected row of 5 finite numbers');
    }
    rows.push([entry[0], entry[1], entry[2], entry[3], entry[4]]);
  }
  // The venue says `null` at the end. A missing key proves nothing, so it fails.
  if (!('continuation' in parsed.result)) {
    throw new Error('dvol: missing continuation');
  }
  const cont = parsed.result.continuation;
  if (cont === null) {
    return { data: rows, continuation: null };
  }
  if (!isFiniteNumber(cont)) {
    throw new Error('dvol: continuation must be a finite number or null');
  }
  return { data: rows, continuation: cont };
}

const dvolSource: PullSource = {
  name: 'dvol',
  minGapMs: 200,
  series: DVOL_SERIES,
  units(series, span) {
    if (!DVOL_SERIES.includes(series as (typeof DVOL_SERIES)[number])) {
      throw new Error(`Unknown dvol series "${series}"`);
    }
    return monthlyUnits(span);
  },
  async fetchUnit(series, unit, span, get) {
    if (!DVOL_SERIES.includes(series as (typeof DVOL_SERIES)[number])) {
      throw new Error(`Unknown dvol series "${series}"`);
    }
    const { windowStart, windowEnd } = unitWindow(unit, span);
    const responses: StoredResponse[] = [];
    let endTs = windowEnd - 1;
    let inWindowCount = 0;

    for (let req = 0; req < 100; req++) {
      const url =
        `https://www.deribit.com/api/v2/public/get_volatility_index_data?` +
        `currency=${series}&start_timestamp=${windowStart}&end_timestamp=${endTs}&resolution=3600`;
      const resp = await get(url);
      responses.push(resp);

      const { data, continuation } = parseDvolPayload(resp.body);
      for (const row of data) {
        if (row[0] >= windowStart && row[0] < windowEnd) {
          inWindowCount++;
        }
      }

      if (continuation === null) {
        if (inWindowCount === 0) {
          throw new Error(`dvol ${series} ${unit}: no rows in window`);
        }
        return responses;
      }

      if (!(continuation < endTs)) {
        throw new Error(`dvol ${series} ${unit}: continuation ${continuation} is not strictly smaller than ${endTs}`);
      }
      if (req === 99) {
        throw new Error(`dvol ${series} ${unit}: exceeded 100 requests`);
      }
      endTs = continuation;
    }

    throw new Error(`dvol ${series} ${unit}: exceeded 100 requests`);
  },
  columns() {
    return [...DVOL_COLUMNS];
  },
  rows(series, unit, span, responses) {
    if (!DVOL_SERIES.includes(series as (typeof DVOL_SERIES)[number])) {
      return { columns: [...DVOL_COLUMNS], rows: [], keys: [], problems: [`unknown dvol series "${series}"`] };
    }
    const { windowStart, windowEnd } = unitWindow(unit, span);
    const items: KeyedRow[] = [];
    const prefix =
      `https://www.deribit.com/api/v2/public/get_volatility_index_data?` +
      `currency=${series}&start_timestamp=${windowStart}&`;
    const problems: string[] = responses
      .filter((r) => !r.url.startsWith(prefix))
      .map((r) => `response of another request: ${r.url}`);

    for (const resp of responses) {
      let payload: ReturnType<typeof parseDvolPayload>;
      try {
        payload = parseDvolPayload(resp.body);
      } catch (err) {
        problems.push(err instanceof Error ? err.message : String(err));
        continue;
      }
      for (const [ts, open, high, low, close] of payload.data) {
        if (ts < windowStart || ts >= windowEnd) continue;
        // The hourly bar is final at the end of its hour.
        const row = [String(ts), isoTime(ts), String(open), String(high), String(low), String(close), isoTime(ts + HOUR_MS)];
        items.push({ key: ts, row: [...row, fetchedAt(resp)], identity: row });
      }
    }

    const sorted = sortAndDedupeByKey(items, (k) => String(k));
    return {
      columns: [...DVOL_COLUMNS],
      rows: sorted.rows,
      keys: sorted.keys,
      problems: [...problems, ...sorted.problems],
    };
  },
};

// ---------------------------------------------------------------------------
// Source: candles
// ---------------------------------------------------------------------------

const CANDLES_SERIES = ['coinbase-BTC-USD', 'coinbase-ETH-USD', 'upbit-KRW-BTC', 'upbit-KRW-ETH'] as const;
const CANDLES_COLUMNS = ['ts', 'iso', 'open', 'high', 'low', 'close', 'volume', 'quote_volume', 'known_at', 'fetched_at'];

const CANDLE_SERIES_META: Record<string, { exchange: 'coinbase' | 'upbit'; symbol: string }> = {
  'coinbase-BTC-USD': { exchange: 'coinbase', symbol: 'BTC-USD' },
  'coinbase-ETH-USD': { exchange: 'coinbase', symbol: 'ETH-USD' },
  'upbit-KRW-BTC': { exchange: 'upbit', symbol: 'KRW-BTC' },
  'upbit-KRW-ETH': { exchange: 'upbit', symbol: 'KRW-ETH' },
};

function parseCoinbaseBody(body: string): [number, number, number, number, number, number][] {
  const parsed = parseJsonStrict(body, 'coinbase');
  if (!Array.isArray(parsed)) {
    throw new Error('coinbase: expected array');
  }
  const out: [number, number, number, number, number, number][] = [];
  for (const entry of parsed) {
    if (!Array.isArray(entry) || entry.length !== 6 || !entry.every(isFiniteNumber)) {
      throw new Error('coinbase: expected 6 finite numbers per candle');
    }
    out.push([entry[0], entry[1], entry[2], entry[3], entry[4], entry[5]]);
  }
  return out;
}

function parseUpbitUtcTimestamp(str: unknown): number {
  if (typeof str !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(str)) {
    throw new Error(`upbit: invalid candle_date_time_utc "${String(str)}"`);
  }
  const ms = Date.parse(`${str}Z`);
  if (!Number.isFinite(ms)) {
    throw new Error(`upbit: unparseable candle_date_time_utc "${str}"`);
  }
  return ms;
}

interface UpbitCandle {
  ts: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  quoteVolume: number;
}

function parseUpbitBody(body: string, expectedMarket: string): UpbitCandle[] {
  const parsed = parseJsonStrict(body, 'upbit');
  if (!Array.isArray(parsed)) {
    throw new Error('upbit: expected array');
  }
  const out: UpbitCandle[] = [];
  for (const item of parsed) {
    if (!isPlainObject(item)) {
      throw new Error('upbit: expected object entry');
    }
    if (item.market !== expectedMarket) {
      throw new Error(`upbit: market mismatch (expected ${expectedMarket}, got ${String(item.market)})`);
    }
    const ts = parseUpbitUtcTimestamp(item.candle_date_time_utc);
    if (
      !isFiniteNumber(item.opening_price) ||
      !isFiniteNumber(item.high_price) ||
      !isFiniteNumber(item.low_price) ||
      !isFiniteNumber(item.trade_price) ||
      !isFiniteNumber(item.candle_acc_trade_volume) ||
      !isFiniteNumber(item.candle_acc_trade_price)
    ) {
      throw new Error('upbit: expected finite numeric OHLCV fields');
    }
    out.push({
      ts,
      open: item.opening_price,
      high: item.high_price,
      low: item.low_price,
      close: item.trade_price,
      volume: item.candle_acc_trade_volume,
      quoteVolume: item.candle_acc_trade_price,
    });
  }
  return out;
}

const candlesSource: PullSource = {
  name: 'candles',
  minGapMs: 150,
  series: CANDLES_SERIES,
  units(series, span) {
    if (!(series in CANDLE_SERIES_META)) {
      throw new Error(`Unknown candles series "${series}"`);
    }
    return monthlyUnits(span);
  },
  async fetchUnit(series, unit, span, get) {
    const meta = CANDLE_SERIES_META[series];
    if (!meta) {
      throw new Error(`Unknown candles series "${series}"`);
    }
    const { windowStart, windowEnd } = unitWindow(unit, span);
    const responses: StoredResponse[] = [];
    let inWindowCount = 0;

    if (meta.exchange === 'coinbase') {
      const stepMs = 300 * MINUTE_MS;
      for (let t = windowStart; t < windowEnd; t += stepMs) {
        const end = Math.min(t + 299 * MINUTE_MS, windowEnd - MINUTE_MS);
        const params = new URLSearchParams({
          granularity: '60',
          start: new Date(t).toISOString(),
          end: new Date(end).toISOString(),
        });
        const url = `https://api.exchange.coinbase.com/products/${meta.symbol}/candles?${params.toString()}`;
        const resp = await get(url);
        responses.push(resp);

        const rows = parseCoinbaseBody(resp.body);
        for (const row of rows) {
          const ts = row[0] * 1000;
          if (ts >= windowStart && ts < windowEnd) {
            inWindowCount++;
          }
        }
      }
    } else {
      let to = windowEnd;
      while (true) {
        const params = new URLSearchParams({
          market: meta.symbol,
          to: new Date(to).toISOString(),
          count: '200',
        });
        const url = `https://api.upbit.com/v1/candles/minutes/1?${params.toString()}`;
        const resp = await get(url);
        responses.push(resp);

        const candles = parseUpbitBody(resp.body, meta.symbol);
        // The loop stops once the window start is reached, so an empty page is always before it.
        if (candles.length === 0) {
          throw new Error(`upbit ${series} ${unit}: empty page before the window start (to ${new Date(to).toISOString()})`);
        }
        let oldest = Infinity;
        for (const c of candles) {
          if (c.ts < oldest) oldest = c.ts;
          if (c.ts >= windowStart && c.ts < windowEnd) {
            inWindowCount++;
          }
        }
        if (oldest <= windowStart) {
          break;
        }
        if (!(oldest < to)) {
          throw new Error(`upbit ${series} ${unit}: oldest candle ${oldest} is not strictly smaller than to ${to}`);
        }
        to = oldest;
      }
    }

    if (inWindowCount === 0) {
      throw new Error(`candles ${series} ${unit}: no rows in window`);
    }
    return responses;
  },
  columns() {
    return [...CANDLES_COLUMNS];
  },
  rows(series, unit, span, responses) {
    const meta = CANDLE_SERIES_META[series];
    if (!meta) {
      return { columns: [...CANDLES_COLUMNS], rows: [], keys: [], problems: [`unknown candles series "${series}"`] };
    }
    const { windowStart, windowEnd } = unitWindow(unit, span);
    const items: KeyedRow[] = [];
    const problems: string[] = [];

    for (const resp of responses) {
      const asked = new URL(resp.url);
      const own =
        meta.exchange === 'coinbase'
          ? asked.pathname === `/products/${meta.symbol}/candles` &&
            within(Date.parse(asked.searchParams.get('start') ?? ''), windowStart, windowEnd - 1)
          : asked.searchParams.get('market') === meta.symbol &&
            within(Date.parse(asked.searchParams.get('to') ?? ''), windowStart + 1, windowEnd);
      if (!own) problems.push(`response of another request: ${resp.url}`);
      try {
        if (meta.exchange === 'coinbase') {
          const parsed = parseCoinbaseBody(resp.body);
          for (const [timeSec, low, high, open, close, volume] of parsed) {
            const ts = timeSec * 1000;
            if (ts < windowStart || ts >= windowEnd) continue;
            // The one-minute candle is final at the end of its minute.
            const row = [
              String(ts),
              isoTime(ts),
              String(open),
              String(high),
              String(low),
              String(close),
              String(volume),
              '',
              isoTime(ts + MINUTE_MS),
            ];
            items.push({ key: ts, row: [...row, fetchedAt(resp)], identity: row });
          }
        } else {
          const parsed = parseUpbitBody(resp.body, meta.symbol);
          for (const c of parsed) {
            if (c.ts < windowStart || c.ts >= windowEnd) continue;
            const row = [
              String(c.ts),
              isoTime(c.ts),
              String(c.open),
              String(c.high),
              String(c.low),
              String(c.close),
              String(c.volume),
              String(c.quoteVolume),
              isoTime(c.ts + MINUTE_MS),
            ];
            items.push({ key: c.ts, row: [...row, fetchedAt(resp)], identity: row });
          }
        }
      } catch (err) {
        problems.push(err instanceof Error ? err.message : String(err));
      }
    }

    const sorted = sortAndDedupeByKey(items, (k) => String(k));
    return {
      columns: [...CANDLES_COLUMNS],
      rows: sorted.rows,
      keys: sorted.keys,
      problems: [...problems, ...sorted.problems],
    };
  },
};

// ---------------------------------------------------------------------------
// Source: cftc
// ---------------------------------------------------------------------------

const CFTC_SERIES = ['cme-bitcoin', 'cme-ether'] as const;

const CFTC_META: Record<string, { code: string; name: string }> = {
  'cme-bitcoin': { code: '133741', name: 'BITCOIN - CHICAGO MERCANTILE EXCHANGE' },
  'cme-ether': { code: '146021', name: 'ETHER CASH SETTLED - CHICAGO MERCANTILE EXCHANGE' },
};

function nthWeekdayOfMonth(year: number, month0: number, weekday: number, nth: number): number {
  const firstDow = new Date(Date.UTC(year, month0, 1)).getUTCDay();
  const offset = (weekday - firstDow + 7) % 7;
  const day = 1 + offset + (nth - 1) * 7;
  return Date.UTC(year, month0, day);
}

function lastWeekdayOfMonth(year: number, month0: number, weekday: number): number {
  const lastDayDate = new Date(Date.UTC(year, month0 + 1, 0));
  const lastDay = lastDayDate.getUTCDate();
  const lastDow = lastDayDate.getUTCDay();
  const back = (lastDow - weekday + 7) % 7;
  return Date.UTC(year, month0, lastDay - back);
}

function observedFixedHoliday(year: number, month0: number, day: number): number {
  const ms = Date.UTC(year, month0, day);
  const dow = new Date(ms).getUTCDay();
  if (dow === 6) return ms - DAY_MS; // Saturday -> Friday before
  if (dow === 0) return ms + DAY_MS; // Sunday -> Monday after
  return ms;
}

function usFederalObservedHolidaysForYear(year: number): number[] {
  const list = [
    observedFixedHoliday(year, 0, 1), // Jan 1
    nthWeekdayOfMonth(year, 0, 1, 3), // 3rd Mon Jan
    nthWeekdayOfMonth(year, 1, 1, 3), // 3rd Mon Feb
    lastWeekdayOfMonth(year, 4, 1), // Last Mon May
    observedFixedHoliday(year, 6, 4), // Jul 4
    nthWeekdayOfMonth(year, 8, 1, 1), // 1st Mon Sep
    nthWeekdayOfMonth(year, 9, 1, 2), // 2nd Mon Oct
    observedFixedHoliday(year, 10, 11), // Nov 11
    nthWeekdayOfMonth(year, 10, 4, 4), // 4th Thu Nov
    observedFixedHoliday(year, 11, 25), // Dec 25
  ];
  if (year >= 2021) {
    list.push(observedFixedHoliday(year, 5, 19)); // Jun 19
  }
  return list;
}

function isUsEasternDstDate(utcMidnightMs: number): boolean {
  const year = new Date(utcMidnightMs).getUTCFullYear();
  const dstStart = nthWeekdayOfMonth(year, 2, 0, 2); // 2nd Sunday of March
  const dstEnd = nthWeekdayOfMonth(year, 10, 0, 1); // 1st Sunday of November
  return utcMidnightMs >= dstStart && utcMidnightMs < dstEnd;
}

/** Days the federal government closed outside the yearly holidays, for computed release dates. */
const ONE_OFF_CLOSURES = ['2018-12-05'];

/**
 * The portal bulk loaded every older report on 2022-09-13, the 2022-09-06 report included, so the
 * load time of a row is its publication time only from the next report on.
 */
const FIRST_LIVE_LOADED_REPORT = '2022-09-13';

/**
 * A computed release time is an estimate that has been early by weeks, so published_at carries it plus
 * this many days. The estimate itself sits in scheduled_release_at.
 */
const COMPUTED_SCHEDULE_LAG_DAYS = 7;

/**
 * A portal update this close to the load is the load's own bookkeeping, not a revision of the values.
 * Anything later dates the stored values by the update.
 */
const REVISION_TOLERANCE_MS = 10 * MINUTE_MS;

/** A time of day with an explicit Z or offset. Without one the host's own zone would decide. */
const ZONED_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})$/;

/** Milliseconds of a portal time, NaN when it is absent or states no zone. */
function parseZonedTime(raw: string | undefined): number {
  if (raw === undefined || !ZONED_TIME.test(raw)) return Number.NaN;
  return Date.parse(raw);
}

export interface PublicationTime {
  publishedAt: string | null;
  source: 'portal-created-at' | 'computed-schedule-plus-7d' | 'unknown-shutdown' | 'unknown-no-load-time';
  /** The computed schedule, present only for computed-schedule-plus-7d rows. */
  scheduledReleaseAt?: string;
}

/**
 * Computes CFTC COT report publication time from report date and Socrata :created_at.
 */
export function publicationTime(reportDate: string, createdAt: string | undefined): PublicationTime {
  const reportMs = parseUtcDate(reportDate);
  if (reportMs === null) {
    throw new Error(`Invalid reportDate "${reportDate}"`);
  }

  if (reportDate >= '2018-12-18' && reportDate <= '2019-02-26') {
    return { publishedAt: null, source: 'unknown-shutdown' };
  }

  if (reportDate >= FIRST_LIVE_LOADED_REPORT) {
    // From here on only the load time counts: the schedule has been late by weeks, so it never
    // stands in. A load before the scheduled release is not believed.
    const createdMs = parseZonedTime(createdAt);
    const diffMs = createdMs - reportMs;
    if (!Number.isFinite(diffMs) || diffMs < 2 * DAY_MS || diffMs > 80 * DAY_MS) {
      return { publishedAt: null, source: 'unknown-no-load-time' };
    }
    const scheduled = scheduledReleaseMs(reportMs);
    const publishedAt = createdMs >= scheduled ? (createdAt as string) : new Date(scheduled).toISOString();
    return { publishedAt, source: 'portal-created-at' };
  }

  const scheduled = scheduledReleaseMs(reportMs);
  return {
    publishedAt: new Date(scheduled + COMPUTED_SCHEDULE_LAG_DAYS * DAY_MS).toISOString(),
    source: 'computed-schedule-plus-7d',
    scheduledReleaseAt: new Date(scheduled).toISOString(),
  };
}

/** The scheduled release of a report: Friday 15:30 New York, the Monday after in a holiday week. */
function scheduledReleaseMs(reportMs: number): number {

  const reportDow = new Date(reportMs).getUTCDay();
  const daysUntilFriday = (5 - reportDow + 7) % 7;
  const fridayMs = reportMs + daysUntilFriday * DAY_MS;

  const startYear = new Date(reportMs).getUTCFullYear();
  const endYear = new Date(fridayMs).getUTCFullYear() + 1;
  const holidays = new Set<number>(ONE_OFF_CLOSURES.map((d) => parseUtcDate(d) as number));
  for (let y = startYear; y <= endYear; y++) {
    for (const h of usFederalObservedHolidaysForYear(y)) {
      holidays.add(h);
    }
  }

  let delayed = false;
  for (let d = reportMs + DAY_MS; d <= fridayMs; d += DAY_MS) {
    const dow = new Date(d).getUTCDay();
    if ((dow === 3 || dow === 4 || dow === 5) && holidays.has(d)) {
      delayed = true;
      break;
    }
  }

  const pubDateMs = delayed ? fridayMs + 3 * DAY_MS : fridayMs;
  const offsetHours = isUsEasternDstDate(pubDateMs) ? 4 : 5;
  return pubDateMs + (15 + offsetHours) * HOUR_MS + 30 * MINUTE_MS;
}

/**
 * When the STORED values of a row could first be known. A row the portal changed more than 10 minutes
 * after loading it holds the changed values, so it is dated by that change if that is later than its
 * first publication. The first publication stays in its own column.
 */
function valuesKnownAt(
  first: PublicationTime,
  createdAt: string | undefined,
  updatedAt: string | undefined
): { publishedAt: string | null; source: string; scheduledReleaseAt?: string } {
  const created = parseZonedTime(createdAt);
  const updated = parseZonedTime(updatedAt);
  if (!(updated - created > REVISION_TOLERANCE_MS)) return first;
  if (first.publishedAt !== null && Date.parse(first.publishedAt) >= updated) return first;
  return { publishedAt: updatedAt as string, source: 'portal-revised', scheduledReleaseAt: first.scheduledReleaseAt };
}

const CFTC_SERIES_START: Record<string, string> = { 'cme-bitcoin': '2018-04-10', 'cme-ether': '2021-04-06' };

/** The report is weekly. A hole, a late first report or an early last one means rows are missing. */
function cftcContinuity(series: string, keys: readonly number[], span: Span): string[] {
  if (keys.length === 0) return ['no report in the span'];
  const problems: string[] = [];
  const expectedFirst = Math.max(span.fromMs, parseUtcDate(CFTC_SERIES_START[series]) as number);
  if (keys[0] > expectedFirst + 10 * DAY_MS) problems.push(`first report ${formatUtcDate(keys[0])} is late`);
  for (let i = 1; i < keys.length; i++) {
    if (keys[i] - keys[i - 1] > 10 * DAY_MS) {
      problems.push(`reports missing between ${formatUtcDate(keys[i - 1])} and ${formatUtcDate(keys[i])}`);
    }
  }
  const last = keys[keys.length - 1];
  if (last < span.toMsExclusive - 18 * DAY_MS) problems.push(`last report ${formatUtcDate(last)} is early`);
  return problems;
}

function parseCftcReportDate(raw: unknown): string {
  if (typeof raw !== 'string' || raw.length < 10) {
    throw new Error(`cftc: invalid report_date_as_yyyy_mm_dd "${String(raw)}"`);
  }
  if (raw.length > 10 && raw[10] !== 'T' && raw[10] !== ' ') {
    throw new Error(`cftc: invalid report_date_as_yyyy_mm_dd "${raw}"`);
  }
  const datePart = raw.slice(0, 10);
  if (parseUtcDate(datePart) === null) {
    throw new Error(`cftc: invalid calendar report_date_as_yyyy_mm_dd "${raw}"`);
  }
  return datePart;
}

function parseCftcBody(body: string, expectedCode: string, expectedName: string): Record<string, unknown>[] {
  const parsed = parseJsonStrict(body, 'cftc');
  if (!Array.isArray(parsed)) {
    throw new Error('cftc: expected array');
  }
  if (parsed.length === 0) {
    throw new Error('cftc: empty response array');
  }
  if (parsed.length >= 5000) {
    throw new Error(`cftc: response reached limit (${parsed.length} rows)`);
  }
  const rows: Record<string, unknown>[] = [];
  for (const item of parsed) {
    if (!isPlainObject(item)) {
      throw new Error('cftc: expected object row');
    }
    if (item.cftc_contract_market_code !== expectedCode) {
      throw new Error(
        `cftc: unexpected cftc_contract_market_code "${String(item.cftc_contract_market_code)}" (expected "${expectedCode}")`
      );
    }
    if (item.market_and_exchange_names !== expectedName) {
      throw new Error(
        `cftc: unexpected market_and_exchange_names "${String(item.market_and_exchange_names)}" (expected "${expectedName}")`
      );
    }
    parseCftcReportDate(item.report_date_as_yyyy_mm_dd);
    rows.push(item);
  }
  return rows;
}

const cftcSource: PullSource = {
  name: 'cftc',
  minGapMs: 500,
  series: CFTC_SERIES,
  units(series) {
    if (!(series in CFTC_META)) {
      throw new Error(`Unknown cftc series "${series}"`);
    }
    return ['all'];
  },
  async fetchUnit(series, _unit, span, get) {
    const meta = CFTC_META[series];
    if (!meta) {
      throw new Error(`Unknown cftc series "${series}"`);
    }
    const fromStr = formatUtcDate(span.fromMs);
    const toStr = formatUtcDate(span.toMsExclusive - DAY_MS);
    const params = new URLSearchParams({
      // Socrata refuses the query unless the star comes first.
      $select: '*,:id,:created_at,:updated_at',
      $where: `cftc_contract_market_code='${meta.code}' AND report_date_as_yyyy_mm_dd between '${fromStr}T00:00:00.000' and '${toStr}T23:59:59.999'`,
      $order: 'report_date_as_yyyy_mm_dd',
      $limit: '5000',
    });
    const url = `https://publicreporting.cftc.gov/resource/gpe5-46if.json?${params.toString()}`;
    const resp = await get(url);
    parseCftcBody(resp.body, meta.code, meta.name);
    return [resp];
  },
  columns() {
    return null;
  },
  rows(series, _unit, span, responses) {
    const meta = CFTC_META[series];
    if (!meta) {
      return { columns: [], rows: [], keys: [], problems: [`unknown cftc series "${series}"`] };
    }
    const problems: string[] = [];
    const parsedRecords: Array<{ record: Record<string, unknown>; reportDate: string; ts: number }> = [];
    const extraKeySet = new Set<string>();

    const where =
      `cftc_contract_market_code='${meta.code}' AND report_date_as_yyyy_mm_dd between ` +
      `'${formatUtcDate(span.fromMs)}T00:00:00.000' and '${formatUtcDate(span.toMsExclusive - DAY_MS)}T23:59:59.999'`;
    for (const resp of responses) {
      if (new URL(resp.url).searchParams.get('$where') !== where) {
        problems.push(`response of another request: ${resp.url}`);
      }
      let arr: unknown;
      try {
        arr = parseJsonStrict(resp.body, 'cftc');
      } catch (err) {
        problems.push(err instanceof Error ? err.message : String(err));
        continue;
      }
      if (!Array.isArray(arr)) {
        problems.push('cftc: expected array');
        continue;
      }
      for (const item of arr) {
        if (!isPlainObject(item)) {
          problems.push('cftc: expected object row');
          continue;
        }
        let reportDate: string;
        try {
          reportDate = parseCftcReportDate(item.report_date_as_yyyy_mm_dd);
        } catch (err) {
          problems.push(err instanceof Error ? err.message : String(err));
          continue;
        }
        const ts = parseUtcDate(reportDate)!;
        if (ts < span.fromMs || ts >= span.toMsExclusive) continue;

        parsedRecords.push({ record: item, reportDate, ts });
        for (const key of Object.keys(item)) {
          if (!key.startsWith(':') && key !== 'report_date_as_yyyy_mm_dd') {
            extraKeySet.add(key);
          }
        }
      }
    }

    const extraKeys = [...extraKeySet].sort(compareStrings);
    const columns = [
      'report_date',
      'published_at',
      'published_source',
      'first_published_at',
      'scheduled_release_at',
      'portal_created_at',
      'portal_updated_at',
      ...extraKeys,
    ];

    const keyed: KeyedRow[] = parsedRecords.map(({ record, reportDate, ts }) => {
      const createdAt = typeof record[':created_at'] === 'string' ? record[':created_at'] : undefined;
      const updatedAt = typeof record[':updated_at'] === 'string' ? record[':updated_at'] : undefined;
      const first = publicationTime(reportDate, createdAt);
      const pub = valuesKnownAt(first, createdAt, updatedAt);
      const portalCreatedAt =
        record[':created_at'] === undefined || record[':created_at'] === null ? '' : String(record[':created_at']);
      const portalUpdatedAt =
        record[':updated_at'] === undefined || record[':updated_at'] === null ? '' : String(record[':updated_at']);
      const row = [
        reportDate,
        pub.publishedAt ?? '',
        pub.source,
        first.publishedAt ?? '',
        pub.scheduledReleaseAt ?? '',
        portalCreatedAt,
        portalUpdatedAt,
        ...extraKeys.map((k) => {
          const v = record[k];
          return v === undefined || v === null ? '' : String(v);
        }),
      ];
      return { key: ts, row };
    });

    const sorted = sortAndDedupeByKey(keyed, (k) => formatUtcDate(k));
    return {
      columns,
      rows: sorted.rows,
      keys: sorted.keys,
      problems: [...problems, ...sorted.problems, ...cftcContinuity(series, sorted.keys, span)],
    };
  },
};

// ---------------------------------------------------------------------------
// Source: wiki
// ---------------------------------------------------------------------------

const WIKI_CANONICAL: Record<string, string> = {
  BTC: 'Bitcoin',
  ETH: 'Ethereum',
  BNB: 'Binance',
  SOL: 'Solana (blockchain platform)',
  XRP: 'XRP Ledger',
  ADA: 'Cardano (blockchain platform)',
  DOGE: 'Dogecoin',
  AVAX: 'Avalanche (blockchain platform)',
  DOT: 'Polkadot (blockchain platform)',
  LINK: 'Chainlink (blockchain oracle)',
};

const WIKI_SERIES = Object.keys(WIKI_CANONICAL);
const WIKI_COLUMNS = ['title', 'canonical', 'date', 'ts', 'views', 'known_at', 'fetched_at'];

/** A day's count is known after the day ends plus Wikimedia's processing time, stated here as 6 hours. */
const WIKI_KNOWN_LAG_MS = 6 * HOUR_MS;

function parseWikiRedirects(body: string, canonical: string): string[] {
  const parsed = parseJsonStrict(body, 'wiki query');
  if (!isPlainObject(parsed)) {
    throw new Error('wiki query: expected JSON object');
  }
  if ('continue' in parsed && parsed.continue !== undefined) {
    throw new Error('wiki query: unexpected continue field');
  }
  if (!isPlainObject(parsed.query) || !Array.isArray(parsed.query.pages) || parsed.query.pages.length === 0) {
    throw new Error('wiki query: missing query.pages[0]');
  }
  const page = parsed.query.pages[0];
  if (!isPlainObject(page) || page.missing === true || typeof page.title !== 'string') {
    throw new Error('wiki query: page missing');
  }
  if (page.title !== canonical) {
    throw new Error(`wiki query: canonical title moved (expected "${canonical}", got "${page.title}")`);
  }

  const redirects: string[] = [];
  if (page.redirects !== undefined) {
    if (!Array.isArray(page.redirects)) {
      throw new Error('wiki query: redirects must be an array');
    }
    for (const r of page.redirects) {
      if (!isPlainObject(r) || typeof r.title !== 'string') {
        throw new Error('wiki query: invalid redirect entry');
      }
      if (r.title !== canonical) {
        redirects.push(r.title);
      }
    }
  }

  const uniqueSorted = [...new Set(redirects)].sort(compareStrings);
  return [canonical, ...uniqueSorted];
}

function parseWikiPageviewTimestamp(ts: unknown): { date: string; dayMs: number } {
  if (typeof ts !== 'string' || !/^\d{10}$/.test(ts)) {
    throw new Error(`wiki pageviews: invalid timestamp "${String(ts)}"`);
  }
  const date = `${ts.slice(0, 4)}-${ts.slice(4, 6)}-${ts.slice(6, 8)}`;
  const dayMs = parseUtcDate(date);
  if (dayMs === null) {
    throw new Error(`wiki pageviews: invalid calendar date in timestamp "${ts}"`);
  }
  return { date, dayMs };
}

function parseWikiPageviewsBody(body: string): Array<{ date: string; dayMs: number; views: number }> {
  const parsed = parseJsonStrict(body, 'wiki pageviews');
  if (!isPlainObject(parsed) || !Array.isArray(parsed.items)) {
    throw new Error('wiki pageviews: missing items array');
  }
  const out: Array<{ date: string; dayMs: number; views: number }> = [];
  for (const item of parsed.items) {
    if (!isPlainObject(item) || !isFiniteNumber(item.views)) {
      throw new Error('wiki pageviews: invalid item');
    }
    const { date, dayMs } = parseWikiPageviewTimestamp(item.timestamp);
    out.push({ date, dayMs, views: item.views });
  }
  return out;
}

function wikiViewsUrl(title: string, span: Span): string {
  const day = (ms: number) => formatUtcDate(ms).replace(/-/g, '');
  const encoded = encodeURIComponent(title.replace(/ /g, '_'));
  return (
    `https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/` +
    `${encoded}/daily/${day(span.fromMs)}00/${day(span.toMsExclusive - DAY_MS)}00`
  );
}

/** Share of days the article itself may lack between its first day with views and the span end. */
const WIKI_MAX_MISSING_SHARE = 0.01;

/** An article is read every day, so it must reach the last day of the span with hardly a hole. */
function canonicalCoverage(days: readonly number[], span: Span): string[] {
  const held = new Set(days.filter((d) => d >= span.fromMs && d < span.toMsExclusive));
  if (held.size === 0) return ['the article has no day in the span'];
  const last = span.toMsExclusive - DAY_MS;
  if (!held.has(last)) return [`the article has no views for ${formatUtcDate(last)} yet`];
  const expected = Math.round((last - Math.min(...held)) / DAY_MS) + 1;
  const missing = expected - held.size;
  return missing > expected * WIKI_MAX_MISSING_SHARE ? [`the article lacks ${missing} of ${expected} days`] : [];
}

const wikiSource: PullSource = {
  name: 'wiki',
  minGapMs: 2000,
  series: WIKI_SERIES,
  units(series) {
    if (!(series in WIKI_CANONICAL)) {
      throw new Error(`Unknown wiki series "${series}"`);
    }
    return ['all'];
  },
  async fetchUnit(series, _unit, span, get) {
    const canonical = WIKI_CANONICAL[series];
    if (!canonical) {
      throw new Error(`Unknown wiki series "${series}"`);
    }
    const queryParams = new URLSearchParams({
      action: 'query',
      titles: canonical,
      redirects: '1',
      prop: 'redirects',
      rdlimit: '500',
      rdnamespace: '0',
      format: 'json',
      formatversion: '2',
    });
    const queryUrl = `https://en.wikipedia.org/w/api.php?${queryParams.toString()}`;
    const queryResp = await get(queryUrl);
    const titles = parseWikiRedirects(queryResp.body, canonical);

    const responses: StoredResponse[] = [queryResp];

    for (const [index, title] of titles.entries()) {
      const pvUrl = wikiViewsUrl(title, span);
      // A redirect may never have been read. The article itself must answer.
      const pvResp = await get(pvUrl, index > 0);
      responses.push(pvResp);
      if (pvResp.status === 404) {
        if (index === 0) throw new Error(`wiki ${series}: no views for the article ${title}`);
        continue;
      }
      const items = parseWikiPageviewsBody(pvResp.body);
      if (index === 0) {
        const problems = canonicalCoverage(items.map((i) => i.dayMs), span);
        if (problems.length > 0) throw new Error(`wiki ${series}: ${problems.join('; ')}`);
      }
    }
    return responses;
  },
  columns() {
    return [...WIKI_COLUMNS];
  },
  rows(series, _unit, span, responses) {
    const canonical = WIKI_CANONICAL[series];
    if (!canonical) {
      return { columns: [...WIKI_COLUMNS], rows: [], keys: [], problems: [`unknown wiki series "${series}"`] };
    }
    if (responses.length === 0) {
      return { columns: [...WIKI_COLUMNS], rows: [], keys: [], problems: ['wiki: missing query response'] };
    }

    let titles: string[];
    try {
      titles = parseWikiRedirects(responses[0].body, canonical);
    } catch (err) {
      return {
        columns: [...WIKI_COLUMNS],
        rows: [],
        keys: [],
        problems: [err instanceof Error ? err.message : String(err)],
      };
    }

    if (new URL(responses[0].url).searchParams.get('titles') !== canonical) {
      return { columns: [...WIKI_COLUMNS], rows: [], keys: [], problems: [`response of another request: ${responses[0].url}`] };
    }

    if (responses.length !== 1 + titles.length) {
      return {
        columns: [...WIKI_COLUMNS],
        rows: [],
        keys: [],
        problems: [`wiki: expected ${1 + titles.length} responses, got ${responses.length}`],
      };
    }

    const allRows: string[][] = [];
    const allKeys: number[] = [];
    const problems: string[] = [];

    for (let i = 0; i < titles.length; i++) {
      const title = titles[i];
      const isCanonical = i === 0 ? '1' : '0';
      const resp = responses[1 + i];
      if (resp.url !== wikiViewsUrl(title, span)) problems.push(`response of another request: ${resp.url}`);
      if (resp.status === 404) {
        if (i === 0) problems.push(`no views for the article ${title}`);
        continue;
      }

      let items: ReturnType<typeof parseWikiPageviewsBody>;
      try {
        items = parseWikiPageviewsBody(resp.body);
      } catch (err) {
        problems.push(err instanceof Error ? err.message : String(err));
        continue;
      }

      const keyed: KeyedRow[] = [];
      for (const item of items) {
        if (item.dayMs < span.fromMs || item.dayMs >= span.toMsExclusive) continue;
        const row = [
          title,
          isCanonical,
          item.date,
          String(item.dayMs),
          String(item.views),
          isoTime(item.dayMs + DAY_MS + WIKI_KNOWN_LAG_MS),
        ];
        keyed.push({ key: item.dayMs, row: [...row, fetchedAt(resp)], identity: row });
      }

      if (i === 0) problems.push(...canonicalCoverage(keyed.map((k) => k.key), span));
      const sorted = sortAndDedupeByKey(keyed, (k) => `${title} ${formatUtcDate(k)}`);
      allRows.push(...sorted.rows);
      allKeys.push(...sorted.keys);
      problems.push(...sorted.problems);
    }

    return {
      columns: [...WIKI_COLUMNS],
      rows: allRows,
      keys: allKeys,
      problems,
    };
  },
};

export const SOURCES: Record<PullSource['name'], PullSource> = {
  dvol: dvolSource,
  cftc: cftcSource,
  wiki: wikiSource,
  candles: candlesSource,
};
