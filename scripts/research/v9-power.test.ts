import { describe, expect, it } from 'vitest';
import { createSeededRandom } from '@/lib/stats/seeded-random';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  blockBootstrapPower,
  labXSeries,
  parseArgs as parsePowerArgs,
  perCoinXSeries,
  PER_COIN_LOOKBACK_BARS,
  pricedBarCount,
  type PanelRow,
} from './v9-power';
import { parseArgs as parseFactorIcArgs, writePanel } from './factor-ic';
import type { FactorMatrix } from './factors';
import { parseJsonlGz } from './load-dataset';

describe('labXSeries', () => {
  const intervalMs = 3_600_000; // 1h
  const delayMs = 600_000; // 10m
  const t = 1_000_000_000;
  const T = t + intervalMs;
  const tOpen = T + delayMs; // T + 10m
  const tClose = T + delayMs + intervalMs; // T + 70m

  function buildPerp5m(
    coinCount: number,
    returnFn: (i: number) => number,
    extraPrices?: Record<string, Record<number, number>>
  ): Map<string, Map<number, number>> {
    const perp5m = new Map<string, Map<number, number>>();
    for (let i = 0; i < coinCount; i++) {
      const sym = `COIN_${i}`;
      const m = new Map<number, number>();
      const basePrice = 100;
      const ret = returnFn(i);
      m.set(tOpen, basePrice);
      m.set(tClose, basePrice * (1 + ret));
      if (extraPrices && extraPrices[sym]) {
        for (const [ts, p] of Object.entries(extraPrices[sym])) {
          m.set(Number(ts), p);
        }
      }
      perp5m.set(sym, m);
    }
    return perp5m;
  }

  it('ten coins with scores 1 to 10 and returns in the same order give x of about 0.9 or more', () => {
    const panel: PanelRow[] = [];
    for (let i = 0; i < 10; i++) {
      panel.push({ t, symbol: `COIN_${i}`, score: i + 1 });
    }
    const perp5m = buildPerp5m(10, (i) => 0.01 * (i + 1));
    const result = labXSeries(panel, perp5m, intervalMs, delayMs);

    expect(result).toHaveLength(1);
    expect(result[0].t).toBe(t);
    expect(result[0].x).toBeGreaterThanOrEqual(0.9);
  });

  it('reversed returns give the negative', () => {
    const panel: PanelRow[] = [];
    for (let i = 0; i < 10; i++) {
      panel.push({ t, symbol: `COIN_${i}`, score: i + 1 });
    }
    // Returns in reverse order: coin 0 gets highest return, coin 9 gets lowest return
    const perp5m = buildPerp5m(10, (i) => 0.01 * (10 - i));
    const result = labXSeries(panel, perp5m, intervalMs, delayMs);

    expect(result).toHaveLength(1);
    expect(result[0].t).toBe(t);
    expect(result[0].x).toBeLessThanOrEqual(-0.9);
  });

  it('seven coins give no row', () => {
    const panel: PanelRow[] = [];
    for (let i = 0; i < 7; i++) {
      panel.push({ t, symbol: `COIN_${i}`, score: i + 1 });
    }
    const perp5m = buildPerp5m(7, (i) => 0.01 * (i + 1));
    const result = labXSeries(panel, perp5m, intervalMs, delayMs);

    expect(result).toHaveLength(0);
  });

  it('all-equal scores give no row', () => {
    const panel: PanelRow[] = [];
    for (let i = 0; i < 10; i++) {
      panel.push({ t, symbol: `COIN_${i}`, score: 5 });
    }
    const perp5m = buildPerp5m(10, (i) => 0.01 * (i + 1));
    const result = labXSeries(panel, perp5m, intervalMs, delayMs);

    expect(result).toHaveLength(0);
  });

  it('the return window uses the opens at T + 10m and T + 70m (a price changed outside that window does not change x)', () => {
    const panel: PanelRow[] = [];
    for (let i = 0; i < 10; i++) {
      panel.push({ t, symbol: `COIN_${i}`, score: i + 1 });
    }
    const baselinePerp5m = buildPerp5m(10, (i) => 0.01 * (i + 1));
    const baseline = labXSeries(panel, baselinePerp5m, intervalMs, delayMs);

    // Add wildly different prices at T (close), T + 5m, T + 75m, etc.
    const extraPrices: Record<string, Record<number, number>> = {};
    for (let i = 0; i < 10; i++) {
      extraPrices[`COIN_${i}`] = {
        [T]: 500 * (i + 1),
        [T + 300_000]: 9999,
        [T + 4_500_000]: 12, // T + 75m
      };
    }
    const modifiedPerp5m = buildPerp5m(10, (i) => 0.01 * (i + 1), extraPrices);
    const withExtra = labXSeries(panel, modifiedPerp5m, intervalMs, delayMs);

    expect(withExtra).toHaveLength(1);
    expect(withExtra[0].x).toBeCloseTo(baseline[0].x, 8);
  });
});

