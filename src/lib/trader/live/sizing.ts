import { roundToStep } from '@/lib/execution/binance-demo';

export type LiveSide = 'long' | 'short';

export interface LiveSizingConfig {
  /** Leverage is never above this. */
  maxLeverage: number;
  /** Margin of a base trade as a fraction of the sizing balance. */
  baseMarginFraction: number;
  /** Margin of any trade is never above this fraction of the sizing balance. */
  maxMarginFraction: number;
  /** The buffer beyond the stop is at least this fraction of the price. */
  bufferFloor: number;
  /** The buffer beyond the stop is at least this share of the stop distance. */
  bufferOfStop: number;
  /** The sizing balance never counts more than this many USDT in all, margin in use included. */
  balanceCap: number;
}

/** The owner's budget of 2026-11-21. A config can lower the balance cap, never raise it above this. */
export const LIVE_BALANCE_CAP_CEILING = 100;

export const LIVE_SIZING_DEFAULTS: LiveSizingConfig = {
  maxLeverage: 30,
  baseMarginFraction: 0.1,
  maxMarginFraction: 0.2,
  bufferFloor: 0.01,
  bufferOfStop: 0.25,
  balanceCap: 100,
};

/** Throws RangeError unless every field is a finite number in its range (see Config check). */
export function assertLiveSizingConfig(config: LiveSizingConfig): void {
  if (
    !Number.isInteger(config.maxLeverage) ||
    config.maxLeverage < 1 ||
    config.maxLeverage > 30
  ) {
    throw new RangeError('maxLeverage must be an integer from 1 to 30');
  }
  if (
    !Number.isFinite(config.baseMarginFraction) ||
    config.baseMarginFraction <= 0
  ) {
    throw new RangeError('baseMarginFraction must be a finite number above 0');
  }
  if (
    !Number.isFinite(config.maxMarginFraction) ||
    config.maxMarginFraction <= 0 ||
    config.maxMarginFraction > 0.2
  ) {
    throw new RangeError(
      'maxMarginFraction must be a finite number above 0 and at most 0.2'
    );
  }
  if (config.baseMarginFraction > config.maxMarginFraction) {
    throw new RangeError(
      'baseMarginFraction must be at most maxMarginFraction'
    );
  }
  if (!Number.isFinite(config.bufferFloor) || config.bufferFloor < 0.01) {
    throw new RangeError('bufferFloor must be a finite number of at least 0.01');
  }
  if (!Number.isFinite(config.bufferOfStop) || config.bufferOfStop < 0.25) {
    throw new RangeError('bufferOfStop must be a finite number of at least 0.25');
  }
  if (
    !Number.isFinite(config.balanceCap) ||
    config.balanceCap <= 0 ||
    config.balanceCap > LIVE_BALANCE_CAP_CEILING
  ) {
    throw new RangeError(`balanceCap must be a finite number above 0 and at most ${LIVE_BALANCE_CAP_CEILING}`);
  }
}

/**
 * Distance from the touch to the stop as a fraction of the touch: (touch - stop) / touch for a long,
 * (stop - touch) / touch for a short. Null when an input is not a finite number above 0 or the
 * result is not above 0 (the price is at or through the stop).
 */
export function stopDistance(side: LiveSide, touch: number, stop: number): number | null {
  if (side !== 'long' && side !== 'short') return null;
  if (!(Number.isFinite(touch) && touch > 0)) return null;
  if (!(Number.isFinite(stop) && stop > 0)) return null;

  const dist = side === 'long' ? (touch - stop) / touch : (stop - touch) / touch;
  if (!(dist > 0)) return null;
  return dist;
}

/**
 * Distance from the entry to the isolated liquidation price as a fraction of the entry, by the
 * SHORT form for both sides (the smaller of the two, so it never overstates the room):
 * (1 / leverage - mmr) / (1 + mmr). Null when leverage is not a finite number of at least 1, mmr is
 * not a finite number in [0, 1), or the result is not above 0.
 */
export function liquidationDistance(leverage: number, mmr: number): number | null {
  if (!(Number.isFinite(leverage) && leverage >= 1)) return null;
  if (!(Number.isFinite(mmr) && mmr >= 0 && mmr < 1)) return null;

  const dist = (1 / leverage - mmr) / (1 + mmr);
  if (!(dist > 0)) return null;
  return dist;
}

export interface LeverageInput {
  /** From stopDistance. */
  stopDistance: number;
  /** Maintenance margin rate of the coin's first bracket, for example 0.004. */
  mmr: number;
  /** Highest leverage the venue allows this account on the coin's first bracket. */
  bracketMaxLeverage: number;
}

