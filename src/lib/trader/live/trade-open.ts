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
  ordersOfKind,
  positionLiqPrice,
  positionQty,
  type TradeDeps,
} from './trade-common';
import type {
  LiveEndReason,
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

  // 8. Send market order
  const storedRow = await deps.store.getLiveOrder(trade.venue, clientId);
  if (storedRow) {
    await sendMarketOrder(orderDepsOf(deps), storedRow);
  }

  // 9. Settle entry
  return settleEntry(deps, moved);
}

/** Phase entering: what did the entry fill. */
export async function settleEntry(
  deps: TradeDeps,
  trade: LiveTradeRecord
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
    if (deps.now() - trade.paper.entryT > deps.config.maxEntryLagMs) {
      row = await abandonOrder(orderDepsOf(deps), row, 'abandoned');
    } else {
      row = await sendMarketOrder(orderDepsOf(deps), row);
    }
  } else if (!isFinalOrder(row)) {
    // 3. Otherwise, resolve market order
    row = await resolveMarketOrder(orderDepsOf(deps), row);
  }

  // 4. Row is filled or partial
  if (row.status === 'filled' || row.status === 'partial') {
    if (row.executedQty !== null && row.avgPrice !== null) {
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
    return trade;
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

  // 6. Row still not final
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
      return beginClose(deps, trade, 'liquidated', 'liquidated');
    }
    return beginClose(deps, trade, 'flatten', 'position_mismatch');
  }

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

  // 8. Work on stop row
  let row;
  let seq: number;

  const place = async (n: number) => {
    if (n > MAX_ORDER_SEQ) {
      return beginClose(deps, trade, 'stop_refused', 'stop_refused');
    }
    const clientId = liveStopClientId(trade.tradeId, n);
    const stopRow = newOrderRow({
      trade,
      kind: 'stop',
      clientId,
      side: exitSideOf(trade.side),
      qty: Math.abs(qty),
      triggerPrice: trade.plan!.stopPrice,
      now: deps.now(),
    });
    await deps.store.insertLiveOrder(stopRow);
    const thatRow = await deps.store.getLiveOrder(trade.venue, clientId);
    if (!thatRow) {
      return trade;
    }
    const sent = await sendStopOrder(orderDepsOf(deps), thatRow);
    return { row: sent, seq: n };
  };

  if (!last) {
    const placed = await place(0);
    if ('phase' in placed) {
      return placed;
    }
    row = placed.row;
    seq = placed.seq;
  } else if (last.status === 'rejected' && last.venueCode === STOP_THROUGH_CODE) {
    return beginClose(deps, trade, 'stop_through');
  } else if (last.status === 'rejected' && last.reason === 'venue_refused') {
    return beginClose(deps, trade, 'stop_refused', 'stop_refused');
  } else if (
    last.status === 'rejected' ||
    last.status === 'cancelled' ||
    last.status === 'filled' ||
    last.status === 'partial'
  ) {
    const placed = await place(stops.length);
    if ('phase' in placed) {
      return placed;
    }
    row = placed.row;
    seq = placed.seq;
  } else if (last.status === 'pending' && last.sentAt === null) {
    row = await sendStopOrder(orderDepsOf(deps), last);
    seq = stops.findIndex((s) => s.clientId === last.clientId);
    if (seq < 0) {
      seq = stops.length - 1;
    }
  } else {
    if (last.status === 'working') {
      row = last;
    } else {
      row = await resolveStopOrder(orderDepsOf(deps), last);
    }
    seq = stops.findIndex((s) => s.clientId === last.clientId);
    if (seq < 0) {
      seq = stops.length - 1;
    }
  }

  // 9. Judge row
  if (row.status === 'working') {
    const liq = positionLiqPrice(snapshot, trade.symbol);
    const room = liquidationRoom({
      side: trade.side,
      stopPrice: trade.plan.stopPrice,
      liqPrice: liq,
      buffer: trade.plan.buffer,
    });
    if (room === 'inside') {
      return beginClose(deps, trade, 'liq_inside_stop', 'liq_inside_stop');
    }
    const moved = await deps.store.transitionLiveTrade({
      venue: trade.venue,
      tradeId: trade.tradeId,
      from: ['open'],
      patch: {
        phase: 'protected',
        stop: {
          clientAlgoId: row.clientId,
          algoId: row.venueOrderId,
          triggerPrice: trade.plan.stopPrice,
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

  if (row.status === 'rejected' && row.venueCode === STOP_THROUGH_CODE) {
    return beginClose(deps, trade, 'stop_through');
  }

  if (row.status === 'rejected' && row.reason === 'venue_refused') {
    return beginClose(deps, trade, 'stop_refused', 'stop_refused');
  }

  // 10. Naked limit
  if (deps.now() - trade.entry.t >= deps.config.maxNakedMs) {
    return beginClose(deps, trade, 'no_stop_timeout', 'stop_refused');
  }

  return trade;
}
