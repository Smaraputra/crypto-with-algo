import { describe, it, expect } from 'vitest';
import {
  v9Direction,
  V9_FAMILY_WEIGHTS,
  type V9Reading,
  type V9Component,
} from './direction';
import { DEFAULT_TEMPLATE_WEIGHTS } from '@/lib/models/signal-template';

describe('v9Direction', () => {
  const row = (m: V9Reading[], v: V9Reading[]): V9Component[] => [
    { category: 'momentum', signals: m },
    { category: 'volatility', signals: v },
  ];
  const r = (
    name: string,
    direction: V9Reading['direction'],
    strength: number
  ): V9Reading => ({ name, direction, strength });

  it('spec example: all-neutral band family keeps its weight', () => {
    expect(
      v9Direction(
        row(
          [
            r('RSI', 'bullish', 60),
            r('StochRSI', 'neutral', 20),
            r('Williams %R', 'neutral', 20),
          ],
          [r('Bollinger', 'neutral', 10)]
        ),
        'day_trading',
        '1h'
      )
    ).toBeCloseTo(45, 10);
  });

  it('ignores MACD and ATR', () => {
    expect(
      v9Direction(
        row(
          [r('RSI', 'bullish', 60), r('MACD', 'bearish', 80)],
          [r('Bollinger', 'bullish', 20), r('ATR', 'neutral', 90)]
        ),
        'day_trading',
        '1h'
      )
    ).toBeCloseTo((0.255 * 60 + 0.085 * 20) / 0.34, 10); // 50
  });

  it('every reading neutral gives 0, not null', () => {
    expect(
      v9Direction(
        row([r('RSI', 'neutral', 1)], [r('Bollinger', 'neutral', 1)]),
        'day_trading',
        '15m'
      )
    ).toBe(0);
  });

  it('an absent family hands its weight to the other', () => {
    expect(
      v9Direction(
        [{ category: 'momentum', signals: [r('Williams %R', 'bearish', 40)] }],
        'swing_trading',
        '4h'
      )
    ).toBe(-40);
    expect(
      v9Direction(
        row([r('MACD', 'bullish', 80)], [r('Bollinger', 'bullish', 30)]),
        'scalping',
        '5m'
      )
    ).toBe(30);
  });

  it('returns null with no counted reading or a wrong style and interval pair', () => {
    expect(
      v9Direction(
        row([r('MACD', 'bullish', 80)], [r('ATR', 'neutral', 5)]),
        'day_trading',
        '1h'
      )
    ).toBeNull();
    expect(
      v9Direction(row([r('RSI', 'bullish', 60)], []), 'position_trading', '1d')
    ).toBeNull();
    expect(
      v9Direction(row([r('RSI', 'bullish', 60)], []), 'swing_trading', '1d')
    ).toBeNull();
    expect(
      v9Direction(row([r('RSI', 'bullish', 60)], []), 'scalping', '1h')
    ).toBeNull();
  });

  it('treats a non-finite or out-of-range strength as absent', () => {
    expect(
      v9Direction(
        row(
          [r('RSI', 'bullish', NaN), r('StochRSI', 'bearish', 50)],
          [r('Bollinger', 'bullish', 150)]
        ),
        'day_trading',
        '1h'
      )
    ).toBe(-50);
  });

  it('mean over directional readings, neutral abstains', () => {
    expect(
      v9Direction(
        row(
          [
            r('RSI', 'bullish', 60),
            r('StochRSI', 'bearish', 20),
            r('Williams %R', 'neutral', 99),
          ],
          []
        ),
        'scalping',
        '5m'
      )
    ).toBe(20);
  });

  it('weights equal the v8 template weights', () => {
    // import DEFAULT_TEMPLATE_WEIGHTS from '@/lib/models/signal-template' in the test only
    for (const s of ['scalping', 'day_trading', 'swing_trading'] as const) {
      expect(V9_FAMILY_WEIGHTS[s]).toEqual({
        oscillators: DEFAULT_TEMPLATE_WEIGHTS[s].momentum,
        bands: DEFAULT_TEMPLATE_WEIGHTS[s].volatility,
      });
    }
  });
});
