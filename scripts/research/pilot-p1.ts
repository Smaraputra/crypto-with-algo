/**
 * PILOT P1: one frozen test of a 4h trend rule, with the v8 composite calls as its control. Pre-registered.
 *
 * WHY: the owner's first goal is an automated futures trader (plan "Pilot track P1", approved 2026-11-15).
 * Its paper engine needs a first rule, and no rule in the program has passed (ledger 4,512). Earlier work
 * judged readings by rank correlation over all bars, which is the wrong yardstick for a system that acts
 * only on extreme readings. This lock judges ONE executable policy by what its calls earn: the daily
 * marked-to-market net return of a portfolio, flat days included.
 *
 * WHAT THIS CAN AND CANNOT SHOW: it picks the paper engine's first rule. It proves no edge. The span was
 * read before by many studies, the lead below was found on it, and a pass here is in-sample.
 *
 * STATUS: SIGNED by the owner on 2026-11-15 for the text at 93079d1b ("Sign as written"). This commit
 * records the signature and charges the ledger, and the one run follows at this commit. The runner
 * refuses to run while PILOT_P1_LOCK.signature is null.
 * After the signature nothing in this file, in call-sim.ts or in the scoring code it reads may change
 * before the run. One run. A crash before any return is printed may be fixed and rerun, and the RESULT
 * block must say so.
 * Review before the signature (Opus gate, 2026-11-15, no blocker, twelve findings, each checked by Claude
 * against the code or the data): applied, the lead's own time bounds and the stressed cost comparison,
 * the power statement at the decision's costs and at two levels, the universe written out, exact data
 * checks in the runner, and the disclosures marked "disclosed" below. Not applied: a fixture test of the
 * loader wiring (the runner's assembly and checks are tested on synthetic matrices instead).
 *
 * WHAT IS ALREADY KNOWN (disclosed):
 * - The lead: v8 TREND category at 4h, 16 hours ahead, top and bottom decile mean return over three
 *   equal parts of the whole 4h history (2018-10-30 to 2021-05-20, then to 2023-12-10, then to
 *   2026-06-30): +0.70 / +0.31, +0.20 / -0.16, +0.34 / +0.02 percent, against a drift of all bars of
 *   +0.41, +0.05, +0.02 (factor-ic reports on the VPS, 2026-11-15). Those parts are NOT this lock's
 *   thirds. The first and strongest lies wholly before this lock's span, and this lock's T1 sits inside
 *   the weakest. The deciles used whole-sample pooled cutoffs (quantileSpread in ic-stats.ts), so they
 *   were not knowable at the bar.
 * - It is market timing, not coin selection: the trend category's coin-ranking reading at 4h is +0.0034
 *   (t 1.1). It is one bet per bar across ten correlated coins.
 * - The long and short spread of 32 to 39 bps is about 16 to 19.5 bps per unit of gross exposure, against
 *   a taker round trip of 14 bps at the registered costs and 18 bps at the stressed costs the decision
 *   rule uses.
 * - The v8 composite at 4h has no such tail since 2021 (top / bottom +0.55 / +0.07, +0.06 / +0.02,
 *   -0.08 / -0.14 percent over the same three parts).
 * - 2026-07-01 onward is not unread (direction-exit.ts read v8 calls through 2026-10-09 with the lockbox
 *   open, and the live record of the last 30 days was read on 2026-11-15). This lock reads nothing from
 *   2026-07-01 onward.
 *
 * DATA (frozen datasets, read through loaders with the lockbox shut):
 * - Universe: BTCUSDT, ETHUSDT, BNBUSDT, SOLUSDT, XRPUSDT, ADAUSDT, DOGEUSDT, AVAXUSDT, DOTUSDT and
 *   LINKUSDT (the 10 signal symbols on 2026-11-15).
 * - Scores: computeFactorMatrix through loadSymbolData (factor-ic.ts) at interval 4h, style
 *   swing_trading, on the spot 4h candles, snapshots and HTF rows of dataset e84cd66dbe01. Column
 *   cat.trend for P1-A and column composite for the control. A score at index i is the reading at the
 *   close of the spot bar that opens at t[i].
 * - Prices: the open of the USDT-M perpetual 4h bars of the same dataset (loadPerp, series klines).
 * - Funding: one row per settlement from dataset 11c87b9c8a97 (loadFunding).
 * - Known defects (found by a timestamp-only check on 2026-11-15, no return was read): the perp 4h bars
 *   of SOLUSDT and XRPUSDT lack 2022-02-26 00:00 to 2022-02-28 20:00 UTC (18 bars) and 2022-04-01 00:00
 *   to 2022-04-02 20:00 UTC (12 bars). Every other coin has all 9,852 bars of the span. A signal whose
 *   entry bar is missing is dropped, a position whose exit bar is missing exits at the first later open,
 *   and its mark carries the last open forward meanwhile. In the hedged views an entry is also dropped
 *   when BTCUSDT has no open at that bar (it always has one). SOLUSDT has settlements 2 and 4 hours
 *   apart in part of the span (5,001 rows against 4,926), each charged at its own time. The spot 4h grid
 *   has holes only before 2020-02-20.
 * - The runner aborts unless both manifests verify, their hashes start with the pinned prefixes, the
 *   dataset lists every coin's snapshot and HTF files, and each coin has exactly the pinned number of
 *   perp opens in the span, a settlement at least every 8 hours across it, and a complete spot grid from
 *   1,080 bars before the span to its end.
 *
 * POLICY P1-A (executed by simulate() in call-sim.ts, mode 'tail'):
 * - Cutoffs: per coin, the type 7 quantiles 0.9 and 0.1 of that coin's own finite readings at the 1,080
 *   bars before the signal bar (array indices i - 1080 to i - 1, the signal bar excluded), at least 540
 *   finite. 1,080 bars are 180 days when no spot bar is missing.
 * - Signal: long when the reading is above the upper cutoff and above 0, short when it is below the lower
 *   cutoff and below 0.
 * - Entry: at the open of the perp bar that opens when the signal bar closes, t[i] + 4h. The simulation
 *   assumes the order fills at that open, moved 2 bps against the trade. No delay is modelled.
 * - Exit: at the open of the perp bar 4 bars after the entry bar (16 hours). One position per coin, and a
 *   signal while the coin holds a position is ignored. Exits are processed before entries, so a signal
 *   from the bar that closes at the exit moment re-enters at that same open and pays a second round trip
 *   (disclosed, it works against the rule).
 * - Size: 10% of equity per coin at entry. Costs: 5 bps fee and 2 bps slippage per side, and every
 *   funding settlement inside (entry, exit] at its realised rate. Two small approximations (disclosed):
 *   funding is charged on the entry notional, not the marked notional, and the exit fee is charged on the
 *   notional at the exit open before slippage.
 *
 * CONTROL (same execution, mode 'threshold'): long when the v8 composite is above 28, short when it is
 * below -28 (TIER_BUY_CUTOFF). The composite here is the research re-computation with the style's default
 * template weights. It stands for the calls the production chart draws, but the live scorer's stored
 * weights and inputs were not compared with it (disclosed).
 *
 * SPAN: entries from 2022-01-01 00:00 UTC up to but excluding 2026-07-01 00:00 UTC. A position still open
 * at the end closes at the last perp open the lockbox allows (2026-06-30 20:00 UTC), so entries in the
 * last 16 hours are cut short, and an entry at that last open closes at the same open and pays its costs
 * with no exposure (disclosed, at most about 0.03 bps a day on T3). Calendar thirds by day: T1 2022-01-01
 * to 2023-06-30, T2 2023-07-01 to 2024-12-31, T3 2025-01-01 to 2026-06-30. A third is a slice of the
 * daily rows of ONE full-span simulation, never a separate simulation.
 *
 * VIEWS (six simulations per policy, the same six for P1-A and for the control. They are views of one
 * policy and add no trial):
 *   base            both sides, slippage 2 bps
 *   stressed        both sides, slippage 4 bps
 *   long            long only, slippage 2 bps
 *   short           short only, slippage 2 bps
 *   hedged          both sides, slippage 2 bps, every position paired with an opposite BTCUSDT position
 *                   of equal notional (BTCUSDT's own signals open nothing)
 *   hedgedStressed  the hedged view at slippage 4 bps
 * The hedge is equal notional, not beta-neutral, so an alt's beta above 1 stays unhedged. The hedged views
 * are a 9-coin book with gross exposure up to 180% of equity and twice the costs (disclosed).
 *
 * STATISTIC: per view, over the daily rows of the full span and of each third, dailyStats() with mean
 * block 10 days, 4,000 resamples and seed 20261115: the mean, the sample SD, the HAC t (lag 5), and the
 * lower 95% and 99.75% one-sided bounds of the stationary block bootstrap. Also the trade count (hedge
 * legs apart), the mean of the daily gross exposure (read at each day's first bar), the share of the
 * summed daily return that the best 5 days carry (NaN when that sum is not above 0, and unstable when it
 * is near 0), the final equity, and per coin the trade count and the summed pnl.
 *
 * DECISION RULE (owner's choice of 2026-11-15: stressed costs for both clauses). P1-A becomes the paper
 * engine's first rule only if BOTH hold:
 *   (a) the mean daily return of P1-A's 'stressed' view is above 0 in each of T1, T2 and T3, and
 *   (b) the mean daily return of P1-A's 'hedgedStressed' view over the full span is above 0.
 * "Above 0" is the point estimate. No bound, t statistic or other view enters the rule. If either clause
 * fails, the engine starts with the control book only and no rule is called a candidate. The control runs
 * in the engine either way and is never promoted by this lock.
 *
 * POWER STATEMENT (descriptive): from the daily rows of P1-A's 'stressed' view over the full span (the
 * costs the decision rule uses) and, beside it, of its 'base' view, paths of N days are drawn by a
 * stationary block bootstrap (mean block 10 days, circular) for N in 180, 365, 730, 1,095, 1,460, 1,825,
 * 2,555 and 3,650, with 1,000 paths each. A path rejects at a level when its HAC t (lag 5) is above that
 * level's bar: 1.645 (5% one-sided) and 2.807 (0.25% one-sided, the per-slot level of the forward lab
 * lab-v2). Per view and level the statement is the smallest N whose rejecting share is at
 * least 0.8, or "not reached" when none is, or "not defined" when the measured mean is not above 0. The
 * measured mean is in-sample and comes after a selection, so every N is a lower bound.
 *
 * PREDICTION (Claude, recorded before the run): P1-A fails the decision rule with probability 0.65.
 *
 * FAILURE ACTION: none beyond the decision rule. Whatever the outcome, no claim of an edge follows, and
 * real money stays off until a rule passes a registered forward test or the owner overrides.
 *
 * TRIALS: the program ledger moves from 4,512 to 4,514 (P1-A and the control), charged in the signature
 * commit.
 *
 * RESULT, 2026-11-15. One run, no rerun, at the signature commit c6baaf3d, on the VPS from 10:10 to
 * 10:16 UTC with no network (image crypto-ops:pilot-p1-c6baaf3d), datasets e84cd66dbe01 and 11c87b9c8a97.
 * Source sha256 at the run: pilot-p1.ts e111aa952125, call-sim.ts 05aa61c10f5b. Every data check passed
 * with the pinned counts. The decision was recomputed by hand from the report and agrees.
 *
 * DECISION: P1-A FAILS both clauses and is NOT promoted. The paper engine starts with the control book
 * only, and no rule is a candidate. The recorded prediction (fails, probability 0.65) held.
 *   (a) 'stressed' view, mean daily return by third: T1 +0.17, T2 +7.25, T3 -5.35 bps. T3 is negative.
 *   (b) 'hedgedStressed' view, full span: -7.94 bps a day (HAC t -4.25).
 *
 * Mean daily return in bps of equity over 1,642 days, with (HAC t, lower 95% bound), the thirds
 * T1 / T2 / T3, the trade count (hedge legs apart) and the final equity from 1:
 *   P1-A base             +2.17 (t  0.70, -2.90)    +1.57 / +8.75 /  -3.86   5,990   1.22
 *   P1-A stressed         +0.71 (t  0.23, -4.31)    +0.17 / +7.25 /  -5.35   5,990   0.96
 *   P1-A long             +2.55 (t  1.22, -0.75)    -0.21 / +8.95 /  -1.15   2,909   1.44
 *   P1-A short            -0.38 (t -0.16, -4.02)    +1.77 / -0.20 /  -2.70   3,082   0.84
 *   P1-A hedged           -5.30 (t -2.83, -8.19)    -4.89 / -3.18 /  -7.84   5,414   0.40
 *   P1-A hedgedStressed   -7.94 (t -4.25, -10.82)   -7.42 / -5.88 / -10.53   5,414   0.26
 *   CONTROL base          -2.41 (t -1.47, -4.83)    -1.54 / -1.68 /  -4.01   2,650   0.65
 *   CONTROL stressed      -3.06 (t -1.86, -5.46)    -2.14 / -2.44 /  -4.59   2,650   0.58
 *   CONTROL long          -1.01 (t -0.98, -2.50)    -2.29 / +1.29 /  -2.06   1,108   0.84
 *   CONTROL short         -1.40 (t -1.07, -3.41)    +0.75 / -2.97 /  -1.96   1,542   0.78
 *   CONTROL hedged        -3.35 (t -3.22, -4.89)    -3.38 / -2.35 /  -4.32   2,326   0.57
 *   CONTROL hedgedStressed -4.48 (t -4.29, -6.04)   -4.48 / -3.70 /  -5.28   2,326   0.47
 *
 * READING: P1-A's positive mean at the registered costs is not distinguishable from zero (t 0.70). It
 * rests on T2 (+8.75) while T3 is negative, and it comes from the long leg, which is positive in T2 only.
 * At stressed costs the book ends below where it started. The hedged view loses 5.30 bps a day, of which
 * about 4.6 bps is the cost of the hedge legs themselves (3.3 trades a day x 10% of equity x 14 bps, an
 * estimate from the trade count), so with the market move taken out about nothing is left before those
 * costs. The control loses in every view, and in every third except its long leg in T2 and its short leg
 * in T1. Mean daily gross exposure was 24% (P1-A) and 10% (control), 44% and 18% hedged.
 *
 * POWER STATEMENT: not reached at any N up to 3,650 days, in either view, at either level. The share of
 * rejecting 3,650-day paths is 0.081 ('stressed') and 0.250 ('base') at 5%, and 0.005 and 0.032 at 0.25%.
 * Ten years of forward days would not show a mean of this size.
 *
 * Report: ~/lighter-track/horizon-e1/out/pilot-p1/pilot-p1-result.json on the VPS (the run script
 * ~/lighter-track/horizon-e1/tools/pilot-p1-run.sh refuses a second run while it exists).
 */

