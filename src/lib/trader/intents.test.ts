import { describe, expect, it } from 'vitest';
import type { ParsedVenueFilter } from '@/lib/venue-filters';
import { sizeEntry } from './intents';

function makeFilter(overrides?: Partial<ParsedVenueFilter>): ParsedVenueFilter {
  return {
    symbol: 'BTCUSDT',
    status: 'TRADING',
    stepSize: 0.001,
    minQty: 0.001,
    minNotional: 50,
    tickSize: 0.1,
    ...overrides,
  };
}

describe('intents sizing', () => {
  it('sizes BTC-like input correctly', () => {
    const res = sizeEntry({
      equity: 1000,
      sizeFraction: 0.1,
      leverage: 1,
      price: 65500,
      orderType: 'limit',
      filter: makeFilter({ stepSize: 0.001, minQty: 0.001, minNotional: 50 }),
    });

    expect(res).toEqual({
      ok: true,
      qty: 0.001,
      notional: 65.5,
      margin: 65.5,
    });
  });

  it('rounds down to step correctly', () => {
    const res1 = sizeEntry({
      equity: 1000,
      sizeFraction: 0.1,
      leverage: 1,
      price: 100,
      orderType: 'limit',
      filter: makeFilter({ stepSize: 0.01, minQty: 0.01, minNotional: 10 }),
    });
    expect(res1).toEqual({
      ok: true,
      qty: 1,
      notional: 100,
      margin: 100,
    });

    const res2 = sizeEntry({
      equity: 1000,
      sizeFraction: 0.1,
      leverage: 1,
      price: 30,
      orderType: 'limit',
      filter: makeFilter({ stepSize: 0.1, minQty: 0.1, minNotional: 10 }),
    });
    expect(res2).toEqual({
      ok: true,
      qty: 3.3,
      notional: 99,
      margin: 99,
    });
  });

  it('handles leverage correctly on BTC-like input', () => {
    const res = sizeEntry({
      equity: 1000,
      sizeFraction: 0.1,
      leverage: 3,
      price: 65500,
      orderType: 'limit',
      filter: makeFilter({ stepSize: 0.001, minQty: 0.001, minNotional: 50 }),
    });

    expect(res.ok).toBe(true);
    if (!res.ok) return;
    expect(res.qty).toBe(0.004);
    expect(res.notional).toBe(262);
    expect(res.margin).toBeCloseTo(87.33, 2);
  });

  it('rejects with below_min_qty when rounded quantity is below minimum', () => {
    const res = sizeEntry({
      equity: 50,
      sizeFraction: 0.1,
      leverage: 1,
      price: 65500,
      orderType: 'limit',
      filter: makeFilter({ stepSize: 0.001, minQty: 0.001, minNotional: 50 }),
    });

    expect(res.ok).toBe(false);
    if (res.ok) return;
    expect(res.reason).toBe('below_min_qty');
    expect(res.detail).toBeDefined();
  });

  it('rejects with below_min_notional when notional is below minimum', () => {
    const res = sizeEntry({
      equity: 150,
      sizeFraction: 0.1,
      leverage: 1,
      price: 100,
      orderType: 'limit',
      filter: makeFilter({ stepSize: 0.01, minQty: 0.01, minNotional: 20 }),
    });

    expect(res.ok).toBe(false);
    if (res.ok) return;
    expect(res.reason).toBe('below_min_notional');
    expect(res.detail).toContain('20');
  });

  it('rejects with not_trading when symbol is not trading', () => {
    const res = sizeEntry({
      equity: 1000,
      sizeFraction: 0.1,
      leverage: 1,
      price: 100,
      orderType: 'limit',
      filter: makeFilter({ status: 'SETTLING' }),
    });

    expect(res.ok).toBe(false);
    if (res.ok) return;
    expect(res.reason).toBe('not_trading');
    expect(res.detail).toContain('SETTLING');
  });

  it('rejects invalid_input cases', () => {
    const validBase = {
      equity: 1000,
      sizeFraction: 0.1,
      leverage: 1,
      price: 100,
      orderType: 'limit' as const,
      filter: makeFilter(),
    };

    expect(sizeEntry({ ...validBase, equity: Number.NaN })).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(sizeEntry({ ...validBase, sizeFraction: 0 })).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(sizeEntry({ ...validBase, sizeFraction: 1.5 })).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(sizeEntry({ ...validBase, leverage: 0.5 })).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(sizeEntry({ ...validBase, price: -1 })).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(
      sizeEntry({
        ...validBase,
        filter: makeFilter({ stepSize: 0 }),
      })
    ).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(
      sizeEntry({
        ...validBase,
        orderType: 'market',
        filter: makeFilter({ marketMinQty: Number.NaN }),
      })
    ).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(
      sizeEntry({
        ...validBase,
        orderType: 'limit',
        filter: makeFilter({ marketMinQty: Number.NaN }),
      })
    ).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(
      sizeEntry({
        ...validBase,
        orderType: 'market',
        filter: makeFilter({ marketStepSize: 0 }),
      })
    ).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });

    expect(
      sizeEntry({
        ...validBase,
        orderType: 'limit',
        filter: makeFilter({ marketStepSize: 0 }),
      })
    ).toEqual({
      ok: false,
      reason: 'invalid_input',
      detail: expect.any(String),
    });
  });

  it('uses marketStepSize and marketMinQty for market orders and ignores them for limit orders', () => {
    const filter = makeFilter({
      stepSize: 0.001,
      minQty: 0.001,
      marketStepSize: 0.01,
      marketMinQty: 0.01,
      minNotional: 5,
    });

    const limitRes = sizeEntry({
      equity: 1000,
      sizeFraction: 0.1,
      leverage: 1,
      price: 70,
      orderType: 'limit',
      filter,
    });

    const marketRes = sizeEntry({
      equity: 1000,
      sizeFraction: 0.1,
      leverage: 1,
      price: 70,
      orderType: 'market',
      filter,
    });

    expect(limitRes.ok).toBe(true);
    expect(marketRes.ok).toBe(true);
    if (!limitRes.ok || !marketRes.ok) return;

    // 100 / 70 = 1.42857...
    // limit uses stepSize 0.001 -> 1.428
    // market uses marketStepSize 0.01 -> 1.42
    expect(limitRes.qty).toBe(1.428);
    expect(marketRes.qty).toBe(1.42);
    expect(limitRes.qty).not.toBe(marketRes.qty);
  });
});
