import type { LiveOrderRecord, LiveOrderStatus } from './types';
import type { OrderStorePort, OrderVenuePort, PortAlgoOrder, PortOrder, PortOrderPatch, PortTrade } from './ports';
import { classifyVenueOrder } from '../demo/plan';

/** The venue code for a stop whose trigger price is already passed. */
export const STOP_THROUGH_CODE = -2021;
/** The venue code for a cancel of an order that is gone. */
export const ORDER_GONE_CODE = -2011;

export interface OrderConfig {
  /** A claim older than this may be taken by another pass. */
  claimStaleMs: number;
  /** The venue does not know this order is believed only this long after the send. */
  retryBackoffMs: number;
  /**
   * A claimed row is sent only while its claim is younger than this. A sender that stalled longer
   * does not send: by then another instance may have taken the row and judged it "never placed",
   * and that judgement waits `retryBackoffMs`, far longer than this plus one request.
   */
  maxSendDelayMs: number;
}

export interface OrderDeps {
  venue: OrderVenuePort;
  store: OrderStorePort;
  /** The instance id of this follower. */
  owner: string;
  now: () => number;
  config: OrderConfig;
  log: (event: string, data?: Record<string, unknown>) => void;
}

function isFinal(status: LiveOrderStatus): boolean {
  return status === 'filled' || status === 'partial' || status === 'rejected' || status === 'cancelled';
}

async function currentOrder(deps: OrderDeps, row: LiveOrderRecord): Promise<LiveOrderRecord> {
  const found = await deps.store.getLiveOrder(row.venue, row.clientId);
  return found ?? row;
}

async function settleMarketOrder(
  deps: OrderDeps,
  row: LiveOrderRecord,
  order: PortOrder,
  extraPatch: PortOrderPatch,
  allowPriceQuery: boolean
): Promise<void> {
  const c = classifyVenueOrder({ status: order.status, executedQty: order.executedQty });

  if (c.status === 'filled' || c.status === 'partial') {
    let avgPrice: number | null = null;
    if (order.avgPrice > 0) {
      avgPrice = order.avgPrice;
    } else if (allowPriceQuery) {
      try {
        const queryOrder = await deps.venue.orderByClientId(row.symbol, row.clientId);
        if (queryOrder && queryOrder.orderId === order.orderId && queryOrder.avgPrice > 0) {
          avgPrice = queryOrder.avgPrice;
        }
      } catch {
        // Query threw, so price remains null
      }
    }

    if (avgPrice !== null && avgPrice > 0) {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          ...extraPatch,
          status: c.status,
          executedQty: order.executedQty,
          avgPrice,
          venueOrderId: order.orderId,
          venueStatus: order.status,
          // The store takes a time above 0 or null. An order without an update time has none.
          venueT: order.updateTime > 0 ? order.updateTime : null,
        },
      });
    } else {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          ...extraPatch,
          status: 'unknown',
          venueOrderId: order.orderId,
          venueStatus: order.status,
        },
      });
    }
  } else if (c.status === 'rejected') {
    await deps.store.recordLiveOrderResult({
      venue: row.venue,
      clientId: row.clientId,
      owner: deps.owner,
      now: deps.now(),
      patch: {
        ...extraPatch,
        status: 'rejected',
        reason: 'no_fill',
        venueOrderId: order.orderId,
        venueStatus: order.status,
      },
    });
  } else {
    await deps.store.recordLiveOrderResult({
      venue: row.venue,
      clientId: row.clientId,
      owner: deps.owner,
      now: deps.now(),
      patch: {
        ...extraPatch,
        status: 'unknown',
        venueOrderId: order.orderId,
        venueStatus: order.status,
      },
    });
  }
}

/** The mark a working stop carries while the venue does not show it: 'missing_since:<epoch ms>'. */
export const STOP_MISSING_PREFIX = 'missing_since:';

/** When a working stop was first found missing at the venue, or null when it carries no such mark. */
export function stopMissingSince(row: Pick<LiveOrderRecord, 'reason'>): number | null {
  if (typeof row.reason !== 'string' || !row.reason.startsWith(STOP_MISSING_PREFIX)) return null;
  const t = Number(row.reason.slice(STOP_MISSING_PREFIX.length));
  return Number.isFinite(t) ? t : null;
}

