/**
 * Pure call simulator for signal-based trading rules.
 */

import { hacTStatOfMean, stationaryBlockBootstrapIndices } from './ic-stats';

export const BAR_MS = 14_400_000; // 4h
export const DAY_MS = 86_400_000;

export interface CoinSeries {
  symbol: string;
  /** Open time of each signal bar, ascending, on the 4h grid. */
  t: readonly number[];
  /** The reading at each bar's CLOSE (NaN when absent), same length as t. */
  score: readonly number[];
  /** Perp bar open price by bar open time. A bar missing from the map does not exist. */
  perpOpen: ReadonlyMap<number, number>;
  /** Funding settlements, ascending by t. rate is a fraction (0.0001 is 1 bp). */
  funding: ReadonlyArray<{ t: number; rate: number }>;
}

export interface PolicyParams {
  /** 'tail': trailing per-coin percentile cutoffs. 'threshold': fixed levels +threshold and -threshold. */
  mode: 'tail' | 'threshold';
  threshold: number;        // used only in 'threshold' mode
  lookbackBars: number;     // 1080 in the registered policy
  minBars: number;          // 540
  upperQ: number;           // 0.9
  lowerQ: number;           // 0.1
  holdBars: number;         // 4
  sizeFraction: number;     // 0.1
  feeRate: number;          // 0.0005 per side
  slippageBps: number;      // 2 per side
  sides: 'both' | 'long' | 'short';
  /** When set, every position in another coin is paired with an opposite position of equal notional in this symbol, and this symbol's own signals open nothing. */
  hedgeSymbol: string | null;
}

export interface Trade {
  symbol: string;
  side: 1 | -1;
  hedge: boolean;          // true for the paired hedge leg
  signalBarT: number;      // open time of the bar whose close produced the signal
  entryT: number;
  exitT: number;
  entryPrice: number;      // after slippage
  exitPrice: number;       // after slippage
  notional: number;        // in equity units at entry (equity starts at 1)
  fees: number;            // both sides, in equity units
  funding: number;         // signed cost in equity units, positive is paid
  pnl: number;             // net, in equity units
}

export interface DailyRow { day: number; ret: number; grossExposure: number }

/**
 * Type 7 quantile using linear interpolation between closest ranks.
 * For n points, index is q * (n - 1).
 */
