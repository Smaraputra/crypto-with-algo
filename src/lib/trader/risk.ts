import type { OrderRole } from './types';

/** Hard caps of one book. Notionals are in quote units (USDT). */
export interface RiskCaps {
  /** Largest sum of open and pending-entry notionals, as a multiple of equity. */
  maxGrossExposure: number;
  /** Largest notional of a single order. */
  maxOrderNotional: number;
  /** Largest number of open positions plus pending entries. */
  maxOpenPositions: number;
  /** Entries stop for the rest of the UTC day once the day's loss reaches this fraction of the equity at the day's start. Positive, for example 0.05. */
  dailyLossStop: number;
}

/** What the engine knows about one book when it wants to place an order. */
export interface RiskState {
  /** Current equity of the book, marked to market. */
  equity: number;
  /** Equity at 00:00 UTC of the current day. */
  equityAtDayStart: number;
  /** Sum of the notionals of open positions. */
  openNotional: number;
  /** Sum of the notionals of resting entry orders. */
  pendingEntryNotional: number;
  openPositions: number;
  pendingEntries: number;
  paused: boolean;
  killed: boolean;
}

export interface RiskOrder {
  role: OrderRole;
  /** Price times quantity of the order. */
  notional: number;
}

export const RISK_BLOCK_REASONS = [
  'invalid_caps',
  'invalid_state',
  'invalid_order',
  'killed',
  'paused',
  'daily_loss_stop',
  'no_equity',
  'order_notional_cap',
  'open_positions_cap',
  'gross_exposure_cap',
] as const;
export type RiskBlockReason = (typeof RISK_BLOCK_REASONS)[number];

export type RiskDecision =
  | { allow: true }
  | { allow: false; reason: RiskBlockReason; detail: string };

/** True when the day's loss has reached the stop: equityAtDayStart > 0 and (equityAtDayStart - equity) / equityAtDayStart >= dailyLossStop. */
export function dailyLossStopHit(
  state: Pick<RiskState, 'equity' | 'equityAtDayStart'>,
  caps: Pick<RiskCaps, 'dailyLossStop'>,
): boolean {
  if (!Number.isFinite(state.equityAtDayStart) || state.equityAtDayStart <= 0) {
    return false;
  }
  const lossFraction = (state.equityAtDayStart - state.equity) / state.equityAtDayStart;
  return lossFraction >= caps.dailyLossStop;
}

export function checkOrder(order: RiskOrder, state: RiskState, caps: RiskCaps): RiskDecision {
  // 3. invalid_order
  if (!Number.isFinite(order.notional) || order.notional <= 0) {
    return {
      allow: false,
      reason: 'invalid_order',
      detail: `order notional ${order.notional} must be positive finite`,
    };
  }
  if (order.role !== 'entry' && order.role !== 'exit') {
    return {
      allow: false,
      reason: 'invalid_order',
      detail: `order role ${String(order.role)} is invalid`,
    };
  }

  // 4. killed
  if (state.killed) {
    return {
      allow: false,
      reason: 'killed',
      detail: 'trading is killed',
    };
  }

  // An exit only reduces risk, so it is judged before the caps and the state are even validated:
  // a broken cap or a NaN in the book state must never trap an open position.
  // 5. exit allowed
  if (order.role === 'exit') {
    return { allow: true };
  }

  // 1. invalid_caps
  if (!Number.isFinite(caps.maxGrossExposure) || caps.maxGrossExposure <= 0) {
    return {
      allow: false,
      reason: 'invalid_caps',
      detail: `maxGrossExposure ${caps.maxGrossExposure} must be a positive finite number`,
    };
  }
  if (!Number.isFinite(caps.maxOrderNotional) || caps.maxOrderNotional <= 0) {
    return {
      allow: false,
      reason: 'invalid_caps',
      detail: `maxOrderNotional ${caps.maxOrderNotional} must be a positive finite number`,
    };
  }
  if (
    !Number.isFinite(caps.maxOpenPositions) ||
    !Number.isInteger(caps.maxOpenPositions) ||
    caps.maxOpenPositions < 1
  ) {
    return {
      allow: false,
      reason: 'invalid_caps',
      detail: `maxOpenPositions ${caps.maxOpenPositions} must be an integer >= 1`,
    };
  }
  if (
    !Number.isFinite(caps.dailyLossStop) ||
    caps.dailyLossStop <= 0 ||
    caps.dailyLossStop > 1
  ) {
    return {
      allow: false,
      reason: 'invalid_caps',
      detail: `dailyLossStop ${caps.dailyLossStop} must be in range (0, 1]`,
    };
  }

  // 2. invalid_state
  if (!Number.isFinite(state.equity)) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `equity ${state.equity} must be finite`,
    };
  }
  if (!Number.isFinite(state.equityAtDayStart)) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `equityAtDayStart ${state.equityAtDayStart} must be finite`,
    };
  }
  if (!Number.isFinite(state.openNotional) || state.openNotional < 0) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `openNotional ${state.openNotional} must be >= 0`,
    };
  }
  if (!Number.isFinite(state.pendingEntryNotional) || state.pendingEntryNotional < 0) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `pendingEntryNotional ${state.pendingEntryNotional} must be >= 0`,
    };
  }
  if (
    !Number.isFinite(state.openPositions) ||
    !Number.isInteger(state.openPositions) ||
    state.openPositions < 0
  ) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `openPositions ${state.openPositions} must be an integer >= 0`,
    };
  }
  if (
    !Number.isFinite(state.pendingEntries) ||
    !Number.isInteger(state.pendingEntries) ||
    state.pendingEntries < 0
  ) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `pendingEntries ${state.pendingEntries} must be an integer >= 0`,
    };
  }

  // 6. paused
  if (state.paused) {
    return {
      allow: false,
      reason: 'paused',
      detail: 'trading is paused',
    };
  }

  // 7. daily_loss_stop
  if (dailyLossStopHit(state, caps)) {
    const lossFraction = (state.equityAtDayStart - state.equity) / state.equityAtDayStart;
    return {
      allow: false,
      reason: 'daily_loss_stop',
      detail: `daily loss ${lossFraction} reached stop ${caps.dailyLossStop}`,
    };
  }

  // 8. no_equity
  if (state.equity <= 0) {
    return {
      allow: false,
      reason: 'no_equity',
      detail: `equity ${state.equity} is <= 0`,
    };
  }

  // 9. order_notional_cap
  if (order.notional > caps.maxOrderNotional) {
    return {
      allow: false,
      reason: 'order_notional_cap',
      detail: `order notional ${order.notional} above cap ${caps.maxOrderNotional}`,
    };
  }

  // 10. open_positions_cap
  const projectedPositions = state.openPositions + state.pendingEntries + 1;
  if (projectedPositions > caps.maxOpenPositions) {
    return {
      allow: false,
      reason: 'open_positions_cap',
      detail: `projected open positions ${projectedPositions} above cap ${caps.maxOpenPositions}`,
    };
  }

  // 11. gross_exposure_cap
  const projectedExposure = state.openNotional + state.pendingEntryNotional + order.notional;
  const maxExposureLimit = caps.maxGrossExposure * state.equity;
  if (projectedExposure > maxExposureLimit) {
    return {
      allow: false,
      reason: 'gross_exposure_cap',
      detail: `projected gross exposure ${projectedExposure} above cap ${maxExposureLimit}`,
    };
  }

  // 12. allow
  return { allow: true };
}