/**
 * Reads what became of a stop. `goneConfirmed` is true when the venue has just answered a cancel
 * of this stop with "no such order" (-2011).
 */
async function readStopState(deps: OrderDeps, row: LiveOrderRecord, goneConfirmed = false): Promise<void> {
  let found: PortAlgoOrder | null = null;
  try {
    found = await deps.venue.algoOrderByClientId(row.clientId);
  } catch (err) {
    deps.log('live_stop_query_failed', { clientId: row.clientId, error: String(err) });
    return;
  }

  if (found === null) {
    const isBelieved = row.sentAt !== null && deps.now() - row.sentAt >= deps.config.retryBackoffMs;
    const own = { venue: row.venue, clientId: row.clientId, owner: deps.owner };
    if (row.venueOrderId === null) {
      // Never confirmed by the venue: after the backoff it was never placed.
      if (isBelieved) {
        await deps.store.recordLiveOrderResult({ ...own, now: deps.now(), patch: { status: 'rejected', reason: 'not_placed' } });
      } else {
        deps.log('live_stop_missing_at_venue', { clientId: row.clientId, venueOrderId: row.venueOrderId });
      }
      return;
    }

    // The venue held this stop once and does not show it now.
    if (goneConfirmed) {
      // It has just refused a cancel of it as "no such order": gone.
      await deps.store.recordLiveOrderResult({ ...own, now: deps.now(), patch: { status: 'cancelled', reason: 'gone' } });
      deps.log('live_stop_gone', { clientId: row.clientId, venueOrderId: row.venueOrderId, how: 'cancel_refused' });
      return;
    }
    // ONE empty read proves nothing (a list and a query can both lag). The first one only marks
    // the row. A second one, `retryBackoffMs` later, lets the follower ask the venue to cancel the
    // stop by its id: a confirmed cancel means it rested and is cancelled now, and "no such order"
    // means it is gone. Either way the row ends on the venue's own word, never on a guess, and no
    // second stop is placed beside one that still rests.
    const since = stopMissingSince(row);
    if (since === null) {
      await deps.store.recordLiveOrderResult({ ...own, now: deps.now(), patch: { reason: `${STOP_MISSING_PREFIX}${deps.now()}` } });
      deps.log('live_stop_missing_at_venue', { clientId: row.clientId, venueOrderId: row.venueOrderId });
      return;
    }
    if (deps.now() - since < deps.config.retryBackoffMs) {
      return;
    }
    try {
      await deps.venue.cancelAlgoOrder({ symbol: row.symbol, algoId: row.venueOrderId });
    } catch (err) {
      if (deps.venue.codeOf(err) === ORDER_GONE_CODE && deps.venue.outcomeOf(err) === 'refused') {
        await deps.store.recordLiveOrderResult({ ...own, now: deps.now(), patch: { status: 'cancelled', reason: 'gone' } });
        deps.log('live_stop_gone', { clientId: row.clientId, venueOrderId: row.venueOrderId, how: 'missing_then_cancel_refused' });
      } else {
        deps.log('live_stop_cancel_failed', { outcome: deps.venue.outcomeOf(err), code: deps.venue.codeOf(err) });
      }
      return;
    }
    await deps.store.recordLiveOrderResult({
      ...own,
      now: deps.now(),
      patch: { status: 'cancelled', reason: 'cancelled_unlisted', venueStatus: 'CANCELED' },
    });
    deps.log('live_stop_cancelled_unlisted', { clientId: row.clientId, venueOrderId: row.venueOrderId });
    return;
  }

  if (found.algoStatus === 'NEW') {
    if (row.status === 'working' && stopMissingSince(row) !== null) {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: { reason: null, venueStatus: 'NEW' },
      });
    }
    if (row.status !== 'working') {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          status: 'working',
          venueOrderId: found.algoId,
          venueStatus: 'NEW',
        },
      });
    }
    return;
  }

  if (found.algoStatus === 'FINISHED') {
    // It triggered. Its fill is read from the fills of the order it created.
    let fills: PortTrade[] = [];
    let fillsRead = false;
    if (found.actualOrderId !== null) {
      try {
        fills = await deps.venue.userTrades({ symbol: row.symbol, orderId: found.actualOrderId });
        fillsRead = Array.isArray(fills);
      } catch {
        fillsRead = false;
      }
    }
    const sumQty = fillsRead ? fills.reduce((acc, f) => acc + f.qty, 0) : 0;
    if (fillsRead && sumQty > 0) {
      const sumNotional = fills.reduce((acc, f) => acc + f.price * f.qty, 0);
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          status: 'filled',
          executedQty: sumQty,
          avgPrice: sumNotional / sumQty,
          venueOrderId: found.algoId,
          triggeredOrderId: found.actualOrderId,
          venueStatus: 'FINISHED',
          venueT: Math.max(...fills.map((f) => f.time)),
        },
      });
      return;
    }

    // Triggered and no fill is readable. The first time, the row only notes when that was seen
    // (in venueT, with the status unchanged). A stop can trigger without filling anything, for
    // example on a coin that is flat already, and such a row must not stay open for ever: once the
    // backoff has passed since it was first seen finished, and a read of its fills succeeded and
    // was empty, it ends as cancelled with the reason triggered_no_fill.
    if (row.venueStatus !== 'FINISHED' || row.venueT === null) {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          venueOrderId: found.algoId,
          triggeredOrderId: found.actualOrderId,
          venueStatus: 'FINISHED',
          venueT: deps.now(),
        },
      });
      return;
    }
    if (fillsRead && deps.now() - row.venueT >= deps.config.retryBackoffMs) {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          status: 'cancelled',
          reason: 'triggered_no_fill',
          venueOrderId: found.algoId,
          triggeredOrderId: found.actualOrderId,
          venueStatus: 'FINISHED',
        },
      });
    }
    return;
  }

  if (found.algoStatus === 'CANCELED' || found.algoStatus === 'EXPIRED' || found.algoStatus === 'REJECTED') {
    await deps.store.recordLiveOrderResult({
      venue: row.venue,
      clientId: row.clientId,
      owner: deps.owner,
      now: deps.now(),
      patch: {
        status: 'cancelled',
        venueOrderId: found.algoId,
        venueStatus: found.algoStatus,
      },
    });
    return;
  }

  deps.log('live_stop_state_unread', { algoStatus: found.algoStatus });
}

