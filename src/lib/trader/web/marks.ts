import { fetchPremiumIndex } from '@/lib/binance-futures';
import { cachedFetch } from '@/lib/redis';

/** The perp MARK price of each coin (futures: unrealised P&L is marked, not priced at the last trade). Null on any failure. */
export async function getMarks(symbols: readonly string[]): Promise<Record<string, number | null>> {
  const unique = [...new Set(symbols)];
  const entries = await Promise.all(
    unique.map(async (symbol) => {
      try {
        const index = await cachedFetch(`trader:web:mark:${symbol}`, () => fetchPremiumIndex(symbol), 10);
        const mark = Number(index.markPrice);
        return [symbol, Number.isFinite(mark) && mark > 0 ? mark : null] as const;
      } catch {
        return [symbol, null] as const;
      }
    })
  );
  return Object.fromEntries(entries);
}