describe('blockBootstrapPower', () => {
  const blockMs = 86_400_000; // 1 day
  const intervalMs = 3_600_000; // 1h

  function makeNoiseSeries(n: number, seed: number): Array<{ t: number; x: number }> {
    const rng = createSeededRandom(seed);
    const raw: number[] = [];
    let sum = 0;
    for (let i = 0; i < n; i++) {
      const val = (rng() - 0.5) * 0.2; // uniform in [-0.1, 0.1]
      raw.push(val);
      sum += val;
    }
    const mean = sum / n;
    return raw.map((v, i) => ({
      t: i * intervalMs,
      x: v - mean, // exact zero mean
    }));
  }

  it('a seeded zero-mean series with scale 0 crosses 400 in at most 2 of 300 runs', () => {
    const zeroMean = makeNoiseSeries(1000, 42);
    const result = blockBootstrapPower(zeroMean, {
      scale: 0,
      bars: 1000,
      runs: 300,
      threshold: 400,
      blockMs,
      seed: 13,
    });

    expect(result.runs).toBe(300);
    expect(result.crossed).toBeLessThanOrEqual(2);
  });

  it('the same noise plus mean 0.05 at scale 1 crosses in at least 290 of 300', () => {
    const zeroMean = makeNoiseSeries(1000, 42);
    const posMean = zeroMean.map((row) => ({
      t: row.t,
      x: row.x + 0.05,
    }));
    const result = blockBootstrapPower(posMean, {
      scale: 1,
      bars: 1000,
      runs: 300,
      threshold: 400,
      blockMs,
      seed: 13,
    });

    expect(result.runs).toBe(300);
    expect(result.crossed).toBeGreaterThanOrEqual(290);
    expect(result.medianBarsToCross).not.toBeNull();
  });

  it('fixed seed gives identical output twice', () => {
    const series = makeNoiseSeries(500, 101);
    const opts = {
      scale: 0,
      bars: 500,
      runs: 50,
      threshold: 400,
      blockMs,
      seed: 777,
    };
    const resA = blockBootstrapPower(series, opts);
    const resB = blockBootstrapPower(series, opts);

    expect(resA).toEqual(resB);
  });
});

describe('pricedBarCount', () => {
  const intervalMs = 3_600_000;
  const delayMs = 600_000;

  function prices(coins: number, ts: number[]): Map<string, Map<number, number>> {
    const out = new Map<string, Map<number, number>>();
    for (let i = 0; i < coins; i++) {
      const m = new Map<number, number>();
      for (const t of ts) {
        m.set(t + intervalMs + delayMs, 100);
        m.set(t + 2 * intervalMs + delayMs, 101 + i);
      }
      out.set(`COIN_${i}`, m);
    }
    return out;
  }

  it('counts a bar where every score ties as priced, so the gap to labXSeries is the no-bet bars', () => {
    const tied = 1_000_000_000;
    const ranked = tied + intervalMs;
    const unpriced = ranked + intervalMs;
    const panel: PanelRow[] = [];
    for (let i = 0; i < 10; i++) {
      panel.push({ t: tied, symbol: `COIN_${i}`, score: 0 });
      panel.push({ t: ranked, symbol: `COIN_${i}`, score: i });
      panel.push({ t: unpriced, symbol: `COIN_${i}`, score: i });
    }
    const perp = prices(10, [tied, ranked]);
    expect(pricedBarCount(panel, perp, intervalMs, delayMs)).toBe(2);
    expect(labXSeries(panel, perp, intervalMs, delayMs)).toHaveLength(1);
  });

  it('does not count a bar with fewer than eight priced coins', () => {
    const t = 1_000_000_000;
    const panel: PanelRow[] = Array.from({ length: 10 }, (_, i) => ({ t, symbol: `COIN_${i}`, score: i }));
    expect(pricedBarCount(panel, prices(7, [t]), intervalMs, delayMs)).toBe(0);
  });
});

describe('writePanel', () => {
  const matrix = (values: number[]): FactorMatrix => ({
    names: ['v9.dir.all'],
    categories: ['v9'],
    values: [Float64Array.from(values)],
    warmupBars: 0,
    timestamps: [1000, 2000, 3000],
    closes: [1, 1, 1],
    perpCloses: [1, 1, 1],
  });

  it('writes finite scores only, sorted by bar then symbol, and no return', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'v9-panel-'));
    const out = join(dir, 'panel.jsonl.gz');
    const n = await writePanel(out, ['v9.dir.all'], [
      { symbol: 'ETHUSDT', matrix: matrix([5, Number.NaN, -3]) },
      { symbol: 'BTCUSDT', matrix: matrix([1, 2, Number.NaN]) },
    ]);
    expect(n).toBe(4);
    const rows = parseJsonlGz<PanelRow>(readFileSync(out));
    expect(rows).toEqual([
      { t: 1000, symbol: 'BTCUSDT', score: 1 },
      { t: 1000, symbol: 'ETHUSDT', score: 5 },
      { t: 2000, symbol: 'BTCUSDT', score: 2 },
      { t: 3000, symbol: 'ETHUSDT', score: -3 },
    ]);
  });

  it('refuses anything but exactly one factor, and a factor no matrix holds', async () => {
    const data = [{ symbol: 'BTCUSDT', matrix: matrix([1, 2, 3]) }];
    await expect(writePanel('/tmp/unused.gz', undefined, data)).rejects.toThrow('exactly one factor');
    await expect(writePanel('/tmp/unused.gz', ['a', 'b'], data)).rejects.toThrow('exactly one factor');
    await expect(writePanel('/tmp/unused.gz', ['v9.missing'], data)).rejects.toThrow('is in no symbol');
  });

  it('parseArgs rejects --panel-out without exactly one factor', () => {
    expect(() => parseFactorIcArgs(['--interval', '1h', '--panel-out', 'p.gz'])).toThrow('exactly one factor');
    expect(() => parseFactorIcArgs(['--interval', '1h', '--panel-out', 'p.gz', '--factors', 'a,b'])).toThrow('exactly one factor');
    expect(parseFactorIcArgs(['--interval', '1h', '--panel-out', 'p.gz', '--factors', 'v9.dir.all']).panelOut).toBe('p.gz');
  });
});

