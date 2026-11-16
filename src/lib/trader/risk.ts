import type { OrderSide, PositionSide, PositionStatus } from './types';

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
  /** Symbols of this book that hold an open position or a resting entry order. One-way mode: one position per symbol per book. */
  busySymbols: readonly string[];
}

/** The stored position an exit acts on. */
export interface RiskPosition {
  symbol: string;
  status: PositionStatus;
  side: PositionSide;
  qty: number;
  /** Quantity of exit orders already resting against this position. */
  pendingExitQty: number;
}

export type RiskOrder =
  | { role: 'entry'; symbol: string; notional: number }
  | { role: 'exit'; symbol: string; side: OrderSide; qty: number; position: RiskPosition | null };

export const RISK_BLOCK_REASONS = [
  'invalid_order',
  'killed',
  'exit_not_reducing',
  'invalid_caps',
  'invalid_state',
  'paused',
  'daily_loss_stop',
  'symbol_busy',
  'order_notional_cap',
  'open_positions_cap',
  'gross_exposure_cap',
] as const;
export type RiskBlockReason = (typeof RISK_BLOCK_REASONS)[number];

export type RiskDecision =
  | { allow: true }
  | { allow: false; reason: RiskBlockReason; detail: string };

const operatorFlattens = new WeakSet<object>();
// Captured at load, so a later patch of WeakSet.prototype cannot forge or hide the marker.
const weakSetHas = WeakSet.prototype.has;
const weakSetAdd = WeakSet.prototype.add;
const weakSetDelete = WeakSet.prototype.delete;

const SYMBOL_PATTERN = /^[A-Z0-9]{2,30}$/;

function isValidSymbol(symbol: unknown): symbol is string {
  return typeof symbol === 'string' && SYMBOL_PATTERN.test(symbol);
}

function isValidOpenPosition(pos: RiskPosition | null | undefined): pos is RiskPosition {
  return (
    pos != null &&
    isValidSymbol(pos.symbol) &&
    pos.status === 'open' &&
    (pos.side === 'long' || pos.side === 'short') &&
    Number.isFinite(pos.qty) &&
    pos.qty > 0 &&
    Number.isFinite(pos.pendingExitQty) &&
    pos.pendingExitQty >= 0
  );
}

/**
 * The reduce-only close of a stored position that still passes while the engine is killed.
 * Only the operator flatten handler may call it, a rule module must never import it.
 * Build it immediately before the check, from the position as it stands after this tick's
 * applied exits. Check it once, place it once, then call consumeOperatorFlatten. Never queue,
 * retry or reuse one: it carries the position it was built from, not the current one.
 */
export function buildOperatorFlatten(position: RiskPosition): RiskOrder | null {
  if (position == null) {
    return null;
  }
  // Each field is read once into a snapshot. The checks and the order use the snapshot only,
  // so an input whose fields change between two reads cannot pass with other values.
  const snapshot: RiskPosition = Object.freeze({
    symbol: position.symbol,
    status: position.status,
    side: position.side,
    qty: position.qty,
    pendingExitQty: position.pendingExitQty,
  });
  if (!isValidOpenPosition(snapshot)) {
    return null;
  }
  const remaining = snapshot.qty - snapshot.pendingExitQty;
  const tol = snapshot.qty * 1e-9;
  if (remaining <= tol) {
    return null;
  }
  const side: OrderSide = snapshot.side === 'long' ? 'sell' : 'buy';
  const order: RiskOrder = Object.freeze({
    role: 'exit',
    symbol: snapshot.symbol,
    side,
    qty: remaining,
    position: snapshot,
  });
  weakSetAdd.call(operatorFlattens, order);
  return order;
}

export function isOperatorFlatten(order: RiskOrder): boolean {
  return order != null && typeof order === 'object' && weakSetHas.call(operatorFlattens, order);
}

/**
 * Removes the operator flatten marker from an order, so it passes a killed check at most once.
 * The caller consumes the marker when it places the order. Returns true when the order carried it.
 */
export function consumeOperatorFlatten(order: RiskOrder): boolean {
  if (order == null || typeof order !== 'object') {
    return false;
  }
  return weakSetDelete.call(operatorFlattens, order);
}

/**
 * True when the daily loss stop has been reached or on broken input.
 * A broken input counts as hit, so a caller that cancels resting entries
 * on a hit also cancels them on broken state.
 * Returns true when any of equityAtDayStart, equity, dayLowEquity, dailyLossStop
 * is not finite, when equityAtDayStart <= 0, or when dailyLossStop is not in (0, 1].
 * Otherwise returns true when
 * (equityAtDayStart - min(equity, dayLowEquity)) / equityAtDayStart >= dailyLossStop.
 */
