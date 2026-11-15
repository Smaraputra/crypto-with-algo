/**
 * Lab-metric series and power simulation for v9.
 *
 * Drives the e-process on the cross-sectional rank-weighted correlation
 * series of v9 against forward returns, using block bootstrap resampling.
 */

import { readFileSync, writeFileSync } from 'node:fs';
import { mkdir } from 'node:fs/promises';
import { dirname } from 'node:path';
import { rankWeightedCorrelation } from '@/lib/stats/rank-ic';
import { initialEState, type LabBar, stepEProcess } from '@/lib/signals/lab/e-process';
import { LAB_MIN_CROSS_SECTION } from '@/lib/signals/lab/candidates';
import { createSeededRandom } from '@/lib/stats/seeded-random';
import { loadPerp, parseJsonlGz } from './load-dataset';

export interface PanelRow {
  t: number;
  symbol: string;
  score: number;
}

/**
 * Computes the per-bar lab metric series X_t.
 * x = rankWeightedCorrelation(scores, returns) over coins with a finite score
 * and both 5m opens at T + delayMs and T + delayMs + intervalMs, T = t + intervalMs.
 * Fewer than LAB_MIN_CROSS_SECTION coins, or every score equal, yields no row.
 */
export function labXSeries(
  panel: readonly PanelRow[],
  perp5m: ReadonlyMap<string, ReadonlyMap<number, number>>,
  intervalMs: number,
  delayMs: number
): Array<{ t: number; x: number }> {
  const rowsByT = new Map<number, Map<string, number>>();
  for (const row of panel) {
    if (!Number.isFinite(row.score)) continue;
    let symMap = rowsByT.get(row.t);
    if (!symMap) {
      symMap = new Map<string, number>();
      rowsByT.set(row.t, symMap);
    }
    symMap.set(row.symbol, row.score);
  }

  const sortedTs = Array.from(rowsByT.keys()).sort((a, b) => a - b);
  const out: Array<{ t: number; x: number }> = [];

  for (const t of sortedTs) {
    const scoresBySym = rowsByT.get(t)!;
    const T = t + intervalMs;
    const tOpen = T + delayMs;
    const tClose = T + delayMs + intervalMs;

    const eligibleScores: number[] = [];
    const eligibleReturns: number[] = [];

    for (const [sym, score] of scoresBySym.entries()) {
      const symPrices = perp5m.get(sym);
      if (!symPrices) continue;
      const pOpen = symPrices.get(tOpen);
      const pClose = symPrices.get(tClose);
      if (
        pOpen !== undefined &&
        Number.isFinite(pOpen) &&
        pOpen > 0 &&
        pClose !== undefined &&
        Number.isFinite(pClose) &&
        pClose > 0
      ) {
        const ret = pClose / pOpen - 1;
        eligibleScores.push(score);
        eligibleReturns.push(ret);
      }
    }

    if (eligibleScores.length < LAB_MIN_CROSS_SECTION) {
      continue;
    }

    const firstScore = eligibleScores[0];
    const allEqual = eligibleScores.every((s) => s === firstScore);
    if (allEqual) {
      continue;
    }

    const x = rankWeightedCorrelation(eligibleScores, eligibleReturns);
    if (Number.isFinite(x)) {
      out.push({ t, x });
    }
  }

  return out;
}

/**
 * Bars the lab could have graded: at least LAB_MIN_CROSS_SECTION coins with a finite
 * score and both 5m opens. The gap between this count and labXSeries' length is the
 * bars where every score tied (no bet).
 */
export function pricedBarCount(
  panel: readonly PanelRow[],
  perp5m: ReadonlyMap<string, ReadonlyMap<number, number>>,
  intervalMs: number,
  delayMs: number
): number {
  const pricedByT = new Map<number, number>();
  for (const row of panel) {
    if (!Number.isFinite(row.score)) continue;
    const prices = perp5m.get(row.symbol);
    if (!prices) continue;
    const T = row.t + intervalMs;
    const a = prices.get(T + delayMs);
    const b = prices.get(T + delayMs + intervalMs);
    if (a !== undefined && b !== undefined && Number.isFinite(a) && Number.isFinite(b) && a > 0 && b > 0) {
      pricedByT.set(row.t, (pricedByT.get(row.t) ?? 0) + 1);
    }
  }
  let count = 0;
  for (const n of pricedByT.values()) {
    if (n >= LAB_MIN_CROSS_SECTION) count++;
  }
  return count;
}

export const PER_COIN_LOOKBACK_BARS = 720;
export const PER_COIN_MIN_BARS = 500;
export const PER_COIN_CLIP_SD = 3;

