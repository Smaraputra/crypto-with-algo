import type { VenueSnapshot } from './ports';
import {
  abandonOrder,
  cancelStopOrder,
  resolveMarketOrder,
  resolveStopOrder,
  sendMarketOrder,
} from './orders';
import {
  beginClose,
  coinHasOrders,
  isFinalOrder,
  isFlat,
  isHeld,
  newOrderRow,
  orderDepsOf,
  ordersOfKind,
  positionQty,
  qtyTolerance,
  haltFor,
  MAX_ORDER_SEQ,
  type TradeDeps,
} from './trade-common';
import { exitSideOf, liveExitClientId, liveTradeResult } from './plan';
import type { LiveTradeRecord } from './types';

/** Phase protected. paperClosed is true when the paper position this trade repeats has closed. */
export async function watchTrade(
  deps: TradeDeps,
  trade: LiveTradeRecord,
  snapshot: VenueSnapshot,
  paperClosed: boolean
): Promise<LiveTradeRecord> {
  if (trade.phase !== 'protected') {
    return trade;
  }
  if (snapshot.t <= trade.updatedAt) {
    return trade;
  }
  if (trade.stop === null || trade.entry === null) {
    const moved = await deps.store.transitionLiveTrade({
      venue: trade.venue,
      tradeId: trade.tradeId,
      from: ['protected'],
      patch: { phase: 'open', stop: null },
      now: deps.now(),
    });
    return moved ?? trade;
  }

  const qty = positionQty(snapshot, trade.symbol);
  if (Number.isNaN(qty)) {
    return trade;
  }

  if (paperClosed) {
    return beginClose(deps, trade, 'paper_exit');
  }

  if (isHeld(deps, snapshot, trade.symbol)) {
    // A coin that reads held again restarts the flat wait.
    deps.flatSeenAt.delete(trade.tradeId);
    if (snapshot.algoOrders.some((a) => a.clientAlgoId === trade.stop!.clientAlgoId)) {
      return trade;
    }

    const stopRow = await deps.store.getLiveOrder(trade.venue, trade.stop.clientAlgoId);
    if (!stopRow) {
      const moved = await deps.store.transitionLiveTrade({
        venue: trade.venue,
        tradeId: trade.tradeId,
        from: ['protected'],
        patch: { phase: 'open', stop: null },
        now: deps.now(),
      });
      deps.log('live_stop_lost', {
        tradeId: trade.tradeId,
        symbol: trade.symbol,
        clientId: trade.stop.clientAlgoId,
        status: null,
      });
      return moved ?? trade;
    }

    const resolved = isFinalOrder(stopRow)
      ? stopRow
      : await resolveStopOrder(orderDepsOf(deps), stopRow);

    // The stop fired: the snapshot's position was read a moment before the trigger and its order
    // list a moment after. That is a stop-out, never a lost stop.
    if (resolved.status === 'filled' || resolved.status === 'partial') {
      return beginClose(deps, trade, 'stop_fired');
    }

    if (isFinalOrder(resolved)) {
      const moved = await deps.store.transitionLiveTrade({
        venue: trade.venue,
        tradeId: trade.tradeId,
        from: ['protected'],
        patch: { phase: 'open', stop: null },
        now: deps.now(),
      });
      deps.log('live_stop_lost', {
        tradeId: trade.tradeId,
        symbol: trade.symbol,
        clientId: trade.stop.clientAlgoId,
        status: resolved.status,
      });
      return moved ?? trade;
    }

    return trade;
  }

  if (isFlat(deps, snapshot, trade.symbol)) {
    let firstFlat = deps.flatSeenAt.get(trade.tradeId);
    if (firstFlat === undefined) {
      firstFlat = snapshot.readT;
      deps.flatSeenAt.set(trade.tradeId, firstFlat);
      deps.log('live_flat_seen', { tradeId: trade.tradeId, symbol: trade.symbol });
    }

    const stopRow = await deps.store.getLiveOrder(trade.venue, trade.stop.clientAlgoId);
    const resolved =
      stopRow === null || isFinalOrder(stopRow)
        ? stopRow
        : await resolveStopOrder(orderDepsOf(deps), stopRow);

    if (resolved?.status === 'filled') {
      deps.flatSeenAt.delete(trade.tradeId);
      return beginClose(deps, trade, 'stop_fired');
    }

    if (resolved !== null && !isFinalOrder(resolved)) {
      // The row has no outcome yet. The position is called "gone without the stop" only when the
      // venue itself, asked now, says the stop still RESTS. A stop that triggered and whose fill is
      // not readable yet, a stop the venue does not show, and a read that fails are all waited for.
      let algo: Awaited<ReturnType<typeof deps.venue.algoOrderByClientId>>;
      try {
        algo = await deps.venue.algoOrderByClientId(trade.stop.clientAlgoId);
      } catch {
        return trade;
      }
      if (algo === null || algo.algoStatus !== 'NEW') {
        return trade;
      }
    }

    let forced: Array<{ orderId: number; time: number; autoCloseType: string; executedQty: number }>;
    try {
      forced = await deps.venue.forceOrders({
        symbol: trade.symbol,
        startTime: trade.entry.t - 1000,
      });
    } catch {
      return trade;
    }

    if (forced.length > 0) {
      deps.flatSeenAt.delete(trade.tradeId);
      return beginClose(deps, trade, 'liquidated', 'liquidated');
    }

    // The position is called gone only after the coin has read flat for mismatchConfirmMs: the
    // venue can show it flat a few seconds before it reports the fired stop as finished.
    if (snapshot.t - firstFlat < deps.config.mismatchConfirmMs) {
      return trade;
    }
    deps.flatSeenAt.delete(trade.tradeId);
    return beginClose(deps, trade, 'flatten', 'position_mismatch');
  }

  return trade;
}