import { createHash } from 'crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'fs';
import { dirname, join } from 'path';
import { TIER_BUY_CUTOFF } from '@/lib/signals/calibration';
import { createSeededRandom } from '@/lib/stats/seeded-random';
import {
  BAR_MS,
  type CoinSeries,
  type DailyRow,
  type PolicyParams,
  dailyStats,
  simulate,
} from './call-sim';
import { hacTStatOfMean } from './ic-stats';
import { loadSymbolData } from './factor-ic';
import { loadFunding, loadManifest, loadPerp, verifyManifest } from './load-dataset';

export type PolicyId = 'P1-A' | 'CONTROL';
export type ViewId = 'base' | 'stressed' | 'long' | 'short' | 'hedged' | 'hedgedStressed';
export const POLICY_IDS: readonly PolicyId[] = ['P1-A', 'CONTROL'];
export const VIEW_IDS: readonly ViewId[] = ['base', 'stressed', 'long', 'short', 'hedged', 'hedgedStressed'];

export interface PilotConfig {
  id: string;
  signature: { by: 'owner'; date: string } | null;
  symbols: readonly string[];
  interval: '4h';
  datasetHashPrefix: string;
  fundingHashPrefix: string;
  span: { startMs: number; endMs: number };
  thirds: ReadonlyArray<{ id: 'T1' | 'T2' | 'T3'; startMs: number; endMs: number }>;
  policies: Record<PolicyId, { column: string; params: PolicyParams }>;
  stressedSlippageBps: number;
  hedgeSymbol: string;
  stats: { meanBlockDays: number; resamples: number; seed: number };
  power: {
    views: readonly ViewId[];
    levels: ReadonlyArray<{ alpha: number; rejectAboveT: number }>;
    gridDays: readonly number[];
    paths: number;
    meanBlockDays: number;
    hacLag: number;
    targetShare: number;
    seed: number;
  };
  checks: {
    /** Exact number of perp opens with span.startMs <= t < span.endMs, per symbol. */
    perpBarsInSpan: Record<string, number>;
    /** At least this many settlements with span.startMs <= t < span.endMs. */
    minFundingRowsInSpan: number;
    /** No two consecutive settlements in the span further apart than this, the first no later than this after span.startMs, the last no earlier than this before span.endMs. */
    maxFundingGapMs: number;
  };
  prediction: { p1aFailsDecisionRule: number };
  ledgerBefore: number;
  ledgerAfter: number;
}

