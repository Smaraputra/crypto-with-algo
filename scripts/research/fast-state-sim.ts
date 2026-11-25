/**
 * FAST-STATE V1 simulator. Pure: no I/O, no network, no database. It executes the text of the lock
 * (scripts/research/fast-state-v1.ts) on bars and readings handed to it. When this file and the lock
 * disagree, the lock wins.
 *
 * Conventions fixed here where the lock leaves room (each is reported in the brief's report):
 * - Time grid: every 1h close tau from spanStartMs to spanEndMs inclusive. The bar that closes at tau
 *   opened at tau - 1h. A decision at tau fills at the OPEN of the bar that opens at tau.
 * - Order of work at a tau: (1) stops on the bar that closes at tau, funding accrual to tau, and, at the
 *   last tau of a UTC day, the daily mark (fills at the next open belong to the next day); (2) exits
 *   decided at tau; (3) base entries at a 4h close; (4) V4 rebound entries.
 * - A stop exit has exitT = tau, but a settlement at exactly tau is not paid (the touch is somewhere
 *   inside the bar). Every other exit pays the settlements in (entryT, exitT].
 * - A decision to exit whose fill bar (the bar opening at tau) is missing waits and fills at the first
 *   later open of the coin.
 * - V4: the fast exit applies to rebound positions only, and a rebound position has no base exit.
 * - Signal bars opening before spanStartMs are not traded (the lock: "Signal bars opening in
 *   [start, end) are traded"), for rebound entries the latest closed 4h bar is that signal bar.
 * - Inputs must not be mutated after the first call: derived series are cached by object identity.
 */
import { computeSuperTrend } from '@/lib/indicators/supertrend';
import { infoExits } from '@/lib/trader/rules-managed';
import { computeStopUnit } from '@/lib/trader/stop-unit';
import { tailCutoffs, tailSignal } from '@/lib/trader/tail';
import type { OHLCV } from '@/types/market';
import { FAST_STATE_LOCK, type BaseRule, type FastReading, type Variant } from './fast-state-v1';

export interface CoinInput {
  symbol: string;
  bars4h: OHLCV[]; // perp 4h, strictly ascending by timestamp (bar OPEN time)
  bars1h: OHLCV[]; // perp 1h, strictly ascending
  readings: {
    trend: Map<number, number>; // keyed by 4h bar open time
    price4: Map<number, number>;
    supertrend: Map<number, 1 | -1>;
  };
  funding: Array<{ t: number; rate: number }>; // settlement time ms, ascending
}

export interface SimConfig {
  rule: BaseRule;
  variant: Variant | null; // null = the base rule
  fast: FastReading | null; // required when variant is not null
  takerFeeBps: number;
  slippageBps: number;
  spanStartMs: number;
  spanEndMs: number;
}

export interface SimTrade {
  symbol: string;
  side: 1 | -1;
  kind: 'base' | 'rebound';
  signalBarT: number | null;
  entryT: number;
  entryPrice: number;
  qty: number;
  exitT: number;
  exitPrice: number;
  exitReason: 'stop' | 'info' | 'direction' | 'max_hold' | 'fast' | 'span_end';
  fees: number;
  /** Funding cash flow of the holding, positive when received. */
  funding: number;
  /** Net of fees and funding, USDT. */
  pnl: number;
  /** side * (BTC close at exit / BTC close at entry - 1) over the same holding, null when not available. */
  btcReturn: number | null;
}

export interface SimResult {
  daily: Array<{ dayMs: number; ret: number; equity: number }>;
  trades: SimTrade[];
}

const H = 3_600_000;
const FOUR_H = FAST_STATE_LOCK.bars.slowMs;
const DAY = 24 * H;

type Side = 1 | -1;
type ExitReason = SimTrade['exitReason'];

interface HistRow {
  barT: number;
  value: number;
}

interface Prep {
  idx1h: Map<number, number>;
  idx4h: Map<number, number>;
  histTrend: HistRow[];
  histPrice4: HistRow[];
  fast: { F1?: Map<number, 1 | -1 | 0>; F2?: Map<number, 1 | -1 | 0> };
  signalCache: Map<string, 1 | -1 | 0>;
  exitCache: Map<string, boolean>;
  stopCache: Map<number, number | null>;
}

const PREP = new WeakMap<CoinInput, Prep>();