export type LeverageAnswer =
  | { ok: true; leverage: number; buffer: number; required: number }
  | { ok: false; reason: 'bad_input' | 'stop_too_wide' };

export function leverageFor(
  input: LeverageInput,
  config: LiveSizingConfig = LIVE_SIZING_DEFAULTS
): LeverageAnswer {
  assertLiveSizingConfig(config);

  if (
    !(Number.isFinite(input.stopDistance) && input.stopDistance > 0 && input.stopDistance < 1) ||
    !(Number.isFinite(input.mmr) && input.mmr >= 0 && input.mmr < 1) ||
    !(Number.isFinite(input.bracketMaxLeverage) && input.bracketMaxLeverage >= 1)
  ) {
    return { ok: false, reason: 'bad_input' };
  }

  const buffer = Math.max(config.bufferFloor, config.bufferOfStop * input.stopDistance);
  const required = input.stopDistance + buffer;
  const byStop = Math.floor(1 / (input.mmr + required * (1 + input.mmr)));
  const leverage = Math.min(config.maxLeverage, Math.floor(input.bracketMaxLeverage), byStop);

  if (leverage < 1) {
    return { ok: false, reason: 'stop_too_wide' };
  }

  return { ok: true, leverage, buffer, required };
}

export interface SizeInput {
  side: LiveSide;
  /** The venue's touch on the entry side: the ask for a long, the bid for a short. */
  touch: number;
  /** The stop price of the paper position. */
  stop: number;
  /** The venue's available balance in USDT, read just before the entry. */
  availableBalance: number;
  /** Initial margin in USDT held by the follower's own open trades. */
  marginInUse: number;
  mmr: number;
  bracketMaxLeverage: number;
  /** Largest notional of the coin's first bracket in USDT. */
  bracketNotionalCap: number;
  /** The venue's MARKET lot step, minimum quantity and minimum notional of the coin. */
  stepSize: number;
  minQty: number;
  minNotional: number;
  /** The loss to win back as a positive number of USDT, or null for a base trade. */
  recoveryLoss: number | null;
}

export const SIZE_REFUSALS = [
  'bad_input',
  'through_stop',
  'stop_too_wide',
  'no_balance',
  'over_bracket',
  'below_min_qty',
  'below_min_notional',
] as const;
export type SizeRefusal = (typeof SIZE_REFUSALS)[number];

export interface SizePlan {
  stopDistance: number;
  buffer: number;
  /** stopDistance + buffer. */
  required: number;
  leverage: number;
  /** The balance the fractions are taken of. */
  sizingBalance: number;
  baseMargin: number;
  /** Notional added to win the loss back, before the cap. 0 for a base trade. */
  recoveryNotional: number;
  /** Margin after the cap. */
  margin: number;
  /** True when the cap cut the margin. */
  capped: boolean;
  /** margin * leverage, before rounding to the step. */
  notional: number;
  /** Quantity on the venue's step, rounded DOWN. */
  qty: number;
  /** qty * touch. */
  qtyNotional: number;
}

export type SizeAnswer = { ok: true; plan: SizePlan } | { ok: false; reason: SizeRefusal };

