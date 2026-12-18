// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { VenueError } from './binance-venue-core';
import {
  VenueReads,
  type VenueRequester,
  VENUE_CLIENT_ID_PATTERN,
  ORDER_NOT_FOUND_CODES,
  ALGO_NOT_FOUND_CODES,
  parseVenueOrder,
  parseVenueAlgoOrder,
  parseNotionalCap,
  USER_TRADES_LIMIT,
  INCOME_LIMIT,
  FORCE_ORDERS_LIMIT,
} from './binance-venue-reads';

interface RecordedCall {
  method: 'GET' | 'POST' | 'DELETE';
  path: string;
  params?: Record<string, unknown>;
  options?: { signed?: boolean; write?: boolean };
}

type StubResponse = { type: 'resolve'; body: unknown } | { type: 'reject'; error: unknown };

function createStubRequester(venue: 'demo' | 'live' = 'demo') {
  const calls: RecordedCall[] = [];
  const queue: StubResponse[] = [];

  const requester: VenueRequester & {
    calls: RecordedCall[];
    enqueue: (body: unknown) => void;
    enqueueError: (error: unknown) => void;
  } = {
    venue,
    calls,
    enqueue(body: unknown) {
      queue.push({ type: 'resolve', body });
    },
    enqueueError(error: unknown) {
      queue.push({ type: 'reject', error });
    },
    async request<T>(
      method: 'GET' | 'POST' | 'DELETE',
      path: string,
      params?: Record<string, unknown>,
      options?: { signed?: boolean; write?: boolean }
    ): Promise<T> {
      calls.push({ method, path, params, options });
      const next = queue.shift();
      if (!next) {
        throw new Error(`Stub queue empty for ${method} ${path}`);
      }
      if (next.type === 'reject') {
        throw next.error;
      }
      return next.body as T;
    },
  };

  return requester;
}

function venueErr(code: number | null, status = 400, message = 'x'): VenueError {
  return new VenueError(message, status, code);
}