const SHARED = {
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
} as const;

export const PILOT_P1_LOCK: PilotConfig = {
  id: 'pilot-p1',
  signature: { by: 'owner', date: '2026-11-15' },
  symbols: [
    'BTCUSDT',
    'ETHUSDT',
    'BNBUSDT',
    'SOLUSDT',
    'XRPUSDT',
    'ADAUSDT',
    'DOGEUSDT',
    'AVAXUSDT',
    'DOTUSDT',
    'LINKUSDT',
  ],
  interval: '4h',
  datasetHashPrefix: 'e84cd66dbe01',
  fundingHashPrefix: '11c87b9c8a97',
  span: { startMs: Date.UTC(2022, 0, 1), endMs: Date.UTC(2026, 6, 1) },
  thirds: [
    { id: 'T1', startMs: Date.UTC(2022, 0, 1), endMs: Date.UTC(2023, 6, 1) },
    { id: 'T2', startMs: Date.UTC(2023, 6, 1), endMs: Date.UTC(2025, 0, 1) },
    { id: 'T3', startMs: Date.UTC(2025, 0, 1), endMs: Date.UTC(2026, 6, 1) },
  ],
  policies: {
    'P1-A': { column: 'cat.trend', params: { mode: 'tail', threshold: 0, ...SHARED } },
    CONTROL: { column: 'composite', params: { mode: 'threshold', threshold: TIER_BUY_CUTOFF, ...SHARED } },
  },
  stressedSlippageBps: 4,
  hedgeSymbol: 'BTCUSDT',
  stats: { meanBlockDays: 10, resamples: 4000, seed: 20261115 },
  power: {
    views: ['stressed', 'base'],
    levels: [
      { alpha: 0.05, rejectAboveT: 1.645 },
      { alpha: 0.0025, rejectAboveT: 2.807 },
    ],
    gridDays: [180, 365, 730, 1095, 1460, 1825, 2555, 3650],
    paths: 1000,
    meanBlockDays: 10,
    hacLag: 5,
    targetShare: 0.8,
    seed: 20261115,
  },
  checks: {
    perpBarsInSpan: {
      BTCUSDT: 9852,
      ETHUSDT: 9852,
      BNBUSDT: 9852,
      SOLUSDT: 9822,
      XRPUSDT: 9822,
      ADAUSDT: 9852,
      DOGEUSDT: 9852,
      AVAXUSDT: 9852,
      DOTUSDT: 9852,
      LINKUSDT: 9852,
    },
    minFundingRowsInSpan: 4926,
    maxFundingGapMs: 28_800_000,
  },
  prediction: { p1aFailsDecisionRule: 0.65 },
  ledgerBefore: 4512,
  ledgerAfter: 4514,
};

