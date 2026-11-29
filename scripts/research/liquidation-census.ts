/**
 * BINANCE LIQUIDATION CENSUS.
 *
 * PURPOSE.
 * A return-free census of the stored Binance liquidation orders. Counts, sizes, clock, recorder
 * coverage, the one-per-second cap and burst counts. No price series is read, no return is computed,
 * nothing is judged, the ledger is unchanged.
 *
 * WHAT THE DATA IS.
 * Binance's `!forceOrder@arr` stream sends at most the latest liquidation order per symbol per
 * 1,000 ms, so every count and every sum here is a LOWER BOUND, never the market total. The
 * SATURATION section measures how often that cap was binding.
 *
 * DEFINITIONS.
 * - Class: `coin_m` when `symbolType === 2`, else `usdt` for `*USDT`, `usdc` for `*USDC`, else `other`.
 *   Judged rows are class `usdt` with `status === 'FILLED'`.
 * - Notional: `avgPrice * filledAccumulatedQty` in USD, rounded to 2 decimals only in the report.
 * - Burst: consecutive active minutes for one `(symbol, side)` at most `BURST_GAP_MS` apart, counted
 *   when total notional is at least `thresholdUsd` and rows is at least `BURST_MIN_ROWS`.
 * - Saturation: per `usdt` symbol across every status on distinct EVENT times (Binance's push time `E`)
 *   sorted ascending. Intervals in `[CAP_MIN_MS, CAP_MAX_MS]` count as cap-spaced: the next push came as
 *   soon as the cap allowed, so more liquidations of that symbol may have been hidden in between.
 *   Intervals `< CAP_MIN_MS` count as faster and would contradict the cap. The cap is on pushes, not on
 *   trades: trade times of consecutive pushes can be closer than a second (measured on the 2026-11-29
 *   export: no two pushes of one symbol under 1,000 ms apart, 2.3% of trade time gaps under 900 ms).
 * - Late rows: `receivedAt - eventTime` is how long the recorder took to see a push. `over1s` and
 *   `over10s` count rows later than that. It measures the recorder and the network path, not the market.
 *
 * Usage:
 *   npx tsx scripts/research/liquidation-census.ts --in <DIR> --out <FILE>
 */

