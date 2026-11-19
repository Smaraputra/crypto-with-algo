// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { PRICE4_CATEGORIES, PRICE4_WEIGHTS } from '@/lib/trader/reading-kinds';
import {
  buildPrice4ReasonLines,
  buildPrice4Reasons,
  PRICE4_CATEGORY_LABELS,
  PRICE4_REASON_FALLBACK,
  PRICE4_WEIGHT_LABELS,
} from './reasons-price4';

const components = [
  { category: 'trend', score: -57.1, weight: 0.27 },
  { category: 'momentum', score: -41.3, weight: 0.18 },
  { category: 'volume', score: 12.5, weight: 0.09 },
  { category: 'volatility', score: -20, weight: 0.09 },
  { category: 'futures', score: 35, weight: 0.18 },
  { category: 'sentiment', score: 60, weight: 0.09 },
  { category: 'htf', score: -60, weight: 0.1 },
];
const reason = 'v8 price composite on perp 4h bars -37.34 below its 180-day 10th percentile -30.10';

describe('reasons-price4', () => {
  it('1. the lines of a full row: the engine reason, then trend, momentum, volume and volatility with their scores and weights, and nothing about futures, sentiment or the higher timeframe', () => {
    const lines = buildPrice4ReasonLines({ engineReason: reason, components });
    expect(lines).toEqual([
      reason,
      'Trend -57.1 (weight 3/7)',
      'Momentum -41.3 (weight 2/7)',
      'Volume +12.5 (weight 1/7)',
      'Volatility -20.0 (weight 1/7)',
    ]);
  });

  it('2. the weight labels are the fixed weights of the composite: each fraction equals PRICE4_WEIGHTS of its category, and the labels cover exactly PRICE4_CATEGORIES', () => {
    for (const category of PRICE4_CATEGORIES) {
      const parts = PRICE4_WEIGHT_LABELS[category].split('/');
      const fraction = Number(parts[0]) / Number(parts[1]);
      expect(fraction).toBe(PRICE4_WEIGHTS[category]);
    }
    expect(Object.keys(PRICE4_WEIGHT_LABELS)).toEqual([...PRICE4_CATEGORIES]);
    expect(Object.keys(PRICE4_CATEGORY_LABELS)).toEqual([...PRICE4_CATEGORIES]);
  });

  it('3. signs: a positive score carries a plus, a negative one a minus, and a score that rounds to 0.0 carries no sign', () => {
    const testCases = [
      { score: 44, expected: 'Trend +44.0 (weight 3/7)' },
      { score: -0.04, expected: 'Trend 0.0 (weight 3/7)' },
      { score: 0.04, expected: 'Trend 0.0 (weight 3/7)' },
      { score: 0, expected: 'Trend 0.0 (weight 3/7)' },
      { score: -57.149, expected: 'Trend -57.1 (weight 3/7)' },
    ];

    for (const tc of testCases) {
      const rows = [
        { category: 'trend', score: tc.score },
        { category: 'momentum', score: 10 },
        { category: 'volume', score: 10 },
        { category: 'volatility', score: 10 },
      ];
      const lines = buildPrice4ReasonLines({ engineReason: reason, components: rows });
      expect(lines[1]).toBe(tc.expected);
    }
  });

  it('4. a category that is missing, appears twice, or is not a finite number reads "not in the score row", and the others are printed', () => {
    const withoutVolume = components.filter((c) => c.category !== 'volume');
    const linesWithoutVolume = buildPrice4ReasonLines({ engineReason: reason, components: withoutVolume });
    expect(linesWithoutVolume).toEqual([
      reason,
      'Trend -57.1 (weight 3/7)',
      'Momentum -41.3 (weight 2/7)',
      'Volume: not in the score row',
      'Volatility -20.0 (weight 1/7)',
    ]);

    const withTwoTrends = [{ category: 'trend', score: 10 }, ...components];
    const linesTwoTrends = buildPrice4ReasonLines({ engineReason: reason, components: withTwoTrends });
    expect(linesTwoTrends[1]).toBe('Trend: not in the score row');

    const withNanMomentum = components.map((c) =>
      c.category === 'momentum' ? { ...c, score: Number.NaN } : c
    );
    const linesNanMomentum = buildPrice4ReasonLines({ engineReason: reason, components: withNanMomentum });
    expect(linesNanMomentum[2]).toBe('Momentum: not in the score row');
  });

  it('5. line 1 is the fallback when the engine reason is null, empty or white space', () => {
    for (const engineReason of [null, '', '   ']) {
      const lines = buildPrice4ReasonLines({ engineReason, components });
      expect(lines).toEqual([
        PRICE4_REASON_FALLBACK,
        'Trend -57.1 (weight 3/7)',
        'Momentum -41.3 (weight 2/7)',
        'Volume +12.5 (weight 1/7)',
        'Volatility -20.0 (weight 1/7)',
      ]);
    }
  });

  it('6. components null: the score row was not found', () => {
    const lines = buildPrice4ReasonLines({ engineReason: reason, components: null });
    expect(lines).toEqual([reason, "The engine's score row was not found"]);
  });

  it('7. maxLines: 0 and -1 give no line, 1 gives line 1, 3 gives line 1 with trend and momentum, 9 gives the five lines', () => {
    expect(buildPrice4ReasonLines({ engineReason: reason, components, maxLines: 0 })).toEqual([]);
    expect(buildPrice4ReasonLines({ engineReason: reason, components, maxLines: -1 })).toEqual([]);
    expect(buildPrice4ReasonLines({ engineReason: reason, components, maxLines: 1 })).toEqual([reason]);
    expect(buildPrice4ReasonLines({ engineReason: reason, components, maxLines: 3 })).toEqual([
      reason,
      'Trend -57.1 (weight 3/7)',
      'Momentum -41.3 (weight 2/7)',
    ]);
    expect(buildPrice4ReasonLines({ engineReason: reason, components, maxLines: 9 })).toEqual([
      reason,
      'Trend -57.1 (weight 3/7)',
      'Momentum -41.3 (weight 2/7)',
      'Volume +12.5 (weight 1/7)',
      'Volatility -20.0 (weight 1/7)',
    ]);
  });

  it('8. buildPrice4Reasons returns the lines of the stored row with source categories, parityOk null and dScore null, whatever the side, the bar and the clock', async () => {
    const expectedLines = [
      reason,
      'Trend -57.1 (weight 3/7)',
      'Momentum -41.3 (weight 2/7)',
      'Volume +12.5 (weight 1/7)',
      'Volatility -20.0 (weight 1/7)',
    ];

    const resLong = await buildPrice4Reasons({
      symbol: 'BTCUSDT',
      side: 'long',
      signalBarT: 1_700_000_000,
      now: 1_700_014_400,
      engineReason: reason,
      stored: { score: 12, components },
    });
    expect(resLong).toEqual({
      lines: expectedLines,
      source: 'categories',
      parityOk: null,
      dScore: null,
    });

    const resShort = await buildPrice4Reasons({
      symbol: 'ETHUSDT',
      side: 'short',
      signalBarT: 1_800_000_000,
      now: 1_800_020_000,
      engineReason: reason,
      stored: { score: 12, components },
    });
    expect(resShort).toEqual({
      lines: expectedLines,
      source: 'categories',
      parityOk: null,
      dScore: null,
    });
  });

  it('9. buildPrice4Reasons without a stored row says the row was not found, and with components that are not an array prints four not-in-the-row lines', async () => {
    const resNoRow = await buildPrice4Reasons({
      symbol: 'BTCUSDT',
      side: 'long',
      signalBarT: 1_700_000_000,
      now: 1_700_014_400,
      engineReason: reason,
      stored: null,
    });
    expect(resNoRow.lines).toEqual([reason, "The engine's score row was not found"]);

    const resNotArray = await buildPrice4Reasons({
      symbol: 'BTCUSDT',
      side: 'long',
      signalBarT: 1_700_000_000,
      now: 1_700_014_400,
      engineReason: reason,
      stored: { score: 1, components: 'x' as never },
    });
    expect(resNotArray.lines).toEqual([
      reason,
      'Trend: not in the score row',
      'Momentum: not in the score row',
      'Volume: not in the score row',
      'Volatility: not in the score row',
    ]);
  });

  it('10. buildPrice4Reasons never throws: called with undefined, null, a number and an object whose stored getter throws, it resolves with source categories and at least one line', async () => {
    const resUndefined = await buildPrice4Reasons(undefined as never);
    expect(resUndefined).toEqual({
      lines: [PRICE4_REASON_FALLBACK],
      source: 'categories',
      parityOk: null,
      dScore: null,
    });

    const resNull = await buildPrice4Reasons(null as never);
    expect(resNull).toEqual({
      lines: [PRICE4_REASON_FALLBACK],
      source: 'categories',
      parityOk: null,
      dScore: null,
    });

    const resNumber = await buildPrice4Reasons(5 as never);
    expect(resNumber).toEqual({
      lines: [PRICE4_REASON_FALLBACK],
      source: 'categories',
      parityOk: null,
      dScore: null,
    });

    const resThrow = await buildPrice4Reasons({
      engineReason: reason,
      get stored() {
        throw new Error('x');
      },
    } as never);
    expect(resThrow).toEqual({
      lines: [reason],
      source: 'categories',
      parityOk: null,
      dScore: null,
    });
  });

  it('11. the inputs are not changed: the components array and its entries are deep-equal to a copy afterwards', async () => {
    const copy = JSON.parse(JSON.stringify(components));
    buildPrice4ReasonLines({ engineReason: reason, components });
    await buildPrice4Reasons({
      symbol: 'BTCUSDT',
      side: 'long',
      signalBarT: 1_700_000_000,
      now: 1_700_014_400,
      engineReason: reason,
      stored: { score: 12, components },
    });
    expect(components).toEqual(copy);
  });
});
