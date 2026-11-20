// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  BAR_MS,
  DAY_MS,
  type CoinSeries,
  type DailyRow,
  type PolicyParams,
  dailyStats,
  quantileType7,
  signalAt,
  simulate,
  trailingCutoffs,
} from './call-sim';

/** Mulberry32 seeded pseudo-random number generator returning [0, 1). */
function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return function next(): number {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const basePolicy: PolicyParams = {
  mode: 'tail',
  threshold: 0,
  lookbackBars: 1080,
  minBars: 540,
  upperQ: 0.9,
  lowerQ: 0.1,
  holdBars: 4,
  sizeFraction: 0.1,
  feeRate: 0.0005,
  slippageBps: 2,
  sides: 'both',
  hedgeSymbol: null,
};

describe('quantileType7', () => {
  it('quantileType7([1,2,3,4,5], 0.9) is 4.6, q 0.1 is 1.4, a single value returns it', () => {
    const arr = [1, 2, 3, 4, 5];
    expect(quantileType7(arr, 0.9)).toBeCloseTo(4.6, 10);
    expect(quantileType7(arr, 0.1)).toBeCloseTo(1.4, 10);
    expect(quantileType7([42], 0.5)).toBe(42);
    expect(quantileType7([42], 0.9)).toBe(42);
  });
});

describe('trailingCutoffs causality and null boundaries', () => {
  it('causality: trailingCutoffs is unchanged when future is replaced, and changes when past is replaced', () => {
    const rng = mulberry32(12345);
    const score: number[] = [];
    for (let j = 0; j < 2000; j++) {
      score.push(rng() * 2 - 1);
    }
    const i = 1200;
    const c1 = trailingCutoffs(score, i, basePolicy);
    expect(c1).not.toBeNull();

    // Replace score[i], score[i + 1] and every later value
    const scoreFutureReplaced = [...score];
    for (let j = i; j < 2000; j++) {
      scoreFutureReplaced[j] = 99999;
    }
    const c2 = trailingCutoffs(scoreFutureReplaced, i, basePolicy);
    expect(c2).toEqual(c1);

    // Replace score[i - 1] by a huge value
    const scorePastReplaced = [...score];
    scorePastReplaced[i - 1] = 1e9;
    const c3 = trailingCutoffs(scorePastReplaced, i, basePolicy);
    expect(c3).not.toBeNull();
    expect(c3?.upper).not.toEqual(c1?.upper);
  });

  it('trailingCutoffs is null at i = 0 and with 539 finite values, and not null with 540', () => {
    const arr540 = new Array(540).fill(1.0);
    // at i = 0: null
    expect(trailingCutoffs(arr540, 0, basePolicy)).toBeNull();

    // with 539 finite values at i = 539: null (minBars = 540)
    expect(trailingCutoffs(arr540, 539, basePolicy)).toBeNull();

    // with 540 finite values at i = 540: not null
    const c = trailingCutoffs(arr540, 540, basePolicy);
    expect(c).not.toBeNull();
    expect(c?.upper).toBe(1.0);
    expect(c?.lower).toBe(1.0);
  });
});

describe('signalAt', () => {
  it('tail signal needs the sign: a score above the upper cutoff but below 0 gives 0', () => {
    // Scores in lookback are all negative [-10, -2]
    const lookback = 600;
    const score: number[] = [];
    for (let j = 0; j < lookback; j++) {
      score.push(-10 + (j / lookback) * 8); // [-10, -2]
    }
    const i = lookback;
    // score[i] = -1 is above cutoffs.upper (~ -2.8), but it is below 0
    score.push(-1);
    const cutoffs = trailingCutoffs(score, i, basePolicy);
    expect(cutoffs).not.toBeNull();
    expect(cutoffs!.upper).toBeLessThan(0);
    expect(score[i]).toBeGreaterThan(cutoffs!.upper);
    expect(score[i]).toBeLessThan(0);

    const sig = signalAt(score, i, basePolicy);
    expect(sig).toBe(0);
  });
});

describe('simulate trade execution, costs, and funding', () => {
  it('one coin, one signal, flat prices at 100: pnl equals minus fees minus slippage cost within 1e-7', () => {
    const bars = 10;
    const t = Array.from({ length: bars }, (_, idx) => idx * BAR_MS);
    const score = new Array(bars).fill(0);
    score[0] = 10; // signal at bar 0

    const perpOpen = new Map<number, number>();
    for (let idx = 0; idx < bars; idx++) {
      perpOpen.set(t[idx], 100);
    }

    const coin: CoinSeries = {
      symbol: 'COIN',
      t,
      score,
      perpOpen,
      funding: [],
    };

    const policy: PolicyParams = {
      ...basePolicy,
      mode: 'threshold',
      threshold: 5,
    };

    const span = { startMs: 0, endMs: bars * BAR_MS };
    const res = simulate([coin], policy, span);

    expect(res.trades).toHaveLength(1);
    const tr = res.trades[0];
    expect(tr.symbol).toBe('COIN');
    expect(tr.side).toBe(1);
    expect(tr.funding).toBe(0);

    const expectedCost = -(2 * 0.0005 * 0.1) - (2 * 0.0002 * 0.1);
    expect(Math.abs(tr.pnl - expectedCost)).toBeLessThan(1e-7);
  });

  it('one long, price up 1% between entry open and exit open, zero costs: pnl is 0.1 x 0.01', () => {
    const bars = 10;
    const t = Array.from({ length: bars }, (_, idx) => idx * BAR_MS);
    const score = new Array(bars).fill(0);
    score[1] = 10; // signal at bar 1 (open time t[1])

    const perpOpen = new Map<number, number>();
    for (let idx = 0; idx < bars; idx++) perpOpen.set(t[idx], 100);
    // entry at t[1] + BAR_MS = t[2]. Exit at t[2] + 4 * BAR_MS = t[6].
    perpOpen.set(t[2], 100);
    perpOpen.set(t[6], 101); // up 1%

    const coin: CoinSeries = {
      symbol: 'COIN',
      t,
      score,
      perpOpen,
      funding: [],
    };

    const policy: PolicyParams = {
      ...basePolicy,
      mode: 'threshold',
      threshold: 5,
      feeRate: 0,
      slippageBps: 0,
    };

    const span = { startMs: 0, endMs: bars * BAR_MS };
    const res = simulate([coin], policy, span);

    expect(res.trades).toHaveLength(1);
    const tr = res.trades[0];
    expect(tr.entryT).toBe(t[1] + BAR_MS);
    expect(tr.exitT).toBe(tr.entryT + 4 * BAR_MS);
    expect(tr.pnl).toBeCloseTo(0.1 * 0.01, 10);
  });

  it('a second signal while position is open opens nothing, signal before exit re-enters at exit', () => {
    const bars = 15;
    const t = Array.from({ length: bars }, (_, idx) => idx * BAR_MS);
    const score = new Array(bars).fill(0);
    // Signal at bar 0 -> enters at bar 1, exits at bar 5 (1 + 4)
    score[0] = 10;
    // Signals while open: bars 1, 2, 3
    score[1] = 10;
    score[2] = 10;
    score[3] = 10;
    // Signal at bar 4 (the bar before exit bar 5) -> should re-enter at bar 5
    score[4] = 10;

    const perpOpen = new Map<number, number>();
    for (let idx = 0; idx < bars; idx++) perpOpen.set(t[idx], 100);

    const coin: CoinSeries = {
      symbol: 'COIN',
      t,
      score,
      perpOpen,
      funding: [],
    };

    const policy: PolicyParams = {
      ...basePolicy,
      mode: 'threshold',
      threshold: 5,
    };

    const span = { startMs: 0, endMs: bars * BAR_MS };
    const res = simulate([coin], policy, span);

    expect(res.trades).toHaveLength(2);
    expect(res.trades[0].entryT).toBe(t[1]);
    expect(res.trades[0].exitT).toBe(t[5]);
    expect(res.trades[1].entryT).toBe(t[5]);
    expect(res.trades[1].exitT).toBe(t[9]);
  });

  it('funding: settlement of 0.001 inside hold makes long pay 0.001 x notional and short receive it', () => {
    const bars = 10;
    const t = Array.from({ length: bars }, (_, idx) => idx * BAR_MS);
    const perpOpen = new Map<number, number>();
    for (let idx = 0; idx < bars; idx++) perpOpen.set(t[idx], 100);

    const entryT = t[1];
    const exitT = t[5];
    const insideT = t[3];

    // Long test
    const longScore = new Array(bars).fill(0);
    longScore[0] = 10; // signal at 0 -> enters at t[1], exits at t[5]
    const longCoin: CoinSeries = {
      symbol: 'LONG',
      t,
      score: longScore,
      perpOpen,
      funding: [{ t: insideT, rate: 0.001 }],
    };

    const policy: PolicyParams = {
      ...basePolicy,
      mode: 'threshold',
      threshold: 5,
      feeRate: 0,
      slippageBps: 0,
    };

    const span = { startMs: 0, endMs: bars * BAR_MS };
    const longRes = simulate([longCoin], policy, span);
    expect(longRes.trades).toHaveLength(1);
    expect(longRes.trades[0].funding).toBeCloseTo(0.001 * 0.1, 10);
    expect(longRes.trades[0].pnl).toBeCloseTo(-0.001 * 0.1, 10);

    // Short test
    const shortScore = new Array(bars).fill(0);
    shortScore[0] = -10; // signal -1
    const shortCoin: CoinSeries = {
      symbol: 'SHORT',
      t,
      score: shortScore,
      perpOpen,
      funding: [{ t: insideT, rate: 0.001 }],
    };
    const shortRes = simulate([shortCoin], policy, span);
    expect(shortRes.trades).toHaveLength(1);
    expect(shortRes.trades[0].funding).toBeCloseTo(-0.001 * 0.1, 10);
    expect(shortRes.trades[0].pnl).toBeCloseTo(0.001 * 0.1, 10);

    // Settlement exactly at entryT is not charged
    const atEntryCoin: CoinSeries = {
      symbol: 'AT_ENTRY',
      t,
      score: longScore,
      perpOpen,
      funding: [{ t: entryT, rate: 0.001 }],
    };
    const atEntryRes = simulate([atEntryCoin], policy, span);
    expect(atEntryRes.trades[0].funding).toBe(0);

    // Settlement exactly at exitT is charged
    const atExitCoin: CoinSeries = {
      symbol: 'AT_EXIT',
      t,
      score: longScore,
      perpOpen,
      funding: [{ t: exitT, rate: 0.001 }],
    };
    const atExitRes = simulate([atExitCoin], policy, span);
    expect(atExitRes.trades[0].funding).toBeCloseTo(0.001 * 0.1, 10);
  });

  it('missing entry open gives no trade; missing exit open exits at next existing open', () => {
    const bars = 10;
    const t = Array.from({ length: bars }, (_, idx) => idx * BAR_MS);
    const score = new Array(bars).fill(0);
    score[0] = 10; // signal at bar 0 -> entry at t[1]

    // Missing entry open
    const perpOpenNoEntry = new Map<number, number>();
    for (let idx = 0; idx < bars; idx++) {
      if (idx !== 1) perpOpenNoEntry.set(t[idx], 100);
    }
    const coinNoEntry: CoinSeries = {
      symbol: 'NO_ENTRY',
      t,
      score,
      perpOpen: perpOpenNoEntry,
      funding: [],
    };
    const policy: PolicyParams = { ...basePolicy, mode: 'threshold', threshold: 5 };
    const span = { startMs: 0, endMs: bars * BAR_MS };
    const resNoEntry = simulate([coinNoEntry], policy, span);
    expect(resNoEntry.trades).toHaveLength(0);

    // Missing exit open at t[5], next existing open at t[6]
    const perpOpenMissingExit = new Map<number, number>();
    for (let idx = 0; idx < bars; idx++) {
      if (idx !== 5) perpOpenMissingExit.set(t[idx], 100);
    }
    const coinMissingExit: CoinSeries = {
      symbol: 'MISSING_EXIT',
      t,
      score,
      perpOpen: perpOpenMissingExit,
      funding: [],
    };
    const resMissingExit = simulate([coinMissingExit], policy, span);
    expect(resMissingExit.trades).toHaveLength(1);
    expect(resMissingExit.trades[0].exitT).toBe(t[6]);
  });

  it('hedge: with BTC as hedge and both rising 1%, alt long plus BTC hedge nets pnl 0; BTC own signal opens nothing', () => {
    const bars = 10;
    const t = Array.from({ length: bars }, (_, idx) => idx * BAR_MS);

    const altScore = new Array(bars).fill(0);
    altScore[0] = 10; // signal at 0 -> entry at t[1]

    const btcScore = new Array(bars).fill(0);
    btcScore[2] = 10; // BTC's own signal -> must open nothing

    const altPerpOpen = new Map<number, number>();
    const btcPerpOpen = new Map<number, number>();
    for (let idx = 0; idx < bars; idx++) {
      altPerpOpen.set(t[idx], 100);
      btcPerpOpen.set(t[idx], 50000);
    }
    // Hold is t[1] to t[5]. Both rise 1% at exit bar t[5].
    altPerpOpen.set(t[5], 101);
    btcPerpOpen.set(t[5], 50500);

    const altCoin: CoinSeries = {
      symbol: 'ALT',
      t,
      score: altScore,
      perpOpen: altPerpOpen,
      funding: [],
    };
    const btcCoin: CoinSeries = {
      symbol: 'BTC',
      t,
      score: btcScore,
      perpOpen: btcPerpOpen,
      funding: [],
    };

    const policy: PolicyParams = {
      ...basePolicy,
      mode: 'threshold',
      threshold: 5,
      hedgeSymbol: 'BTC',
      feeRate: 0,
      slippageBps: 0,
    };

    const span = { startMs: 0, endMs: bars * BAR_MS };
    const res = simulate([altCoin, btcCoin], policy, span);

    // Should have exactly 2 trades: 1 ALT trade and 1 paired BTC hedge trade.
    // BTC's own signal at bar 2 opened nothing.
    expect(res.trades).toHaveLength(2);

    const altTrade = res.trades.find((tr) => tr.symbol === 'ALT')!;
    const btcTrade = res.trades.find((tr) => tr.symbol === 'BTC')!;
    expect(altTrade).toBeDefined();
    expect(btcTrade).toBeDefined();
    expect(altTrade.side).toBe(1);
    expect(altTrade.hedge).toBe(false);
    expect(btcTrade.side).toBe(-1);
    expect(btcTrade.hedge).toBe(true);
    expect(altTrade.entryT).toBe(t[1]);
    expect(btcTrade.entryT).toBe(t[1]);
    expect(altTrade.exitT).toBe(t[5]);
    expect(btcTrade.exitT).toBe(t[5]);

    expect(altTrade.pnl).toBeCloseTo(0.1 * 0.01, 10);
    expect(btcTrade.pnl).toBeCloseTo(-0.1 * 0.01, 10);
    expect(altTrade.pnl + btcTrade.pnl).toBeCloseTo(0, 10);
  });

  it('daily rows: span of 10 days with one 16-hour trade has 10 rows, 0 on empty days, product equals finalEquity', () => {
    // 10 days = 60 bars (6 bars a day)
    const totalBars = 60;
    const t = Array.from({ length: totalBars }, (_, idx) => idx * BAR_MS);
    const perpOpen = new Map<number, number>();
    for (let idx = 0; idx < totalBars; idx++) perpOpen.set(t[idx], 100);

    // Trade on day 1 (starts at t[7] = 28h, exits at t[11] = 44h -> 16 hours hold)
    const score = new Array(totalBars).fill(0);
    score[6] = 10; // signal at bar 6 (24h) -> entry at bar 7 (28h)
    // exit at bar 11 (44h). Day 1 ends at bar 12 (48h).
    // Price moves up 2% at exit
    perpOpen.set(t[11], 102);

    const coin: CoinSeries = {
      symbol: 'COIN',
      t,
      score,
      perpOpen,
      funding: [],
    };

    const policy: PolicyParams = {
      ...basePolicy,
      mode: 'threshold',
      threshold: 5,
      feeRate: 0,
      slippageBps: 0,
    };

    const span = { startMs: 0, endMs: 10 * DAY_MS };
    const res = simulate([coin], policy, span);

    expect(res.daily).toHaveLength(10);
    // Day 0 (bars 0..5): no trade
    expect(res.daily[0].ret).toBe(0);
    expect(res.daily[0].grossExposure).toBe(0);

    // Day 2..9: no trade
    for (let d = 2; d < 10; d++) {
      expect(res.daily[d].ret).toBe(0);
      expect(res.daily[d].grossExposure).toBe(0);
    }

    // Compounded return across all 10 days equals finalEquity
    const compounded = res.daily.reduce((acc, r) => acc * (1 + r.ret), 1);
    expect(compounded).toBeCloseTo(res.finalEquity, 10);
    expect(res.finalEquity).toBeCloseTo(1 + 0.1 * 0.02, 10);
  });

  it("sides: 'long' produces no short trade", () => {
    const bars = 20;
    const t = Array.from({ length: bars }, (_, idx) => idx * BAR_MS);
    const score = new Array(bars).fill(0);
    score[0] = -10; // short signal
    score[5] = 10;  // long signal
    score[12] = -10; // short signal

    const perpOpen = new Map<number, number>();
    for (let idx = 0; idx < bars; idx++) perpOpen.set(t[idx], 100);

    const coin: CoinSeries = {
      symbol: 'COIN',
      t,
      score,
      perpOpen,
      funding: [],
    };

    const policy: PolicyParams = {
      ...basePolicy,
      mode: 'threshold',
      threshold: 5,
      sides: 'long',
    };

    const span = { startMs: 0, endMs: bars * BAR_MS };
    const res = simulate([coin], policy, span);

    expect(res.trades.length).toBeGreaterThan(0);
    for (const tr of res.trades) {
      expect(tr.side).toBe(1);
    }
  });
});

describe('dailyStats', () => {
  it('on a constant series of 0.001 the mean, lower95 and lower9975 are all 0.001 and sd is 0; deterministic', () => {
    const daily: DailyRow[] = Array.from({ length: 30 }, (_, idx) => ({
      day: idx * DAY_MS,
      ret: 0.001,
      grossExposure: 0.1,
    }));

    const stats1 = dailyStats(daily, { meanBlockDays: 5, resamples: 200, seed: 42 });
    expect(stats1.days).toBe(30);
    expect(stats1.mean).toBeCloseTo(0.001, 10);
    expect(stats1.sd).toBeCloseTo(0, 10);
    expect(stats1.lower95).toBeCloseTo(0.001, 10);
    expect(stats1.lower9975).toBeCloseTo(0.001, 10);

    const stats2 = dailyStats(daily, { meanBlockDays: 5, resamples: 200, seed: 42 });
    expect(stats2).toEqual(stats1);
  });
});

describe('planted edge and shuffled control', () => {
  it('planted edge: 3 coins, 3000 bars gives daily mean > 0 and hacT > 3; shuffled control gives |hacT| < 3', () => {
    const numCoins = 3;
    const numBars = 3000;
    const rng = mulberry32(99999);

    // Generate score series for 3 coins
    const scores: number[][] = [];
    for (let c = 0; c < numCoins; c++) {
      const s: number[] = [];
      for (let b = 0; b < numBars; b++) {
        // Uniform in [-1, 1]
        s.push(rng() * 2 - 1);
      }
      scores.push(s);
    }

    // Build prices with planted edge:
    // When score[b] is in top decile (> 0.8), return of the 4 bars after (b+1 to b+5) is +0.5% higher.
    // When score[b] is in bottom decile (< -0.8), return is 0.5% lower.
    const priceOpens: Map<number, number>[] = [];
    for (let c = 0; c < numCoins; c++) {
      const barReturns = new Array(numBars).fill(0);
      for (let b = 0; b < numBars - 5; b++) {
        const sc = scores[c][b];
        if (sc > 0.8) {
          // Plant +0.5% over the 4 bars
          const drift = 0.005 / 4;
          for (let step = 1; step <= 4; step++) {
            barReturns[b + step] += drift;
          }
        } else if (sc < -0.8) {
          // Plant -0.5% over the 4 bars
          const drift = -0.005 / 4;
          for (let step = 1; step <= 4; step++) {
            barReturns[b + step] += drift;
          }
        }
      }

      // Add small zero-mean random noise to each bar
      for (let b = 0; b < numBars; b++) {
        barReturns[b] += (rng() - 0.5) * 0.0005;
      }

      // Construct open prices starting at 100
      const pMap = new Map<number, number>();
      let curP = 100;
      pMap.set(0, curP);
      for (let b = 0; b < numBars - 1; b++) {
        curP = curP * (1 + barReturns[b]);
        pMap.set((b + 1) * BAR_MS, curP);
      }
      priceOpens.push(pMap);
    }

    const t = Array.from({ length: numBars }, (_, idx) => idx * BAR_MS);
    const coinsPlanted: CoinSeries[] = scores.map((sc, c) => ({
      symbol: `COIN_${c}`,
      t,
      score: sc,
      perpOpen: priceOpens[c],
      funding: [],
    }));

    const policy: PolicyParams = {
      ...basePolicy,
      mode: 'threshold',
      threshold: 0.8,
      feeRate: 0,
      slippageBps: 0,
    };

    const span = { startMs: 0, endMs: numBars * BAR_MS };
    const simPlanted = simulate(coinsPlanted, policy, span);
    const statsPlanted = dailyStats(simPlanted.daily, {
      meanBlockDays: 10,
      resamples: 200,
      seed: 42,
    });

    expect(statsPlanted.mean).toBeGreaterThan(0);
    expect(statsPlanted.hacT).toBeGreaterThan(3);

    // The registered policy uses trailing per-coin cutoffs ('tail' mode). It must find the same edge
    // with cutoffs that only read earlier bars.
    const tailPolicy: PolicyParams = { ...policy, mode: 'tail', lookbackBars: 1080, minBars: 540, upperQ: 0.9, lowerQ: 0.1 };
    const simTail = simulate(coinsPlanted, tailPolicy, span);
    const statsTail = dailyStats(simTail.daily, { meanBlockDays: 10, resamples: 200, seed: 42 });
    expect(simTail.trades.length).toBeGreaterThan(100);
    expect(statsTail.mean).toBeGreaterThan(0);
    expect(statsTail.hacT).toBeGreaterThan(3);
    // No trade can come from a bar before the cutoffs exist.
    expect(Math.min(...simTail.trades.map((tr) => tr.signalBarT))).toBeGreaterThanOrEqual(540 * BAR_MS);

    // Shuffled control: exact same prices, but shuffle each score series
    const coinsShuffled: CoinSeries[] = scores.map((sc, c) => {
      const shuffled = [...sc];
      const shuffleRng = mulberry32(1000 + c);
      for (let i = shuffled.length - 1; i > 0; i--) {
        const j = Math.floor(shuffleRng() * (i + 1));
        const temp = shuffled[i];
        shuffled[i] = shuffled[j];
        shuffled[j] = temp;
      }
      return {
        symbol: `COIN_${c}`,
        t,
        score: shuffled,
        perpOpen: priceOpens[c],
        funding: [],
      };
    });

    const simShuffled = simulate(coinsShuffled, policy, span);
    const statsShuffled = dailyStats(simShuffled.daily, {
      meanBlockDays: 10,
      resamples: 200,
      seed: 42,
    });

    expect(Math.abs(statsShuffled.hacT)).toBeLessThan(3);
  });
});