import { createReadStream, existsSync, mkdirSync, readdirSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
import { createGunzip } from 'node:zlib';

export const SCHEMA_VERSION = 1;
export const MINUTE_MS = 60_000;
export const DAY_MS = 86_400_000;
/** Same merge gap and minimum row count as the Lighter lock horizon-l1 (BURST_GAP_MS, BURST_MIN_ROWS). */
export const BURST_GAP_MS = 5 * MINUTE_MS;
export const BURST_MIN_ROWS = 3;
export const BURST_THRESHOLDS_USD: readonly number[] = [100_000, 1_000_000, 10_000_000];
/** Two pushes of one symbol this far apart (event time) count as spaced by the one-per-second cap. */
export const CAP_MIN_MS = 1_000;
export const CAP_MAX_MS = 1_100;
export const SIGNAL_COINS: readonly string[] = ['BTCUSDT', 'ETHUSDT', 'BNBUSDT', 'SOLUSDT', 'XRPUSDT', 'ADAUSDT', 'DOGEUSDT', 'AVAXUSDT', 'DOTUSDT', 'LINKUSDT'];
export const TOP_SYMBOLS = 30;
export const QUANTILES: readonly number[] = [0.1, 0.25, 0.5, 0.75, 0.9, 0.99];

const SIGNAL_COIN_SET = new Set<string>(SIGNAL_COINS);
const EVENT_FILE_RE = /^events-\d{4}-\d{2}-\d{2}\.jsonl\.gz$/;

export interface LiqRow {
  symbol: string; side: 'BUY' | 'SELL'; status: string; orderType: string; timeInForce: string;
  avgPrice: number; filledAccumulatedQty: number; tradeTime: number; eventTime: number; receivedAt: number; symbolType: number | null;
}
export interface GapRow { start: number; end: number | null; reason: string }
export type LiqClass = 'usdt' | 'usdc' | 'coin_m' | 'other';
export interface Burst { symbol: string; side: 'BUY' | 'SELL'; startMs: number; endMs: number; minutes: number; rows: number; usd: number }
export interface QuantileSetResult { n: number; min: number | null; max: number | null; q: Record<string, number | null> }

export interface CensusReport {
  schema: number;
  input: { files: string[]; rows: number; invalidRows: number; firstTradeTime: string | null; lastTradeTime: string | null; spanDays: number };
  classes: Record<LiqClass, number>;
  statuses: Record<string, number>;
  orderTypes: Record<string, number>;
  judged: { rows: number; usd: number; sellRows: number; sellUsd: number; buyRows: number; buyUsd: number; symbols: number };
  coverage: {
    gaps: number; invalidGapRows: number; openGaps: number; byReason: Record<string, { gaps: number; ms: number }>;
    gapMs: number; spanMs: number; coveredShare: number | null; longest: { start: string; minutes: number; reason: string }[];
  };
  daily: { day: string; rows: number; usd: number; sellUsd: number; buyUsd: number; symbols: number }[];
  dailySummary: { rows: QuantileSetResult; usd: QuantileSetResult };
  sizes: { usd: QuantileSetResult; atLeast10k: number; atLeast100k: number; atLeast1m: number };
  topSymbols: { symbol: string; rows: number; usd: number; sellShareUsd: number | null }[];
  top10UsdShare: number | null;
  signalCoins: { symbol: string; rows: number; usd: number; medianUsd: number | null; p90Usd: number | null; maxUsd: number | null }[];
  hours: { hour: number; rows: number; usd: number }[];
  weekdays: { weekday: number; rows: number; usd: number }[];
  latency: {
    receivedMinusEvent: QuantileSetResult; eventMinusTrade: QuantileSetResult; negativeReceived: number;
    over1s: number; over10s: number;
    /** Every row, by UTC day of tradeTime, ascending. */
    byDay: { day: string; rows: number; over1s: number; over10s: number }[];
  };
  saturation: {
    events: number; capSpaced: number; faster: number; capSpacedShare: number | null; fasterShare: number | null;
    longestRuns: { symbol: string; longestRun: number }[];
  };
  bursts: {
    thresholdUsd: number; bursts: number; sell: number; buy: number; symbols: number; days: number; symbolDays: number;
    signalCoinBursts: number; minutes: QuantileSetResult; byMonth: Record<string, number>;
  }[];
  marketMinutes: { activeMinutes: number; usd: QuantileSetResult; atLeast1m: number; atLeast10m: number };
}

const isPlainObject = (v: unknown): v is Record<string, unknown> => {
  if (typeof v !== 'object' || v === null || Array.isArray(v)) return false;
  const proto = Object.getPrototypeOf(v) as unknown;
  return proto === Object.prototype || proto === null;
};
const isFin = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const cmpStr = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);
const roundN = (x: number, f: number): number => (x === 0 ? 0 : Math.round(x * f) / f);
const round2 = (x: number): number => roundN(x, 100);

function getOrSet<K, V>(map: Map<K, V>, key: K, create: () => V): V {
  let val = map.get(key);
  if (val === undefined) { val = create(); map.set(key, val); }
  return val;
}

function sortRecord<V>(entries: Iterable<[string, V]>): Record<string, V> {
  const out: Record<string, V> = {};
  for (const [k, v] of Array.from(entries).sort(([a], [b]) => cmpStr(a, b))) out[k] = v;
  return out;
}

export function parseLiqRow(json: unknown): LiqRow | null {
  if (!isPlainObject(json)) return null;
  const { symbol, side, status, orderType, timeInForce, avgPrice, filledAccumulatedQty, tradeTime, eventTime, receivedAt, symbolType } = json;
  if (typeof symbol !== 'string' || symbol.length === 0 || (side !== 'BUY' && side !== 'SELL')) return null;
  if (typeof status !== 'string' || typeof orderType !== 'string' || typeof timeInForce !== 'string') return null;
  if (!isFin(avgPrice) || !isFin(filledAccumulatedQty) || !isFin(tradeTime) || !isFin(eventTime) || !isFin(receivedAt)) return null;
  if (tradeTime <= 0 || avgPrice < 0 || filledAccumulatedQty < 0) return null;
  return {
    symbol, side, status, orderType, timeInForce, avgPrice, filledAccumulatedQty,
    tradeTime, eventTime, receivedAt, symbolType: isFin(symbolType) ? symbolType : null,
  };
}

export function parseGapRow(json: unknown): GapRow | null {
  if (!isPlainObject(json)) return null;
  const { start, end, reason } = json;
  if (!isFin(start) || typeof reason !== 'string') return null;
  return { start, end: isFin(end) ? end : null, reason };
}