/** The PolicyParams of one view of one policy. */
export function viewParams(policy: PolicyId, view: ViewId, cfg: PilotConfig = PILOT_P1_LOCK): PolicyParams {
  const base = { ...cfg.policies[policy].params };
  switch (view) {
    case 'base':
      return base;
    case 'stressed':
      return { ...base, slippageBps: cfg.stressedSlippageBps };
    case 'long':
      return { ...base, sides: 'long' };
    case 'short':
      return { ...base, sides: 'short' };
    case 'hedged':
      return { ...base, hedgeSymbol: cfg.hedgeSymbol };
    case 'hedgedStressed':
      return { ...base, hedgeSymbol: cfg.hedgeSymbol, slippageBps: cfg.stressedSlippageBps };
    default:
      return base;
  }
}

/** Builds the simulator input for one coin. */
export function buildCoinSeries(input: {
  symbol: string;
  timestamps: readonly number[];
  score: ArrayLike<number>;
  perp: ReadonlyArray<{ t: number; o: number }>;
  funding: ReadonlyArray<{ t: number; rate: number }>;
}): CoinSeries {
  if (input.timestamps.length !== input.score.length) {
    throw new Error(
      `buildCoinSeries (${input.symbol}): timestamps length (${input.timestamps.length}) !== score length (${input.score.length})`
    );
  }
  for (let i = 1; i < input.timestamps.length; i++) {
    if (input.timestamps[i] <= input.timestamps[i - 1]) {
      throw new Error(
        `buildCoinSeries (${input.symbol}): timestamps not strictly ascending at index ${i} (${input.timestamps[i - 1]} >= ${input.timestamps[i]})`
      );
    }
  }

  const t = [...input.timestamps];
  const score = Array.from(input.score);

  const perpOpen = new Map<number, number>();
  for (const row of input.perp) {
    if (Number.isFinite(row.o) && row.o > 0) {
      perpOpen.set(row.t, row.o);
    }
  }

  const funding = input.funding
    .filter((r) => Number.isFinite(r.rate))
    .map((r) => ({ t: r.t, rate: r.rate }))
    .sort((a, b) => a.t - b.t);

  return {
    symbol: input.symbol,
    t,
    score,
    perpOpen,
    funding,
  };
}

/** Rows with startMs <= day < endMs, in order. */
export function sliceDaily(daily: readonly DailyRow[], startMs: number, endMs: number): DailyRow[] {
  return daily.filter((r) => r.day >= startMs && r.day < endMs);
}

export type SpanStats = {
  days: number;
  mean: number;
  sd: number;
  hacT: number;
  lower95: number;
  lower9975: number;
  bestFiveDayShare: number;
};

export interface ViewReport {
  view: ViewId;
  params: PolicyParams;
  full: SpanStats;
  thirds: Array<{ id: 'T1' | 'T2' | 'T3' } & SpanStats>;
  trades: number;          // primary legs only
  hedgeTrades: number;     // hedge legs only
  meanGrossExposure: number;
  finalEquity: number;
  byCoin: Array<{ symbol: string; trades: number; pnl: number; hedgeTrades: number; hedgePnl: number }>;
}

