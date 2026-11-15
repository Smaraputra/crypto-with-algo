import type { OrderSide, PositionSide } from './types';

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
  /** Lowest marked equity of the book since 00:00 UTC of the current day, the current value included. */
  dayLowEquity: number;
  /** Sum over open positions of absolute quantity times mark price. Never a net of longs against shorts. */
  openNotional: number;
  /** Sum of price times quantity of resting entry orders. */
  pendingEntryNotional: number;
  openPositions: number;
  pendingEntries: number;
  paused: boolean;
  killed: boolean;
}

/** The stored position an exit acts on. */
export interface RiskPosition {
  side: PositionSide;
  qty: number;
  /** Quantity of exit orders already resting against this position. */
  pendingExitQty: number;
}

export type RiskOrder =
  | { role: 'entry'; notional: number }
  | { role: 'exit'; side: OrderSide; qty: number; position: RiskPosition | null };

export const RISK_BLOCK_REASONS = [
  'invalid_order',
  'killed',
  'exit_not_reducing',
  'invalid_caps',
  'invalid_state',
  'paused',
  'daily_loss_stop',
  'order_notional_cap',
  'open_positions_cap',
  'gross_exposure_cap',
] as const;
export type RiskBlockReason = (typeof RISK_BLOCK_REASONS)[number];

export type RiskDecision =
  | { allow: true }
  | { allow: false; reason: RiskBlockReason; detail: string };

/** True when equityAtDayStart > 0 and (equityAtDayStart - min(equity, dayLowEquity)) / equityAtDayStart >= dailyLossStop. A non-finite input gives false. */
export function dailyLossStopHit(
  state: Pick<RiskState, 'equity' | 'equityAtDayStart' | 'dayLowEquity'>,
  caps: Pick<RiskCaps, 'dailyLossStop'>,
): boolean {
  if (
    !Number.isFinite(state.equityAtDayStart) ||
    !Number.isFinite(state.equity) ||
    !Number.isFinite(state.dayLowEquity) ||
    !Number.isFinite(caps.dailyLossStop) ||
    state.equityAtDayStart <= 0
  ) {
    return false;
  }
  const lowest = Math.min(state.equity, state.dayLowEquity);
  const lossFraction = (state.equityAtDayStart - lowest) / state.equityAtDayStart;
  return lossFraction >= caps.dailyLossStop;
}

/** The state after an ALLOWED order is placed, as a new object: an entry adds its notional to pendingEntryNotional and 1 to pendingEntries, an exit changes nothing. The caller checks the next order against the returned state. */
export function applyAllowed(state: RiskState, order: RiskOrder): RiskState {
  if (order.role === 'entry') {
    return {
      ...state,
      pendingEntryNotional: state.pendingEntryNotional + order.notional,
      pendingEntries: state.pendingEntries + 1,
    };
  }
  return { ...state };
}

export function checkOrder(order: RiskOrder, state: RiskState, caps: RiskCaps): RiskDecision {
  // 1. invalid_order
  if (order.role !== 'entry' && order.role !== 'exit') {
    return {
      allow: false,
      reason: 'invalid_order',
      detail: `order role ${String((order as { role?: unknown }).role)} is invalid`,
    };
  }
  if (order.role === 'entry') {
    if (!Number.isFinite(order.notional) || order.notional <= 0) {
      return {
        allow: false,
        reason: 'invalid_order',
        detail: `order notional ${order.notional} must be positive finite`,
      };
    }
  } else {
    if (order.side !== 'buy' && order.side !== 'sell') {
      return {
        allow: false,
        reason: 'invalid_order',
        detail: `exit side ${String(order.side)} must be buy or sell`,
      };
    }
    if (!Number.isFinite(order.qty) || order.qty <= 0) {
      return {
        allow: false,
        reason: 'invalid_order',
        detail: `exit qty ${order.qty} must be positive finite`,
      };
    }
  }

  // 2. killed: unless state.killed === false. Any other value blocks every order.
  if (state.killed !== false) {
    return {
      allow: false,
      reason: 'killed',
      detail: 'trading is killed',
    };
  }

  // 3. Exit: decided here and nothing below applies to it.
  if (order.role === 'exit') {
    const pos = order.position;
    const isPosValid =
      pos !== null &&
      (pos.side === 'long' || pos.side === 'short') &&
      Number.isFinite(pos.qty) &&
      pos.qty > 0 &&
      Number.isFinite(pos.pendingExitQty) &&
      pos.pendingExitQty >= 0;

    if (!isPosValid) {
      return {
        allow: false,
        reason: 'exit_not_reducing',
        detail: 'exit requires a valid open position',
      };
    }

    const isOppositeSide =
      (pos.side === 'long' && order.side === 'sell') ||
      (pos.side === 'short' && order.side === 'buy');

    if (!isOppositeSide) {
      return {
        allow: false,
        reason: 'exit_not_reducing',
        detail: `exit side ${order.side} is not opposite to position side ${pos.side}`,
      };
    }

    const maxAllowedQty = pos.qty - pos.pendingExitQty + pos.qty * 1e-9;
    if (order.qty > maxAllowedQty) {
      return {
        allow: false,
        reason: 'exit_not_reducing',
        detail: `exit qty ${order.qty} exceeds remaining reducible quantity ${pos.qty - pos.pendingExitQty}`,
      };
    }

    return { allow: true };
  }

  // 4. invalid_caps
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

  // 5. invalid_state
  if (!Number.isFinite(state.equity)) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `equity ${state.equity} must be finite`,
    };
  }
  if (!Number.isFinite(state.equityAtDayStart) || state.equityAtDayStart <= 0) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `equityAtDayStart ${state.equityAtDayStart} must be positive finite`,
    };
  }
  if (!Number.isFinite(state.dayLowEquity)) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: `dayLowEquity ${state.dayLowEquity} must be finite`,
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

  // 6. paused: unless state.paused === false
  if (state.paused !== false) {
    return {
      allow: false,
      reason: 'paused',
      detail: 'trading is paused',
    };
  }

  // 7. daily_loss_stop
  if (dailyLossStopHit(state, caps)) {
    const lowest = Math.min(state.equity, state.dayLowEquity);
    const lossFraction = (state.equityAtDayStart - lowest) / state.equityAtDayStart;
    return {
      allow: false,
      reason: 'daily_loss_stop',
      detail: `daily loss ${lossFraction} reached stop ${caps.dailyLossStop}`,
    };
  }

  // 8. order_notional_cap
  if (order.notional > caps.maxOrderNotional) {
    return {
      allow: false,
      reason: 'order_notional_cap',
      detail: `order notional ${order.notional} above cap ${caps.maxOrderNotional}`,
    };
  }

  // 9. open_positions_cap
  const projectedPositions = state.openPositions + state.pendingEntries + 1;
  if (projectedPositions > caps.maxOpenPositions) {
    return {
      allow: false,
      reason: 'open_positions_cap',
      detail: `projected open positions ${projectedPositions} above cap ${caps.maxOpenPositions}`,
    };
  }

  // 10. gross_exposure_cap
  const projectedExposure = state.openNotional + state.pendingEntryNotional + order.notional;
  const maxExposureLimit = caps.maxGrossExposure * state.equity;
  if (projectedExposure > maxExposureLimit) {
    return {
      allow: false,
      reason: 'gross_exposure_cap',
      detail: `projected gross exposure ${projectedExposure} above cap ${maxExposureLimit}`,
    };
  }

  // 11. Otherwise
  return { allow: true };
}
