import { VenueError, type Venue, type VenueParam } from './binance-venue-core';
import { parseVenueFilters, type ParsedVenueFilter } from '@/lib/venue-filters';

/** The part of VenueTransport this file uses. A test passes a stub. */
export interface VenueRequester {
  readonly venue: Venue;
  request<T>(
    method: 'GET' | 'POST' | 'DELETE',
    path: string,
    params?: Record<string, VenueParam>,
    options?: { signed?: boolean; write?: boolean }
  ): Promise<T>;
}

/** The pattern the venue accepts for a client order id and a client algo id. */
export const VENUE_CLIENT_ID_PATTERN = /^[.A-Z:/a-z0-9_-]{1,36}$/;

/** Venue codes that mean "no such order" on GET /fapi/v1/order. Only these give null. Frozen. */
export const ORDER_NOT_FOUND_CODES: readonly number[] = Object.freeze([-2013]);

/** Venue codes that mean "no such algo order" on GET /fapi/v1/algoOrder. Only these give null. Set from a probe of the venue. Frozen. */
export const ALGO_NOT_FOUND_CODES: readonly number[] = Object.freeze([-2013]);

/** Row limits asked of the venue. A list that comes back this long may be cut off and is refused. */
export const USER_TRADES_LIMIT = 1000;
export const INCOME_LIMIT = 1000;
export const FORCE_ORDERS_LIMIT = 100;

export interface VenueAccount {
  canTrade: boolean;
  feeTier: number;
  /** True when fees are paid in BNB. */
  feeBurn: boolean;
  multiAssetsMargin: boolean;
  totalWalletBalance: number;
  totalMarginBalance: number;
  availableBalance: number;
}

export interface VenueUsdtBalance {
  balance: number;
  availableBalance: number;
}

export interface VenuePosition {
  symbol: string;
  positionSide: string;
  /** Signed: above 0 long, below 0 short. Never 0 (flat rows are dropped). */
  positionAmt: number;
  entryPrice: number;
  markPrice: number;
  /** 0 when the venue gives none. */
  liquidationPrice: number;
  isolatedMargin: number;
  isolatedWallet: number;
  unrealizedProfit: number;
  notional: number;
}

export interface VenueSymbolConfig {
  symbol: string;
  /** The venue's word, upper case: ISOLATED or CROSSED. */
  marginType: string;
  leverage: number;
  /** Null when the venue sent none. */
  maxNotionalValue: number | null;
}

export interface VenueBracket {
  bracket: number;
  initialLeverage: number;
  notionalFloor: number;
  notionalCap: number;
  maintMarginRatio: number;
  cum: number;
}

export interface VenueOrder {
  orderId: number;
  clientOrderId: string;
  symbol: string;
  status: string;
  side: string;
  type: string;
  origQty: number;
  executedQty: number;
  /** 0 when the venue sent none. */
  avgPrice: number;
  reduceOnly: boolean;
  /** 0 when the venue sent none. */
  updateTime: number;
}

export interface VenueAlgoOrder {
  algoId: number;
  clientAlgoId: string;
  symbol: string;
  side: string;
  /** From the field `type`, or `orderType` when `type` is absent. */
  type: string;
  /** Empty string when the venue sent none (the open list may omit it). */
  algoStatus: string;
  triggerPrice: number;
  quantity: number;
  reduceOnly: boolean;
  closePosition: boolean;
  workingType: string;
  /** The order the trigger created, or null when it has not triggered. */
  actualOrderId: number | null;
}

export interface VenueTrade {
  id: number;
  orderId: number;
  symbol: string;
  side: string;
  price: number;
  qty: number;
  realizedPnl: number;
  commission: number;
  commissionAsset: string;
  time: number;
}

export interface VenueFunding {
  symbol: string;
  /** Signed USDT: below 0 was paid, above 0 was received. */
  income: number;
  asset: string;
  time: number;
  tranId: string;
}

export interface VenueForceOrder {
  orderId: number;
  symbol: string;
  status: string;
  side: string;
  executedQty: number;
  avgPrice: number;
  time: number;
  autoCloseType: string;
}

function unreadable(what: string): never {
  throw new VenueError(what, 200, null);
}

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

/** A plain decimal as the venue writes numbers: digits, an optional fraction, an optional minus. */
const DECIMAL_PATTERN = /^-?\d+(\.\d+)?$/;

