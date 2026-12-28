import { z } from 'zod';

/**
 * A spot symbol as a user may send it, for example BTCUSDT. Letters without
 * case are allowed because Binance lists such coins. It checks the form only:
 * readers must treat a coin without a price as missing.
 */
export const spotSymbolSchema = z
  .string()
  .regex(/^[\p{Lu}\p{Lo}\p{N}]{2,30}$/u, 'Invalid symbol');

/** A futures symbol: like a spot one, or a dated contract such as BTCUSDT_270326. */
export const FUTURES_SYMBOL = /^[\p{Lu}\p{Lo}\p{N}_]{2,30}$/u;
export const futuresSymbolSchema = z.string().regex(FUTURES_SYMBOL, 'Invalid symbol');