function assertAscending(bars: OHLCV[], what: string, symbol: string): Map<number, number> {
  const idx = new Map<number, number>();
  for (let i = 0; i < bars.length; i++) {
    if (i > 0 && !(bars[i].timestamp > bars[i - 1].timestamp)) {
      throw new RangeError(`${symbol} ${what} bars are not strictly ascending at ${bars[i].timestamp}`);
    }
    idx.set(bars[i].timestamp, i);
  }
  return idx;
}

function histOf(map: Map<number, number>): HistRow[] {
  const rows: HistRow[] = [];
  for (const [barT, value] of map) {
    if (Number.isFinite(value)) rows.push({ barT, value });
  }
  rows.sort((a, b) => a.barT - b.barT);
  return rows;
}

function prepOf(coin: CoinInput): Prep {
  let p = PREP.get(coin);
  if (!p) {
    p = {
      idx1h: assertAscending(coin.bars1h, '1h', coin.symbol),
      idx4h: assertAscending(coin.bars4h, '4h', coin.symbol),
      histTrend: histOf(coin.readings.trend),
      histPrice4: histOf(coin.readings.price4),
      fast: {},
      signalCache: new Map(),
      exitCache: new Map(),
      stopCache: new Map(),
    };
    PREP.set(coin, p);
  }
  return p;
}

/**
 * The fast reading at every 1h close of the series, keyed by the CLOSE time (open + 1h).
 * F1: sign of close(tau) / close(tau - 24h) - 1, 0 when equal or missing.
 * F2: the direction of computeSuperTrend(bars1h, 10, 3) computed once over the whole series, read at the
 * bar that closes at tau, 0 before the series starts.
 */
export function fastSeries(bars1h: OHLCV[], fast: FastReading): Map<number, 1 | -1 | 0> {
  const out = new Map<number, 1 | -1 | 0>();
  if (fast === 'F1') {
    const closeByOpen = new Map<number, number>();
    for (const b of bars1h) closeByOpen.set(b.timestamp, b.close);
    for (const b of bars1h) {
      const prev = closeByOpen.get(b.timestamp - FAST_STATE_LOCK.fast.f1LookbackHours * H);
      let v: 1 | -1 | 0 = 0;
      if (prev !== undefined && prev !== 0 && Number.isFinite(prev) && Number.isFinite(b.close)) {
        const r = b.close / prev - 1;
        v = r > 0 ? 1 : r < 0 ? -1 : 0;
      }
      out.set(b.timestamp + H, v);
    }
    return out;
  }
  const { f2Period, f2Multiplier } = FAST_STATE_LOCK.fast;
  if (bars1h.length < f2Period + 1) {
    for (const b of bars1h) out.set(b.timestamp + H, 0);
    return out;
  }
  const { values } = computeSuperTrend(bars1h, f2Period, f2Multiplier);
  const offset = bars1h.length - values.length;
  for (let i = 0; i < bars1h.length; i++) {
    const j = i - offset;
    const v: 1 | -1 | 0 = j < 0 ? 0 : values[j].direction === 'up' ? 1 : -1;
    out.set(bars1h[i].timestamp + H, v);
  }
  return out;
}

function fastOf(coin: CoinInput, prep: Prep, fast: FastReading): Map<number, 1 | -1 | 0> {
  let m = prep.fast[fast];
  if (!m) {
    m = fastSeries(coin.bars1h, fast);
    prep.fast[fast] = m;
  }
  return m;
}

/** The rows of hist with from <= barT <= to (hist ascending). */
function windowOf(hist: HistRow[], from: number, to: number): HistRow[] {
  let lo = 0;
  let hi = hist.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (hist[mid].barT < from) lo = mid + 1;
    else hi = mid;
  }
  const start = lo;
  hi = hist.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (hist[mid].barT <= to) lo = mid + 1;
    else hi = mid;
  }
  return hist.slice(start, lo);
}

function ruleParams(rule: 'T80D' | 'PC90D') {
  return FAST_STATE_LOCK.rules[rule];
}

