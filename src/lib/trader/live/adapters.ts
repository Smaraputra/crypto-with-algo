import { VenueError, venueOutcome } from '@/lib/execution/binance-venue-core';
import type {
  VenueAlgoOrder,
  VenueBracket,
  VenueOrder,
  VenueReads,
  VenueTrade,
} from '@/lib/execution/binance-venue-reads';
import type { VenueWrites } from '@/lib/execution/binance-venue-writes';
import { getPosition, listOrders, listPositions, MAX_LIST_LIMIT } from '@/lib/trader/store';
import type { TraderBook, TraderPositionRecord } from '@/lib/trader/types';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import {
  claimLiveSend,
  countLiveEntriesSent,
  getLiveOrder,
  insertLiveOrder,
  listLiveOrdersOfTrade,
  recordLiveOrderResult,
  releaseLiveSend,
  takeLiveOrder,
} from './order-store';
import type { LiveBracket } from './plan';
import type {
  FollowerStorePort,
  FollowerVenuePort,
  MarketPort,
  PaperPort,
  PortAlgoOrder,
  PortOrder,
  PortOutcome,
  PortPosition,
  PortTrade,
  VenueSnapshot,
} from './ports';
import {
  getLiveState,
  haltLive,
  markLiveFlattenHandled,
  nextLiveCloseSeq,
  recordLiveReconcile,
  setLiveNaked,
} from './state-store';
import {
  existingLiveTradeIds,
  insertLiveTrade,
  listActiveLiveTrades,
  listFinishedLiveTrades,
  listLiveTradesWithoutResult,
  listRecoveredTradeIds,
  transitionLiveTrade,
  writeLiveTradeResult,
} from './trade-store';
import type { LiveVenue } from './types';

/** The methods of the client the venue adapter uses. VenueReads and VenueWrites satisfy them. */
export type VenueReadsLike = Pick<
  VenueReads,
  | 'bookTicker'
  | 'orderByClientId'
  | 'algoOrderByClientId'
  | 'userTrades'
  | 'symbolConfig'
  | 'forceOrders'
  | 'fundingIncome'
  | 'openPositions'
  | 'openOrders'
  | 'openAlgoOrders'
  | 'account'
>;

export type VenueWritesLike = Pick<
  VenueWrites,
  | 'marketOrder'
  | 'stopMarketOrder'
  | 'cancelAlgoOrder'
  | 'setIsolatedMargin'
  | 'setLeverage'
  | 'cancelAllOpenOrders'
>;

function toPortOrder(order: VenueOrder): PortOrder {
  return {
    orderId: order.orderId,
    clientOrderId: order.clientOrderId,
    symbol: order.symbol,
    status: order.status,
    side: order.side,
    origQty: order.origQty,
    executedQty: order.executedQty,
    avgPrice: order.avgPrice,
    reduceOnly: order.reduceOnly,
    updateTime: order.updateTime,
  };
}

function toPortAlgoOrder(algo: VenueAlgoOrder): PortAlgoOrder {
  return {
    algoId: algo.algoId,
    clientAlgoId: algo.clientAlgoId,
    symbol: algo.symbol,
    side: algo.side,
    type: algo.type,
    algoStatus: algo.algoStatus,
    triggerPrice: algo.triggerPrice,
    quantity: algo.quantity,
    reduceOnly: algo.reduceOnly,
    closePosition: algo.closePosition,
    workingType: algo.workingType,
    actualOrderId: algo.actualOrderId,
  };
}

function toPortTrade(trade: VenueTrade): PortTrade {
  return {
    id: trade.id,
    orderId: trade.orderId,
    symbol: trade.symbol,
    side: trade.side,
    price: trade.price,
    qty: trade.qty,
    realizedPnl: trade.realizedPnl,
    commission: trade.commission,
    commissionAsset: trade.commissionAsset,
    time: trade.time,
  };
}

