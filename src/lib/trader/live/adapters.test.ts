// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { VenueError, VenueNetworkError, venueOutcome } from '@/lib/execution/binance-venue-core';
import type { VenueBracket } from '@/lib/execution/binance-venue-reads';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import {
  firstBracket,
  marketPort,
  storePort,
  venuePort,
  type VenueReadsLike,
  type VenueWritesLike,
} from './adapters';
import type { LiveBracket } from './plan';

function makeFakes() {
  const reads: VenueReadsLike = {
    bookTicker: vi.fn(),
    orderByClientId: vi.fn(),
    algoOrderByClientId: vi.fn(),
    userTrades: vi.fn(),
    symbolConfig: vi.fn(),
    forceOrders: vi.fn(),
    fundingIncome: vi.fn(),
    openPositions: vi.fn(),
    openOrders: vi.fn(),
    openAlgoOrders: vi.fn(),
    account: vi.fn(),
  };

  const writes: VenueWritesLike = {
    marketOrder: vi.fn(),
    stopMarketOrder: vi.fn(),
    cancelAlgoOrder: vi.fn(),
    setIsolatedMargin: vi.fn(),
    setLeverage: vi.fn(),
    cancelAllOpenOrders: vi.fn(),
  };

  const now = vi.fn(() => 1_000_000);

  return { reads, writes, now };
}

