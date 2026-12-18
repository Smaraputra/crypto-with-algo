/**
 * Port of the VPS report `.superpowers/sdd/pilot-p1/btc-adjusted/zz-btc-adjusted.ts` for the web pages.
 * For every CLOSED paper position (every book except p1a and manual), the trade's own return beside BTC
 * perp's return over the same hold. Descriptive only: it validates nothing and is not the return of a rule.
 * Same method as the original: BTC is priced at the OPEN of the 1-minute perp bar that contains the time,
 * beta is fixed at 1, the trade's return is before costs, trades on BTC itself are listed and never counted,
 * and means appear only from BTC_MIN_N counted trades of a book.
 */
import { BinanceHttpError, fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import { redis } from '@/lib/redis';
import type { TraderBook, TraderPositionRecord } from '@/lib/trader/types';

export const BTC_MIN_N = 100;
/** New BTC minutes fetched per read at most; the rest are found on later reads (a first read stays fast). */
export const MAX_BTC_FETCH_PER_READ = 40;
const FETCH_GAP_MS = 120;
const PAUSE_MS = 60_000;
const MINUTE = 60_000;
const OPEN_TTL_S = 30 * 24 * 3600;
const EXCLUDED: ReadonlySet<string> = new Set(['p1a', 'manual']);

export interface BtcMinuteCache {
  getOpen(minute: number): Promise<number | null>;
  setOpen(minute: number, open: number): Promise<void>;
  isPaused(): Promise<boolean>;
  pause(): Promise<void>;
}

export interface BtcAdjustedRow {
  positionId: string;
  entryT: number | null;
  exitT: number | null;
  holdH: number | null;
  engineVersion: number;
  coin: string;
  side: string;
  tradePct: number | null;
  coinPct: number | null;
  btcPct: number | null;
  adjustedPct: number | null;
  isBtc: boolean;
  exitReason: string | null;
}

export interface BookBtcAdjusted {
  book: TraderBook;
  closed: number;
  onBtcItself: number;
  withoutBtcPrice: number;
  counted: number;
  long: number;
  short: number;
  /** Counted trades whose adjusted return is above 0. */
  above: number;
  meanTradePct: number | null;
  meanAdjustedPct: number | null;
  meanWithheld: string | null;
  rows: BtcAdjustedRow[];
}

export interface BtcAdjustedResult {
  books: BookBtcAdjusted[];
  minutesAsked: number;
  minutesFound: number;
}

export interface BtcAdjustedOptions {
  cache?: BtcMinuteCache;
  fetchOpen?: (minute: number) => Promise<number | null>;
  sleep?: (ms: number) => Promise<void>;
}

const round3 = (x: number) => +x.toFixed(3);
const pct = (x: number) => round3(x * 100);
const minuteOf = (t: number) => Math.floor(t / MINUTE) * MINUTE;

async function fetchBtcOpen(minute: number): Promise<number | null> {
  const bars = await fetchPerpKlinesOhlcv('BTCUSDT', '1m', 1, minute, minute + MINUTE - 1);
  const bar = bars.find((b) => b.timestamp === minute);
  return bar && Number.isFinite(bar.open) && bar.open > 0 ? bar.open : null;
}

/** Without Redis the cache lives in this process (lost on restart, never wrong: past minutes do not change). */
const memoryOpens = new Map<number, number>();
let memoryPausedUntil = 0;

export const redisMinuteCache: BtcMinuteCache = {
  async getOpen(minute) {
    if (!redis) return memoryOpens.get(minute) ?? null;
    try {
      const raw = await redis.get(`trader:web:btc1m:${minute}`);
      const n = raw === null ? NaN : Number(raw);
      return Number.isFinite(n) && n > 0 ? n : null;
    } catch {
      return null;
    }
  },
  async setOpen(minute, open) {
    if (!redis) {
      memoryOpens.set(minute, open);
      return;
    }
    try {
      await redis.set(`trader:web:btc1m:${minute}`, open, { ex: OPEN_TTL_S });
    } catch {
      // A failed write costs one more fetch later, nothing else.
    }
  },
  async isPaused() {
    if (!redis) return Date.now() < memoryPausedUntil;
    try {
      return (await redis.get('trader:web:btcpause')) !== null;
    } catch {
      return Date.now() < memoryPausedUntil;
    }
  },
  async pause() {
    memoryPausedUntil = Date.now() + PAUSE_MS;
    if (!redis) return;
    try {
      await redis.set('trader:web:btcpause', 1, { ex: PAUSE_MS / 1000 });
    } catch {
      // The in-process pause above still holds for this process.
    }
  },
};

const defaultSleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** Cache reads issued at once; the minutes of one read can be thousands and they share one Redis connection. */
const CACHE_READ_CHUNK = 100;

async function readCached(cache: BtcMinuteCache, minutes: readonly number[]): Promise<(number | null)[]> {
  const out: (number | null)[] = [];
  for (let i = 0; i < minutes.length; i += CACHE_READ_CHUNK) {
    out.push(...(await Promise.all(minutes.slice(i, i + CACHE_READ_CHUNK).map((m) => cache.getOpen(m)))));
  }
  return out;
}

export async function btcAdjusted(
  positions: readonly TraderPositionRecord[],
  opts: BtcAdjustedOptions = {}
): Promise<BtcAdjustedResult> {
  const cache = opts.cache ?? redisMinuteCache;
  const fetchOpen = opts.fetchOpen ?? fetchBtcOpen;
  const sleep = opts.sleep ?? defaultSleep;

  const docs = positions
    .filter((p) => p.status === 'closed' && !EXCLUDED.has(p.book))
    .slice()
    .sort((a, b) => a.entryT - b.entryT);

  const minutes = new Set<number>();
  for (const d of docs) {
    if (typeof d.entryT === 'number') minutes.add(minuteOf(d.entryT));
    if (typeof d.exitT === 'number') minutes.add(minuteOf(d.exitT));
  }

  const btcOpen = new Map<number, number>();
  let fetched = 0;
  let paused = await cache.isPaused();
  const sorted = [...minutes].sort((a, b) => a - b);
  const cachedOpens = await readCached(cache, sorted);
  for (let i = 0; i < sorted.length; i++) {
    const m = sorted[i];
    const cached = cachedOpens[i];
    if (cached !== null) {
      btcOpen.set(m, cached);
      continue;
    }
    if (paused || fetched >= MAX_BTC_FETCH_PER_READ) continue;
    if (fetched > 0) {
      // Time has passed since the cache was read: another read may have stored this minute meanwhile.
      const again = await cache.getOpen(m);
      if (again !== null) {
        btcOpen.set(m, again);
        continue;
      }
      await sleep(FETCH_GAP_MS);
    }
    fetched += 1;
    try {
      const open = await fetchOpen(m);
      if (open !== null) {
        btcOpen.set(m, open);
        await cache.setOpen(m, open);
      }
    } catch (err) {
      // Asking again after a 418 or 429 is how a limit becomes a ban (engine.ts): stop for this read and the next minute.
      if (err instanceof BinanceHttpError && (err.status === 418 || err.status === 429)) {
        paused = true;
        await cache.pause();
      }
    }
  }
  if (fetched > 0) {
    const missing = sorted.filter((m) => !btcOpen.has(m));
    const late = await readCached(cache, missing);
    missing.forEach((m, i) => {
      const open = late[i];
      if (open !== null) btcOpen.set(m, open);
    });
  }

  const byBook = new Map<TraderBook, BtcAdjustedRow[]>();
  for (const d of docs) {
    const rows = byBook.get(d.book) ?? [];
    byBook.set(d.book, rows);
    const sign = d.side === 'long' ? 1 : d.side === 'short' ? -1 : NaN;
    const ok =
      Number.isFinite(sign) &&
      d.entryPrice > 0 &&
      typeof d.exitPrice === 'number' &&
      d.exitPrice > 0 &&
      typeof d.entryT === 'number' &&
      typeof d.exitT === 'number';
    const b0 = ok ? btcOpen.get(minuteOf(d.entryT)) : undefined;
    const b1 = ok ? btcOpen.get(minuteOf(d.exitT as number)) : undefined;
    const rCoin = ok ? (d.exitPrice as number) / d.entryPrice - 1 : null;
    const rBtc = b0 !== undefined && b1 !== undefined ? b1 / b0 - 1 : null;
    rows.push({
      positionId: d.positionId,
      entryT: ok ? d.entryT : null,
      exitT: ok ? (d.exitT as number) : null,
      holdH: ok ? +(((d.exitT as number) - d.entryT) / 3_600_000).toFixed(1) : null,
      engineVersion: d.engineVersion,
      coin: d.symbol.replace(/USDT$/, ''),
      side: d.side,
      tradePct: rCoin !== null ? pct(sign * rCoin) : null,
      coinPct: rCoin !== null ? pct(rCoin) : null,
      btcPct: rBtc !== null ? pct(rBtc) : null,
      adjustedPct: rCoin !== null && rBtc !== null ? pct(sign * (rCoin - rBtc)) : null,
      isBtc: d.symbol === 'BTCUSDT',
      exitReason: d.exitReason ?? null,
    });
  }

  const books: BookBtcAdjusted[] = [...byBook.entries()].map(([book, rows]) => {
    const counted = rows.filter((r) => !r.isBtc && typeof r.adjustedPct === 'number');
    const n = counted.length;
    const mean = (k: 'tradePct' | 'adjustedPct') => round3(counted.reduce((s, r) => s + (r[k] as number), 0) / n);
    const enough = n >= BTC_MIN_N;
    return {
      book,
      closed: rows.length,
      onBtcItself: rows.filter((r) => r.isBtc).length,
      withoutBtcPrice: rows.filter((r) => !r.isBtc && r.adjustedPct === null).length,
      counted: n,
      long: counted.filter((r) => r.side === 'long').length,
      short: counted.filter((r) => r.side === 'short').length,
      above: counted.filter((r) => (r.adjustedPct as number) > 0).length,
      meanTradePct: enough ? mean('tradePct') : null,
      meanAdjustedPct: enough ? mean('adjustedPct') : null,
      meanWithheld: enough ? null : `fewer than ${BTC_MIN_N} counted closed trades`,
      rows,
    };
  });

  return { books, minutesAsked: minutes.size, minutesFound: [...minutes].filter((m) => btcOpen.has(m)).length };
}
