/**
 * v9 research columns: the v9 reversal-family direction (src/lib/signals/v9/direction.ts)
 * and v8's trend category, each split by market state, appended to the factor matrices
 * that factor-ic.ts measures. Only under --v9-columns: without the flag a report is unchanged.
 *
 * States, all known at the bar's close:
 * - trend state: the three higher-timeframe readings the scorer stores (HTF EMA Cross,
 *   HTF SMA Trend, HTF SuperTrend). All bullish is "up", all bearish is "down", anything
 *   else is "cons". Per coin (`up`, `down`, `cons`) and BTC's state for every coin
 *   (`btcUp`, `btcDown`, `btcCons`).
 * - volatility state: the product's rule (src/lib/costs/volatility-regime.ts) on BTC's
 *   hourly perp bars, `volHigh` and `volNormal`.
 * - session: getLocalSession on the bar close, at 5m, 15m and 1h only.
 *
 * RESULT, 2026-11-15. One historical run, declared before it ran (design record, kept
 * outside git: .superpowers/sdd/v9/spec.md sections 6.3 to 6.5). In-sample, before
 * costs, forward return one bar ahead measured from one bar after the signal, dataset
 * e84cd66dbe01 with the lockbox shut, image crypto-ops:v9-39645c13 on the VPS, reports
 * under ~/lighter-track/horizon-e1/out/v9/reports/. Charged 13 trials (the v9 score, and
 * 3 state splits x 2 scores x 2 judged timeframes), plus 1 for the per-coin statistic
 * of v9-power.ts.
 *
 * Control: composite, every cat.* and every sig.* cell equals the v8 measurement of
 * 2026-11-14 at 5m (162 cells), 15m (168) and 1h (168). At 4h the run with and without
 * --v9-columns is identical, and both differ from that measurement by 25 rows at the
 * start of the history (largest change in a cell 0.0003), because code merged after the
 * archived v8 image changed the load path.
 *
 * (a) The v9 direction, correlation with the next bar's return (t), then the three
 * equal calendar thirds of the timeframe's history:
 *
 *   tf    per coin, pooled      thirds 1, 2, 3              coin ranking        thirds 1, 2, 3
 *   5m    +0.0221 (19.5)        not run                     not run             not run
 *   15m   +0.0110 ( 6.2)        not run                     +0.0030 ( 1.4)      not run
 *   1h    +0.0144 ( 9.2)        +0.0216  +0.0123  +0.0083   +0.0071 ( 4.1)      +0.0138  +0.0054  +0.0024
 *   4h    +0.0165 ( 6.4)        +0.0125  +0.0186  +0.0159   -0.0030 (-1.0)      -0.0207  +0.0042  +0.0050
 *
 * v8's trend category on the same bars: 5m -0.0266 (-23.3), 15m -0.0116 (-6.4),
 * 1h -0.0165 (-10.4), 4h +0.0011 (0.4) per coin. 1h coin ranking -0.0101 (-5.7).
 *
 * Reading: the reversal family leans the right way per coin at every timeframe, mostly
 * as a market-wide effect (the coins bounce together). It is weak as a ranking of the
 * ten coins and has faded at 1h. The trend category leans the wrong way below 4h.
 *
 * (b) The state test. Rules fixed before the run, applied at 1h and 4h on both axes:
 * SWITCHED when two states have opposite signs in all three thirds and each has a
 * full-history |t| of at least 3. GATED when the signs agree, one state is at least
 * twice the other in all three thirds, and the weaker state's full-history |t| is
 * under 2. NO RULE WAS MET on either axis at either timeframe, so state stays a
 * displayed reading and switches nothing. Per coin, full history:
 *
 *   1h direction   up +0.0128 (4.2)   down +0.0198 (7.6)   cons +0.0103 (4.0)
 *                  volHigh +0.0205 (5.6)   volNormal +0.0119 (6.4)
 *                  Tokyo +0.0132   London +0.0087   overlap -0.0045 (-0.7)
 *                  New York +0.0134   off hours +0.0216 (8.7)
 *   4h direction   up +0.0108 (2.1)   down +0.0240 (5.2)   cons +0.0148 (3.4)
 *                  volHigh +0.0439 (6.0)   volNormal +0.0092 (2.5)
 *   4h trend       btcUp +0.0120 (2.7)   btcDown -0.0212 (-4.1)   btcCons -0.0084 (-1.9)
 *
 * Size differences that are NOT rules: at 4h the direction reads about five times
 * larger in the high-volatility state in both thirds that have volatility data (the
 * normal state's t is 2.5, not under 2). The 4h trend category has opposite signs when
 * BTC trends up or down in thirds 1 and 3 but not in third 2, and one t is under 3.
 * Acting on either would be choosing a rule after seeing the data.
 *
 * (c) Power of a forward test at 1h (v9-power.ts, the lab's own window and e-process,
 * threshold 400, 24 months, 300 runs, 1-day blocks): the coin-ranking metric has mean X
 * +0.0053 on SD 0.361 and crosses in 7 runs. The per-coin statistic has mean X +0.0005
 * on SD 0.0846 and crosses in 1 run. With the mean removed, 1 and 0 runs cross. No
 * forward slot is registered on these numbers.
 */