/** One simulation and its statistics. Also returns the daily rows (the power statement needs them). */
export function runView(
  coins: readonly CoinSeries[],
  policy: PolicyId,
  view: ViewId,
  cfg: PilotConfig = PILOT_P1_LOCK
): { report: ViewReport; daily: DailyRow[] } {
  const params = viewParams(policy, view, cfg);
  const sim = simulate(coins, params, cfg.span);
  const daily = sim.daily;

  const full = dailyStats(daily, cfg.stats);
  const thirds = cfg.thirds.map((third) => ({
    id: third.id,
    ...dailyStats(sliceDaily(daily, third.startMs, third.endMs), cfg.stats),
  }));

  let trades = 0;
  let hedgeTrades = 0;
  for (const tr of sim.trades) {
    if (tr.hedge) {
      hedgeTrades++;
    } else {
      trades++;
    }
  }

  const meanGrossExposure =
    daily.length === 0 ? 0 : daily.reduce((sum, r) => sum + r.grossExposure, 0) / daily.length;

  const byCoin = coins.map((c) => {
    let coinTrades = 0;
    let coinPnl = 0;
    let coinHedgeTrades = 0;
    let coinHedgePnl = 0;
    for (const tr of sim.trades) {
      if (tr.symbol === c.symbol) {
        if (tr.hedge) {
          coinHedgeTrades++;
          coinHedgePnl += tr.pnl;
        } else {
          coinTrades++;
          coinPnl += tr.pnl;
        }
      }
    }
    return {
      symbol: c.symbol,
      trades: coinTrades,
      pnl: coinPnl,
      hedgeTrades: coinHedgeTrades,
      hedgePnl: coinHedgePnl,
    };
  });

  const report: ViewReport = {
    view,
    params,
    full,
    thirds,
    trades,
    hedgeTrades,
    meanGrossExposure,
    finalEquity: sim.finalEquity,
    byCoin,
  };

  return { report, daily };
}

/** The decision rule. A NaN mean fails its clause. */
export function decide(input: {
  stressedThirdMeans: readonly number[];
  hedgedStressedMean: number;
}): { clauseA: boolean; clauseB: boolean; promote: boolean } {
  const clauseA =
    input.stressedThirdMeans.length === 3 &&
    input.stressedThirdMeans.every((m) => Number.isFinite(m) && m > 0);
  const clauseB = Number.isFinite(input.hedgedStressedMean) && input.hedgedStressedMean > 0;
  return {
    clauseA,
    clauseB,
    promote: clauseA && clauseB,
  };
}

/** pathLen indices into [0, seriesLen): start uniform, then at each step restart at a uniform index with probability 1 / max(1, meanBlock), else advance by one and wrap. One rng() call for the start, then per step one call for the restart test and one more only when restarting. */
export function bootstrapPath(
  seriesLen: number,
  pathLen: number,
  meanBlock: number,
  rng: () => number
): number[] {
  if (pathLen <= 0 || seriesLen <= 0) return [];
  const restartProbability = 1 / Math.max(1, meanBlock);
  const out = new Array<number>(pathLen);
  let current = Math.floor(rng() * seriesLen);
  out[0] = current;
  for (let step = 1; step < pathLen; step++) {
    if (rng() < restartProbability) {
      current = Math.floor(rng() * seriesLen);
    } else {
      current = (current + 1) % seriesLen;
    }
    out[step] = current;
  }
  return out;
}

export interface PowerLevel {
  alpha: number;
  rejectAboveT: number;
  rows: Array<{ days: number; rejectShare: number }>;
  daysFor80: number | null;
}

export interface PowerStatement {
  defined: boolean;         // false when the mean of rets is not above 0
  measuredMean: number;
  levels: PowerLevel[];     // empty when not defined, else one per opts.levels in order
}

export function powerStatement(
  rets: readonly number[],
  opts: PilotConfig['power'] = PILOT_P1_LOCK.power
): PowerStatement {
  const n = rets.length;
  const measuredMean = n === 0 ? NaN : rets.reduce((sum, v) => sum + v, 0) / n;
  if (n === 0 || !(measuredMean > 0)) {
    return {
      defined: false,
      measuredMean: Number.isFinite(measuredMean) ? measuredMean : NaN,
      levels: [],
    };
  }

  const rng = createSeededRandom(opts.seed);
  const levelRows: Array<Array<{ days: number; rejectShare: number }>> = opts.levels.map(() => []);
  const levelDaysFor80: Array<number | null> = opts.levels.map(() => null);

  for (const days of opts.gridDays) {
    const rejectCounts = new Array<number>(opts.levels.length).fill(0);
    for (let p = 0; p < opts.paths; p++) {
      const idxs = bootstrapPath(n, days, opts.meanBlockDays, rng);
      const pathRets = idxs.map((i) => rets[i]);
      const { t } = hacTStatOfMean(pathRets, opts.hacLag);
      if (Number.isFinite(t)) {
        for (let li = 0; li < opts.levels.length; li++) {
          if (t > opts.levels[li].rejectAboveT) {
            rejectCounts[li]++;
          }
        }
      }
    }
    for (let li = 0; li < opts.levels.length; li++) {
      const rejectShare = rejectCounts[li] / opts.paths;
      levelRows[li].push({ days, rejectShare });
      if (levelDaysFor80[li] === null && rejectShare >= opts.targetShare) {
        levelDaysFor80[li] = days;
      }
    }
  }

  const levels: PowerLevel[] = opts.levels.map((lvl, li) => ({
    alpha: lvl.alpha,
    rejectAboveT: lvl.rejectAboveT,
    rows: levelRows[li],
    daysFor80: levelDaysFor80[li],
  }));

  return {
    defined: true,
    measuredMean,
    levels,
  };
}

export interface PilotReport {
  lockId: string;
  policies: Record<PolicyId, { column: string; views: ViewReport[] }>; // views in VIEW_IDS order
  decision: {
    clauseA: boolean;
    clauseB: boolean;
    promote: boolean;
    stressedThirdMeans: number[];
    hedgedStressedMean: number;
  };
  power: Array<{ view: ViewId } & PowerStatement>;
}

