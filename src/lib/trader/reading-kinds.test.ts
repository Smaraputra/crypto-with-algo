// @vitest-environment node

import { describe, expect, it } from 'vitest';
import { DEFAULT_TEMPLATE_WEIGHTS } from '@/lib/models/signal-template';
import { trendOfComponents } from './trend-readings';
import { READING_KINDS } from './types';
import {
  PRICE4_CATEGORIES,
  PRICE4_WEIGHTS,
  type ReadingRow,
  categoryOfComponents,
  price4OfComponents,
  readingOf,
  readingsOfRow,
  supertrendDirOf,
} from './reading-kinds';

const components = [
  { category: 'trend', score: -57.1, weight: 0.27 },
  { category: 'momentum', score: -41.3, weight: 0.18 },
  { category: 'volume', score: 12.5, weight: 0.09 },
  { category: 'volatility', score: -20, weight: 0.09 },
  { category: 'futures', score: 35, weight: 0.18 },
  { category: 'sentiment', score: 60, weight: 0.09 },
  { category: 'htf', score: -60, weight: 0.1 },
];

describe('reading-kinds', () => {
  it('1. PRICE4_WEIGHTS is pinned to the template: with w = DEFAULT_TEMPLATE_WEIGHTS.swing_trading and sum = w.trend + w.momentum + w.volume + w.volatility, each of the four weights is within 1e-12 of w[category] / sum, the four weights sum to 1 within 1e-12, PRICE4_WEIGHTS.trend is exactly 3 / 7, and the object is frozen (Object.isFrozen)', () => {
    const w = DEFAULT_TEMPLATE_WEIGHTS.swing_trading;
    const sum = w.trend + w.momentum + w.volume + w.volatility;
    for (const cat of PRICE4_CATEGORIES) {
      expect(Math.abs(PRICE4_WEIGHTS[cat] - w[cat] / sum)).toBeLessThan(1e-12);
    }
    const totalWeight =
      PRICE4_WEIGHTS.trend +
      PRICE4_WEIGHTS.momentum +
      PRICE4_WEIGHTS.volume +
      PRICE4_WEIGHTS.volatility;
    expect(Math.abs(totalWeight - 1)).toBeLessThan(1e-12);
    expect(PRICE4_WEIGHTS.trend).toBe(3 / 7);
    expect(Object.isFrozen(PRICE4_WEIGHTS)).toBe(true);
  });

  it("2. PRICE4_CATEGORIES is exactly ['trend', 'momentum', 'volume', 'volatility']", () => {
    expect(PRICE4_CATEGORIES).toEqual(['trend', 'momentum', 'volume', 'volatility']);
  });

  it('3. categoryOfComponents returns the score of each of the seven categories of the row (-57.1, -41.3, 12.5, -20, 35, 60, -60)', () => {
    expect(categoryOfComponents(components, 'trend')).toBe(-57.1);
    expect(categoryOfComponents(components, 'momentum')).toBe(-41.3);
    expect(categoryOfComponents(components, 'volume')).toBe(12.5);
    expect(categoryOfComponents(components, 'volatility')).toBe(-20);
    expect(categoryOfComponents(components, 'futures')).toBe(35);
    expect(categoryOfComponents(components, 'sentiment')).toBe(60);
    expect(categoryOfComponents(components, 'htf')).toBe(-60);
  });

  it("4. categoryOfComponents is null for: a category that is not in the row, a row with two 'trend' entries, a score of NaN, Infinity, -Infinity, a score that is the string '5' (cast with as never), and components of null, undefined and an object (cast with as never)", () => {
    expect(categoryOfComponents(components, 'missing_cat')).toBeNull();
    const twoTrends = [...components, { category: 'trend', score: 10, weight: 0.1 }];
    expect(categoryOfComponents(twoTrends, 'trend')).toBeNull();
    expect(categoryOfComponents([{ category: 'trend', score: NaN }], 'trend')).toBeNull();
    expect(categoryOfComponents([{ category: 'trend', score: Infinity }], 'trend')).toBeNull();
    expect(categoryOfComponents([{ category: 'trend', score: -Infinity }], 'trend')).toBeNull();
    expect(categoryOfComponents([{ category: 'trend', score: '5' as never }], 'trend')).toBeNull();
    expect(categoryOfComponents(null as never, 'trend')).toBeNull();
    expect(categoryOfComponents(undefined as never, 'trend')).toBeNull();
    expect(categoryOfComponents({} as never, 'trend')).toBeNull();
  });

  it("5. categoryOfComponents(c, 'trend') equals trendOfComponents(c) for each of these inputs: the row, an empty array, two trend entries, a NaN trend score", () => {
    const inputs: Array<ReadonlyArray<{ category: string; score: number }>> = [
      components,
      [],
      [...components, { category: 'trend', score: 10, weight: 0.1 }],
      [{ category: 'trend', score: NaN }],
    ];
    for (const input of inputs) {
      expect(categoryOfComponents(input, 'trend')).toBe(trendOfComponents(input));
    }
  });

  it('6. price4OfComponents of the row is within 1e-9 of -37.342857142857142 (write the arithmetic in a comment: (3 * -57.1 + 2 * -41.3 + 12.5 - 20) / 7 = -261.4 / 7), and equals exactly (3 / 7) * -57.1 + (2 / 7) * -41.3 + (1 / 7) * 12.5 + (1 / 7) * -20', () => {
    // Arithmetic: (3 * -57.1 + 2 * -41.3 + 12.5 - 20) / 7 = (-171.3 - 82.6 + 12.5 - 20) / 7 = -261.4 / 7 = -37.342857142857142
    const val = price4OfComponents(components);
    expect(val).not.toBeNull();
    expect(Math.abs(val! - -37.342857142857142)).toBeLessThan(1e-9);
    expect(val).toBe((3 / 7) * -57.1 + (2 / 7) * -41.3 + (1 / 7) * 12.5 + (1 / 7) * -20);
  });

  it('7. price4OfComponents never reads the stored weight: the row with every weight set to 0, and the row with every weight set to 99, give exactly the same value as the row', () => {
    const base = price4OfComponents(components);
    const rowWeight0 = components.map((c) => ({ ...c, weight: 0 }));
    const rowWeight99 = components.map((c) => ({ ...c, weight: 99 }));
    expect(price4OfComponents(rowWeight0)).toBe(base);
    expect(price4OfComponents(rowWeight99)).toBe(base);
  });

  it('8. price4OfComponents does not depend on the futures, sentiment and htf entries: the row without those three entries, and the row with their scores changed to 1000, give exactly the same value as the row', () => {
    const base = price4OfComponents(components);
    const rowWithoutThree = components.filter(
      (c) => c.category !== 'futures' && c.category !== 'sentiment' && c.category !== 'htf'
    );
    const rowScore1000 = components.map((c) =>
      c.category === 'futures' || c.category === 'sentiment' || c.category === 'htf'
        ? { ...c, score: 1000 }
        : c
    );
    expect(price4OfComponents(rowWithoutThree)).toBe(base);
    expect(price4OfComponents(rowScore1000)).toBe(base);
  });

  it('9. price4OfComponents is null when any one of the four price categories is missing (four cases, one per category), when one of them is NaN, when one of them appears twice, and for components of null (cast with as never)', () => {
    for (const cat of ['trend', 'momentum', 'volume', 'volatility']) {
      const missing = components.filter((c) => c.category !== cat);
      expect(price4OfComponents(missing)).toBeNull();
    }
    const withNan = components.map((c) => (c.category === 'trend' ? { ...c, score: NaN } : c));
    expect(price4OfComponents(withNan)).toBeNull();
    const duplicate = [...components, { category: 'trend', score: 10, weight: 0.1 }];
    expect(price4OfComponents(duplicate)).toBeNull();
    expect(price4OfComponents(null as never)).toBeNull();
  });

  it("10. supertrendDirOf: 'up' is 1, 'down' is -1, and 'UP', '', 1, -1, null and undefined are null", () => {
    expect(supertrendDirOf('up')).toBe(1);
    expect(supertrendDirOf('down')).toBe(-1);
    expect(supertrendDirOf('UP')).toBeNull();
    expect(supertrendDirOf('')).toBeNull();
    expect(supertrendDirOf(1)).toBeNull();
    expect(supertrendDirOf(-1)).toBeNull();
    expect(supertrendDirOf(null)).toBeNull();
    expect(supertrendDirOf(undefined)).toBeNull();
  });

  it("11. readingOf per kind on { components, supertrendDir: -1 }: 'trend' is -57.1, 'momentum' is -41.3, 'price4' equals price4OfComponents(components), 'supertrend' is -1. With supertrendDir: 1 'supertrend' is 1", () => {
    const rowDown: ReadingRow = { components, supertrendDir: -1 };
    expect(readingOf('trend', rowDown)).toBe(-57.1);
    expect(readingOf('momentum', rowDown)).toBe(-41.3);
    expect(readingOf('price4', rowDown)).toBe(price4OfComponents(components));
    expect(readingOf('supertrend', rowDown)).toBe(-1);

    const rowUp: ReadingRow = { components, supertrendDir: 1 };
    expect(readingOf('supertrend', rowUp)).toBe(1);
  });

  it("12. readingOf('supertrend', row) is null when supertrendDir is absent, null, 0, 2, -2, 0.5, NaN and the string '1' (cast with as never), while 'trend' of the same rows is still -57.1", () => {
    const testCases: Array<{ name: string; row: ReadingRow }> = [
      { name: 'absent', row: { components } },
      { name: 'null', row: { components, supertrendDir: null } },
      { name: '0', row: { components, supertrendDir: 0 } },
      { name: '2', row: { components, supertrendDir: 2 } },
      { name: '-2', row: { components, supertrendDir: -2 } },
      { name: '0.5', row: { components, supertrendDir: 0.5 } },
      { name: 'NaN', row: { components, supertrendDir: NaN } },
      { name: 'string 1', row: { components, supertrendDir: '1' as never } },
    ];
    for (const tc of testCases) {
      expect(readingOf('supertrend', tc.row)).toBeNull();
      expect(readingOf('trend', tc.row)).toBe(-57.1);
    }
  });

  it("13. readingOf throws a RangeError for the kind 'volume' (cast with as never), and returns null for every kind of READING_KINDS when the row is null or undefined (cast with as never)", () => {
    expect(() => readingOf('volume' as never, { components })).toThrow(RangeError);
    expect(() => readingOf('volume' as never, null as never)).toThrow(RangeError);
    expect(() => readingOf('volume' as never, undefined as never)).toThrow(RangeError);
    for (const kind of READING_KINDS) {
      expect(readingOf(kind, null as never)).toBeNull();
      expect(readingOf(kind, undefined as never)).toBeNull();
    }
  });

  it('14. readingsOfRow({ components, supertrendDir: 1 }) has exactly the keys of READING_KINDS (compare Object.keys(result).sort() with [...READING_KINDS].sort()), each value equal to readingOf(kind, row). For a row with empty components and no supertrendDir every value is null', () => {
    const row: ReadingRow = { components, supertrendDir: 1 };
    const result = readingsOfRow(row);
    expect(Object.keys(result).sort()).toEqual([...READING_KINDS].sort());
    for (const kind of READING_KINDS) {
      expect(result[kind]).toBe(readingOf(kind, row));
    }

    const emptyRow: ReadingRow = { components: [] };
    const emptyResult = readingsOfRow(emptyRow);
    expect(Object.keys(emptyResult).sort()).toEqual([...READING_KINDS].sort());
    for (const kind of READING_KINDS) {
      expect(emptyResult[kind]).toBeNull();
    }
  });
});