/**
 * Gives a claimed row back as unsent: the request never left this process. The same client id is
 * sent by a later pass, so a pause of the venue client uses up none of a trade's orders.
 */
async function releaseUnsent(deps: OrderDeps, row: LiveOrderRecord, why: string, code: number | null): Promise<void> {
  const released = await deps.store.releaseLiveSend({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    venueCode: code,
  });
  deps.log('live_order_not_sent', { clientId: row.clientId, kind: row.kind, symbol: row.symbol, why, code, released });
}

/** True when a claim is too old to send on (see `maxSendDelayMs`). */
function claimTooOld(deps: OrderDeps, claimed: LiveOrderRecord): boolean {
  return claimed.sentAt === null || !(deps.now() - claimed.sentAt <= deps.config.maxSendDelayMs);
}

/** Sends a market row (kind entry, exit or flatten) that was never sent. Returns the row as it stands afterwards. */
export async function sendMarketOrder(deps: OrderDeps, row: LiveOrderRecord): Promise<LiveOrderRecord> {
  if (row.kind !== 'entry' && row.kind !== 'exit' && row.kind !== 'flatten') {
    throw new RangeError(`sendMarketOrder does not support order kind "${row.kind}"`);
  }

  if (row.status !== 'pending' || row.sentAt !== null) {
    return row;
  }

  const claimed = await deps.store.claimLiveSend({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    claimStaleMs: deps.config.claimStaleMs,
  });
  if (!claimed) {
    return currentOrder(deps, row);
  }

  let venueBid: number | null = null;
  let venueAsk: number | null = null;
  try {
    const ticker = await deps.venue.bookTicker(row.symbol);
    venueBid = ticker.bid;
    venueAsk = ticker.ask;
  } catch (err) {
    deps.log('live_order_no_quote', { symbol: row.symbol, error: String(err) });
  }

  // The quote read may have stalled. An old claim is never sent on.
  if (claimTooOld(deps, claimed)) {
    await releaseUnsent(deps, row, 'claim_too_old', null);
    return currentOrder(deps, row);
  }

  let order: PortOrder;
  try {
    order = await deps.venue.marketOrder({
      symbol: row.symbol,
      side: row.side === 'buy' ? 'BUY' : 'SELL',
      quantity: row.qty,
      reduceOnly: row.reduceOnly,
      clientOrderId: row.clientId,
    });
  } catch (err) {
    const outcome = deps.venue.outcomeOf(err);
    const code = deps.venue.codeOf(err);
    if (outcome === 'not_sent') {
      await releaseUnsent(deps, row, 'client_refused', code);
    } else if (outcome === 'refused') {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          status: 'rejected',
          reason: 'venue_refused',
          venueCode: code,
          venueBid,
          venueAsk,
        },
      });
    } else {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          status: 'unknown',
          venueCode: code,
          venueBid,
          venueAsk,
        },
      });
    }
    return currentOrder(deps, row);
  }

  await settleMarketOrder(deps, row, order, { venueBid, venueAsk }, true);
  return currentOrder(deps, row);
}