export function sizeTrade(
  input: SizeInput,
  config: LiveSizingConfig = LIVE_SIZING_DEFAULTS
): SizeAnswer {
  assertLiveSizingConfig(config);

  if (
    !(Number.isFinite(input.touch) && input.touch > 0) ||
    !(Number.isFinite(input.stop) && input.stop > 0) ||
    !(Number.isFinite(input.stepSize) && input.stepSize > 0) ||
    !(Number.isFinite(input.bracketNotionalCap) && input.bracketNotionalCap > 0) ||
    !(Number.isFinite(input.availableBalance) && input.availableBalance >= 0) ||
    !(Number.isFinite(input.marginInUse) && input.marginInUse >= 0) ||
    !(Number.isFinite(input.minQty) && input.minQty >= 0) ||
    !(Number.isFinite(input.minNotional) && input.minNotional >= 0) ||
    !(input.recoveryLoss === null || (Number.isFinite(input.recoveryLoss) && input.recoveryLoss > 0)) ||
    (input.side !== 'long' && input.side !== 'short')
  ) {
    return { ok: false, reason: 'bad_input' };
  }

  const d = stopDistance(input.side, input.touch, input.stop);
  if (d === null) {
    return { ok: false, reason: 'through_stop' };
  }

  const lev = leverageFor(
    { stopDistance: d, mmr: input.mmr, bracketMaxLeverage: input.bracketMaxLeverage },
    config
  );
  if (!lev.ok) {
    return { ok: false, reason: lev.reason };
  }

  const sizingBalance = Math.min(input.availableBalance, config.balanceCap - input.marginInUse);
  if (!(sizingBalance > 0)) {
    return { ok: false, reason: 'no_balance' };
  }

  const baseMargin = config.baseMarginFraction * sizingBalance;
  const recoveryNotional = input.recoveryLoss === null ? 0 : input.recoveryLoss / d;
  const wanted = baseMargin + recoveryNotional / lev.leverage;
  const cap = config.maxMarginFraction * sizingBalance;
  const margin = Math.min(wanted, cap);
  const capped = wanted > cap;

  const notional = margin * lev.leverage;
  if (notional > input.bracketNotionalCap) {
    return { ok: false, reason: 'over_bracket' };
  }

  const qty = roundToStep(notional / input.touch, input.stepSize);
  if (!(qty > 0) || qty < input.minQty) {
    return { ok: false, reason: 'below_min_qty' };
  }

  const qtyNotional = qty * input.touch;
  if (qtyNotional < input.minNotional) {
    return { ok: false, reason: 'below_min_notional' };
  }

  return {
    ok: true,
    plan: {
      stopDistance: d,
      buffer: lev.buffer,
      required: lev.required,
      leverage: lev.leverage,
      sizingBalance,
      baseMargin,
      recoveryNotional,
      margin,
      capped,
      notional,
      qty,
      qtyNotional,
    },
  };
}

/** One finished trade, as far as the recovery rule needs it. */
export interface FinishedTrade {
  tradeId: string;
  /** Order in which trades finished: a larger number finished later. Unique. */
  closeSeq: number;
  /** Net result in USDT. Below 0 is a loss. */
  result: number;
  /** True when this trade itself carried a recovery top-up. */
  wasRecovery: boolean;
}

/** What the follower knows beside the finished trades. */
export interface RecoveryState {
  /** The last closeSeq handed out on this venue. 0 when no trade has finished yet. */
  closeSeqCounter: number;
  /** Trade ids whose loss a trade has already claimed (the `recovery.fromTradeId` of every trade row). */
  recoveredTradeIds: readonly string[];
}

/**
 * The loss the NEXT trade may win back, or null. It applies only when the trade that finished last
 * lost, was not itself a recovery trade, and the trade that finished before it did not lose.
 *
 * It answers null whenever the history is not complete: the newest finished trade must be in the
 * list (its closeSeq equals the counter) and so must the one before it. A trade whose result could
 * not be read is missing from the list, and a missing result is never taken for "did not lose".
 * It also answers null for a loss some trade has claimed already.
 */
export function recoveryFor(
  finished: readonly FinishedTrade[],
  state: RecoveryState
): { fromTradeId: string; loss: number } | null {
  if (finished.length === 0) {
    return null;
  }
  if (
    state === null ||
    typeof state !== 'object' ||
    !Number.isSafeInteger(state.closeSeqCounter) ||
    state.closeSeqCounter < 1 ||
    !Array.isArray(state.recoveredTradeIds)
  ) {
    return null;
  }

  for (const trade of finished) {
    if (!Number.isFinite(trade.closeSeq) || !Number.isFinite(trade.result)) {
      return null;
    }
  }

  const sorted = [...finished].sort((a, b) => a.closeSeq - b.closeSeq);
  for (let i = 1; i < sorted.length; i++) {
    if (sorted[i].closeSeq === sorted[i - 1].closeSeq) {
      return null;
    }
  }

  const last = sorted[sorted.length - 1];
  // The newest finished trade has no readable result yet: its outcome is unknown.
  if (last.closeSeq !== state.closeSeqCounter) {
    return null;
  }
  if (!(last.result < 0) || last.wasRecovery !== false) {
    return null;
  }

  if (state.closeSeqCounter >= 2) {
    const prev = sorted.length >= 2 ? sorted[sorted.length - 2] : null;
    // The trade that finished just before is missing from the list: its outcome is unknown.
    if (prev === null || prev.closeSeq !== state.closeSeqCounter - 1) {
      return null;
    }
    if (prev.result < 0) {
      return null;
    }
  }

  if (state.recoveredTradeIds.includes(last.tradeId)) {
    return null;
  }

  return { fromTradeId: last.tradeId, loss: -last.result };
}
