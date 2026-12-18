/**
 * Runner of FAST-STATE V1 (lock: scripts/research/fast-state-v1.ts, simulator: fast-state-sim.ts).
 *
 *   npx tsx scripts/research/fast-state-run.ts --dataset-dir <p3c> --funding-dir <round4-ds/funding>
 *     --out <file.json> [--check-only] [--commit <sha>]
 *
 * --check-only runs every data check and builds the readings, prints per-coin counts, computes NO
 * return and works while FAST_STATE_LOCK.signature is null. Without it the runner refuses (exit 2)
 * while the signature is null. The lockbox stays shut: no loader option that opens it is ever passed.
 */
import { execFileSync } from 'node:child_process';
import { writeFileSync } from 'node:fs';
import { kindReadingOf, readingRowSeries } from '@/lib/trader/trend-readings';
import { quantileType7 } from '@/lib/trader/tail';
import { createSeededRandom } from '@/lib/stats/seeded-random';
import type { OHLCV } from '@/types/market';
import { loadFunding, loadManifest, loadPerp, verifyManifest } from './load-dataset';
import type { PerpCandleRow } from './dataset-format';
import { FAST_STATE_LOCK, TRIAL_COUNT, type TrialSpec } from './fast-state-v1';
import { simulateBook, type CoinInput, type SimConfig, type SimResult, type SimTrade } from './fast-state-sim';

const H = 3_600_000;
const FOUR_H = FAST_STATE_LOCK.bars.slowMs;
/** recommendedCandles of the swing_trading style: the first 4h bar with this many bars before it is the first reading. */
const READING_WINDOW_BARS = 500;
/** readingRowSeries refuses more steps than this in one call. */
const SERIES_CHUNK = 4000;

export class SignatureRefusal extends Error {}

export interface RunArgs {
  datasetDir: string;
  fundingDir: string;
  out: string;
  checkOnly: boolean;
  commit: string | null;
}

export function parseArgs(argv: string[]): RunArgs {
  const get = (name: string): string | null => {
    const i = argv.indexOf(name);
    if (i < 0) return null;
    const v = argv[i + 1];
    if (v === undefined || v.startsWith('--')) throw new Error(`${name} needs a value`);
    return v;
  };
  const known = new Set(['--dataset-dir', '--funding-dir', '--out', '--check-only', '--commit']);
  for (const a of argv) {
    if (a.startsWith('--') && !known.has(a)) throw new Error(`unknown flag ${a}`);
  }
  const datasetDir = get('--dataset-dir');
  const fundingDir = get('--funding-dir');
  const out = get('--out');
  if (!datasetDir || !fundingDir || !out) {
    throw new Error('usage: --dataset-dir <p3c> --funding-dir <funding> --out <file.json> [--check-only] [--commit <sha>]');
  }
  return { datasetDir, fundingDir, out, checkOnly: argv.includes('--check-only'), commit: get('--commit') };
}

/** Throws SignatureRefusal while the lock carries no signature. Every return-computing mode calls it first. */
export function assertSigned(lock: { signature: unknown }): void {
  if (lock.signature === null || lock.signature === undefined) {
    throw new SignatureRefusal(
      'FAST_STATE_LOCK.signature is null: the lock is not signed, so no return may be computed. Use --check-only.'
    );
  }
}

// ---------------------------------------------------------------- statistics

export function mean(xs: readonly number[]): number {
  if (xs.length === 0) return NaN;
  let s = 0;
  for (const x of xs) s += x;
  return s / xs.length;
}

/**
 * One-sided lower confidence bound of mean(days) at `level` (for example 1 - alpha / trials) from a
 * circular block bootstrap: resamples of ceil(n / block) blocks of consecutive days (wrapping around
 * the end), cut to n days, and the (1 - level) quantile (type 7) of their means. A fresh generator
 * seeded with `seed` is used per call, so the bound depends on the inputs and the seed only.
 */