export function classify(symbol: string, symbolType: number | null): LiqClass {
  if (symbolType === 2) return 'coin_m';
  if (symbol.endsWith('USDT')) return 'usdt';
  if (symbol.endsWith('USDC')) return 'usdc';
  return 'other';
}

export function notionalUsd(row: LiqRow): number {
  return row.avgPrice * row.filledAccumulatedQty;
}

export function quantile(sortedAscending: readonly number[], q: number): number | null {
  const n = sortedAscending.length;
  if (n === 0) return null;
  const pos = q * (n - 1);
  const lo = Math.floor(pos);
  const hi = Math.min(lo + 1, n - 1);
  return sortedAscending[lo] + (pos - lo) * (sortedAscending[hi] - sortedAscending[lo]);
}

export function quantileSet(values: number[]): QuantileSetResult {
  const sorted = values.length > 0 ? values.slice().sort((a, b) => a - b) : [];
  const q: Record<string, number | null> = {};
  for (const p of QUANTILES) q[`p${Math.round(p * 100)}`] = quantile(sorted, p);
  return {
    n: sorted.length, min: sorted.length > 0 ? sorted[0] : null,
    max: sorted.length > 0 ? sorted[sorted.length - 1] : null, q: sortRecord(Object.entries(q)),
  };
}

function roundMoneyQuantiles(qs: QuantileSetResult): QuantileSetResult {
  const q: Record<string, number | null> = {};
  for (const k of Object.keys(qs.q).sort(cmpStr)) q[k] = qs.q[k] === null ? null : round2(qs.q[k]!);
  return { n: qs.n, min: qs.min === null ? null : round2(qs.min), max: qs.max === null ? null : round2(qs.max), q };
}

export function utcDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

export function utcMonth(ms: number): string {
  return new Date(ms).toISOString().slice(0, 7);
}

export function gapReasonClass(reason: string): string {
  if (reason.startsWith('closed')) return 'closed';
  if (reason.startsWith('stale')) return 'stale';
  if (reason.startsWith('shutdown')) return 'shutdown';
  if (reason === 'process-start') return 'process-start';
  if (reason.startsWith('connect-timeout')) return 'connect-timeout';
  return 'other';
}

export function formBursts(
  symbol: string, side: 'BUY' | 'SELL', minuteTotals: ReadonlyMap<number, { rows: number; usd: number }>, gapMs: number
): Burst[] {
  const keys = Array.from(minuteTotals.keys()).sort((a, b) => a - b);
  if (keys.length === 0) return [];
  const bursts: Burst[] = [];
  let startMs = keys[0];
  let lastMs = keys[0];
  let { rows, usd } = minuteTotals.get(keys[0])!;
  for (let i = 1; i < keys.length; i++) {
    const m = keys[i];
    const cur = minuteTotals.get(m)!;
    if (m - lastMs <= gapMs) { lastMs = m; rows += cur.rows; usd += cur.usd; } else {
      const endMs = lastMs + MINUTE_MS;
      bursts.push({ symbol, side, startMs, endMs, minutes: (endMs - startMs) / MINUTE_MS, rows, usd });
      startMs = m; lastMs = m; rows = cur.rows; usd = cur.usd;
    }
  }
  const endMs = lastMs + MINUTE_MS;
  bursts.push({ symbol, side, startMs, endMs, minutes: (endMs - startMs) / MINUTE_MS, rows, usd });
  return bursts;
}

export function capStats(sortedTimes: readonly number[]): { events: number; capSpaced: number; faster: number; longestRun: number } {
  let capSpaced = 0;
  let faster = 0;
  let longestRun = 0;
  let run = 0;
  for (let i = 1; i < sortedTimes.length; i++) {
    const d = sortedTimes[i] - sortedTimes[i - 1];
    if (d >= CAP_MIN_MS && d <= CAP_MAX_MS) { capSpaced++; run++; if (run > longestRun) longestRun = run; } else {
      run = 0;
      if (d < CAP_MIN_MS) faster++;
    }
  }
  return { events: sortedTimes.length, capSpaced, faster, longestRun };
}

