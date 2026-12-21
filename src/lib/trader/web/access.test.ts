import { describe, expect, it } from 'vitest';
import { PAIR_MIN_N } from '@/lib/trader/pairs';
import { closedPairsOf, makeAccess } from './views';

describe('makeAccess: the owner counts 100 closed pairs within ONE engine version', () => {
  it('1. a static twin row of the judged version unlocks at 100 closed pairs, not at 99', () => {
    expect(makeAccess({ t80: PAIR_MIN_N - 1 }, 7, 7).rowAccess('t80', 7)).toBe('entry-only');
    expect(makeAccess({ t80: PAIR_MIN_N }, 7, 7).rowAccess('t80', 7)).toBe('full');
  });

  it('2. a row of another version stays entry-only whatever the judged version counts (fail closed)', () => {
    const access = makeAccess({ t80: 500 }, 7, 7);
    expect(access.rowAccess('t80', 6)).toBe('entry-only');
    expect(access.rowAccess('t80', 3)).toBe('entry-only');
  });

  it('3. an explicit version is judged on its own count: version 6 with 120 pairs opens version 6 rows only', () => {
    const v6 = makeAccess({ t80: 120 }, 6, 6);
    expect(v6.rowAccess('t80', 6)).toBe('full');
    expect(v6.rowAccess('t80', 7)).toBe('entry-only');
    expect(v6.bookAccess('t80')).toBe('full');
  });

  it('4. under "all" a static twin summary is entry-only even when the current version passed 100 pairs', () => {
    const all = makeAccess({ t80: 500 }, 7, 'all');
    expect(all.bookAccess('t80')).toBe('entry-only');
    expect(all.rowAccess('t80', 7)).toBe('full');
    expect(all.rowAccess('t80', 6)).toBe('entry-only');
  });

  it('5. p1a never unlocks, and the full books are full in every version and selection', () => {
    const access = makeAccess({ t80: 1000, pc90: 1000, mt90: 1000, stf: 1000 }, 7, 'all');
    expect(access.rowAccess('p1a', 7)).toBe('entry-only');
    expect(access.bookAccess('p1a')).toBe('entry-only');
    for (const book of ['control', 'manual', 't80d', 'pc90d', 'mt90d', 'stfd', 't80t', 't80e', 't80x', 'pc90p', 't80ep'] as const) {
      expect(access.rowAccess(book, 3)).toBe('full');
      expect(access.bookAccess(book)).toBe('full');
    }
    // Below 100 pairs only the static twins stay entry-only; the take-profit books are full at any count.
    const below = makeAccess({ t80: PAIR_MIN_N - 1, pc90: PAIR_MIN_N - 1, mt90: PAIR_MIN_N - 1, stf: PAIR_MIN_N - 1 }, 7, 7);
    for (const book of ['t80', 'pc90', 'mt90', 'stf'] as const) {
      expect(below.bookAccess(book)).toBe('entry-only');
    }
    expect(below.bookAccess('pc90p')).toBe('full');
    expect(below.bookAccess('t80ep')).toBe('full');
  });
});

describe('closedPairsOf', () => {
  it('6. reads CLOSED pairs from each report, never the entered pairs, and skips a missing report', () => {
    const reports = {
      t80: { closedPairs: 3, pairs: 150 },
      pc90: { closedPairs: 0, pairs: 120 },
      mt90: null,
      stf: { closedPairs: 1, pairs: 2 },
      t80t: null,
      t80e: { closedPairs: 4, pairs: 9 },
      t80x: null,
      pc90p: null,
      t80ep: null,
    };
    expect(closedPairsOf(reports)).toEqual({ t80: 3, pc90: 0, stf: 1, t80e: 4 });
  });
});