/** Phase closing. */
export async function closeTrade(
  deps: TradeDeps,
  trade: LiveTradeRecord,
  snapshot: VenueSnapshot
): Promise<LiveTradeRecord> {
  if (trade.phase !== 'closing') {
    return trade;
  }
  if (snapshot.t <= trade.updatedAt) {
    return trade;
  }

  const qty = positionQty(snapshot, trade.symbol);
  if (Number.isNaN(qty)) {
    return trade;
  }

  const rows = await deps.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
  const exits = ordersOfKind(rows, 'exit');
  const stops = ordersOfKind(rows, 'stop');

  if (isHeld(deps, snapshot, trade.symbol)) {
    const isWrongSide =
      (trade.side === 'long' && qty < 0) || (trade.side === 'short' && qty > 0);
    if (isWrongSide) {
      deps.log('live_position_wrong_side', {
        tradeId: trade.tradeId,
        symbol: trade.symbol,
        side: trade.side,
        qty,
      });
      return trade;
    }

    const last = exits.length > 0 ? exits[exits.length - 1] : undefined;
    if (last && !isFinalOrder(last)) {
      if (last.status === 'pending' && last.sentAt === null) {
        // Never sent (also: given back because the venue client refused to send). It is sent again
        // on every pass, for as long as the coin is held. That it lasts is worth a halt.
        await sendMarketOrder(orderDepsOf(deps), last);
        if (trade.closeStartedAt !== null && deps.now() - trade.closeStartedAt >= deps.config.unresolvedHaltMs) {
          await haltFor(deps, trade, 'exit_failed');
        }
        return trade;
      }
      const row = await resolveMarketOrder(orderDepsOf(deps), last);
      if (
        !isFinalOrder(row) &&
        row.sentAt !== null &&
        deps.now() - row.sentAt >= deps.config.unresolvedHaltMs
      ) {
        await haltFor(deps, trade, 'unresolved_order');
      }
      return trade;
    }

    if (last && isFinalOrder(last) && last.updatedAt >= snapshot.t) {
      return trade;
    }

    if (exits.length >= deps.config.maxExitOrders) {
      // A halt is not a final state for a held position: the exits go on, spaced out, for as long
      // as the trade has client ids left.
      await haltFor(deps, trade, last?.status === 'partial' ? 'exit_partial' : 'exit_failed');
      if (exits.length > MAX_ORDER_SEQ) {
        return trade;
      }
      if (last && deps.now() - last.updatedAt < deps.config.retryBackoffMs) {
        return trade;
      }
    }

    const clientId = liveExitClientId(trade.tradeId, exits.length);
    const orderRow = newOrderRow({
      trade,
      kind: 'exit',
      clientId,
      side: exitSideOf(trade.side),
      qty: Math.abs(qty),
      triggerPrice: null,
      now: deps.now(),
    });
    await deps.store.insertLiveOrder(orderRow);
    const thatRow = await deps.store.getLiveOrder(trade.venue, clientId);
    if (thatRow) {
      await sendMarketOrder(orderDepsOf(deps), thatRow);
    }
    return trade;
  }

  if (isFlat(deps, snapshot, trade.symbol)) {
    for (const stop of stops) {
      if (!isFinalOrder(stop)) {
        if (stop.status === 'working') {
          await cancelStopOrder(orderDepsOf(deps), stop);
        } else if (stop.status === 'pending' && stop.sentAt === null) {
          await abandonOrder(orderDepsOf(deps), stop, 'abandoned');
        } else {
          await resolveStopOrder(orderDepsOf(deps), stop);
        }
      }
    }

    // The exits, and the entry too: a trade can open on the position the venue shows while its
    // entry order has no readable outcome yet, and the result needs that order's id.
    for (const order of [...ordersOfKind(rows, 'entry'), ...exits]) {
      if (!isFinalOrder(order)) {
        if (order.status === 'pending' && order.sentAt === null) {
          await abandonOrder(orderDepsOf(deps), order, 'abandoned');
        } else {
          await resolveMarketOrder(orderDepsOf(deps), order);
        }
      }
    }

    const refreshedRows = await deps.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    if (refreshedRows.some((r) => !isFinalOrder(r))) {
      return trade;
    }

    // A stop of THIS trade that the venue still lists although its row ended before this snapshot
    // (for example one taken for gone while the venue lagged) is cancelled by its id. Without this
    // it would keep the coin taken for ever.
    const stopIds = new Set(stops.map((st) => st.clientId));
    for (const algo of snapshot.algoOrders) {
      if (algo.symbol !== trade.symbol || !stopIds.has(algo.clientAlgoId)) continue;
      const rowOf = refreshedRows.find((r) => r.clientId === algo.clientAlgoId);
      if (rowOf && isFinalOrder(rowOf) && rowOf.updatedAt < snapshot.t) {
        try {
          await deps.venue.cancelAlgoOrder({ symbol: trade.symbol, algoId: algo.algoId });
          deps.log('live_stray_stop_cancelled', { tradeId: trade.tradeId, symbol: trade.symbol, clientId: algo.clientAlgoId });
        } catch (err) {
          deps.log('live_stray_stop_cancel_failed', { tradeId: trade.tradeId, symbol: trade.symbol, code: deps.venue.codeOf(err) });
        }
      }
    }

    if (coinHasOrders(snapshot, trade.symbol)) {
      return trade;
    }

    if (refreshedRows.some((r) => r.updatedAt >= snapshot.t)) {
      return trade;
    }

    const seq = await deps.store.nextLiveCloseSeq({
      venue: trade.venue,
      now: deps.now(),
    });

    const moved = await deps.store.transitionLiveTrade({
      venue: trade.venue,
      tradeId: trade.tradeId,
      from: ['closing'],
      patch: { phase: 'closed', flatAt: snapshot.t, closeSeq: seq },
      now: deps.now(),
    });

    if (moved) {
      deps.log('live_trade_closed', {
        tradeId: trade.tradeId,
        symbol: trade.symbol,
        closeSeq: seq,
        flatAt: snapshot.t,
      });
    }

    return moved ?? trade;
  }

  return trade;
}

