import { fetchPerpKlinesOhlcv } from '@/lib/binance-futures';
import { cachedFetch } from '@/lib/redis';

const H = 3_600_000;

export interface MarketContext {
  /** BTCUSDT perp change over the last 24 closed 1h bars, in percent. */
  btc24hPct: number;
  /** BTCUSDT perp change over the last 168 closed 1h bars, in percent. */
  btc7dPct: number;
  /** Close time of the newest closed bar used. */
  asOfMs: number;
}

/** The market move the trader's results must be read against. Null when it cannot be measured (never a zero). */
export async function getMarketContext(nowMs: number = Date.now()): Promise<MarketContext | null> {
  try {
    // 168 closed bars back from the newest closed bar, plus that bar and the forming one.
    const bars = await cachedFetch('trader:web:btcctx', () => fetchPerpKlinesOhlcv('BTCUSDT', '1h', 170), 60);
    const closed = bars.filter((b) => b.timestamp + H <= nowMs);
    if (closed.length === 0) return null;
    const newest = closed[closed.length - 1];
    const byTime = new Map(closed.map((b) => [b.timestamp, b.close]));
    const d1 = byTime.get(newest.timestamp - 24 * H);
    const d7 = byTime.get(newest.timestamp - 168 * H);
    if (!(d1 && d1 > 0 && d7 && d7 > 0 && newest.close > 0)) return null;
    return {
      btc24hPct: (newest.close / d1 - 1) * 100,
      btc7dPct: (newest.close / d7 - 1) * 100,
      asOfMs: newest.timestamp + H,
    };
  } catch {
    return null;
  }
}
