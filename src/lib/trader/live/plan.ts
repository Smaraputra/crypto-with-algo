import { roundToTick } from '@/lib/execution/binance-demo';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { OrderSide, PositionSide, TraderPositionRecord } from '../types';
import type { LiveSizingConfig } from './sizing';
import { sizeTrade } from './sizing';
import type {
  LiveConfig,
  LiveEndReason,
  LiveFinding,
  LivePhase,
  LiveTradePlan,
  LiveTradeResult,
} from './types';
import { LIVE_BOOKS, LIVE_MAX_COINS, LIVE_MAX_ENTRIES_PER_DAY, LIVE_MAX_ENTRY_LAG_MS } from './types';

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const CLIENT_ID_REGEX = /^[.A-Z:/a-z0-9_-]{1,36}$/;

function assertValidClientId(id: string): string {
  if (!CLIENT_ID_REGEX.test(id)) {
    throw new RangeError(`Invalid client id format: ${id}`);
  }
  return id;
}

/** True for a lower-case UUID, the shape of a paper position id. */
export function isLiveTradeId(value: unknown): value is string {
  return typeof value === 'string' && UUID_REGEX.test(value);
}

/** 'le-' and the 32 hex digits of the trade id. 35 characters. */
export function liveEntryClientId(tradeId: string): string {
  if (!isLiveTradeId(tradeId)) {
    throw new RangeError('tradeId must be a lower-case UUID');
  }
  const hex = tradeId.replace(/-/g, '');
  const id = `le-${hex}`;
  return assertValidClientId(id);
}

/** 'lx', one digit seq (0 to 9), '-', and the 32 hex digits. 36 characters. */
export function liveExitClientId(tradeId: string, seq: number): string {
  if (!isLiveTradeId(tradeId)) {
    throw new RangeError('tradeId must be a lower-case UUID');
  }
  if (!Number.isInteger(seq) || seq < 0 || seq > 9) {
    throw new RangeError('seq must be an integer from 0 to 9');
  }
  const hex = tradeId.replace(/-/g, '');
  const id = `lx${seq}-${hex}`;
  return assertValidClientId(id);
}

/** 'ls', one digit seq (0 to 9), '-', and the 32 hex digits. 36 characters. */
export function liveStopClientId(tradeId: string, seq: number): string {
  if (!isLiveTradeId(tradeId)) {
    throw new RangeError('tradeId must be a lower-case UUID');
  }
  if (!Number.isInteger(seq) || seq < 0 || seq > 9) {
    throw new RangeError('seq must be an integer from 0 to 9');
  }
  const hex = tradeId.replace(/-/g, '');
  const id = `ls${seq}-${hex}`;
  return assertValidClientId(id);
}

/** 'lf', a two digit index (00 to 99), and the 32 hex digits of the flatten request id (a lower-case UUID). 36 characters. */
export function liveFlattenClientId(requestId: string, index: number): string {
  if (!isLiveTradeId(requestId)) {
    throw new RangeError('requestId must be a lower-case UUID');
  }
  if (!Number.isInteger(index) || index < 0 || index > 99) {
    throw new RangeError('index must be an integer from 0 to 99');
  }
  const hex = requestId.replace(/-/g, '');
  const id = `lf${String(index).padStart(2, '0')}${hex}`;
  return assertValidClientId(id);
}

/** The order side that OPENS a position of this side. */
export function entrySideOf(side: PositionSide): OrderSide {
  if (side === 'long') return 'buy';
  if (side === 'short') return 'sell';
  throw new RangeError(`Unknown position side: ${side}`);
}

/** The order side that CLOSES a position of this side (its exit and its stop). */
export function exitSideOf(side: PositionSide): OrderSide {
  if (side === 'long') return 'sell';
  if (side === 'short') return 'buy';
  throw new RangeError(`Unknown position side: ${side}`);
}

