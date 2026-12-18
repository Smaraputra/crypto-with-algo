import {
  STOP_THROUGH_CODE,
  abandonOrder,
  resolveMarketOrder,
  resolveStopOrder,
  sendMarketOrder,
  sendStopOrder,
} from './orders';
import {
  entrySideOf,
  exitSideOf,
  liquidationRoom,
  liveEntryClientId,
  liveStopClientId,
} from './plan';
import type { VenueSnapshot } from './ports';
import {
  MAX_ORDER_SEQ,
  beginClose,
  coinHasOrders,
  endUnopened,
  haltFor,
  isFinalOrder,
  isFlat,
  newOrderRow,
  orderDepsOf,
  orderSeqOf,
  ordersOfKind,
  positionLiqPrice,
  positionQty,
  type TradeDeps,
} from './trade-common';
import type {
  LiveEndReason,
  LiveOrderRecord,
  LiveTradeRecord,
} from './types';

/** Phase planned: leverage, then the entry order. Returns the trade as it stands afterwards. */
export async function enterTrade(
  deps: TradeDeps,
  trade: LiveTradeRecord,
  snapshot: VenueSnapshot
): Promise<LiveTradeRecord> {
  if (trade.phase !== 'planned') {
    return trade;
  }

  // 1. Plan check
  if (trade.plan === null) {
    return endUnopened(deps, trade, ['planned'], 'bad_input');
  }

  // 2. Lag check
  if (deps.now() - trade.paper.entryT > deps.config.maxEntryLagMs) {
    return endUnopened(deps, trade, ['planned'], 'stale');
  }

  // 3. Clean coin check
  if (!isFlat(deps, snapshot, trade.symbol) || coinHasOrders(snapshot, trade.symbol)) {
    return endUnopened(deps, trade, ['planned'], 'venue_not_flat');
  }

  // 4. Leverage configuration
  let config;
  try {
    await deps.venue.setIsolatedMargin(trade.symbol);
    await deps.venue.setLeverage(trade.symbol, trade.plan.leverage);
    config = await deps.venue.symbolConfig(trade.symbol);
  } catch {
    return endUnopened(deps, trade, ['planned'], 'leverage_refused');
  }

  if (!config || config.leverage !== trade.plan.leverage) {
    return endUnopened(deps, trade, ['planned'], 'leverage_refused');
  }

  if (config.marginType !== 'ISOLATED') {
    await haltFor(deps, trade, 'margin_mode');
    return endUnopened(deps, trade, ['planned'], 'leverage_refused');
  }

  // 5. Clock moved while leverage calls ran
  if (deps.now() - trade.paper.entryT > deps.config.maxEntryLagMs) {
    return endUnopened(deps, trade, ['planned'], 'stale');
  }

  // 6. Insert entry order row
  const clientId = liveEntryClientId(trade.tradeId);
  const row = newOrderRow({
    trade,
    kind: 'entry',
    clientId,
    side: entrySideOf(trade.side),
    qty: trade.plan.qty,
    triggerPrice: null,
    now: deps.now(),
  });
  await deps.store.insertLiveOrder(row);

  // 7. Transition trade to entering
  const moved = await deps.store.transitionLiveTrade({
    venue: trade.venue,
    tradeId: trade.tradeId,
    from: ['planned'],
    patch: {
      phase: 'entering',
      leverageConfirmed: trade.plan.leverage,
      leverageConfirmedAt: deps.now(),
    },
    now: deps.now(),
  });
  if (!moved) {
    return trade;
  }

  // 8 and 9. The row is unsent: settleEntry sends it (or gives it up when it grew stale) and reads the fill.
  return settleEntry(deps, moved);
}