/**
 * The per-coin statistic declared in the v9 spec, section 6.4b, before it was
 * computed on any data. Per bar closing at T (bar open t = T - interval):
 *
 *   r(i, T)  the coin's perp return from the 5m open at T + delay to the 5m
 *            open at T + delay + interval (the lab-v1 window)
 *   m, s     mean and population SD of the coin's own r over the
 *            PER_COIN_LOOKBACK_BARS bars closing at T - 2 x interval and
 *            earlier. Every one of those windows has ended before T, so the
 *            scale is known when the position is taken. At least
 *            PER_COIN_MIN_BARS of them must exist and s must be above zero.
 *   u        (r - m) / (PER_COIN_CLIP_SD x s), cut to [-1, 1]
 *   z        score / 100
 *   X_T      the mean of z x u over the coins present, at least
 *            LAB_MIN_CROSS_SECTION. A bar where every z is 0 yields no row.
 *
 * X is in [-1, 1] and its mean is about 0 when the scores say nothing about
 * the standardised return, because u is centred on the coin's own trailing mean.
 */
export function perCoinXSeries(
  panel: readonly PanelRow[],
  perp5m: ReadonlyMap<string, ReadonlyMap<number, number>>,
  intervalMs: number,
  delayMs: number
): Array<{ t: number; x: number }> {
  if (panel.length === 0) return [];
  let t0 = Infinity;
  let t1 = -Infinity;
  for (const row of panel) {
    if (row.t < t0) t0 = row.t;
    if (row.t > t1) t1 = row.t;
  }
  // The trailing scale reads bars before the first scored bar, so the grid starts earlier.
  const gridStart = t0 - (PER_COIN_LOOKBACK_BARS + 2) * intervalMs;
  const gridLen = Math.round((t1 - gridStart) / intervalMs) + 1;
  const indexOf = (t: number): number => Math.round((t - gridStart) / intervalMs);

  // Per symbol: the window return of every grid bar, and prefix sums over the bars that have one.
  const stats = new Map<string, { r: Float64Array; cnt: Float64Array; sum: Float64Array; sum2: Float64Array }>();
  const symbols = new Set(panel.map((row) => row.symbol));
  for (const sym of symbols) {
    const prices = perp5m.get(sym);
    if (!prices) continue;
    const r = new Float64Array(gridLen).fill(NaN);
    const cnt = new Float64Array(gridLen + 1);
    const sum = new Float64Array(gridLen + 1);
    const sum2 = new Float64Array(gridLen + 1);
    for (let g = 0; g < gridLen; g++) {
      const T = gridStart + g * intervalMs + intervalMs;
      const a = prices.get(T + delayMs);
      const b = prices.get(T + delayMs + intervalMs);
      const ok = a !== undefined && b !== undefined && Number.isFinite(a) && Number.isFinite(b) && a > 0 && b > 0;
      const value = ok ? b / a - 1 : NaN;
      r[g] = value;
      cnt[g + 1] = cnt[g] + (ok ? 1 : 0);
      sum[g + 1] = sum[g] + (ok ? value : 0);
      sum2[g + 1] = sum2[g] + (ok ? value * value : 0);
    }
    stats.set(sym, { r, cnt, sum, sum2 });
  }

  const byT = new Map<number, Array<{ symbol: string; score: number }>>();
  for (const row of panel) {
    if (!Number.isFinite(row.score)) continue;
    let list = byT.get(row.t);
    if (!list) {
      list = [];
      byT.set(row.t, list);
    }
    list.push({ symbol: row.symbol, score: row.score });
  }

  const out: Array<{ t: number; x: number }> = [];
  for (const t of Array.from(byT.keys()).sort((a, b) => a - b)) {
    const g = indexOf(t);
    // Trailing bars g - 2 back to g - 1 - LOOKBACK: prefix range [lo, hi).
    const hi = g - 1;
    const lo = hi - PER_COIN_LOOKBACK_BARS;
    if (lo < 0) continue;
    let total = 0;
    let present = 0;
    let anyNonZero = false;
    for (const { symbol, score } of byT.get(t)!) {
      const s = stats.get(symbol);
      if (!s) continue;
      const ret = s.r[g];
      if (!Number.isFinite(ret)) continue;
      const n = s.cnt[hi] - s.cnt[lo];
      if (n < PER_COIN_MIN_BARS) continue;
      const mean = (s.sum[hi] - s.sum[lo]) / n;
      const variance = (s.sum2[hi] - s.sum2[lo]) / n - mean * mean;
      if (!(variance > 0)) continue;
      const u = Math.max(-1, Math.min(1, (ret - mean) / (PER_COIN_CLIP_SD * Math.sqrt(variance))));
      const z = Math.max(-1, Math.min(1, score / 100));
      if (z !== 0) anyNonZero = true;
      total += z * u;
      present++;
    }
    if (present < LAB_MIN_CROSS_SECTION || !anyNonZero) continue;
    out.push({ t, x: total / present });
  }
  return out;
}

/**
 * Infers the time step in ms between bars in the series.
 */