export class Census {
  private rows = 0;
  private invalidRows = 0;
  private minTradeTime: number | null = null;
  private maxTradeTime: number | null = null;
  private classes: Record<LiqClass, number> = { coin_m: 0, other: 0, usdc: 0, usdt: 0 };
  private statuses = new Map<string, number>();
  private orderTypes = new Map<string, number>();
  private judgedRows = 0;
  private judgedUsd = 0;
  private sellRows = 0;
  private sellUsd = 0;
  private buyRows = 0;
  private buyUsd = 0;
  private judgedSymbols = new Set<string>();
  private daily = new Map<string, { rows: number; usd: number; sellUsd: number; buyUsd: number; symbols: Set<string> }>();
  private judgedUsds: number[] = [];
  private atLeast10k = 0;
  private atLeast100k = 0;
  private atLeast1m = 0;
  private bySymbol = new Map<string, { rows: number; usd: number; sellUsd: number }>();
  private signalValues = new Map<string, { rows: number; usd: number; values: number[] }>(
    SIGNAL_COINS.map((sym) => [sym, { rows: 0, usd: 0, values: [] }])
  );
  private hours = Array.from({ length: 24 }, (_, hour) => ({ hour, rows: 0, usd: 0 }));
  private weekdays = Array.from({ length: 7 }, (_, weekday) => ({ weekday, rows: 0, usd: 0 }));
  private receivedMinusEvent: number[] = [];
  private eventMinusTrade: number[] = [];
  private negativeReceived = 0;
  private lateByDay = new Map<string, { rows: number; over1s: number; over10s: number }>();
  private usdtTimes = new Map<string, number[]>();
  private burstMinutes: Record<'BUY' | 'SELL', Map<string, Map<number, { rows: number; usd: number }>>> = { BUY: new Map(), SELL: new Map() };
  private marketMinutes = new Map<number, number>();

  addInvalid(): void { this.invalidRows++; }

  add(row: LiqRow): void {
    this.rows++;
    if (this.minTradeTime === null || row.tradeTime < this.minTradeTime) this.minTradeTime = row.tradeTime;
    if (this.maxTradeTime === null || row.tradeTime > this.maxTradeTime) this.maxTradeTime = row.tradeTime;

    const cls = classify(row.symbol, row.symbolType);
    this.classes[cls]++;
    this.statuses.set(row.status, (this.statuses.get(row.status) ?? 0) + 1);
    const otKey = `${row.orderType}/${row.timeInForce}`;
    this.orderTypes.set(otKey, (this.orderTypes.get(otKey) ?? 0) + 1);

    const recLat = row.receivedAt - row.eventTime;
    this.receivedMinusEvent.push(recLat);
    if (recLat < 0) this.negativeReceived++;
    const late = getOrSet(this.lateByDay, utcDay(row.tradeTime), () => ({ rows: 0, over1s: 0, over10s: 0 }));
    late.rows++;
    if (recLat > 1_000) late.over1s++;
    if (recLat > 10_000) late.over10s++;
    this.eventMinusTrade.push(row.eventTime - row.tradeTime);

    if (cls === 'usdt') getOrSet(this.usdtTimes, row.symbol, () => []).push(row.eventTime);
    if (cls !== 'usdt' || row.status !== 'FILLED') return;

    const usd = notionalUsd(row);
    const isSell = row.side === 'SELL';
    this.judgedRows++;
    this.judgedUsd += usd;
    this.judgedSymbols.add(row.symbol);
    if (isSell) { this.sellRows++; this.sellUsd += usd; } else { this.buyRows++; this.buyUsd += usd; }

    const d = getOrSet(this.daily, utcDay(row.tradeTime), () => ({ rows: 0, usd: 0, sellUsd: 0, buyUsd: 0, symbols: new Set<string>() }));
    d.rows++; d.usd += usd;
    if (isSell) d.sellUsd += usd; else d.buyUsd += usd;
    d.symbols.add(row.symbol);

    this.judgedUsds.push(usd);
    if (usd >= 10_000) this.atLeast10k++;
    if (usd >= 100_000) this.atLeast100k++;
    if (usd >= 1_000_000) this.atLeast1m++;

    const sym = getOrSet(this.bySymbol, row.symbol, () => ({ rows: 0, usd: 0, sellUsd: 0 }));
    sym.rows++; sym.usd += usd;
    if (isSell) sym.sellUsd += usd;

    const sig = this.signalValues.get(row.symbol);
    if (sig) { sig.rows++; sig.usd += usd; sig.values.push(usd); }

    const dt = new Date(row.tradeTime);
    this.hours[dt.getUTCHours()].rows++; this.hours[dt.getUTCHours()].usd += usd;
    const wd = (dt.getUTCDay() + 6) % 7;
    this.weekdays[wd].rows++; this.weekdays[wd].usd += usd;

    const minuteStart = Math.floor(row.tradeTime / MINUTE_MS) * MINUTE_MS;
    this.marketMinutes.set(minuteStart, (this.marketMinutes.get(minuteStart) ?? 0) + usd);

    const symMins = getOrSet(this.burstMinutes[row.side], row.symbol, () => new Map<number, { rows: number; usd: number }>());
    const mEntry = getOrSet(symMins, minuteStart, () => ({ rows: 0, usd: 0 }));
    mEntry.rows++; mEntry.usd += usd;
  }

