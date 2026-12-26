// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { spotSymbolSchema } from './symbol-input';

describe('spotSymbolSchema', () => {
  it.each(['BTCUSDT', '1000SATSUSDT', '币安人生USDT', 'A2ZUSDT'])('accepts %s', (symbol) => {
    expect(spotSymbolSchema.safeParse(symbol).success).toBe(true);
  });

  it.each(['', 'B', 'btcusdt', 'constructor', '__proto__', 'BTC USDT', 'BTC/USDT', '<B>', 'A'.repeat(31)])(
    'refuses %j',
    (symbol) => {
      expect(spotSymbolSchema.safeParse(symbol).success).toBe(false);
    }
  );
});