export function quantileType7(sortedAscending: readonly number[], q: number): number {
  const n = sortedAscending.length;
  if (n === 0) return NaN;
  if (n === 1) return sortedAscending[0];
  if (q <= 0) return sortedAscending[0];
  if (q >= 1) return sortedAscending[n - 1];

  const idx = q * (n - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  if (lo === hi) return sortedAscending[lo];

  const frac = idx - lo;
  return sortedAscending[lo] * (1 - frac) + sortedAscending[hi] * frac;
}

/**
 * Trailing causal cutoffs using indices [i - lookbackBars, i - 1].
 * Returns null if i < 1 or fewer than minBars finite values exist.
 */
export function trailingCutoffs(
  score: readonly number[],
  i: number,
  p: PolicyParams
): { upper: number; lower: number } | null {
  if (i < 1) return null;

  const start = Math.max(0, i - p.lookbackBars);
  const finiteVals: number[] = [];
  for (let idx = start; idx < i; idx++) {
    const val = score[idx];
    if (Number.isFinite(val)) {
      finiteVals.push(val);
    }
  }

  if (finiteVals.length < p.minBars) return null;

  finiteVals.sort((a, b) => a - b);
  return {
    upper: quantileType7(finiteVals, p.upperQ),
    lower: quantileType7(finiteVals, p.lowerQ),
  };
}

/**
 * Evaluates the signal at bar i: +1, -1, or 0.
 */
export function signalAt(score: readonly number[], i: number, p: PolicyParams): 1 | -1 | 0 {
  if (i < 0 || i >= score.length) return 0;
  const s = score[i];
  if (!Number.isFinite(s)) return 0;

  let raw: 1 | -1 | 0 = 0;
  if (p.mode === 'threshold') {
    if (s > p.threshold) {
      raw = 1;
    } else if (s < -p.threshold) {
      raw = -1;
    }
  } else if (p.mode === 'tail') {
    const cutoffs = trailingCutoffs(score, i, p);
    if (cutoffs !== null) {
      if (s > cutoffs.upper && s > 0) {
        raw = 1;
      } else if (s < cutoffs.lower && s < 0) {
        raw = -1;
      }
    }
  }

  if (p.sides === 'long' && raw === -1) return 0;
  if (p.sides === 'short' && raw === 1) return 0;
  return raw;
}

interface OpenTradeInternal {
  symbol: string;
  side: 1 | -1;
  hedge: boolean;
  signalBarT: number;
  entryT: number;
  nominalExitT: number;
  entryOpen: number;
  entryPrice: number;
  notional: number;
  entryFee: number;
  lastPerpOpen: number;
  lastProcessedFundingT: number;
  hedgePosition?: OpenTradeInternal;
}

function getLastPerpOpenAtOrBefore(coin: CoinSeries, maxT: number): { t: number; price: number } | null {
  if (coin.perpOpen.has(maxT)) {
    return { t: maxT, price: coin.perpOpen.get(maxT)! };
  }
  let bestT = -Infinity;
  let bestPrice = NaN;
  for (const [t, price] of coin.perpOpen.entries()) {
    if (t <= maxT && t > bestT) {
      bestT = t;
      bestPrice = price;
    }
  }
  if (bestT !== -Infinity) {
    return { t: bestT, price: bestPrice };
  }
  return null;
}

/**
 * Simulates policy execution across coins over span [startMs, endMs].
 */
export function simulate(
  coins: readonly CoinSeries[],
  p: PolicyParams,
  span: { startMs: number; endMs: number }
): { trades: Trade[]; daily: DailyRow[]; finalEquity: number } {
  if (span.startMs >= span.endMs) {
    return { trades: [], daily: [], finalEquity: 1 };
  }

  const coinMap = new Map<string, CoinSeries>();
  for (const coin of coins) {
    coinMap.set(coin.symbol, coin);
  }

  const hedgeCoin = p.hedgeSymbol !== null ? (coinMap.get(p.hedgeSymbol) ?? null) : null;

  // Build lookup of bar index by open time for each coin
  const barIndexMaps = new Map<string, Map<number, number>>();
  for (const coin of coins) {
    const m = new Map<number, number>();
    for (let idx = 0; idx < coin.t.length; idx++) {
      m.set(coin.t[idx], idx);
    }
    barIndexMaps.set(coin.symbol, m);
  }

  // Generate grid of bar open times
  const barTimes: number[] = [];
  for (let t = span.startMs; t <= span.endMs; t += BAR_MS) {
    barTimes.push(t);
  }
  if (barTimes.length === 0 || barTimes[barTimes.length - 1] < span.endMs) {
    barTimes.push(span.endMs);
  }

  let cash = 1.0;
  const closedTrades: Trade[] = [];
  let openPositions: OpenTradeInternal[] = [];

  // Track equity and exposure at UTC day boundaries
  const equityAtDayBoundary = new Map<number, number>();
  const grossExposureAtDayBoundary = new Map<number, number>();
  const activeDays = new Set<number>();

  function markToMarket(pos: OpenTradeInternal): number {
    return pos.notional * pos.side * (pos.lastPerpOpen / pos.entryPrice - 1);
  }

  function getEquity(): number {
    let eq = cash;
    for (const pos of openPositions) {
      eq += markToMarket(pos);
      if (pos.hedgePosition) {
        eq += markToMarket(pos.hedgePosition);
      }
    }
    return eq;
  }

  function closeSinglePosition(
    pos: OpenTradeInternal,
    exitT: number,
    exitOpen: number
  ): Trade {
    const coin = coinMap.get(pos.symbol)!;
    const exitPrice = exitOpen * (1 - pos.side * p.slippageBps / 10000);
    const exitFee = p.feeRate * pos.notional * (exitOpen / pos.entryOpen);
    const totalFees = pos.entryFee + exitFee;

    // Remaining funding settlements between lastProcessedFundingT and exitT
    let remainingFunding = 0;
    for (const s of coin.funding) {
      if (s.t > pos.lastProcessedFundingT && s.t <= exitT) {
        remainingFunding += pos.side * s.rate * pos.notional;
      }
    }

    // All funding settlements between entryT and exitT
    let totalFunding = 0;
    for (const s of coin.funding) {
      if (s.t > pos.entryT && s.t <= exitT) {
        totalFunding += pos.side * s.rate * pos.notional;
      }
    }

    const pricePnl = pos.notional * pos.side * (exitPrice / pos.entryPrice - 1);
    const pnl = pricePnl - totalFees - totalFunding;

    // Cash adjustments at exit
    cash -= remainingFunding;
    cash -= exitFee;
    cash += pricePnl;

    return {
      symbol: pos.symbol,
      side: pos.side,
      hedge: pos.hedge,
      signalBarT: pos.signalBarT,
      entryT: pos.entryT,
      exitT,
      entryPrice: pos.entryPrice,
      exitPrice,
      notional: pos.notional,
      fees: totalFees,
      funding: totalFunding,
      pnl,
    };
  }

  // Step through all bar times
  for (const currT of barTimes) {
    // 1. Process EXITS
    const survivingPositions: OpenTradeInternal[] = [];
    for (const pos of openPositions) {
      const coin = coinMap.get(pos.symbol)!;
      let shouldExit = false;
      let exitT = currT;
      let exitOpen = NaN;

      if (currT === span.endMs) {
        // Position still open at span.endMs is closed at last perp open at or before span.endMs
        const lastOpen = getLastPerpOpenAtOrBefore(coin, span.endMs);
        if (lastOpen !== null) {
          shouldExit = true;
          exitT = lastOpen.t;
          exitOpen = lastOpen.price;
        } else {
          shouldExit = true;
          exitT = pos.entryT;
          exitOpen = pos.entryOpen;
        }
      } else if (currT >= pos.nominalExitT) {
        // Nominal exit bar or later if previous was missing
        if (coin.perpOpen.has(currT)) {
          shouldExit = true;
          exitT = currT;
          exitOpen = coin.perpOpen.get(currT)!;
        }
      }

      if (shouldExit) {
        const primaryTrade = closeSinglePosition(pos, exitT, exitOpen);
        closedTrades.push(primaryTrade);

        if (pos.hedgePosition && hedgeCoin !== null) {
          let hedgeExitOpen = NaN;
          if (hedgeCoin.perpOpen.has(exitT)) {
            hedgeExitOpen = hedgeCoin.perpOpen.get(exitT)!;
          } else {
            const lastHedge = getLastPerpOpenAtOrBefore(hedgeCoin, exitT);
            hedgeExitOpen = lastHedge !== null ? lastHedge.price : pos.hedgePosition.lastPerpOpen;
          }
          const hedgeTrade = closeSinglePosition(pos.hedgePosition, exitT, hedgeExitOpen);
          closedTrades.push(hedgeTrade);
        }
      } else {
        survivingPositions.push(pos);
      }
    }
    openPositions = survivingPositions;

    // 2. Process intermediate funding settlements and update prices for surviving positions
    for (const pos of openPositions) {
      const coin = coinMap.get(pos.symbol)!;
      if (coin.perpOpen.has(currT)) {
        pos.lastPerpOpen = coin.perpOpen.get(currT)!;
      }
      for (const s of coin.funding) {
        if (s.t > pos.lastProcessedFundingT && s.t <= currT) {
          cash -= pos.side * s.rate * pos.notional;
        }
      }
      pos.lastProcessedFundingT = currT;

      if (pos.hedgePosition && hedgeCoin !== null) {
        if (hedgeCoin.perpOpen.has(currT)) {
          pos.hedgePosition.lastPerpOpen = hedgeCoin.perpOpen.get(currT)!;
        }
        for (const s of hedgeCoin.funding) {
          if (s.t > pos.hedgePosition.lastProcessedFundingT && s.t <= currT) {
            cash -= pos.hedgePosition.side * s.rate * pos.hedgePosition.notional;
          }
        }
        pos.hedgePosition.lastProcessedFundingT = currT;
      }
    }

    // 3. Measure equity at bar open (before new entries)
    const equityAtBarOpen = getEquity();

    if (currT % DAY_MS === 0) {
      equityAtDayBoundary.set(currT, equityAtBarOpen);
    }

    // Mark current day as active if any position is currently open
    if (openPositions.length > 0) {
      const currentDay = Math.floor(currT / DAY_MS) * DAY_MS;
      activeDays.add(currentDay);
    }

    // 4. Process ENTRIES (only when currT < span.endMs)
    if (currT < span.endMs) {
      const signalBarOpenT = currT - BAR_MS;
      for (const coin of coins) {
        // Hedge symbol's own signals open nothing
        if (p.hedgeSymbol !== null && coin.symbol === p.hedgeSymbol) {
          continue;
        }

        const indexMap = barIndexMaps.get(coin.symbol)!;
        if (!indexMap.has(signalBarOpenT)) {
          continue;
        }
        const sigIdx = indexMap.get(signalBarOpenT)!;
        const sig = signalAt(coin.score, sigIdx, p);
        if (sig === 0) {
          continue;
        }

        // Check if coin already has an open position
        const hasOpen = openPositions.some((pos) => pos.symbol === coin.symbol);
        if (hasOpen) {
          continue;
        }

        // Check if perp open exists at entry time
        if (!coin.perpOpen.has(currT)) {
          continue;
        }

        // If hedgeSymbol is set, hedge coin must have a perp open at entry time
        if (p.hedgeSymbol !== null) {
          if (hedgeCoin === null || !hedgeCoin.perpOpen.has(currT)) {
            continue;
          }
        }

        const notional = p.sizeFraction * equityAtBarOpen;
        const entryOpen = coin.perpOpen.get(currT)!;
        const entryPrice = entryOpen * (1 + sig * p.slippageBps / 10000);
        const entryFee = p.feeRate * notional;
        cash -= entryFee;

        let hedgePos: OpenTradeInternal | undefined;
        if (p.hedgeSymbol !== null && hedgeCoin !== null) {
          const hedgeSide: 1 | -1 = (-sig) as 1 | -1;
          const hedgeEntryOpen = hedgeCoin.perpOpen.get(currT)!;
          const hedgeEntryPrice = hedgeEntryOpen * (1 + hedgeSide * p.slippageBps / 10000);
          const hedgeEntryFee = p.feeRate * notional;
          cash -= hedgeEntryFee;

          hedgePos = {
            symbol: hedgeCoin.symbol,
            side: hedgeSide,
            hedge: true,
            signalBarT: signalBarOpenT,
            entryT: currT,
            nominalExitT: currT + p.holdBars * BAR_MS,
            entryOpen: hedgeEntryOpen,
            entryPrice: hedgeEntryPrice,
            notional,
            entryFee: hedgeEntryFee,
            lastPerpOpen: hedgeEntryOpen,
            lastProcessedFundingT: currT,
          };
        }

        const primaryPos: OpenTradeInternal = {
          symbol: coin.symbol,
          side: sig,
          hedge: false,
          signalBarT: signalBarOpenT,
          entryT: currT,
          nominalExitT: currT + p.holdBars * BAR_MS,
          entryOpen,
          entryPrice,
          notional,
          entryFee,
          lastPerpOpen: entryOpen,
          lastProcessedFundingT: currT,
          hedgePosition: hedgePos,
        };

        openPositions.push(primaryPos);

        const currentDay = Math.floor(currT / DAY_MS) * DAY_MS;
        activeDays.add(currentDay);
      }
    }

    // If this is a day boundary, record grossExposure at day's first bar open (after entries)
    if (currT % DAY_MS === 0) {
      let openNotionalSum = 0;
      for (const pos of openPositions) {
        openNotionalSum += pos.notional;
        if (pos.hedgePosition) {
          openNotionalSum += pos.hedgePosition.notional;
        }
      }
      const exp = equityAtBarOpen > 0 ? openNotionalSum / equityAtBarOpen : 0;
      grossExposureAtDayBoundary.set(currT, exp);
    }
  }

  // Build daily rows for UTC days d with span.startMs <= d < span.endMs
  const daily: DailyRow[] = [];
  const firstDay = Math.ceil(span.startMs / DAY_MS) * DAY_MS;
  for (let d = firstDay; d < span.endMs; d += DAY_MS) {
    const nextD = d + DAY_MS;
    const eqStart = equityAtDayBoundary.get(d) ?? 1.0;
    const eqEnd = equityAtDayBoundary.get(nextD) ?? eqStart;

    const hadPosition = activeDays.has(d);
    let ret = 0;
    let grossExposure = 0;

    if (hadPosition) {
      ret = eqStart !== 0 ? eqEnd / eqStart - 1 : 0;
      grossExposure = grossExposureAtDayBoundary.get(d) ?? 0;
    }

    daily.push({
      day: d,
      ret,
      grossExposure,
    });
  }

  // Sort trades by entry time, primary before hedge, then symbol
  closedTrades.sort((a, b) => {
    if (a.entryT !== b.entryT) return a.entryT - b.entryT;
    if (a.hedge !== b.hedge) return a.hedge ? 1 : -1;
    return a.symbol.localeCompare(b.symbol);
  });

  const finalEquity = getEquity();

  return {
    trades: closedTrades,
    daily,
    finalEquity,
  };
}

/**
 * Summary statistics on daily returns, including Newey-West t-stat and block bootstrap CIs.
 */
export function dailyStats(
  daily: readonly DailyRow[],
  opts: { meanBlockDays: number; resamples: number; seed: number }
): {
  days: number;
  mean: number;
  sd: number;
  hacT: number;
  lower95: number;
  lower9975: number;
  bestFiveDayShare: number;
} {
  const days = daily.length;
  if (days === 0) {
    return {
      days: 0,
      mean: NaN,
      sd: NaN,
      hacT: NaN,
      lower95: NaN,
      lower9975: NaN,
      bestFiveDayShare: NaN,
    };
  }

  const rets = daily.map((r) => r.ret);
  const mean = rets.reduce((s, v) => s + v, 0) / days;

  let sd = 0;
  if (days > 1) {
    const variance = rets.reduce((s, v) => s + (v - mean) ** 2, 0) / (days - 1);
    sd = Math.sqrt(Math.max(0, variance));
  }

  const { t: hacT } = hacTStatOfMean(rets, 5);

  const resampledMeans: number[] = [];
  for (let k = 0; k < opts.resamples; k++) {
    const drawSeed = (opts.seed + k) >>> 0;
    const idxs = stationaryBlockBootstrapIndices(days, opts.meanBlockDays, drawSeed);
    let sum = 0;
    for (const idx of idxs) {
      sum += rets[idx];
    }
    resampledMeans.push(sum / days);
  }
  resampledMeans.sort((a, b) => a - b);
  const lower95 = quantileType7(resampledMeans, 0.05);
  const lower9975 = quantileType7(resampledMeans, 0.0025);

  const sumAll = rets.reduce((s, v) => s + v, 0);
  let bestFiveDayShare = NaN;
  if (sumAll > 0 && Number.isFinite(sumAll)) {
    const sortedDesc = [...rets].sort((a, b) => b - a);
    const top5 = sortedDesc.slice(0, Math.min(5, sortedDesc.length));
    const top5Sum = top5.reduce((s, v) => s + v, 0);
    bestFiveDayShare = top5Sum / sumAll;
  }

  return {
    days,
    mean,
    sd,
    hacT,
    lower95,
    lower9975,
    bestFiveDayShare,
  };
}