  private buildCoverage(gaps: GapRow[], invalidGapRows: number): CensusReport['coverage'] {
    const first = this.minTradeTime;
    const last = this.maxTradeTime;
    const spanMs = first !== null && last !== null ? last - first : 0;
    let openGaps = 0;
    let gapMs = 0;
    const byReason = new Map<string, { gaps: number; ms: number }>();
    const closed: { startMs: number; durationMs: number; reason: string }[] = [];

    for (const gap of gaps) {
      if (gap.end === null) openGaps++;
      const clippedMs = first !== null && last !== null ? Math.max(0, Math.min(gap.end ?? last, last) - Math.max(gap.start, first)) : 0;
      gapMs += clippedMs;
      const reasonEntry = getOrSet(byReason, gapReasonClass(gap.reason), () => ({ gaps: 0, ms: 0 }));
      reasonEntry.gaps++; reasonEntry.ms += clippedMs;
      if (gap.end !== null) closed.push({ startMs: gap.start, durationMs: Math.max(0, gap.end - gap.start), reason: gap.reason });
    }
    closed.sort((a, b) => b.durationMs - a.durationMs || a.startMs - b.startMs || cmpStr(a.reason, b.reason));
    return {
      gaps: gaps.length, invalidGapRows, openGaps, byReason: sortRecord(byReason.entries()), gapMs, spanMs,
      coveredShare: spanMs > 0 ? roundN(1 - gapMs / spanMs, 1_000_000) : null,
      longest: closed.slice(0, 10).map((g) => ({ start: new Date(g.startMs).toISOString(), minutes: round2(g.durationMs / MINUTE_MS), reason: g.reason })),
    };
  }

  private buildSaturation(): CensusReport['saturation'] {
    let events = 0; let capSpaced = 0; let faster = 0;
    const runs: { symbol: string; longestRun: number }[] = [];
    for (const [symbol, rawTimes] of this.usdtTimes.entries()) {
      const stats = capStats(Array.from(new Set(rawTimes)).sort((a, b) => a - b));
      events += stats.events; capSpaced += stats.capSpaced; faster += stats.faster;
      runs.push({ symbol, longestRun: stats.longestRun });
    }
    runs.sort((a, b) => b.longestRun - a.longestRun || cmpStr(a.symbol, b.symbol));
    const diffs = events - this.usdtTimes.size;
    return {
      events, capSpaced, faster,
      capSpacedShare: diffs > 0 ? roundN(capSpaced / diffs, 10_000) : null,
      fasterShare: diffs > 0 ? roundN(faster / diffs, 10_000) : null,
      longestRuns: runs.slice(0, 5),
    };
  }

  private buildBursts(): CensusReport['bursts'] {
    const allBursts: Burst[] = [];
    for (const side of ['SELL', 'BUY'] as const) {
      for (const [symbol, mins] of this.burstMinutes[side].entries()) allBursts.push(...formBursts(symbol, side, mins, BURST_GAP_MS));
    }
    return BURST_THRESHOLDS_USD.map((thresholdUsd) => {
      let bursts = 0; let sell = 0; let buy = 0; let signalCoinBursts = 0;
      const symbols = new Set<string>(); const days = new Set<string>(); const symbolDays = new Set<string>();
      const minutes: number[] = []; const byMonth = new Map<string, number>();
      for (const b of allBursts) {
        if (b.usd < thresholdUsd || b.rows < BURST_MIN_ROWS) continue;
        bursts++;
        if (b.side === 'SELL') sell++; else buy++;
        symbols.add(b.symbol);
        const day = utcDay(b.startMs); days.add(day); symbolDays.add(`${b.symbol}\0${day}`);
        if (SIGNAL_COIN_SET.has(b.symbol)) signalCoinBursts++;
        minutes.push(b.minutes);
        const month = utcMonth(b.startMs); byMonth.set(month, (byMonth.get(month) ?? 0) + 1);
      }
      return {
        thresholdUsd, bursts, sell, buy, symbols: symbols.size, days: days.size,
        symbolDays: symbolDays.size, signalCoinBursts, minutes: quantileSet(minutes), byMonth: sortRecord(byMonth.entries()),
      };
    });
  }