import { v9Direction, type V9Component, type V9Reading } from '@/lib/signals/v9/direction';
import { getLocalSession } from '@/lib/market-sessions';
import { volatilityRegime, type RegimeBar } from '@/lib/costs/volatility-regime';
import { styleForInterval, type FactorMatrix } from './factors';
import { intervalToMs } from '@/lib/intervals';

export const V9_COLUMN_CATEGORY = 'v9';

export type TrendState = 'up' | 'down' | 'cons' | null;

/**
 * Trend state from the three higher-timeframe readings:
 * all > 0 up, all < 0 down, any NaN null, else cons.
 */
export function trendStateAt(ema: number, sma: number, superTrend: number): TrendState {
  if (Number.isNaN(ema) || Number.isNaN(sma) || Number.isNaN(superTrend)) {
    return null;
  }
  if (ema > 0 && sma > 0 && superTrend > 0) {
    return 'up';
  }
  if (ema < 0 && sma < 0 && superTrend < 0) {
    return 'down';
  }
  return 'cons';
}

export interface V9ColumnContext {
  interval: string;
  btcHourBars: readonly RegimeBar[] | null;
}

const DAY_MS = 86_400_000;

function rebuildV9Direction(
  rsiVal: number,
  stochRsiVal: number,
  williamsVal: number,
  bollingerVal: number,
  style: string,
  interval: string
): number {
  function toReading(name: string, val: number): V9Reading | null {
    if (Number.isNaN(val)) return null;
    let direction: 'bullish' | 'bearish' | 'neutral';
    let strength: number;
    if (val > 0) {
      direction = 'bullish';
      strength = val;
    } else if (val < 0) {
      direction = 'bearish';
      strength = Math.abs(val);
    } else {
      direction = 'neutral';
      strength = 0;
    }
    return { name, direction, strength };
  }

  const rsi = toReading('RSI', rsiVal);
  const stochRsi = toReading('StochRSI', stochRsiVal);
  const williams = toReading('Williams %R', williamsVal);
  const bollinger = toReading('Bollinger', bollingerVal);

  const momentumReadings: V9Reading[] = [];
  if (rsi) momentumReadings.push(rsi);
  if (stochRsi) momentumReadings.push(stochRsi);
  if (williams) momentumReadings.push(williams);

  const volatilityReadings: V9Reading[] = [];
  if (bollinger) volatilityReadings.push(bollinger);

  const components: V9Component[] = [
    { category: 'momentum', signals: momentumReadings },
    { category: 'volatility', signals: volatilityReadings },
  ];

  const dir = v9Direction(components, style, interval);
  return dir ?? NaN;
}

/**
 * Appends v9 columns to every symbol's factor matrix.
 * Mutates each matrix: pushes names, categories, values.
 */
