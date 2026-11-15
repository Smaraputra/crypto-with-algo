import { roundToStep } from '@/lib/execution/binance-demo';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { OrderType, PositionSide } from './types';

/** What a rule wants. The engine turns an intent into an order after sizing and the risk check. */
export interface EnterIntent {
  kind: 'enter';
  ruleId: string;
  symbol: string;
  side: PositionSide;
  orderType: OrderType;
  /** Open time of the bar whose close produced the signal. */
  signalBarT: number;
  /** The reading that produced the signal. */
  score: number;
  /** Close the position at or after this time. */
  timeStopAt: number;
  /** In words, for the explain query. */
  reason: string;
}

export interface ExitIntent {
  kind: 'exit';
  ruleId: string;
  symbol: string;
  positionId: string;
  orderType: OrderType;
  reason: string;
}

export type RuleIntent = EnterIntent | ExitIntent;

export const SIZING_SKIP_REASONS = [
  'invalid_input',
  'not_trading',
  'below_min_qty',
  'below_min_notional',
] as const;
export type SizingSkipReason = (typeof SIZING_SKIP_REASONS)[number];

export interface SizingInput {
  /** Marked equity of the book. */
  equity: number;
  /** Fraction of equity posted as margin for one position, for example 0.1. */
  sizeFraction: number;
  /** Leverage of the book. Notional is margin times leverage. */
  leverage: number;
  /** Reference price: the ask for a buy, the bid for a sell. */
  price: number;
  orderType: OrderType;
  filter: ParsedVenueFilter;
}

export type SizingResult =
  | { ok: true; qty: number; notional: number; margin: number }
  | { ok: false; reason: SizingSkipReason; detail: string };

export function sizeEntry(input: SizingInput): SizingResult {
  if (
    !input ||
    !input.filter ||
    !Number.isFinite(input.equity) ||
    input.equity <= 0 ||
    !Number.isFinite(input.sizeFraction) ||
    input.sizeFraction <= 0 ||
    input.sizeFraction > 1 ||
    !Number.isFinite(input.leverage) ||
    input.leverage < 1 ||
    !Number.isFinite(input.price) ||
    input.price <= 0 ||
    !Number.isFinite(input.filter.stepSize) ||
    input.filter.stepSize <= 0 ||
    !Number.isFinite(input.filter.minQty) ||
    input.filter.minQty < 0 ||
    !Number.isFinite(input.filter.minNotional) ||
    input.filter.minNotional < 0 ||
    (input.filter.marketStepSize !== undefined &&
      (!Number.isFinite(input.filter.marketStepSize) || input.filter.marketStepSize <= 0)) ||
    (input.filter.marketMinQty !== undefined &&
      (!Number.isFinite(input.filter.marketMinQty) || input.filter.marketMinQty < 0))
  ) {
    return {
      ok: false,
      reason: 'invalid_input',
      detail: `invalid input: equity=${input?.equity}, sizeFraction=${input?.sizeFraction}, leverage=${input?.leverage}, price=${input?.price}, stepSize=${input?.filter?.stepSize}, minQty=${input?.filter?.minQty}, minNotional=${input?.filter?.minNotional}`,
    };
  }

  if (input.filter.status !== 'TRADING') {
    return {
      ok: false,
      reason: 'not_trading',
      detail: `symbol ${input.filter.symbol} status is ${input.filter.status}, expected TRADING`,
    };
  }

  const targetNotional = input.equity * input.sizeFraction * input.leverage;
  const isMarket = input.orderType === 'market';
  const step = isMarket
    ? (input.filter.marketStepSize ?? input.filter.stepSize)
    : input.filter.stepSize;
  const minQty = isMarket
    ? (input.filter.marketMinQty ?? input.filter.minQty)
    : input.filter.minQty;

  const qty = roundToStep(targetNotional / input.price, step);

  if (qty <= 0 || qty < minQty) {
    return {
      ok: false,
      reason: 'below_min_qty',
      detail: `quantity ${qty} is below minimum ${minQty} (step ${step})`,
    };
  }

  const notional = qty * input.price;
  if (notional < input.filter.minNotional) {
    return {
      ok: false,
      reason: 'below_min_notional',
      detail: `notional ${notional} is below minimum notional ${input.filter.minNotional}`,
    };
  }

  return {
    ok: true,
    qty,
    notional,
    margin: notional / input.leverage,
  };
}