  finish(gaps: GapRow[], files: string[], invalidGapRows = 0): CensusReport {
    const spanMs = this.minTradeTime !== null && this.maxTradeTime !== null ? this.maxTradeTime - this.minTradeTime : 0;
    const dailyEntries = Array.from(this.daily.entries()).sort(([a], [b]) => cmpStr(a, b));
    const symbolTotals = Array.from(this.bySymbol.entries())
      .map(([symbol, s]) => ({ symbol, rows: s.rows, usd: s.usd, sellUsd: s.sellUsd }))
      .sort((a, b) => b.usd - a.usd || cmpStr(a.symbol, b.symbol));
    const top10Usd = symbolTotals.slice(0, 10).reduce((acc, s) => acc + s.usd, 0);
    const minuteUsds = Array.from(this.marketMinutes.values());
    const lateDays = Array.from(this.lateByDay.entries()).sort(([x], [y]) => cmpStr(x, y)).map(([day, d]) => ({ day, ...d }));

    return {
      schema: SCHEMA_VERSION,
      input: {
        files: files.slice().sort(cmpStr), rows: this.rows, invalidRows: this.invalidRows,
        firstTradeTime: this.minTradeTime !== null ? new Date(this.minTradeTime).toISOString() : null,
        lastTradeTime: this.maxTradeTime !== null ? new Date(this.maxTradeTime).toISOString() : null,
        spanDays: spanMs > 0 ? round2(spanMs / DAY_MS) : 0,
      },
      classes: sortRecord(Object.entries(this.classes)) as Record<LiqClass, number>,
      statuses: sortRecord(this.statuses.entries()),
      orderTypes: sortRecord(this.orderTypes.entries()),
      judged: {
        rows: this.judgedRows, usd: round2(this.judgedUsd), sellRows: this.sellRows, sellUsd: round2(this.sellUsd),
        buyRows: this.buyRows, buyUsd: round2(this.buyUsd), symbols: this.judgedSymbols.size,
      },
      coverage: this.buildCoverage(gaps, invalidGapRows),
      daily: dailyEntries.map(([day, d]) => ({
        day, rows: d.rows, usd: round2(d.usd), sellUsd: round2(d.sellUsd), buyUsd: round2(d.buyUsd), symbols: d.symbols.size,
      })),
      dailySummary: {
        rows: quantileSet(dailyEntries.map(([, d]) => d.rows)),
        usd: roundMoneyQuantiles(quantileSet(dailyEntries.map(([, d]) => d.usd))),
      },
      sizes: {
        usd: roundMoneyQuantiles(quantileSet(this.judgedUsds)),
        atLeast10k: this.atLeast10k, atLeast100k: this.atLeast100k, atLeast1m: this.atLeast1m,
      },
      topSymbols: symbolTotals.slice(0, TOP_SYMBOLS).map((s) => ({
        symbol: s.symbol, rows: s.rows, usd: round2(s.usd), sellShareUsd: s.usd > 0 ? roundN(s.sellUsd / s.usd, 10_000) : null,
      })),
      top10UsdShare: this.judgedUsd > 0 ? roundN(top10Usd / this.judgedUsd, 10_000) : null,
      signalCoins: SIGNAL_COINS.map((symbol) => {
        const entry = this.signalValues.get(symbol)!;
        const sorted = entry.values.slice().sort((a, b) => a - b);
        const medianRaw = quantile(sorted, 0.5); const p90Raw = quantile(sorted, 0.9);
        const maxRaw = sorted.length > 0 ? sorted[sorted.length - 1] : null;
        return {
          symbol, rows: entry.rows, usd: round2(entry.usd),
          medianUsd: medianRaw === null ? null : round2(medianRaw),
          p90Usd: p90Raw === null ? null : round2(p90Raw),
          maxUsd: maxRaw === null ? null : round2(maxRaw),
        };
      }),
      hours: this.hours.map((h) => ({ hour: h.hour, rows: h.rows, usd: round2(h.usd) })),
      weekdays: this.weekdays.map((w) => ({ weekday: w.weekday, rows: w.rows, usd: round2(w.usd) })),
      latency: {
        receivedMinusEvent: quantileSet(this.receivedMinusEvent),
        eventMinusTrade: quantileSet(this.eventMinusTrade),
        negativeReceived: this.negativeReceived,
        over1s: lateDays.reduce((sum, d) => sum + d.over1s, 0),
        over10s: lateDays.reduce((sum, d) => sum + d.over10s, 0),
        byDay: lateDays,
      },
      saturation: this.buildSaturation(),
      bursts: this.buildBursts(),
      marketMinutes: {
        activeMinutes: minuteUsds.length, usd: roundMoneyQuantiles(quantileSet(minuteUsds)),
        atLeast1m: minuteUsds.filter((u) => u >= 1_000_000).length,
        atLeast10m: minuteUsds.filter((u) => u >= 10_000_000).length,
      },
    };
  }
}

