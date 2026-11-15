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
 * STATUS: DRAFT, unsigned. The runner refuses to run while PILOT_P1_LOCK.signature is null. The owner
 * signs the text, the signature commit also charges the ledger, and the one run follows at that commit.
 * After the signature nothing in this file, in call-sim.ts or in the scoring code it reads may change
 * before the run. One run. A crash before any return is printed may be fixed and rerun, and the RESULT
 * block must say so.
 *
 * WHAT IS ALREADY KNOWN (disclosed):
 * - The lead: v8 TREND category at 4h, 16 hours ahead, top and bottom decile mean return by calendar
 *   third: +0.70 / +0.31, +0.20 / -0.16, +0.34 / +0.02 percent, against a drift of all bars of +0.41,
 *   +0.05, +0.02 (factor-ic reports on the VPS, 2026-11-15). Those deciles used whole-sample pooled
 *   cutoffs (quantileSpread in ic-stats.ts), so they were not knowable at the bar.
 * - It is market timing, not coin selection: the trend category's coin-ranking reading at 4h is +0.0034
 *   (t 1.1). It is one bet per bar across ten correlated coins.
 * - A long and short spread of 36 to 39 bps is about 18 to 19.5 bps per unit of gross exposure, against
 *   14 bps of taker costs for a round trip.
 * - The v8 composite at 4h has no such tail since 2021 (top / bottom +0.55 / +0.07, +0.06 / +0.02,
 *   -0.08 / -0.14 percent).
 * - 2026-07-01 onward is not unread (direction-exit.ts read v8 calls through 2026-10-09 with the lockbox
 *   open, and the live record of the last 30 days was read on 2026-11-15). This lock reads nothing from
 *   2026-07-01 onward.
 *
 * DATA (frozen datasets, read through loaders with the lockbox shut):
 * - Scores: computeFactorMatrix through loadSymbolData (factor-ic.ts) at interval 4h, style
 *   swing_trading, on the spot 4h candles, snapshots and HTF rows of dataset e84cd66dbe01. Column
 *   cat.trend for P1-A and column composite for the control. A score at index i is the reading at the
 *   close of the spot bar that opens at t[i].
 * - Prices: the open of the USDT-M perpetual 4h bars of the same dataset (loadPerp, series klines).
 * - Funding: one row per settlement from dataset 11c87b9c8a97 (loadFunding).
 * - Universe: the 10 signal symbols (src/lib/signals/signal-symbols.ts).
 * - The runner aborts unless both manifests verify and their hashes start with the pinned prefixes.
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
 *   signal while the coin holds a position is ignored.
 * - Size: 10% of equity per coin at entry. Costs: 5 bps fee and 2 bps slippage per side, and every
 *   funding settlement inside (entry, exit] at its realised rate.
 *
 * CONTROL (same execution, mode 'threshold'): long when the v8 composite is above 28, short when it is
 * below -28 (TIER_BUY_CUTOFF, the calls the production chart draws).
 *
 * SPAN: entries from 2022-01-01 00:00 UTC up to but excluding 2026-07-01 00:00 UTC. A position still open
 * at the end closes at the last perp open the lockbox allows (2026-06-30 20:00 UTC), so entries in the
 * last 16 hours are cut short. Calendar thirds by day: T1 2022-01-01 to 2023-06-30, T2 2023-07-01 to
 * 2024-12-31, T3 2025-01-01 to 2026-06-30. A third is a slice of the daily rows of ONE full-span
 * simulation, never a separate simulation.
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
 *
 * STATISTIC: per view, over the daily rows of the full span and of each third, dailyStats() with mean
 * block 10 days, 4,000 resamples and seed 20261115: the mean, the sample SD, the HAC t (lag 5), and the
 * lower 95% and 99.75% one-sided bounds of the stationary block bootstrap. Also the trade count (hedge
 * legs apart), the mean of the daily gross exposure (read at each day's first bar), the share of the
 * summed daily return that the best 5 days carry, the final equity, and per coin the trade count and the
 * summed pnl.
 *
 * DECISION RULE (owner's choice of 2026-11-15: stressed costs for both clauses). P1-A becomes the paper
 * engine's first rule only if BOTH hold:
 *   (a) the mean daily return of P1-A's 'stressed' view is above 0 in each of T1, T2 and T3, and
 *   (b) the mean daily return of P1-A's 'hedgedStressed' view over the full span is above 0.
 * "Above 0" is the point estimate. No bound, t statistic or other view enters the rule. If either clause
 * fails, the engine starts with the control book only and no rule is called a candidate. The control runs
 * in the engine either way and is never promoted by this lock.
 *
 * POWER STATEMENT (descriptive): from the daily rows of P1-A's 'base' view over the full span, paths of N
 * days are drawn by a stationary block bootstrap (mean block 10 days, circular) for N in 180, 365, 730,
 * 1,095, 1,460, 1,825, 2,555 and 3,650, with 1,000 paths each. A path rejects when its HAC t (lag 5) is
 * above 1.645. The statement is the smallest N whose rejecting share is at least 0.8, or "not reached"
 * when none is, or "not defined" when the measured mean is not above 0.
 *
 * PREDICTION (Claude, recorded before the run): P1-A fails the decision rule with probability 0.65.
 *
 * FAILURE ACTION: none beyond the decision rule. Whatever the outcome, no claim of an edge follows, and
 * real money stays off until a rule passes a registered forward test or the owner overrides.
 *
 * TRIALS: the program ledger moves from 4,512 to 4,514 (P1-A and the control), charged in the signature
 * commit.
 */

import { mkdirSync, writeFileSync } from 'fs';
import { dirname } from 'path';
import { TIER_BUY_CUTOFF } from '@/lib/signals/calibration';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { createSeededRandom } from '@/lib/stats/seeded-random';
import {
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
  power: { gridDays: readonly number[]; paths: number; meanBlockDays: number; hacLag: number; rejectAboveT: number; targetShare: number; seed: number };
  prediction: { p1aFailsDecisionRule: number };
  ledgerBefore: number;
  ledgerAfter: number;
}

const SHARED = {
  lookbackBars: 1080, minBars: 540, upperQ: 0.9, lowerQ: 0.1, holdBars: 4,
  sizeFraction: 0.1, feeRate: 0.0005, slippageBps: 2, sides: 'both', hedgeSymbol: null,
} as const;

export const PILOT_P1_LOCK: PilotConfig = {
  id: 'pilot-p1',
  signature: null,
  symbols: SIGNAL_SYMBOLS,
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
  power: { gridDays: [180, 365, 730, 1095, 1460, 1825, 2555, 3650], paths: 1000, meanBlockDays: 10, hacLag: 5, rejectAboveT: 1.645, targetShare: 0.8, seed: 20261115 },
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

export interface PowerStatement {
  defined: boolean;                                   // false when the mean of rets is not above 0
  measuredMean: number;
  rows: Array<{ days: number; rejectShare: number }>; // empty when not defined
  daysFor80: number | null;                           // null when not defined or not reached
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
      rows: [],
      daysFor80: null,
    };
  }

  const rng = createSeededRandom(opts.seed);
  const rows: Array<{ days: number; rejectShare: number }> = [];
  let daysFor80: number | null = null;

  for (const days of opts.gridDays) {
    let rejects = 0;
    for (let p = 0; p < opts.paths; p++) {
      const idxs = bootstrapPath(n, days, opts.meanBlockDays, rng);
      const pathRets = idxs.map((i) => rets[i]);
      const { t } = hacTStatOfMean(pathRets, opts.hacLag);
      if (Number.isFinite(t) && t > opts.rejectAboveT) {
        rejects++;
      }
    }
    const rejectShare = rejects / opts.paths;
    rows.push({ days, rejectShare });
    if (daysFor80 === null && rejectShare >= opts.targetShare) {
      daysFor80 = days;
    }
  }

  return {
    defined: true,
    measuredMean,
    rows,
    daysFor80,
  };
}

export interface PilotReport {
  lockId: string;
  policies: Record<PolicyId, { column: string; views: ViewReport[] }>; // views in VIEW_IDS order
  decision: { clauseA: boolean; clauseB: boolean; promote: boolean; stressedThirdMeans: number[]; hedgedStressedMean: number };
  power: PowerStatement;
}

/** Runs the six views of both policies, the decision rule and the power statement. */
export function runPilot(
  series: Record<PolicyId, readonly CoinSeries[]>,
  cfg: PilotConfig = PILOT_P1_LOCK
): PilotReport {
  const policiesResult: Partial<Record<PolicyId, { column: string; views: ViewReport[] }>> = {};
  let p1aBaseDaily: DailyRow[] = [];
  let p1aStressedThirdMeans: number[] = [];
  let p1aHedgedStressedMean = NaN;

  for (const policy of POLICY_IDS) {
    const views: ViewReport[] = [];
    const coins = series[policy];
    for (const view of VIEW_IDS) {
      const { report, daily } = runView(coins, policy, view, cfg);
      views.push(report);

      if (policy === 'P1-A') {
        if (view === 'base') {
          p1aBaseDaily = daily;
        } else if (view === 'stressed') {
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

  const power = powerStatement(
    p1aBaseDaily.map((r) => r.ret),
    cfg.power
  );

  return {
    lockId: cfg.id,
    policies: policiesResult as Record<PolicyId, { column: string; views: ViewReport[] }>,
    decision,
    power,
  };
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

  const series: Record<PolicyId, CoinSeries[]> = {
    'P1-A': [],
    CONTROL: [],
  };

  const coverage: Array<{
    symbol: string;
    scoreBars: number;
    firstScoreT: number;
    lastScoreT: number;
    perpBars: number;
    firstPerpT: number;
    lastPerpT: number;
    fundingRows: number;
  }> = [];

  for (const symbol of cfg.symbols) {
    const symData = loadSymbolData(datasetDir, symbol, cfg.interval, { allowLockbox: false });
    const perpRows = loadPerp(datasetDir, symbol, cfg.interval, 'klines').rows;
    const fundingRows = loadFunding(fundingDir, symbol).rows;

    const hasPerpInSpan = perpRows.some(
      (r) => Number.isFinite(r.o) && r.o > 0 && r.t >= cfg.span.startMs && r.t <= cfg.span.endMs
    );
    if (!hasPerpInSpan) {
      throw new Error(`Sanity check failed for ${symbol}: no perp open inside the span`);
    }

    const hasFundingInSpan = fundingRows.some(
      (r) => Number.isFinite(r.rate) && r.t >= cfg.span.startMs && r.t <= cfg.span.endMs
    );
    if (!hasFundingInSpan) {
      throw new Error(`Sanity check failed for ${symbol}: no funding row inside the span`);
    }

    const p1aColName = cfg.policies['P1-A'].column;
    const p1aColIdx = symData.matrix.names.indexOf(p1aColName);
    if (p1aColIdx === -1) {
      throw new Error(`Missing score column ${p1aColName} for ${symbol}`);
    }
    const p1aScores = symData.matrix.values[p1aColIdx];

    const controlColName = cfg.policies.CONTROL.column;
    const controlColIdx = symData.matrix.names.indexOf(controlColName);
    if (controlColIdx === -1) {
      throw new Error(`Missing score column ${controlColName} for ${symbol}`);
    }
    const controlScores = symData.matrix.values[controlColIdx];

    const minBars = cfg.policies['P1-A'].params.minBars;
    let finiteP1aBeforeSpan = 0;
    for (let i = 0; i < symData.matrix.timestamps.length; i++) {
      if (symData.matrix.timestamps[i] < cfg.span.startMs) {
        if (Number.isFinite(p1aScores[i])) {
          finiteP1aBeforeSpan++;
        }
      }
    }
    if (finiteP1aBeforeSpan < minBars) {
      throw new Error(
        `Sanity check failed for ${symbol}: fewer than ${minBars} finite P1-A scores before span (found ${finiteP1aBeforeSpan})`
      );
    }

    const p1aCoin = buildCoinSeries({
      symbol,
      timestamps: symData.matrix.timestamps,
      score: p1aScores,
      perp: perpRows,
      funding: fundingRows,
    });
    const controlCoin = buildCoinSeries({
      symbol,
      timestamps: symData.matrix.timestamps,
      score: controlScores,
      perp: perpRows,
      funding: fundingRows,
    });

    series['P1-A'].push(p1aCoin);
    series.CONTROL.push(controlCoin);

    coverage.push({
      symbol,
      scoreBars: symData.matrix.timestamps.length,
      firstScoreT: symData.matrix.timestamps[0] ?? NaN,
      lastScoreT: symData.matrix.timestamps[symData.matrix.timestamps.length - 1] ?? NaN,
      perpBars: perpRows.length,
      firstPerpT: perpRows[0]?.t ?? NaN,
      lastPerpT: perpRows[perpRows.length - 1]?.t ?? NaN,
      fundingRows: fundingRows.length,
    });
  }

  const pilotReport = runPilot(series, cfg);

  const outputData = {
    lockId: cfg.id,
    commit,
    generatedAt: new Date().toISOString(),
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
  if (pilotReport.power.defined) {
    console.log(
      `Power statement: measuredMean=${(pilotReport.power.measuredMean * 10000).toFixed(2)} bps, daysFor80=${pilotReport.power.daysFor80 ?? 'not reached'}`
    );
  } else {
    console.log('Power statement: not defined (mean not > 0)');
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