export function circularBlockLowerBound(
  days: readonly number[],
  opts: { blockDays: number; resamples: number; level: number; seed: number }
): number {
  const n = days.length;
  if (n === 0) return NaN;
  if (!(opts.level > 0 && opts.level < 1)) throw new RangeError('level must be in (0, 1)');
  const block = Math.max(1, Math.min(Math.floor(opts.blockDays), n));
  const prefix = new Float64Array(2 * n + 1);
  for (let i = 0; i < 2 * n; i++) prefix[i + 1] = prefix[i] + days[i % n];
  const rand = createSeededRandom(opts.seed);
  const nBlocks = Math.ceil(n / block);
  const means: number[] = new Array(opts.resamples);
  for (let r = 0; r < opts.resamples; r++) {
    let sum = 0;
    let remaining = n;
    for (let b = 0; b < nBlocks; b++) {
      const start = Math.floor(rand() * n);
      const len = Math.min(block, remaining);
      sum += prefix[start + len] - prefix[start];
      remaining -= len;
    }
    means[r] = sum / n;
  }
  means.sort((a, b) => a - b);
  return quantileType7(means, 1 - opts.level);
}

/** Means of the three equal consecutive parts of the day list, the remainder days going to the last part. */
export function thirdsMeans(days: readonly number[]): [number, number, number] {
  const len = Math.floor(days.length / 3);
  return [
    mean(days.slice(0, len)),
    mean(days.slice(len, 2 * len)),
    mean(days.slice(2 * len)),
  ];
}

export interface TrialJudgement {
  mean: number;
  lowerBound: number;
  level: number;
  thirds: [number, number, number];
  pass: boolean;
}

/** PASS when the lower bound of mean(d) is above 0 and each third's mean of d is above 0. */
export function judgeTrial(
  d: readonly number[],
  opts: { alpha: number; trialCount: number; blockDays: number; resamples: number; seed: number }
): TrialJudgement {
  const level = 1 - opts.alpha / opts.trialCount;
  const lowerBound = circularBlockLowerBound(d, {
    blockDays: opts.blockDays,
    resamples: opts.resamples,
    level,
    seed: opts.seed,
  });
  const thirds = thirdsMeans(d);
  return {
    mean: mean(d),
    lowerBound,
    level,
    thirds,
    pass: lowerBound > 0 && thirds.every((m) => m > 0),
  };
}

// ---------------------------------------------------------------- reports of trades

export interface TradeSummary {
  trades: number;
  byKind: Record<string, number>;
  byExitReason: Record<string, number>;
  /** Per trade: mean of pnl / entry notional. */
  perTradeMeanNetReturn: number;
  /** Per trade: mean of (pnl / entry notional - btcReturn) over the trades that have a btcReturn. */
  perTradeMeanNetMinusBtc: number;
  tradesWithBtc: number;
}

export function summarizeTrades(trades: readonly SimTrade[]): TradeSummary {
  const byKind: Record<string, number> = {};
  const byExitReason: Record<string, number> = {};
  const net: number[] = [];
  const adj: number[] = [];
  for (const t of trades) {
    byKind[t.kind] = (byKind[t.kind] ?? 0) + 1;
    byExitReason[t.exitReason] = (byExitReason[t.exitReason] ?? 0) + 1;
    const r = t.pnl / (t.qty * t.entryPrice);
    net.push(r);
    if (t.btcReturn !== null) adj.push(r - t.btcReturn);
  }
  return {
    trades: trades.length,
    byKind,
    byExitReason,
    perTradeMeanNetReturn: mean(net),
    perTradeMeanNetMinusBtc: mean(adj),
    tradesWithBtc: adj.length,
  };
}

// ---------------------------------------------------------------- data checks

export function rowsToBars(rows: readonly PerpCandleRow[]): OHLCV[] {
  // takerBuyVolume is part of the engine's bars (fetchPerpKlinesOhlcv) and feeds the v8 volume category,
  // so price4 differs without it. A null tbv is left out, as a legacy candle without the field.
  return rows.map((r) => {
    const bar: OHLCV = { timestamp: r.t, open: r.o, high: r.h, low: r.l, close: r.c, volume: r.v };
    if (typeof r.tbv === 'number' && Number.isFinite(r.tbv)) bar.takerBuyVolume = r.tbv;
    return bar;
  });
}