describe('adapters unit tests', () => {
  it('1. venuePort passes every order and read call on with its arguments unchanged', async () => {
    const { reads, writes, now } = makeFakes();
    const port = venuePort({ venue: 'demo', reads, writes, now });

    // 1. bookTicker
    (reads.bookTicker as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      bid: 101.5,
      ask: 102.5,
      time: 103,
    });
    const btRes = await port.bookTicker('BTCUSDT');
    expect(reads.bookTicker).toHaveBeenCalledTimes(1);
    expect(reads.bookTicker).toHaveBeenCalledWith('BTCUSDT');
    expect(btRes).toEqual({ bid: 101.5, ask: 102.5, time: 103 });

    // 2. orderByClientId
    (reads.orderByClientId as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      orderId: 101,
      clientOrderId: 'cid-1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'MARKET',
      origQty: 102,
      executedQty: 103,
      avgPrice: 104,
      reduceOnly: false,
      updateTime: 105,
    });
    const obcRes = await port.orderByClientId('BTCUSDT', 'cid-1');
    expect(reads.orderByClientId).toHaveBeenCalledTimes(1);
    expect(reads.orderByClientId).toHaveBeenCalledWith('BTCUSDT', 'cid-1');
    expect(obcRes).toEqual({
      orderId: 101,
      clientOrderId: 'cid-1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 102,
      executedQty: 103,
      avgPrice: 104,
      reduceOnly: false,
      updateTime: 105,
    });
    expect((obcRes as unknown as Record<string, unknown>).type).toBeUndefined();

    // 3. algoOrderByClientId
    (reads.algoOrderByClientId as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      algoId: 201,
      clientAlgoId: 'caid-1',
      symbol: 'BTCUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'NEW',
      triggerPrice: 202,
      quantity: 203,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: 204,
    });
    const aobcRes = await port.algoOrderByClientId('caid-1');
    expect(reads.algoOrderByClientId).toHaveBeenCalledTimes(1);
    expect(reads.algoOrderByClientId).toHaveBeenCalledWith('caid-1');
    expect(aobcRes).toEqual({
      algoId: 201,
      clientAlgoId: 'caid-1',
      symbol: 'BTCUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'NEW',
      triggerPrice: 202,
      quantity: 203,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: 204,
    });

    // 4. userTrades
    (reads.userTrades as ReturnType<typeof vi.fn>).mockResolvedValueOnce([
      {
        id: 304,
        orderId: 301,
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: 305,
        qty: 306,
        realizedPnl: 307,
        commission: 308,
        commissionAsset: 'USDT',
        time: 309,
      },
    ]);
    const utQuery = { symbol: 'BTCUSDT', orderId: 301, startTime: 302, endTime: 303 };
    const utRes = await port.userTrades(utQuery);
    expect(reads.userTrades).toHaveBeenCalledTimes(1);
    expect(reads.userTrades).toHaveBeenCalledWith(utQuery);
    expect(utRes).toEqual([
      {
        id: 304,
        orderId: 301,
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: 305,
        qty: 306,
        realizedPnl: 307,
        commission: 308,
        commissionAsset: 'USDT',
        time: 309,
      },
    ]);

    // 5. symbolConfig
    (reads.symbolConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      symbol: 'BTCUSDT',
      marginType: 'ISOLATED',
      leverage: 401,
      maxNotionalValue: 402,
    });
    const scRes = await port.symbolConfig('BTCUSDT');
    expect(reads.symbolConfig).toHaveBeenCalledTimes(1);
    expect(reads.symbolConfig).toHaveBeenCalledWith('BTCUSDT');
    expect(scRes).toEqual({
      symbol: 'BTCUSDT',
      marginType: 'ISOLATED',
      leverage: 401,
      maxNotionalValue: 402,
    });

    // 6. forceOrders
    (reads.forceOrders as ReturnType<typeof vi.fn>).mockResolvedValueOnce([
      {
        orderId: 502,
        symbol: 'BTCUSDT',
        status: 'FILLED',
        side: 'SELL',
        executedQty: 503,
        avgPrice: 504,
        time: 505,
        autoCloseType: 'LIQUIDATION',
      },
    ]);
    const foQuery = { symbol: 'BTCUSDT', startTime: 501 };
    const foRes = await port.forceOrders(foQuery);
    expect(reads.forceOrders).toHaveBeenCalledTimes(1);
    expect(reads.forceOrders).toHaveBeenCalledWith(foQuery);
    expect(foRes).toEqual([
      {
        orderId: 502,
        time: 505,
        autoCloseType: 'LIQUIDATION',
        executedQty: 503,
      },
    ]);

    // 7. fundingIncome
    (reads.fundingIncome as ReturnType<typeof vi.fn>).mockResolvedValueOnce([
      {
        symbol: 'BTCUSDT',
        income: 603,
        asset: 'USDT',
        time: 604,
        tranId: 'tran-605',
      },
    ]);
    const fiQuery = { symbol: 'BTCUSDT', startTime: 601, endTime: 602 };
    const fiRes = await port.fundingIncome(fiQuery);
    expect(reads.fundingIncome).toHaveBeenCalledTimes(1);
    expect(reads.fundingIncome).toHaveBeenCalledWith(fiQuery);
    expect(fiRes).toEqual([
      {
        income: 603,
        time: 604,
      },
    ]);

    // 8. marketOrder
    (writes.marketOrder as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      orderId: 702,
      clientOrderId: 'mo-1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'MARKET',
      origQty: 701,
      executedQty: 703,
      avgPrice: 704,
      reduceOnly: false,
      updateTime: 705,
    });
    const moArgs = {
      symbol: 'BTCUSDT',
      side: 'BUY' as const,
      quantity: 701,
      reduceOnly: false,
      clientOrderId: 'mo-1',
    };
    const moRes = await port.marketOrder(moArgs);
    expect(writes.marketOrder).toHaveBeenCalledTimes(1);
    expect(writes.marketOrder).toHaveBeenCalledWith(moArgs);
    expect(moRes).toEqual({
      orderId: 702,
      clientOrderId: 'mo-1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      origQty: 701,
      executedQty: 703,
      avgPrice: 704,
      reduceOnly: false,
      updateTime: 705,
    });
    expect((moRes as unknown as Record<string, unknown>).type).toBeUndefined();

    // 9. stopMarketOrder
    (writes.stopMarketOrder as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      algoId: 803,
      clientAlgoId: 'smo-1',
    });
    const smoArgs = {
      symbol: 'BTCUSDT',
      side: 'SELL' as const,
      triggerPrice: 801,
      quantity: 802,
      clientAlgoId: 'smo-1',
    };
    const smoRes = await port.stopMarketOrder(smoArgs);
    expect(writes.stopMarketOrder).toHaveBeenCalledTimes(1);
    expect(writes.stopMarketOrder).toHaveBeenCalledWith(smoArgs);
    expect(smoRes).toEqual({
      algoId: 803,
      clientAlgoId: 'smo-1',
    });

    // 10. cancelAlgoOrder
    (writes.cancelAlgoOrder as ReturnType<typeof vi.fn>).mockResolvedValueOnce(undefined);
    const caoArgs = { symbol: 'BTCUSDT', algoId: 901 };
    await port.cancelAlgoOrder(caoArgs);
    expect(writes.cancelAlgoOrder).toHaveBeenCalledTimes(1);
    expect(writes.cancelAlgoOrder).toHaveBeenCalledWith(caoArgs);

    // 11. setIsolatedMargin
    (writes.setIsolatedMargin as ReturnType<typeof vi.fn>).mockResolvedValueOnce('set');
    const simRes = await port.setIsolatedMargin('BTCUSDT');
    expect(writes.setIsolatedMargin).toHaveBeenCalledTimes(1);
    expect(writes.setIsolatedMargin).toHaveBeenCalledWith('BTCUSDT');
    expect(simRes).toBe('set');

    // 12. setLeverage
    (writes.setLeverage as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      leverage: 20,
      maxNotionalValue: 1_000_000,
    });
    const slRes = await port.setLeverage('BTCUSDT', 20);
    expect(writes.setLeverage).toHaveBeenCalledTimes(1);
    expect(writes.setLeverage).toHaveBeenCalledWith('BTCUSDT', 20);
    expect(slRes).toEqual({
      leverage: 20,
      maxNotionalValue: 1_000_000,
    });
  });

  it('2. a null answer stays null, and an average price of 0 stays 0', async () => {
    const { reads, writes, now } = makeFakes();
    const port = venuePort({ venue: 'demo', reads, writes, now });

    (reads.orderByClientId as ReturnType<typeof vi.fn>).mockResolvedValueOnce(null);
    expect(await port.orderByClientId('BTCUSDT', 'missing')).toBeNull();

    (reads.algoOrderByClientId as ReturnType<typeof vi.fn>).mockResolvedValueOnce(null);
    expect(await port.algoOrderByClientId('missing-algo')).toBeNull();

    (reads.symbolConfig as ReturnType<typeof vi.fn>).mockResolvedValueOnce(null);
    expect(await port.symbolConfig('UNKNOWN')).toBeNull();

    (writes.marketOrder as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      orderId: 101,
      clientOrderId: 'mo-zero',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'MARKET',
      origQty: 1,
      executedQty: 1,
      avgPrice: 0,
      reduceOnly: false,
      updateTime: 12345,
    });
    const moRes = await port.marketOrder({
      symbol: 'BTCUSDT',
      side: 'BUY',
      quantity: 1,
      reduceOnly: false,
      clientOrderId: 'mo-zero',
    });
    expect(moRes.avgPrice).toBe(0);
  });

  it('3. outcomeOf and codeOf read the client\'s errors', () => {
    const { reads, writes, now } = makeFakes();
    const port = venuePort({ venue: 'demo', reads, writes, now });

    const venueErr = new VenueError('insufficient balance', 400, -2019);
    expect(port.outcomeOf(venueErr)).toBe('refused');
    expect(port.codeOf(venueErr)).toBe(-2019);

    const netErr = new VenueNetworkError('gateway timeout', true);
    expect(port.outcomeOf(netErr)).toBe('unknown');
    expect(port.codeOf(netErr)).toBeNull();

    const plainErr = new Error('unexpected crash');
    expect(port.outcomeOf(plainErr)).toBe(venueOutcome(plainErr));
    expect(port.codeOf(plainErr)).toBeNull();
  });

  it('4. readSnapshot takes its time before the reads, drops flat rows and keeps only what the snapshot needs', async () => {
    const { reads, writes } = makeFakes();
    let tickCount = 0;
    const now = vi.fn(() => 5_000 + tickCount++ * 100);

    const port = venuePort({ venue: 'demo', reads, writes, now });

    // The position read is slow: the clock moves 1,000 ms while it runs, so `readT` can only be
    // stamped after the `Promise.all`, not with `t`.
    (reads.openPositions as ReturnType<typeof vi.fn>).mockImplementationOnce(async () => {
      tickCount += 10;
      return [
      {
        symbol: 'BTCUSDT',
        positionSide: 'BOTH',
        positionAmt: 1.5,
        entryPrice: 60000,
        markPrice: 60100,
        liquidationPrice: 55000,
        isolatedMargin: 100,
        isolatedWallet: 100,
        unrealizedProfit: 150,
        notional: 90000,
      },
      {
        symbol: 'ETHUSDT',
        positionSide: 'BOTH',
        positionAmt: 0,
        entryPrice: 3000,
        markPrice: 3000,
        liquidationPrice: 0,
        isolatedMargin: 0,
        isolatedWallet: 0,
        unrealizedProfit: 0,
        notional: 0,
      },
      {
        symbol: 'SOLUSDT',
        positionSide: 'BOTH',
        positionAmt: -10,
        entryPrice: 150,
        markPrice: 145,
        liquidationPrice: 200,
        isolatedMargin: 50,
        isolatedWallet: 50,
        unrealizedProfit: 50,
        notional: 1500,
      },
    ];
    });

    (reads.openOrders as ReturnType<typeof vi.fn>).mockResolvedValueOnce([
      {
        orderId: 1,
        clientOrderId: 'co-1',
        symbol: 'BTCUSDT',
        status: 'NEW',
        side: 'BUY',
        type: 'LIMIT',
        origQty: 1,
        executedQty: 0,
        avgPrice: 0,
        reduceOnly: false,
        updateTime: 1234,
      },
    ]);

    (reads.openAlgoOrders as ReturnType<typeof vi.fn>).mockResolvedValueOnce([
      {
        algoId: 10,
        clientAlgoId: 'cao-1',
        symbol: 'BTCUSDT',
        side: 'SELL',
        type: 'STOP_MARKET',
        algoStatus: 'NEW',
        triggerPrice: 58000,
        quantity: 1.5,
        reduceOnly: true,
        closePosition: false,
        workingType: 'CONTRACT_PRICE',
        actualOrderId: null,
      },
    ]);

    const snapshot = await port.readSnapshot();

    expect(snapshot.t).toBe(5_000);
    expect(snapshot.readT).toBe(6_100);
    expect(snapshot.readT).toBeGreaterThan(snapshot.t);
    expect(reads.openPositions).toHaveBeenCalledTimes(1);
    expect(reads.openPositions).toHaveBeenCalledWith();
    expect(reads.openOrders).toHaveBeenCalledTimes(1);
    expect(reads.openOrders).toHaveBeenCalledWith();
    expect(reads.openAlgoOrders).toHaveBeenCalledTimes(1);
    expect(reads.openAlgoOrders).toHaveBeenCalledWith();

    expect(snapshot.positions).toEqual([
      {
        symbol: 'BTCUSDT',
        positionAmt: 1.5,
        entryPrice: 60000,
        liquidationPrice: 55000,
      },
      {
        symbol: 'SOLUSDT',
        positionAmt: -10,
        entryPrice: 150,
        liquidationPrice: 200,
      },
    ]);

    expect(snapshot.openOrders).toEqual([
      {
        symbol: 'BTCUSDT',
        clientOrderId: 'co-1',
      },
    ]);

    expect(snapshot.algoOrders).toEqual([
      {
        algoId: 10,
        clientAlgoId: 'cao-1',
        symbol: 'BTCUSDT',
        side: 'SELL',
        type: 'STOP_MARKET',
        algoStatus: 'NEW',
        triggerPrice: 58000,
        quantity: 1.5,
        reduceOnly: true,
        closePosition: false,
        workingType: 'CONTRACT_PRICE',
        actualOrderId: null,
      },
    ]);
  });

  it('5. readSnapshot throws when any of the three reads fails', async () => {
    const errPositions = new Error('openPositions failed');
    const errOrders = new Error('openOrders failed');
    const errAlgoOrders = new Error('openAlgoOrders failed');

    // 1. openPositions fails
    {
      const { reads, writes, now } = makeFakes();
      (reads.openPositions as ReturnType<typeof vi.fn>).mockRejectedValueOnce(errPositions);
      (reads.openOrders as ReturnType<typeof vi.fn>).mockResolvedValueOnce([]);
      (reads.openAlgoOrders as ReturnType<typeof vi.fn>).mockResolvedValueOnce([]);
      const port = venuePort({ venue: 'demo', reads, writes, now });
      await expect(port.readSnapshot()).rejects.toThrow(errPositions);
    }

    // 2. openOrders fails
    {
      const { reads, writes, now } = makeFakes();
      (reads.openPositions as ReturnType<typeof vi.fn>).mockResolvedValueOnce([]);
      (reads.openOrders as ReturnType<typeof vi.fn>).mockRejectedValueOnce(errOrders);
      (reads.openAlgoOrders as ReturnType<typeof vi.fn>).mockResolvedValueOnce([]);
      const port = venuePort({ venue: 'demo', reads, writes, now });
      await expect(port.readSnapshot()).rejects.toThrow(errOrders);
    }

    // 3. openAlgoOrders fails
    {
      const { reads, writes, now } = makeFakes();
      (reads.openPositions as ReturnType<typeof vi.fn>).mockResolvedValueOnce([]);
      (reads.openOrders as ReturnType<typeof vi.fn>).mockResolvedValueOnce([]);
      (reads.openAlgoOrders as ReturnType<typeof vi.fn>).mockRejectedValueOnce(errAlgoOrders);
      const port = venuePort({ venue: 'demo', reads, writes, now });
      await expect(port.readSnapshot()).rejects.toThrow(errAlgoOrders);
    }
  });

  it('6. readBalance: the available balance and the isolated margin in use', async () => {
    const { reads, writes, now } = makeFakes();
    const port = venuePort({ venue: 'demo', reads, writes, now });

    (reads.account as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      canTrade: true,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 100,
      totalMarginBalance: 100,
      availableBalance: 73.5,
    });
    (reads.openPositions as ReturnType<typeof vi.fn>).mockResolvedValueOnce([
      { symbol: 'BTCUSDT', isolatedWallet: 10.25 },
      { symbol: 'ETHUSDT', isolatedWallet: 5.5 },
      { symbol: 'SOLUSDT', isolatedWallet: -1 },
    ]);

    const bal = await port.readBalance();
    expect(bal).toEqual({
      availableBalance: 73.5,
      marginInUse: 15.75,
    });

    (reads.account as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      canTrade: true,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 100,
      totalMarginBalance: 100,
      availableBalance: Number.NaN,
    });
    (reads.openPositions as ReturnType<typeof vi.fn>).mockResolvedValueOnce([]);
    await expect(port.readBalance()).rejects.toThrow(RangeError);
  });

  it('7. cancelOpenOrders calls cancelAllOpenOrders of that coin, and an adapter catches nothing', async () => {
    const { reads, writes, now } = makeFakes();
    const port = venuePort({ venue: 'demo', reads, writes, now });

    (writes.cancelAllOpenOrders as ReturnType<typeof vi.fn>).mockResolvedValueOnce(undefined);
    await port.cancelOpenOrders('BNBUSDT');
    expect(writes.cancelAllOpenOrders).toHaveBeenCalledTimes(1);
    expect(writes.cancelAllOpenOrders).toHaveBeenCalledWith('BNBUSDT');

    const errorMo = new Error('marketOrder failed');
    (writes.marketOrder as ReturnType<typeof vi.fn>).mockRejectedValueOnce(errorMo);
    await expect(
      port.marketOrder({
        symbol: 'BTCUSDT',
        side: 'BUY',
        quantity: 1,
        reduceOnly: false,
        clientOrderId: 'mo-fail',
      })
    ).rejects.toThrow(errorMo);

    const errorSmo = new Error('stopMarketOrder failed');
    (writes.stopMarketOrder as ReturnType<typeof vi.fn>).mockRejectedValueOnce(errorSmo);
    await expect(
      port.stopMarketOrder({
        symbol: 'BTCUSDT',
        side: 'SELL',
        triggerPrice: 50000,
        quantity: 1,
        clientAlgoId: 'smo-fail',
      })
    ).rejects.toThrow(errorSmo);

    const errorCao = new Error('cancelAlgoOrder failed');
    (writes.cancelAlgoOrder as ReturnType<typeof vi.fn>).mockRejectedValueOnce(errorCao);
    await expect(port.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 123 })).rejects.toThrow(errorCao);

    const errorSl = new Error('setLeverage failed');
    (writes.setLeverage as ReturnType<typeof vi.fn>).mockRejectedValueOnce(errorSl);
    await expect(port.setLeverage('BTCUSDT', 10)).rejects.toThrow(errorSl);

    const errorCoo = new Error('cancelAllOpenOrders failed');
    (writes.cancelAllOpenOrders as ReturnType<typeof vi.fn>).mockRejectedValueOnce(errorCoo);
    await expect(port.cancelOpenOrders('BTCUSDT')).rejects.toThrow(errorCoo);
  });

  it('8. firstBracket and marketPort', () => {
    const brackets: VenueBracket[] = [
      {
        bracket: 2,
        initialLeverage: 10,
        notionalFloor: 50_000,
        notionalCap: 100_000,
        maintMarginRatio: 0.1,
        cum: 100,
      },
      {
        bracket: 1,
        initialLeverage: 20,
        notionalFloor: 0,
        notionalCap: 50_000,
        maintMarginRatio: 0.05,
        cum: 0,
      },
      {
        bracket: 3,
        initialLeverage: 5,
        notionalFloor: 100_000,
        notionalCap: 200_000,
        maintMarginRatio: 0.2,
        cum: 500,
      },
    ];

    const fb = firstBracket(brackets);
    expect(fb).toEqual({
      initialLeverage: 20,
      notionalCap: 50_000,
      maintMarginRatio: 0.05,
    });

    expect(firstBracket([])).toBeUndefined();

    const filters = new Map<string, ParsedVenueFilter>([
      [
        'BTCUSDT',
        {
          symbol: 'BTCUSDT',
          status: 'TRADING',
          tickSize: 0.1,
          stepSize: 0.001,
          minQty: 0.001,
          minNotional: 5,
        },
      ],
    ]);
    const bracketMap = new Map<string, LiveBracket>([
      [
        'BTCUSDT',
        {
          initialLeverage: 20,
          notionalCap: 50_000,
          maintMarginRatio: 0.05,
        },
      ],
    ]);

    const mp = marketPort({ filters, brackets: bracketMap });
    expect(mp.filterOf('BTCUSDT')).toEqual({
      symbol: 'BTCUSDT',
      status: 'TRADING',
      tickSize: 0.1,
      stepSize: 0.001,
      minQty: 0.001,
      minNotional: 5,
    });
    expect(mp.bracketOf('BTCUSDT')).toEqual({
      initialLeverage: 20,
      notionalCap: 50_000,
      maintMarginRatio: 0.05,
    });

    expect(mp.filterOf('ETHUSDT')).toBeUndefined();
    expect(mp.bracketOf('ETHUSDT')).toBeUndefined();
  });

  it('9. the ports are frozen', () => {
    const { reads, writes, now } = makeFakes();
    const vp = venuePort({ venue: 'demo', reads, writes, now });
    const sp = storePort();

    expect(Object.isFrozen(vp)).toBe(true);
    expect(Object.isFrozen(sp)).toBe(true);
  });

  it('10. reviewer: setLeverage answers what the VENUE says it set, not what was asked', async () => {
    const reads = {} as never;
    const writes = {
      setLeverage: vi.fn().mockResolvedValue({ symbol: 'BNBUSDT', leverage: 20, maxNotionalValue: 250000 }),
    } as never;
    const port = venuePort({ venue: 'demo', reads, writes, now: () => 1 });
    expect(await port.setLeverage('BNBUSDT', 28)).toEqual({ leverage: 20, maxNotionalValue: 250000 });
  });
});