/** Phase closed with a null result. */
export async function readTradeResult(
  deps: TradeDeps,
  trade: LiveTradeRecord
): Promise<LiveTradeRecord> {
  if (trade.phase !== 'closed' || trade.result !== null) {
    return trade;
  }
  if (trade.entry === null || trade.flatAt === null) {
    return trade;
  }

  const elapsed = deps.now() - trade.flatAt;
  if (elapsed < deps.config.resultDelayMs) {
    return trade;
  }
  if (elapsed > deps.config.resultGiveUpMs) {
    return trade;
  }
  // Funding settles on the hour. A trade held across the start of the hour it went flat in may
  // have a payment that is not in the income list yet: its result waits, with no call.
  const flatHour = Math.floor(trade.flatAt / 3_600_000) * 3_600_000;
  if (flatHour > trade.entry.t && deps.now() < flatHour + deps.config.fundingSettleMs) {
    return trade;
  }

  let fills: Array<{
    orderId: number;
    side: string;
    qty: number;
    realizedPnl: number;
    commission: number;
    commissionAsset: string;
  }>;
  try {
    fills = await deps.venue.userTrades({
      symbol: trade.symbol,
      startTime: trade.entry.t - 2000,
      endTime: trade.flatAt + 2000,
    });
  } catch {
    return trade;
  }

  const rows = await deps.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
  const knownOrderIds: number[] = [];
  for (const r of rows) {
    if (r.kind === 'entry' || r.kind === 'exit' || r.kind === 'flatten') {
      if (typeof r.venueOrderId === 'number') {
        knownOrderIds.push(r.venueOrderId);
      }
    } else if (r.kind === 'stop') {
      if (typeof r.triggeredOrderId === 'number') {
        knownOrderIds.push(r.triggeredOrderId);
      }
    }
  }

  // A liquidation's fills belong to this trade although no row of it knows their order. Every
  // other fill on the coin in the window is another trade's (a re-entry made moments after this
  // trade went flat) and is counted, never summed.
  try {
    const forced = await deps.venue.forceOrders({ symbol: trade.symbol, startTime: trade.entry.t - 2000 });
    for (const f of forced) {
      if (f.time <= trade.flatAt + 2000) {
        knownOrderIds.push(f.orderId);
      }
    }
  } catch {
    return trade;
  }

  // The trade's own fills must net to no position. When they do not, an order of the trade is not
  // known by its id yet (or a fill is not listed yet): a result summed now would miss a leg and
  // could turn a loss into a win. It is read again later.
  const ownIds = new Set(knownOrderIds);
  let netQty = 0;
  for (const f of fills) {
    if (ownIds.has(f.orderId)) {
      netQty += String(f.side).toUpperCase() === 'BUY' ? f.qty : -f.qty;
    }
  }
  if (!(Math.abs(netQty) <= qtyTolerance(deps, trade.symbol))) {
    deps.log('live_result_unbalanced', { tradeId: trade.tradeId, symbol: trade.symbol, netQty });
    return trade;
  }

  let payments: Array<{ income: number; time: number }> = [];
  let fundingMissing = false;
  try {
    payments = await deps.venue.fundingIncome({
      symbol: trade.symbol,
      startTime: trade.entry.t,
      endTime: trade.flatAt,
    });
  } catch {
    if (deps.now() - trade.flatAt >= deps.config.fundingWaitMs) {
      fundingMissing = true;
      payments = [];
    } else {
      return trade;
    }
  }

  const result = liveTradeResult({
    fills: fills.map((f) => ({
      orderId: f.orderId,
      realizedPnl: f.realizedPnl,
      commission: f.commission,
      commissionAsset: f.commissionAsset,
    })),
    knownOrderIds,
    funding: payments.map((p) => p.income),
    fundingMissing,
    readAt: deps.now(),
  });

  if (result === null) {
    deps.log('live_result_unreadable', {
      tradeId: trade.tradeId,
      symbol: trade.symbol,
    });
    return trade;
  }

  const written = await deps.store.writeLiveTradeResult({
    venue: trade.venue,
    tradeId: trade.tradeId,
    result,
    now: deps.now(),
  });
  deps.log('live_result', {
    tradeId: trade.tradeId,
    symbol: trade.symbol,
    net: result.net,
    pnl: result.pnl,
    commission: result.commission,
    funding: result.funding,
  });

  if (written) {
    return { ...trade, result };
  }
  return trade;
}