/** The problems of one coin's bars against the lock's coverage rules, empty when none. */
export function coverageProblems(
  symbol: string,
  bars4h: readonly OHLCV[],
  bars1h: readonly OHLCV[],
  span: { dataStartMs: number; endMs: number }
): string[] {
  const problems: string[] = [];
  const one = (label: string, bars: readonly OHLCV[], barMs: number): void => {
    if (bars.length === 0) {
      problems.push(`${symbol} ${label}: no bars`);
      return;
    }
    for (let i = 1; i < bars.length; i++) {
      if (!(bars[i].timestamp > bars[i - 1].timestamp)) {
        problems.push(`${symbol} ${label}: not strictly ascending at ${bars[i].timestamp}`);
        break;
      }
    }
    for (const b of bars) {
      if (![b.open, b.high, b.low, b.close].every((x) => Number.isFinite(x) && x > 0)) {
        problems.push(`${symbol} ${label}: a non-positive or non-finite price at ${b.timestamp}`);
        break;
      }
    }
    const first = bars[0].timestamp;
    const last = bars[bars.length - 1].timestamp;
    if (first > span.dataStartMs) {
      problems.push(`${symbol} ${label}: first bar ${new Date(first).toISOString()} is after the data start`);
    }
    // the day before the span end must be covered through its last bar
    if (last < span.endMs - barMs) {
      problems.push(`${symbol} ${label}: last bar ${new Date(last).toISOString()} does not reach the span end`);
    }
    if (last >= span.endMs) {
      problems.push(`${symbol} ${label}: a bar opens at or after the span end (${new Date(last).toISOString()})`);
    }
  };
  one('4h', bars4h, FOUR_H);
  one('1h', bars1h, H);
  return problems;
}

const FUNDING_MAX_GAP_MS = 8 * H;

export interface FundingStats {
  /** Rows with a finite rate in [dataStartMs, endMs). */
  rowsInSpan: number;
  first: number | null;
  last: number | null;
  maxGapMs: number | null;
}

type FundingLock = { dataStartMs: number; decisionSpan: { endMs: number } };

function inSpanFunding(rows: ReadonlyArray<{ t: number; rate: number }>, lock: FundingLock): number[] {
  return rows
    .filter((r) => Number.isFinite(r.rate) && r.t >= lock.dataStartMs && r.t < lock.decisionSpan.endMs)
    .map((r) => r.t)
    .sort((a, b) => a - b);
}

/** Row count, first and last settlement and the largest gap of one coin's funding inside [dataStartMs, endMs). */
export function fundingStats(rows: ReadonlyArray<{ t: number; rate: number }>, lock: FundingLock): FundingStats {
  const ts = inSpanFunding(rows, lock);
  let maxGapMs: number | null = null;
  for (let i = 1; i < ts.length; i++) {
    const gap = ts[i] - ts[i - 1];
    if (maxGapMs === null || gap > maxGapMs) maxGapMs = gap;
  }
  return { rowsInSpan: ts.length, first: ts[0] ?? null, last: ts.length > 0 ? ts[ts.length - 1] : null, maxGapMs };
}

/**
 * The problems of one coin's funding settlements against the lock's span, empty when none (modelled on
 * pilot-p1.ts, funding check 4). Over [dataStartMs, endMs): a settlement time that is not a whole hour, a
 * first settlement more than 8h after the data start, a last one more than 8h before the span end and any
 * gap between consecutive settlements above 8h.
 */