/** Learns what became of a market row that was sent and is not final. Returns the row as it stands afterwards. */
export async function resolveMarketOrder(deps: OrderDeps, row: LiveOrderRecord): Promise<LiveOrderRecord> {
  if (row.kind !== 'entry' && row.kind !== 'exit' && row.kind !== 'flatten') {
    throw new RangeError(`resolveMarketOrder does not support order kind "${row.kind}"`);
  }

  if (isFinal(row.status) || row.sentAt === null) {
    return row;
  }

  const taken = await deps.store.takeLiveOrder({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    claimStaleMs: deps.config.claimStaleMs,
  });
  if (!taken) {
    return currentOrder(deps, row);
  }

  let found: PortOrder | null = null;
  try {
    found = await deps.venue.orderByClientId(row.symbol, row.clientId);
  } catch (err) {
    deps.log('live_order_query_failed', { symbol: row.symbol, clientId: row.clientId, error: String(err) });
    return currentOrder(deps, row);
  }

  if (found === null) {
    const isBelieved =
      row.venueOrderId === null &&
      deps.now() - row.sentAt >= deps.config.retryBackoffMs;
    if (isBelieved) {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          status: 'rejected',
          reason: 'not_placed',
        },
      });
    }
    return currentOrder(deps, row);
  }

  await settleMarketOrder(deps, row, found, {}, false);
  return currentOrder(deps, row);
}

/** Sends a stop row that was never sent. */
export async function sendStopOrder(deps: OrderDeps, row: LiveOrderRecord): Promise<LiveOrderRecord> {
  if (
    row.kind !== 'stop' ||
    row.triggerPrice === null ||
    !Number.isFinite(row.triggerPrice) ||
    row.triggerPrice <= 0
  ) {
    throw new RangeError('sendStopOrder needs a stop order with a positive finite trigger price');
  }

  if (row.status !== 'pending' || row.sentAt !== null) {
    return row;
  }

  const claimed = await deps.store.claimLiveSend({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    claimStaleMs: deps.config.claimStaleMs,
  });
  if (!claimed) {
    return currentOrder(deps, row);
  }

  if (claimTooOld(deps, claimed)) {
    await releaseUnsent(deps, row, 'claim_too_old', null);
    return currentOrder(deps, row);
  }

  let answer: { algoId: number; clientAlgoId: string };
  try {
    answer = await deps.venue.stopMarketOrder({
      symbol: row.symbol,
      side: row.side === 'buy' ? 'BUY' : 'SELL',
      triggerPrice: row.triggerPrice,
      quantity: row.qty,
      clientAlgoId: row.clientId,
    });
  } catch (err) {
    const outcome = deps.venue.outcomeOf(err);
    const code = deps.venue.codeOf(err);
    if (outcome === 'not_sent') {
      await releaseUnsent(deps, row, 'client_refused', code);
    } else if (outcome === 'refused') {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          status: 'rejected',
          reason: 'venue_refused',
          venueCode: code,
        },
      });
    } else {
      await deps.store.recordLiveOrderResult({
        venue: row.venue,
        clientId: row.clientId,
        owner: deps.owner,
        now: deps.now(),
        patch: {
          status: 'unknown',
          venueCode: code,
        },
      });
    }
    return currentOrder(deps, row);
  }

  await deps.store.recordLiveOrderResult({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    patch: {
      status: 'working',
      venueOrderId: answer.algoId,
      venueStatus: 'NEW',
    },
  });

  return currentOrder(deps, row);
}

