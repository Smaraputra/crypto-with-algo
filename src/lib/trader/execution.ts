import { roundPrice } from '@/lib/trade-plan/venue';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import type { EnterIntent, SizingSkipReason } from './intents';
import { sizeEntry } from './intents';
import type { MarginConfig } from './margin';
import { liquidationFee, liquidationPrice, realisedPnlOnClose, validateMarginConfig } from './margin';
import type { BrokerEvent, BrokerRejectReason, PaperBroker } from './paper-broker';
import type { RiskBlockReason, RiskCaps, RiskOrder, RiskState } from './risk';
import { checkOrder, consumeOperatorFlatten, isOperatorFlatten } from './risk';
import { DuplicateRecordError } from './store';
import type {
  OrderSide,
  OrderStatus,
  PositionSide,
  TraderAuditRecord,
  TraderBook,
  TraderFillRecord,
  TraderOrderRecord,
  TraderPositionRecord,
} from './types';

/** The store functions this module writes through. The real store module satisfies it. */
export interface ExecStore {
  insertPosition(rec: TraderPositionRecord): Promise<void>;
  insertOrder(rec: TraderOrderRecord): Promise<void>;
  insertFill(rec: TraderFillRecord): Promise<void>;
  closePosition(
    positionId: string,
    patch: {
      exitPrice: number;
      exitT: number;
      exitReason: string;
      fees: number;
      funding: number;
      realisedPnl: number;
    }
  ): Promise<boolean>;
  sumFunding(positionId: string): Promise<number>;
  appendAudit(row: TraderAuditRecord): Promise<void>;
  /** Moves a resting order out of 'resting'. False, and nothing written, when it is missing or not resting. */
  closeOrder(
    orderId: string,
    patch: { status: Exclude<OrderStatus, 'resting'>; closedAt: number; closeReason: string; positionId?: string }
  ): Promise<boolean>;
}

/** A broker fill as the fill writers take it. */
export type BrokerFill = Extract<BrokerEvent, { kind: 'fill' }>;

/**
 * How a fill writer handles the order row. insert: a market order, whose row is written once, filled.
 * close: a resting limit order, whose row exists and is moved to filled.
 */
export type FillOrderRow = { kind: 'insert'; replacesOrderId: string | null } | { kind: 'close' };

/**
 * The time an order is stamped with. Since engine version 7 an order carries the moment it is SENT,
 * which the caller gives as sentAt when it is later than the tick's clock (the tick that decides a
 * bar runs for seconds). Without one, or with one that is not a later finite time, it is `now`, so
 * every caller that passes none behaves as before.
 */
export function sendTimeOf(sentAt: number | undefined, now: number): number {
  return typeof sentAt === 'number' && Number.isFinite(sentAt) && sentAt > now ? sentAt : now;
}

/**
 * The protective stop of a position: stopPct below the fill for a long, above it for a short, rounded
 * to the tick. Null when the position has no stop (stopPct null).
 */
export function stopPriceOf(side: PositionSide, fillPrice: number, stopPct: number | null, tickSize: number): number | null {
  if (stopPct === null) {
    return null;
  }
  if (!(stopPct > 0 && stopPct < 1) || !(fillPrice > 0) || !(tickSize > 0)) {
    throw new RangeError(`stop of ${stopPct} on price ${fillPrice} with tick ${tickSize} is not valid`);
  }
  return roundPrice(side === 'long' ? fillPrice * (1 - stopPct) : fillPrice * (1 + stopPct), tickSize);
}

/**
 * The take-profit of a position, the mirror of stopPriceOf: stopPct above the fill for a long, below it
 * for a short, rounded to the tick. Null when the position has no stop distance (stopPct null).
 */
export function targetPriceOf(side: PositionSide, fillPrice: number, stopPct: number | null, tickSize: number): number | null {
  if (stopPct === null) {
    return null;
  }
  if (!(stopPct > 0 && stopPct < 1) || !(fillPrice > 0) || !(tickSize > 0)) {
    throw new RangeError(`target of ${stopPct} on price ${fillPrice} with tick ${tickSize} is not valid`);
  }
  return roundPrice(side === 'long' ? fillPrice * (1 + stopPct) : fillPrice * (1 - stopPct), tickSize);
}

