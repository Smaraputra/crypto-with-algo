import { describe, it, expect } from 'vitest';
import { SIGNAL_CONFIG_DEFAULTS } from './types';
import {
  classifyLateness,
  signalSide,
  pairLabel,
  grossMovePct,
  fillGapBps,
} from './plan';

describe('plan', () => {
  it('16. classifyLateness at 0, 300_000, 300_001, 3_600_000, 3_600_001, -1 and NaN with the defaults: normal, normal, late, late, skipped_old, skipped_old, skipped_old.', () => {
    const config = {
      lateAfterMs: SIGNAL_CONFIG_DEFAULTS.lateAfterMs, // 300_000
      skipAfterMs: SIGNAL_CONFIG_DEFAULTS.skipAfterMs, // 3_600_000
    };

    expect(classifyLateness(0, config)).toBe('normal');
    expect(classifyLateness(300_000, config)).toBe('normal');
    expect(classifyLateness(300_001, config)).toBe('late');
    expect(classifyLateness(3_600_000, config)).toBe('late');
    expect(classifyLateness(3_600_001, config)).toBe('skipped_old');
    expect(classifyLateness(-1, config)).toBe('skipped_old');
    expect(classifyLateness(Number.NaN, config)).toBe('skipped_old');
  });

  it('17. signalSide, pairLabel (BTCUSDT, 1000PEPEUSDT, BTCUSD).', () => {
    expect(signalSide('long')).toBe('long');
    expect(signalSide('short')).toBe('short');
    expect(signalSide('other')).toBeNull();

    expect(pairLabel('BTCUSDT')).toBe('BTC/USDT');
    expect(pairLabel('1000PEPEUSDT')).toBe('1000PEPE/USDT');
    expect(pairLabel('BTCUSD')).toBe('BTCUSD');
  });

  it('18. grossMovePct: long 100 to 103 is 0.03, short 100 to 103 is -0.03, null for an entry of 0. fillGapBps: a buy filled higher on the demo venue is positive, a sell filled higher is negative, null for a price of 0.', () => {
    expect(grossMovePct('long', 100, 103)).toBeCloseTo(0.03, 8);
    expect(grossMovePct('short', 100, 103)).toBeCloseTo(-0.03, 8);
    expect(grossMovePct('long', 0, 103)).toBeNull();
    expect(grossMovePct('long', 100, Number.NaN)).toBeNull();

    // fillGapBps: positive number is a worse fill (buy higher, sell lower)
    // Buy: paper 100, demo 101 -> worse fill -> positive ((101 - 100) / 100 * 10000 = 100 bps)
    expect(fillGapBps('buy', 100, 101)).toBeCloseTo(100, 4);
    // Sell: paper 100, demo 101 -> better fill -> negative ((100 - 101) / 100 * 10000 = -100 bps)
    expect(fillGapBps('sell', 100, 101)).toBeCloseTo(-100, 4);

    expect(fillGapBps('buy', 0, 101)).toBeNull();
    expect(fillGapBps('buy', 100, 0)).toBeNull();
    expect(fillGapBps('sell', 0, 101)).toBeNull();
    expect(fillGapBps('sell', 100, 0)).toBeNull();
    expect(fillGapBps('buy', 100, Number.NaN)).toBeNull();
    expect(fillGapBps('sell', 100, Number.POSITIVE_INFINITY)).toBeNull();
    expect(fillGapBps('buy', Number.NaN, 100)).toBeNull();
    expect(classifyLateness(Number.POSITIVE_INFINITY, { lateAfterMs: 300_000, skipAfterMs: 3_600_000 })).toBe(
      'skipped_old'
    );
  });
});
