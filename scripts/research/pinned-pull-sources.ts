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

function parseJsonStrict(body: string, label: string): unknown {
  try {
    return JSON.parse(body);
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    throw new Error(`${label}: invalid JSON (${msg})`);
  }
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
  const keys: number[] = [];
  const problems: string[] = [];

  for (const item of items) {
    if (keys.length > 0 && keys[keys.length - 1] === item.key) {
      const prevRow = rows[rows.length - 1];
      if (!rowsEqual(prevRow, item.row)) {
        problems.push(`conflicting duplicate rows for key ${keyLabel(item.key)}`);
      }
      continue;
    }
    keys.push(item.key);
    rows.push(item.row);
  }

  return { rows, keys, problems };
}

// ---------------------------------------------------------------------------
// Source: dvol
// ---------------------------------------------------------------------------

const DVOL_SERIES = ['BTC', 'ETH'] as const;
const DVOL_COLUMNS = ['ts', 'iso', 'open', 'high', 'low', 'close'];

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
  const cont = parsed.result.continuation;
  if (cont === null || cont === undefined) {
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
    const problems: string[] = [];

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
        items.push({
          key: ts,
          row: [String(ts), new Date(ts).toISOString(), String(open), String(high), String(low), String(close)],
        });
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
const CANDLES_COLUMNS = ['ts', 'iso', 'open', 'high', 'low', 'close', 'volume', 'quote_volume'];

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
        if (candles.length === 0) {
          break;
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
      try {
        if (meta.exchange === 'coinbase') {
          const parsed = parseCoinbaseBody(resp.body);
          for (const [timeSec, low, high, open, close, volume] of parsed) {
            const ts = timeSec * 1000;
            if (ts < windowStart || ts >= windowEnd) continue;
            items.push({
              key: ts,
              row: [
                String(ts),
                new Date(ts).toISOString(),
                String(open),
                String(high),
                String(low),
                String(close),
                String(volume),
                '',
              ],
            });
          }
        } else {
          const parsed = parseUpbitBody(resp.body, meta.symbol);
          for (const c of parsed) {
            if (c.ts < windowStart || c.ts >= windowEnd) continue;
            items.push({
              key: c.ts,
              row: [
                String(c.ts),
                new Date(c.ts).toISOString(),
                String(c.open),
                String(c.high),
                String(c.low),
                String(c.close),
                String(c.volume),
                String(c.quoteVolume),
              ],
            });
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

/**
 * The portal bulk loaded every older report on 2022-09-13, the 2022-09-06 report included, so the
 * load time of a row is its publication time only from the next report on.
 */
const FIRST_LIVE_LOADED_REPORT = '2022-09-13';

/**
 * Computes CFTC COT report publication time from report date and Socrata :created_at.
 */
export function publicationTime(
  reportDate: string,
  createdAt: string | undefined
): {
  publishedAt: string | null;
  source: 'portal-created-at' | 'computed-schedule' | 'unknown-shutdown';
} {
  const reportMs = parseUtcDate(reportDate);
  if (reportMs === null) {
    throw new Error(`Invalid reportDate "${reportDate}"`);
  }

  if (reportDate >= FIRST_LIVE_LOADED_REPORT && createdAt !== undefined) {
    const createdMs = Date.parse(createdAt);
    if (Number.isFinite(createdMs)) {
      const diffMs = createdMs - reportMs;
      if (diffMs >= 2 * DAY_MS && diffMs <= 80 * DAY_MS) {
        return { publishedAt: createdAt, source: 'portal-created-at' };
      }
    }
  }

  if (reportDate >= '2018-12-18' && reportDate <= '2019-02-26') {
    return { publishedAt: null, source: 'unknown-shutdown' };
  }

  const reportDow = new Date(reportMs).getUTCDay();
  const daysUntilFriday = (5 - reportDow + 7) % 7;
  const fridayMs = reportMs + daysUntilFriday * DAY_MS;

  const startYear = new Date(reportMs).getUTCFullYear();
  const endYear = new Date(fridayMs).getUTCFullYear() + 1;
  const holidays = new Set<number>();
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
  const pubTsMs = pubDateMs + (15 + offsetHours) * HOUR_MS + 30 * MINUTE_MS;

  return {
    publishedAt: new Date(pubTsMs).toISOString(),
    source: 'computed-schedule',
  };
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

    for (const resp of responses) {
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
      'portal_created_at',
      'portal_updated_at',
      ...extraKeys,
    ];

    const keyed: KeyedRow[] = parsedRecords.map(({ record, reportDate, ts }) => {
      const createdAt = typeof record[':created_at'] === 'string' ? record[':created_at'] : undefined;
      const pub = publicationTime(reportDate, createdAt);
      const portalCreatedAt =
        record[':created_at'] === undefined || record[':created_at'] === null ? '' : String(record[':created_at']);
      const portalUpdatedAt =
        record[':updated_at'] === undefined || record[':updated_at'] === null ? '' : String(record[':updated_at']);
      const row = [
        reportDate,
        pub.publishedAt ?? '',
        pub.source,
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
      problems: [...problems, ...sorted.problems],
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
const WIKI_COLUMNS = ['title', 'canonical', 'date', 'ts', 'views'];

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

    const fromYmd = formatUtcDate(span.fromMs).replace(/-/g, '');
    const toYmd = formatUtcDate(span.toMsExclusive - DAY_MS).replace(/-/g, '');
    const responses: StoredResponse[] = [queryResp];
    let totalRows = 0;

    for (const title of titles) {
      const encodedTitle = encodeURIComponent(title.replace(/ /g, '_'));
      const pvUrl = `https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user/${encodedTitle}/daily/${fromYmd}00/${toYmd}00`;
      const pvResp = await get(pvUrl, true);
      responses.push(pvResp);
      if (pvResp.status === 404) {
        continue;
      }
      const items = parseWikiPageviewsBody(pvResp.body);
      for (const item of items) {
        if (item.dayMs >= span.fromMs && item.dayMs < span.toMsExclusive) {
          totalRows++;
        }
      }
    }

    if (totalRows === 0) {
      throw new Error(`wiki ${series}: no pageviews rows for any title`);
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
      if (resp.status === 404) continue;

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
        keyed.push({
          key: item.dayMs,
          row: [title, isCanonical, item.date, String(item.dayMs), String(item.views)],
        });
      }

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
