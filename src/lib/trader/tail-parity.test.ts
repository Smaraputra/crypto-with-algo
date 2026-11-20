import { describe, expect, it } from 'vitest';
import {
  BAR_MS,
  quantileType7 as lockQuantile,
  signalAt,
  trailingCutoffs,
  type PolicyParams,
} from '../../../scripts/research/call-sim';
import { viewParams } from '../../../scripts/research/pilot-p1';
import { quantileType7, tailCutoffs, tailSignal } from './tail';

function createRng(seed: number): () => number {
  let s = seed >>> 0;
  return function () {
    s = (s + 0x6d2b79f5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

describe('tail parity', () => {
  it("8. quantileType7 equals the lock's bit for bit (Object.is) on 200 seeded random arrays of lengths 1 to 1,200 (sorted ascending) at q 0, 0.1, 0.25, 0.5, 0.9 and 1.", () => {
    const rng = createRng(20261117);
    const qs = [0, 0.1, 0.25, 0.5, 0.9, 1];

    for (let iter = 0; iter < 200; iter++) {
      let len: number;
      if (iter === 0) {
        len = 1;
      } else if (iter === 1) {
        len = 1200;
      } else {
        len = Math.floor(rng() * 1200) + 1;
      }

      const arr = new Array<number>(len);
      for (let j = 0; j < len; j++) {
        arr[j] = rng() * 2000 - 1000;
      }
      arr.sort((a, b) => a - b);

      for (const q of qs) {
        const actual = quantileType7(arr, q);
        const expected = lockQuantile(arr, q);
        expect(Object.is(actual, expected)).toBe(true);
      }
    }
  });

  it("9. On a complete grid of 3,000 bars with seeded random readings in -100 to 100 and about 5% of them NaN, with the lock's own parameters p = viewParams('P1-A', 'base') (assert p.lookbackBars 1080, p.minBars 540, p.upperQ 0.9, p.lowerQ 0.1, p.mode 'tail'): at EVERY index i, tailCutoffs(history, { barT: t[i], barMs: BAR_MS, lookbackBars: p.lookbackBars, minReadings: p.minBars, upperQ: p.upperQ, lowerQ: p.lowerQ }) and trailingCutoffs(score, i, p) are both null, or both not null with Object.is equal upper and lower. Here history is every row { barT: t[k], value: score[k] } of the whole series (rows after i included: the function must ignore them). Assert also that both the null case and the not-null case occurred more than 100 times.", () => {
    const p = viewParams('P1-A', 'base');
    expect(p.lookbackBars).toBe(1080);
    expect(p.minBars).toBe(540);
    expect(p.upperQ).toBe(0.9);
    expect(p.lowerQ).toBe(0.1);
    expect(p.mode).toBe('tail');

    const rng = createRng(1001);
    const n = 3000;
    const t0 = 1_700_000_000_000 - (1_700_000_000_000 % BAR_MS);
    const t = new Array<number>(n);
    const score = new Array<number>(n);
    const history: Array<{ barT: number; value: number }> = [];

    for (let i = 0; i < n; i++) {
      t[i] = t0 + i * BAR_MS;
      score[i] = rng() < 0.05 ? NaN : rng() * 200 - 100;
      history.push({ barT: t[i], value: score[i] });
    }

    let nullCount = 0;
    let notNullCount = 0;

    for (let i = 0; i < n; i++) {
      const cutoffs = tailCutoffs(history, {
        barT: t[i],
        barMs: BAR_MS,
        lookbackBars: p.lookbackBars,
        minReadings: p.minBars,
        upperQ: p.upperQ,
        lowerQ: p.lowerQ,
      });
      const trailing = trailingCutoffs(score, i, p);

      if (trailing === null) {
        expect(cutoffs.upper).toBeNull();
        expect(cutoffs.lower).toBeNull();
        nullCount++;
      } else {
        expect(cutoffs.upper).not.toBeNull();
        expect(cutoffs.lower).not.toBeNull();
        expect(Object.is(cutoffs.upper, trailing.upper)).toBe(true);
        expect(Object.is(cutoffs.lower, trailing.lower)).toBe(true);
        notNullCount++;
      }
    }

    expect(nullCount).toBeGreaterThan(100);
    expect(notNullCount).toBeGreaterThan(100);
  });

  it('10. On the same series, at every index i, tailSignal(score[i], cutoffs) equals signalAt(score, i, p). Assert that 1, -1 and 0 each occurred more than 20 times.', () => {
    const p = viewParams('P1-A', 'base');
    const rng = createRng(1001);
    const n = 3000;
    const t0 = 1_700_000_000_000 - (1_700_000_000_000 % BAR_MS);
    const t = new Array<number>(n);
    const score = new Array<number>(n);
    const history: Array<{ barT: number; value: number }> = [];

    for (let i = 0; i < n; i++) {
      t[i] = t0 + i * BAR_MS;
      score[i] = rng() < 0.05 ? NaN : rng() * 200 - 100;
      history.push({ barT: t[i], value: score[i] });
    }

    let count1 = 0;
    let countMinus1 = 0;
    let count0 = 0;

    for (let i = 0; i < n; i++) {
      const cutoffs = tailCutoffs(history, {
        barT: t[i],
        barMs: BAR_MS,
        lookbackBars: p.lookbackBars,
        minReadings: p.minBars,
        upperQ: p.upperQ,
        lowerQ: p.lowerQ,
      });
      const sig = tailSignal(score[i], cutoffs);
      const expectedSig = signalAt(score, i, p);

      expect(sig).toBe(expectedSig);

      if (sig === 1) {
        count1++;
      } else if (sig === -1) {
        countMinus1++;
      } else {
        count0++;
      }
    }

    expect(count1).toBeGreaterThan(20);
    expect(countMinus1).toBeGreaterThan(20);
    expect(count0).toBeGreaterThan(20);
  });

  it('11. The same two comparisons with small parameters (lookbackBars 50, minBars 25, the rest of p unchanged) on a 600-bar series with 40% NaN, so the minimum is crossed many times in both directions, and on a 600-bar series whose readings come from the set -3, -2, -1, 0, 1, 2, 3 only, so readings sit exactly on a cutoff often. Assert that in the second series at least 20 bars have a reading Object.is equal to its upper or its lower cutoff, and that every one of them gives no signal in both implementations.', () => {
    const baseP = viewParams('P1-A', 'base');
    const smallP: PolicyParams = {
      ...baseP,
      lookbackBars: 50,
      minBars: 25,
    };

    const rng = createRng(4004);
    const n = 600;
    const t0 = 1_700_000_000_000 - (1_700_000_000_000 % BAR_MS);

    // Part A: 600 bars with 40% NaN
    const tA = new Array<number>(n);
    const scoreA = new Array<number>(n);
    const historyA: Array<{ barT: number; value: number }> = [];

    for (let i = 0; i < n; i++) {
      tA[i] = t0 + i * BAR_MS;
      scoreA[i] = rng() < 0.4 ? NaN : rng() * 200 - 100;
      historyA.push({ barT: tA[i], value: scoreA[i] });
    }

    for (let i = 0; i < n; i++) {
      const cutoffsA = tailCutoffs(historyA, {
        barT: tA[i],
        barMs: BAR_MS,
        lookbackBars: smallP.lookbackBars,
        minReadings: smallP.minBars,
        upperQ: smallP.upperQ,
        lowerQ: smallP.lowerQ,
      });
      const trailingA = trailingCutoffs(scoreA, i, smallP);

      if (trailingA === null) {
        expect(cutoffsA.upper).toBeNull();
        expect(cutoffsA.lower).toBeNull();
      } else {
        expect(cutoffsA.upper).not.toBeNull();
        expect(cutoffsA.lower).not.toBeNull();
        expect(Object.is(cutoffsA.upper, trailingA.upper)).toBe(true);
        expect(Object.is(cutoffsA.lower, trailingA.lower)).toBe(true);
      }

      const sigA = tailSignal(scoreA[i], cutoffsA);
      const expectedSigA = signalAt(scoreA, i, smallP);
      expect(sigA).toBe(expectedSigA);
    }

    // Part B: 600 bars with readings from {-3, -2, -1, 0, 1, 2, 3}
    const choices = [-3, -2, -1, 0, 1, 2, 3];
    const tB = new Array<number>(n);
    const scoreB = new Array<number>(n);
    const historyB: Array<{ barT: number; value: number }> = [];

    for (let i = 0; i < n; i++) {
      tB[i] = t0 + i * BAR_MS;
      scoreB[i] = choices[Math.floor(rng() * choices.length)];
      historyB.push({ barT: tB[i], value: scoreB[i] });
    }

    let exactCutoffCount = 0;

    for (let i = 0; i < n; i++) {
      const cutoffsB = tailCutoffs(historyB, {
        barT: tB[i],
        barMs: BAR_MS,
        lookbackBars: smallP.lookbackBars,
        minReadings: smallP.minBars,
        upperQ: smallP.upperQ,
        lowerQ: smallP.lowerQ,
      });
      const trailingB = trailingCutoffs(scoreB, i, smallP);

      if (trailingB === null) {
        expect(cutoffsB.upper).toBeNull();
        expect(cutoffsB.lower).toBeNull();
      } else {
        expect(cutoffsB.upper).not.toBeNull();
        expect(cutoffsB.lower).not.toBeNull();
        expect(Object.is(cutoffsB.upper, trailingB.upper)).toBe(true);
        expect(Object.is(cutoffsB.lower, trailingB.lower)).toBe(true);
      }

      const sigB = tailSignal(scoreB[i], cutoffsB);
      const expectedSigB = signalAt(scoreB, i, smallP);
      expect(sigB).toBe(expectedSigB);

      if (
        cutoffsB.upper !== null &&
        cutoffsB.lower !== null &&
        (Object.is(scoreB[i], cutoffsB.upper) || Object.is(scoreB[i], cutoffsB.lower))
      ) {
        exactCutoffCount++;
        expect(sigB).toBe(0);
        expect(expectedSigB).toBe(0);
      }
    }

    expect(exactCutoffCount).toBeGreaterThanOrEqual(20);
  });
});