/**
 * A number of the venue: a finite number, or a string that is a plain decimal. Anything else is
 * unreadable: a boolean, an array, an empty or blank string, hex, an exponent, a word. `Number()`
 * would turn several of those into a number a caller would act on.
 */
function parseRequiredNumber(val: unknown, what: string): number {
  if (typeof val === 'number') {
    if (!Number.isFinite(val)) {
      unreadable(`${what} is not a finite number`);
    }
    return val;
  }
  if (typeof val === 'string' && DECIMAL_PATTERN.test(val)) {
    const n = Number(val);
    if (Number.isFinite(n)) {
      return n;
    }
  }
  return unreadable(`${what} is missing or is not a number`);
}

/** As parseRequiredNumber, with a fallback when the field is absent, null or an empty string. */
function parseOptionalNumber(val: unknown, what: string, fallback: number): number {
  if (val === undefined || val === null || val === '') {
    return fallback;
  }
  return parseRequiredNumber(val, what);
}

/** A field of an order that may be absent (0 then) and is unreadable when present and not a number. */
function parseOrderOptionalNumber(val: unknown, what: string): number {
  if (val === undefined || val === null) {
    return 0;
  }
  return parseRequiredNumber(val, what);
}

/**
 * The venue's notional cap of a leverage: a number, or null when it sent none or the word INF (no
 * cap). Anything else is unreadable, because a cap that cannot be read is not "no cap".
 */
export function parseNotionalCap(val: unknown): number | null {
  if (val === undefined || val === null || val === '') {
    return null;
  }
  if (typeof val === 'string' && val.toUpperCase() === 'INF') {
    return null;
  }
  return parseRequiredNumber(val, 'maxNotionalValue');
}

function parseRequiredString(val: unknown, what: string): string {
  if (typeof val !== 'string' || val.length === 0) {
    unreadable(`${what} must be a non-empty string`);
  }
  return val;
}

/** The order rule below, exported for the write calls. Throws the unreadable VenueError. */
export function parseVenueOrder(raw: unknown): VenueOrder {
  if (!isPlainObject(raw)) {
    unreadable('Order row is not an object');
  }
  if (
    (typeof raw.orderId !== 'number' && typeof raw.orderId !== 'string') ||
    (typeof raw.orderId === 'string' && raw.orderId.trim() === '')
  ) {
    unreadable('orderId is not a number or non-empty string');
  }
  const orderId = Number(raw.orderId);
  if (!Number.isSafeInteger(orderId) || orderId <= 0) {
    unreadable('orderId must be a safe integer above 0');
  }
  if (typeof raw.status !== 'string' || raw.status.length === 0) {
    unreadable('status must be a non-empty string');
  }

  const clientOrderId = String(raw.clientOrderId ?? '');
  const symbol = String(raw.symbol ?? '');
  // The side, the type and both quantities are required: a missing executed quantity must never
  // read as "nothing filled".
  const side = parseRequiredString(raw.side, 'side');
  const type = parseRequiredString(raw.type, 'type');

  const origQty = parseRequiredNumber(raw.origQty, 'origQty');
  const executedQty = parseRequiredNumber(raw.executedQty, 'executedQty');
  const avgPrice = parseOrderOptionalNumber(raw.avgPrice, 'avgPrice');
  const updateTime = parseOrderOptionalNumber(raw.updateTime, 'updateTime');
  const reduceOnly = raw.reduceOnly === true || raw.reduceOnly === 'true';

  return {
    orderId,
    clientOrderId,
    symbol,
    status: raw.status,
    side,
    type,
    origQty,
    executedQty,
    avgPrice,
    reduceOnly,
    updateTime,
  };
}

