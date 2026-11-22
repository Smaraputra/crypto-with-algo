import type { MarkQuote } from './engine-account';
import { tailCutoffs } from './tail';
import type { PositionSide } from './types';

export interface StopWatch {
  positionId: string;
  symbol: string;
  side: PositionSide;
  /** The stored stop level, or null for a position without a stop. */
  stopPrice: number | null;
  /** True while another exit of the position is on its way: no stop decision is made then. */
  exitPending: boolean;
}

export interface StopHit {
  positionId: string;
  symbol: string;
  side: PositionSide;
  stopPrice: number;
  /** The touch that crossed the stop: the bid for a long, the ask for a short. */
  touch: number;
  quoteT: number;
}

/**
 * The positions whose stop is touched on a fresh quote, in the order given. A long fires when
 * bid <= stopPrice, a short when ask >= stopPrice. Skipped: no stop, an exit pending, no quote, or a
 * quote that is not fresh (now - t > maxMarkAgeMs, or t > now).
 */
export function stopExits(args: {
  open: readonly StopWatch[];
  quote: (symbol: string) => MarkQuote | null;
  now: number;
  maxMarkAgeMs: number;
}): StopHit[] {
  const hits: StopHit[] = [];

  for (const pos of args.open) {
    if (pos.stopPrice === null || !Number.isFinite(pos.stopPrice)) {
      continue;
    }
    if (pos.exitPending) {
      continue;
    }
    const q = args.quote(pos.symbol);
    if (!q) {
      continue;
    }
    if (
      !Number.isFinite(q.t) ||
      q.t > args.now ||
      args.now - q.t > args.maxMarkAgeMs
    ) {
      continue;
    }

    if (pos.side === 'long') {
      if (Number.isFinite(q.bid) && q.bid <= pos.stopPrice) {
        hits.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          stopPrice: pos.stopPrice,
          touch: q.bid,
          quoteT: q.t,
        });
      }
    } else if (pos.side === 'short') {
      if (Number.isFinite(q.ask) && q.ask >= pos.stopPrice) {
        hits.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          stopPrice: pos.stopPrice,
          touch: q.ask,
          quoteT: q.t,
        });
      }
    }
  }

  return hits;
}

export interface TargetWatch {
  positionId: string;
  symbol: string;
  side: PositionSide;
  /** The stored target, or null/undefined for a position without one. */
  targetPrice: number | null | undefined;
  /** True while another exit of the position is on its way. */
  exitPending: boolean;
}

export interface TargetHit {
  positionId: string;
  symbol: string;
  side: PositionSide;
  targetPrice: number;
  /** The touch that reached the target: the bid for a long, the ask for a short. */
  touch: number;
  quoteT: number;
}

/**
 * The positions whose take-profit is reached on a fresh quote, in the order given. A long fires when
 * bid >= targetPrice, a short when ask <= targetPrice (the exit-side touch, so a market close at that
 * touch is at or beyond the target). Skipped as in stopExits: no target, an exit pending, no quote, a
 * quote that is not fresh (now - t > maxMarkAgeMs, or t > now), or a touch that is not finite.
 */
export function targetExits(args: {
  open: readonly TargetWatch[];
  quote: (symbol: string) => MarkQuote | null;
  now: number;
  maxMarkAgeMs: number;
}): TargetHit[] {
  const hits: TargetHit[] = [];

  for (const pos of args.open) {
    if (pos.targetPrice === null || pos.targetPrice === undefined || !Number.isFinite(pos.targetPrice)) {
      continue;
    }
    if (pos.exitPending) {
      continue;
    }
    const q = args.quote(pos.symbol);
    if (!q) {
      continue;
    }
    if (!Number.isFinite(q.t) || q.t > args.now || args.now - q.t > args.maxMarkAgeMs) {
      continue;
    }

    if (pos.side === 'long') {
      if (Number.isFinite(q.bid) && q.bid >= pos.targetPrice) {
        hits.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          targetPrice: pos.targetPrice,
          touch: q.bid,
          quoteT: q.t,
        });
      }
    } else if (pos.side === 'short') {
      if (Number.isFinite(q.ask) && q.ask <= pos.targetPrice) {
        hits.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          targetPrice: pos.targetPrice,
          touch: q.ask,
          quoteT: q.t,
        });
      }
    }
  }

  return hits;
}

export interface InfoExitParams {
  lookbackBars: number;
  minReadings: number;
  upperQ: number;
  lowerQ: number;
  /** The exit quantiles are the entry quantiles moved this far toward the centre. */
  exitShift: number;
}

export interface InfoWatch {
  positionId: string;
  symbol: string;
  side: PositionSide;
  exitPending: boolean;
}

export interface InfoReading {
  symbol: string;
  /** The reading of the signal bar (the bar that opened at barT), or null. */
  reading: number | null;
  /** Stored readings of the coin. Rows outside the window are ignored by tailCutoffs. */
  history: ReadonlyArray<{ barT: number; value: number }>;
  /** True when the window could not be read: no decision. */
  windowReadFailed: boolean;
}

export type InfoWhy =
  | 'fell_back'
  | 'crossed_zero'
  | 'inside'
  | 'no_reading'
  | 'window_failed'
  | 'short_history'
  | 'exit_pending';

export interface InfoDetail {
  positionId: string;
  symbol: string;
  side: PositionSide;
  reading: number | null;
  exitUpper: number | null;
  exitLower: number | null;
  used: number;
  decision: 'close' | 'hold';
  why: InfoWhy;
}

export interface InfoExit {
  positionId: string;
  symbol: string;
  side: PositionSide;
  reason: string;
}

