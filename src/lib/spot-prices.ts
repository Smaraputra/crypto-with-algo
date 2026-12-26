import { fetchAllTickerPrices } from './binance';
import { sharedCachedFetch } from './shared-fetch';

/**
 * Spot prices for symbols that users entered. A coin Binance does not know is
 * left out of the result.
 *
 * It reads every price and picks from them, because Binance refuses a whole
 * list with HTTP 400 when one symbol in it is unknown: asking for the list let
 * one user's typo stop a job for everybody. Both calls cost the same weight.
 */
export async function getSpotPrices(symbols: string[]): Promise<Record<string, number>> {
  const prices: Record<string, number> = Object.create(null);
  if (symbols.length === 0) return prices;

  const all = new Map(
    await sharedCachedFetch(
      'cron:spot-prices',
      async () => Object.entries(await fetchAllTickerPrices()),
      30
    )
  );
  for (const symbol of symbols) {
    const price = all.get(symbol);
    if (price !== undefined) prices[symbol] = price;
  }
  return prices;
}
