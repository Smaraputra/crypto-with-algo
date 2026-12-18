import { roundPrice } from '@/lib/trade-plan/venue';
import type { MarkQuote } from './engine-account';
import type { PositionSide } from './types';

/** The trail of a managed plan: it starts once the best price is `activateUnits` units in favour, and then follows it `distanceUnits` units behind. */
export interface TrailPlan {
  activateUnits: number;
  distanceUnits: number;
}

/** What a position with a trail carries. Written at the fill, changed only by `trailStops`. */
export interface TrailState {
  /** One unit as a PRICE distance (the entry stop distance divided by its units), above 0. */
  unit: number;
  /** The best exit-side touch seen since the fill: the highest bid for a long, the lowest ask for a short. Starts at the fill price. */
  best: number;
}

export interface TrailWatch {
  positionId: string;
  symbol: string;
  side: PositionSide;
  entryPrice: number;
  /** The stop as stored now. */
  stopPrice: number;
  trail: TrailState;
  /** True while another exit of the position is on its way: nothing is changed then. */
  exitPending: boolean;
}

export interface TrailMove {
  positionId: string;
  symbol: string;
  side: PositionSide;
  /** The new best touch (equal to the old one when only... it never is: a move is returned only when best or stop changed). */
  best: number;
  /** The new stop, on the tick. Equal to the old stop while the trail is not active. */
  stopPrice: number;
  /** True when the stop moved in this call. */
  stopMoved: boolean;
  /** True once the best price is at least activateUnits units in favour. */
  active: boolean;
  quoteT: number;
}

/** Throws RangeError unless both numbers are finite and above 0. */
export function assertTrailPlan(plan: TrailPlan): void {
  if (
    !plan ||
    typeof plan !== 'object' ||
    !Number.isFinite(plan.activateUnits) ||
    plan.activateUnits <= 0 ||
    !Number.isFinite(plan.distanceUnits) ||
    plan.distanceUnits <= 0
  ) {
    throw new RangeError('activateUnits and distanceUnits must be finite and above 0');
  }
}

/** The trail state of a fresh fill: unit = |fillPrice - stopPrice| / stopUnits, best = fillPrice. Throws RangeError when a number is not finite, not above 0, or the unit comes out 0. */
export function initialTrail(args: { fillPrice: number; stopPrice: number; stopUnits: number }): TrailState {
  const { fillPrice, stopPrice, stopUnits } = args;
  if (
    !Number.isFinite(fillPrice) ||
    fillPrice <= 0 ||
    !Number.isFinite(stopPrice) ||
    stopPrice <= 0 ||
    !Number.isFinite(stopUnits) ||
    stopUnits <= 0
  ) {
    throw new RangeError('fillPrice, stopPrice and stopUnits must be finite and above 0');
  }
  const unit = Math.abs(fillPrice - stopPrice) / stopUnits;
  if (!Number.isFinite(unit) || unit <= 0) {
    throw new RangeError('unit must be finite and above 0');
  }
  return { unit, best: fillPrice };
}

/** The positions whose best touch or stop changes on a fresh quote, in the order given. */
export function trailStops(args: {
  open: readonly TrailWatch[];
  plan: TrailPlan;
  quote: (symbol: string) => MarkQuote | null;
  /** The venue's price tick of a coin, or undefined when unknown (the position is then skipped). */
  tickOf: (symbol: string) => number | undefined;
  now: number;
  maxMarkAgeMs: number;
}): TrailMove[] {
  if (
    !args.plan ||
    !Number.isFinite(args.plan.activateUnits) ||
    args.plan.activateUnits <= 0 ||
    !Number.isFinite(args.plan.distanceUnits) ||
    args.plan.distanceUnits <= 0
  ) {
    return [];
  }

  const moves: TrailMove[] = [];

  for (const pos of args.open) {
    if (pos.exitPending) {
      continue;
    }
    if (
      !pos.trail ||
      !Number.isFinite(pos.trail.unit) ||
      pos.trail.unit <= 0 ||
      !Number.isFinite(pos.trail.best) ||
      pos.trail.best <= 0 ||
      !Number.isFinite(pos.stopPrice) ||
      pos.stopPrice <= 0 ||
      !Number.isFinite(pos.entryPrice) ||
      pos.entryPrice <= 0
    ) {
      continue;
    }

    const q = args.quote(pos.symbol);
    if (!q || typeof q !== 'object') {
      continue;
    }
    if (
      !Number.isFinite(q.t) ||
      q.t > args.now ||
      args.now - q.t > args.maxMarkAgeMs
    ) {
      continue;
    }

    const tick = args.tickOf(pos.symbol);
    if (tick === undefined || !Number.isFinite(tick) || tick <= 0) {
      continue;
    }

    const touch = pos.side === 'long' ? q.bid : q.ask;
    if (!Number.isFinite(touch) || touch <= 0) {
      continue;
    }

    const newBest = pos.side === 'long' ? Math.max(pos.trail.best, touch) : Math.min(pos.trail.best, touch);
    const favour = pos.side === 'long' ? newBest - pos.entryPrice : pos.entryPrice - newBest;

    const threshold = args.plan.activateUnits * pos.trail.unit;
    const tolerance = 1e-9 * pos.trail.unit;
    const active = favour >= threshold - tolerance;

    let newStop = pos.stopPrice;
    if (active) {
      const candidate = pos.side === 'long'
        ? newBest - args.plan.distanceUnits * pos.trail.unit
        : newBest + args.plan.distanceUnits * pos.trail.unit;
      const roundedCandidate = roundPrice(candidate, tick);
      newStop = pos.side === 'long'
        ? Math.max(pos.stopPrice, roundedCandidate)
        : Math.min(pos.stopPrice, roundedCandidate);
    }

    const bestChanged = newBest !== pos.trail.best;
    const stopMoved = newStop !== pos.stopPrice;

    if (!bestChanged && !stopMoved) {
      continue;
    }

    moves.push({
      positionId: pos.positionId,
      symbol: pos.symbol,
      side: pos.side,
      best: newBest,
      stopPrice: newStop,
      stopMoved,
      active,
      quoteT: q.t,
    });
  }

  return moves;
}
