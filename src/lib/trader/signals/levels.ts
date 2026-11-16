import type { OHLCV } from '@/types/market';
import { STOP_WINDOW_BARS, stopsFor } from '@/lib/trade-plan/rule';
import { decimalsOf, roundPrice, venueFilterFor } from '@/lib/trade-plan/venue';
import type { SignalLevels, SignalSide } from './types';

/**
 * The four levels of a signal from the entry price and the closed bars before the entry.
 * Null when `entryPrice` is not a finite number above 0, or the symbol has no venue filter.
 */
export function computeSignalLevels(input: {
  symbol: string;
  side: SignalSide;
  entryPrice: number;
  /** Closed bars, oldest first, the signal bar last. */
  bars: readonly OHLCV[];
}): SignalLevels | null {
  if (!Number.isFinite(input.entryPrice) || input.entryPrice <= 0) {
    return null;
  }

  let tick: number;
  try {
    tick = venueFilterFor(input.symbol).tickSize;
  } catch {
    return null;
  }

  const stops = stopsFor([...input.bars]);
  const sl2Pct = stops.stopLossPercent;
  const tp2Pct = stops.takeProfitPercent;
  const sl1Pct = sl2Pct / 2;
  const tp1Pct = tp2Pct / 2;
  const unitPct = stops.medianTrueRangePercent;
  const flooredOrCapped = Math.abs(sl2Pct - 2 * unitPct) > 1e-12;
  const barsCount = Math.min(input.bars.length, STOP_WINDOW_BARS + 1);

  let tp1: number;
  let tp2: number;
  let sl1: number;
  let sl2: number;

  if (input.side === 'long') {
    tp1 = roundPrice(input.entryPrice * (1 + tp1Pct), tick);
    tp2 = roundPrice(input.entryPrice * (1 + tp2Pct), tick);
    sl1 = roundPrice(input.entryPrice * (1 - sl1Pct), tick);
    sl2 = roundPrice(input.entryPrice * (1 - sl2Pct), tick);
  } else {
    tp1 = roundPrice(input.entryPrice * (1 - tp1Pct), tick);
    tp2 = roundPrice(input.entryPrice * (1 - tp2Pct), tick);
    sl1 = roundPrice(input.entryPrice * (1 + sl1Pct), tick);
    sl2 = roundPrice(input.entryPrice * (1 + sl2Pct), tick);
  }

  return {
    unitPct,
    sl1Pct,
    sl2Pct,
    tp1Pct,
    tp2Pct,
    flooredOrCapped,
    bars: barsCount,
    tick,
    tp1,
    tp2,
    sl1,
    sl2,
  };
}

/** A price as text with the decimals of the symbol's tick (0.9712 for a tick of 0.0001), no thousands separator. Falls back to 8 significant digits for an unknown symbol. */
export function formatSignalPrice(symbol: string, price: number): string {
  try {
    const filter = venueFilterFor(symbol);
    return price.toFixed(decimalsOf(filter.tickSize));
  } catch {
    return price.toPrecision(8);
  }
}
