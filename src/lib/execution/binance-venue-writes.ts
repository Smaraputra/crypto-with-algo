import { VenueError, type Venue } from './binance-venue-core';
import {
  VENUE_CLIENT_ID_PATTERN,
  parseNotionalCap,
  parseVenueOrder,
  type VenueOrder,
  type VenueRequester,
} from './binance-venue-reads';

/** No leverage above this is ever asked of a venue by this file. */
export const MAX_VENUE_LEVERAGE = 30;
/** A symbol this file will send: upper-case letters and digits, 2 to 20 characters. */
export const VENUE_SYMBOL_PATTERN = /^[A-Z0-9]{2,20}$/;

export type VenueOrderSide = 'BUY' | 'SELL';

function unreadable(what: string): never {
  throw new VenueError(what, 200, null);
}

/**
 * True for the venue's own word of success on a call that returns no record: an object whose `code`
 * is 200. A 2xx answer that is anything else (an error object, an empty object, a page of HTML)
 * confirms nothing, and the caller must treat the outcome as unknown.
 */
function isSuccessBody(body: unknown): body is Record<string, unknown> {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) {
    return false;
  }
  const code = (body as { code?: unknown }).code;
  return code === 200 || code === '200';
}

export class VenueWrites {
  readonly venue: Venue;
  private readonly requester: VenueRequester;

  constructor(requester: VenueRequester) {
    this.venue = requester.venue;
    this.requester = requester;
  }

  /** Sets the leverage of a symbol. Resolves with what the venue says it set. */
  async setLeverage(
    symbol: string,
    leverage: number
  ): Promise<{ leverage: number; maxNotionalValue: number | null }> {
    if (typeof symbol !== 'string' || !VENUE_SYMBOL_PATTERN.test(symbol)) {
      throw new RangeError(`Invalid symbol: ${symbol}`);
    }
    if (
      typeof leverage !== 'number' ||
      !Number.isInteger(leverage) ||
      leverage < 1 ||
      leverage > MAX_VENUE_LEVERAGE
    ) {
      throw new RangeError(`Invalid leverage: ${leverage}`);
    }

    const body = await this.requester.request<unknown>(
      'POST',
      '/fapi/v1/leverage',
      { symbol, leverage },
      { write: true }
    );

    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      unreadable('setLeverage response is not an object');
    }
    const raw = body as Record<string, unknown>;
    if (raw.symbol !== symbol) {
      unreadable('setLeverage symbol does not match requested');
    }
    if (
      (typeof raw.leverage !== 'number' && typeof raw.leverage !== 'string') ||
      (typeof raw.leverage === 'string' && raw.leverage.trim() === '')
    ) {
      unreadable('setLeverage leverage is not a number or non-empty string');
    }
    const returnedLeverage = Number(raw.leverage);
    if (!Number.isFinite(returnedLeverage) || returnedLeverage !== leverage) {
      unreadable('setLeverage leverage does not match requested leverage');
    }

    const maxNotionalValue = parseNotionalCap(raw.maxNotionalValue);