export interface LiveBracket {
  initialLeverage: number;
  notionalCap: number;
  maintMarginRatio: number;
}

export interface LiveEntryInput {
  position: TraderPositionRecord;
  now: number;
  /** False in a dry run: nothing may be sent. */
  enabled: boolean;
  halted: boolean;
  config: LiveConfig;
  /** Symbols of the follower's active trades. */
  heldSymbols: readonly string[];
  /** Entry orders already sent in the current UTC day. */
  entriesToday: number;
  /** True when the venue shows no position and no order of any kind on the coin. */
  venueFlat: boolean;
  /** The venue's filter of the coin. */
  filter: ParsedVenueFilter | undefined;
  /** The coin's first bracket on this account. */
  bracket: LiveBracket | undefined;
  /** The venue's own best bid and ask of the coin. */
  quote: { bid: number; ask: number } | undefined;
  availableBalance: number;
  marginInUse: number;
  /** The loss the next trade may win back, as a positive number, or null. */
  recoveryLoss: number | null;
  sizing?: LiveSizingConfig;
}

export type LiveEntryPlan =
  | { action: 'enter'; orderSide: OrderSide; plan: LiveTradePlan }
  /** `plan` is set only for the reason 'disabled': what would have been sent. */
  | { action: 'skip'; reason: LiveEndReason; plan: LiveTradePlan | null };

/**
 * Throws RangeError when a limit of the config is looser than the owner's: more coins than
 * LIVE_MAX_COINS, an entry lag above LIVE_MAX_ENTRY_LAG_MS, more entries a day than
 * LIVE_MAX_ENTRIES_PER_DAY. A config can tighten these limits, never loosen them.
 */
export function assertLiveLimits(config: Pick<LiveConfig, 'maxCoins' | 'maxEntryLagMs' | 'maxEntriesPerDay'>): void {
  if (!Number.isInteger(config.maxCoins) || config.maxCoins < 1 || config.maxCoins > LIVE_MAX_COINS) {
    throw new RangeError(`maxCoins must be an integer from 1 to ${LIVE_MAX_COINS}`);
  }
  if (
    !Number.isFinite(config.maxEntryLagMs) ||
    config.maxEntryLagMs <= 0 ||
    config.maxEntryLagMs > LIVE_MAX_ENTRY_LAG_MS
  ) {
    throw new RangeError(`maxEntryLagMs must be above 0 and at most ${LIVE_MAX_ENTRY_LAG_MS}`);
  }
  if (
    !Number.isInteger(config.maxEntriesPerDay) ||
    config.maxEntriesPerDay < 0 ||
    config.maxEntriesPerDay > LIVE_MAX_ENTRIES_PER_DAY
  ) {
    throw new RangeError(`maxEntriesPerDay must be an integer from 0 to ${LIVE_MAX_ENTRIES_PER_DAY}`);
  }
}

