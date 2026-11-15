import type { PositionSide } from './types';

export interface MarginConfig {
  /** Position notional divided by its initial margin. 1 means the full notional is posted. */
  leverage: number;
  /** Maintenance margin as a fraction of notional. A flat model rate, not the venue's bracket table. */
  maintenanceMarginRate: number;
  /** Fee charged on the notional at the liquidation price when a position is liquidated. */
  liquidationFeeRate: number;
}

export const MAX_LEVERAGE = 20;

function validateSide(side: unknown, argName = 'side'): asserts side is PositionSide {
  if (side !== 'long' && side !== 'short') {
    throw new RangeError(`${argName} must be 'long' or 'short'`);
  }
}

function validatePositiveFinite(value: unknown, argName: string): void {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) {
    throw new RangeError(`${argName} must be finite and > 0`);
  }
}

function validateFinite(value: unknown, argName: string): void {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new RangeError(`${argName} must be a finite number`);
  }
}

function validateLeverage(leverage: unknown, argName = 'leverage'): void {
  if (
    typeof leverage !== 'number' ||
    !Number.isFinite(leverage) ||
    leverage < 1 ||
    leverage > MAX_LEVERAGE
  ) {
    throw new RangeError(`${argName} must be finite and in [1, ${MAX_LEVERAGE}]`);
  }
}

/** Throws a RangeError unless leverage is finite in [1, MAX_LEVERAGE], maintenanceMarginRate is finite in (0, 0.5), liquidationFeeRate is finite in [0, 0.1], and 1 / leverage > maintenanceMarginRate. */
export function validateMarginConfig(config: MarginConfig): void {
  if (!config || typeof config !== 'object') {
    throw new RangeError('config must be an object');
  }

  validateLeverage(config.leverage, 'leverage');

  if (
    typeof config.maintenanceMarginRate !== 'number' ||
    !Number.isFinite(config.maintenanceMarginRate) ||
    config.maintenanceMarginRate <= 0 ||
    config.maintenanceMarginRate >= 0.5
  ) {
    throw new RangeError('maintenanceMarginRate must be finite and in (0, 0.5)');
  }

  if (
    typeof config.liquidationFeeRate !== 'number' ||
    !Number.isFinite(config.liquidationFeeRate) ||
    config.liquidationFeeRate < 0 ||
    config.liquidationFeeRate > 0.1
  ) {
    throw new RangeError('liquidationFeeRate must be finite and in [0, 0.1]');
  }

  if (1 / config.leverage <= config.maintenanceMarginRate) {
    throw new RangeError('maintenanceMarginRate must be less than 1 / leverage');
  }
}

/** Long: qty * (markPrice - entryPrice). Short: qty * (entryPrice - markPrice). */
export function unrealisedPnl(
  side: PositionSide,
  qty: number,
  entryPrice: number,
  markPrice: number,
): number {
  validateSide(side, 'side');
  validatePositiveFinite(qty, 'qty');
  validatePositiveFinite(entryPrice, 'entryPrice');
  validatePositiveFinite(markPrice, 'markPrice');

  return side === 'long'
    ? qty * (markPrice - entryPrice)
    : qty * (entryPrice - markPrice);
}

/** qty * entryPrice / leverage. */
export function initialMargin(
  qty: number,
  entryPrice: number,
  leverage: number,
): number {
  validatePositiveFinite(qty, 'qty');
  validatePositiveFinite(entryPrice, 'entryPrice');
  validateLeverage(leverage, 'leverage');

  return (qty * entryPrice) / leverage;
}

/** The isolated-margin liquidation price, or null when the formula gives a price at or below 0 (a 1x long cannot be liquidated). */
export function liquidationPrice(
  side: PositionSide,
  entryPrice: number,
  config: MarginConfig,
): number | null {
  validateSide(side, 'side');
  validatePositiveFinite(entryPrice, 'entryPrice');
  validateMarginConfig(config);

  const { leverage, maintenanceMarginRate } = config;
  const rawLiq =
    side === 'long'
      ? (entryPrice * (1 - 1 / leverage)) / (1 - maintenanceMarginRate)
      : (entryPrice * (1 + 1 / leverage)) / (1 + maintenanceMarginRate);

  return rawLiq <= 0 ? null : rawLiq;
}

/** Long: markPrice <= liq. Short: markPrice >= liq. False when liq is null. */
export function isLiquidated(
  side: PositionSide,
  markPrice: number,
  liq: number | null,
): boolean {
  validateSide(side, 'side');
  validatePositiveFinite(markPrice, 'markPrice');
  if (liq !== null) {
    validatePositiveFinite(liq, 'liq');
  }

  if (liq === null) {
    return false;
  }

  return side === 'long' ? markPrice <= liq : markPrice >= liq;
}

/** Distance from the mark to the liquidation price as a fraction of the mark. Long: (mark - liq) / mark. Short: (liq - mark) / mark. Null when liq is null. Negative once liquidated. */
export function liquidationDistance(
  side: PositionSide,
  markPrice: number,
  liq: number | null,
): number | null {
  validateSide(side, 'side');
  validatePositiveFinite(markPrice, 'markPrice');
  if (liq !== null) {
    validatePositiveFinite(liq, 'liq');
  }

  if (liq === null) {
    return null;
  }

  return side === 'long'
    ? (markPrice - liq) / markPrice
    : (liq - markPrice) / markPrice;
}