/** 0.6 gives '60th', 0.4 '40th', 0.71 '71st', 0.22 '22nd', 0.13 '13th', 0.03 '3rd'. Rounds q times 100 to an integer first. */
export function percentileLabel(q: number): string {
  const n = Math.round(q * 100);
  const mod100 = Math.abs(n) % 100;
  if (mod100 >= 11 && mod100 <= 13) {
    return `${n}th`;
  }
  switch (Math.abs(n) % 10) {
    case 1:
      return `${n}st`;
    case 2:
      return `${n}nd`;
    case 3:
      return `${n}rd`;
    default:
      return `${n}th`;
  }
}

/**
 * The information exits of one bar: one detail row per open position in the order given, and one exit
 * per position that closes.
 */
export function infoExits(args: {
  params: InfoExitParams;
  barT: number;
  barMs: number;
  readings: readonly InfoReading[];
  open: readonly InfoWatch[];
}): { exits: InfoExit[]; detail: InfoDetail[] } {
  const { params, barT, barMs } = args;

  if (
    !params ||
    !Number.isFinite(barT) ||
    !Number.isFinite(barMs) ||
    barMs <= 0 ||
    barT % barMs !== 0 ||
    !Number.isInteger(params.lookbackBars) ||
    params.lookbackBars < 1 ||
    !Number.isInteger(params.minReadings) ||
    params.minReadings < 1 ||
    params.minReadings > params.lookbackBars ||
    !Number.isFinite(params.lowerQ) ||
    !Number.isFinite(params.upperQ) ||
    !(params.lowerQ > 0 && params.lowerQ < params.upperQ && params.upperQ < 1) ||
    !Number.isFinite(params.exitShift) ||
    !(params.exitShift > 0) ||
    !(params.lowerQ + params.exitShift < params.upperQ - params.exitShift)
  ) {
    throw new RangeError('Invalid infoExits arguments');
  }

  const readingBySymbol = new Map<string, InfoReading>();
  for (const r of args.readings) {
    if (!readingBySymbol.has(r.symbol)) {
      readingBySymbol.set(r.symbol, r);
    }
  }

  const exits: InfoExit[] = [];
  const detail: InfoDetail[] = [];

  for (const pos of args.open) {
    const row = readingBySymbol.get(pos.symbol);
    const reading =
      row && row.reading !== null && Number.isFinite(row.reading)
        ? row.reading
        : null;

    if (pos.exitPending) {
      detail.push({
        positionId: pos.positionId,
        symbol: pos.symbol,
        side: pos.side,
        reading,
        exitUpper: null,
        exitLower: null,
        used: 0,
        decision: 'hold',
        why: 'exit_pending',
      });
      continue;
    }

    if (!row || reading === null) {
      detail.push({
        positionId: pos.positionId,
        symbol: pos.symbol,
        side: pos.side,
        reading: null,
        exitUpper: null,
        exitLower: null,
        used: 0,
        decision: 'hold',
        why: 'no_reading',
      });
      continue;
    }

    if (row.windowReadFailed) {
      detail.push({
        positionId: pos.positionId,
        symbol: pos.symbol,
        side: pos.side,
        reading,
        exitUpper: null,
        exitLower: null,
        used: 0,
        decision: 'hold',
        why: 'window_failed',
      });
      continue;
    }

    const c = tailCutoffs(row.history, {
      barT,
      barMs,
      lookbackBars: params.lookbackBars,
      minReadings: params.minReadings,
      upperQ: params.upperQ - params.exitShift,
      lowerQ: params.lowerQ + params.exitShift,
    });

    const exitUpper = c.upper;
    const exitLower = c.lower;
    const used = c.used;

    if (exitUpper === null || exitLower === null) {
      detail.push({
        positionId: pos.positionId,
        symbol: pos.symbol,
        side: pos.side,
        reading,
        exitUpper: null,
        exitLower: null,
        used,
        decision: 'hold',
        why: 'short_history',
      });
      continue;
    }

    if (pos.side === 'long') {
      if (reading < exitUpper) {
        const reason = `reading fell back: ${reading.toFixed(2)} < ${percentileLabel(params.upperQ - params.exitShift)} pct ${exitUpper.toFixed(2)}`;
        exits.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reason,
        });
        detail.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reading,
          exitUpper,
          exitLower,
          used,
          decision: 'close',
          why: 'fell_back',
        });
      } else if (reading <= 0) {
        const reason = `reading crossed zero: ${reading.toFixed(2)}`;
        exits.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reason,
        });
        detail.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reading,
          exitUpper,
          exitLower,
          used,
          decision: 'close',
          why: 'crossed_zero',
        });
      } else {
        detail.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reading,
          exitUpper,
          exitLower,
          used,
          decision: 'hold',
          why: 'inside',
        });
      }
    } else if (pos.side === 'short') {
      if (reading > exitLower) {
        const reason = `reading fell back: ${reading.toFixed(2)} > ${percentileLabel(params.lowerQ + params.exitShift)} pct ${exitLower.toFixed(2)}`;
        exits.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reason,
        });
        detail.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reading,
          exitUpper,
          exitLower,
          used,
          decision: 'close',
          why: 'fell_back',
        });
      } else if (reading >= 0) {
        const reason = `reading crossed zero: ${reading.toFixed(2)}`;
        exits.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reason,
        });
        detail.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reading,
          exitUpper,
          exitLower,
          used,
          decision: 'close',
          why: 'crossed_zero',
        });
      } else {
        detail.push({
          positionId: pos.positionId,
          symbol: pos.symbol,
          side: pos.side,
          reading,
          exitUpper,
          exitLower,
          used,
          decision: 'hold',
          why: 'inside',
        });
      }
    }
  }

  return { exits, detail };
}