/** Learns what became of a stop row that was sent and is not final (unknown, or working). */
export async function resolveStopOrder(deps: OrderDeps, row: LiveOrderRecord): Promise<LiveOrderRecord> {
  if (row.kind !== 'stop') {
    throw new RangeError(`resolveStopOrder does not support order kind "${row.kind}"`);
  }

  if (isFinal(row.status) || row.sentAt === null) {
    return row;
  }

  const taken = await deps.store.takeLiveOrder({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    claimStaleMs: deps.config.claimStaleMs,
  });
  if (!taken) {
    return currentOrder(deps, row);
  }

  await readStopState(deps, row);
  return currentOrder(deps, row);
}

/** Cancels a working stop. */
export async function cancelStopOrder(deps: OrderDeps, row: LiveOrderRecord): Promise<LiveOrderRecord> {
  if (row.kind !== 'stop') {
    throw new RangeError(`cancelStopOrder does not support order kind "${row.kind}"`);
  }

  if (row.status !== 'working' || row.venueOrderId === null) {
    return row;
  }

  const taken = await deps.store.takeLiveOrder({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    claimStaleMs: deps.config.claimStaleMs,
  });
  if (!taken) {
    return currentOrder(deps, row);
  }

  let cancelError: unknown = null;
  let cancelled = false;
  try {
    await deps.venue.cancelAlgoOrder({
      symbol: row.symbol,
      algoId: row.venueOrderId,
    });
    cancelled = true;
  } catch (err) {
    cancelError = err;
  }

  if (cancelled) {
    // The confirmation is the truth: right after a cancel the venue can still report NEW for a moment.
    // A failure to write this is an error of the store, never read as a failed cancel.
    await deps.store.recordLiveOrderResult({
      venue: row.venue,
      clientId: row.clientId,
      owner: deps.owner,
      now: deps.now(),
      patch: {
        status: 'cancelled',
        venueStatus: 'CANCELED',
      },
    });
  } else {
    const code = deps.venue.codeOf(cancelError);
    const outcome = deps.venue.outcomeOf(cancelError);
    if (code === ORDER_GONE_CODE && outcome === 'refused') {
      // Gone already: cancelled before, or triggered. The state says which.
      await readStopState(deps, row, true);
    } else {
      deps.log('live_stop_cancel_failed', { outcome, code });
    }
  }

  return currentOrder(deps, row);
}

/**
 * Gives up a row that was never sent, so that it is never sent later: for example an entry whose
 * paper fill has grown too old while the follower was down. Only a pending row whose `sentAt` is
 * null can be given up. It ends as rejected with the reason given. A row that was sent is never
 * given up: what became of it is the venue's to say.
 */
export async function abandonOrder(deps: OrderDeps, row: LiveOrderRecord, reason: string): Promise<LiveOrderRecord> {
  if (row.status !== 'pending' || row.sentAt !== null) {
    return row;
  }
  const taken = await deps.store.takeLiveOrder({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    claimStaleMs: deps.config.claimStaleMs,
  });
  // Another pass may have sent it between the read and the take: then it is not ours to give up.
  if (!taken || taken.status !== 'pending' || taken.sentAt !== null) {
    return currentOrder(deps, row);
  }
  await deps.store.recordLiveOrderResult({
    venue: row.venue,
    clientId: row.clientId,
    owner: deps.owner,
    now: deps.now(),
    patch: { status: 'rejected', reason },
  });
  return currentOrder(deps, row);
}

