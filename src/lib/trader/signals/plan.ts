import type { SignalConfig, SignalPostable, SignalSide } from './types';

/** 'normal' when ageMs <= config.lateAfterMs, 'late' when <= config.skipAfterMs, else 'skipped_old'. A negative or non-finite age is 'skipped_old'. */
export function classifyLateness(
  ageMs: number,
  config: Pick<SignalConfig, 'lateAfterMs' | 'skipAfterMs'>
): SignalPostable {
  if (!Number.isFinite(ageMs) || ageMs < 0) {
    return 'skipped_old';
  }
  if (ageMs <= config.lateAfterMs) {
    return 'normal';
  }
  if (ageMs <= config.skipAfterMs) {
    return 'late';
  }
  return 'skipped_old';
}

/** 'long' for a paper position side of 'long', 'short' for 'short'. */
export function signalSide(positionSide: string): SignalSide | null {
  if (positionSide === 'long') {
    return 'long';
  }
  if (positionSide === 'short') {
    return 'short';
  }
  return null;
}

/** 'BTC/USDT' for 'BTCUSDT'. A symbol that does not end in USDT is returned unchanged. */
export function pairLabel(symbol: string): string {
  if (symbol.endsWith('USDT')) {
    return `${symbol.slice(0, -4)}/USDT`;
  }
  return symbol;
}

/** Price move in the signal's direction as a fraction of the entry: (exit - entry) / entry for a long, the negative of it for a short. Null when entry is not above 0 or a value is not finite. */
export function grossMovePct(side: SignalSide, entryPrice: number, exitPrice: number): number | null {
  if (!Number.isFinite(entryPrice) || !Number.isFinite(exitPrice) || entryPrice <= 0) {
    return null;
  }
  const diff = exitPrice - entryPrice;
  const fraction = diff / entryPrice;
  return side === 'long' ? fraction : -fraction;
}

/** (demo - paper) / paper in basis points, signed so that a POSITIVE number is a worse fill for the trade: a higher price for a buy, a lower price for a sell. Null when a value is not a finite number above 0. */
export function fillGapBps(orderSide: 'buy' | 'sell', paperPrice: number, demoPrice: number): number | null {
  if (
    !Number.isFinite(paperPrice) ||
    !Number.isFinite(demoPrice) ||
    paperPrice <= 0 ||
    demoPrice <= 0
  ) {
    return null;
  }
  if (orderSide === 'buy') {
    return ((demoPrice - paperPrice) / paperPrice) * 10_000;
  }
  return ((paperPrice - demoPrice) / paperPrice) * 10_000;
}