export function dailyLossStopHit(
  state: Pick<RiskState, 'equity' | 'equityAtDayStart' | 'dayLowEquity'>,
  caps: Pick<RiskCaps, 'dailyLossStop'>,
): boolean {
  if (state == null || caps == null) {
    return true;
  }
  if (
    !Number.isFinite(state.equityAtDayStart) ||
    !Number.isFinite(state.equity) ||
    !Number.isFinite(state.dayLowEquity) ||
    !Number.isFinite(caps.dailyLossStop) ||
    state.equityAtDayStart <= 0 ||
    caps.dailyLossStop <= 0 ||
    caps.dailyLossStop > 1
  ) {
    return true;
  }
  const lowest = Math.min(state.equity, state.dayLowEquity);
  const lossFraction = (state.equityAtDayStart - lowest) / state.equityAtDayStart;
  return lossFraction >= caps.dailyLossStop;
}

/**
 * The state after an ALLOWED order is placed, as a new object.
 * An entry adds its notional to pendingEntryNotional, 1 to pendingEntries,
 * and appends its symbol to busySymbols. An exit returns an unchanged copy.
 * The caller checks the next order against the returned state.
 */
export function applyAllowed(state: RiskState, order: RiskOrder): RiskState {
  if (order.role === 'entry') {
    return {
      ...state,
      pendingEntryNotional: state.pendingEntryNotional + order.notional,
      pendingEntries: state.pendingEntries + 1,
      busySymbols: [...state.busySymbols, order.symbol],
    };
  }
  return { ...state };
}

/**
 * The position after an ALLOWED exit order is placed, as a new object.
 * For an exit order on the position's own symbol, pendingExitQty increases by order.qty.
 * For an entry order, or an exit on another symbol, an unchanged copy is returned.
 * The caller checks the next exit of the same tick against the returned position,
 * and on every new tick it rebuilds pendingExitQty from the resting exit orders.
 */
export function applyAllowedExit(position: RiskPosition, order: RiskOrder): RiskPosition {
  if (order.role === 'exit' && order.symbol === position.symbol) {
    return {
      ...position,
      pendingExitQty: position.pendingExitQty + order.qty,
    };
  }
  return { ...position };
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

  if (!isValidSymbol(order.symbol)) {
    return {
      allow: false,
      reason: 'invalid_order',
      detail: `order symbol ${typeof order.symbol === 'string' ? JSON.stringify(order.symbol) : typeof order.symbol} must match ${SYMBOL_PATTERN.source}`,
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

  // 2. killed: unless state.killed === false. Only an unconsumed operator flatten goes on to step 3.
  if (state.killed !== false && !isOperatorFlatten(order)) {
    return {
      allow: false,
      reason: 'killed',
      detail: 'trading is killed',
    };
  }

  // 3. Exit: decided here, nothing below applies to it.
  if (order.role === 'exit') {
    const pos = order.position;
    if (!isValidOpenPosition(pos)) {
      return {
        allow: false,
        reason: 'exit_not_reducing',
        detail: 'exit requires a valid open position',
      };
    }

    if (pos.symbol !== order.symbol) {
      return {
        allow: false,
        reason: 'exit_not_reducing',
        detail: `exit symbol ${order.symbol} does not match position symbol ${pos.symbol}`,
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

    const remaining = pos.qty - pos.pendingExitQty;
    const tol = pos.qty * 1e-9;
    if (remaining <= tol) {
      return {
        allow: false,
        reason: 'exit_not_reducing',
        detail: 'nothing left to reduce',
      };
    }

    if (order.qty > remaining + tol) {
      return {
        allow: false,
        reason: 'exit_not_reducing',
        detail: `exit qty ${order.qty} exceeds remaining reducible quantity ${remaining}`,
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
  if (!Array.isArray(state.busySymbols) || !state.busySymbols.every((s) => typeof s === 'string')) {
    return {
      allow: false,
      reason: 'invalid_state',
      detail: 'busySymbols must be an array of strings',
    };
  }

  // 6. paused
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

  // 8. symbol_busy
  if (state.busySymbols.includes(order.symbol)) {
    return {
      allow: false,
      reason: 'symbol_busy',
      detail: `symbol ${order.symbol} is busy`,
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

  return { allow: true };
}
