// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { VenueError } from './binance-venue-core';
import type { VenueRequester } from './binance-venue-reads';
import {
  MAX_VENUE_LEVERAGE,
  VENUE_SYMBOL_PATTERN,
  VenueWrites,
} from './binance-venue-writes';

interface RecordedCall {
  method: 'GET' | 'POST' | 'DELETE';
  path: string;
  params?: Record<string, unknown>;
  options?: { signed?: boolean; write?: boolean };
}

type StubResponse = { type: 'resolve'; body: unknown } | { type: 'reject'; error: unknown };

function createStubRequester(venue: 'demo' | 'live' = 'live') {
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

describe('binance-venue-writes', () => {
  it('1. every method is a write: each request carries write true, and each method makes exactly one request', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    stub.enqueue({ leverage: 30, symbol: 'BTCUSDT' });
    await writes.setLeverage('BTCUSDT', 30);
    expect(stub.calls.length).toBe(1);
    expect(stub.calls[0].options?.write).toBe(true);

    stub.enqueue({ code: 200, msg: 'success' });
    await writes.setIsolatedMargin('BTCUSDT');
    expect(stub.calls.length).toBe(2);
    expect(stub.calls[1].options?.write).toBe(true);

    stub.enqueue({
      orderId: 101,
      clientOrderId: 'c1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'MARKET',
      origQty: '1',
      executedQty: '1',
      reduceOnly: false,
    });
    await writes.marketOrder({
      symbol: 'BTCUSDT',
      side: 'BUY',
      quantity: 1,
      reduceOnly: false,
      clientOrderId: 'c1',
    });
    expect(stub.calls.length).toBe(3);
    expect(stub.calls[2].options?.write).toBe(true);

    stub.enqueue({ algoId: 201, clientAlgoId: 'a1' });
    await writes.stopMarketOrder({
      symbol: 'BTCUSDT',
      side: 'SELL',
      triggerPrice: 50000,
      quantity: 1,
      clientAlgoId: 'a1',
    });
    expect(stub.calls.length).toBe(4);
    expect(stub.calls[3].options?.write).toBe(true);

    stub.enqueue({ algoId: 201, code: '200', msg: 'success' });
    await writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 201 });
    expect(stub.calls.length).toBe(5);
    expect(stub.calls[4].options?.write).toBe(true);

    stub.enqueue({ code: 200, msg: 'success' });
    await writes.cancelAllOpenOrders('BTCUSDT');
    expect(stub.calls.length).toBe(6);
    expect(stub.calls[5].options?.write).toBe(true);
  });

  it("2. setLeverage sends POST /fapi/v1/leverage and returns the venue's leverage and notional cap", async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    stub.enqueue({ leverage: 30, maxNotionalValue: '300000', symbol: 'BTCUSDT' });
    const res1 = await writes.setLeverage('BTCUSDT', 30);
    expect(stub.calls[0].method).toBe('POST');
    expect(stub.calls[0].path).toBe('/fapi/v1/leverage');
    expect(stub.calls[0].params).toEqual({ symbol: 'BTCUSDT', leverage: 30 });
    expect(res1).toEqual({ leverage: 30, maxNotionalValue: 300000 });

    stub.enqueue({ leverage: 30, symbol: 'BTCUSDT' });
    const resAbsent = await writes.setLeverage('BTCUSDT', 30);
    expect(resAbsent).toEqual({ leverage: 30, maxNotionalValue: null });

    stub.enqueue({ leverage: 30, maxNotionalValue: '', symbol: 'BTCUSDT' });
    const resEmpty = await writes.setLeverage('BTCUSDT', 30);
    expect(resEmpty).toEqual({ leverage: 30, maxNotionalValue: null });

    stub.enqueue({ leverage: 30, maxNotionalValue: 'INF', symbol: 'BTCUSDT' });
    const resInf = await writes.setLeverage('BTCUSDT', 30);
    expect(resInf).toEqual({ leverage: 30, maxNotionalValue: null });

    stub.enqueue({ leverage: '30', symbol: 'BTCUSDT' });
    const resString = await writes.setLeverage('BTCUSDT', 30);
    expect(resString).toEqual({ leverage: 30, maxNotionalValue: null });
  });

  it('3. setLeverage refuses leverage above 30, below 1 and not whole, with no request', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    const badLeverages = [31, 100, 125, 0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, '30' as never];
    for (const bad of badLeverages) {
      await expect(writes.setLeverage('BTCUSDT', bad)).rejects.toThrow(RangeError);
    }
    expect(stub.calls.length).toBe(0);

    stub.enqueue({ leverage: 1, symbol: 'BTCUSDT' });
    await writes.setLeverage('BTCUSDT', 1);
    stub.enqueue({ leverage: 30, symbol: 'BTCUSDT' });
    await writes.setLeverage('BTCUSDT', 30);

    expect(stub.calls.length).toBe(2);
    expect(stub.calls[0].params).toEqual({ symbol: 'BTCUSDT', leverage: 1 });
    expect(stub.calls[1].params).toEqual({ symbol: 'BTCUSDT', leverage: 30 });
  });

  it('4. setLeverage: an answer that does not confirm the leverage asked is unreadable, never a success', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    const unreadableBodies = [
      { leverage: 20, symbol: 'BTCUSDT' },
      { leverage: 30, symbol: 'ETHUSDT' },
      {},
      [],
      'ok',
      { leverage: '', symbol: 'BTCUSDT' },
    ];

    for (const body of unreadableBodies) {
      stub.enqueue(body);
      await expect(writes.setLeverage('BTCUSDT', 30)).rejects.toSatisfy((err: unknown) => {
        return err instanceof VenueError && err.status === 200 && err.code === null;
      });
    }
  });

  it('5. setIsolatedMargin sends ISOLATED only and reads -4046 on 400 as unchanged', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    stub.enqueue({ code: 200, msg: 'success' });
    const resSet = await writes.setIsolatedMargin('BTCUSDT');
    expect(resSet).toBe('set');
    expect(stub.calls[0].method).toBe('POST');
    expect(stub.calls[0].path).toBe('/fapi/v1/marginType');
    expect(stub.calls[0].params).toEqual({ symbol: 'BTCUSDT', marginType: 'ISOLATED' });

    stub.enqueueError(new VenueError('Margin is already isolated', 400, -4046));
    const resUnchanged = await writes.setIsolatedMargin('BTCUSDT');
    expect(resUnchanged).toBe('unchanged');

    const err500 = new VenueError('Internal server error', 500, -4046);
    stub.enqueueError(err500);
    await expect(writes.setIsolatedMargin('BTCUSDT')).rejects.toBe(err500);

    const err4168 = new VenueError('Not allowed', 400, -4168);
    stub.enqueueError(err4168);
    await expect(writes.setIsolatedMargin('BTCUSDT')).rejects.toBe(err4168);

    const errNull = new VenueError('Bad request', 400, null);
    stub.enqueueError(errNull);
    await expect(writes.setIsolatedMargin('BTCUSDT')).rejects.toBe(errNull);

    const plainErr = new Error('Network failure');
    stub.enqueueError(plainErr);
    await expect(writes.setIsolatedMargin('BTCUSDT')).rejects.toBe(plainErr);
  });

  it('6. marketOrder sends the seven keys in order with reduceOnly as a string, for an entry and for an exit', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    stub.enqueue({
      orderId: 12345,
      clientOrderId: 'entry-1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'MARKET',
      origQty: '0.5',
      executedQty: '0.5',
      reduceOnly: false,
    });
    const entryOrder = await writes.marketOrder({
      symbol: 'BTCUSDT',
      side: 'BUY',
      quantity: 0.5,
      reduceOnly: false,
      clientOrderId: 'entry-1',
    });

    expect(stub.calls[0].path).toBe('/fapi/v1/order');
    expect(stub.calls[0].method).toBe('POST');
    expect(Object.keys(stub.calls[0].params!)).toEqual([
      'symbol',
      'side',
      'type',
      'quantity',
      'newOrderRespType',
      'reduceOnly',
      'newClientOrderId',
    ]);
    expect(stub.calls[0].params!.reduceOnly).toBe('false');
    expect(stub.calls[0].params!.quantity).toBe(0.5);
    expect(typeof stub.calls[0].params!.quantity).toBe('number');

    expect(entryOrder.orderId).toBe(12345);
    expect(entryOrder.status).toBe('FILLED');
    expect(entryOrder.executedQty).toBe(0.5);

    stub.enqueue({
      orderId: 12346,
      clientOrderId: 'exit-1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'SELL',
      type: 'MARKET',
      origQty: '0.5',
      executedQty: '0.5',
      reduceOnly: true,
    });
    const exitOrder = await writes.marketOrder({
      symbol: 'BTCUSDT',
      side: 'SELL',
      quantity: 0.5,
      reduceOnly: true,
      clientOrderId: 'exit-1',
    });

    expect(stub.calls[1].params!.reduceOnly).toBe('true');
    // Every value of both requests, so a market order can never go out as another order type.
    expect(stub.calls[0].params).toEqual({
      symbol: 'BTCUSDT',
      side: 'BUY',
      type: 'MARKET',
      quantity: 0.5,
      newOrderRespType: 'RESULT',
      reduceOnly: 'false',
      newClientOrderId: 'entry-1',
    });
    expect(stub.calls[1].params).toEqual({
      symbol: 'BTCUSDT',
      side: 'SELL',
      type: 'MARKET',
      quantity: 0.5,
      newOrderRespType: 'RESULT',
      reduceOnly: 'true',
      newClientOrderId: 'exit-1',
    });
    expect(exitOrder.orderId).toBe(12346);
    expect(exitOrder.status).toBe('FILLED');
    expect(exitOrder.executedQty).toBe(0.5);
  });

  it('7. marketOrder refuses bad arguments with no request', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    const badQuantities = [0, -1, Number.NaN, Number.POSITIVE_INFINITY];
    for (const quantity of badQuantities) {
      await expect(
        writes.marketOrder({
          symbol: 'BTCUSDT',
          side: 'BUY',
          quantity,
          reduceOnly: false,
          clientOrderId: 'c1',
        })
      ).rejects.toThrow(RangeError);
    }

    const badSides = ['buy' as never, 'LONG' as never];
    for (const side of badSides) {
      await expect(
        writes.marketOrder({
          symbol: 'BTCUSDT',
          side,
          quantity: 1,
          reduceOnly: false,
          clientOrderId: 'c1',
        })
      ).rejects.toThrow(RangeError);
    }

    const badSymbols = ['btcusdt', 'BTC/USDT', '', 'A'.repeat(21)];
    for (const symbol of badSymbols) {
      await expect(
        writes.marketOrder({
          symbol,
          side: 'BUY',
          quantity: 1,
          reduceOnly: false,
          clientOrderId: 'c1',
        })
      ).rejects.toThrow(RangeError);
    }

    const badClientOrderIds = ['', 'a b', 'a'.repeat(37)];
    for (const clientOrderId of badClientOrderIds) {
      await expect(
        writes.marketOrder({
          symbol: 'BTCUSDT',
          side: 'BUY',
          quantity: 1,
          reduceOnly: false,
          clientOrderId,
        })
      ).rejects.toThrow(RangeError);
    }

    const badReduceOnly = [undefined as never, 'true' as never, 1 as never];
    for (const reduceOnly of badReduceOnly) {
      await expect(
        writes.marketOrder({
          symbol: 'BTCUSDT',
          side: 'BUY',
          quantity: 1,
          reduceOnly,
          clientOrderId: 'c1',
        })
      ).rejects.toThrow(RangeError);
    }

    expect(stub.calls.length).toBe(0);
  });

  it('8. marketOrder: an answer that is not this order is unreadable', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    const badBodies = [
      { orderId: 100, clientOrderId: 'other', symbol: 'BTCUSDT', status: 'NEW' },
      { orderId: 100, clientOrderId: 'c1', symbol: 'ETHUSDT', status: 'NEW' },
      { clientOrderId: 'c1', symbol: 'BTCUSDT', status: 'NEW' },
      { orderId: 100, clientOrderId: 'c1', symbol: 'BTCUSDT' },
      [],
    ];

    for (const body of badBodies) {
      stub.enqueue(body);
      await expect(
        writes.marketOrder({
          symbol: 'BTCUSDT',
          side: 'BUY',
          quantity: 1,
          reduceOnly: false,
          clientOrderId: 'c1',
        })
      ).rejects.toSatisfy((err: unknown) => {
        return err instanceof VenueError && err.status === 200 && err.code === null;
      });
    }

    const refusal = new VenueError('insufficient balance', 400, -2019);
    stub.enqueueError(refusal);
    await expect(
      writes.marketOrder({
        symbol: 'BTCUSDT',
        side: 'BUY',
        quantity: 1,
        reduceOnly: false,
        clientOrderId: 'c1',
      })
    ).rejects.toBe(refusal);
  });

  it('9. stopMarketOrder sends the nine keys in order, always reduce-only, on the algo endpoint', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    stub.enqueue({ algoId: 4711, clientAlgoId: 'ls1-abc' });
    const res1 = await writes.stopMarketOrder({
      symbol: 'BTCUSDT',
      side: 'SELL',
      triggerPrice: 48000,
      quantity: 0.1,
      clientAlgoId: 'ls1-abc',
    });

    expect(stub.calls[0].path).toBe('/fapi/v1/algoOrder');
    expect(stub.calls[0].method).toBe('POST');
    expect(Object.keys(stub.calls[0].params!)).toEqual([
      'algoType',
      'symbol',
      'side',
      'type',
      'triggerPrice',
      'quantity',
      'reduceOnly',
      'workingType',
      'clientAlgoId',
    ]);
    expect(stub.calls[0].params!.algoType).toBe('CONDITIONAL');
    expect(stub.calls[0].params!.type).toBe('STOP_MARKET');
    expect(stub.calls[0].params!.reduceOnly).toBe('true');
    expect(stub.calls[0].params!.workingType).toBe('CONTRACT_PRICE');
    expect('closePosition' in stub.calls[0].params!).toBe(false);
    expect('stopPrice' in stub.calls[0].params!).toBe(false);
    expect('price' in stub.calls[0].params!).toBe(false);

    expect(res1).toEqual({ algoId: 4711, clientAlgoId: 'ls1-abc' });
    // Every value of the request: the stop of a long is a SELL at the trigger for the quantity given.
    expect(stub.calls[0].params).toEqual({
      algoType: 'CONDITIONAL',
      symbol: 'BTCUSDT',
      side: 'SELL',
      type: 'STOP_MARKET',
      triggerPrice: 48000,
      quantity: 0.1,
      reduceOnly: 'true',
      workingType: 'CONTRACT_PRICE',
      clientAlgoId: 'ls1-abc',
    });

    stub.enqueue({ algoId: '4711', clientAlgoId: 'ls1-abc', symbol: 'BTCUSDT', side: 'SELL' });
    const res2 = await writes.stopMarketOrder({
      symbol: 'BTCUSDT',
      side: 'SELL',
      triggerPrice: 48000,
      quantity: 0.1,
      clientAlgoId: 'ls1-abc',
    });
    expect(res2).toEqual({ algoId: 4711, clientAlgoId: 'ls1-abc' });

    // The stop of a short is a BUY, and its numbers are passed on unchanged.
    stub.enqueue({ algoId: 4712, clientAlgoId: 'ls0-def' });
    await writes.stopMarketOrder({
      symbol: 'ETHUSDT',
      side: 'BUY',
      triggerPrice: 3050.5,
      quantity: 2,
      clientAlgoId: 'ls0-def',
    });
    expect(stub.calls[2].params).toEqual({
      algoType: 'CONDITIONAL',
      symbol: 'ETHUSDT',
      side: 'BUY',
      type: 'STOP_MARKET',
      triggerPrice: 3050.5,
      quantity: 2,
      reduceOnly: 'true',
      workingType: 'CONTRACT_PRICE',
      clientAlgoId: 'ls0-def',
    });
  });

  it('10. stopMarketOrder refuses bad arguments with no request, and an answer without a usable algo id or with another client id is unreadable', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    const badTriggerPrices = [0, Number.NaN];
    for (const triggerPrice of badTriggerPrices) {
      await expect(
        writes.stopMarketOrder({
          symbol: 'BTCUSDT',
          side: 'SELL',
          triggerPrice,
          quantity: 1,
          clientAlgoId: 'ls1-abc',
        })
      ).rejects.toThrow(RangeError);
    }

    await expect(
      writes.stopMarketOrder({
        symbol: 'BTCUSDT',
        side: 'SELL',
        triggerPrice: 48000,
        quantity: 0,
        clientAlgoId: 'ls1-abc',
      })
    ).rejects.toThrow(RangeError);

    await expect(
      writes.stopMarketOrder({
        symbol: 'BTCUSDT',
        side: 'sell' as never,
        triggerPrice: 48000,
        quantity: 1,
        clientAlgoId: 'ls1-abc',
      })
    ).rejects.toThrow(RangeError);

    await expect(
      writes.stopMarketOrder({
        symbol: 'BTCUSDT',
        side: 'SELL',
        triggerPrice: 48000,
        quantity: 1,
        clientAlgoId: 'bad id',
      })
    ).rejects.toThrow(RangeError);

    await expect(
      writes.stopMarketOrder({
        symbol: 'btcusdt',
        side: 'SELL',
        triggerPrice: 48000,
        quantity: 1,
        clientAlgoId: 'ls1-abc',
      })
    ).rejects.toThrow(RangeError);

    expect(stub.calls.length).toBe(0);

    const badBodies = [
      {},
      { algoId: 0 },
      { algoId: 'x' },
      { algoId: 1.5 },
      { algoId: 4711, clientAlgoId: 'other' },
      [],
    ];

    for (const body of badBodies) {
      stub.enqueue(body);
      await expect(
        writes.stopMarketOrder({
          symbol: 'BTCUSDT',
          side: 'SELL',
          triggerPrice: 48000,
          quantity: 1,
          clientAlgoId: 'ls1-abc',
        })
      ).rejects.toSatisfy((err: unknown) => {
        return err instanceof VenueError && err.status === 200 && err.code === null;
      });
    }

    const refusal = new VenueError('Order would immediately trigger', 400, -2021);
    stub.enqueueError(refusal);
    await expect(
      writes.stopMarketOrder({
        symbol: 'BTCUSDT',
        side: 'SELL',
        triggerPrice: 48000,
        quantity: 1,
        clientAlgoId: 'ls1-abc',
      })
    ).rejects.toBe(refusal);
  });

  it('11. cancelAlgoOrder sends DELETE /fapi/v1/algoOrder with the symbol and the algo id, and every error propagates', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    stub.enqueue({ code: '200', msg: 'success' });
    const res1 = await writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 4711 });
    expect(res1).toBeUndefined();
    expect(stub.calls[0].method).toBe('DELETE');
    expect(stub.calls[0].path).toBe('/fapi/v1/algoOrder');
    expect(stub.calls[0].params).toEqual({ symbol: 'BTCUSDT', algoId: 4711 });

    stub.enqueue({ algoId: 4711, clientAlgoId: 'ls1-abc', code: 200, msg: 'success' });
    const res2 = await writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 4711 });
    expect(res2).toBeUndefined();

    const badAlgoIds = [0, -1, 1.5, Number.NaN, '4711' as never];
    for (const algoId of badAlgoIds) {
      await expect(writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId })).rejects.toThrow(RangeError);
    }
    expect(stub.calls.length).toBe(2);

    const refusal = new VenueError('Unknown order sent', 400, -2011);
    stub.enqueueError(refusal);
    await expect(writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 4711 })).rejects.toBe(refusal);
  });

  it('12. cancelAllOpenOrders sends DELETE /fapi/v1/allOpenOrders with the symbol, and every error propagates', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);

    stub.enqueue({ code: 200, msg: 'The operation of cancel all open order is done.' });
    await writes.cancelAllOpenOrders('BTCUSDT');
    expect(stub.calls[0].method).toBe('DELETE');
    expect(stub.calls[0].path).toBe('/fapi/v1/allOpenOrders');
    expect(stub.calls[0].params).toEqual({ symbol: 'BTCUSDT' });

    await expect(writes.cancelAllOpenOrders('invalid-symbol')).rejects.toThrow(RangeError);
    expect(stub.calls.length).toBe(1);

    const refusal = new VenueError('Internal error', 500, null);
    stub.enqueueError(refusal);
    await expect(writes.cancelAllOpenOrders('BTCUSDT')).rejects.toBe(refusal);
  });

  it('13. the constants: leverage ceiling 30 and the symbol pattern', () => {
    expect(MAX_VENUE_LEVERAGE).toBe(30);

    expect(VENUE_SYMBOL_PATTERN.test('BTCUSDT')).toBe(true);
    expect(VENUE_SYMBOL_PATTERN.test('1000PEPEUSDT')).toBe(true);
    expect(VENUE_SYMBOL_PATTERN.test('BNBUSDT')).toBe(true);

    expect(VENUE_SYMBOL_PATTERN.test('btcusdt')).toBe(false);
    expect(VENUE_SYMBOL_PATTERN.test('BTC-USDT')).toBe(false);
    expect(VENUE_SYMBOL_PATTERN.test('B')).toBe(false);
    expect(VENUE_SYMBOL_PATTERN.test('')).toBe(false);
    expect(VENUE_SYMBOL_PATTERN.test('BTCUSDT ')).toBe(false);
    expect(VENUE_SYMBOL_PATTERN.test('BTCUSDT\n')).toBe(false);
  });

  it('14. the venue of the requester is exposed', () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);
    expect(writes.venue).toBe('live');
  });

  // ---- Review of 2026-11-21 (Opus). ----

  const unknownOutcome = { name: 'VenueError', status: 200, code: null };

  it('15. review: a 2xx answer that does not confirm a margin change or a cancel is an unknown outcome, never a success', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);
    const notConfirming = [
      {},
      { code: -1000, msg: 'An unknown error occured while processing the request.' },
      { code: -2011, msg: 'Unknown order sent.' },
      { code: '-4046', msg: 'No need to change margin type.' },
      { code: 201, msg: 'success' },
      { code: true, msg: 'success' },
      { code: [200] },
      { msg: 'success' },
      '<html>502 Bad Gateway</html>',
      '',
      null,
      [],
      [{ code: 200 }],
    ];
    for (const body of notConfirming) {
      stub.enqueue(body);
      await expect(writes.setIsolatedMargin('BTCUSDT')).rejects.toMatchObject(unknownOutcome);
      stub.enqueue(body);
      await expect(writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 4711 })).rejects.toMatchObject(unknownOutcome);
      stub.enqueue(body);
      await expect(writes.cancelAllOpenOrders('BTCUSDT')).rejects.toMatchObject(unknownOutcome);
    }
    // The venue's word of success, as a number and as a string.
    for (const code of [200, '200']) {
      stub.enqueue({ code, msg: 'success' });
      expect(await writes.setIsolatedMargin('BTCUSDT')).toBe('set');
      stub.enqueue({ code, msg: 'success' });
      await expect(writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 4711 })).resolves.toBeUndefined();
      stub.enqueue({ code, msg: 'done' });
      await expect(writes.cancelAllOpenOrders('BTCUSDT')).resolves.toBeUndefined();
    }
    // A cancel that names another algo order confirms nothing about this one.
    stub.enqueue({ algoId: 4712, code: 200, msg: 'success' });
    await expect(writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 4711 })).rejects.toMatchObject(unknownOutcome);
    stub.enqueue({ algoId: '4711', code: 200, msg: 'success' });
    await expect(writes.cancelAlgoOrder({ symbol: 'BTCUSDT', algoId: 4711 })).resolves.toBeUndefined();
  });

  it('16. review: a market order answer must echo the order that was sent', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);
    const sent = { symbol: 'BTCUSDT', side: 'BUY' as const, quantity: 1, reduceOnly: false, clientOrderId: 'c1' };
    const echo = {
      orderId: 9,
      clientOrderId: 'c1',
      symbol: 'BTCUSDT',
      status: 'FILLED',
      side: 'BUY',
      type: 'MARKET',
      origQty: '1',
      executedQty: '1',
      reduceOnly: false,
    };
    stub.enqueue(echo);
    expect(await writes.marketOrder(sent)).toMatchObject({ orderId: 9, executedQty: 1 });

    for (const patch of [
      { side: 'SELL' },
      { origQty: '5' },
      { origQty: '1.000001' },
      { type: 'LIMIT' },
      { reduceOnly: true },
      { side: undefined },
      { type: undefined },
      { origQty: undefined },
      { executedQty: undefined },
    ]) {
      stub.enqueue({ ...echo, ...patch });
      await expect(writes.marketOrder(sent)).rejects.toMatchObject(unknownOutcome);
    }
    // An exit: the echo must be reduce-only.
    stub.enqueue({ ...echo, side: 'SELL', reduceOnly: false });
    await expect(writes.marketOrder({ ...sent, side: 'SELL', reduceOnly: true })).rejects.toMatchObject(unknownOutcome);
    stub.enqueue({ ...echo, side: 'SELL', reduceOnly: 'true' });
    expect(await writes.marketOrder({ ...sent, side: 'SELL', reduceOnly: true })).toMatchObject({ reduceOnly: true });
    // A 2xx error object is not an order.
    stub.enqueue({ code: -2019, msg: 'Margin is insufficient.' });
    await expect(writes.marketOrder(sent)).rejects.toMatchObject(unknownOutcome);
  });

  it('17. review: a stop answer must name the stop that was sent, and a leverage answer with an unreadable cap is unknown', async () => {
    const stub = createStubRequester('live');
    const writes = new VenueWrites(stub);
    const sent = { symbol: 'BTCUSDT', side: 'SELL' as const, triggerPrice: 48000, quantity: 0.1, clientAlgoId: 'ls0-abc' };

    for (const body of [
      { algoId: 77 },
      { algoId: 77, clientAlgoId: '' },
      { algoId: 77, clientAlgoId: null },
      { algoId: 77, clientAlgoId: 'ls1-abc' },
      { algoId: 77, clientAlgoId: 'ls0-abc', symbol: 'ETHUSDT' },
      { algoId: 77, clientAlgoId: 'ls0-abc', side: 'BUY' },
      { code: -2021, msg: 'Order would immediately trigger.' },
    ]) {
      stub.enqueue(body);
      await expect(writes.stopMarketOrder(sent)).rejects.toMatchObject(unknownOutcome);
    }
    stub.enqueue({ algoId: 77, clientAlgoId: 'ls0-abc', symbol: 'BTCUSDT', side: 'SELL' });
    expect(await writes.stopMarketOrder(sent)).toEqual({ algoId: 77, clientAlgoId: 'ls0-abc' });

    stub.enqueue({ leverage: 30, symbol: 'BTCUSDT', maxNotionalValue: 'lots' });
    await expect(writes.setLeverage('BTCUSDT', 30)).rejects.toMatchObject(unknownOutcome);
    stub.enqueue({ leverage: 30, symbol: 'BTCUSDT', maxNotionalValue: [300000] });
    await expect(writes.setLeverage('BTCUSDT', 30)).rejects.toMatchObject(unknownOutcome);
    stub.enqueue({ code: -4028, msg: 'Leverage 30 is not valid' });
    await expect(writes.setLeverage('BTCUSDT', 30)).rejects.toMatchObject(unknownOutcome);
  });

  it('18. probe of 2026-11-21: the answers the demo venue really gave are accepted, and its 16 digit algo id is passed on', async () => {
    const stub = createStubRequester('demo');
    const writes = new VenueWrites(stub);

    // POST /fapi/v1/marginType
    stub.enqueue({ code: 200, msg: 'success' });
    expect(await writes.setIsolatedMargin('XRPUSDT')).toBe('set');
    // POST /fapi/v1/leverage
    stub.enqueue({ symbol: 'XRPUSDT', leverage: 5, maxNotionalValue: '8000000' });
    expect(await writes.setLeverage('XRPUSDT', 5)).toEqual({ leverage: 5, maxNotionalValue: 8000000 });
    // POST /fapi/v1/order, a market entry (the answer has no average price)
    stub.enqueue({
      orderId: 3547374562,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      clientOrderId: 'lp-entry-1795245373350',
      price: '0.0000',
      origQty: '8.9',
      executedQty: '8.9',
      cumQty: '8.9',
      timeInForce: 'GTC',
      type: 'MARKET',
      reduceOnly: false,
      closePosition: false,
      side: 'BUY',
      positionSide: 'BOTH',
      origType: 'MARKET',
      updateTime: 1795245379399,
    });
    expect(
      await writes.marketOrder({ symbol: 'XRPUSDT', side: 'BUY', quantity: 8.9, reduceOnly: false, clientOrderId: 'lp-entry-1795245373350' })
    ).toMatchObject({ orderId: 3547374562, status: 'FILLED', executedQty: 8.9, avgPrice: 0 });
    // POST /fapi/v1/algoOrder
    stub.enqueue({
      algoId: 1000000296245676,
      clientAlgoId: 'lp-stop-1795245373350',
      algoType: 'CONDITIONAL',
      orderType: 'STOP_MARKET',
      symbol: 'XRPUSDT',
      side: 'SELL',
      positionSide: 'BOTH',
      quantity: '8.9',
      algoStatus: 'NEW',
      triggerPrice: '0.8695',
      workingType: 'CONTRACT_PRICE',
      closePosition: false,
      priceProtect: false,
      reduceOnly: true,
    });
    expect(
      await writes.stopMarketOrder({ symbol: 'XRPUSDT', side: 'SELL', triggerPrice: 0.8695, quantity: 8.9, clientAlgoId: 'lp-stop-1795245373350' })
    ).toEqual({ algoId: 1000000296245676, clientAlgoId: 'lp-stop-1795245373350' });
    // DELETE /fapi/v1/algoOrder: the code is a string, the id has 16 digits
    stub.enqueue({ algoId: 1000000296245676, clientAlgoId: 'lp-stop-1795245373350', code: '200', msg: 'success' });
    await expect(writes.cancelAlgoOrder({ symbol: 'XRPUSDT', algoId: 1000000296245676 })).resolves.toBeUndefined();
    expect(stub.calls[4].params).toEqual({ symbol: 'XRPUSDT', algoId: 1000000296245676 });
    // DELETE /fapi/v1/allOpenOrders
    stub.enqueue({ code: 200, msg: 'The operation of cancel all open order is done.' });
    await expect(writes.cancelAllOpenOrders('XRPUSDT')).resolves.toBeUndefined();

    // A reduce-only exit asked for twice the position: the venue cuts it to the position and fills
    // it. The echo is not the order that was sent, so the outcome is unknown and the follower asks.
    stub.enqueue({
      orderId: 3547374672,
      symbol: 'XRPUSDT',
      status: 'FILLED',
      clientOrderId: 'lp-exit2x-1795245373350',
      origQty: '8.9',
      executedQty: '8.9',
      type: 'MARKET',
      reduceOnly: true,
      side: 'SELL',
      updateTime: 1795245384239,
    });
    await expect(
      writes.marketOrder({ symbol: 'XRPUSDT', side: 'SELL', quantity: 17.8, reduceOnly: true, clientOrderId: 'lp-exit2x-1795245373350' })
    ).rejects.toMatchObject({ name: 'VenueError', status: 200, code: null });
  });
});