/** Phase entering: what did the entry fill. */
export async function settleEntry(
  deps: TradeDeps,
  trade: LiveTradeRecord,
  snapshot?: VenueSnapshot
): Promise<LiveTradeRecord> {
  if (trade.phase !== 'entering') {
    return trade;
  }

  // 1. Find entry row
  const rows = await deps.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
  const entries = ordersOfKind(rows, 'entry');
  const entry = entries[0];
  if (!entry) {
    return endUnopened(deps, trade, ['entering'], 'entry_not_placed');
  }

  // 2. Pending and unsent entry row
  let row = entry;
  if (row.status === 'pending' && row.sentAt === null) {
    // An entry adds exposure. It leaves only while it is fresh AND the follower may enter NOW: a
    // halt or a flatten that came after this pass began, even from another step of this pass,
    // stops it here, at the last moment before the send.
    const fresh = !(deps.now() - trade.paper.entryT > deps.config.maxEntryLagMs);
    const allowed = fresh && (deps.entryAllowed === undefined || (await deps.entryAllowed()) === true);
    if (!allowed) {
      row = await abandonOrder(orderDepsOf(deps), row, 'abandoned');
    } else {
      row = await sendMarketOrder(orderDepsOf(deps), row);
    }
  } else if (!isFinalOrder(row)) {
    // 3. Otherwise, resolve market order
    row = await resolveMarketOrder(orderDepsOf(deps), row);
  }

  // 4. Row is filled or partial
  if ((row.status === 'filled' || row.status === 'partial') && row.executedQty !== null && row.avgPrice !== null) {
    const t = row.venueT ?? row.sentAt ?? deps.now();
    const moved = await deps.store.transitionLiveTrade({
      venue: trade.venue,
      tradeId: trade.tradeId,
      from: ['entering'],
      patch: {
        phase: 'open',
        entry: {
          qty: row.executedQty,
          avgPrice: row.avgPrice,
          t,
        },
      },
      now: deps.now(),
    });
    deps.log('live_entry_filled', {
      tradeId: trade.tradeId,
      symbol: trade.symbol,
      qty: row.executedQty,
      avgPrice: row.avgPrice,
      t,
    });
    return moved ?? trade;
  }

  // 4b. The entry was sent and has no readable outcome, but the venue SHOWS the position (on a
  // snapshot taken after the send, on a coin that was clean before it). The trade opens on what the
  // venue holds, so that its stop is placed now and not after the order query works again. The
  // entry row keeps being asked about when the trade closes.
  if (!isFinalOrder(row) && row.sentAt !== null && snapshot !== undefined && snapshot.t > row.sentAt) {
    const qty = positionQty(snapshot, trade.symbol);
    const shown = snapshot.positions.find((p) => p.symbol === trade.symbol);
    const rightSide = trade.side === 'long' ? qty > 0 : qty < 0;
    if (Number.isFinite(qty) && rightSide && shown !== undefined && Number.isFinite(shown.entryPrice) && shown.entryPrice > 0) {
      const moved = await deps.store.transitionLiveTrade({
        venue: trade.venue,
        tradeId: trade.tradeId,
        from: ['entering'],
        patch: { phase: 'open', entry: { qty: Math.abs(qty), avgPrice: shown.entryPrice, t: row.sentAt } },
        now: deps.now(),
      });
      deps.log('live_entry_from_position', { tradeId: trade.tradeId, symbol: trade.symbol, qty: Math.abs(qty), avgPrice: shown.entryPrice });
      return moved ?? trade;
    }
  }

  // 5. Row is rejected or cancelled
  if (row.status === 'rejected' || row.status === 'cancelled') {
    let reason: LiveEndReason;
    if (row.reason === 'venue_refused') {
      reason = 'entry_refused';
    } else if (row.reason === 'no_fill') {
      reason = 'entry_no_fill';
    } else {
      reason = 'entry_not_placed';
    }
    return endUnopened(deps, trade, ['entering'], reason);
  }

  // 6. Row still not final, or a fill recorded without its numbers (the order logic records none
  // such): the trade stays entering, and the follower halts when that lasts.
  if (row.sentAt !== null && deps.now() - row.sentAt >= deps.config.unresolvedHaltMs) {
    await haltFor(deps, trade, 'unresolved_order');
  }
  return trade;
}