function inferStepMs(x: readonly { t: number; x: number }[]): number {
  if (x.length < 2) return 3_600_000;
  const diffs: number[] = [];
  for (let i = 1; i < Math.min(x.length, 200); i++) {
    const dt = x[i].t - x[i - 1].t;
    if (dt > 0) diffs.push(dt);
  }
  if (diffs.length === 0) return 3_600_000;
  diffs.sort((a, b) => a - b);
  return diffs[Math.floor(diffs.length / 2)];
}

/**
 * Block bootstrap power simulation through the production e-process with hurdle b = 0.
 * Scale multiplies the series mean: each draw is (x - mean) + scale * mean.
 */
export function blockBootstrapPower(
  x: readonly { t: number; x: number }[],
  opts: {
    scale: number;
    bars: number;
    runs: number;
    threshold: number;
    blockMs: number;
    seed: number;
  }
): {
  crossed: number;
  runs: number;
  medianBarsToCross: number | null;
} {
  if (x.length === 0 || opts.runs <= 0 || opts.bars <= 0) {
    return {
      crossed: 0,
      runs: opts.runs,
      medianBarsToCross: null,
    };
  }

  const n = x.length;
  const mean = x.reduce((s, row) => s + row.x, 0) / n;
  const stepMs = inferStepMs(x);
  const blockBars = Math.max(1, Math.round(opts.blockMs / (stepMs > 0 ? stepMs : 1)));
  const L = Math.max(1, Math.min(n, blockBars));

  const rng = createSeededRandom(opts.seed);
  let crossed = 0;
  const barsToCrossList: number[] = [];

  for (let r = 0; r < opts.runs; r++) {
    let state = initialEState();
    let crossedAtBar: number | null = null;
    let barsDrawn = 0;

    while (barsDrawn < opts.bars) {
      const start = Math.floor(rng() * n);
      for (let j = 0; j < L && barsDrawn < opts.bars; j++) {
        const idx = (start + j) % n;
        const rawX = x[idx].x;
        const adjustedX = (rawX - mean) + opts.scale * mean;
        barsDrawn++;

        const bar: LabBar = { barTime: barsDrawn, x: adjustedX, b: 0 };
        const step = stepEProcess(state, bar, { threshold: opts.threshold });
        state = step.state;
        if (crossedAtBar === null && state.crossedAt !== null) {
          crossedAtBar = barsDrawn;
        }
      }
    }

    if (crossedAtBar !== null) {
      crossed++;
      barsToCrossList.push(crossedAtBar);
    }
  }

  let medianBarsToCross: number | null = null;
  if (barsToCrossList.length > 0) {
    barsToCrossList.sort((a, b) => a - b);
    const mid = Math.floor(barsToCrossList.length / 2);
    medianBarsToCross =
      barsToCrossList.length % 2 === 1
        ? barsToCrossList[mid]
        : (barsToCrossList[mid - 1] + barsToCrossList[mid]) / 2;
  }

  return {
    crossed,
    runs: opts.runs,
    medianBarsToCross,
  };
}

export interface PowerArgs {
  panel: string;
  datasetDir: string;
  interval: string;
  delayMin: number;
  bars: number;
  runs: number;
  threshold: number;
  blockDays: number;
  seed: number;
  scales: number[];
  out: string;
  /** ranking: the lab-v1 coin-ranking metric. percoin: the per-coin statistic of spec 6.4b. */
  metric: 'ranking' | 'percoin';
}

function parseIntervalMs(raw: string): number {
  const match = /^(\d+)([mhd])$/.exec(raw);
  if (!match) {
    throw new Error(`Unsupported interval: ${raw}`);
  }
  const val = Number(match[1]);
  const unit = match[2];
  if (unit === 'm') return val * 60_000;
  if (unit === 'h') return val * 3_600_000;
  if (unit === 'd') return val * 86_400_000;
  throw new Error(`Unsupported interval: ${raw}`);
}

export function parseArgs(argv: string[]): PowerArgs {
  const flags = new Map<string, string>();
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) continue;
    const key = arg.slice(2);
    const value = argv[i + 1];
    if (value === undefined || value.startsWith('--')) {
      throw new Error(`Missing value for --${key}`);
    }
    flags.set(key, value);
    i++;
  }

  const panel = flags.get('panel');
  if (!panel) throw new Error('--panel is required');
  const datasetDir = flags.get('dataset-dir') ?? 'data/research';
  const interval = flags.get('interval') ?? '1h';
  const delayMin = flags.has('delay-min') ? Number(flags.get('delay-min')) : 10;
  const bars = flags.has('bars') ? Number(flags.get('bars')) : 17520;
  const runs = flags.has('runs') ? Number(flags.get('runs')) : 300;
  const threshold = flags.has('threshold') ? Number(flags.get('threshold')) : 400;
  const blockDays = flags.has('block-days') ? Number(flags.get('block-days')) : 1;
  const seed = flags.has('seed') ? Number(flags.get('seed')) : 13;
  const scalesRaw = flags.get('scales') ?? '1,0.5,0.25,0';
  const scales = scalesRaw.split(',').map((s) => Number(s.trim()));
  const out = flags.get('out');
  if (!out) throw new Error('--out is required');
  const metric = flags.get('metric') ?? 'ranking';
  if (metric !== 'ranking' && metric !== 'percoin') {
    throw new Error(`--metric must be ranking or percoin, got "${metric}"`);
  }

  return {
    panel,
    datasetDir,
    interval,
    delayMin,
    bars,
    runs,
    threshold,
    blockDays,
    seed,
    scales,
    out,
    metric,
  };
}