/** The slow rule's signal of the 4h bar that opened at barT: +1 long, -1 short, 0 none. */
function slowSignal(coin: CoinInput, prep: Prep, rule: BaseRule, barT: number): 1 | -1 | 0 {
  const key = `${rule}:${barT}`;
  const hit = prep.signalCache.get(key);
  if (hit !== undefined) return hit;
  let s: 1 | -1 | 0 = 0;
  if (rule === 'STFD') {
    const dir = coin.readings.supertrend.get(barT);
    const prev = coin.readings.supertrend.get(barT - FOUR_H);
    const trend = coin.readings.trend.get(barT);
    if (
      (dir === 1 || dir === -1) &&
      (prev === 1 || prev === -1) &&
      dir !== prev &&
      trend !== undefined &&
      Number.isFinite(trend)
    ) {
      if (dir === 1 && trend > 0) s = 1;
      else if (dir === -1 && trend < 0) s = -1;
    }
  } else {
    const p = ruleParams(rule);
    const readings = p.reading === 'trend' ? coin.readings.trend : coin.readings.price4;
    const hist = p.reading === 'trend' ? prep.histTrend : prep.histPrice4;
    const reading = readings.get(barT);
    if (reading !== undefined && Number.isFinite(reading)) {
      const cutoffs = tailCutoffs(
        windowOf(hist, barT - FAST_STATE_LOCK.lookbackBars * FOUR_H, barT - FOUR_H),
        {
          barT,
          barMs: FOUR_H,
          lookbackBars: FAST_STATE_LOCK.lookbackBars,
          minReadings: FAST_STATE_LOCK.minReadings,
          upperQ: p.upperQ,
          lowerQ: p.lowerQ,
        }
      );
      s = tailSignal(reading, cutoffs);
    }
  }
  prep.signalCache.set(key, s);
  return s;
}

/** The base rule's exit decision for a position of side `side` at the close of the 4h bar that opened at barT. */
function baseExit(coin: CoinInput, prep: Prep, rule: BaseRule, barT: number, side: Side): boolean {
  const key = `${rule}:${barT}:${side}`;
  const hit = prep.exitCache.get(key);
  if (hit !== undefined) return hit;
  let exit = false;
  if (rule === 'STFD') {
    exit = coin.readings.supertrend.get(barT) === -side;
  } else {
    const p = ruleParams(rule);
    const readings = p.reading === 'trend' ? coin.readings.trend : coin.readings.price4;
    const hist = p.reading === 'trend' ? prep.histTrend : prep.histPrice4;
    const reading = readings.get(barT);
    if (reading !== undefined && Number.isFinite(reading)) {
      const res = infoExits({
        params: {
          lookbackBars: FAST_STATE_LOCK.lookbackBars,
          minReadings: FAST_STATE_LOCK.minReadings,
          upperQ: p.upperQ,
          lowerQ: p.lowerQ,
          exitShift: p.exitShift,
        },
        barT,
        barMs: FOUR_H,
        readings: [
          {
            symbol: coin.symbol,
            reading,
            history: windowOf(hist, barT - FAST_STATE_LOCK.lookbackBars * FOUR_H, barT - FOUR_H),
            windowReadFailed: false,
          },
        ],
        open: [
          { positionId: 'p', symbol: coin.symbol, side: side === 1 ? 'long' : 'short', exitPending: false },
        ],
      });
      exit = res.exits.length > 0;
    }
  }
  prep.exitCache.set(key, exit);
  return exit;
}

/** Stop distance (fraction of entry) of the 4h bar that opened at barT, or null. */
function stopPct(coin: CoinInput, prep: Prep, barT: number): number | null {
  const hit = prep.stopCache.get(barT);
  if (hit !== undefined) return hit;
  let pct: number | null = null;
  const i = prep.idx4h.get(barT);
  if (i !== undefined) {
    // stopsFor reads the trailing 1,001 bars, so the slice gives the identical answer.
    const unit = computeStopUnit(coin.bars4h.slice(Math.max(0, i - 1100), i + 1), barT);
    pct = unit ? unit.pct : null;
  }
  prep.stopCache.set(barT, pct);
  return pct;
}

interface Pos {
  ci: number;
  symbol: string;
  side: Side;
  kind: 'base' | 'rebound';
  signalBarT: number | null;
  entryT: number;
  entryPrice: number;
  qty: number;
  notional: number;
  stopPrice: number;
  entryFee: number;
  fundIdx: number;
  fundingAcc: number;
  lastClose: number;
  pending: ExitReason | null;
}