export async function readJsonLinesGz(filePath: string, onLine: (json: unknown) => void, onBad: () => void): Promise<void> {
  const input = createReadStream(filePath);
  const gunzip = createGunzip();
  const rl = createInterface({ input: gunzip, crlfDelay: Infinity });
  const streamError = new Promise<never>((_, reject) => { input.once('error', reject); gunzip.once('error', reject); });
  input.pipe(gunzip);
  try {
    await Promise.race([
      streamError,
      (async () => {
        for await (const line of rl) {
          if (line.trim() === '') continue;
          try { onLine(JSON.parse(line) as unknown); } catch { onBad(); }
        }
      })(),
    ]);
  } finally { rl.close(); gunzip.destroy(); input.destroy(); }
}

export function parseArgs(argv: string[]): { in: string; out: string } {
  let inDir: string | undefined; let outFile: string | undefined;
  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i];
    if (flag === '--in' || flag === '--out') {
      const val = argv[++i];
      if (!val || val.startsWith('--')) throw new Error('usage: liquidation-census --in <DIR> --out <FILE>');
      if (flag === '--in') { if (inDir !== undefined) throw new Error('usage: repeated flag --in'); inDir = val; }
      else { if (outFile !== undefined) throw new Error('usage: repeated flag --out'); outFile = val; }
    } else { throw new Error(`usage: unknown argument ${flag}`); }
  }
  if (!inDir || !outFile) throw new Error('usage: liquidation-census --in <DIR> --out <FILE>');
  return { in: inDir, out: outFile };
}

export async function main(argv: string[] = process.argv.slice(2)): Promise<number> {
  let args: { in: string; out: string };
  try { args = parseArgs(argv); } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    return 64;
  }

  const eventFiles = readdirSync(args.in).filter((f) => EVENT_FILE_RE.test(f)).sort(cmpStr);
  if (eventFiles.length === 0) { console.error(`liquidation-census: no events files in ${args.in}`); return 1; }

  const census = new Census();
  for (const file of eventFiles) {
    await readJsonLinesGz(
      join(args.in, file),
      (json) => { const parsed = parseLiqRow(json); if (parsed) census.add(parsed); else census.addInvalid(); },
      () => census.addInvalid()
    );
  }

  const gaps: GapRow[] = [];
  let invalidGapRows = 0;
  const gapsPath = join(args.in, 'gaps.jsonl.gz');
  if (existsSync(gapsPath)) {
    await readJsonLinesGz(
      gapsPath,
      (json) => { const parsed = parseGapRow(json); if (parsed) gaps.push(parsed); else invalidGapRows++; },
      () => { invalidGapRows++; }
    );
  }

  const report = census.finish(gaps, eventFiles, invalidGapRows);
  mkdirSync(dirname(args.out), { recursive: true });
  const tmpPath = `${args.out}.${process.pid}.tmp`;
  try {
    writeFileSync(tmpPath, `${JSON.stringify(report, null, 2)}\n`, 'utf8');
    renameSync(tmpPath, args.out);
  } catch (error) {
    if (existsSync(tmpPath)) { try { unlinkSync(tmpPath); } catch { /* Ignore cleanup failure. */ } }
    throw error;
  }

  console.error(`liquidation-census: ${report.input.rows} rows, ${eventFiles.length} files, report at ${args.out}`);
  return 0;
}

if (require.main === module) {
  main().then((code) => { process.exitCode = code; }).catch((error) => { console.error(error); process.exitCode = 1; });
}