export async function runPowerSimulation(args: PowerArgs): Promise<void> {
  const panelBytes = readFileSync(args.panel);
  const panel = parseJsonlGz<PanelRow>(panelBytes);

  const symbols = Array.from(new Set(panel.map((r) => r.symbol))).sort();
  const perp5m = new Map<string, Map<number, number>>();

  for (const sym of symbols) {
    try {
      // The lockbox stays shut: the last bars before it simply have no priced window.
      const loaded = loadPerp(args.datasetDir, sym, '5m', 'klines', { allowLockbox: false });
      const openPrices = new Map<number, number>();
      for (const row of loaded.rows) {
        openPrices.set(row.t, row.o);
      }
      perp5m.set(sym, openPrices);
    } catch (e) {
      console.error(`[v9-power] warning: could not load 5m perp for ${sym}: ${e instanceof Error ? e.message : String(e)}`);
    }
  }

  const intervalMs = parseIntervalMs(args.interval);
  const delayMs = args.delayMin * 60_000;
  const blockMs = args.blockDays * 86_400_000;

  const xSeries =
    args.metric === 'percoin'
      ? perCoinXSeries(panel, perp5m, intervalMs, delayMs)
      : labXSeries(panel, perp5m, intervalMs, delayMs);

  const bars = xSeries.length;
  const mean = bars > 0 ? xSeries.reduce((s, r) => s + r.x, 0) / bars : 0;
  const sd = bars > 0 ? Math.sqrt(xSeries.reduce((s, r) => s + (r.x - mean) ** 2, 0) / bars) : 0;
  // A bar the lab could have graded: at least LAB_MIN_CROSS_SECTION scored coins with both
  // prices. Bars before the perp history starts are not "no bet" bars, they are unpriced.
  const pricedBars = pricedBarCount(panel, perp5m, intervalMs, delayMs);
  const shareOfBarsWithNoBet = pricedBars > 0 ? (pricedBars - bars) / pricedBars : 0;
  // --bars is calendar bars. Only the share that places a bet reaches the e-process.
  const betBars = Math.max(1, Math.round(args.bars * (1 - shareOfBarsWithNoBet)));

  const scalesRecord: Record<
    string,
    { scale: number; crossed: number; runs: number; medianBarsToCross: number | null }
  > = {};
  const resultsList: Array<{
    scale: number;
    crossed: number;
    runs: number;
    medianBarsToCross: number | null;
  }> = [];

  for (const scale of args.scales) {
    const res = blockBootstrapPower(xSeries, {
      scale,
      bars: betBars,
      runs: args.runs,
      threshold: args.threshold,
      blockMs,
      seed: args.seed,
    });
    const entry = { scale, ...res };
    scalesRecord[String(scale)] = entry;
    resultsList.push(entry);
  }

  const report = {
    args: {
      metric: args.metric,
      interval: args.interval,
      delayMin: args.delayMin,
      calendarBars: args.bars,
      runs: args.runs,
      threshold: args.threshold,
      blockDays: args.blockDays,
      seed: args.seed,
    },
    xSummary: {
      firstBar: bars > 0 ? xSeries[0].t : null,
      lastBar: bars > 0 ? xSeries[bars - 1].t : null,
      pricedBars,
      bars,
      mean,
      sd,
      shareOfBarsWithNoBet,
      shareOfBarsPositive: bars > 0 ? xSeries.filter((r) => r.x > 0).length / bars : 0,
    },
    betBarsSimulated: betBars,
    scales: scalesRecord,
    results: resultsList,
  };

  await mkdir(dirname(args.out), { recursive: true });
  writeFileSync(args.out, JSON.stringify(report, null, 2) + '\n', 'utf8');
  console.error(`[v9-power] wrote ${args.out}`);
}

async function main(): Promise<void> {
  const args = parseArgs(process.argv.slice(2));
  await runPowerSimulation(args);
}

if (require.main === module) {
  main().catch((e) => {
    console.error(e instanceof Error ? e.message : String(e));
    process.exit(1);
  });
}