export function venuePort(args: {
  venue: LiveVenue;
  reads: VenueReadsLike;
  writes: VenueWritesLike;
  now: () => number;
}): FollowerVenuePort {
  const port: FollowerVenuePort = {
    venue: args.venue,

    outcomeOf(err: unknown): PortOutcome {
      return venueOutcome(err);
    },

    codeOf(err: unknown): number | null {
      if (err instanceof VenueError && typeof err.code === 'number') {
        return err.code;
      }
      return null;
    },

    async bookTicker(symbol: string): Promise<{ bid: number; ask: number; time: number }> {
      return args.reads.bookTicker(symbol);
    },

    async orderByClientId(symbol: string, clientOrderId: string): Promise<PortOrder | null> {
      const res = await args.reads.orderByClientId(symbol, clientOrderId);
      return res ? toPortOrder(res) : null;
    },

    async algoOrderByClientId(clientAlgoId: string): Promise<PortAlgoOrder | null> {
      const res = await args.reads.algoOrderByClientId(clientAlgoId);
      return res ? toPortAlgoOrder(res) : null;
    },

    async userTrades(q: {
      symbol: string;
      orderId?: number;
      startTime?: number;
      endTime?: number;
    }): Promise<PortTrade[]> {
      const res = await args.reads.userTrades(q);
      return res.map(toPortTrade);
    },

    async symbolConfig(
      symbol: string
    ): Promise<{ symbol: string; marginType: string; leverage: number; maxNotionalValue: number | null } | null> {
      const res = await args.reads.symbolConfig(symbol);
      if (!res) return null;
      return {
        symbol: res.symbol,
        marginType: res.marginType,
        leverage: res.leverage,
        maxNotionalValue: res.maxNotionalValue,
      };
    },

    async forceOrders(q: {
      symbol: string;
      startTime: number;
    }): Promise<Array<{ orderId: number; time: number; autoCloseType: string; executedQty: number }>> {
      const res = await args.reads.forceOrders(q);
      return res.map((r) => ({
        orderId: r.orderId,
        time: r.time,
        autoCloseType: r.autoCloseType,
        executedQty: r.executedQty,
      }));
    },

    async fundingIncome(q: {
      symbol: string;
      startTime: number;
      endTime: number;
    }): Promise<Array<{ income: number; time: number }>> {
      const res = await args.reads.fundingIncome(q);
      return res.map((r) => ({
        income: r.income,
        time: r.time,
      }));
    },

    async marketOrder(orderArgs: {
      symbol: string;
      side: 'BUY' | 'SELL';
      quantity: number;
      reduceOnly: boolean;
      clientOrderId: string;
    }): Promise<PortOrder> {
      const res = await args.writes.marketOrder(orderArgs);
      return toPortOrder(res);
    },

    async stopMarketOrder(stopArgs: {
      symbol: string;
      side: 'BUY' | 'SELL';
      triggerPrice: number;
      quantity: number;
      clientAlgoId: string;
    }): Promise<{ algoId: number; clientAlgoId: string }> {
      const res = await args.writes.stopMarketOrder(stopArgs);
      return {
        algoId: res.algoId,
        clientAlgoId: res.clientAlgoId,
      };
    },

    async cancelAlgoOrder(cancelArgs: { symbol: string; algoId: number }): Promise<void> {
      return args.writes.cancelAlgoOrder(cancelArgs);
    },

    async setIsolatedMargin(symbol: string): Promise<'set' | 'unchanged'> {
      return args.writes.setIsolatedMargin(symbol);
    },

    async setLeverage(
      symbol: string,
      leverage: number
    ): Promise<{ leverage: number; maxNotionalValue: number | null }> {
      const res = await args.writes.setLeverage(symbol, leverage);
      return {
        leverage: res.leverage,
        maxNotionalValue: res.maxNotionalValue,
      };
    },

    async cancelOpenOrders(symbol: string): Promise<void> {
      return args.writes.cancelAllOpenOrders(symbol);
    },

    async readSnapshot(): Promise<VenueSnapshot> {
      const t = args.now();
      const [positions, openOrders, openAlgoOrders] = await Promise.all([
        args.reads.openPositions(),
        args.reads.openOrders(),
        args.reads.openAlgoOrders(),
      ]);

      const activePositions: PortPosition[] = [];
      for (const p of positions) {
        if (p.positionAmt !== 0) {
          activePositions.push({
            symbol: p.symbol,
            positionAmt: p.positionAmt,
            entryPrice: p.entryPrice,
            liquidationPrice: p.liquidationPrice,
          });
        }
      }

      return {
        t,
        readT: args.now(),
        positions: activePositions,
        openOrders: openOrders.map((o) => ({
          symbol: o.symbol,
          clientOrderId: o.clientOrderId,
        })),
        algoOrders: openAlgoOrders.map(toPortAlgoOrder),
      };
    },

    async readBalance(): Promise<{ availableBalance: number; marginInUse: number }> {
      const [acc, positions] = await Promise.all([
        args.reads.account(),
        args.reads.openPositions(),
      ]);

      if (typeof acc?.availableBalance !== 'number' || !Number.isFinite(acc.availableBalance)) {
        throw new RangeError('the venue gave no available balance');
      }

      let marginInUse = 0;
      for (const p of positions) {
        if (
          typeof p.isolatedWallet === 'number' &&
          Number.isFinite(p.isolatedWallet) &&
          p.isolatedWallet > 0
        ) {
          marginInUse += p.isolatedWallet;
        }
      }

      return {
        availableBalance: acc.availableBalance,
        marginInUse,
      };
    },
  };

  return Object.freeze(port);
}