function firstAfter(funding: Array<{ t: number }>, t: number): number {
  let lo = 0;
  let hi = funding.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (funding[mid].t <= t) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

export function simulateBook(coins: CoinInput[], cfg: SimConfig): SimResult {
  const { spanStartMs, spanEndMs } = cfg;
  if (spanStartMs % DAY !== 0 || spanEndMs % DAY !== 0 || !(spanEndMs > spanStartMs)) {
    throw new RangeError('span must start and end on UTC midnights, end after start');
  }
  if (cfg.variant !== null && cfg.fast === null) {
    throw new RangeError('a variant needs a fast reading');
  }
  if (cfg.variant === 'V4' && cfg.rule === 'STFD') {
    throw new RangeError('V4 is undefined for STFD');
  }

  const preps = coins.map(prepOf);
  const fastMaps = cfg.fast ? coins.map((c, i) => fastOf(c, preps[i], cfg.fast as FastReading)) : null;
  const btcIdx = coins.findIndex((c) => c.symbol === 'BTCUSDT');
  const fee = cfg.takerFeeBps / 1e4;
  const slip = cfg.slippageBps / 1e4;
  const maxHoldMs = FAST_STATE_LOCK.maxHoldBars * FOUR_H;
  const variant = cfg.variant;
  const vetoes = variant === 'V1' || variant === 'V3';
  const fastExitAll = variant === 'V2' || variant === 'V3';
  const rebounds = variant === 'V4';

  let cash: number = FAST_STATE_LOCK.startEquity;
  let prevEquity: number = FAST_STATE_LOCK.startEquity;
  const open = new Map<number, Pos>(); // by coin index: one position per coin per book
  const trades: SimTrade[] = [];
  const daily: SimResult['daily'] = [];

  const closeAtClosing = (ci: number, t: number): number | null => {
    const i = preps[ci].idx1h.get(t - H);
    return i === undefined ? null : coins[ci].bars1h[i].close;
  };

  const accrue = (pos: Pos, limitInclusive: number): void => {
    const f = coins[pos.ci].funding;
    while (pos.fundIdx < f.length && f[pos.fundIdx].t <= limitInclusive) {
      const flow = -pos.side * f[pos.fundIdx].rate * pos.notional;
      pos.fundingAcc += flow;
      cash += flow;
      pos.fundIdx++;
    }
  };

  const equityNow = (): number => {
    let e = cash;
    for (const pos of open.values()) e += pos.side * pos.qty * (pos.lastClose - pos.entryPrice);
    return e;
  };

  /** Close a position at a reference price (stop level, open or close), slippage against the trade. */
  const closePos = (pos: Pos, refPrice: number, exitT: number, reason: ExitReason): void => {
    const exitPrice = pos.side === 1 ? refPrice * (1 - slip) : refPrice * (1 + slip);
    const exitFee = fee * pos.qty * exitPrice;
    const gross = pos.side * pos.qty * (exitPrice - pos.entryPrice);
    cash += gross - exitFee;
    const fees = pos.entryFee + exitFee;
    let btcReturn: number | null = null;
    if (btcIdx >= 0) {
      const a = closeAtClosing(btcIdx, pos.entryT);
      const b = closeAtClosing(btcIdx, exitT);
      if (a !== null && b !== null && a !== 0) btcReturn = pos.side * (b / a - 1);
    }
    trades.push({
      symbol: pos.symbol,
      side: pos.side,
      kind: pos.kind,
      signalBarT: pos.signalBarT,
      entryT: pos.entryT,
      entryPrice: pos.entryPrice,
      qty: pos.qty,
      exitT,
      exitPrice,
      exitReason: reason,
      fees,
      funding: pos.fundingAcc,
      pnl: gross - fees + pos.fundingAcc,
      btcReturn,
    });
    open.delete(pos.ci);
  };

  const enter = (
    ci: number,
    tau: number,
    side: Side,
    kind: 'base' | 'rebound',
    signalBarT: number | null,
    stopBarT: number
  ): void => {
    const prep = preps[ci];
    const coin = coins[ci];
    const oi = prep.idx1h.get(tau);
    if (oi === undefined || !prep.idx1h.has(tau - H)) return;
    const pct = stopPct(coin, prep, stopBarT);
    if (pct === null) return;
    const openPx = coin.bars1h[oi].open;
    const entryPrice = side === 1 ? openPx * (1 + slip) : openPx * (1 - slip);
    const qty = (FAST_STATE_LOCK.sizeFraction * equityNow()) / entryPrice;
    const notional = qty * entryPrice;
    const entryFee = fee * notional;
    cash -= entryFee;
    open.set(ci, {
      ci,
      symbol: coin.symbol,
      side,
      kind,
      signalBarT,
      entryT: tau,
      entryPrice,
      qty,
      notional,
      stopPrice: side === 1 ? entryPrice * (1 - pct) : entryPrice * (1 + pct),
      entryFee,
      fundIdx: firstAfter(coin.funding, tau),
      fundingAcc: 0,
      lastClose: entryPrice,
      pending: null,
    });
  };

  for (let tau = spanStartMs; tau <= spanEndMs; tau += H) {
    // (1) stops on the bar closing at tau, marks, funding
    for (const pos of [...open.values()]) {
      const prep = preps[pos.ci];
      const bi = prep.idx1h.get(tau - H);
      if (bi === undefined) continue;
      const bar = coins[pos.ci].bars1h[bi];
      pos.lastClose = bar.close;
      if (pos.side === 1 ? bar.low <= pos.stopPrice : bar.high >= pos.stopPrice) {
        const through = pos.side === 1 ? bar.open <= pos.stopPrice : bar.open >= pos.stopPrice;
        accrue(pos, tau - 1);
        closePos(pos, through ? bar.open : pos.stopPrice, tau, 'stop');
      }
    }
    for (const pos of open.values()) accrue(pos, tau);

    if (tau === spanEndMs) {
      for (const pos of [...open.values()]) {
        const bi = preps[pos.ci].idx1h.get(tau - H);
        const ref = bi === undefined ? pos.lastClose : coins[pos.ci].bars1h[bi].close;
        closePos(pos, ref, tau, 'span_end');
      }
    }

    if (tau % DAY === 0 && tau > spanStartMs) {
      const equity = equityNow();
      daily.push({ dayMs: tau - DAY, ret: equity / prevEquity - 1, equity });
      prevEquity = equity;
    }
    if (tau === spanEndMs) break;

    const fourHClose = tau % FOUR_H === 0;

    // (2) exits decided at tau, filled at the open of the bar opening at tau
    for (const pos of [...open.values()]) {
      const prep = preps[pos.ci];
      const coin = coins[pos.ci];
      let reason: ExitReason | null = pos.pending;
      if (reason === null && pos.entryT < tau) {
        if (fastMaps && (fastExitAll || (rebounds && pos.kind === 'rebound'))) {
          if (fastMaps[pos.ci].get(tau) === -pos.side) reason = 'fast';
        }
        if (reason === null && fourHClose && pos.kind === 'base') {
          if (baseExit(coin, prep, cfg.rule, tau - FOUR_H, pos.side)) {
            reason = cfg.rule === 'STFD' ? 'direction' : 'info';
          }
        }
        if (reason === null && tau >= pos.entryT + maxHoldMs) reason = 'max_hold';
      }
      if (reason === null) continue;
      const oi = prep.idx1h.get(tau);
      if (oi === undefined) {
        pos.pending = reason;
        continue;
      }
      closePos(pos, coin.bars1h[oi].open, tau, reason);
    }

    // (3) base entries at a 4h close (signal bar opened at tau - 4h)
    const signalBarT = tau - FOUR_H;
    if (fourHClose && signalBarT >= spanStartMs) {
      for (let ci = 0; ci < coins.length; ci++) {
        if (open.has(ci)) continue;
        const prep = preps[ci];
        if (!prep.idx1h.has(tau - H) || !prep.idx1h.has(tau)) continue;
        const s = slowSignal(coins[ci], prep, cfg.rule, signalBarT);
        if (s === 0) continue;
        if (vetoes && fastMaps && fastMaps[ci].get(tau) === -s) continue;
        enter(ci, tau, s, 'base', signalBarT, signalBarT);
      }
    }

    // (4) V4 rebound entries at any 1h close for flat coins
    if (rebounds && fastMaps) {
      const latestBarT = Math.floor(tau / FOUR_H) * FOUR_H - FOUR_H;
      if (latestBarT >= spanStartMs) {
        for (let ci = 0; ci < coins.length; ci++) {
          if (open.has(ci)) continue;
          const prep = preps[ci];
          if (!prep.idx1h.has(tau - H) || !prep.idx1h.has(tau)) continue;
          const s = slowSignal(coins[ci], prep, cfg.rule, latestBarT);
          if (s === 0) continue;
          const f = fastMaps[ci];
          if (f.get(tau) === -s && f.get(tau - H) !== -s) {
            enter(ci, tau, -s as Side, 'rebound', null, latestBarT);
          }
        }
      }
    }
  }

  return { daily, trades };
}