export function planLiveEntry(input: LiveEntryInput): LiveEntryPlan {
  assertLiveLimits(input.config);

  // 1. Not followed check
  if (
    !LIVE_BOOKS.includes(input.position.book) ||
    !isLiveTradeId(input.position.positionId) ||
    !input.config.allowedSymbols.includes(input.position.symbol)
  ) {
    return { action: 'skip', reason: 'not_followed', plan: null };
  }

  // 2. Closed before entry
  if (input.position.status !== 'open') {
    return { action: 'skip', reason: 'closed_before_entry', plan: null };
  }

  // 3. Protective stop presence
  // Engine version 8: a trailing paper book may already have moved its stop when the follower reads
  // it. The follower sizes on, and places its venue stop at, the ENTRY stop, two trail units from the
  // paper entry (Opus review of engine version 8).
  const trail = input.position.exitPlan.trail;
  const stopPriceRaw =
    trail !== undefined && trail !== null && Number.isFinite(trail.unit) && trail.unit > 0
      ? input.position.side === 'long'
        ? input.position.entryPrice - 2 * trail.unit
        : input.position.entryPrice + 2 * trail.unit
      : input.position.exitPlan.stopPrice;
  if (typeof stopPriceRaw !== 'number' || !Number.isFinite(stopPriceRaw) || !(stopPriceRaw > 0)) {
    return { action: 'skip', reason: 'no_stop', plan: null };
  }

  // 4. Lag and staleness
  if (!Number.isFinite(input.now) || !Number.isFinite(input.position.entryT)) {
    return { action: 'skip', reason: 'stale', plan: null };
  }
  const lag = input.now - input.position.entryT;
  if (!(lag >= -60_000 && lag <= input.config.maxEntryLagMs)) {
    return { action: 'skip', reason: 'stale', plan: null };
  }

  // 5. Coin already held
  if (input.heldSymbols.includes(input.position.symbol)) {
    return { action: 'skip', reason: 'coin_held', plan: null };
  }

  // 6. Over coin limit
  if (!(input.heldSymbols.length < input.config.maxCoins)) {
    return { action: 'skip', reason: 'over_coin_limit', plan: null };
  }

  // 7. Over daily cap
  if (
    !(
      Number.isFinite(input.entriesToday) &&
      input.entriesToday >= 0 &&
      input.entriesToday < input.config.maxEntriesPerDay
    )
  ) {
    return { action: 'skip', reason: 'over_daily_cap', plan: null };
  }

  // 8. Halted. Only the boolean false lets an entry through.
  if (input.halted !== false) {
    return { action: 'skip', reason: 'halted', plan: null };
  }

  // 9. Filter and trading status
  if (!input.filter || input.filter.symbol !== input.position.symbol) {
    return { action: 'skip', reason: 'no_filter', plan: null };
  }
  const step = input.filter.marketStepSize ?? input.filter.stepSize;
  const minQty = input.filter.marketMinQty ?? input.filter.minQty;
  const minNotional = input.filter.minNotional;
  const tick = input.filter.tickSize;
  if (
    !(Number.isFinite(step) && step > 0) ||
    !(Number.isFinite(tick) && tick > 0) ||
    !(Number.isFinite(minQty) && minQty >= 0) ||
    !(Number.isFinite(minNotional) && minNotional >= 0)
  ) {
    return { action: 'skip', reason: 'no_filter', plan: null };
  }
  if (input.filter.status !== 'TRADING') {
    return { action: 'skip', reason: 'not_trading', plan: null };
  }

  // 10. Bracket
  if (
    !input.bracket ||
    !Number.isFinite(input.bracket.initialLeverage) ||
    !Number.isFinite(input.bracket.notionalCap) ||
    !Number.isFinite(input.bracket.maintMarginRatio)
  ) {
    return { action: 'skip', reason: 'no_bracket', plan: null };
  }

  // 11. Quote
  if (
    !input.quote ||
    !(Number.isFinite(input.quote.bid) && input.quote.bid > 0) ||
    !(Number.isFinite(input.quote.ask) && input.quote.ask > 0) ||
    !(input.quote.ask >= input.quote.bid)
  ) {
    return { action: 'skip', reason: 'no_quote', plan: null };
  }

  // 12. Venue flat. Only the boolean true lets an entry through.
  if (input.venueFlat !== true) {
    return { action: 'skip', reason: 'venue_not_flat', plan: null };
  }

  // 13. Stop price on tick and touch calculation
  const stopPrice = roundToTick(stopPriceRaw, input.filter.tickSize);
  const touch = input.position.side === 'long' ? input.quote.ask : input.quote.bid;

  // 14. Size trade
  const sizeInput = {
    side: input.position.side,
    touch,
    stop: stopPrice,
    availableBalance: input.availableBalance,
    marginInUse: input.marginInUse,
    mmr: input.bracket.maintMarginRatio,
    bracketMaxLeverage: input.bracket.initialLeverage,
    bracketNotionalCap: input.bracket.notionalCap,
    stepSize: step,
    minQty,
    minNotional: input.filter.minNotional,
    recoveryLoss: input.recoveryLoss,
  };
  const sizeAnswer =
    input.sizing !== undefined ? sizeTrade(sizeInput, input.sizing) : sizeTrade(sizeInput);
  if (!sizeAnswer.ok) {
    return { action: 'skip', reason: sizeAnswer.reason, plan: null };
  }

  // 15. Build LiveTradePlan
  const plan: LiveTradePlan = {
    touch,
    stopPrice,
    stopDistance: sizeAnswer.plan.stopDistance,
    buffer: sizeAnswer.plan.buffer,
    required: sizeAnswer.plan.required,
    mmr: input.bracket.maintMarginRatio,
    bracketMaxLeverage: input.bracket.initialLeverage,
    bracketNotionalCap: input.bracket.notionalCap,
    leverage: sizeAnswer.plan.leverage,
    availableBalance: input.availableBalance,
    marginInUse: input.marginInUse,
    sizingBalance: sizeAnswer.plan.sizingBalance,
    baseMargin: sizeAnswer.plan.baseMargin,
    recoveryNotional: sizeAnswer.plan.recoveryNotional,
    margin: sizeAnswer.plan.margin,
    capped: sizeAnswer.plan.capped,
    notional: sizeAnswer.plan.notional,
    qty: sizeAnswer.plan.qty,
  };

  // 16. Enabled check. Only the boolean true sends: a string from the environment never does.
  if (input.enabled !== true) {
    return { action: 'skip', reason: 'disabled', plan };
  }

  // 17. Enter plan
  return {
    action: 'enter',
    orderSide: entrySideOf(input.position.side),
    plan,
  };
}

