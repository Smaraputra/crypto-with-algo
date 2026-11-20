import { fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import { dropOpenBars } from '@/lib/candle-ingestion';
import type { OHLCV } from '@/types/market';
import { computeStopUnit, type StopUnit } from './stop-unit';

/** 1,000 true ranges need 1,001 closed bars, and the venue's answer may end with the forming bar. */
export const STOP_UNIT_FETCH_LIMIT = 1002;

export interface StopUnitDeps {
  /** Perpetual klines, oldest first, the forming bar last when present. */
  fetchOhlcv: (symbol: string, interval: string, limit: number) => Promise<OHLCV[]>;
  sleep: (ms: number) => Promise<void>;
}

export const defaultStopUnitDeps: StopUnitDeps = {
  fetchOhlcv: (symbol, interval, limit) => fetchPerpKlinesOhlcv(symbol, interval, limit),
  sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
};

/** What the stop units of one bar rested on: the unit by coin, null for a coin without one, and why. */
export interface StopUnitsResult {
  units: Map<string, StopUnit | null>;
  /** Coins without a unit and the reason, for the audit trail. */
  missing: Array<{ symbol: string; reason: 'fetch_error' | 'rate_limited' | 'no_unit'; detail: string }>;
}

/**
 * The protective stop distance of every coin for the bar that opened at barT: one kline request per
 * coin, one coin after the other, paced. Only closed bars count (a bar is closed once its end is at or
 * before now). A coin whose request fails gets no unit. A rate limit or ban answer (HTTP 429 or 418)
 * ends the requests of the pass: asking again is how a limit becomes a ban, and the server shares its
 * address with the production jobs.
 */
export async function perpStopUnits(
  args: { symbols: readonly string[]; barT: number; now: number; interval: string; paceMs?: number },
  deps: StopUnitDeps = defaultStopUnitDeps
): Promise<StopUnitsResult> {
  const units = new Map<string, StopUnit | null>();
  const missing: StopUnitsResult['missing'] = [];
  let limited: string | null = null;

  for (let i = 0; i < args.symbols.length; i++) {
    const symbol = args.symbols[i];
    if (limited !== null) {
      units.set(symbol, null);
      missing.push({ symbol, reason: 'rate_limited', detail: limited });
      continue;
    }
    if (i > 0 && args.paceMs !== undefined && args.paceMs > 0) {
      await deps.sleep(args.paceMs);
    }
    try {
      const raw = await deps.fetchOhlcv(symbol, args.interval, STOP_UNIT_FETCH_LIMIT);
      const unit = computeStopUnit(dropOpenBars(raw, args.interval, args.now), args.barT);
      units.set(symbol, unit);
      if (unit === null) {
        missing.push({ symbol, reason: 'no_unit', detail: `no stop unit for the bar at ${args.barT}` });
      }
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      units.set(symbol, null);
      if (/HTTP (418|429)\b/.test(detail)) {
        limited = detail;
        missing.push({ symbol, reason: 'rate_limited', detail });
      } else {
        missing.push({ symbol, reason: 'fetch_error', detail });
      }
    }
  }
  return { units, missing };
}