describe('perCoinXSeries', () => {
  const H = 3_600_000;
  const delayMs = 600_000;
  const t = 2_000 * H; // the scored bar opens here and closes at T = t + H

  /** Ten coins on an hourly grid. Every bar before the scored one alternates +1% and -1%. */
  function build(opts: { last?: number; override?: Record<number, number>; coins?: number; history?: number }) {
    const coins = opts.coins ?? 10;
    const history = opts.history ?? PER_COIN_LOOKBACK_BARS + 5;
    const perp = new Map<string, Map<number, number>>();
    for (let c = 0; c < coins; c++) {
      const m = new Map<number, number>();
      // Consecutive windows share their boundary price, so the prices form one path.
      let price = 100;
      for (let k = history; k >= 0; k--) {
        const open = t - k * H; // bar open
        const T = open + H;
        const ret = k === 0 ? (opts.last ?? 0.03) : (opts.override?.[k] ?? (k % 2 === 0 ? 0.01 : -0.01));
        m.set(T + delayMs, price);
        price *= 1 + ret;
        m.set(T + delayMs + H, price);
      }
      perp.set(`COIN_${c}`, m);
    }
    return perp;
  }
  const panelAt = (score: number, coins = 10): PanelRow[] =>
    Array.from({ length: coins }, (_, c) => ({ t, symbol: `COIN_${c}`, score }));

  it('is +1 when every coin is fully long and the return is three trailing SDs up', () => {
    // Trailing returns are +-1%: mean 0, SD 1%. A +3% return is exactly 3 SDs, so u = 1.
    const out = perCoinXSeries(panelAt(100), build({}), H, delayMs);
    expect(out).toHaveLength(1);
    expect(out[0].t).toBe(t);
    expect(out[0].x).toBeCloseTo(1, 6);
  });

  it('scales with the score and flips with its sign', () => {
    expect(perCoinXSeries(panelAt(-50), build({}), H, delayMs)[0].x).toBeCloseTo(-0.5, 6);
    expect(perCoinXSeries(panelAt(50), build({ last: 0.015 }), H, delayMs)[0].x).toBeCloseTo(0.25, 6);
  });

  it('cuts the standardised return at one, so an extreme bar cannot dominate', () => {
    expect(perCoinXSeries(panelAt(100), build({ last: 0.5 }), H, delayMs)[0].x).toBeCloseTo(1, 6);
    expect(perCoinXSeries(panelAt(100), build({ last: -0.5 }), H, delayMs)[0].x).toBeCloseTo(-1, 6);
  });

  it('reads no window that is still open at T: the bar one hour back is never in the scale', () => {
    const base = perCoinXSeries(panelAt(100), build({ last: 0.015 }), H, delayMs)[0].x;
    // k = 1 is the bar closing at T - 1h. Its window ends at T + 10m, after T, so it must be ignored.
    const k1 = perCoinXSeries(panelAt(100), build({ last: 0.015, override: { 1: 0.9 } }), H, delayMs)[0].x;
    expect(k1).toBe(base);
    // k = 2 closes at T - 2h and its window ended at T - 50m: it is in the scale.
    const k2 = perCoinXSeries(panelAt(100), build({ last: 0.015, override: { 2: 0.9 } }), H, delayMs)[0].x;
    expect(k2).not.toBe(base);
  });

  it('yields no row with too little history, fewer than eight coins, or every score zero', () => {
    expect(perCoinXSeries(panelAt(100), build({ history: 300 }), H, delayMs)).toHaveLength(0);
    expect(perCoinXSeries(panelAt(100, 7), build({ coins: 7 }), H, delayMs)).toHaveLength(0);
    expect(perCoinXSeries(panelAt(0), build({}), H, delayMs)).toHaveLength(0);
  });

  it('parseArgs accepts the two metrics and rejects others', () => {
    expect(parsePowerArgs(['--panel', 'p', '--out', 'o']).metric).toBe('ranking');
    expect(parsePowerArgs(['--panel', 'p', '--out', 'o', '--metric', 'percoin']).metric).toBe('percoin');
    expect(() => parsePowerArgs(['--panel', 'p', '--out', 'o', '--metric', 'x'])).toThrow('ranking or percoin');
  });
});