/**
 * Whether the venue's own liquidation price leaves room beyond the stop.
 * 'ok': the liquidation price is beyond the stop by at least half the buffer.
 * 'inside': it is not.
 * 'unknown': the venue gave no usable liquidation price.
 */
export function liquidationRoom(input: {
  side: PositionSide;
  stopPrice: number;
  /** The venue's liquidation price. 0 or a value that is not a finite number above 0 is unknown. */
  liqPrice: number;
  /** The buffer of the trade's plan, a fraction. */
  buffer: number;
}): 'ok' | 'inside' | 'unknown' {
  if (
    !(Number.isFinite(input.liqPrice) && input.liqPrice > 0) ||
    !(Number.isFinite(input.stopPrice) && input.stopPrice > 0) ||
    !(Number.isFinite(input.buffer) && input.buffer >= 0) ||
    (input.side !== 'long' && input.side !== 'short')
  ) {
    return 'unknown';
  }

  const room =
    input.side === 'long'
      ? (input.stopPrice - input.liqPrice) / input.stopPrice
      : (input.liqPrice - input.stopPrice) / input.stopPrice;

  if (room >= input.buffer / 2) {
    return 'ok';
  }
  return 'inside';
}

/**
 * One active trade as the reconcile needs it.
 *
 * The follower must bring every trade's phase up to date BEFORE it reconciles: a trade whose stop
 * fired is `closing` by then. A flat coin in phase `open` or `protected` is a finding.
 */
export interface ReconcileTrade {
  symbol: string;
  side: PositionSide;
  phase: LivePhase;
  /** The quantity the entry order asks for. Null only before the trade is sized. */
  plannedQty: number | null;
  /** What the entry filled. Null before the fill is known. */
  entryQty: number | null;
  /** The client algo id of the stop the trade expects on the venue, or null when it has none yet. */
  stopClientAlgoId: string | null;
  stopTrigger: number | null;
}