/** The algo rule below, exported for the write calls. Throws the unreadable VenueError. */
export function parseVenueAlgoOrder(raw: unknown): VenueAlgoOrder {
  if (!isPlainObject(raw)) {
    unreadable('Algo order row is not an object');
  }
  if (
    (typeof raw.algoId !== 'number' && typeof raw.algoId !== 'string') ||
    (typeof raw.algoId === 'string' && raw.algoId.trim() === '')
  ) {
    unreadable('algoId is not a number or non-empty string');
  }
  const algoId = Number(raw.algoId);
  if (!Number.isSafeInteger(algoId) || algoId <= 0) {
    unreadable('algoId must be a safe integer above 0');
  }
  if (typeof raw.symbol !== 'string' || raw.symbol.length === 0) {
    unreadable('symbol must be a non-empty string');
  }

  const clientAlgoId = String(raw.clientAlgoId ?? '');
  const side = String(raw.side ?? '');
  const workingType = String(raw.workingType ?? '');
  const type = String(raw.type ?? raw.orderType ?? '');
  const algoStatus = String(raw.algoStatus ?? '');

  const triggerPrice = parseOptionalNumber(raw.triggerPrice, 'triggerPrice', 0);
  const quantity =
    raw.quantity !== undefined && raw.quantity !== null && raw.quantity !== ''
      ? parseRequiredNumber(raw.quantity, 'quantity')
      : parseOptionalNumber(raw.origQty, 'origQty', 0);

  const reduceOnly = raw.reduceOnly === true || raw.reduceOnly === 'true';
  const closePosition = raw.closePosition === true || raw.closePosition === 'true';

  let actualOrderId: number | null = null;
  const rawActualOrderId = raw.actualOrderId;
  if (
    rawActualOrderId === undefined ||
    rawActualOrderId === null ||
    rawActualOrderId === '' ||
    rawActualOrderId === 0 ||
    rawActualOrderId === '0'
  ) {
    actualOrderId = null;
  } else {
    if (typeof rawActualOrderId !== 'number' && typeof rawActualOrderId !== 'string') {
      unreadable('actualOrderId must be a number or string');
    }
    const aId = Number(rawActualOrderId);
    if (!Number.isSafeInteger(aId) || aId <= 0) {
      unreadable('actualOrderId must be a safe integer above 0');
    }
    actualOrderId = aId;
  }

  return {
    algoId,
    clientAlgoId,
    symbol: raw.symbol,
    side,
    type,
    algoStatus,
    triggerPrice,
    quantity,
    reduceOnly,
    closePosition,
    workingType,
    actualOrderId,
  };
}

export class VenueReads {
  readonly venue: Venue;
  private readonly requester: VenueRequester;

  constructor(requester: VenueRequester) {
    this.venue = requester.venue;
    this.requester = requester;
  }