export interface ExecDeps {
  store: ExecStore;
  broker: PaperBroker;
  newId: () => string;
  engineVersion: number;
  /** Engine version 9: the rule ids whose entries get a take-profit (exitPlan.targetPrice). Absent: none. */
  targetRuleIds?: ReadonlySet<string>;
}

export type EntryResult =
  | { status: 'filled'; orderId: string; positionId: string; qty: number; price: number; fee: number; notional: number }
  | { status: 'skipped'; reason: SizingSkipReason | 'no_quote' | 'no_filter' | 'unsupported_order_type'; detail: string }
  | { status: 'blocked'; reason: RiskBlockReason; detail: string }
  | { status: 'rejected'; reason: BrokerRejectReason }
  | { status: 'conflict'; detail: string };

export async function executeEntry(
  args: {
    book: TraderBook;
    intent: EnterIntent;
    riskState: RiskState;
    caps: RiskCaps;
    /** Fraction of equity posted as margin for the position. */
    sizeFraction: number;
    margin: MarginConfig;
    filter: ParsedVenueFilter | undefined;
    now: number;
    /** The moment the order is sent, when later than now: it stamps the order and its fill. Audit rows keep now. */
    sentAt?: number;
    /** 'engine' or a caller label, for the audit rows. */
    caller: string;
    /** The limit order this market order replaces (a fallback after the limit rested unfilled). Default null. */
    replacesOrderId?: string | null;
    /** The protective stop as a fraction of the fill price. Default null: no stop. */
    stopPct?: number | null;
  },
  deps: ExecDeps
): Promise<{ result: EntryResult; riskState: RiskState }> {
  const { book, intent, riskState, caps, sizeFraction, margin, filter, now, caller } = args;
  const sentAt = sendTimeOf(args.sentAt, now);
  const replacesOrderId = args.replacesOrderId ?? null;
  const stopPct = args.stopPct ?? null;

  // 1. intent.orderType !== 'market': skipped, unsupported_order_type
  if (intent.orderType !== 'market') {
    const detail = `orderType ${intent.orderType} is not supported, expected market`;
    await deps.store.appendAudit({
      t: now,
      kind: 'entry_skipped',
      caller,
      engineVersion: deps.engineVersion,
      book,
      symbol: intent.symbol,
      detail: {
        symbol: intent.symbol,
        reason: 'unsupported_order_type',
        detail,
        score: intent.score,
        signalBarT: intent.signalBarT,
      },
    });
    return {
      result: { status: 'skipped', reason: 'unsupported_order_type', detail },
      riskState,
    };
  }

  // 2. filter undefined, or the filter of another symbol: skipped, no_filter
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

  // 3. The reference price is the price the broker would fill a market order at right now (the far
  // touch moved by the slippage), so the notional that is sized and risk-checked is the notional
  // that fills. No stored quote: skipped, no_quote.
  const brokerSide: OrderSide = intent.side === 'long' ? 'buy' : 'sell';
  const price = deps.broker.marketFillPrice(intent.symbol, brokerSide);
  if (price === null) {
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

  // A broken margin config must stop the entry before any order exists.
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

  // 4. sizeEntry({ equity: riskState.equity, sizeFraction, leverage: margin.leverage, price, orderType: 'market', filter }).
  // Not ok: skipped with its reason and detail.
  const sizing = sizeEntry({
    equity: riskState.equity,
    sizeFraction,
    leverage: margin.leverage,
    price,
    orderType: 'market',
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

  // 5. checkOrder({ role: 'entry', symbol, notional: sizing.notional }, riskState, caps). Not allowed: blocked.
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

  // 6. orderId = deps.newId(). events = deps.broker.place(...)
  const orderId = deps.newId();
  const events = deps.broker.place(
    {
      orderId,
      symbol: intent.symbol,
      side: brokerSide,
      type: 'market',
      limitPrice: null,
      qty: sizing.qty,
      tickSize: filter.tickSize,
      expiresAt: null,
    },
    sentAt
  );

  const [firstEvent, ...extraEvents] = events;
  if (!firstEvent || extraEvents.length > 0) {
    throw new Error(`expected broker event, got ${events.length}`);
  }

  // A rejected event: write order row with status: 'rejected', then audit row order_rejected
  if (firstEvent.kind === 'rejected') {
    const orderRecord: TraderOrderRecord = {
      orderId,
      book,
      engineVersion: deps.engineVersion,
      ruleId: intent.ruleId,
      symbol: intent.symbol,
      side: brokerSide,
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: sizing.qty,
      status: 'rejected',
      positionId: null,
      signalBarT: intent.signalBarT,
      replacesOrderId,
      reason: intent.reason,
      createdAt: sentAt,
      expiresAt: null,
      closedAt: sentAt,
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
      detail: { orderId, symbol: intent.symbol, reason: firstEvent.reason },
    });
    return {
      result: { status: 'rejected', reason: firstEvent.reason },
      riskState,
    };
  }

  if (firstEvent.kind !== 'fill') {
    throw new Error(`expected fill event from market order, got ${firstEvent.kind}`);
  }

  const written = await writeEntryFill(
    {
      book,
      intent,
      orderId,
      fill: firstEvent,
      margin,
      placedAt: sentAt,
      now,
      caller,
      stopPct,
      tickSize: filter.tickSize,
      order: { kind: 'insert', replacesOrderId },
    },
    deps
  );
  if (written.status === 'conflict') {
    return { result: written, riskState };
  }
  const { positionId, notional } = written;
  const fill = firstEvent;

  // 8. Result filled. The returned riskState is a NEW object
  const nextRiskState: RiskState = {
    ...riskState,
    equity: riskState.equity - fill.fee,
    openNotional: riskState.openNotional + notional,
    openPositions: riskState.openPositions + 1,
    busySymbols: [...riskState.busySymbols, intent.symbol],
  };

  return {
    result: {
      status: 'filled',
      orderId,
      positionId,
      qty: fill.qty,
      price: fill.price,
      fee: fill.fee,
      notional,
    },
    riskState: nextRiskState,
  };
}

/**
 * Writes the rows of a filled entry, in this order: position, order, fill, audit. The order row is
 * inserted (market) or moved from resting to filled with the position's id (limit). A position that is
 * already open for the book and symbol is a conflict: an entry_conflict row and no position, order
 * insert or fill row (a resting limit row is still closed as filled, so it is never left resting).
 */
export async function writeEntryFill(
  args: {
    book: TraderBook;
    intent: EnterIntent;
    orderId: string;
    fill: BrokerFill;
    margin: MarginConfig;
    /** When the order was placed: the createdAt of an inserted order row. */
    placedAt: number;
    /** The time of the audit rows. */
    now: number;
    caller: string;
    /** The protective stop as a fraction of the fill price, or null for none. */
    stopPct: number | null;
    tickSize: number;
    order: FillOrderRow;
  },
  deps: ExecDeps
): Promise<{ status: 'filled'; positionId: string; notional: number } | { status: 'conflict'; detail: string }> {
  const { book, intent, orderId, fill, margin, placedAt, now, caller, stopPct, tickSize, order } = args;
  const stopPrice = stopPriceOf(intent.side, fill.price, stopPct, tickSize);
  const targetPrice =
    deps.targetRuleIds?.has(intent.ruleId) && stopPct !== null
      ? targetPriceOf(intent.side, fill.price, stopPct, tickSize)
      : null;

  // 7. On the fill, positionId = deps.newId() and write, in THIS order:
  const positionId = deps.newId();
  const positionRecord: TraderPositionRecord = {
    positionId,
    book,
    engineVersion: deps.engineVersion,
    ruleId: intent.ruleId,
    symbol: intent.symbol,
    side: intent.side,
    qty: fill.qty,
    entryPrice: fill.price,
    entryT: fill.t,
    leverage: margin.leverage,
    liquidationPrice: liquidationPrice(intent.side, fill.price, margin),
    exitPlan:
      targetPrice !== null
        ? { timeStopAt: intent.timeStopAt, stopPrice, targetPrice }
        : { timeStopAt: intent.timeStopAt, stopPrice },
    status: 'open',
    exitPrice: null,
    exitT: null,
    exitReason: null,
    fees: fill.fee,
    funding: 0,
    realisedPnl: null,
  };

  try {
    await deps.store.insertPosition(positionRecord);
  } catch (err) {
    if (
      err instanceof DuplicateRecordError ||
      (err as { name?: string })?.name === 'DuplicateRecordError'
    ) {
      const detailMsg = (err as Error).message;
      if (order.kind === 'close') {
        await deps.store.closeOrder(orderId, { status: 'filled', closedAt: fill.t, closeReason: 'filled: position conflict' });
      }
      await deps.store.appendAudit({
        t: now,
        kind: 'entry_conflict',
        caller,
        engineVersion: deps.engineVersion,
        book,
        symbol: intent.symbol,
        detail: { orderId, symbol: intent.symbol, detail: detailMsg },
      });
      return { status: 'conflict', detail: detailMsg };
    }
    throw err;
  }

  // 7b. The order row
  if (order.kind === 'insert') {
    const orderRecord: TraderOrderRecord = {
      orderId,
      book,
      engineVersion: deps.engineVersion,
      ruleId: intent.ruleId,
      symbol: intent.symbol,
      side: fill.side,
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: fill.qty,
      status: 'filled',
      positionId,
      signalBarT: intent.signalBarT,
      replacesOrderId: order.replacesOrderId,
      reason: intent.reason,
      createdAt: placedAt,
      expiresAt: null,
      closedAt: fill.t,
      closeReason: 'filled',
    };
    await deps.store.insertOrder(orderRecord);
  } else {
    await deps.store.closeOrder(orderId, { status: 'filled', closedAt: fill.t, closeReason: 'filled', positionId });
  }

  // 7c. insertFill
  const fillRecord: TraderFillRecord = {
    fillId: `${orderId}:1`,
    orderId,
    book,
    engineVersion: deps.engineVersion,
    symbol: intent.symbol,
    side: fill.side,
    price: fill.price,
    qty: fill.qty,
    fee: fill.fee,
    liquidity: fill.liquidity,
    t: fill.t,
    bid: fill.bid,
    ask: fill.ask,
  };
  await deps.store.insertFill(fillRecord);

  // 7d. appendAudit. A market entry without a stop or a replaced order writes the same row as before.
  const notional = fill.qty * fill.price;
  await deps.store.appendAudit({
    t: now,
    kind: 'order_filled',
    caller,
    engineVersion: deps.engineVersion,
    book,
    symbol: intent.symbol,
    detail: {
      orderId,
      positionId,
      role: 'entry',
      side: fill.side,
      qty: fill.qty,
      price: fill.price,
      fee: fill.fee,
      notional,
      score: intent.score,
      signalBarT: intent.signalBarT,
      ...(order.kind === 'close' ? { liquidity: fill.liquidity } : {}),
      ...(order.kind === 'insert' && order.replacesOrderId !== null ? { replacesOrderId: order.replacesOrderId } : {}),
      ...(stopPrice !== null ? { stopPrice } : {}),
      ...(targetPrice !== null ? { targetPrice } : {}),
    },
  });

  return { status: 'filled', positionId, notional };
}

export type ExitResult =
  | { status: 'closed'; orderId: string; price: number; fee: number; realisedPnl: number }
  | { status: 'blocked'; reason: RiskBlockReason; detail: string }
  | { status: 'rejected'; reason: BrokerRejectReason }
  | { status: 'skipped'; reason: 'no_filter'; detail: string }
  | { status: 'conflict'; detail: string };

/**
 * True when the exit order that is risk-checked is the order that will be placed, on the stored open
 * position it closes in full: same symbol, the checked position's side and quantity equal the stored
 * ones, and the order's quantity is the position's (within 1e-9 of it).
 */
export function exitMatchesPosition(position: TraderPositionRecord, riskOrder: RiskOrder): boolean {
  const checkedPosition = riskOrder.role === 'exit' ? riskOrder.position : null;
  const qtyTolerance = position.qty * 1e-9;
  return (
    position.status === 'open' &&
    riskOrder.role === 'exit' &&
    checkedPosition !== null &&
    riskOrder.symbol === position.symbol &&
    checkedPosition.symbol === position.symbol &&
    checkedPosition.side === position.side &&
    Math.abs(checkedPosition.qty - position.qty) <= qtyTolerance &&
    Math.abs(riskOrder.qty - position.qty) <= qtyTolerance
  );
}

export async function executeExit(
  args: {
    /** The stored OPEN position to close in full. */
    position: TraderPositionRecord;
    /** The exit as the risk check sees it. Built by the caller. */
    riskOrder: RiskOrder;
    riskState: RiskState;
    caps: RiskCaps;
    filter: ParsedVenueFilter | undefined;
    /** Stored as the order's ruleId, for example the rule id or 'operator-flatten'. */
    ruleId: string;
    /** Stored as the position's exitReason and the order's reason. */
    reason: string;
    now: number;
    /** The moment the order is sent, when later than now: it stamps the order and its fill. Audit rows keep now. */
    sentAt?: number;
    caller: string;
    /** The limit exit this market order replaces (a fallback after the limit rested unfilled). Default null. */
    replacesOrderId?: string | null;
  },
  deps: ExecDeps
): Promise<ExitResult> {
  const { position, riskOrder, riskState, caps, filter, ruleId, reason, now, caller } = args;
  const sentAt = sendTimeOf(args.sentAt, now);
  const replacesOrderId = args.replacesOrderId ?? null;

  // An operator flatten passes a killed check at most once and belongs to this one attempt. The
  // marker is read here and removed on every path, also when the attempt is skipped or blocked.
  const isOperatorFlattenOrder = isOperatorFlatten(riskOrder);

  // 1. filter undefined, or the filter of another symbol: skipped, no_filter (no audit row)
  if (!filter || filter.symbol !== position.symbol) {
    consumeOperatorFlatten(riskOrder);
    return {
      status: 'skipped',
      reason: 'no_filter',
      detail: `venue filter missing for ${position.symbol}`,
    };
  }

  // 2. The order that is checked must be the order that is placed, on the position that is closed.
  // Result blocked with reason exit_not_reducing (and one risk_block audit row, as in step 3) unless ALL hold.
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

  // 3. checkOrder(riskOrder, riskState, caps). The marker is removed right after the check,
  // whatever it decided.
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


  // 4. The order closes the position in full: side is riskOrder.side, qty is position.qty.
  const orderId = deps.newId();
  const events = deps.broker.place(
    {
      orderId,
      symbol: position.symbol,
      side: riskOrder.side,
      type: 'market',
      limitPrice: null,
      qty: position.qty,
      tickSize: filter.tickSize,
      expiresAt: null,
    },
    sentAt
  );

  const [firstEvent, ...extraEvents] = events;
  if (!firstEvent || extraEvents.length > 0) {
    throw new Error(`expected broker event, got ${events.length}`);
  }

  // A rejected event: result rejected with the broker's reason. NO order row and NO audit row
  if (firstEvent.kind === 'rejected') {
    return {
      status: 'rejected',
      reason: firstEvent.reason,
    };
  }

  if (firstEvent.kind !== 'fill') {
    throw new Error(`expected fill event from market order, got ${firstEvent.kind}`);
  }

  return writeExitFill(
    {
      position,
      orderId,
      fill: firstEvent,
      ruleId,
      reason,
      placedAt: sentAt,
      now,
      caller,
      operatorFlatten: isOperatorFlattenOrder,
      order: { kind: 'insert', replacesOrderId },
    },
    deps
  );
}

/**
 * Writes the rows of a filled exit, in this order: position closed, order, fill, audit. The order row is
 * inserted (market) or moved from resting to filled (limit). A position that is no longer open is a
 * conflict: an exit_conflict row and nothing else (a resting limit row is still closed as filled).
 */
export async function writeExitFill(
  args: {
    /** The stored OPEN position the fill closes in full. */
    position: TraderPositionRecord;
    orderId: string;
    fill: BrokerFill;
    ruleId: string;
    /** Stored as the position's exitReason (and the order's reason when the row is inserted). */
    reason: string;
    /** When the order was placed: the createdAt of an inserted order row. */
    placedAt: number;
    /** The time of the audit rows. */
    now: number;
    caller: string;
    operatorFlatten: boolean;
    order: FillOrderRow;
  },
  deps: ExecDeps
): Promise<Extract<ExitResult, { status: 'closed' | 'conflict' }>> {
  const { position, orderId, fill, ruleId, reason, placedAt, now, caller, operatorFlatten, order } = args;

  // 5. On the fill
  const funding = await deps.store.sumFunding(position.positionId);
  const fees = position.fees + fill.fee;
  const realisedPnl = realisedPnlOnClose(
    position.side,
    position.qty,
    position.entryPrice,
    fill.price,
    fees,
    funding
  );

  // 5a. closePosition
  const closed = await deps.store.closePosition(position.positionId, {
    exitPrice: fill.price,
    exitT: fill.t,
    exitReason: reason,
    fees,
    funding,
    realisedPnl,
  });

  if (!closed) {
    const detailMsg = 'position is no longer open';
    if (order.kind === 'close') {
      await deps.store.closeOrder(orderId, { status: 'filled', closedAt: fill.t, closeReason: 'filled: position no longer open' });
    }
    await deps.store.appendAudit({
      t: now,
      kind: 'exit_conflict',
      caller,
      engineVersion: deps.engineVersion,
      book: position.book,
      symbol: position.symbol,
      detail: {
        orderId,
        positionId: position.positionId,
        symbol: position.symbol,
        detail: detailMsg,
      },
    });
    return {
      status: 'conflict',
      detail: detailMsg,
    };
  }

  // 5b. The order row
  if (order.kind === 'insert') {
    const orderRecord: TraderOrderRecord = {
      orderId,
      book: position.book,
      engineVersion: deps.engineVersion,
      ruleId,
      symbol: position.symbol,
      side: fill.side,
      type: 'market',
      role: 'exit',
      limitPrice: null,
      qty: fill.qty,
      status: 'filled',
      positionId: position.positionId,
      signalBarT: null,
      replacesOrderId: order.replacesOrderId,
      reason,
      createdAt: placedAt,
      expiresAt: null,
      closedAt: fill.t,
      closeReason: 'filled',
    };
    await deps.store.insertOrder(orderRecord);
  } else {
    await deps.store.closeOrder(orderId, { status: 'filled', closedAt: fill.t, closeReason: 'filled' });
  }

  // 5c. insertFill
  const fillRecord: TraderFillRecord = {
    fillId: `${orderId}:1`,
    orderId,
    book: position.book,
    engineVersion: deps.engineVersion,
    symbol: position.symbol,
    side: fill.side,
    price: fill.price,
    qty: fill.qty,
    fee: fill.fee,
    liquidity: fill.liquidity,
    t: fill.t,
    bid: fill.bid,
    ask: fill.ask,
  };
  await deps.store.insertFill(fillRecord);

  // 5d. appendAudit. A market exit that replaces nothing writes the same row as before.
  await deps.store.appendAudit({
    t: now,
    kind: 'position_closed',
    caller,
    engineVersion: deps.engineVersion,
    book: position.book,
    symbol: position.symbol,
    detail: {
      orderId,
      positionId: position.positionId,
      side: fill.side,
      qty: fill.qty,
      price: fill.price,
      fee: fill.fee,
      fees,
      funding,
      realisedPnl,
      reason,
      operatorFlatten,
      ...(order.kind === 'close' ? { liquidity: fill.liquidity } : {}),
      ...(order.kind === 'insert' && order.replacesOrderId !== null ? { replacesOrderId: order.replacesOrderId } : {}),
    },
  });

  // 6. Result closed
  return {
    status: 'closed',
    orderId,
    price: fill.price,
    fee: fill.fee,
    realisedPnl,
  };
}

export type LiquidationResult =
  | { status: 'closed'; orderId: string; price: number; fee: number; realisedPnl: number }
  | { status: 'conflict'; detail: string };

/** Closes a position at its liquidation price with the liquidation fee. No broker order and no risk check: the venue would do this by force. */
export async function executeLiquidation(
  args: { position: TraderPositionRecord; margin: MarginConfig; now: number },
  deps: ExecDeps
): Promise<LiquidationResult> {
  const { position, margin, now } = args;

  if (position.status !== 'open') {
    throw new RangeError(
      `cannot liquidate position with status ${position.status}, expected open`
    );
  }
  if (position.liquidationPrice === null) {
    throw new RangeError('cannot liquidate position with null liquidationPrice');
  }

  const liq = position.liquidationPrice;
  const fee = liquidationFee(position.qty, liq, margin);
  const funding = await deps.store.sumFunding(position.positionId);
  const fees = position.fees + fee;
  const realisedPnl = realisedPnlOnClose(
    position.side,
    position.qty,
    position.entryPrice,
    liq,
    fees,
    funding
  );

  const orderId = deps.newId();

  // 1. closePosition
  const closed = await deps.store.closePosition(position.positionId, {
    exitPrice: liq,
    exitT: now,
    exitReason: 'liquidated',
    fees,
    funding,
    realisedPnl,
  });

  if (!closed) {
    const detailMsg = 'position is no longer open';
    await deps.store.appendAudit({
      t: now,
      kind: 'exit_conflict',
      caller: 'engine',
      engineVersion: deps.engineVersion,
      book: position.book,
      symbol: position.symbol,
      detail: {
        orderId,
        positionId: position.positionId,
        symbol: position.symbol,
        detail: detailMsg,
      },
    });
    return {
      status: 'conflict',
      detail: detailMsg,
    };
  }

  // 2. insertOrder
  const orderSide: OrderSide = position.side === 'long' ? 'sell' : 'buy';
  const orderRecord: TraderOrderRecord = {
    orderId,
    book: position.book,
    engineVersion: deps.engineVersion,
    ruleId: 'liquidation',
    symbol: position.symbol,
    side: orderSide,
    type: 'market',
    role: 'exit',
    limitPrice: null,
    qty: position.qty,
    status: 'filled',
    positionId: position.positionId,
    signalBarT: null,
    replacesOrderId: null,
    reason: 'mark price reached the liquidation price',
    createdAt: now,
    expiresAt: null,
    closedAt: now,
    closeReason: 'filled',
  };
  await deps.store.insertOrder(orderRecord);

  // 3. insertFill
  const quote = deps.broker.lastQuote(position.symbol);
  const fillRecord: TraderFillRecord = {
    fillId: `${orderId}:1`,
    orderId,
    book: position.book,
    engineVersion: deps.engineVersion,
    symbol: position.symbol,
    side: orderSide,
    price: liq,
    qty: position.qty,
    fee,
    liquidity: 'taker',
    t: now,
    bid: quote?.bid ?? liq,
    ask: quote?.ask ?? liq,
  };
  await deps.store.insertFill(fillRecord);

  // 4. appendAudit
  await deps.store.appendAudit({
    t: now,
    kind: 'liquidation',
    caller: 'engine',
    engineVersion: deps.engineVersion,
    book: position.book,
    symbol: position.symbol,
    detail: {
      orderId,
      positionId: position.positionId,
      side: orderSide,
      qty: position.qty,
      price: liq,
      fee,
      fees,
      funding,
      realisedPnl,
      reason: 'mark price reached the liquidation price',
    },
  });

  return {
    status: 'closed',
    orderId,
    price: liq,
    fee,
    realisedPnl,
  };
}
