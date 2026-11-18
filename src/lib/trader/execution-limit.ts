import { decimalsOf } from '@/lib/trade-plan/venue';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { ExecDeps } from './execution';
import { exitMatchesPosition } from './execution';
import type { EnterIntent, SizingSkipReason } from './intents';
import { sizeEntry } from './intents';
import type { MarginConfig } from './margin';
import { validateMarginConfig } from './margin';
import type { BrokerRejectReason } from './paper-broker';
import type { RiskBlockReason, RiskCaps, RiskOrder, RiskState } from './risk';
import { applyAllowed, checkOrder, consumeOperatorFlatten } from './risk';
import type { OrderSide, TraderBook, TraderOrderRecord, TraderPositionRecord } from './types';

/**
 * The price of a post-only limit order. The reference is floored to the tick for a buy and ceiled
 * for a sell, then clamped so the order cannot cross: a buy at most the bid, a sell at least the ask
 * (the bid floored and the ask ceiled to the tick). clamped is true when the clamp changed the price.
 * Null when the reference, the quote or the tick is not a positive finite number, or the quote has
 * ask <= bid.
 */
export function limitPriceFor(
  side: OrderSide,
  reference: number,
  quote: { bid: number; ask: number },
  tickSize: number
): { price: number; clamped: boolean } | null {
  if (
    (side !== 'buy' && side !== 'sell') ||
    typeof reference !== 'number' ||
    !Number.isFinite(reference) ||
    reference <= 0 ||
    !quote ||
    typeof quote.bid !== 'number' ||
    !Number.isFinite(quote.bid) ||
    quote.bid <= 0 ||
    typeof quote.ask !== 'number' ||
    !Number.isFinite(quote.ask) ||
    quote.ask <= 0 ||
    quote.ask <= quote.bid ||
    typeof tickSize !== 'number' ||
    !Number.isFinite(tickSize) ||
    tickSize <= 0
  ) {
    return null;
  }

  const d = decimalsOf(tickSize);
  const floor = (x: number) => Number((Math.floor(x / tickSize + 1e-9) * tickSize).toFixed(d));
  const ceil = (x: number) => Number((Math.ceil(x / tickSize - 1e-9) * tickSize).toFixed(d));

  if (side === 'buy') {
    const p = floor(reference);
    const cap = floor(quote.bid);
    if (p > cap) {
      return { price: cap, clamped: true };
    }
    return { price: p, clamped: false };
  } else {
    const p = ceil(reference);
    const cap = ceil(quote.ask);
    if (p < cap) {
      return { price: cap, clamped: true };
    }
    return { price: p, clamped: false };
  }
}

export type LimitEntryResult =
  | { status: 'resting'; orderId: string; limitPrice: number; qty: number; notional: number; clamped: boolean; expiresAt: number }
  | { status: 'skipped'; reason: SizingSkipReason | 'no_quote' | 'no_filter' | 'no_limit_price'; detail: string }
  | { status: 'blocked'; reason: RiskBlockReason; detail: string }
  | { status: 'rejected'; reason: BrokerRejectReason };

