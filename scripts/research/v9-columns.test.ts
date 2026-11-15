// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { trendStateAt, appendV9Columns, V9_COLUMN_CATEGORY } from './v9-columns';
import { v9Direction } from '@/lib/signals/v9/direction';
import type { FactorMatrix } from './factors';
import type { RegimeBar } from '@/lib/costs/volatility-regime';

describe('v9-columns', () => {
  describe('trendStateAt', () => {
    it('returns up when all three are positive', () => {
      expect(trendStateAt(50, 50, 70)).toBe('up');
    });

    it('returns down when all three are negative', () => {
      expect(trendStateAt(-50, -50, -70)).toBe('down');
    });

    it('returns cons when signs differ or zero is present without NaN', () => {
      expect(trendStateAt(0, 50, 70)).toBe('cons');
      expect(trendStateAt(50, -50, 70)).toBe('cons');
    });

    it('returns null when any argument is NaN', () => {
      expect(trendStateAt(NaN, 50, 70)).toBe(null);
      expect(trendStateAt(50, NaN, 70)).toBe(null);
      expect(trendStateAt(50, 50, NaN)).toBe(null);
    });
  });

  describe('appendV9Columns', () => {
    function makeMatrix(opts: {
      n?: number;
      warmupBars?: number;
      timestamps?: number[];
      sigRsi?: number[];
      sigStochRsi?: number[];
      sigWilliamsR?: number[];
      sigBollinger?: number[];
      catTrend?: number[];
      sigHtfEmaCross?: number[];
      sigHtfSmaTrend?: number[];
      sigHtfSuperTrend?: number[];
    }): FactorMatrix {
      const n = opts.n ?? 10;
      const warmupBars = opts.warmupBars ?? 2;
      const timestamps = opts.timestamps ?? Array.from({ length: n }, (_, i) => 1700000000000 + i * 3600000);

      const names: string[] = [];
      const categories: string[] = [];
      const values: Float64Array[] = [];

      function addCol(name: string, cat: string, arr?: number[]) {
        names.push(name);
        categories.push(cat);
        const data = new Float64Array(n);
        for (let i = 0; i < n; i++) {
          data[i] = arr ? arr[i] : NaN;
        }
        values.push(data);
      }

      addCol('cat.trend', 'trend', opts.catTrend);
      addCol('sig.RSI', 'momentum', opts.sigRsi);
      addCol('sig.StochRSI', 'momentum', opts.sigStochRsi);
      addCol('sig.Williams %R', 'momentum', opts.sigWilliamsR);
      addCol('sig.Bollinger', 'volatility', opts.sigBollinger);
      if (opts.sigHtfEmaCross) addCol('sig.HTF EMA Cross', 'htf', opts.sigHtfEmaCross);
      if (opts.sigHtfSmaTrend) addCol('sig.HTF SMA Trend', 'htf', opts.sigHtfSmaTrend);
      if (opts.sigHtfSuperTrend) addCol('sig.HTF SuperTrend', 'htf', opts.sigHtfSuperTrend);

      return {
        names,
        categories,
        values,
        warmupBars,
        timestamps,
        closes: new Array(n).fill(100),
        perpCloses: new Array(n).fill(100),
      };
    }

    it('v9.dir.all equals v9Direction for a bar with sig.RSI 60, others 0, at 1h (45)', () => {
      // 1h: day_trading style. RSI: 60 (bullish 60), others 0 (neutral).
      // oscillators score = 60 (count=1 directional, validCount=3).
      // bands: Bollinger is 0 (neutral, validCount=1, directionalCount=0 -> score 0).
      // weights: osc 0.255, bands 0.085 -> (0.255*60 + 0.085*0)/(0.255+0.085) = 45.
      const mat = makeMatrix({
        n: 5,
        warmupBars: 1,
        sigRsi: [0, 60, 60, 60, 60],
        sigStochRsi: [0, 0, 0, 0, 0],
        sigWilliamsR: [0, 0, 0, 0, 0],
        sigBollinger: [0, 0, 0, 0, 0],
      });

      appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat }], { interval: '1h', btcHourBars: null });

      const dirIdx = mat.names.indexOf('v9.dir.all');
      expect(dirIdx).toBeGreaterThan(-1);
      expect(mat.categories[dirIdx]).toBe(V9_COLUMN_CATEGORY);
      expect(Number.isNaN(mat.values[dirIdx][0])).toBe(true); // before warmup
      expect(mat.values[dirIdx][1]).toBe(45);
    });

    it('the three trend masks partition the non-NaN bars of v9.dir.all whose state is known', () => {
      // Bar 1: up (50, 50, 70)
      // Bar 2: down (-50, -50, -70)
      // Bar 3: cons (0, 50, 70)
      // Bar 4: unknown/null (NaN, 50, 70)
      const mat = makeMatrix({
        n: 5,
        warmupBars: 1,
        sigRsi: [0, 60, 60, 60, 60],
        sigStochRsi: [0, 0, 0, 0, 0],
        sigWilliamsR: [0, 0, 0, 0, 0],
        sigBollinger: [0, 0, 0, 0, 0],
        sigHtfEmaCross: [NaN, 50, -50, 0, NaN],
        sigHtfSmaTrend: [NaN, 50, -50, 50, 50],
        sigHtfSuperTrend: [NaN, 70, -70, 70, 70],
      });

      appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat }], { interval: '1h', btcHourBars: null });

      const dirAll = mat.values[mat.names.indexOf('v9.dir.all')];
      const dirUp = mat.values[mat.names.indexOf('v9.dir.up')];
      const dirDown = mat.values[mat.names.indexOf('v9.dir.down')];
      const dirCons = mat.values[mat.names.indexOf('v9.dir.cons')];

      // Bar 1 (up)
      expect(dirUp[1]).toBe(dirAll[1]);
      expect(Number.isNaN(dirDown[1])).toBe(true);
      expect(Number.isNaN(dirCons[1])).toBe(true);

      // Bar 2 (down)
      expect(Number.isNaN(dirUp[2])).toBe(true);
      expect(dirDown[2]).toBe(dirAll[2]);
      expect(Number.isNaN(dirCons[2])).toBe(true);

      // Bar 3 (cons)
      expect(Number.isNaN(dirUp[3])).toBe(true);
      expect(Number.isNaN(dirDown[3])).toBe(true);
      expect(dirCons[3]).toBe(dirAll[3]);

      // Bar 4 (null state)
      expect(Number.isNaN(dirUp[4])).toBe(true);
      expect(Number.isNaN(dirDown[4])).toBe(true);
      expect(Number.isNaN(dirCons[4])).toBe(true);
    });

    it('btcUp on an ETH matrix follows BTC row matched by timestamp, NaN where BTC has no bar', () => {
      const btcMat = makeMatrix({
        n: 5,
        warmupBars: 1,
        timestamps: [1000, 2000, 3000, 4000, 5000],
        sigHtfEmaCross: [0, 50, -50, 50, 50],
        sigHtfSmaTrend: [0, 50, -50, 50, 50],
        sigHtfSuperTrend: [0, 50, -50, 50, 50],
        sigRsi: [0, 0, 0, 0, 0],
      });

      const ethMat = makeMatrix({
        n: 5,
        warmupBars: 1,
        // ETH has timestamps 2000, 3000, 4000, 5000, 6000 (6000 has no BTC bar)
        timestamps: [2000, 3000, 4000, 5000, 6000],
        sigRsi: [10, 20, 30, 40, 50],
        sigStochRsi: [0, 0, 0, 0, 0],
        sigWilliamsR: [0, 0, 0, 0, 0],
        sigBollinger: [0, 0, 0, 0, 0],
      });

      appendV9Columns(
        [
          { symbol: 'BTCUSDT', matrix: btcMat },
          { symbol: 'ETHUSDT', matrix: ethMat },
        ],
        { interval: '1h', btcHourBars: null }
      );

      const ethDirAll = ethMat.values[ethMat.names.indexOf('v9.dir.all')];
      const ethBtcUp = ethMat.values[ethMat.names.indexOf('v9.dir.btcUp')];
      const ethBtcDown = ethMat.values[ethMat.names.indexOf('v9.dir.btcDown')];

      // ethMat bar 0 is warmup -> NaN
      expect(Number.isNaN(ethBtcUp[0])).toBe(true);

      // ethMat bar 1: t=3000 -> BTC was down
      expect(Number.isNaN(ethBtcUp[1])).toBe(true);
      expect(ethBtcDown[1]).toBe(ethDirAll[1]);

      // ethMat bar 2: t=4000 -> BTC was up
      expect(ethBtcUp[2]).toBe(ethDirAll[2]);
      expect(Number.isNaN(ethBtcDown[2])).toBe(true);

      // ethMat bar 4: t=6000 -> BTC has no bar -> NaN
      expect(Number.isNaN(ethBtcUp[4])).toBe(true);
      expect(Number.isNaN(ethBtcDown[4])).toBe(true);
    });

    it('session columns are all NaN at 4h', () => {
      const mat = makeMatrix({
        n: 5,
        warmupBars: 1,
        sigRsi: [50, 50, 50, 50, 50],
      });

      appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat }], { interval: '4h', btcHourBars: null });

      const sessCols = [
        'v9.dir.sessTokyo',
        'v9.dir.sessLondon',
        'v9.dir.sessOverlap',
        'v9.dir.sessNewYork',
        'v9.dir.sessOff',
        'v9.trend.sessTokyo',
        'v9.trend.sessLondon',
        'v9.trend.sessOverlap',
        'v9.trend.sessNewYork',
        'v9.trend.sessOff',
      ];

      for (const col of sessCols) {
        const idx = mat.names.indexOf(col);
        expect(idx).toBeGreaterThan(-1);
        for (let i = 0; i < mat.values[idx].length; i++) {
          expect(Number.isNaN(mat.values[idx][i])).toBe(true);
        }
      }
    });

    it('existing names and values are unchanged after the call', () => {
      const mat = makeMatrix({
        n: 5,
        warmupBars: 1,
        sigRsi: [10, 20, 30, 40, 50],
        catTrend: [1, 2, 3, 4, 5],
      });

      const initialNames = [...mat.names];
      const initialCats = [...mat.categories];
      const initialValues = mat.values.map((v) => Array.from(v));

      appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat }], { interval: '1h', btcHourBars: null });

      for (let i = 0; i < initialNames.length; i++) {
        expect(mat.names[i]).toBe(initialNames[i]);
        expect(mat.categories[i]).toBe(initialCats[i]);
        expect(Array.from(mat.values[i])).toEqual(initialValues[i]);
      }
    });

    it('a matrix lacking a sig.HTF * column gets NaN trend masks, not a throw', () => {
      const mat = makeMatrix({
        n: 5,
        warmupBars: 1,
        sigRsi: [10, 20, 30, 40, 50],
        // no sig.HTF * columns added
      });

      expect(() => {
        appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat }], { interval: '1h', btcHourBars: null });
      }).not.toThrow();

      const upIdx = mat.names.indexOf('v9.dir.up');
      expect(upIdx).toBeGreaterThan(-1);
      for (let i = 0; i < mat.values[upIdx].length; i++) {
        expect(Number.isNaN(mat.values[upIdx][i])).toBe(true);
      }
    });

    it('splits by the volatility state of the last complete UTC day, from traded hourly bars', () => {
      const HOUR = 3_600_000;
      const DAY = 24 * HOUR;
      const day0 = Date.UTC(2026, 0, 1);
      // 100 quiet days, then day 100 is violent, then day 101 is quiet again.
      const bars: RegimeBar[] = [];
      for (let d = 0; d < 102; d++) {
        const move = d === 100 ? 0.05 : 0.001 * (1 + (d % 7) / 10);
        for (let h = 0; h < 24; h++) {
          const open = 100;
          const close = open * (1 + (h % 2 === 0 ? move : -move));
          bars.push({ openTime: day0 + d * DAY + h * HOUR, open, close, quoteVolume: 1 });
        }
      }
      // 1h bars: one closing during day 101 (last complete day 100, high), one during day 102 (last complete day 101, normal).
      const tHigh = day0 + 101 * DAY + 5 * HOUR;
      const tNormal = day0 + 102 * DAY + 5 * HOUR;
      const mat = makeMatrix({
        n: 3,
        warmupBars: 1,
        timestamps: [tHigh - 2 * HOUR, tHigh - HOUR, tNormal - HOUR],
        sigRsi: [10, 20, 30],
      });
      appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat }], { interval: '1h', btcHourBars: bars });

      const all = mat.values[mat.names.indexOf('v9.dir.all')];
      const high = mat.values[mat.names.indexOf('v9.dir.volHigh')];
      const normal = mat.values[mat.names.indexOf('v9.dir.volNormal')];
      expect(high[1]).toBe(all[1]);
      expect(Number.isNaN(normal[1])).toBe(true);
      expect(normal[2]).toBe(all[2]);
      expect(Number.isNaN(high[2])).toBe(true);

      // Hours with no traded volume are missing hours: the state is unknown, both masks are NaN.
      const dead = bars.map((b) => ({ ...b, quoteVolume: 0 }));
      const mat2 = makeMatrix({ n: 3, warmupBars: 1, timestamps: mat.timestamps.slice(), sigRsi: [10, 20, 30] });
      appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat2 }], { interval: '1h', btcHourBars: dead });
      for (const name of ['v9.dir.volHigh', 'v9.dir.volNormal']) {
        expect(Array.from(mat2.values[mat2.names.indexOf(name)]).every(Number.isNaN)).toBe(true);
      }
    });

    it('fills exactly one session mask per bar at 1h, by the bar close', () => {
      const HOUR = 3_600_000;
      // Bars opening 2026-01-15 13:00Z and 14:00Z close at 14:00Z (london) and 15:00Z (overlap).
      const t0 = Date.UTC(2026, 0, 15, 12);
      const mat = makeMatrix({
        n: 3,
        warmupBars: 1,
        timestamps: [t0, t0 + HOUR, t0 + 2 * HOUR],
        sigRsi: [10, 20, 30],
      });
      appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat }], { interval: '1h', btcHourBars: null });
      const col = (name: string) => mat.values[mat.names.indexOf(name)];
      const all = col('v9.dir.all');
      expect(col('v9.dir.sessLondon')[1]).toBe(all[1]);
      expect(col('v9.dir.sessOverlap')[2]).toBe(all[2]);
      const sess = ['sessTokyo', 'sessLondon', 'sessOverlap', 'sessNewYork', 'sessOff'];
      for (const bar of [1, 2]) {
        expect(sess.filter((s) => !Number.isNaN(col(`v9.dir.${s}`)[bar]))).toHaveLength(1);
      }
    });

    it('appends the 28 columns in the planned order with the v9 category', () => {
      const mat = makeMatrix({ n: 3, warmupBars: 1, sigRsi: [10, 20, 30] });
      const before = mat.names.length;
      appendV9Columns([{ symbol: 'BTCUSDT', matrix: mat }], { interval: '1h', btcHourBars: null });
      const states = [
        'up', 'down', 'cons', 'btcUp', 'btcDown', 'btcCons', 'volHigh', 'volNormal',
        'sessTokyo', 'sessLondon', 'sessOverlap', 'sessNewYork', 'sessOff',
      ];
      expect(mat.names.slice(before)).toEqual([
        'v9.dir.all',
        'v9.trend.all',
        ...states.map((s) => `v9.dir.${s}`),
        ...states.map((s) => `v9.trend.${s}`),
      ]);
      expect(mat.categories.slice(before).every((c) => c === V9_COLUMN_CATEGORY)).toBe(true);
    });
  });
});