describe('binance-venue-reads', () => {
  it('1. every method is a read: none passes write true, and each calls its documented method, path and parameters', async () => {
    const stub = createStubRequester('demo');
    const reads = new VenueReads(stub);

    stub.enqueue({ symbols: [] });
    await reads.venueFilters();

    stub.enqueue({ bidPrice: '100', askPrice: '101', time: 1000 });
    await reads.bookTicker('BTCUSDT');

    stub.enqueue({
      canTrade: true,
      feeTier: 0,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 100,
      totalMarginBalance: 100,
      availableBalance: 100,
    });
    await reads.account();

    stub.enqueue([{ asset: 'USDT', balance: 100, availableBalance: 100 }]);
    await reads.usdtBalance();

    stub.enqueue({ dualSidePosition: false });
    await reads.isOneWayMode();

    stub.enqueue([]);
    await reads.openPositions();

    stub.enqueue([{ symbol: 'BTCUSDT', marginType: 'CROSSED', leverage: 20, maxNotionalValue: 10000 }]);
    await reads.symbolConfig('BTCUSDT');

    stub.enqueue([
      {
        symbol: 'BTCUSDT',
        brackets: [
          {
            bracket: 1,
            initialLeverage: 20,
            notionalFloor: 0,
            notionalCap: 10000,
            maintMarginRatio: 0.01,
            cum: 0,
          },
        ],
      },
    ]);
    await reads.leverageBrackets('BTCUSDT');

    stub.enqueue({
      orderId: 1,
      clientOrderId: 'cid-1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'LIMIT',
      origQty: '1',
      executedQty: '1',
    });
    await reads.orderByClientId('BTCUSDT', 'cid-1');

    stub.enqueue([]);
    await reads.openOrders('BTCUSDT');

    stub.enqueue([]);
    await reads.openAlgoOrders('BTCUSDT');

    stub.enqueue({
      algoId: 1,
      clientAlgoId: 'caid-1',
      symbol: 'BTCUSDT',
      side: 'BUY',
      type: 'STOP_MARKET',
      algoStatus: 'NEW',
    });
    await reads.algoOrderByClientId('caid-1');

    stub.enqueue([]);
    await reads.userTrades({ symbol: 'BTCUSDT', startTime: 1000, endTime: 2000, orderId: 42 });

    stub.enqueue([]);
    await reads.fundingIncome({ symbol: 'BTCUSDT', startTime: 1000, endTime: 2000 });

    stub.enqueue([]);
    await reads.forceOrders({ symbol: 'BTCUSDT', startTime: 1000 });

    expect(stub.calls).toHaveLength(15);

    const expectedCalls: Array<{
      path: string;
      params?: Record<string, unknown>;
      signed: boolean;
    }> = [
      { path: '/fapi/v1/exchangeInfo', params: undefined, signed: false },
      { path: '/fapi/v1/ticker/bookTicker', params: { symbol: 'BTCUSDT' }, signed: false },
      { path: '/fapi/v2/account', params: undefined, signed: true },
      { path: '/fapi/v3/balance', params: undefined, signed: true },
      { path: '/fapi/v1/positionSide/dual', params: undefined, signed: true },
      { path: '/fapi/v3/positionRisk', params: undefined, signed: true },
      { path: '/fapi/v1/symbolConfig', params: { symbol: 'BTCUSDT' }, signed: true },
      { path: '/fapi/v1/leverageBracket', params: { symbol: 'BTCUSDT' }, signed: true },
      {
        path: '/fapi/v1/order',
        params: { symbol: 'BTCUSDT', origClientOrderId: 'cid-1' },
        signed: true,
      },
      { path: '/fapi/v1/openOrders', params: { symbol: 'BTCUSDT' }, signed: true },
      { path: '/fapi/v1/openAlgoOrders', params: { symbol: 'BTCUSDT' }, signed: true },
      { path: '/fapi/v1/algoOrder', params: { clientAlgoId: 'caid-1' }, signed: true },
      {
        path: '/fapi/v1/userTrades',
        params: { symbol: 'BTCUSDT', startTime: 1000, endTime: 2000, orderId: 42, limit: 1000 },
        signed: true,
      },
      {
        path: '/fapi/v1/income',
        params: {
          symbol: 'BTCUSDT',
          incomeType: 'FUNDING_FEE',
          startTime: 1000,
          endTime: 2000,
          limit: 1000,
        },
        signed: true,
      },
      {
        path: '/fapi/v1/forceOrders',
        params: { symbol: 'BTCUSDT', startTime: 1000, limit: 100 },
        signed: true,
      },
    ];

    for (let i = 0; i < stub.calls.length; i++) {
      const call = stub.calls[i];
      const expected = expectedCalls[i];
      expect(call.method).toBe('GET');
      expect(call.path).toBe(expected.path);
      expect(call.params).toEqual(expected.params);
      expect(call.options?.write).not.toBe(true);
      if (expected.signed) {
        expect(call.options?.signed).not.toBe(false);
      } else {
        expect(call.options?.signed).toBe(false);
      }
    }
  });

  it('2. venueFilters parses perpetual symbols and refuses a body without a symbols array', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue({
      symbols: [
        {
          symbol: 'BTCUSDT',
          status: 'TRADING',
          contractType: 'PERPETUAL',
          filters: [
            { filterType: 'LOT_SIZE', stepSize: '0.001', minQty: '0.002' },
            { filterType: 'MIN_NOTIONAL', notional: '5' },
            { filterType: 'PRICE_FILTER', tickSize: '0.1' },
            { filterType: 'MARKET_LOT_SIZE', stepSize: '0.01', minQty: '0.02' },
          ],
        },
        {
          symbol: 'BTCUSDT_250328',
          status: 'TRADING',
          contractType: 'CURRENT_QUARTER',
          filters: [
            { filterType: 'LOT_SIZE', stepSize: '0.001', minQty: '0.002' },
            { filterType: 'MIN_NOTIONAL', notional: '5' },
            { filterType: 'PRICE_FILTER', tickSize: '0.1' },
          ],
        },
      ],
    });

    const filters = await reads.venueFilters();
    expect(filters.size).toBe(1);
    expect(filters.has('BTCUSDT_250328')).toBe(false);

    const btc = filters.get('BTCUSDT');
    expect(btc).toBeDefined();
    expect(btc?.stepSize).toBe(0.001);
    expect(btc?.minQty).toBe(0.002);
    expect(btc?.minNotional).toBe(5);
    expect(btc?.tickSize).toBe(0.1);
    expect(btc?.marketStepSize).toBe(0.01);
    expect(btc?.marketMinQty).toBe(0.02);

    stub.enqueue({});
    await expect(reads.venueFilters()).rejects.toThrow(VenueError);

    stub.enqueue({ symbols: null });
    await expect(reads.venueFilters()).rejects.toThrow(VenueError);

    stub.enqueue('not-an-object');
    await expect(reads.venueFilters()).rejects.toThrow(VenueError);
  });

  it('3. bookTicker gives bid, ask and time and refuses an unusable quote', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue({ bidPrice: '100.5', askPrice: '101.5', time: 123456789 });
    const good = await reads.bookTicker('BTCUSDT');
    expect(good).toEqual({ bid: 100.5, ask: 101.5, time: 123456789 });

    stub.enqueue({ bidPrice: '0', askPrice: '10' });
    await expect(reads.bookTicker('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue({ bidPrice: '10', askPrice: '9' });
    await expect(reads.bookTicker('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue({ bidPrice: '10' });
    await expect(reads.bookTicker('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue({ bidPrice: 'x', askPrice: '10' });
    await expect(reads.bookTicker('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue({ bidPrice: '10', askPrice: '11' });
    const missingTime = await reads.bookTicker('BTCUSDT');
    expect(missingTime).toEqual({ bid: 10, ask: 11, time: 0 });
  });

  it('4. account reads the flags as strict booleans and its numbers as required', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue({
      canTrade: true,
      feeTier: 1,
      feeBurn: true,
      multiAssetsMargin: true,
      totalWalletBalance: '1000.5',
      totalMarginBalance: '950.2',
      availableBalance: '800.1',
    });
    const acc = await reads.account();
    expect(acc).toEqual({
      canTrade: true,
      feeTier: 1,
      feeBurn: true,
      multiAssetsMargin: true,
      totalWalletBalance: 1000.5,
      totalMarginBalance: 950.2,
      availableBalance: 800.1,
    });

    stub.enqueue({
      canTrade: 'true',
      feeTier: 1,
      feeBurn: true,
      multiAssetsMargin: true,
      totalWalletBalance: 100,
      totalMarginBalance: 100,
      availableBalance: 100,
    });
    await expect(reads.account()).rejects.toThrow(VenueError);

    stub.enqueue({
      canTrade: true,
      feeTier: 1,
      feeBurn: 'true',
      multiAssetsMargin: true,
      totalWalletBalance: 100,
      totalMarginBalance: 100,
      availableBalance: 100,
    });
    const burnNotStrict = await reads.account();
    expect(burnNotStrict.feeBurn).toBe(false);

    stub.enqueue({
      canTrade: true,
      feeTier: 1,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 100,
      totalMarginBalance: 100,
    });
    await expect(reads.account()).rejects.toThrow(VenueError);

    stub.enqueue({
      canTrade: true,
      feeTier: 1,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 100,
      totalMarginBalance: 100,
      availableBalance: '',
    });
    await expect(reads.account()).rejects.toThrow(VenueError);

    stub.enqueue({
      canTrade: true,
      feeTier: 1,
      feeBurn: false,
      multiAssetsMargin: false,
      totalWalletBalance: 100,
      totalMarginBalance: 100,
      availableBalance: null,
    });
    await expect(reads.account()).rejects.toThrow(VenueError);

    stub.enqueue([]);
    await expect(reads.account()).rejects.toThrow(VenueError);
  });

  it('5. usdtBalance never reads a missing USDT row as zero', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue([
      { asset: 'BNB', balance: '10', availableBalance: '8' },
      { asset: 'USDT', balance: '500.5', availableBalance: '450.25' },
    ]);
    const res = await reads.usdtBalance();
    expect(res).toEqual({ balance: 500.5, availableBalance: 450.25 });

    stub.enqueue([{ asset: 'BNB', balance: '10', availableBalance: '8' }]);
    await expect(reads.usdtBalance()).rejects.toThrow(VenueError);

    stub.enqueue([]);
    await expect(reads.usdtBalance()).rejects.toThrow(VenueError);

    stub.enqueue({ asset: 'USDT', balance: '100', availableBalance: '100' });
    await expect(reads.usdtBalance()).rejects.toThrow(VenueError);

    stub.enqueue([{ asset: 'USDT', balance: '100', availableBalance: '' }]);
    await expect(reads.usdtBalance()).rejects.toThrow(VenueError);
  });

  it('6. isOneWayMode is true, false or unreadable', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue({ dualSidePosition: false });
    expect(await reads.isOneWayMode()).toBe(true);

    stub.enqueue({ dualSidePosition: true });
    expect(await reads.isOneWayMode()).toBe(false);

    stub.enqueue({ dualSidePosition: 'false' });
    await expect(reads.isOneWayMode()).rejects.toThrow(VenueError);

    stub.enqueue({});
    await expect(reads.isOneWayMode()).rejects.toThrow(VenueError);

    stub.enqueue({ dualSidePosition: null });
    await expect(reads.isOneWayMode()).rejects.toThrow(VenueError);
  });

  it('7. openPositions drops flat rows, keeps the sign, and refuses the whole answer on one unreadable row', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue([
      {
        symbol: 'BTCUSDT',
        positionSide: 'BOTH',
        positionAmt: '0.010',
        entryPrice: '50000',
        markPrice: '51000',
        liquidationPrice: '40000',
        isolatedMargin: '100',
        isolatedWallet: '120',
        unRealizedProfit: '10',
        notional: '510',
      },
      {
        symbol: 'ETHUSDT',
        positionSide: 'SHORT',
        positionAmt: '-2',
        entryPrice: '3000',
        markPrice: '2900',
        liquidationPrice: '3500',
        isolatedMargin: '200',
        isolatedWallet: '250',
        unrealizedProfit: '200',
        notional: '5800',
      },
      {
        symbol: 'SOLUSDT',
        positionSide: 'BOTH',
        positionAmt: '0',
        entryPrice: '100',
      },
      {
        symbol: 'ADAUSDT',
        positionSide: 'BOTH',
        positionAmt: '0.000',
        entryPrice: '0.5',
      },
    ]);

    const pos = await reads.openPositions();
    expect(pos).toHaveLength(2);
    expect(pos[0]).toEqual({
      symbol: 'BTCUSDT',
      positionSide: 'BOTH',
      positionAmt: 0.01,
      entryPrice: 50000,
      markPrice: 51000,
      liquidationPrice: 40000,
      isolatedMargin: 100,
      isolatedWallet: 120,
      unrealizedProfit: 10,
      notional: 510,
    });
    expect(pos[1]).toEqual({
      symbol: 'ETHUSDT',
      positionSide: 'SHORT',
      positionAmt: -2,
      entryPrice: 3000,
      markPrice: 2900,
      liquidationPrice: 3500,
      isolatedMargin: 200,
      isolatedWallet: 250,
      unrealizedProfit: 200,
      notional: 5800,
    });

    stub.enqueue([
      { symbol: 'BTCUSDT', positionAmt: '0.01', entryPrice: '50000' },
      { symbol: 'ETHUSDT', positionAmt: '', entryPrice: '3000' },
    ]);
    await expect(reads.openPositions()).rejects.toThrow(VenueError);

    stub.enqueue([
      { symbol: 'BTCUSDT', positionAmt: '0.01', entryPrice: '50000' },
      { symbol: 'ETHUSDT', positionAmt: null, entryPrice: '3000' },
    ]);
    await expect(reads.openPositions()).rejects.toThrow(VenueError);

    stub.enqueue([
      { symbol: 'BTCUSDT', positionAmt: '0.01', entryPrice: '50000' },
      { symbol: 'ETHUSDT', positionAmt: 'abc', entryPrice: '3000' },
    ]);
    await expect(reads.openPositions()).rejects.toThrow(VenueError);

    stub.enqueue([
      { symbol: 'BTCUSDT', positionAmt: '0.01', entryPrice: '50000' },
      { positionAmt: '2', entryPrice: '3000' },
    ]);
    await expect(reads.openPositions()).rejects.toThrow(VenueError);

    stub.enqueue([{ symbol: 'BTCUSDT', positionAmt: '0.01', entryPrice: '' }]);
    await expect(reads.openPositions()).rejects.toThrow(VenueError);

    stub.enqueue({ symbol: 'BTCUSDT', positionAmt: '0.01', entryPrice: '50000' });
    await expect(reads.openPositions()).rejects.toThrow(VenueError);
  });

  it('8. symbolConfig returns the asked symbol\'s row or null, with the margin type in upper case', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue([
      { symbol: 'BTCUSDT', marginType: 'isolated', leverage: '30', maxNotionalValue: '250000' },
      { symbol: 'ETHUSDT', marginType: 'crossed', leverage: '50', maxNotionalValue: '' },
    ]);

    const btc = await reads.symbolConfig('BTCUSDT');
    expect(btc).toEqual({
      symbol: 'BTCUSDT',
      marginType: 'ISOLATED',
      leverage: 30,
      maxNotionalValue: 250000,
    });

    stub.enqueue([
      { symbol: 'BTCUSDT', marginType: 'isolated', leverage: '30', maxNotionalValue: '250000' },
      { symbol: 'ETHUSDT', marginType: 'crossed', leverage: '50', maxNotionalValue: '' },
    ]);
    const eth = await reads.symbolConfig('ETHUSDT');
    expect(eth).toEqual({
      symbol: 'ETHUSDT',
      marginType: 'CROSSED',
      leverage: 50,
      maxNotionalValue: null,
    });

    stub.enqueue([
      { symbol: 'BTCUSDT', marginType: 'isolated', leverage: '30', maxNotionalValue: '250000' },
    ]);
    const sol = await reads.symbolConfig('SOLUSDT');
    expect(sol).toBeNull();

    stub.enqueue([{ symbol: 'BTCUSDT', marginType: 'isolated', leverage: '', maxNotionalValue: '250000' }]);
    await expect(reads.symbolConfig('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue({ symbol: 'BTCUSDT', marginType: 'isolated', leverage: '30', maxNotionalValue: '250000' });
    await expect(reads.symbolConfig('BTCUSDT')).rejects.toThrow(VenueError);
  });

  it('9. leverageBrackets accepts an array or a single object, sorts by floor, and refuses a missing or broken bracket', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    const bracketsOutOfOrder = [
      {
        bracket: 2,
        initialLeverage: 10,
        notionalFloor: 10000,
        notionalCap: 50000,
        maintMarginRatio: 0.02,
        cum: 100,
      },
      {
        bracket: 1,
        initialLeverage: 20,
        notionalFloor: 0,
        notionalCap: 10000,
        maintMarginRatio: 0.01,
        cum: 0,
      },
    ];

    stub.enqueue([{ symbol: 'BTCUSDT', brackets: bracketsOutOfOrder }]);
    const arrayResult = await reads.leverageBrackets('BTCUSDT');
    expect(arrayResult).toHaveLength(2);
    expect(arrayResult[0]).toEqual({
      bracket: 1,
      initialLeverage: 20,
      notionalFloor: 0,
      notionalCap: 10000,
      maintMarginRatio: 0.01,
      cum: 0,
    });
    expect(arrayResult[1]).toEqual({
      bracket: 2,
      initialLeverage: 10,
      notionalFloor: 10000,
      notionalCap: 50000,
      maintMarginRatio: 0.02,
      cum: 100,
    });

    stub.enqueue({ symbol: 'BTCUSDT', brackets: bracketsOutOfOrder });
    const singleObjResult = await reads.leverageBrackets('BTCUSDT');
    expect(singleObjResult).toEqual(arrayResult);

    stub.enqueue([{ symbol: 'ETHUSDT', brackets: bracketsOutOfOrder }]);
    await expect(reads.leverageBrackets('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue([{ symbol: 'BTCUSDT', brackets: [] }]);
    await expect(reads.leverageBrackets('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue([{ symbol: 'BTCUSDT' }]);
    await expect(reads.leverageBrackets('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue([
      {
        symbol: 'BTCUSDT',
        brackets: [
          {
            bracket: 1,
            initialLeverage: 20,
            notionalFloor: 0,
            notionalCap: 10000,
            maintMarginRatio: '',
            cum: 0,
          },
        ],
      },
    ]);
    await expect(reads.leverageBrackets('BTCUSDT')).rejects.toThrow(VenueError);

    stub.enqueue([
      {
        symbol: 'BTCUSDT',
        brackets: [
          {
            bracket: 1,
            initialLeverage: null,
            notionalFloor: 0,
            notionalCap: 10000,
            maintMarginRatio: 0.01,
            cum: 0,
          },
        ],
      },
    ]);
    await expect(reads.leverageBrackets('BTCUSDT')).rejects.toThrow(VenueError);
  });

  it('10. orderByClientId gives null for HTTP 400 with -2013 ONLY', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueueError(venueErr(-2013, 400));
    const notFound = await reads.orderByClientId('BTCUSDT', 'my-client-id-1');
    expect(notFound).toBeNull();

    stub.enqueueError(venueErr(-2013, 404));
    await expect(reads.orderByClientId('BTCUSDT', 'my-client-id-1')).rejects.toThrow(VenueError);

    stub.enqueueError(venueErr(-2011, 400));
    await expect(reads.orderByClientId('BTCUSDT', 'my-client-id-1')).rejects.toThrow(VenueError);

    stub.enqueueError(venueErr(-1021, 400));
    await expect(reads.orderByClientId('BTCUSDT', 'my-client-id-1')).rejects.toThrow(VenueError);

    stub.enqueueError(venueErr(null, 400));
    await expect(reads.orderByClientId('BTCUSDT', 'my-client-id-1')).rejects.toThrow(VenueError);

    stub.enqueueError(new Error('plain network fail'));
    await expect(reads.orderByClientId('BTCUSDT', 'my-client-id-1')).rejects.toThrow('plain network fail');

    expect(ORDER_NOT_FOUND_CODES).toEqual([-2013]);
    expect(VENUE_CLIENT_ID_PATTERN.test('my-client-id-1')).toBe(true);
    expect(VENUE_CLIENT_ID_PATTERN.test('a b')).toBe(false);
    expect(VENUE_CLIENT_ID_PATTERN.test('')).toBe(false);
    expect(VENUE_CLIENT_ID_PATTERN.test('a'.repeat(37))).toBe(false);

    const callsBefore = stub.calls.length;
    await expect(reads.orderByClientId('BTCUSDT', 'a b')).rejects.toThrow(RangeError);
    await expect(reads.orderByClientId('BTCUSDT', '')).rejects.toThrow(RangeError);
    await expect(reads.orderByClientId('BTCUSDT', 'a'.repeat(37))).rejects.toThrow(RangeError);
    expect(stub.calls.length).toBe(callsBefore);
  });

  it('11. orderByClientId refuses an answer that is not the order asked for', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue({
      orderId: 10,
      clientOrderId: 'other-cid',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'LIMIT',
    });
    await expect(reads.orderByClientId('BTCUSDT', 'target-cid')).rejects.toThrow(VenueError);

    stub.enqueue({
      orderId: 10,
      clientOrderId: 'target-cid',
      symbol: 'ETHUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'LIMIT',
    });
    await expect(reads.orderByClientId('BTCUSDT', 'target-cid')).rejects.toThrow(VenueError);

    stub.enqueue({
      orderId: 0,
      clientOrderId: 'target-cid',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'LIMIT',
    });
    await expect(reads.orderByClientId('BTCUSDT', 'target-cid')).rejects.toThrow(VenueError);

    stub.enqueue({
      orderId: '',
      clientOrderId: 'target-cid',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'LIMIT',
    });
    await expect(reads.orderByClientId('BTCUSDT', 'target-cid')).rejects.toThrow(VenueError);

    stub.enqueue({
      orderId: 10,
      clientOrderId: 'target-cid',
      symbol: 'BTCUSDT',
      status: '',
      side: 'BUY',
      type: 'LIMIT',
    });
    await expect(reads.orderByClientId('BTCUSDT', 'target-cid')).rejects.toThrow(VenueError);

    stub.enqueue([
      {
        orderId: 10,
        clientOrderId: 'target-cid',
        symbol: 'BTCUSDT',
        status: 'FILLED',
      },
    ]);
    await expect(reads.orderByClientId('BTCUSDT', 'target-cid')).rejects.toThrow(VenueError);

    const goodRaw = {
      orderId: '12345',
      clientOrderId: 'target-cid',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'LIMIT',
      origQty: '1.5',
      executedQty: '1.5',
      reduceOnly: 'true',
      updateTime: '1700000000000',
    };
    stub.enqueue(goodRaw);
    const order = await reads.orderByClientId('BTCUSDT', 'target-cid');
    expect(order).toEqual({
      orderId: 12345,
      clientOrderId: 'target-cid',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'LIMIT',
      origQty: 1.5,
      executedQty: 1.5,
      avgPrice: 0,
      reduceOnly: true,
      updateTime: 1700000000000,
    });

    expect(parseVenueOrder(goodRaw)).toEqual(order);

    expect(() =>
      parseVenueOrder({
        ...goodRaw,
        executedQty: 'x',
      })
    ).toThrow(VenueError);
  });

  it('12. openOrders returns parsed orders and refuses a non-list', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    const twoOrders = [
      {
        orderId: 1,
        clientOrderId: 'cid-1',
        symbol: 'BTCUSDT',
        status: 'NEW',
        side: 'BUY',
        type: 'LIMIT',
        origQty: '0.1',
        executedQty: '0',
        avgPrice: '0',
        reduceOnly: false,
        updateTime: 100,
      },
      {
        orderId: 2,
        clientOrderId: 'cid-2',
        symbol: 'BTCUSDT',
        status: 'NEW',
        side: 'SELL',
        type: 'LIMIT',
        origQty: '0.2',
        executedQty: '0',
        avgPrice: '0',
        reduceOnly: true,
        updateTime: 200,
      },
    ];

    stub.enqueue(twoOrders);
    const withSymbol = await reads.openOrders('BTCUSDT');
    expect(withSymbol).toHaveLength(2);
    expect(withSymbol[0].orderId).toBe(1);
    expect(withSymbol[1].orderId).toBe(2);
    expect(stub.calls[stub.calls.length - 1].params).toEqual({ symbol: 'BTCUSDT' });

    stub.enqueue(twoOrders);
    const withoutSymbol = await reads.openOrders();
    expect(withoutSymbol).toHaveLength(2);
    expect(stub.calls[stub.calls.length - 1].params).toEqual({});

    stub.enqueue({ orders: twoOrders });
    await expect(reads.openOrders()).rejects.toThrow(VenueError);

    stub.enqueue([
      {
        orderId: 1,
        clientOrderId: 'cid-1',
        symbol: 'BTCUSDT',
        status: 'NEW',
      },
      {
        orderId: 0,
        status: 'NEW',
      },
    ]);
    await expect(reads.openOrders()).rejects.toThrow(VenueError);
  });

  it('13. openAlgoOrders accepts an array or { orders }, and never reads an unknown shape as an empty list', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    const twoAlgoOrders = [
      {
        algoId: '101',
        clientAlgoId: 'caid-1',
        symbol: 'BTCUSDT',
        side: 'BUY',
        type: 'TAKE_PROFIT_MARKET',
        algoStatus: 'NEW',
        triggerPrice: '60000',
        quantity: '0.1',
        reduceOnly: 'true',
        closePosition: false,
        workingType: 'MARK_PRICE',
        actualOrderId: null,
      },
      {
        algoId: '102',
        clientAlgoId: 'caid-2',
        symbol: 'BTCUSDT',
        side: 'SELL',
        orderType: 'STOP_MARKET',
        algoStatus: 'TRIGGERED',
        triggerPrice: '45000',
        origQty: '0.5',
        reduceOnly: false,
        closePosition: 'true',
        workingType: 'CONTRACT_PRICE',
        actualOrderId: '5001',
      },
    ];

    stub.enqueue(twoAlgoOrders);
    const fromArray = await reads.openAlgoOrders('BTCUSDT');
    expect(fromArray).toHaveLength(2);
    expect(fromArray[0].type).toBe('TAKE_PROFIT_MARKET');
    expect(fromArray[0].quantity).toBe(0.1);
    expect(fromArray[0].reduceOnly).toBe(true);
    expect(fromArray[0].actualOrderId).toBeNull();

    expect(fromArray[1].type).toBe('STOP_MARKET');
    expect(fromArray[1].quantity).toBe(0.5);
    expect(fromArray[1].closePosition).toBe(true);
    expect(fromArray[1].actualOrderId).toBe(5001);

    stub.enqueue({ orders: twoAlgoOrders });
    const fromObj = await reads.openAlgoOrders();
    expect(fromObj).toEqual(fromArray);

    stub.enqueue({});
    await expect(reads.openAlgoOrders()).rejects.toThrow(VenueError);

    stub.enqueue(null);
    await expect(reads.openAlgoOrders()).rejects.toThrow(VenueError);

    stub.enqueue('some string');
    await expect(reads.openAlgoOrders()).rejects.toThrow(VenueError);

    stub.enqueue({ orders: null });
    await expect(reads.openAlgoOrders()).rejects.toThrow(VenueError);

    const parsedTypeFallback = parseVenueAlgoOrder({
      algoId: 1,
      symbol: 'BTCUSDT',
      orderType: 'STOP_MARKET',
    });
    expect(parsedTypeFallback.type).toBe('STOP_MARKET');

    const parsedQtyFallback = parseVenueAlgoOrder({
      algoId: 1,
      symbol: 'BTCUSDT',
      origQty: '0.5',
    });
    expect(parsedQtyFallback.quantity).toBe(0.5);

    expect(() =>
      parseVenueAlgoOrder({
        algoId: 0,
        symbol: 'BTCUSDT',
      })
    ).toThrow(VenueError);

    expect(() =>
      parseVenueAlgoOrder({
        algoId: 1,
      })
    ).toThrow(VenueError);
  });

  it('14. algoOrderByClientId gives null for HTTP 400 with a code in ALGO_NOT_FOUND_CODES ONLY, and refuses another order\'s answer', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    expect(ALGO_NOT_FOUND_CODES).toEqual([-2013]);

    stub.enqueueError(venueErr(-2013, 400));
    const notFound = await reads.algoOrderByClientId('my-algo-id');
    expect(notFound).toBeNull();

    stub.enqueueError(venueErr(-2011, 400));
    await expect(reads.algoOrderByClientId('my-algo-id')).rejects.toThrow(VenueError);

    stub.enqueueError(venueErr(-2013, 500));
    await expect(reads.algoOrderByClientId('my-algo-id')).rejects.toThrow(VenueError);

    stub.enqueueError(venueErr(null, 400));
    await expect(reads.algoOrderByClientId('my-algo-id')).rejects.toThrow(VenueError);

    stub.enqueue({
      algoId: 1,
      clientAlgoId: 'different-algo-id',
      symbol: 'BTCUSDT',
    });
    await expect(reads.algoOrderByClientId('my-algo-id')).rejects.toThrow(VenueError);

    const callsBefore = stub.calls.length;
    await expect(reads.algoOrderByClientId('invalid id with spaces')).rejects.toThrow(RangeError);
    expect(stub.calls.length).toBe(callsBefore);
  });

  it('15. actualOrderId is null until the algo order triggered', () => {
    const base = { algoId: 1, symbol: 'BTCUSDT' };

    expect(parseVenueAlgoOrder({ ...base }).actualOrderId).toBeNull();
    expect(parseVenueAlgoOrder({ ...base, actualOrderId: null }).actualOrderId).toBeNull();
    expect(parseVenueAlgoOrder({ ...base, actualOrderId: '' }).actualOrderId).toBeNull();
    expect(parseVenueAlgoOrder({ ...base, actualOrderId: 0 }).actualOrderId).toBeNull();
    expect(parseVenueAlgoOrder({ ...base, actualOrderId: '0' }).actualOrderId).toBeNull();

    expect(parseVenueAlgoOrder({ ...base, actualOrderId: 123 }).actualOrderId).toBe(123);
    expect(parseVenueAlgoOrder({ ...base, actualOrderId: '123' }).actualOrderId).toBe(123);

    expect(() => parseVenueAlgoOrder({ ...base, actualOrderId: 'abc' })).toThrow(VenueError);
    expect(() => parseVenueAlgoOrder({ ...base, actualOrderId: -1 })).toThrow(VenueError);
    expect(() => parseVenueAlgoOrder({ ...base, actualOrderId: 1.5 })).toThrow(VenueError);
  });

  it('16. userTrades passes only the given filters and refuses an unusable fill', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue([]);
    await reads.userTrades({ symbol: 'X', orderId: 7 });
    expect(stub.calls[stub.calls.length - 1].params).toEqual({
      symbol: 'X',
      orderId: 7,
      limit: 1000,
    });

    stub.enqueue([]);
    await reads.userTrades({ symbol: 'Y', startTime: 1, endTime: 2 });
    expect(stub.calls[stub.calls.length - 1].params).toEqual({
      symbol: 'Y',
      startTime: 1,
      endTime: 2,
      limit: 1000,
    });
    expect(stub.calls[stub.calls.length - 1].params).not.toHaveProperty('orderId');

    stub.enqueue([
      {
        id: 11,
        orderId: 22,
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: '50000.5',
        qty: '0.1',
        realizedPnl: '12.34',
        commission: '0.05',
        commissionAsset: 'USDT',
        time: 1700000000000,
      },
    ]);
    const fills = await reads.userTrades({ symbol: 'BTCUSDT' });
    expect(fills).toEqual([
      {
        id: 11,
        orderId: 22,
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: 50000.5,
        qty: 0.1,
        realizedPnl: 12.34,
        commission: 0.05,
        commissionAsset: 'USDT',
        time: 1700000000000,
      },
    ]);

    stub.enqueue([
      {
        id: 11,
        orderId: 22,
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: '50000.5',
        qty: '0.1',
        realizedPnl: '12.34',
        commission: '',
        commissionAsset: 'USDT',
        time: 1700000000000,
      },
    ]);
    await expect(reads.userTrades({ symbol: 'BTCUSDT' })).rejects.toThrow(VenueError);

    stub.enqueue([
      {
        id: 11,
        orderId: 22,
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: '50000.5',
        qty: '0.1',
        realizedPnl: null,
        commission: '0.05',
        commissionAsset: 'USDT',
        time: 1700000000000,
      },
    ]);
    await expect(reads.userTrades({ symbol: 'BTCUSDT' })).rejects.toThrow(VenueError);

    stub.enqueue([
      {
        id: 11,
        orderId: 22,
        symbol: 'BTCUSDT',
        side: 'BUY',
        price: '50000.5',
        qty: 'x',
        realizedPnl: '12.34',
        commission: '0.05',
        commissionAsset: 'USDT',
        time: 1700000000000,
      },
    ]);
    await expect(reads.userTrades({ symbol: 'BTCUSDT' })).rejects.toThrow(VenueError);

    stub.enqueue({ id: 11 });
    await expect(reads.userTrades({ symbol: 'BTCUSDT' })).rejects.toThrow(VenueError);
  });

  it('17. fundingIncome asks for FUNDING_FEE only and refuses any other income type in the answer', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue([
      {
        symbol: 'BTCUSDT',
        income: '-0.0123',
        asset: 'USDT',
        time: 1000,
        tranId: '12345',
        incomeType: 'FUNDING_FEE',
      },
      {
        symbol: 'BTCUSDT',
        income: '0.0456',
        asset: 'USDT',
        time: 2000,
        tranId: '12346',
      },
    ]);

    const res = await reads.fundingIncome({ symbol: 'BTCUSDT', startTime: 100, endTime: 200 });
    expect(stub.calls[stub.calls.length - 1].params).toEqual({
      symbol: 'BTCUSDT',
      incomeType: 'FUNDING_FEE',
      startTime: 100,
      endTime: 200,
      limit: 1000,
    });
    expect(res).toEqual([
      {
        symbol: 'BTCUSDT',
        income: -0.0123,
        asset: 'USDT',
        time: 1000,
        tranId: '12345',
      },
      {
        symbol: 'BTCUSDT',
        income: 0.0456,
        asset: 'USDT',
        time: 2000,
        tranId: '12346',
      },
    ]);

    stub.enqueue([
      {
        symbol: 'BTCUSDT',
        income: '0.01',
        asset: 'USDT',
        time: 1000,
        tranId: '12345',
        incomeType: 'COMMISSION',
      },
    ]);
    await expect(
      reads.fundingIncome({ symbol: 'BTCUSDT', startTime: 100, endTime: 200 })
    ).rejects.toThrow(VenueError);

    stub.enqueue([
      {
        symbol: 'BTCUSDT',
        income: '',
        asset: 'USDT',
        time: 1000,
        tranId: '12345',
      },
    ]);
    await expect(
      reads.fundingIncome({ symbol: 'BTCUSDT', startTime: 100, endTime: 200 })
    ).rejects.toThrow(VenueError);
  });

  it('18. forceOrders parses liquidation rows and refuses an unusable one', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    stub.enqueue([
      {
        orderId: 99,
        symbol: 'BTCUSDT',
        status: 'FILLED',
        side: 'SELL',
        executedQty: '0.5',
        time: 1000,
        autoCloseType: 'LIQUIDATION',
      },
    ]);
    const forces = await reads.forceOrders({ symbol: 'BTCUSDT', startTime: 500 });
    expect(stub.calls[stub.calls.length - 1].params).toEqual({
      symbol: 'BTCUSDT',
      startTime: 500,
      limit: 100,
    });
    expect(forces).toEqual([
      {
        orderId: 99,
        symbol: 'BTCUSDT',
        status: 'FILLED',
        side: 'SELL',
        executedQty: 0.5,
        avgPrice: 0,
        time: 1000,
        autoCloseType: 'LIQUIDATION',
      },
    ]);

    stub.enqueue([
      {
        orderId: 99,
        symbol: 'BTCUSDT',
        status: 'FILLED',
        side: 'SELL',
        executedQty: '',
        time: 1000,
        autoCloseType: 'LIQUIDATION',
      },
    ]);
    await expect(reads.forceOrders({ symbol: 'BTCUSDT', startTime: 500 })).rejects.toThrow(
      VenueError
    );

    stub.enqueue({ orderId: 99 });
    await expect(reads.forceOrders({ symbol: 'BTCUSDT', startTime: 500 })).rejects.toThrow(
      VenueError
    );
  });

  it('19. an unreadable answer is a VenueError with status 200 and code null', async () => {
    const stub = createStubRequester();
    const reads = new VenueReads(stub);

    // Method 1: account
    stub.enqueue('bad-body');
    let err1: unknown;
    try {
      await reads.account();
    } catch (e) {
      err1 = e;
    }
    expect(err1).toBeInstanceOf(VenueError);
    expect((err1 as VenueError).status).toBe(200);
    expect((err1 as VenueError).code).toBeNull();

    // Method 2: bookTicker
    stub.enqueue({ bidPrice: 'invalid' });
    let err2: unknown;
    try {
      await reads.bookTicker('BTCUSDT');
    } catch (e) {
      err2 = e;
    }
    expect(err2).toBeInstanceOf(VenueError);
    expect((err2 as VenueError).status).toBe(200);
    expect((err2 as VenueError).code).toBeNull();

    // Method 3: usdtBalance
    stub.enqueue([]);
    let err3: unknown;
    try {
      await reads.usdtBalance();
    } catch (e) {
      err3 = e;
    }
    expect(err3).toBeInstanceOf(VenueError);
    expect((err3 as VenueError).status).toBe(200);
    expect((err3 as VenueError).code).toBeNull();
  });

  it('20. the venue of the requester is exposed and errors of the requester propagate unchanged', async () => {
    const stub = createStubRequester('live');
    const reads = new VenueReads(stub);

    expect(reads.venue).toBe('live');

    const thrown = new Error('custom transport error');

    stub.enqueueError(thrown);
    await expect(reads.account()).rejects.toBe(thrown);

    stub.enqueueError(thrown);
    await expect(reads.openPositions()).rejects.toBe(thrown);

    stub.enqueueError(thrown);
    await expect(reads.usdtBalance()).rejects.toBe(thrown);
  });

  it('21. review additions: a positions row that is not an object, and a single bracket object of another symbol, are unreadable', async () => {
    const stub = createStubRequester('demo');
    const reads = new VenueReads(stub);

    // One row that is not an object makes the whole answer unreadable: it is never skipped, because
    // a skipped row could be the one that holds a position.
    for (const badRow of [null, 'BTCUSDT', 7, ['BTCUSDT']]) {
      stub.enqueue([{ symbol: 'ETHUSDT', positionAmt: '1', entryPrice: '3000' }, badRow]);
      await expect(reads.openPositions()).rejects.toMatchObject({ name: 'VenueError', status: 200, code: null });
    }

    // The single-object form of the bracket answer must be the symbol asked for.
    stub.enqueue({
      symbol: 'ETHUSDT',
      brackets: [{ bracket: 1, initialLeverage: 125, notionalFloor: 0, notionalCap: 50000, maintMarginRatio: 0.004, cum: 0 }],
    });
    await expect(reads.leverageBrackets('BTCUSDT')).rejects.toMatchObject({ name: 'VenueError', status: 200, code: null });

    // A position row and an algo row without a symbol are unreadable too.
    stub.enqueue([{ symbol: '', positionAmt: '1', entryPrice: '3000' }]);
    await expect(reads.openPositions()).rejects.toMatchObject({ status: 200, code: null });
    expect(() => parseVenueAlgoOrder({ algoId: 5, symbol: '' })).toThrow(VenueError);
    expect(() => parseVenueAlgoOrder({ algoId: 5 })).toThrow(VenueError);
  });

  // ---- Review of 2026-11-21 (Opus). ----

  const goodOrder = {
    orderId: 3,
    clientOrderId: 'abc',
    symbol: 'BTCUSDT',
    status: 'NEW',
    side: 'BUY',
    type: 'MARKET',
    origQty: '0.5',
    executedQty: '0',
  };
  const unreadable = { name: 'VenueError', status: 200, code: null };

  it('22. review: an order without its side, type or a quantity is unreadable, never "nothing filled"', async () => {
    expect(parseVenueOrder(goodOrder)).toMatchObject({ side: 'BUY', type: 'MARKET', origQty: 0.5, executedQty: 0, avgPrice: 0 });
    for (const missing of ['side', 'type', 'origQty', 'executedQty']) {
      const row: Record<string, unknown> = { ...goodOrder };
      delete row[missing];
      expect(() => parseVenueOrder(row)).toThrow(VenueError);
      expect(() => parseVenueOrder({ ...goodOrder, [missing]: null })).toThrow(VenueError);
      expect(() => parseVenueOrder({ ...goodOrder, [missing]: '' })).toThrow(VenueError);
    }
    // Through the method too: the probe case of the review.
    const stub = createStubRequester('demo');
    const reads = new VenueReads(stub);
    stub.enqueue({ orderId: 3, status: 'NEW', clientOrderId: 'abc', symbol: 'BTCUSDT' });
    await expect(reads.orderByClientId('BTCUSDT', 'abc')).rejects.toMatchObject(unreadable);
    // The average price and the update time may be absent (the answer of a market order has no price).
    expect(parseVenueOrder({ ...goodOrder, avgPrice: null, updateTime: undefined })).toMatchObject({ avgPrice: 0, updateTime: 0 });
    expect(() => parseVenueOrder({ ...goodOrder, avgPrice: 'abc' })).toThrow(VenueError);
  });

  it('23. review: only a number or a plain decimal string is a number', async () => {
    const stub = createStubRequester('demo');
    const reads = new VenueReads(stub);
    const position = { symbol: 'BTCUSDT', positionAmt: '0.5', entryPrice: '97000.1' };

    // Values Number() would accept and a venue never writes.
    for (const bad of [true, false, [5], ['5'], '0x10', '1e3', ' 5', '5 ', '+5', '.5', '5.', '1,5', 'NaN', 'Infinity', {}, NaN, Infinity]) {
      stub.enqueue([{ ...position, positionAmt: bad }]);
      await expect(reads.openPositions()).rejects.toMatchObject(unreadable);
      stub.enqueue([{ ...position, entryPrice: bad }]);
      await expect(reads.openPositions()).rejects.toMatchObject(unreadable);
      // Optional fields too: present and unreadable is not 0.
      for (const field of ['liquidationPrice', 'markPrice', 'isolatedMargin', 'isolatedWallet', 'notional', 'unRealizedProfit']) {
        stub.enqueue([{ ...position, [field]: bad }]);
        await expect(reads.openPositions()).rejects.toMatchObject(unreadable);
      }
    }
    // What a venue does write.
    stub.enqueue([{ ...position, positionAmt: '-0.500', liquidationPrice: '91200.50', markPrice: 97010, notional: '' }]);
    expect(await reads.openPositions()).toEqual([
      {
        symbol: 'BTCUSDT',
        positionSide: 'BOTH',
        positionAmt: -0.5,
        entryPrice: 97000.1,
        markPrice: 97010,
        liquidationPrice: 91200.5,
        isolatedMargin: 0,
        isolatedWallet: 0,
        unrealizedProfit: 0,
        notional: 0,
      },
    ]);

    // The same rule for the account, a bracket and a quote.
    stub.enqueue({ canTrade: true, feeTier: 0, totalWalletBalance: '100', totalMarginBalance: '100', availableBalance: '0x64' });
    await expect(reads.account()).rejects.toMatchObject(unreadable);
    stub.enqueue([{ symbol: 'BTCUSDT', brackets: [{ bracket: 1, initialLeverage: [125], notionalFloor: 0, notionalCap: 50000, maintMarginRatio: 0.004 }] }]);
    await expect(reads.leverageBrackets('BTCUSDT')).rejects.toMatchObject(unreadable);
    stub.enqueue({ bidPrice: true, askPrice: '101' });
    await expect(reads.bookTicker('BTCUSDT')).rejects.toMatchObject(unreadable);
    stub.enqueue({ bidPrice: '100', askPrice: '101', time: 'soon' });
    await expect(reads.bookTicker('BTCUSDT')).rejects.toMatchObject(unreadable);
  });

  it('24. review: a notional cap that cannot be read is not "no cap"', async () => {
    expect(parseNotionalCap('250000')).toBe(250000);
    expect(parseNotionalCap(250000)).toBe(250000);
    expect(parseNotionalCap(undefined)).toBeNull();
    expect(parseNotionalCap(null)).toBeNull();
    expect(parseNotionalCap('')).toBeNull();
    expect(parseNotionalCap('INF')).toBeNull();
    expect(parseNotionalCap('inf')).toBeNull();
    for (const bad of ['abc', '1e6', true, [250000], {}, NaN]) {
      expect(() => parseNotionalCap(bad)).toThrow(VenueError);
    }
    const stub = createStubRequester('demo');
    const reads = new VenueReads(stub);
    stub.enqueue([{ symbol: 'BTCUSDT', marginType: 'ISOLATED', leverage: 30, maxNotionalValue: 'lots' }]);
    await expect(reads.symbolConfig('BTCUSDT')).rejects.toMatchObject(unreadable);
    stub.enqueue([{ symbol: 'BTCUSDT', marginType: 'ISOLATED', leverage: 30, maxNotionalValue: 'INF' }]);
    expect(await reads.symbolConfig('BTCUSDT')).toEqual({
      symbol: 'BTCUSDT',
      marginType: 'ISOLATED',
      leverage: 30,
      maxNotionalValue: null,
    });
  });

  it('25. review: a full page of fills, funding or forced orders may be cut off and is refused, and so is a row of another symbol', async () => {
    const stub = createStubRequester('demo');
    const reads = new VenueReads(stub);
    expect([USER_TRADES_LIMIT, INCOME_LIMIT, FORCE_ORDERS_LIMIT]).toEqual([1000, 1000, 100]);

    const fill = { id: 1, orderId: 2, symbol: 'BTCUSDT', side: 'BUY', price: '1', qty: '1', realizedPnl: '0', commission: '0', commissionAsset: 'USDT', time: 1 };
    stub.enqueue(Array.from({ length: 1000 }, () => fill));
    await expect(reads.userTrades({ symbol: 'BTCUSDT' })).rejects.toMatchObject(unreadable);
    stub.enqueue(Array.from({ length: 999 }, () => fill));
    expect(await reads.userTrades({ symbol: 'BTCUSDT' })).toHaveLength(999);
    stub.enqueue([fill, { ...fill, symbol: 'ETHUSDT' }]);
    await expect(reads.userTrades({ symbol: 'BTCUSDT' })).rejects.toMatchObject(unreadable);

    const pay = { symbol: 'BTCUSDT', incomeType: 'FUNDING_FEE', income: '-0.01', asset: 'USDT', time: 1, tranId: 9 };
    stub.enqueue(Array.from({ length: 1000 }, () => pay));
    await expect(reads.fundingIncome({ symbol: 'BTCUSDT', startTime: 1, endTime: 2 })).rejects.toMatchObject(unreadable);
    stub.enqueue([pay, { ...pay, symbol: 'ETHUSDT' }]);
    await expect(reads.fundingIncome({ symbol: 'BTCUSDT', startTime: 1, endTime: 2 })).rejects.toMatchObject(unreadable);
    stub.enqueue([pay]);
    expect(await reads.fundingIncome({ symbol: 'BTCUSDT', startTime: 1, endTime: 2 })).toHaveLength(1);

    const forced = { orderId: 5, symbol: 'BTCUSDT', status: 'FILLED', side: 'SELL', executedQty: '0.5', avgPrice: '90000', time: 1, autoCloseType: 'LIQUIDATION' };
    stub.enqueue(Array.from({ length: 100 }, () => forced));
    await expect(reads.forceOrders({ symbol: 'BTCUSDT', startTime: 1 })).rejects.toMatchObject(unreadable);
    stub.enqueue([{ ...forced, symbol: 'ETHUSDT' }]);
    await expect(reads.forceOrders({ symbol: 'BTCUSDT', startTime: 1 })).rejects.toMatchObject(unreadable);
    stub.enqueue([{ ...forced, avgPrice: 'x' }]);
    await expect(reads.forceOrders({ symbol: 'BTCUSDT', startTime: 1 })).rejects.toMatchObject(unreadable);
    stub.enqueue([forced]);
    expect(await reads.forceOrders({ symbol: 'BTCUSDT', startTime: 1 })).toHaveLength(1);

    // The limits asked of the venue are the constants.
    const limits = stub.calls.map((c) => c.params?.limit);
    expect(limits.slice(0, 3)).toEqual([1000, 1000, 1000]);
    expect(limits).toContain(100);
  });

  it('26. review: the not-found code lists are frozen, and an algo order with an unreadable trigger or quantity is unreadable', () => {
    expect(Object.isFrozen(ORDER_NOT_FOUND_CODES)).toBe(true);
    expect(Object.isFrozen(ALGO_NOT_FOUND_CODES)).toBe(true);
    expect(() => (ORDER_NOT_FOUND_CODES as number[]).push(-1021)).toThrow(TypeError);
    expect(() => (ALGO_NOT_FOUND_CODES as number[]).push(-1021)).toThrow(TypeError);

    const algo = { algoId: 7, symbol: 'BTCUSDT', clientAlgoId: 'ls0-x', side: 'SELL', type: 'STOP_MARKET' };
    expect(parseVenueAlgoOrder({ ...algo, triggerPrice: '98.5', quantity: '2.8' })).toMatchObject({ triggerPrice: 98.5, quantity: 2.8 });
    expect(parseVenueAlgoOrder(algo)).toMatchObject({ triggerPrice: 0, quantity: 0 });
    for (const bad of [true, [98], '0x62', '9.8e1', 'abc']) {
      expect(() => parseVenueAlgoOrder({ ...algo, triggerPrice: bad })).toThrow(VenueError);
      expect(() => parseVenueAlgoOrder({ ...algo, quantity: bad })).toThrow(VenueError);
      expect(() => parseVenueAlgoOrder({ ...algo, origQty: bad })).toThrow(VenueError);
    }
  });

  it('27. probe of 2026-11-21: the rows the demo venue really gave are read', async () => {
    const stub = createStubRequester('demo');
    const reads = new VenueReads(stub);
    const resting = {
      algoId: 1000000296245676,
      clientAlgoId: 'lp-stop-1795245373350',
      algoType: 'CONDITIONAL',
      orderType: 'STOP_MARKET',
      symbol: 'XRPUSDT',
      side: 'SELL',
      positionSide: 'BOTH',
      timeInForce: 'GTC',
      quantity: '8.9',
      algoStatus: 'NEW',
      actualOrderId: '',
      actualQty: '0.0',
      triggerPrice: '0.8695',
      price: '0.0',
      icebergQuantity: null,
      workingType: 'CONTRACT_PRICE',
      closePosition: false,
      priceProtect: false,
      reduceOnly: true,
      triggerTime: 0,
    };
    stub.enqueue([resting]);
    expect(await reads.openAlgoOrders('XRPUSDT')).toEqual([
      {
        algoId: 1000000296245676,
        clientAlgoId: 'lp-stop-1795245373350',
        symbol: 'XRPUSDT',
        side: 'SELL',
        type: 'STOP_MARKET',
        algoStatus: 'NEW',
        triggerPrice: 0.8695,
        quantity: 8.9,
        reduceOnly: true,
        closePosition: false,
        workingType: 'CONTRACT_PRICE',
        actualOrderId: null,
      },
    ]);
    stub.enqueue({ ...resting, algoStatus: 'CANCELED' });
    expect(await reads.algoOrderByClientId('lp-stop-1795245373350')).toMatchObject({ algoStatus: 'CANCELED', actualOrderId: null });

    // An unknown order and an unknown conditional order both answer 400 with -2013.
    stub.enqueueError(venueErr(-2013, 400, 'Order does not exist.'));
    expect(await reads.algoOrderByClientId('lp-none-1')).toBeNull();
    stub.enqueueError(venueErr(-2013, 400, 'Order does not exist.'));
    expect(await reads.orderByClientId('XRPUSDT', 'lp-none-1')).toBeNull();

    // A held position, and a symbol configuration as a new demo account starts (cross margin at 20x).
    stub.enqueue([
      {
        symbol: 'XRPUSDT',
        positionSide: 'BOTH',
        positionAmt: '8.9',
        entryPrice: '0.8974',
        markPrice: '0.89607217',
        unRealizedProfit: '-0.01181768',
        liquidationPrice: '0.7205539',
        isolatedMargin: '1.59417726',
        notional: '7.97504231',
        isolatedWallet: '1.60599494',
      },
    ]);
    expect(await reads.openPositions()).toEqual([
      {
        symbol: 'XRPUSDT',
        positionSide: 'BOTH',
        positionAmt: 8.9,
        entryPrice: 0.8974,
        markPrice: 0.89607217,
        liquidationPrice: 0.7205539,
        isolatedMargin: 1.59417726,
        isolatedWallet: 1.60599494,
        unrealizedProfit: -0.01181768,
        notional: 7.97504231,
      },
    ]);
    stub.enqueue([{ symbol: 'XRPUSDT', marginType: 'CROSSED', isAutoAddMargin: false, leverage: 20, maxNotionalValue: '500000' }]);
    expect(await reads.symbolConfig('XRPUSDT')).toEqual({ symbol: 'XRPUSDT', marginType: 'CROSSED', leverage: 20, maxNotionalValue: 500000 });
  });

  it('28. probe of 2026-11-21: a stop that triggered reads FINISHED and names the order it created', async () => {
    const stub = createStubRequester('demo');
    const reads = new VenueReads(stub);
    stub.enqueue({
      algoId: 1000000296251561,
      clientAlgoId: 'lp-near-1795245749537',
      algoType: 'CONDITIONAL',
      orderType: 'STOP_MARKET',
      symbol: 'XRPUSDT',
      side: 'SELL',
      positionSide: 'BOTH',
      quantity: '8.9',
      algoStatus: 'FINISHED',
      actualOrderId: '3547379184',
      actualPrice: '0.89860',
      actualQty: '8.9',
      actualType: 'MARKET',
      triggerPrice: '0.8986',
      workingType: 'CONTRACT_PRICE',
      closePosition: false,
      priceProtect: false,
      reduceOnly: true,
      triggerTime: 1795245996516,
    });
    expect(await reads.algoOrderByClientId('lp-near-1795245749537')).toEqual({
      algoId: 1000000296251561,
      clientAlgoId: 'lp-near-1795245749537',
      symbol: 'XRPUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'FINISHED',
      triggerPrice: 0.8986,
      quantity: 8.9,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: 3547379184,
    });
    // The fill of the order the stop created.
    stub.enqueue([
      {
        symbol: 'XRPUSDT',
        id: 189231631,
        orderId: 3547379184,
        side: 'SELL',
        price: '0.8986',
        qty: '8.9',
        realizedPnl: '0.00178000',
        commission: '0.00319901',
        commissionAsset: 'USDT',
        time: 1795245996531,
      },
    ]);
    expect(await reads.userTrades({ symbol: 'XRPUSDT', orderId: 3547379184 })).toEqual([
      {
        id: 189231631,
        orderId: 3547379184,
        symbol: 'XRPUSDT',
        side: 'SELL',
        price: 0.8986,
        qty: 8.9,
        realizedPnl: 0.00178,
        commission: 0.00319901,
        commissionAsset: 'USDT',
        time: 1795245996531,
      },
    ]);
  });
});