/** Places a post-only limit entry that rests restMs. Writes the order row as resting. */
export async function placeLimitEntry(
  args: {
    book: TraderBook;
    intent: EnterIntent;
    /** The price the limit is built from (the signal bar's close). */
    referencePrice: number;
    riskState: RiskState;
    caps: RiskCaps;
    sizeFraction: number;
    margin: MarginConfig;
    filter: ParsedVenueFilter | undefined;
    now: number;
    caller: string;
    restMs: number;
  },
  deps: ExecDeps
): Promise<{ result: LimitEntryResult; riskState: RiskState }> {
  const {
    book,
    intent,
    referencePrice,
    riskState,
    caps,
    sizeFraction,
    margin,
    filter,
    now,
    caller,
    restMs,
  } = args;

  // 1. Filter undefined or filter.symbol !== intent.symbol: skipped no_filter
  if (!filter || filter.symbol !== intent.symbol) {
    const detail = `venue filter missing for ${intent.symbol}`;
    await deps.store.appendAudit({
      t: now,
      kind: 'entry_skipped',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        symbol: intent.symbol,
        reason: 'no_filter',
        detail,
        score: intent.score,
        signalBarT: intent.signalBarT,
      },
    });
    return {
      result: { status: 'skipped', reason: 'no_filter', detail },
      riskState,
    };
  }

  // 2. Broker last quote: skipped no_quote
  const quote = deps.broker.lastQuote(intent.symbol);
  if (!quote) {
    const detail = `no quote available for ${intent.symbol}`;
    await deps.store.appendAudit({
      t: now,
      kind: 'entry_skipped',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        symbol: intent.symbol,
        reason: 'no_quote',
        detail,
        score: intent.score,
        signalBarT: intent.signalBarT,
      },
    });
    return {
      result: { status: 'skipped', reason: 'no_quote', detail },
      riskState,
    };
  }

  // 3. Limit price calculation: skipped no_limit_price
  const brokerSide: OrderSide = intent.side === 'long' ? 'buy' : 'sell';
  const limit = limitPriceFor(brokerSide, referencePrice, quote, filter.tickSize);
  if (!limit) {
    const detail = `no valid limit price for ${intent.symbol}`;
    await deps.store.appendAudit({
      t: now,
      kind: 'entry_skipped',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        symbol: intent.symbol,
        reason: 'no_limit_price',
        detail,
        score: intent.score,
        signalBarT: intent.signalBarT,
      },
    });
    return {
      result: { status: 'skipped', reason: 'no_limit_price', detail },
      riskState,
    };
  }

  // 4. Validate margin config: skipped invalid_input
  try {
    validateMarginConfig(margin);
  } catch (err) {
    const detail = `margin config refused: ${err instanceof Error ? err.message : String(err)}`;
    await deps.store.appendAudit({
      t: now,
      kind: 'entry_skipped',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        symbol: intent.symbol,
        reason: 'invalid_input',
        detail,
        score: intent.score,
        signalBarT: intent.signalBarT,
      },
    });
    return {
      result: { status: 'skipped', reason: 'invalid_input', detail },
      riskState,
    };
  }

  // 5. Size entry with orderType limit
  const sizing = sizeEntry({
    equity: riskState.equity,
    sizeFraction,
    leverage: margin.leverage,
    price: limit.price,
    orderType: 'limit',
    filter,
  });
  if (!sizing.ok) {
    await deps.store.appendAudit({
      t: now,
      kind: 'entry_skipped',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        symbol: intent.symbol,
        reason: sizing.reason,
        detail: sizing.detail,
        score: intent.score,
        signalBarT: intent.signalBarT,
      },
    });
    return {
      result: { status: 'skipped', reason: sizing.reason, detail: sizing.detail },
      riskState,
    };
  }

  // 6. Check risk order
  const riskDecision = checkOrder(
    { role: 'entry', symbol: intent.symbol, notional: sizing.notional },
    riskState,
    caps
  );
  if (!riskDecision.allow) {
    await deps.store.appendAudit({
      t: now,
      kind: 'risk_block',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        symbol: intent.symbol,
        reason: riskDecision.reason,
        detail: riskDecision.detail,
        score: intent.score,
        signalBarT: intent.signalBarT,
      },
    });
    return {
      result: { status: 'blocked', reason: riskDecision.reason, detail: riskDecision.detail },
      riskState,
    };
  }

  // 7. Place limit order with broker
  const orderId = deps.newId();
  const expiresAt = now + restMs;
  const events = deps.broker.place(
    {
      orderId,
      symbol: intent.symbol,
      side: brokerSide,
      type: 'limit',
      limitPrice: limit.price,
      qty: sizing.qty,
      tickSize: filter.tickSize,
      expiresAt,
    },
    now
  );

  const [firstEvent, ...extraEvents] = events;
  if (!firstEvent || extraEvents.length > 0) {
    throw new Error(`expected broker event, got ${events.length}`);
  }

  if (firstEvent.kind === 'rejected') {
    const orderRecord: TraderOrderRecord = {
      orderId,
      book,
      engineVersion: deps.engineVersion,
      ruleId: intent.ruleId,
      symbol: intent.symbol,
      side: brokerSide,
      type: 'limit',
      role: 'entry',
      limitPrice: limit.price,
      qty: sizing.qty,
      status: 'rejected',
      positionId: null,
      signalBarT: intent.signalBarT,
      replacesOrderId: null,
      reason: intent.reason,
      createdAt: now,
      expiresAt,
      closedAt: now,
      closeReason: firstEvent.reason,
    };
    await deps.store.insertOrder(orderRecord);
    await deps.store.appendAudit({
      t: now,
      kind: 'order_rejected',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        orderId,
        symbol: intent.symbol,
        reason: firstEvent.reason,
        role: 'entry',
      },
    });
    return {
      result: { status: 'rejected', reason: firstEvent.reason },
      riskState,
    };
  }

  if (firstEvent.kind === 'accepted') {
    const orderReason = limit.clamped
      ? `${intent.reason} (limit clamped to the touch)`
      : intent.reason;
    const orderRecord: TraderOrderRecord = {
      orderId,
      book,
      engineVersion: deps.engineVersion,
      ruleId: intent.ruleId,
      symbol: intent.symbol,
      side: brokerSide,
      type: 'limit',
      role: 'entry',
      limitPrice: limit.price,
      qty: sizing.qty,
      status: 'resting',
      positionId: null,
      signalBarT: intent.signalBarT,
      replacesOrderId: null,
      reason: orderReason,
      createdAt: now,
      expiresAt,
      closedAt: null,
      closeReason: null,
    };
    await deps.store.insertOrder(orderRecord);
    await deps.store.appendAudit({
      t: now,
      kind: 'order_placed',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        orderId,
        role: 'entry',
        side: brokerSide,
        qty: sizing.qty,
        limitPrice: limit.price,
        referencePrice,
        clamped: limit.clamped,
        expiresAt,
        notional: sizing.notional,
        score: intent.score,
        signalBarT: intent.signalBarT,
      },
    });
    return {
      result: {
        status: 'resting',
        orderId,
        limitPrice: limit.price,
        qty: sizing.qty,
        notional: sizing.notional,
        clamped: limit.clamped,
        expiresAt,
      },
      riskState: applyAllowed(riskState, {
        role: 'entry',
        symbol: intent.symbol,
        notional: sizing.notional,
      }),
    };
  }

  throw new Error(`expected accepted or rejected event from limit order, got ${firstEvent.kind}`);
}

