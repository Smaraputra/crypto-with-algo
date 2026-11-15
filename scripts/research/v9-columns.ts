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
    function makeMaskedColumns(scoreName: 'dir' | 'trend', scoreArray: Float64Array): Array<{ name: string; values: Float64Array }> {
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
    }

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
