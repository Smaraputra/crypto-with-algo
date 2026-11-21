/**
 * The operator's flatten: close everything the account holds and leave nothing resting.
 */
import type { FollowerDeps, FollowerMemory } from './follower-common';
import type { PortPosition, VenueSnapshot } from './ports';
import { beginClose, endUnopened, isFinalOrder, newOrderRow, orderDepsOf } from './trade-common';
import { resolveMarketOrder, sendMarketOrder } from './orders';
import { isLiveTradeId, liveFlattenClientId } from './plan';
import type { LiveFlattenResult, LiveOrderRecord, LiveState, LiveTradeRecord } from './types';

/** 'working' while the flatten goes on, otherwise the result it was marked handled with. */
export type FlattenProgress = 'working' | LiveFlattenResult;

/** How long after the request a flatten that is not done is given up. */
export const FLATTEN_GIVE_UP_MS = 300_000;

/** Flatten orders one coin may get in one request, and one request in all. */
export const FLATTEN_MAX_PER_COIN = 3;
export const FLATTEN_MAX_ORDERS = 30;

/** The id the flatten rows of a request carry as their tradeId: '00000000-0000-4000-8000-' and the request time as 12 hex digits. */
export function flattenRequestId(requestedAt: number): string {
  if (!Number.isInteger(requestedAt) || requestedAt < 0 || requestedAt >= 2 ** 48) {
    throw new RangeError('requestedAt must be a whole number from 0 to 2^48 - 1');
  }
  const hex = requestedAt.toString(16).padStart(12, '0');
  const id = `00000000-0000-4000-8000-${hex}`;
  if (!isLiveTradeId(id)) {
    throw new RangeError(`Generated request id is invalid: ${id}`);
  }
  return id;
}

/**
 * One pass of a pending flatten request. The follower calls it only while a request is pending.
 */
