import type { LiveCloseCause, LiveOrderRecord, LiveTradeRecord } from './types';

/** How a follower trade closed, in words. One map for the Telegram close reply and the web trail. */
export const LIVE_CLOSE_CAUSE_WORDS: Record<LiveCloseCause, string> = {
  paper_exit: 'with the paper exit',
  stop_fired: 'venue stop fired before the paper exit',
  stop_through: 'stop already through at placement',
  stop_refused: 'stop refused',
  no_stop_timeout: 'no stop in time',
  liq_inside_stop: 'liquidation inside the stop',
  liquidated: 'liquidated',
  flatten: 'flatten',
};

export interface LiveTradeFigures {
  /** The leverage the venue confirmed, else the planned one; null when neither. */
  leverage: number | null;
  leverageBasis: 'confirmed' | 'planned' | null;
  /** Initial margin: entry.qty * entry.avgPrice / leverageConfirmed when filled and confirmed ('entry'), else plan.margin ('sized'), else null. USDT. */
  margin: number | null;
  marginBasis: 'entry' | 'sized' | null;
  /** entry.qty * entry.avgPrice when filled, else plan.notional, else null. USDT. */
  notional: number | null;
  entryPrice: number | null;          // entry.avgPrice or null
  stopPrice: number | null;           // stop.triggerPrice, else plan.stopPrice, else null
  /** The loss at the stop as a % of margin, BEFORE costs: -(|stopPrice - entryPrice| / entryPrice) * leverage * 100. Null when any input is null. */
  stopPctOfMargin: number | null;
  liquidationPrice: number | null;    // venueLiqPrice
  /**
   * Quantity-weighted average of the trade's filled closing orders (kinds stop and exit with executedQty > 0 and avgPrice > 0).
   * Null when none or no orders given. A liquidation fill is not an order row, so a liquidated trade shows its closing
   * orders only (often null). A flatten order carries the flatten request's id, never a trade id (the orphan-position
   * test in flatten.test.ts pins it), so no trade's order list holds one: the follower closes its own trades with exit rows.
   */
  exitPrice: number | null;
  netUsdt: number | null;             // result.net or null
  /** result.net / margin * 100. Null when either is null or margin <= 0. */
  netPctOfMargin: number | null;
  fundingMissing: boolean;            // result?.fundingMissing === true
  /** True when the venue stop fired before the paper position closed (closeCause 'stop_fired'). */
  venueStopFirst: boolean;
}

export function liveTradeFigures(
  trade: LiveTradeRecord,
  orders?: readonly LiveOrderRecord[]
): LiveTradeFigures {
  let leverage: number | null = null;
  let leverageBasis: 'confirmed' | 'planned' | null = null;

  if (
    typeof trade.leverageConfirmed === 'number' &&
    Number.isFinite(trade.leverageConfirmed)
  ) {
    leverage = trade.leverageConfirmed;
    leverageBasis = 'confirmed';
  } else if (
    typeof trade.plan?.leverage === 'number' &&
    Number.isFinite(trade.plan.leverage)
  ) {
    leverage = trade.plan.leverage;
    leverageBasis = 'planned';
  }

  const entryFilled =
    trade.entry != null &&
    typeof trade.entry.qty === 'number' &&
    Number.isFinite(trade.entry.qty) &&
    trade.entry.qty > 0 &&
    typeof trade.entry.avgPrice === 'number' &&
    Number.isFinite(trade.entry.avgPrice) &&
    trade.entry.avgPrice > 0;

  let margin: number | null = null;
  let marginBasis: 'entry' | 'sized' | null = null;

  if (
    entryFilled &&
    typeof trade.leverageConfirmed === 'number' &&
    Number.isFinite(trade.leverageConfirmed) &&
    trade.leverageConfirmed > 0
  ) {
    const calcMargin = (trade.entry!.qty * trade.entry!.avgPrice) / trade.leverageConfirmed;
    if (Number.isFinite(calcMargin)) {
      margin = calcMargin;
      marginBasis = 'entry';
    }
  }

  if (margin === null) {
    if (
      typeof trade.plan?.margin === 'number' &&
      Number.isFinite(trade.plan.margin)
    ) {
      margin = trade.plan.margin;
      marginBasis = 'sized';
    }
  }

  let notional: number | null = null;
  if (entryFilled) {
    const calcNotional = trade.entry!.qty * trade.entry!.avgPrice;
    if (Number.isFinite(calcNotional)) {
      notional = calcNotional;
    }
  }
  if (notional === null) {
    if (
      typeof trade.plan?.notional === 'number' &&
      Number.isFinite(trade.plan.notional)
    ) {
      notional = trade.plan.notional;
    }
  }

  const entryPrice: number | null =
    typeof trade.entry?.avgPrice === 'number' && Number.isFinite(trade.entry.avgPrice)
      ? trade.entry.avgPrice
      : null;

  let stopPrice: number | null = null;
  if (
    typeof trade.stop?.triggerPrice === 'number' &&
    Number.isFinite(trade.stop.triggerPrice)
  ) {
    stopPrice = trade.stop.triggerPrice;
  } else if (
    typeof trade.plan?.stopPrice === 'number' &&
    Number.isFinite(trade.plan.stopPrice)
  ) {
    stopPrice = trade.plan.stopPrice;
  }

  let stopPctOfMargin: number | null = null;
  if (
    stopPrice !== null &&
    entryPrice !== null &&
    leverage !== null &&
    entryPrice > 0
  ) {
    const calc = -(Math.abs(stopPrice - entryPrice) / entryPrice) * leverage * 100;
    if (Number.isFinite(calc)) {
      stopPctOfMargin = calc;
    }
  }

  const liquidationPrice: number | null =
    typeof trade.venueLiqPrice === 'number' && Number.isFinite(trade.venueLiqPrice)
      ? trade.venueLiqPrice
      : null;

  let exitPrice: number | null = null;
  if (orders && orders.length > 0) {
    let sumQty = 0;
    let sumValue = 0;
    for (const order of orders) {
      if (order.kind === 'stop' || order.kind === 'exit') {
        if (
          typeof order.executedQty === 'number' &&
          Number.isFinite(order.executedQty) &&
          order.executedQty > 0 &&
          typeof order.avgPrice === 'number' &&
          Number.isFinite(order.avgPrice) &&
          order.avgPrice > 0
        ) {
          sumQty += order.executedQty;
          sumValue += order.executedQty * order.avgPrice;
        }
      }
    }
    if (sumQty > 0) {
      const calcExit = sumValue / sumQty;
      if (Number.isFinite(calcExit)) {
        exitPrice = calcExit;
      }
    }
  }

  const netUsdt: number | null =
    typeof trade.result?.net === 'number' && Number.isFinite(trade.result.net)
      ? trade.result.net
      : null;

  let netPctOfMargin: number | null = null;
  if (netUsdt !== null && margin !== null && margin > 0) {
    const calcNetPct = (netUsdt / margin) * 100;
    if (Number.isFinite(calcNetPct)) {
      netPctOfMargin = calcNetPct === 0 ? 0 : calcNetPct;
    }
  }

  const fundingMissing: boolean = trade.result?.fundingMissing === true;

  const venueStopFirst: boolean = trade.closeCause === 'stop_fired';

  return {
    leverage,
    leverageBasis,
    margin,
    marginBasis,
    notional,
    entryPrice,
    stopPrice,
    stopPctOfMargin,
    liquidationPrice,
    exitPrice,
    netUsdt,
    netPctOfMargin,
    fundingMissing,
    venueStopFirst,
  };
}