  async venueFilters(): Promise<Map<string, ParsedVenueFilter>> {
    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/exchangeInfo',
      undefined,
      { signed: false }
    );
    if (!isPlainObject(body) || !Array.isArray(body.symbols)) {
      unreadable('exchangeInfo symbols must be an array');
    }
    return parseVenueFilters(body.symbols as unknown as Parameters<typeof parseVenueFilters>[0]);
  }

  async bookTicker(symbol: string): Promise<{ bid: number; ask: number; time: number }> {
    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/ticker/bookTicker',
      { symbol },
      { signed: false }
    );
    if (!isPlainObject(body)) {
      unreadable('bookTicker body is not an object');
    }
    const bid = parseRequiredNumber(body.bidPrice, 'bidPrice');
    const ask = parseRequiredNumber(body.askPrice, 'askPrice');
    if (!(bid > 0) || !(ask > 0) || ask < bid) {
      unreadable('bookTicker bid and ask must be above 0, with ask >= bid');
    }
    const time = parseOptionalNumber(body.time, 'time', 0);
    return { bid, ask, time };
  }

  async account(): Promise<VenueAccount> {
    const body = await this.requester.request<unknown>('GET', '/fapi/v2/account');
    if (!isPlainObject(body) || typeof body.canTrade !== 'boolean') {
      unreadable('account body must be an object with boolean canTrade');
    }
    return {
      canTrade: body.canTrade === true,
      feeTier: parseRequiredNumber(body.feeTier, 'feeTier'),
      feeBurn: body.feeBurn === true,
      multiAssetsMargin: body.multiAssetsMargin === true,
      totalWalletBalance: parseRequiredNumber(body.totalWalletBalance, 'totalWalletBalance'),
      totalMarginBalance: parseRequiredNumber(body.totalMarginBalance, 'totalMarginBalance'),
      availableBalance: parseRequiredNumber(body.availableBalance, 'availableBalance'),
    };
  }

  async usdtBalance(): Promise<VenueUsdtBalance> {
    const body = await this.requester.request<unknown>('GET', '/fapi/v3/balance');
    if (!Array.isArray(body)) {
      unreadable('balance body must be an array');
    }
    const row = body.find((r) => isPlainObject(r) && r.asset === 'USDT');
    if (!row) {
      unreadable('balance holds no USDT row');
    }
    return {
      balance: parseRequiredNumber(row.balance, 'balance'),
      availableBalance: parseRequiredNumber(row.availableBalance, 'availableBalance'),
    };
  }

  async isOneWayMode(): Promise<boolean> {
    const body = await this.requester.request<unknown>('GET', '/fapi/v1/positionSide/dual');
    if (!isPlainObject(body)) {
      unreadable('dualSidePosition body is not an object');
    }
    if (body.dualSidePosition === false) {
      return true;
    }
    if (body.dualSidePosition === true) {
      return false;
    }
    unreadable('dualSidePosition must be a boolean');
  }

  async openPositions(): Promise<VenuePosition[]> {
    const body = await this.requester.request<unknown>('GET', '/fapi/v3/positionRisk');
    if (!Array.isArray(body)) {
      unreadable('positionRisk body must be an array');
    }
    const positions: VenuePosition[] = [];
    for (const raw of body) {
      if (!isPlainObject(raw)) {
        unreadable('positionRisk row is not an object');
      }
      if (typeof raw.symbol !== 'string' || raw.symbol.length === 0) {
        unreadable('position symbol must be a non-empty string');
      }
      const positionAmt = parseRequiredNumber(raw.positionAmt, 'positionAmt');
      if (positionAmt === 0) {
        continue;
      }
      const entryPrice = parseRequiredNumber(raw.entryPrice, 'entryPrice');
      // Absent fields are 0. A field that is present and is not a number makes the answer unreadable.
      const markPrice = parseOptionalNumber(raw.markPrice, 'markPrice', 0);
      const liquidationPrice = parseOptionalNumber(raw.liquidationPrice, 'liquidationPrice', 0);
      const isolatedMargin = parseOptionalNumber(raw.isolatedMargin, 'isolatedMargin', 0);
      const isolatedWallet = parseOptionalNumber(raw.isolatedWallet, 'isolatedWallet', 0);
      const notional = parseOptionalNumber(raw.notional, 'notional', 0);
      const unrealizedProfit =
        raw.unRealizedProfit !== undefined && raw.unRealizedProfit !== null && raw.unRealizedProfit !== ''
          ? parseRequiredNumber(raw.unRealizedProfit, 'unRealizedProfit')
          : parseOptionalNumber(raw.unrealizedProfit, 'unrealizedProfit', 0);

      const positionSide = String(raw.positionSide ?? 'BOTH');

      positions.push({
        symbol: raw.symbol,
        positionSide,
        positionAmt,
        entryPrice,
        markPrice,
        liquidationPrice,
        isolatedMargin,
        isolatedWallet,
        unrealizedProfit,
        notional,
      });
    }
    return positions;
  }

  async symbolConfig(symbol: string): Promise<VenueSymbolConfig | null> {
    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/symbolConfig',
      { symbol }
    );
    if (!Array.isArray(body)) {
      unreadable('symbolConfig body must be an array');
    }
    const row = body.find((r) => isPlainObject(r) && r.symbol === symbol);
    if (!row) {
      return null;
    }
    if (
      row.marginType === undefined ||
      row.marginType === null ||
      String(row.marginType).trim() === ''
    ) {
      unreadable('marginType must be a non-empty string');
    }
    const marginType = String(row.marginType).toUpperCase();
    const leverage = parseRequiredNumber(row.leverage, 'leverage');
    const maxNotionalValue = parseNotionalCap(row.maxNotionalValue);
    return {
      symbol,
      marginType,
      leverage,
      maxNotionalValue,
    };
  }

  async leverageBrackets(symbol: string): Promise<VenueBracket[]> {
    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/leverageBracket',
      { symbol }
    );
    let entry: Record<string, unknown> | undefined;
    if (Array.isArray(body)) {
      entry = body.find((item) => isPlainObject(item) && item.symbol === symbol);
    } else if (isPlainObject(body) && body.symbol === symbol) {
      entry = body;
    }
    if (!entry || !Array.isArray(entry.brackets) || entry.brackets.length === 0) {
      unreadable('leverageBracket holds no brackets for symbol');
    }
    const brackets: VenueBracket[] = [];
    for (const b of entry.brackets) {
      if (!isPlainObject(b)) {
        unreadable('bracket item is not an object');
      }
      const bracket = parseRequiredNumber(b.bracket, 'bracket');
      const initialLeverage = parseRequiredNumber(b.initialLeverage, 'initialLeverage');
      const notionalFloor = parseRequiredNumber(b.notionalFloor, 'notionalFloor');
      const notionalCap = parseRequiredNumber(b.notionalCap, 'notionalCap');
      const maintMarginRatio = parseRequiredNumber(b.maintMarginRatio, 'maintMarginRatio');
      const cum = parseOptionalNumber(b.cum, 'cum', 0);
      brackets.push({
        bracket,
        initialLeverage,
        notionalFloor,
        notionalCap,
        maintMarginRatio,
        cum,
      });
    }
    brackets.sort((a, b) => a.notionalFloor - b.notionalFloor);
    return brackets;
  }

  /**
   * The order with this client id, or null when the venue does not know it. A null authorises a
   * caller to send the order again, so it is given for exactly one answer: HTTP 400 with a code of
   * ORDER_NOT_FOUND_CODES. The venue also answers that for an order still on its way in, so a
   * caller must wait out its backoff after a send before it believes a null.
   */
  async orderByClientId(symbol: string, clientOrderId: string): Promise<VenueOrder | null> {
    if (!VENUE_CLIENT_ID_PATTERN.test(clientOrderId)) {
      throw new RangeError(`Invalid clientOrderId: ${clientOrderId}`);
    }
    let body: unknown;
    try {
      body = await this.requester.request<unknown>(
        'GET',
        '/fapi/v1/order',
        { symbol, origClientOrderId: clientOrderId }
      );
    } catch (err) {
      if (
        err instanceof VenueError &&
        err.status === 400 &&
        err.code !== null &&
        ORDER_NOT_FOUND_CODES.includes(err.code)
      ) {
        return null;
      }
      throw err;
    }
    const order = parseVenueOrder(body);
    if (order.clientOrderId !== clientOrderId || order.symbol !== symbol) {
      unreadable('Order clientOrderId or symbol does not match requested');
    }
    return order;
  }

  async openOrders(symbol?: string): Promise<VenueOrder[]> {
    const params: Record<string, VenueParam> = symbol !== undefined ? { symbol } : {};
    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/openOrders',
      params
    );
    if (!Array.isArray(body)) {
      unreadable('openOrders body must be an array');
    }
    return body.map((row) => parseVenueOrder(row));
  }

  async openAlgoOrders(symbol?: string): Promise<VenueAlgoOrder[]> {
    const params: Record<string, VenueParam> = symbol !== undefined ? { symbol } : {};
    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/openAlgoOrders',
      params
    );
    let list: unknown[];
    if (Array.isArray(body)) {
      list = body;
    } else if (isPlainObject(body) && Array.isArray(body.orders)) {
      list = body.orders;
    } else {
      unreadable('openAlgoOrders body must be an array or object with orders array');
    }
    return list.map((row) => parseVenueAlgoOrder(row));
  }

  async algoOrderByClientId(clientAlgoId: string): Promise<VenueAlgoOrder | null> {
    if (!VENUE_CLIENT_ID_PATTERN.test(clientAlgoId)) {
      throw new RangeError(`Invalid clientAlgoId: ${clientAlgoId}`);
    }
    let body: unknown;
    try {
      body = await this.requester.request<unknown>(
        'GET',
        '/fapi/v1/algoOrder',
        { clientAlgoId }
      );
    } catch (err) {
      if (
        err instanceof VenueError &&
        err.status === 400 &&
        err.code !== null &&
        ALGO_NOT_FOUND_CODES.includes(err.code)
      ) {
        return null;
      }
      throw err;
    }
    const order = parseVenueAlgoOrder(body);
    if (order.clientAlgoId !== clientAlgoId) {
      unreadable('Algo order clientAlgoId does not match requested');
    }
    return order;
  }

  async userTrades(q: {
    symbol: string;
    startTime?: number;
    endTime?: number;
    orderId?: number;
  }): Promise<VenueTrade[]> {
    const params: Record<string, VenueParam> = {
      symbol: q.symbol,
      limit: USER_TRADES_LIMIT,
    };
    if (q.startTime !== undefined) params.startTime = q.startTime;
    if (q.endTime !== undefined) params.endTime = q.endTime;
    if (q.orderId !== undefined) params.orderId = q.orderId;

    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/userTrades',
      params
    );
    if (!Array.isArray(body)) {
      unreadable('userTrades body must be an array');
    }
    if (body.length >= USER_TRADES_LIMIT) {
      unreadable('userTrades returned a full page: fills may be missing');
    }
    return body.map((row) => {
      if (!isPlainObject(row)) {
        unreadable('userTrades row is not an object');
      }
      if (row.symbol !== q.symbol) {
        unreadable('userTrades row is of another symbol');
      }
      return {
        id: parseRequiredNumber(row.id, 'id'),
        orderId: parseRequiredNumber(row.orderId, 'orderId'),
        symbol: String(row.symbol ?? ''),
        side: String(row.side ?? ''),
        price: parseRequiredNumber(row.price, 'price'),
        qty: parseRequiredNumber(row.qty, 'qty'),
        realizedPnl: parseRequiredNumber(row.realizedPnl, 'realizedPnl'),
        commission: parseRequiredNumber(row.commission, 'commission'),
        commissionAsset: String(row.commissionAsset ?? ''),
        time: parseRequiredNumber(row.time, 'time'),
      };
    });
  }

  async fundingIncome(q: {
    symbol: string;
    startTime: number;
    endTime: number;
  }): Promise<VenueFunding[]> {
    const params: Record<string, VenueParam> = {
      symbol: q.symbol,
      incomeType: 'FUNDING_FEE',
      startTime: q.startTime,
      endTime: q.endTime,
      limit: INCOME_LIMIT,
    };
    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/income',
      params
    );
    if (!Array.isArray(body)) {
      unreadable('fundingIncome body must be an array');
    }
    if (body.length >= INCOME_LIMIT) {
      unreadable('fundingIncome returned a full page: payments may be missing');
    }
    return body.map((row) => {
      if (!isPlainObject(row)) {
        unreadable('fundingIncome row is not an object');
      }
      if (row.symbol !== q.symbol) {
        unreadable('fundingIncome row is of another symbol');
      }
      if (
        row.incomeType !== undefined &&
        row.incomeType !== null &&
        row.incomeType !== 'FUNDING_FEE'
      ) {
        unreadable('fundingIncome row incomeType is not FUNDING_FEE');
      }
      return {
        symbol: String(row.symbol ?? ''),
        income: parseRequiredNumber(row.income, 'income'),
        asset: String(row.asset ?? ''),
        time: parseRequiredNumber(row.time, 'time'),
        tranId: String(row.tranId ?? ''),
      };
    });
  }

  async forceOrders(q: {
    symbol: string;
    startTime: number;
  }): Promise<VenueForceOrder[]> {
    const params: Record<string, VenueParam> = {
      symbol: q.symbol,
      startTime: q.startTime,
      limit: FORCE_ORDERS_LIMIT,
    };
    const body = await this.requester.request<unknown>(
      'GET',
      '/fapi/v1/forceOrders',
      params
    );
    if (!Array.isArray(body)) {
      unreadable('forceOrders body must be an array');
    }
    if (body.length >= FORCE_ORDERS_LIMIT) {
      unreadable('forceOrders returned a full page: orders may be missing');
    }
    return body.map((row) => {
      if (!isPlainObject(row)) {
        unreadable('forceOrders row is not an object');
      }
      if (row.symbol !== q.symbol) {
        unreadable('forceOrders row is of another symbol');
      }
      const orderId = parseRequiredNumber(row.orderId, 'orderId');
      const executedQty = parseRequiredNumber(row.executedQty, 'executedQty');
      const time = parseRequiredNumber(row.time, 'time');
      const avgPrice = parseOptionalNumber(row.avgPrice, 'avgPrice', 0);
      return {
        orderId,
        symbol: String(row.symbol ?? ''),
        status: String(row.status ?? ''),
        side: String(row.side ?? ''),
        executedQty,
        avgPrice,
        time,
        autoCloseType: String(row.autoCloseType ?? ''),
      };
    });
  }
}