    return { leverage: returnedLeverage, maxNotionalValue };
  }

  /** Puts a symbol on isolated margin. 'unchanged' when the venue says it already was. */
  async setIsolatedMargin(symbol: string): Promise<'set' | 'unchanged'> {
    if (typeof symbol !== 'string' || !VENUE_SYMBOL_PATTERN.test(symbol)) {
      throw new RangeError(`Invalid symbol: ${symbol}`);
    }

    let body: unknown;
    try {
      body = await this.requester.request<unknown>(
        'POST',
        '/fapi/v1/marginType',
        { symbol, marginType: 'ISOLATED' },
        { write: true }
      );
    } catch (err) {
      if (err instanceof VenueError && err.status === 400 && err.code === -4046) {
        return 'unchanged';
      }
      throw err;
    }
    if (!isSuccessBody(body)) {
      unreadable('setIsolatedMargin answer does not confirm the change');
    }
    return 'set';
  }

  /** A market order. reduceOnly is always stated: false for an entry, true for an exit. */
  async marketOrder(args: {
    symbol: string;
    side: VenueOrderSide;
    quantity: number;
    reduceOnly: boolean;
    clientOrderId: string;
  }): Promise<VenueOrder> {
    if (!args || typeof args !== 'object') {
      throw new RangeError('marketOrder args must be an object');
    }
    if (typeof args.symbol !== 'string' || !VENUE_SYMBOL_PATTERN.test(args.symbol)) {
      throw new RangeError(`Invalid symbol: ${args.symbol}`);
    }
    if (args.side !== 'BUY' && args.side !== 'SELL') {
      throw new RangeError(`Invalid side: ${args.side}`);
    }
    if (
      typeof args.quantity !== 'number' ||
      !Number.isFinite(args.quantity) ||
      args.quantity <= 0
    ) {
      throw new RangeError(`Invalid quantity: ${args.quantity}`);
    }
    if (typeof args.reduceOnly !== 'boolean') {
      throw new RangeError(`Invalid reduceOnly: ${args.reduceOnly}`);
    }
    if (
      typeof args.clientOrderId !== 'string' ||
      !VENUE_CLIENT_ID_PATTERN.test(args.clientOrderId)
    ) {
      throw new RangeError(`Invalid clientOrderId: ${args.clientOrderId}`);
    }

    const body = await this.requester.request<unknown>(
      'POST',
      '/fapi/v1/order',
      {
        symbol: args.symbol,
        side: args.side,
        type: 'MARKET',
        quantity: args.quantity,
        newOrderRespType: 'RESULT',
        reduceOnly: args.reduceOnly ? 'true' : 'false',
        newClientOrderId: args.clientOrderId,
      },
      { write: true }
    );

    const order = parseVenueOrder(body);
    if (order.clientOrderId !== args.clientOrderId || order.symbol !== args.symbol) {
      unreadable('marketOrder clientOrderId or symbol does not match requested');
    }
    // The venue echoes the order it took. An echo of another order confirms nothing about this one.
    if (
      order.side !== args.side ||
      order.type !== 'MARKET' ||
      order.reduceOnly !== args.reduceOnly ||
      !(Math.abs(order.origQty - args.quantity) <= 1e-9 * Math.max(1, args.quantity))
    ) {
      unreadable('marketOrder answer is not the order that was sent');
    }
    return order;
  }

  /** A reduce-only stop-market order on the conditional algo endpoint, triggered by the contract price. */
  async stopMarketOrder(args: {
    symbol: string;
    side: VenueOrderSide;
    triggerPrice: number;
    quantity: number;
    clientAlgoId: string;
  }): Promise<{ algoId: number; clientAlgoId: string }> {
    if (!args || typeof args !== 'object') {
      throw new RangeError('stopMarketOrder args must be an object');
    }
    if (typeof args.symbol !== 'string' || !VENUE_SYMBOL_PATTERN.test(args.symbol)) {
      throw new RangeError(`Invalid symbol: ${args.symbol}`);
    }
    if (args.side !== 'BUY' && args.side !== 'SELL') {
      throw new RangeError(`Invalid side: ${args.side}`);
    }
    if (
      typeof args.triggerPrice !== 'number' ||
      !Number.isFinite(args.triggerPrice) ||
      args.triggerPrice <= 0
    ) {
      throw new RangeError(`Invalid triggerPrice: ${args.triggerPrice}`);
    }
    if (
      typeof args.quantity !== 'number' ||
      !Number.isFinite(args.quantity) ||
      args.quantity <= 0
    ) {
      throw new RangeError(`Invalid quantity: ${args.quantity}`);
    }
    if (
      typeof args.clientAlgoId !== 'string' ||
      !VENUE_CLIENT_ID_PATTERN.test(args.clientAlgoId)
    ) {
      throw new RangeError(`Invalid clientAlgoId: ${args.clientAlgoId}`);
    }

    const body = await this.requester.request<unknown>(
      'POST',
      '/fapi/v1/algoOrder',
      {
        algoType: 'CONDITIONAL',
        symbol: args.symbol,
        side: args.side,
        type: 'STOP_MARKET',
        triggerPrice: args.triggerPrice,
        quantity: args.quantity,
        reduceOnly: 'true',
        workingType: 'CONTRACT_PRICE',
        clientAlgoId: args.clientAlgoId,
      },
      { write: true }
    );

    if (typeof body !== 'object' || body === null || Array.isArray(body)) {
      unreadable('stopMarketOrder response is not an object');
    }
    const raw = body as Record<string, unknown>;
    if (
      (typeof raw.algoId !== 'number' && typeof raw.algoId !== 'string') ||
      (typeof raw.algoId === 'string' && raw.algoId.trim() === '')
    ) {
      unreadable('algoId must be a number or non-empty string');
    }
    const algoId = Number(raw.algoId);
    if (!Number.isSafeInteger(algoId) || algoId <= 0) {
      unreadable('algoId must be a safe integer above 0');
    }
    // The answer must name this stop. A client id taken from the request would confirm nothing.
    if (raw.clientAlgoId !== args.clientAlgoId) {
      unreadable('stopMarketOrder answer does not carry the client algo id sent');
    }
    if (raw.symbol !== undefined && raw.symbol !== args.symbol) {
      unreadable('stopMarketOrder answer is of another symbol');
    }
    if (raw.side !== undefined && raw.side !== args.side) {
      unreadable('stopMarketOrder answer is of another side');
    }

    return { algoId, clientAlgoId: args.clientAlgoId };
  }

  /**
   * Cancels one conditional order. Resolves only when the venue's answer confirms the cancel (code
   * 200, and the same algo id when it names one). Every error propagates.
   */
  async cancelAlgoOrder(args: { symbol: string; algoId: number }): Promise<void> {
    if (!args || typeof args !== 'object') {
      throw new RangeError('cancelAlgoOrder args must be an object');
    }
    if (typeof args.symbol !== 'string' || !VENUE_SYMBOL_PATTERN.test(args.symbol)) {
      throw new RangeError(`Invalid symbol: ${args.symbol}`);
    }
    if (
      typeof args.algoId !== 'number' ||
      !Number.isSafeInteger(args.algoId) ||
      args.algoId <= 0
    ) {
      throw new RangeError(`Invalid algoId: ${args.algoId}`);
    }

    const body = await this.requester.request<unknown>(
      'DELETE',
      '/fapi/v1/algoOrder',
      { symbol: args.symbol, algoId: args.algoId },
      { write: true }
    );
    if (!isSuccessBody(body)) {
      unreadable('cancelAlgoOrder answer does not confirm the cancel');
    }
    if (body.algoId !== undefined && Number(body.algoId) !== args.algoId) {
      unreadable('cancelAlgoOrder answer names another algo order');
    }
  }

  /** Cancels every regular open order of a symbol. Every error propagates. */
  async cancelAllOpenOrders(symbol: string): Promise<void> {
    if (typeof symbol !== 'string' || !VENUE_SYMBOL_PATTERN.test(symbol)) {
      throw new RangeError(`Invalid symbol: ${symbol}`);
    }

    const body = await this.requester.request<unknown>(
      'DELETE',
      '/fapi/v1/allOpenOrders',
      { symbol },
      { write: true }
    );
    if (!isSuccessBody(body)) {
      unreadable('cancelAllOpenOrders answer does not confirm the cancel');
    }
  }
}