export type LimitExitResult =
  | { status: 'resting'; orderId: string; limitPrice: number; expiresAt: number }
  | { status: 'skipped'; reason: 'no_filter' | 'no_quote'; detail: string }
  | { status: 'blocked'; reason: RiskBlockReason; detail: string }
  | { status: 'rejected'; reason: BrokerRejectReason };

/** Places a post-only limit exit at the touch for the whole position, resting restMs. Writes the order row as resting. */
export async function placeLimitExit(
  args: {
    position: TraderPositionRecord;
    riskOrder: RiskOrder;
    riskState: RiskState;
    caps: RiskCaps;
    filter: ParsedVenueFilter | undefined;
    ruleId: string;
    reason: string;
    now: number;
    caller: string;
    restMs: number;
  },
  deps: ExecDeps
): Promise<LimitExitResult> {
  const { position, riskOrder, riskState, caps, filter, ruleId, reason, now, caller, restMs } = args;

  // 1. Venue filter check
  if (!filter || filter.symbol !== position.symbol) {
    consumeOperatorFlatten(riskOrder);
    return {
      status: 'skipped',
      reason: 'no_filter',
      detail: `venue filter missing for ${position.symbol}`,
    };
  }

  // 2. Exit order matches open position
  if (!exitMatchesPosition(position, riskOrder) || riskOrder.role !== 'exit') {
    consumeOperatorFlatten(riskOrder);
    const detail = 'exit order does not match open position';
    await deps.store.appendAudit({
      t: now,
      kind: 'risk_block',
      caller,
      engineVersion: deps.engineVersion,
      book: position.book,
      symbol: position.symbol,
      detail: {
        symbol: position.symbol,
        positionId: position.positionId,
        reason: 'exit_not_reducing',
        detail,
        role: 'exit',
      },
    });
    return {
      status: 'blocked',
      reason: 'exit_not_reducing',
      detail,
    };
  }

  // 3. Risk check
  let decision: ReturnType<typeof checkOrder>;
  try {
    decision = checkOrder(riskOrder, riskState, caps);
  } finally {
    consumeOperatorFlatten(riskOrder);
  }
  if (!decision.allow) {
    await deps.store.appendAudit({
      t: now,
      kind: 'risk_block',
      caller,
      engineVersion: deps.engineVersion,
      book: position.book,
      symbol: position.symbol,
      detail: {
        symbol: position.symbol,
        positionId: position.positionId,
        reason: decision.reason,
        detail: decision.detail,
        role: 'exit',
      },
    });
    return {
      status: 'blocked',
      reason: decision.reason,
      detail: decision.detail,
    };
  }

  // 4. Broker last quote
  const quote = deps.broker.lastQuote(position.symbol);
  if (
    !quote ||
    typeof quote.bid !== 'number' ||
    !Number.isFinite(quote.bid) ||
    typeof quote.ask !== 'number' ||
    !Number.isFinite(quote.ask) ||
    quote.ask <= quote.bid
  ) {
    return {
      status: 'skipped',
      reason: 'no_quote',
      detail: `no valid quote for ${position.symbol}`,
    };
  }

  // 5. The touch: long exits with SELL at ceil(quote.ask), short with BUY at floor(quote.bid)
  const d = decimalsOf(filter.tickSize);
  const floor = (x: number) => Number((Math.floor(x / filter.tickSize + 1e-9) * filter.tickSize).toFixed(d));
  const ceil = (x: number) => Number((Math.ceil(x / filter.tickSize - 1e-9) * filter.tickSize).toFixed(d));
  const limitPrice = position.side === 'long' ? ceil(quote.ask) : floor(quote.bid);

  // 6. Place order on broker
  const orderId = deps.newId();
  const expiresAt = now + restMs;
  const events = deps.broker.place(
    {
      orderId,
      symbol: position.symbol,
      side: riskOrder.side,
      type: 'limit',
      limitPrice,
      qty: position.qty,
      tickSize: filter.tickSize,
      expiresAt,
    },
    now
  );

  const [firstEvent, ...extraEvents] = events;
  if (!firstEvent || extraEvents.length > 0) {
    throw new Error(`expected broker event, got ${events.length}`);
  }

  if (firstEvent.kind === 'rejected') {
    const orderRecord: TraderOrderRecord = {
      orderId,
      book: position.book,
      engineVersion: deps.engineVersion,
      ruleId,
      symbol: position.symbol,
      side: riskOrder.side,
      type: 'limit',
      role: 'exit',
      limitPrice,
      qty: position.qty,
      status: 'rejected',
      positionId: position.positionId,
      signalBarT: null,
      replacesOrderId: null,
      reason,
      createdAt: now,
      expiresAt,
      closedAt: now,
      closeReason: firstEvent.reason,
    };
    await deps.store.insertOrder(orderRecord);
    await deps.store.appendAudit({
      t: now,
      kind: 'order_rejected',
      caller,
      engineVersion: deps.engineVersion,
      book: position.book,
      symbol: position.symbol,
      detail: {
        orderId,
        symbol: position.symbol,
        reason: firstEvent.reason,
        role: 'exit',
        positionId: position.positionId,
      },
    });
    return {
      status: 'rejected',
      reason: firstEvent.reason,
    };
  }

  if (firstEvent.kind === 'accepted') {
    const orderRecord: TraderOrderRecord = {
      orderId,
      book: position.book,
      engineVersion: deps.engineVersion,
      ruleId,
      symbol: position.symbol,
      side: riskOrder.side,
      type: 'limit',
      role: 'exit',
      limitPrice,
      qty: position.qty,
      status: 'resting',
      positionId: position.positionId,
      signalBarT: null,
      replacesOrderId: null,
      reason,
      createdAt: now,
      expiresAt,
      closedAt: null,
      closeReason: null,
    };
    await deps.store.insertOrder(orderRecord);
    await deps.store.appendAudit({
      t: now,
      kind: 'order_placed',
      caller,
      engineVersion: deps.engineVersion,
      book: position.book,
      symbol: position.symbol,
      detail: {
        orderId,
        role: 'exit',
        positionId: position.positionId,
        side: riskOrder.side,
        qty: position.qty,
        limitPrice,
        expiresAt,
        reason,
      },
    });
    return {
      status: 'resting',
      orderId,
      limitPrice,
      expiresAt,
    };
  }

  throw new Error(`expected accepted or rejected event from limit exit order, got ${firstEvent.kind}`);
}