export function fundingProblems(
  symbol: string,
  rows: ReadonlyArray<{ t: number; rate: number }>,
  lock: FundingLock
): string[] {
  const problems: string[] = [];
  const ts = inSpanFunding(rows, lock);
  if (ts.length === 0) {
    problems.push(`${symbol} funding: no settlements in the span`);
    return problems;
  }
  const bad = ts.find((t) => t % H !== 0);
  if (bad !== undefined) problems.push(`${symbol} funding: settlement time ${bad} is not a whole hour`);
  if (ts[0] > lock.dataStartMs + FUNDING_MAX_GAP_MS) {
    problems.push(`${symbol} funding: first settlement ${new Date(ts[0]).toISOString()} is more than 8h after the data start`);
  }
  const last = ts[ts.length - 1];
  if (last < lock.decisionSpan.endMs - FUNDING_MAX_GAP_MS) {
    problems.push(`${symbol} funding: last settlement ${new Date(last).toISOString()} is more than 8h before the span end`);
  }
  for (let i = 1; i < ts.length; i++) {
    const gap = ts[i] - ts[i - 1];
    if (gap > FUNDING_MAX_GAP_MS) {
      problems.push(
        `${symbol} funding: gap of ${gap / H}h between ${new Date(ts[i - 1]).toISOString()} and ${new Date(ts[i]).toISOString()}`
      );
      break;
    }
  }
  return problems;
}

/** Number of missing grid slots between the first and last bar (information, not a reason to abort). */
export function gapCount(bars: readonly OHLCV[], barMs: number): number {
  if (bars.length < 2) return 0;
  return Math.round((bars[bars.length - 1].timestamp - bars[0].timestamp) / barMs) + 1 - bars.length;
}

export interface CoinReadings {
  readings: CoinInput['readings'];
  firstBarT: number;
  lastBarT: number;
}

/** trend, price4 and SuperTrend direction of every closed 4h bar from the 501st on, finite ok rows only. */
export function buildReadings(bars4h: OHLCV[], symbol: string, chunk: number = SERIES_CHUNK): CoinReadings {
  if (bars4h.length <= READING_WINDOW_BARS) {
    throw new Error(`${symbol}: only ${bars4h.length} 4h bars, need more than ${READING_WINDOW_BARS}`);
  }
  const firstBarT = bars4h[READING_WINDOW_BARS].timestamp;
  const lastBarT = bars4h[bars4h.length - 1].timestamp;
  const readings: CoinInput['readings'] = { trend: new Map(), price4: new Map(), supertrend: new Map() };
  const total = Math.round((lastBarT - firstBarT) / FOUR_H) + 1;
  for (let off = 0; off < total; off += chunk) {
    const from = firstBarT + off * FOUR_H;
    const to = firstBarT + Math.min(off + chunk, total) * FOUR_H - FOUR_H;
    // Start the slice 499 bars before the first bar of the chunk: the window of 500 bars is by count.
    let at = bars4h.findIndex((b) => b.timestamp >= from);
    if (at < 0) at = bars4h.length;
    const slice = bars4h.slice(Math.max(0, at - (READING_WINDOW_BARS - 1)));
    for (const row of readingRowSeries(slice, from, to, symbol)) {
      if (!row.ok) continue;
      const trend = kindReadingOf('trend', row);
      if (trend.ok && Number.isFinite(trend.value)) readings.trend.set(row.barT, trend.value);
      const price4 = kindReadingOf('price4', row);
      if (price4.ok && Number.isFinite(price4.value)) readings.price4.set(row.barT, price4.value);
      if (row.supertrendDir === 1 || row.supertrendDir === -1) readings.supertrend.set(row.barT, row.supertrendDir);
    }
  }
  return { readings, firstBarT, lastBarT };
}

function describe(map: Map<number, unknown>): { n: number; first: number | null; last: number | null } {
  let first: number | null = null;
  let last: number | null = null;
  for (const t of map.keys()) {
    if (first === null || t < first) first = t;
    if (last === null || t > last) last = t;
  }
  return { n: map.size, first, last };
}

// ---------------------------------------------------------------- the run

function gitCommit(): string | null {
  try {
    return execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
  } catch {
    return null;
  }
}

function dailyRets(r: SimResult): number[] {
  return r.daily.map((x) => x.ret);
}

export interface RunDeps {
  lock?: typeof FAST_STATE_LOCK;
  log?: (line: string) => void;
}