export function storePort(): FollowerStorePort {
  return Object.freeze({
    getLiveOrder,
    claimLiveSend,
    releaseLiveSend,
    takeLiveOrder,
    recordLiveOrderResult,
    insertLiveOrder,
    listLiveOrdersOfTrade,
    transitionLiveTrade,
    writeLiveTradeResult,
    nextLiveCloseSeq,
    haltLive,
    getLiveState,
    listActiveLiveTrades,
    insertLiveTrade,
    existingLiveTradeIds,
    listFinishedLiveTrades,
    listLiveTradesWithoutResult,
    listRecoveredTradeIds,
    countLiveEntriesSent,
    recordLiveReconcile,
    setLiveNaked,
    markLiveFlattenHandled,
  });
}

export function paperPort(): PaperPort {
  return Object.freeze({
    getPosition,

    async listPositionsEnteredSince(
      books: readonly TraderBook[],
      sinceMs: number
    ): Promise<TraderPositionRecord[]> {
      const all: TraderPositionRecord[] = [];
      for (const book of books) {
        const rows = await listPositions({ book, fromMs: sinceMs, limit: MAX_LIST_LIMIT });
        if (rows.length >= MAX_LIST_LIMIT) {
          throw new RangeError('more paper positions than one read holds');
        }
        all.push(...rows);
      }
      all.sort((a, b) => {
        if (a.entryT !== b.entryT) {
          return a.entryT - b.entryT;
        }
        return a.positionId < b.positionId ? -1 : a.positionId > b.positionId ? 1 : 0;
      });
      return all;
    },

    async entryDetail(
      position: TraderPositionRecord
    ): Promise<{ signalBarT: number | null; reason: string | null }> {
      const orders = await listOrders({
        book: position.book,
        symbol: position.symbol,
        status: 'filled',
        limit: MAX_LIST_LIMIT,
      });
      const order = orders.find((o) => o.positionId === position.positionId && o.role === 'entry');
      if (!order) {
        return { signalBarT: null, reason: null };
      }
      const signalBarT =
        typeof order.signalBarT === 'number' && Number.isFinite(order.signalBarT)
          ? order.signalBarT
          : null;
      const reason =
        typeof order.reason === 'string' && order.reason.length > 0 ? order.reason : null;
      return { signalBarT, reason };
    },
  });
}

/** The account's first bracket of a coin (the one with the lowest notional floor), or undefined for an empty list. */
export function firstBracket(brackets: readonly VenueBracket[]): LiveBracket | undefined {
  if (!brackets || brackets.length === 0) {
    return undefined;
  }
  let best: VenueBracket = brackets[0];
  for (let i = 1; i < brackets.length; i++) {
    const b = brackets[i];
    if (b.notionalFloor < best.notionalFloor) {
      best = b;
    } else if (b.notionalFloor === best.notionalFloor && b.bracket < best.bracket) {
      best = b;
    }
  }
  return {
    initialLeverage: best.initialLeverage,
    notionalCap: best.notionalCap,
    maintMarginRatio: best.maintMarginRatio,
  };
}

export function marketPort(args: {
  filters: ReadonlyMap<string, ParsedVenueFilter>;
  brackets: ReadonlyMap<string, LiveBracket>;
}): MarketPort {
  return Object.freeze({
    filterOf(symbol: string): ParsedVenueFilter | undefined {
      return args.filters.get(symbol);
    },
    bracketOf(symbol: string): LiveBracket | undefined {
      return args.brackets.get(symbol);
    },
  });
}