/** Runs the six views of both policies, the decision rule and the power statement. */
export function runPilot(
  series: Record<PolicyId, readonly CoinSeries[]>,
  cfg: PilotConfig = PILOT_P1_LOCK
): PilotReport {
  const policiesResult: Partial<Record<PolicyId, { column: string; views: ViewReport[] }>> = {};
  const p1aDailyByView = new Map<ViewId, DailyRow[]>();
  let p1aStressedThirdMeans: number[] = [];
  let p1aHedgedStressedMean = NaN;

  for (const policy of POLICY_IDS) {
    const views: ViewReport[] = [];
    const coins = series[policy];
    for (const view of VIEW_IDS) {
      const { report, daily } = runView(coins, policy, view, cfg);
      views.push(report);

      if (policy === 'P1-A') {
        p1aDailyByView.set(view, daily);
        if (view === 'stressed') {
          p1aStressedThirdMeans = report.thirds.map((t) => t.mean);
        } else if (view === 'hedgedStressed') {
          p1aHedgedStressedMean = report.full.mean;
        }
      }
    }
    policiesResult[policy] = {
      column: cfg.policies[policy].column,
      views,
    };
  }

  const dec = decide({
    stressedThirdMeans: p1aStressedThirdMeans,
    hedgedStressedMean: p1aHedgedStressedMean,
  });

  const decision = {
    ...dec,
    stressedThirdMeans: p1aStressedThirdMeans,
    hedgedStressedMean: p1aHedgedStressedMean,
  };

  const power = cfg.power.views.map((view) => {
    const daily = p1aDailyByView.get(view) ?? [];
    const statement = powerStatement(
      daily.map((r) => r.ret),
      cfg.power
    );
    return {
      view,
      ...statement,
    };
  });

  return {
    lockId: cfg.id,
    policies: policiesResult as Record<PolicyId, { column: string; views: ViewReport[] }>,
    decision,
    power,
  };
}

export interface LoadedSymbol {
  symbol: string;
  names: readonly string[];
  values: ReadonlyArray<ArrayLike<number>>;
  timestamps: readonly number[];
  perp: ReadonlyArray<{ t: number; o: number }>;
  funding: ReadonlyArray<{ t: number; rate: number }>;
}

export interface CoverageRow {
  symbol: string;
  scoreBars: number;
  firstScoreT: number;
  lastScoreT: number;
  perpBars: number;
  perpBarsInSpan: number;
  firstPerpT: number;
  lastPerpT: number;
  fundingRows: number;
  fundingRowsInSpan: number;
}

/** The files the dataset manifest must list: for each symbol `candles/<S>/4h.jsonl.gz`, `htf/<S>/4h.jsonl.gz`, `snapshots/<S>/4h.jsonl.gz`, `snapshots/<S>/1h.jsonl.gz`, `perp/<S>/4h.jsonl.gz`, in symbol order then this order. */
export function requiredDatasetFiles(cfg: PilotConfig = PILOT_P1_LOCK): string[] {
  const files: string[] = [];
  for (const s of cfg.symbols) {
    files.push(`candles/${s}/4h.jsonl.gz`);
    files.push(`htf/${s}/4h.jsonl.gz`);
    files.push(`snapshots/${s}/4h.jsonl.gz`);
    files.push(`snapshots/${s}/1h.jsonl.gz`);
    files.push(`perp/${s}/4h.jsonl.gz`);
  }
  return files;
}

/** For each symbol `funding/<S>/settlements.jsonl.gz`. */
export function requiredFundingFiles(cfg: PilotConfig = PILOT_P1_LOCK): string[] {
  return cfg.symbols.map((s) => `funding/${s}/settlements.jsonl.gz`);
}

/** Throws, naming every missing path, when a required path is not in `listed`. */
export function assertFilesListed(
  required: readonly string[],
  listed: readonly string[],
  what: string
): void {
  const listedSet = new Set(listed);
  const missing = required.filter((path) => !listedSet.has(path));
  if (missing.length > 0) {
    throw new Error(`Missing ${what} files: ${missing.join(', ')}`);
  }
}