/** Funding of one settlement in quote units, positive is PAID by the position. Long: qty * markPrice * rate. Short: -qty * markPrice * rate. */
export function fundingPayment(
  side: PositionSide,
  qty: number,
  markPrice: number,
  rate: number,
): number {
  validateSide(side, 'side');
  validatePositiveFinite(qty, 'qty');
  validatePositiveFinite(markPrice, 'markPrice');
  validateFinite(rate, 'rate');

  const payment =
    side === 'long' ? qty * markPrice * rate : -qty * markPrice * rate;
  return payment === 0 ? 0 : payment;
}

/** Net result of a closed position: price profit minus fees minus funding. fees is the total paid (entry and exit), funding is the signed total (positive is paid). */
export function realisedPnlOnClose(
  side: PositionSide,
  qty: number,
  entryPrice: number,
  exitPrice: number,
  fees: number,
  funding: number,
): number {
  validateSide(side, 'side');
  validatePositiveFinite(qty, 'qty');
  validatePositiveFinite(entryPrice, 'entryPrice');
  validatePositiveFinite(exitPrice, 'exitPrice');
  validateFinite(fees, 'fees');
  validateFinite(funding, 'funding');

  const priceProfit =
    side === 'long'
      ? qty * (exitPrice - entryPrice)
      : qty * (entryPrice - exitPrice);

  const result = priceProfit - fees - funding;
  return result === 0 ? 0 : result;
}

/** Fee of a liquidation: qty * liq * liquidationFeeRate. */
export function liquidationFee(
  qty: number,
  liq: number,
  config: MarginConfig,
): number {
  validatePositiveFinite(qty, 'qty');
  validatePositiveFinite(liq, 'liq');
  validateMarginConfig(config);

  return qty * liq * config.liquidationFeeRate;
}

export interface PositionMark {
  side: PositionSide;
  qty: number;
  entryPrice: number;
  /** Price the position is valued at. The engine uses the mid of the perpetual's best bid and ask. */
  markPrice: number;
  /** Fees paid so far on this open position. */
  feesPaid: number;
  /** Funding paid so far on this open position, signed, positive is paid. */
  fundingPaid: number;
  leverage: number;
}

export interface BookAccount {
  /** startBalance plus the realised result of closed positions, minus fees and funding already paid on open positions. */
  walletBalance: number;
  unrealisedPnl: number;
  /** walletBalance + unrealisedPnl. */
  equity: number;
  /** Sum of qty * markPrice over open positions, longs and shorts added, never netted. */
  openNotional: number;
  /** Sum of initial margins of open positions. */
  marginUsed: number;
  /** equity - marginUsed. */
  freeMargin: number;
  /** openNotional / equity, or null when equity is not above 0. */
  effectiveLeverage: number | null;
}

/** The account of one book. realisedClosed is the sum of realisedPnl over its closed positions (already net of their fees and funding). */
export function bookAccount(
  startBalance: number,
  realisedClosed: number,
  open: readonly PositionMark[],
): BookAccount {
  validatePositiveFinite(startBalance, 'startBalance');
  validateFinite(realisedClosed, 'realisedClosed');
  if (!Array.isArray(open)) {
    throw new RangeError('open must be an array');
  }

  let totalFeesPaid = 0;
  let totalFundingPaid = 0;
  let totalUnrealised = 0;
  let totalOpenNotional = 0;
  let totalMarginUsed = 0;

  for (const pos of open) {
    if (!pos || typeof pos !== 'object') {
      throw new RangeError('position must be an object');
    }
    validateSide(pos.side, 'side');
    validatePositiveFinite(pos.qty, 'qty');
    validatePositiveFinite(pos.entryPrice, 'entryPrice');
    validatePositiveFinite(pos.markPrice, 'markPrice');
    validateFinite(pos.feesPaid, 'feesPaid');
    validateFinite(pos.fundingPaid, 'fundingPaid');
    validateLeverage(pos.leverage, 'leverage');

    totalFeesPaid += pos.feesPaid;
    totalFundingPaid += pos.fundingPaid;

    totalUnrealised += unrealisedPnl(
      pos.side,
      pos.qty,
      pos.entryPrice,
      pos.markPrice,
    );
    totalOpenNotional += pos.qty * pos.markPrice;
    totalMarginUsed += initialMargin(pos.qty, pos.entryPrice, pos.leverage);
  }

  const walletBalance =
    startBalance + realisedClosed - totalFeesPaid - totalFundingPaid;
  const equity = walletBalance + totalUnrealised;
  const freeMargin = equity - totalMarginUsed;
  const effectiveLeverage =
    equity > 0 ? (open.length === 0 ? 0 : totalOpenNotional / equity) : null;

  return {
    walletBalance,
    unrealisedPnl: totalUnrealised,
    equity,
    openNotional: totalOpenNotional,
    marginUsed: totalMarginUsed,
    freeMargin,
    effectiveLeverage,
  };
}
