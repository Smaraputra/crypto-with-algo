// @vitest-environment node
import { describe, expect, it } from 'vitest';

import {
  clampLimit,
  FUNDING_REQUESTS_TOTAL,
  FUTURES_REQUESTS_PER_USER,
  FUTURES_REQUESTS_TOTAL,
  futuresErrorResponse,
  parseFuturesPeriod,
  parseFuturesSymbol,
} from './futures-request';
import { UpstreamBusyError } from './upstream-busy-error';

describe('parseFuturesSymbol', () => {
  it('accepts perpetual and dated contracts', () => {
    expect(parseFuturesSymbol('BTCUSDT')).toBe('BTCUSDT');
    expect(parseFuturesSymbol('BTCUSDT_270326')).toBe('BTCUSDT_270326');
  });

  it.each([null, '', 'btcusdt', 'BTC:USDT', 'A'.repeat(31)])('refuses %j', (raw) => {
    expect(parseFuturesSymbol(raw)).toBeNull();
  });
});

describe('parseFuturesPeriod', () => {
  it('uses the default when none is asked for and refuses an unknown one', () => {
    expect(parseFuturesPeriod(null, '1h')).toBe('1h');
    expect(parseFuturesPeriod('4h', '1h')).toBe('4h');
    expect(parseFuturesPeriod('7m', '1h')).toBeNull();
  });
});

describe('clampLimit', () => {
  it.each([
    [null, 30],
    ['10', 10],
    ['1000', 500],
    ['0', 1],
    ['-5', 1],
    ['abc', 30],
  ])('reads %j as %i', (raw, expected) => {
    expect(clampLimit(raw, 30, 500)).toBe(expected);
  });
});

describe('limits', () => {
  it('lets no single user take the whole shared budget', () => {
    // One open-interest request with history costs two Binance calls.
    expect(FUTURES_REQUESTS_PER_USER * 2).toBeLessThanOrEqual(FUTURES_REQUESTS_TOTAL);
  });
});

describe('funding budget', () => {
  it('leaves room in the 500 requests in 5 minutes for the trader and the snapshot job', () => {
    expect((FUNDING_REQUESTS_TOTAL + FUTURES_REQUESTS_PER_USER) * 5).toBeLessThanOrEqual(350);
    expect(FUNDING_REQUESTS_TOTAL * 5).toBeLessThanOrEqual(250);
  });
});

describe('futuresErrorResponse', () => {
  it('answers 503 when the budget is used up and 502 for an upstream error', async () => {
    expect(futuresErrorResponse(new UpstreamBusyError(), 'x').status).toBe(503);
    const upstream = futuresErrorResponse(new Error('HTTP 403'), 'x');
    expect(upstream.status).toBe(502);
    expect((await upstream.json()).error).toContain('403');
  });
});