export interface ReconcileInput {
  /** Active trades only (phases planned, entering, open, protected, closing). */
  trades: readonly ReconcileTrade[];
  /** Positions the venue reports (flat rows already dropped). */
  positions: ReadonlyArray<{ symbol: string; positionAmt: number }>;
  /** Regular orders resting on the venue. */
  openOrders: ReadonlyArray<{ symbol: string; clientOrderId: string }>;
  /** Conditional orders resting on the venue. */
  algoOrders: ReadonlyArray<{
    symbol: string;
    clientAlgoId: string;
    side: string;
    type: string;
    triggerPrice: number;
    quantity: number;
    reduceOnly: boolean;
    closePosition: boolean;
    /** The venue's word for the trigger price kind. Empty when the venue sent none. */
    workingType: string;
  }>;
  /** The venue's quantity step of a symbol, or undefined when unknown. */
  stepOf: (symbol: string) => number | undefined;
  /** The venue's price tick of a symbol, or undefined when unknown. */
  tickOf: (symbol: string) => number | undefined;
}

export function reconcileLive(input: ReconcileInput): LiveFinding[] {
  const symbolSet = new Set<string>();
  for (const t of input.trades) symbolSet.add(t.symbol);
  for (const p of input.positions) symbolSet.add(p.symbol);
  for (const o of input.openOrders) symbolSet.add(o.symbol);
  for (const a of input.algoOrders) symbolSet.add(a.symbol);

  const symbols = Array.from(symbolSet).sort();
  const findings: LiveFinding[] = [];

  for (const symbol of symbols) {
    let pos = 0;
    let positionRows = 0;
    for (const p of input.positions) {
      if (p.symbol === symbol) {
        pos += p.positionAmt;
        positionRows += 1;
      }
    }

    const coinTrades = input.trades.filter((t) => t.symbol === symbol);

    // One-way mode gives one row per coin. Two rows (a long and a short of hedge mode) could sum
    // to zero and hide both, so more than one row is a finding by itself.
    if (positionRows > 1) {
      findings.push({
        kind: 'unknown_position',
        symbol,
        detail: `${positionRows} position rows on ${symbol}`,
      });
      continue;
    }

    if (coinTrades.length > 1) {
      findings.push({
        kind: 'unknown_position',
        symbol,
        detail: 'two active trades',
      });
      continue;
    }

    if (coinTrades.length === 0) {
      if (!Number.isFinite(pos) || pos !== 0) {
        findings.push({
          kind: 'unknown_position',
          symbol,
          detail: `unknown position ${pos} on ${symbol}`,
        });
      }
      for (const o of input.openOrders) {
        if (o.symbol === symbol) {
          findings.push({
            kind: 'unexpected_order',
            symbol,
            detail: `unexpected open order ${o.clientOrderId} on ${symbol}`,
          });
        }
      }
      for (const a of input.algoOrders) {
        if (a.symbol === symbol) {
          findings.push({
            kind: 'unexpected_algo',
            symbol,
            detail: `unexpected algo order ${a.clientAlgoId} on ${symbol}`,
          });
        }
      }
      continue;
    }

    const trade = coinTrades[0];

    // B.1. Every regular open order
    for (const o of input.openOrders) {
      if (o.symbol === symbol) {
        findings.push({
          kind: 'unexpected_order',
          symbol,
          detail: `unexpected open order ${o.clientOrderId} on ${symbol}`,
        });
      }
    }

    // B.2. Position against the trade
    const rawStep = input.stepOf(symbol);
    const step =
      typeof rawStep === 'number' && Number.isFinite(rawStep) && rawStep > 0 ? rawStep : 0;
    const tolerance = step / 2 + 1e-9;

    if (!Number.isFinite(pos)) {
      findings.push({
        kind: 'unknown_position',
        symbol,
        detail: `position amount is not finite (${pos}) on ${symbol}`,
      });
    } else if (
      pos !== 0 &&
      ((trade.side === 'long' && pos < 0) || (trade.side === 'short' && pos > 0))
    ) {
      findings.push({
        kind: 'wrong_side',
        symbol,
        detail: `position ${pos} is against trade side ${trade.side} on ${symbol}`,
      });
    } else if (trade.phase === 'planned' && Math.abs(pos) > tolerance) {
      // Nothing was sent for this trade yet, so the position is not its own.
      findings.push({
        kind: 'unknown_position',
        symbol,
        detail: `position ${pos} on ${symbol} before the entry was sent`,
      });
    } else if (
      trade.entryQty !== null &&
      !(typeof trade.entryQty === 'number' && Number.isFinite(trade.entryQty))
    ) {
      findings.push({
        kind: 'unknown_position',
        symbol,
        detail: `entry quantity of the trade on ${symbol} is not a number`,
      });
    } else if (
      trade.phase === 'entering' &&
      trade.entryQty === null &&
      !(
        typeof trade.plannedQty === 'number' &&
        Number.isFinite(trade.plannedQty) &&
        Math.abs(pos) <= trade.plannedQty + tolerance
      )
    ) {
      // The entry is on its way: the coin may hold up to the planned quantity and no more.
      findings.push({
        kind: 'qty_above_entry',
        symbol,
        detail: `position magnitude ${Math.abs(pos)} exceeds planned quantity ${trade.plannedQty} on ${symbol}`,
      });
    } else if (
      (trade.phase === 'open' || trade.phase === 'protected') &&
      Math.abs(pos) <= tolerance
    ) {
      findings.push({
        kind: 'missing_position',
        symbol,
        detail: `missing position (${pos}) for phase ${trade.phase} on ${symbol}`,
      });
    } else if (
      typeof trade.entryQty === 'number' &&
      Number.isFinite(trade.entryQty) &&
      Math.abs(pos) > trade.entryQty + tolerance
    ) {
      findings.push({
        kind: 'qty_above_entry',
        symbol,
        detail: `position magnitude ${Math.abs(pos)} exceeds entry quantity ${trade.entryQty} on ${symbol}`,
      });
    }

    // B.3. Algo orders
    const coinAlgoOrders = input.algoOrders.filter((a) => a.symbol === symbol);
    const own =
      trade.stopClientAlgoId !== null
        ? coinAlgoOrders.filter((a) => a.clientAlgoId === trade.stopClientAlgoId)
        : [];
    const notOwn =
      trade.stopClientAlgoId !== null
        ? coinAlgoOrders.filter((a) => a.clientAlgoId !== trade.stopClientAlgoId)
        : coinAlgoOrders;

    for (const a of notOwn) {
      findings.push({
        kind: 'unexpected_algo',
        symbol,
        detail: `unexpected algo order ${a.clientAlgoId} on ${symbol}`,
      });
    }

    for (let i = 1; i < own.length; i++) {
      findings.push({
        kind: 'unexpected_algo',
        symbol,
        detail: `unexpected duplicate algo order ${own[i].clientAlgoId} on ${symbol}`,
      });
    }

    if (own.length > 0) {
      const firstOwn = own[0];
      const rawTick = input.tickOf(symbol);
      const tick =
        typeof rawTick === 'number' && Number.isFinite(rawTick) && rawTick > 0 ? rawTick : 0;
      const tickTolerance = tick / 2 + 1e-9;

      const triggerDiff =
        trade.stopTrigger !== null && Number.isFinite(trade.stopTrigger)
          ? Math.abs(firstOwn.triggerPrice - trade.stopTrigger)
          : Infinity;

      // The stop must be able to close the whole position and nothing else: reduce-only (or the
      // venue's close-position kind), and for at least the quantity held.
      const closesOnly = firstOwn.reduceOnly === true || firstOwn.closePosition === true;
      // An unreadable position is its own finding above: the stop is not judged against it.
      const coversPosition =
        firstOwn.closePosition === true ||
        !Number.isFinite(pos) ||
        (Number.isFinite(firstOwn.quantity) && firstOwn.quantity >= Math.abs(pos) - tolerance);
      const workingType = String(firstOwn.workingType ?? '');

      if (
        firstOwn.type !== 'STOP_MARKET' ||
        String(firstOwn.side ?? '').toLowerCase() !== exitSideOf(trade.side) ||
        !closesOnly ||
        !coversPosition ||
        (workingType !== '' && workingType !== 'CONTRACT_PRICE') ||
        trade.stopTrigger === null ||
        !Number.isFinite(trade.stopTrigger) ||
        !(triggerDiff <= tickTolerance)
      ) {
        findings.push({
          kind: 'stop_mismatch',
          symbol,
          detail: `stop mismatch on algo order ${firstOwn.clientAlgoId} (type ${firstOwn.type}, side ${firstOwn.side}, reduceOnly ${firstOwn.reduceOnly}, closePosition ${firstOwn.closePosition}, quantity ${firstOwn.quantity} for position ${pos}, workingType ${workingType}, trigger ${firstOwn.triggerPrice} vs expected ${trade.stopTrigger})`,
        });
      }
    }

    // A held coin without its stop. Phase open is left out: the stop is being placed, and the
    // follower's own timer closes a position that stays without one.
    if (
      (trade.phase === 'protected' || trade.phase === 'closing') &&
      own.length === 0 &&
      Number.isFinite(pos) &&
      Math.abs(pos) > tolerance
    ) {
      findings.push({
        kind: 'stop_missing',
        symbol,
        detail: `stop missing on ${trade.phase} trade with position ${pos} on ${symbol}`,
      });
    }
  }

  return findings;
}