/** Returns the exit code: 0 done, 1 error or failed data check, 2 refused (lock not signed). */
export async function runCli(argv: string[], deps: RunDeps = {}): Promise<number> {
  const lock = deps.lock ?? FAST_STATE_LOCK;
  const log = deps.log ?? ((line: string) => console.log(line));
  let args: RunArgs;
  try {
    args = parseArgs(argv);
    if (!args.checkOnly) assertSigned(lock);
  } catch (error) {
    if (error instanceof SignatureRefusal) {
      console.error(error.message);
      return 2;
    }
    console.error(error instanceof Error ? error.message : 'Unknown error');
    return 1;
  }

  try {
    // dataset and funding identity (the loaders keep the lockbox shut: no option is passed)
    for (const [label, dir, prefix] of [
      ['dataset', args.datasetDir, lock.datasetHashPrefix],
      ['funding', args.fundingDir, lock.fundingHashPrefix],
    ] as const) {
      const verify = await verifyManifest(dir);
      if (!verify.ok) throw new Error(`${label} manifest does not verify: ${verify.mismatches.join(', ')}`);
      const hash = loadManifest(dir).datasetHash;
      if (!hash.startsWith(prefix)) throw new Error(`${label} hash ${hash} does not start with ${prefix}`);
    }
    const datasetHash = loadManifest(args.datasetDir).datasetHash;
    const fundingHash = loadManifest(args.fundingDir).datasetHash;

    const span = { dataStartMs: lock.dataStartMs, endMs: lock.decisionSpan.endMs };
    const coins: CoinInput[] = [];
    const checks: Array<Record<string, unknown>> = [];
    const problems: string[] = [];
    for (const symbol of lock.universe) {
      const bars4h = rowsToBars(loadPerp(args.datasetDir, symbol, '4h', 'klines').rows).filter(
        (b) => b.timestamp >= lock.dataStartMs
      );
      const bars1h = rowsToBars(loadPerp(args.datasetDir, symbol, '1h', 'klines').rows).filter(
        (b) => b.timestamp >= lock.dataStartMs
      );
      problems.push(...coverageProblems(symbol, bars4h, bars1h, span));
      const funding = loadFunding(args.fundingDir, symbol)
        .rows.map((r) => ({ t: r.t, rate: r.rate }))
        .sort((a, b) => a.t - b.t);
      for (let i = 1; i < funding.length; i++) {
        if (funding[i].t === funding[i - 1].t) {
          problems.push(`${symbol} funding: duplicate settlement at ${funding[i].t}`);
          break;
        }
      }
      if (funding.length === 0) problems.push(`${symbol} funding: no settlements`);
      else problems.push(...fundingProblems(symbol, funding, lock));
      const fundingCoverage = fundingStats(funding, lock);
      if (problems.length > 0) continue;
      const built = buildReadings(bars4h, symbol);
      coins.push({ symbol, bars4h, bars1h, readings: built.readings, funding });
      checks.push({
        symbol,
        bars4h: bars4h.length,
        bars1h: bars1h.length,
        gaps4h: gapCount(bars4h, FOUR_H),
        gaps1h: gapCount(bars1h, H),
        firstReadingBarT: built.firstBarT,
        lastReadingBarT: built.lastBarT,
        trend: describe(built.readings.trend),
        price4: describe(built.readings.price4),
        supertrend: describe(built.readings.supertrend),
        funding: {
          n: funding.length,
          first: funding[0].t,
          last: funding[funding.length - 1].t,
          inSpan: fundingCoverage,
        },
      });
      log(
        `${symbol}: 4h ${bars4h.length} (gaps ${gapCount(bars4h, FOUR_H)}), 1h ${bars1h.length} (gaps ${gapCount(bars1h, H)}), ` +
          `readings trend ${built.readings.trend.size} price4 ${built.readings.price4.size} supertrend ${built.readings.supertrend.size}, ` +
          `first ${new Date(built.firstBarT).toISOString()}, last ${new Date(built.lastBarT).toISOString()}, funding ${funding.length}, ` +
          `in span ${fundingCoverage.rowsInSpan} first ${new Date(fundingCoverage.first!).toISOString()} ` +
          `last ${new Date(fundingCoverage.last!).toISOString()} max gap ${fundingCoverage.maxGapMs === null ? 'n/a' : `${fundingCoverage.maxGapMs / H}h`}`
      );
    }
    if (problems.length > 0) {
      for (const p of problems) console.error(p);
      throw new Error(`data check failed: ${problems.length} problem(s)`);
    }

    const head = {
      ledgerId: lock.ledgerId,
      signature: lock.signature,
      datasetHash,
      fundingHash,
      commit: args.commit ?? gitCommit(),
    };

    if (args.checkOnly) {
      writeFileSync(args.out, JSON.stringify({ mode: 'check-only', ...head, coins: checks }, null, 2) + '\n');
      log(`check-only done, no return computed, written to ${args.out}`);
      return 0;
    }

    const trialCount = lock.trials.length;
    const sim = (rule: SimConfig['rule'], variant: SimConfig['variant'], fast: SimConfig['fast'], slippageBps: number) =>
      simulateBook(coins, {
        rule,
        variant,
        fast,
        takerFeeBps: lock.costs.takerFeeBps,
        slippageBps,
        spanStartMs: lock.decisionSpan.startMs,
        spanEndMs: lock.decisionSpan.endMs,
      });
    const bases = new Map<string, { reg: SimResult; stressed: SimResult }>();
    for (const rule of ['T80D', 'PC90D', 'STFD'] as const) {
      bases.set(rule, {
        reg: sim(rule, null, null, lock.costs.slippageBps),
        stressed: sim(rule, null, null, lock.costs.stressedSlippageBps),
      });
    }
    const decision = { ...lock.decision, trialCount };
    const trials = lock.trials.map((t: TrialSpec) => {
      const base = bases.get(t.rule)!;
      const reg = sim(t.rule, t.variant, t.fast, lock.costs.slippageBps);
      const str = sim(t.rule, t.variant, t.fast, lock.costs.stressedSlippageBps);
      const d = dailyRets(reg).map((x, i) => x - base.reg.daily[i].ret);
      const dStressed = dailyRets(str).map((x, i) => x - base.stressed.daily[i].ret);
      return {
        id: t.id,
        rule: t.rule,
        variant: t.variant,
        fast: t.fast,
        judgement: judgeTrial(d, {
          alpha: decision.alpha,
          trialCount: decision.trialCount,
          blockDays: decision.blockDays,
          resamples: decision.resamples,
          seed: decision.seed,
        }),
        meanDailyNet: { trial: mean(dailyRets(reg)), base: mean(dailyRets(base.reg)) },
        perTrade: { trial: summarizeTrades(reg.trades), base: summarizeTrades(base.reg.trades) },
        stressed: {
          meanD: mean(dStressed),
          meanDailyNet: { trial: mean(dailyRets(str)), base: mean(dailyRets(base.stressed)) },
        },
      };
    });
    const baseReport = [...bases.entries()].map(([rule, b]) => ({
      rule,
      days: b.reg.daily.length,
      meanDailyNet: mean(dailyRets(b.reg)),
      meanDailyNetStressed: mean(dailyRets(b.stressed)),
      perTrade: summarizeTrades(b.reg.trades),
    }));
    const report = {
      mode: 'run',
      ...head,
      trialCount: TRIAL_COUNT,
      coins: checks,
      bases: baseReport,
      trials,
      passes: trials.filter((t) => t.judgement.pass).map((t) => t.id),
    };
    writeFileSync(args.out, JSON.stringify(report, null, 2) + '\n');
    for (const t of trials) {
      log(
        `${t.id}: meanD ${t.judgement.mean.toExponential(3)} bound ${t.judgement.lowerBound.toExponential(3)} ` +
          `thirds ${t.judgement.thirds.map((x) => x.toExponential(2)).join(' ')} ${t.judgement.pass ? 'PASS' : 'fail'}`
      );
    }
    log(`written to ${args.out}`);
    return 0;
  } catch (error) {
    console.error(error instanceof Error ? error.message : 'Unknown error');
    return 1;
  }
}

if (require.main === module) {
  runCli(process.argv.slice(2)).then((code) => process.exit(code));
}
