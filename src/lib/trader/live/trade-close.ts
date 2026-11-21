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
  haltFor,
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
    const stopRow = await deps.store.getLiveOrder(trade.venue, trade.stop.clientAlgoId);
    const resolved =
      stopRow === null || isFinalOrder(stopRow)
        ? stopRow
        : await resolveStopOrder(orderDepsOf(deps), stopRow);

    if (resolved?.status === 'filled') {
      return beginClose(deps, trade, 'stop_fired');
    }

    if (resolved !== null && !isFinalOrder(resolved) && resolved.venueStatus === 'FINISHED') {
      return trade;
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
      return beginClose(deps, trade, 'liquidated', 'liquidated');
    }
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
        await sendMarketOrder(orderDepsOf(deps), last);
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
      await haltFor(deps, trade, last?.status === 'partial' ? 'exit_partial' : 'exit_failed');
      return trade;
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

    for (const exit of exits) {
      if (!isFinalOrder(exit)) {
        if (exit.status === 'pending' && exit.sentAt === null) {
          await abandonOrder(orderDepsOf(deps), exit, 'abandoned');
        } else {
          await resolveMarketOrder(orderDepsOf(deps), exit);
        }
      }
    }

    const refreshedRows = await deps.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
    const refreshedStopsAndExits = refreshedRows.filter(
      (r) => r.kind === 'stop' || r.kind === 'exit'
    );
    if (refreshedStopsAndExits.some((r) => !isFinalOrder(r))) {
      return trade;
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