export async function flattenStep(
  deps: FollowerDeps,
  memory: FollowerMemory,
  state: LiveState,
  snapshot: VenueSnapshot,
  active: readonly LiveTradeRecord[]
): Promise<FlattenProgress> {
  const R = state.flattenRequestedAt;
  if (typeof R !== 'number' || !Number.isFinite(R)) {
    return 'working';
  }

  // 1. Dry run
  if (deps.enabled !== true) {
    await deps.store.markLiveFlattenHandled({
      venue: state.venue,
      requestedAt: R,
      result: 'disabled',
      now: deps.now(),
    });
    return 'disabled';
  }

  // 2. The follower's own trades
  for (const trade of active) {
    if (trade.phase === 'open' || trade.phase === 'protected') {
      await beginClose(deps, trade, 'flatten');
    } else if (trade.phase === 'planned') {
      await endUnopened(deps, trade, ['planned'], 'halted');
    }
  }

  // 3. Orphans
  const own = new Set(active.map((t) => t.symbol));
  const requestId = flattenRequestId(R);
  const rows = await deps.store.listLiveOrdersOfTrade(state.venue, requestId);

  const orderDeps = orderDepsOf(deps);
  const currentRows: LiveOrderRecord[] = [];
  for (const row of rows) {
    if (isFinalOrder(row)) {
      currentRows.push(row);
    } else if (row.status === 'pending' && row.sentAt === null) {
      const updated = await sendMarketOrder(orderDeps, row);
      currentRows.push(updated);
    } else {
      const updated = await resolveMarketOrder(orderDeps, row);
      currentRows.push(updated);
    }
  }

  const openOrderSymbols = new Set<string>();
  for (const order of snapshot.openOrders) {
    if (!own.has(order.symbol)) {
      openOrderSymbols.add(order.symbol);
    }
  }
  for (const symbol of openOrderSymbols) {
    try {
      await deps.venue.cancelOpenOrders(symbol);
    } catch (err) {
      deps.log('live_flatten_cancel_failed', { symbol, error: String(err) });
    }
  }

  for (const algo of snapshot.algoOrders) {
    if (!own.has(algo.symbol)) {
      try {
        await deps.venue.cancelAlgoOrder({ symbol: algo.symbol, algoId: algo.algoId });
      } catch (err) {
        deps.log('live_flatten_cancel_failed', { symbol: algo.symbol, algoId: algo.algoId, error: String(err) });
      }
    }
  }

  const positionsBySymbol = new Map<string, PortPosition[]>();
  for (const pos of snapshot.positions) {
    const list = positionsBySymbol.get(pos.symbol) ?? [];
    list.push(pos);
    positionsBySymbol.set(pos.symbol, list);
  }

  const orphanSymbols = [...positionsBySymbol.keys()].filter((s) => !own.has(s)).sort();
  for (const symbol of orphanSymbols) {
    const posRows = positionsBySymbol.get(symbol)!;
    if (posRows.length !== 1) {
      deps.log('live_flatten_unreadable', { symbol });
      continue;
    }
    const pos = posRows[0];
    const positionAmt = pos.positionAmt;
    if (typeof positionAmt !== 'number' || !Number.isFinite(positionAmt) || positionAmt === 0) {
      continue;
    }
    const mine = currentRows.filter((r) => r.symbol === symbol);
    if (mine.some((r) => !isFinalOrder(r))) {
      continue;
    }
    if (mine.length > 0) {
      const newest = mine.reduce((latest, r) => (r.updatedAt > latest.updatedAt ? r : latest));
      if (newest.updatedAt >= snapshot.t) {
        continue;
      }
    }
    if (mine.length >= FLATTEN_MAX_PER_COIN || currentRows.length >= FLATTEN_MAX_ORDERS) {
      continue;
    }

    const side = positionAmt > 0 ? 'sell' : 'buy';
    const qty = Math.abs(positionAmt);
    const clientId = liveFlattenClientId(requestId, currentRows.length);
    const rowToInsert = newOrderRow({
      trade: { venue: state.venue, tradeId: requestId, symbol },
      kind: 'flatten',
      clientId,
      side,
      qty,
      triggerPrice: null,
      now: deps.now(),
    });
    await deps.store.insertLiveOrder(rowToInsert);
    const thatRow = await deps.store.getLiveOrder(state.venue, clientId);
    const sentRow = await sendMarketOrder(orderDeps, thatRow ?? rowToInsert);
    currentRows.push(sentRow);
  }

  // 4. Done
  const hasNoPositions = snapshot.positions.length === 0 || snapshot.positions.every((p) => p.positionAmt === 0);
  const hasNoOpenOrders = snapshot.openOrders.length === 0;
  const hasNoAlgoOrders = snapshot.algoOrders.length === 0;
  const allOrdersFinal = currentRows.every(isFinalOrder);
  const clean = active.length === 0 && hasNoPositions && hasNoOpenOrders && hasNoAlgoOrders && allOrdersFinal;

  if (clean) {
    if (memory.flattenCleanAt === null || memory.flattenCleanAt.requestedAt !== R) {
      memory.flattenCleanAt = { requestedAt: R, t: snapshot.t };
      return 'working';
    }
    if (snapshot.t - memory.flattenCleanAt.t >= deps.live.settleMs) {
      await deps.store.markLiveFlattenHandled({
        venue: state.venue,
        requestedAt: R,
        result: 'done',
        now: deps.now(),
      });
      deps.log('live_flatten_done', { requestedAt: R, t: snapshot.t });
      memory.flattenCleanAt = null;
      return 'done';
    }
    return 'working';
  }

  memory.flattenCleanAt = null;
  if (deps.now() - R >= FLATTEN_GIVE_UP_MS) {
    await deps.store.markLiveFlattenHandled({
      venue: state.venue,
      requestedAt: R,
      result: 'gave_up',
      now: deps.now(),
    });
    const positions = [...new Set(snapshot.positions.map((p) => p.symbol))].sort();
    const orders = snapshot.openOrders.length + snapshot.algoOrders.length;
    deps.log('live_flatten_gave_up', { positions, orders });
    return 'gave_up';
  }

  return 'working';
}