/** One fill of the venue as the result needs it. */
export interface ResultFill {
  orderId: number;
  realizedPnl: number;
  commission: number;
  commissionAsset: string;
}

/**
 * The money result of a finished trade, or null when it cannot be stated: a commission in another
 * asset, a number that is not finite, no fill at all, or no fill of an order the trade knows as its
 * own. A trade that held a position has fills, so an empty read is an unread result, never a zero.
 */
export function liveTradeResult(input: {
  fills: readonly ResultFill[];
  /** Venue order ids the trade knows as its own (its entry, its exits, the order its stop created). */
  knownOrderIds: readonly number[];
  /** Funding payments in USDT, signed: above 0 was received. */
  funding: readonly number[];
  /** True when the funding read was given up. `funding` is then ignored and counted as 0. */
  fundingMissing: boolean;
  readAt: number;
}): LiveTradeResult | null {
  if (input.fills.length === 0) {
    return null;
  }
  const ownIds = new Set(input.knownOrderIds);
  if (!input.fills.some((fill) => ownIds.has(fill.orderId))) {
    return null;
  }

  // Only the trade's own fills are judged and summed. A fill of an order the trade does not know
  // is another trade's on the same coin (a re-entry right after this one went flat): it is counted.
  const own = input.fills.filter((fill) => ownIds.has(fill.orderId));
  for (const fill of own) {
    if (!Number.isFinite(fill.realizedPnl) || !Number.isFinite(fill.commission)) {
      return null;
    }
    if (fill.commissionAsset !== 'USDT' && fill.commission !== 0) {
      return null;
    }
  }

  if (!input.fundingMissing) {
    for (const f of input.funding) {
      if (!Number.isFinite(f)) {
        return null;
      }
    }
  }

  let pnl = 0;
  let commission = 0;
  for (const fill of own) {
    pnl += fill.realizedPnl;
    commission += fill.commission;
  }

  let funding = 0;
  if (!input.fundingMissing) {
    for (const f of input.funding) {
      funding += f;
    }
  }

  const net = pnl - commission + funding;
  const unmatchedFills = input.fills.length - own.length;

  return {
    pnl,
    commission,
    funding,
    net,
    fills: own.length,
    unmatchedFills,
    fundingMissing: input.fundingMissing,
    readAt: input.readAt,
  };
}