export function appendV9Columns(
  loaded: ReadonlyArray<{ symbol: string; matrix: FactorMatrix }>,
  ctx: V9ColumnContext
): void {
  const { interval, btcHourBars } = ctx;
  const style = styleForInterval(interval);
  const stepMs = intervalToMs(interval);

  // Cache regime evaluations by UTC day start (epoch ms)
  const regimeCache = new Map<number, boolean | null>();

  function getRegimeHigh(barCloseMs: number): boolean | null {
    if (!btcHourBars || btcHourBars.length === 0) return null;
    const dayStart = Math.floor(barCloseMs / DAY_MS) * DAY_MS;
    if (regimeCache.has(dayStart)) {
      return regimeCache.get(dayStart)!;
    }
    const reg = volatilityRegime(btcHourBars, barCloseMs);
    const isHigh = reg ? reg.high : null;
    regimeCache.set(dayStart, isHigh);
    return isHigh;
  }

  // Pre-compute BTC trend state by timestamp
  const btcItem = loaded.find((item) => item.symbol === 'BTCUSDT');
  const btcTrendByTimestamp = new Map<number, TrendState>();

  if (btcItem) {
    const { matrix } = btcItem;
    const emaIdx = matrix.names.indexOf('sig.HTF EMA Cross');
    const smaIdx = matrix.names.indexOf('sig.HTF SMA Trend');
    const stIdx = matrix.names.indexOf('sig.HTF SuperTrend');

    if (emaIdx !== -1 && smaIdx !== -1 && stIdx !== -1) {
      const emaArr = matrix.values[emaIdx];
      const smaArr = matrix.values[smaIdx];
      const stArr = matrix.values[stIdx];
      for (let i = 0; i < matrix.timestamps.length; i++) {
        const state = trendStateAt(emaArr[i], smaArr[i], stArr[i]);
        btcTrendByTimestamp.set(matrix.timestamps[i], state);
      }
    }
  }

  for (const { matrix } of loaded) {
    const n = matrix.timestamps.length;
    const warmupBars = matrix.warmupBars;

    const rsiIdx = matrix.names.indexOf('sig.RSI');
    const stochRsiIdx = matrix.names.indexOf('sig.StochRSI');
    const williamsIdx = matrix.names.indexOf('sig.Williams %R');
    const bollingerIdx = matrix.names.indexOf('sig.Bollinger');
    const catTrendIdx = matrix.names.indexOf('cat.trend');

    const emaIdx = matrix.names.indexOf('sig.HTF EMA Cross');
    const smaIdx = matrix.names.indexOf('sig.HTF SMA Trend');
    const stIdx = matrix.names.indexOf('sig.HTF SuperTrend');

    // 1. Compute base scores: dir.all and trend.all
    const dirAll = new Float64Array(n).fill(NaN);
    const trendAll = new Float64Array(n).fill(NaN);

    for (let bar = warmupBars; bar < n; bar++) {
      const rsiVal = rsiIdx !== -1 ? matrix.values[rsiIdx][bar] : NaN;
      const stochRsiVal = stochRsiIdx !== -1 ? matrix.values[stochRsiIdx][bar] : NaN;
      const williamsVal = williamsIdx !== -1 ? matrix.values[williamsIdx][bar] : NaN;
      const bollingerVal = bollingerIdx !== -1 ? matrix.values[bollingerIdx][bar] : NaN;

      dirAll[bar] = rebuildV9Direction(rsiVal, stochRsiVal, williamsVal, bollingerVal, style, interval);
      trendAll[bar] = catTrendIdx !== -1 ? matrix.values[catTrendIdx][bar] : NaN;
    }

    // Helper to build partitioned/masked column arrays
    const makeMaskedColumns = (scoreName: 'dir' | 'trend', scoreArray: Float64Array): Array<{ name: string; values: Float64Array }> => {
      const colUp = new Float64Array(n).fill(NaN);
      const colDown = new Float64Array(n).fill(NaN);
      const colCons = new Float64Array(n).fill(NaN);

      const colBtcUp = new Float64Array(n).fill(NaN);
      const colBtcDown = new Float64Array(n).fill(NaN);
      const colBtcCons = new Float64Array(n).fill(NaN);

      const colVolHigh = new Float64Array(n).fill(NaN);
      const colVolNormal = new Float64Array(n).fill(NaN);

      const colSessTokyo = new Float64Array(n).fill(NaN);
      const colSessLondon = new Float64Array(n).fill(NaN);
      const colSessOverlap = new Float64Array(n).fill(NaN);
      const colSessNewYork = new Float64Array(n).fill(NaN);
      const colSessOff = new Float64Array(n).fill(NaN);

      const sessionsAllowed = interval === '5m' || interval === '15m' || interval === '1h';

      for (let bar = warmupBars; bar < n; bar++) {
        const val = scoreArray[bar];
        if (Number.isNaN(val)) continue;

        // Own trend state
        if (emaIdx !== -1 && smaIdx !== -1 && stIdx !== -1) {
          const emaVal = matrix.values[emaIdx][bar];
          const smaVal = matrix.values[smaIdx][bar];
          const stVal = matrix.values[stIdx][bar];
          const state = trendStateAt(emaVal, smaVal, stVal);
          if (state === 'up') colUp[bar] = val;
          else if (state === 'down') colDown[bar] = val;
          else if (state === 'cons') colCons[bar] = val;
        }

        // BTC trend state
        const t = matrix.timestamps[bar];
        const btcState = btcTrendByTimestamp.get(t);
        if (btcState === 'up') colBtcUp[bar] = val;
        else if (btcState === 'down') colBtcDown[bar] = val;
        else if (btcState === 'cons') colBtcCons[bar] = val;

        // Volatility regime
        const barCloseMs = t + stepMs;
        const volHigh = getRegimeHigh(barCloseMs);
        if (volHigh === true) {
          colVolHigh[bar] = val;
        } else if (volHigh === false) {
          colVolNormal[bar] = val;
        }

        // Session
        if (sessionsAllowed) {
          const session = getLocalSession(barCloseMs);
          if (session === 'tokyo') colSessTokyo[bar] = val;
          else if (session === 'london') colSessLondon[bar] = val;
          else if (session === 'london_ny_overlap') colSessOverlap[bar] = val;
          else if (session === 'new_york') colSessNewYork[bar] = val;
          else if (session === 'off_hours') colSessOff[bar] = val;
        }
      }

      return [
        { name: `v9.${scoreName}.up`, values: colUp },
        { name: `v9.${scoreName}.down`, values: colDown },
        { name: `v9.${scoreName}.cons`, values: colCons },
        { name: `v9.${scoreName}.btcUp`, values: colBtcUp },
        { name: `v9.${scoreName}.btcDown`, values: colBtcDown },
        { name: `v9.${scoreName}.btcCons`, values: colBtcCons },
        { name: `v9.${scoreName}.volHigh`, values: colVolHigh },
        { name: `v9.${scoreName}.volNormal`, values: colVolNormal },
        { name: `v9.${scoreName}.sessTokyo`, values: colSessTokyo },
        { name: `v9.${scoreName}.sessLondon`, values: colSessLondon },
        { name: `v9.${scoreName}.sessOverlap`, values: colSessOverlap },
        { name: `v9.${scoreName}.sessNewYork`, values: colSessNewYork },
        { name: `v9.${scoreName}.sessOff`, values: colSessOff },
      ];
    };

    const dirCols = makeMaskedColumns('dir', dirAll);
    const trendCols = makeMaskedColumns('trend', trendAll);

    // Columns appended in this order:
    // v9.dir.all
    // v9.trend.all
    // v9.<score>.up, .down, .cons
    // v9.<score>.btcUp, .btcDown, .btcCons
    // v9.<score>.volHigh, .volNormal
    // v9.<score>.sessTokyo, .sessLondon, .sessOverlap, .sessNewYork, .sessOff
    // where <score> is dir then trend.

    const allNewCols: Array<{ name: string; values: Float64Array }> = [
      { name: 'v9.dir.all', values: dirAll },
      { name: 'v9.trend.all', values: trendAll },
      ...dirCols,
      ...trendCols,
    ];

    for (const col of allNewCols) {
      matrix.names.push(col.name);
      matrix.categories.push(V9_COLUMN_CATEGORY);
      matrix.values.push(col.values);
    }
  }
}