/** Checks every loaded symbol and builds both policies' series. Throws on the first failed check, naming the symbol and the numbers. */
export function assembleSeries(
  loaded: readonly LoadedSymbol[],
  cfg: PilotConfig = PILOT_P1_LOCK
): { series: Record<PolicyId, CoinSeries[]>; coverage: CoverageRow[] } {
  // 1. loaded.map(s => s.symbol) equals cfg.symbols exactly (same names, same order). Checked once, before the per-symbol checks.
  if (loaded.length !== cfg.symbols.length) {
    throw new Error(
      `Loaded symbol count (${loaded.length}) !== config symbols count (${cfg.symbols.length})`
    );
  }
  for (let i = 0; i < loaded.length; i++) {
    if (loaded[i].symbol !== cfg.symbols[i]) {
      throw new Error(
        `Loaded symbol at index ${i} (${loaded[i].symbol}) !== config symbol (${cfg.symbols[i]})`
      );
    }
  }

  const series: Record<PolicyId, CoinSeries[]> = {
    'P1-A': [],
    CONTROL: [],
  };
  const coverage: CoverageRow[] = [];

  const p1aColName = cfg.policies['P1-A'].column;
  const controlColName = cfg.policies.CONTROL.column;
  const lookbackBars = cfg.policies['P1-A'].params.lookbackBars;
  const minBars = cfg.policies['P1-A'].params.minBars;
  const startGridT = cfg.span.startMs - lookbackBars * BAR_MS;
  const endGridT = cfg.span.endMs - BAR_MS;

  for (const sym of loaded) {
    // 2. Both policy columns exist in names.
    const p1aColIdx = sym.names.indexOf(p1aColName);
    if (p1aColIdx === -1) {
      throw new Error(`Missing score column ${p1aColName} for ${sym.symbol}`);
    }
    const controlColIdx = sym.names.indexOf(controlColName);
    if (controlColIdx === -1) {
      throw new Error(`Missing score column ${controlColName} for ${sym.symbol}`);
    }

    // 3. Perp opens: the count of perp rows with a finite o > 0 and cfg.span.startMs <= t < cfg.span.endMs equals cfg.checks.perpBarsInSpan[symbol] exactly (a symbol missing from that record throws), and every such t is a multiple of BAR_MS.
    const expectedPerpBars = cfg.checks.perpBarsInSpan[sym.symbol];
    if (expectedPerpBars === undefined) {
      throw new Error(`Symbol ${sym.symbol} missing from checks.perpBarsInSpan`);
    }

    let perpBarsInSpan = 0;
    for (const r of sym.perp) {
      if (r.t >= cfg.span.startMs && r.t < cfg.span.endMs) {
        if (r.t % BAR_MS !== 0) {
          throw new Error(
            `Perp row timestamp ${r.t} is not a multiple of ${BAR_MS} for ${sym.symbol}`
          );
        }
        if (Number.isFinite(r.o) && r.o > 0) {
          perpBarsInSpan++;
        }
      }
    }
    if (perpBarsInSpan !== expectedPerpBars) {
      throw new Error(
        `Perp bars in span mismatch for ${sym.symbol}: expected ${expectedPerpBars}, got ${perpBarsInSpan}`
      );
    }

    // 4. Funding: rows with a finite rate and cfg.span.startMs <= t < cfg.span.endMs, sorted by t: the count is at least cfg.checks.minFundingRowsInSpan, the first t <= cfg.span.startMs + cfg.checks.maxFundingGapMs, the last t >= cfg.span.endMs - cfg.checks.maxFundingGapMs, and no two consecutive rows are further apart than cfg.checks.maxFundingGapMs.
    const fundingInSpan = sym.funding
      .filter((r) => Number.isFinite(r.rate) && r.t >= cfg.span.startMs && r.t < cfg.span.endMs)
      .map((r) => ({ t: r.t, rate: r.rate }))
      .sort((a, b) => a.t - b.t);

    const fundingRowsInSpan = fundingInSpan.length;
    if (fundingRowsInSpan < cfg.checks.minFundingRowsInSpan) {
      throw new Error(
        `Funding rows in span too few for ${sym.symbol}: expected at least ${cfg.checks.minFundingRowsInSpan}, got ${fundingRowsInSpan}`
      );
    }
    const firstFundingT = fundingInSpan[0].t;
    const maxFirstT = cfg.span.startMs + cfg.checks.maxFundingGapMs;
    if (firstFundingT > maxFirstT) {
      throw new Error(
        `First funding settlement for ${sym.symbol} at ${firstFundingT} is later than max allowed ${maxFirstT}`
      );
    }
    const lastFundingT = fundingInSpan[fundingRowsInSpan - 1].t;
    const minLastT = cfg.span.endMs - cfg.checks.maxFundingGapMs;
    if (lastFundingT < minLastT) {
      throw new Error(
        `Last funding settlement for ${sym.symbol} at ${lastFundingT} is earlier than min allowed ${minLastT}`
      );
    }
    for (let i = 1; i < fundingRowsInSpan; i++) {
      const gap = fundingInSpan[i].t - fundingInSpan[i - 1].t;
      if (gap > cfg.checks.maxFundingGapMs) {
        throw new Error(
          `Funding gap ${gap} ms between ${fundingInSpan[i - 1].t} and ${fundingInSpan[i].t} exceeds max ${cfg.checks.maxFundingGapMs} for ${sym.symbol}`
        );
      }
    }

    // 5. Spot grid: timestamps contains every multiple-of-BAR_MS step from cfg.span.startMs - lookbackBars * BAR_MS through cfg.span.endMs - BAR_MS inclusive, where lookbackBars is P1-A's (build a Set and walk the grid, report the first missing time).
    const timestampSet = new Set(sym.timestamps);
    for (let curT = startGridT; curT <= endGridT; curT += BAR_MS) {
      if (!timestampSet.has(curT)) {
        throw new Error(
          `Spot grid missing timestamp ${curT} for ${sym.symbol} (range ${startGridT} to ${endGridT})`
        );
      }
    }

    // 6. Warm-up: at least P1-A's minBars finite P1-A scores at bars with t < cfg.span.startMs.
    const p1aScores = sym.values[p1aColIdx];
    let finiteP1aBeforeSpan = 0;
    for (let i = 0; i < sym.timestamps.length; i++) {
      if (sym.timestamps[i] < cfg.span.startMs) {
        if (Number.isFinite(p1aScores[i])) {
          finiteP1aBeforeSpan++;
        }
      }
    }
    if (finiteP1aBeforeSpan < minBars) {
      throw new Error(
        `Fewer than ${minBars} finite P1-A scores before span for ${sym.symbol} (found ${finiteP1aBeforeSpan})`
      );
    }

    // 7. Then buildCoinSeries for each policy, and the coverage row.
    const controlScores = sym.values[controlColIdx];
    const p1aCoin = buildCoinSeries({
      symbol: sym.symbol,
      timestamps: sym.timestamps,
      score: p1aScores,
      perp: sym.perp,
      funding: sym.funding,
    });
    const controlCoin = buildCoinSeries({
      symbol: sym.symbol,
      timestamps: sym.timestamps,
      score: controlScores,
      perp: sym.perp,
      funding: sym.funding,
    });
    series['P1-A'].push(p1aCoin);
    series.CONTROL.push(controlCoin);

    coverage.push({
      symbol: sym.symbol,
      scoreBars: sym.timestamps.length,
      firstScoreT: sym.timestamps[0] ?? NaN,
      lastScoreT: sym.timestamps[sym.timestamps.length - 1] ?? NaN,
      perpBars: sym.perp.length,
      perpBarsInSpan,
      firstPerpT: sym.perp[0]?.t ?? NaN,
      lastPerpT: sym.perp[sym.perp.length - 1]?.t ?? NaN,
      fundingRows: sym.funding.length,
      fundingRowsInSpan,
    });
  }

  return { series, coverage };
}

export function sourceHashes(): Record<string, string> {
  const files = ['pilot-p1.ts', 'call-sim.ts'];
  const result: Record<string, string> = {};
  for (const file of files) {
    const bytes = readFileSync(join(__dirname, file));
    result[file] = createHash('sha256').update(bytes).digest('hex');
  }
  return result;
}