/** Phase open: the stop. paperClosed is true when the paper position this trade repeats has closed. */
export async function protectTrade(
  deps: TradeDeps,
  trade: LiveTradeRecord,
  snapshot: VenueSnapshot,
  paperClosed: boolean
): Promise<LiveTradeRecord> {
  if (trade.phase !== 'open') {
    return trade;
  }

  // 1. Readable trade check
  if (trade.entry === null || trade.plan === null) {
    deps.log('live_trade_unreadable', { tradeId: trade.tradeId, symbol: trade.symbol });
    return trade;
  }

  // 2. Snapshot timing check
  if (snapshot.t <= trade.updatedAt) {
    return trade;
  }

  // 3. Position quantity check
  const qty = positionQty(snapshot, trade.symbol);
  if (Number.isNaN(qty)) {
    return trade;
  }

  // 4. Paper closed exit
  if (paperClosed) {
    return beginClose(deps, trade, 'paper_exit');
  }

  // 5. Coin is flat
  if (isFlat(deps, snapshot, trade.symbol)) {
    let firstFlat = deps.flatSeenAt.get(trade.tradeId);
    if (firstFlat === undefined) {
      firstFlat = snapshot.readT;
      deps.flatSeenAt.set(trade.tradeId, firstFlat);
      deps.log('live_flat_seen', { tradeId: trade.tradeId, symbol: trade.symbol });
    }
    // Right after the fill the venue's position read can lag: a flat read that young starts the wait
    // but never decides.
    if (snapshot.t - trade.updatedAt < deps.config.flatSettleMs) {
      return trade;
    }
    let forced;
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
    // venue can show it flat a few seconds before it reports the stop that closed it as finished.
    if (snapshot.t - firstFlat < deps.config.mismatchConfirmMs) {
      return trade;
    }
    deps.flatSeenAt.delete(trade.tradeId);
    return beginClose(deps, trade, 'flatten', 'position_mismatch');
  }
  // The coin is not flat: whatever wait ran is over.
  deps.flatSeenAt.delete(trade.tradeId);

  // 6. Wrong side position check
  if ((trade.side === 'long' && qty < 0) || (trade.side === 'short' && qty > 0)) {
    deps.log('live_position_wrong_side', {
      tradeId: trade.tradeId,
      symbol: trade.symbol,
      qty,
      side: trade.side,
    });
    return trade;
  }

  // 7. List stop rows
  const rows = await deps.store.listLiveOrdersOfTrade(trade.venue, trade.tradeId);
  const stops = ordersOfKind(rows, 'stop');
  const last = stops.length > 0 ? stops[stops.length - 1] : undefined;

  // 8. The stop row to work on. `row` stays null when no row could be read back.
  const plan = trade.plan;
  const placeStop = async (n: number): Promise<LiveOrderRecord | null> => {
    const clientId = liveStopClientId(trade.tradeId, n);
    await deps.store.insertLiveOrder(
      newOrderRow({
        trade,
        kind: 'stop',
        clientId,
        side: exitSideOf(trade.side),
        // The stop covers what the venue holds, which after a partial entry is less than the plan.
        qty: Math.abs(qty),
        triggerPrice: plan.stopPrice,
        now: deps.now(),
      })
    );
    const thatRow = await deps.store.getLiveOrder(trade.venue, clientId);
    return thatRow === null ? null : sendStopOrder(orderDepsOf(deps), thatRow);
  };

  let row: LiveOrderRecord | null;
  if (last !== undefined && last.status === 'rejected' && last.venueCode === STOP_THROUGH_CODE) {
    return beginClose(deps, trade, 'stop_through');
  } else if (last !== undefined && last.status === 'rejected' && last.reason === 'venue_refused') {
    return beginClose(deps, trade, 'stop_refused', 'stop_refused');
  } else if (last === undefined || isFinalOrder(last)) {
    // No stop yet, or the last one is over (never placed, cancelled, or it triggered): the next seq.
    const n = stops.length;
    if (n > MAX_ORDER_SEQ) {
      return beginClose(deps, trade, 'stop_refused', 'stop_refused');
    }
    row = await placeStop(n);
  } else if (last.status === 'pending' && last.sentAt === null) {
    row = await sendStopOrder(orderDepsOf(deps), last);
  } else if (last.status === 'working') {
    row = last;
  } else {
    row = await resolveStopOrder(orderDepsOf(deps), last);
  }

  // 9. Judge row
  if (row !== null && row.status === 'working') {
    const liq = positionLiqPrice(snapshot, trade.symbol);
    const room = liquidationRoom({
      side: trade.side,
      stopPrice: plan.stopPrice,
      liqPrice: liq,
      buffer: plan.buffer,
    });
    if (room === 'inside') {
      return beginClose(deps, trade, 'liq_inside_stop', 'liq_inside_stop');
    }
    // The seq is read from the client id, never from the row's place in the list.
    const seq = orderSeqOf(row.clientId);
    const moved = await deps.store.transitionLiveTrade({
      venue: trade.venue,
      tradeId: trade.tradeId,
      from: ['open'],
      patch: {
        phase: 'protected',
        stop: {
          clientAlgoId: row.clientId,
          algoId: row.venueOrderId,
          triggerPrice: plan.stopPrice,
          qty: row.qty,
          seq,
          confirmedAt: deps.now(),
        },
        venueLiqPrice: liq > 0 ? liq : null,
      },
      now: deps.now(),
    });
    deps.log('live_stop_confirmed', {
      tradeId: trade.tradeId,
      symbol: trade.symbol,
      clientAlgoId: row.clientId,
      algoId: row.venueOrderId,
      seq,
    });
    return moved ?? trade;
  }

  if (row !== null && row.status === 'rejected' && row.venueCode === STOP_THROUGH_CODE) {
    return beginClose(deps, trade, 'stop_through');
  }

  if (row !== null && row.status === 'rejected' && row.reason === 'venue_refused') {
    return beginClose(deps, trade, 'stop_refused', 'stop_refused');
  }

  // 10. Naked limit
  if (deps.now() - trade.entry.t >= deps.config.maxNakedMs) {
    return beginClose(deps, trade, 'no_stop_timeout', 'stop_refused');
  }

  return trade;
}