export function parseArgs(argv: readonly string[]): {
  datasetDir: string;
  fundingDir: string;
  out: string;
  commit: string;
} {
  let datasetDir: string | undefined;
  let fundingDir: string | undefined;
  let out: string | undefined;
  let commit: string | undefined;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--dataset-dir' || arg === '--funding-dir' || arg === '--out' || arg === '--commit') {
      if (i + 1 >= argv.length || argv[i + 1].startsWith('--')) {
        throw new Error(`Missing value for flag ${arg}`);
      }
      const val = argv[++i];
      if (arg === '--dataset-dir') datasetDir = val;
      else if (arg === '--funding-dir') fundingDir = val;
      else if (arg === '--out') out = val;
      else if (arg === '--commit') commit = val;
    } else {
      throw new Error(`Unknown flag: ${arg}`);
    }
  }

  if (!datasetDir) throw new Error('Missing required flag: --dataset-dir');
  if (!fundingDir) throw new Error('Missing required flag: --funding-dir');
  if (!out) throw new Error('Missing required flag: --out');
  if (!commit) throw new Error('Missing required flag: --commit');

  return { datasetDir, fundingDir, out, commit };
}

/** Returns the process exit code. 2 when cfg.signature is null (before any file is touched), 0 on success. Errors throw. */
export async function main(
  argv: readonly string[] = process.argv.slice(2),
  cfg: PilotConfig = PILOT_P1_LOCK
): Promise<number> {
  if (cfg.signature === null) {
    console.error('pilot-p1: the lock is unsigned, refusing to run');
    return 2;
  }

  const { datasetDir, fundingDir, out, commit } = parseArgs(argv);

  const datasetVerify = await verifyManifest(datasetDir);
  if (!datasetVerify.ok) {
    throw new Error(`Dataset manifest verification failed: ${datasetVerify.mismatches.join(', ')}`);
  }
  const datasetManifest = loadManifest(datasetDir);
  if (!datasetManifest.datasetHash.startsWith(cfg.datasetHashPrefix)) {
    throw new Error(
      `Dataset hash prefix mismatch: expected ${cfg.datasetHashPrefix}, got ${datasetManifest.datasetHash}`
    );
  }

  const fundingVerify = await verifyManifest(fundingDir);
  if (!fundingVerify.ok) {
    throw new Error(`Funding manifest verification failed: ${fundingVerify.mismatches.join(', ')}`);
  }
  const fundingManifest = loadManifest(fundingDir);
  if (!fundingManifest.datasetHash.startsWith(cfg.fundingHashPrefix)) {
    throw new Error(
      `Funding hash prefix mismatch: expected ${cfg.fundingHashPrefix}, got ${fundingManifest.datasetHash}`
    );
  }

  assertFilesListed(
    requiredDatasetFiles(cfg),
    datasetManifest.files.map((f) => f.path),
    'dataset'
  );
  assertFilesListed(
    requiredFundingFiles(cfg),
    fundingManifest.files.map((f) => f.path),
    'funding'
  );

  const loaded: LoadedSymbol[] = [];
  for (const symbol of cfg.symbols) {
    const symData = loadSymbolData(datasetDir, symbol, cfg.interval, { allowLockbox: false });
    const perpRows = loadPerp(datasetDir, symbol, cfg.interval, 'klines').rows;
    const fundingRows = loadFunding(fundingDir, symbol).rows;
    loaded.push({
      symbol,
      names: symData.matrix.names,
      values: symData.matrix.values,
      timestamps: symData.matrix.timestamps,
      perp: perpRows,
      funding: fundingRows,
    });
  }

  const { series, coverage } = assembleSeries(loaded, cfg);
  const pilotReport = runPilot(series, cfg);

  const outputData = {
    lockId: cfg.id,
    commit,
    generatedAt: new Date().toISOString(),
    sourceHashes: sourceHashes(),
    datasetHash: datasetManifest.datasetHash,
    fundingHash: fundingManifest.datasetHash,
    lockboxApplied: true,
    coverage,
    policies: pilotReport.policies,
    decision: pilotReport.decision,
    power: pilotReport.power,
  };

  mkdirSync(dirname(out), { recursive: true });
  writeFileSync(out, JSON.stringify(outputData, null, 2), 'utf8');

  for (const policy of POLICY_IDS) {
    for (const viewReport of pilotReport.policies[policy].views) {
      const meanBps = (viewReport.full.mean * 10000).toFixed(2);
      const hacT = Number.isFinite(viewReport.full.hacT) ? viewReport.full.hacT.toFixed(2) : 'NaN';
      const lower95Bps = (viewReport.full.lower95 * 10000).toFixed(2);
      const thirdBps = viewReport.thirds
        .map((t) => `${t.id}: ${(t.mean * 10000).toFixed(2)} bps`)
        .join(', ');
      console.log(
        `[${policy} ${viewReport.view}] trades: ${viewReport.trades}, mean: ${meanBps} bps, hacT: ${hacT}, lower95: ${lower95Bps} bps, thirds: (${thirdBps})`
      );
    }
  }

  console.log(
    `Decision: clauseA=${pilotReport.decision.clauseA}, clauseB=${pilotReport.decision.clauseB}, promote=${pilotReport.decision.promote}`
  );

  for (const p of pilotReport.power) {
    if (p.defined) {
      const meanBps = (p.measuredMean * 10000).toFixed(2);
      const levelsStr = p.levels
        .map((l) => `alpha ${l.alpha}: daysFor80=${l.daysFor80 ?? 'not reached'}`)
        .join(', ');
      console.log(`[power ${p.view}] mean: ${meanBps} bps, ${levelsStr}`);
    } else {
      console.log(`[power ${p.view}] not defined (mean not > 0)`);
    }
  }

  return 0;
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((err) => {
      console.error(err);
      process.exit(1);
    });
}
