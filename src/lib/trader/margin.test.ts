import { describe, expect, it } from 'vitest';
import {
  bookAccount,
  fundingPayment,
  initialMargin,
  isLiquidated,
  liquidationDistance,
  liquidationFee,
  liquidationPrice,
  MAX_LEVERAGE,
  realisedPnlOnClose,
  unrealisedPnl,
  validateMarginConfig,
  type MarginConfig,
  type PositionMark,
} from './margin';
import type { PositionSide } from './types';

describe('validateMarginConfig', () => {
  it('accepts valid configurations', () => {
    expect(() =>
      validateMarginConfig({
        leverage: 1,
        maintenanceMarginRate: 0.01,
        liquidationFeeRate: 0.0125,
      }),
    ).not.toThrow();

    expect(() =>
      validateMarginConfig({
        leverage: 20,
        maintenanceMarginRate: 0.01,
        liquidationFeeRate: 0,
      }),
    ).not.toThrow();
  });

  it('throws RangeError naming leverage for invalid leverage values', () => {
    const validBase: MarginConfig = {
      leverage: 1,
      maintenanceMarginRate: 0.01,
      liquidationFeeRate: 0.01,
    };

    expect(() =>
      validateMarginConfig({ ...validBase, leverage: 0.5 }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, leverage: 0.5 }),
    ).toThrow(/leverage/);

    expect(() =>
      validateMarginConfig({ ...validBase, leverage: 21 }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, leverage: 21 }),
    ).toThrow(/leverage/);

    expect(() =>
      validateMarginConfig({ ...validBase, leverage: NaN }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, leverage: NaN }),
    ).toThrow(/leverage/);
  });

  it('throws RangeError naming maintenanceMarginRate for invalid rates', () => {
    const validBase: MarginConfig = {
      leverage: 1,
      maintenanceMarginRate: 0.01,
      liquidationFeeRate: 0.01,
    };

    expect(() =>
      validateMarginConfig({ ...validBase, maintenanceMarginRate: 0 }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, maintenanceMarginRate: 0 }),
    ).toThrow(/maintenanceMarginRate/);

    expect(() =>
      validateMarginConfig({ ...validBase, maintenanceMarginRate: 0.5 }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, maintenanceMarginRate: 0.5 }),
    ).toThrow(/maintenanceMarginRate/);

    expect(() =>
      validateMarginConfig({ ...validBase, maintenanceMarginRate: NaN }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, maintenanceMarginRate: NaN }),
    ).toThrow(/maintenanceMarginRate/);
  });

  it('throws RangeError naming liquidationFeeRate for invalid fee rates', () => {
    const validBase: MarginConfig = {
      leverage: 1,
      maintenanceMarginRate: 0.01,
      liquidationFeeRate: 0.01,
    };

    expect(() =>
      validateMarginConfig({ ...validBase, liquidationFeeRate: -0.01 }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, liquidationFeeRate: -0.01 }),
    ).toThrow(/liquidationFeeRate/);

    expect(() =>
      validateMarginConfig({ ...validBase, liquidationFeeRate: 0.11 }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, liquidationFeeRate: 0.11 }),
    ).toThrow(/liquidationFeeRate/);

    expect(() =>
      validateMarginConfig({ ...validBase, liquidationFeeRate: NaN }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({ ...validBase, liquidationFeeRate: NaN }),
    ).toThrow(/liquidationFeeRate/);
  });

  it('throws RangeError when 1 / leverage is not greater than maintenanceMarginRate', () => {
    expect(() =>
      validateMarginConfig({
        leverage: 20,
        maintenanceMarginRate: 0.05,
        liquidationFeeRate: 0.01,
      }),
    ).toThrow(RangeError);
    expect(() =>
      validateMarginConfig({
        leverage: 20,
        maintenanceMarginRate: 0.05,
        liquidationFeeRate: 0.01,
      }),
    ).toThrow(/maintenanceMarginRate/);
  });

  it('exports MAX_LEVERAGE as 20', () => {
    expect(MAX_LEVERAGE).toBe(20);
  });
});

describe('unrealisedPnl', () => {
  it('calculates unrealised pnl for long positions', () => {
    expect(unrealisedPnl('long', 2, 100, 110)).toBeCloseTo(20, 9);
    expect(unrealisedPnl('long', 2, 100, 90)).toBeCloseTo(-20, 9);
  });

  it('calculates unrealised pnl for short positions', () => {
    expect(unrealisedPnl('short', 2, 100, 110)).toBeCloseTo(-20, 9);
    expect(unrealisedPnl('short', 2, 100, 90)).toBeCloseTo(20, 9);
  });

  it('throws RangeError for invalid side, qty, entryPrice, or markPrice', () => {
    expect(() =>
      unrealisedPnl('buy' as unknown as PositionSide, 2, 100, 110),
    ).toThrow(RangeError);
    expect(() =>
      unrealisedPnl('buy' as unknown as PositionSide, 2, 100, 110),
    ).toThrow(/side/);

    expect(() => unrealisedPnl('long', 0, 100, 110)).toThrow(RangeError);
    expect(() => unrealisedPnl('long', 0, 100, 110)).toThrow(/qty/);

    expect(() => unrealisedPnl('long', -1, 100, 110)).toThrow(RangeError);
    expect(() => unrealisedPnl('long', -1, 100, 110)).toThrow(/qty/);

    expect(() => unrealisedPnl('long', 2, 0, 110)).toThrow(RangeError);
    expect(() => unrealisedPnl('long', 2, 0, 110)).toThrow(/entryPrice/);

    expect(() => unrealisedPnl('long', 2, 100, NaN)).toThrow(RangeError);
    expect(() => unrealisedPnl('long', 2, 100, NaN)).toThrow(/markPrice/);
  });
});

describe('initialMargin', () => {
  it('calculates initial margin across leverage levels', () => {
    expect(initialMargin(2, 100, 1)).toBeCloseTo(200, 9);
    expect(initialMargin(2, 100, 5)).toBeCloseTo(40, 9);
  });

  it('throws RangeError for invalid qty, entryPrice, or leverage', () => {
    expect(() => initialMargin(0, 100, 1)).toThrow(RangeError);
    expect(() => initialMargin(0, 100, 1)).toThrow(/qty/);

    expect(() => initialMargin(2, 0, 1)).toThrow(RangeError);
    expect(() => initialMargin(2, 0, 1)).toThrow(/entryPrice/);

    expect(() => initialMargin(2, 100, 0)).toThrow(RangeError);
    expect(() => initialMargin(2, 100, 0)).toThrow(/leverage/);

    expect(() => initialMargin(2, 100, 21)).toThrow(RangeError);
    expect(() => initialMargin(2, 100, 21)).toThrow(/leverage/);

    expect(() => initialMargin(2, 100, NaN)).toThrow(RangeError);
    expect(() => initialMargin(2, 100, NaN)).toThrow(/leverage/);
  });
});

describe('liquidationPrice', () => {
  const mmr01: MarginConfig = {
    leverage: 1,
    maintenanceMarginRate: 0.01,
    liquidationFeeRate: 0.01,
  };

  it('returns null for a 1x long position', () => {
    expect(liquidationPrice('long', 100, mmr01)).toBeNull();
  });

  it('calculates isolated liquidation price for short at 1x leverage', () => {
    const expected = (100 * 2) / 1.01;
    const res = liquidationPrice('short', 100, mmr01);
    expect(res).not.toBeNull();
    expect(res!).toBeCloseTo(expected, 9);
  });

  it('calculates isolated liquidation price for long and short at 5x leverage', () => {
    const config5x: MarginConfig = { ...mmr01, leverage: 5 };

    const expectedLong = (100 * 0.8) / 0.99;
    const resLong = liquidationPrice('long', 100, config5x);
    expect(resLong).not.toBeNull();
    expect(resLong!).toBeCloseTo(expectedLong, 9);

    const expectedShort = (100 * 1.2) / 1.01;
    const resShort = liquidationPrice('short', 100, config5x);
    expect(resShort).not.toBeNull();
    expect(resShort!).toBeCloseTo(expectedShort, 9);
  });

  it('calculates isolated liquidation price for long at 20x leverage', () => {
    const config20x: MarginConfig = { ...mmr01, leverage: 20 };
    const expectedLong = (100 * 0.95) / 0.99;
    const res = liquidationPrice('long', 100, config20x);
    expect(res).not.toBeNull();
    expect(res!).toBeCloseTo(expectedLong, 9);
  });

  it('throws RangeError for invalid side, entryPrice, or config', () => {
    expect(() =>
      liquidationPrice('invalid' as unknown as PositionSide, 100, mmr01),
    ).toThrow(RangeError);
    expect(() =>
      liquidationPrice('invalid' as unknown as PositionSide, 100, mmr01),
    ).toThrow(/side/);

    expect(() => liquidationPrice('long', 0, mmr01)).toThrow(RangeError);
    expect(() => liquidationPrice('long', 0, mmr01)).toThrow(/entryPrice/);

    expect(() =>
      liquidationPrice('long', 100, { ...mmr01, leverage: 0.5 }),
    ).toThrow(RangeError);
  });
});

describe('isLiquidated', () => {
  it('correctly assesses liquidation condition for long and short positions', () => {
    expect(isLiquidated('long', 80.8, 80.8)).toBe(true);
    expect(isLiquidated('long', 80.7, 80.8)).toBe(true);
    expect(isLiquidated('long', 80.9, 80.8)).toBe(false);

    expect(isLiquidated('short', 118.8, 118.8)).toBe(true);
    expect(isLiquidated('short', 118.9, 118.8)).toBe(true);
    expect(isLiquidated('short', 118.7, 118.8)).toBe(false);
  });

  it('returns false when liquidation price is null', () => {
    expect(isLiquidated('long', 50, null)).toBe(false);
    expect(isLiquidated('short', 200, null)).toBe(false);
  });

  it('throws RangeError for invalid side, markPrice, or invalid liq', () => {
    expect(() =>
      isLiquidated('sell' as unknown as PositionSide, 100, 80),
    ).toThrow(RangeError);
    expect(() =>
      isLiquidated('sell' as unknown as PositionSide, 100, 80),
    ).toThrow(/side/);

    expect(() => isLiquidated('long', 0, 80)).toThrow(RangeError);
    expect(() => isLiquidated('long', 0, 80)).toThrow(/markPrice/);

    expect(() => isLiquidated('long', 100, -5)).toThrow(RangeError);
    expect(() => isLiquidated('long', 100, -5)).toThrow(/liq/);

    expect(() => isLiquidated('long', 100, NaN)).toThrow(RangeError);
    expect(() => isLiquidated('long', 100, NaN)).toThrow(/liq/);
  });
});

describe('liquidationDistance', () => {
  it('calculates fractional distance from mark to liquidation price', () => {
    const distLong = liquidationDistance('long', 100, 80);
    expect(distLong).not.toBeNull();
    expect(distLong!).toBeCloseTo(0.2, 9);

    const distShort = liquidationDistance('short', 100, 120);
    expect(distShort).not.toBeNull();
    expect(distShort!).toBeCloseTo(0.2, 9);
  });

  it('returns null when liquidation price is null', () => {
    expect(liquidationDistance('long', 100, null)).toBeNull();
    expect(liquidationDistance('short', 100, null)).toBeNull();
  });

  it('returns negative value once liquidated', () => {
    const dist = liquidationDistance('long', 70, 80);
    expect(dist).not.toBeNull();
    expect(dist!).toBeCloseTo((70 - 80) / 70, 9);
    expect(dist!).toBeLessThan(0);
  });

  it('throws RangeError for invalid side, markPrice, or invalid liq', () => {
    expect(() =>
      liquidationDistance('unknown' as unknown as PositionSide, 100, 80),
    ).toThrow(RangeError);
    expect(() =>
      liquidationDistance('unknown' as unknown as PositionSide, 100, 80),
    ).toThrow(/side/);

    expect(() => liquidationDistance('long', -1, 80)).toThrow(RangeError);
    expect(() => liquidationDistance('long', -1, 80)).toThrow(/markPrice/);

    expect(() => liquidationDistance('long', 100, 0)).toThrow(RangeError);
    expect(() => liquidationDistance('long', 100, 0)).toThrow(/liq/);
  });
});

describe('fundingPayment', () => {
  it('calculates funding payment with positive and negative funding rates', () => {
    expect(fundingPayment('long', 2, 100, 0.0001)).toBeCloseTo(0.02, 9);
    expect(fundingPayment('short', 2, 100, 0.0001)).toBeCloseTo(-0.02, 9);

    expect(fundingPayment('long', 2, 100, -0.0001)).toBeCloseTo(-0.02, 9);
    expect(fundingPayment('short', 2, 100, -0.0001)).toBeCloseTo(0.02, 9);
  });

  it('returns zero for rate 0', () => {
    expect(fundingPayment('long', 2, 100, 0)).toBe(0);
    expect(fundingPayment('short', 2, 100, 0)).toBe(0);
  });

  it('throws RangeError for invalid side, qty, markPrice, or non-finite rate', () => {
    expect(() =>
      fundingPayment('long' as PositionSide, 0, 100, 0.0001),
    ).toThrow(RangeError);
    expect(() =>
      fundingPayment('long' as PositionSide, 0, 100, 0.0001),
    ).toThrow(/qty/);

    expect(() =>
      fundingPayment('long' as PositionSide, 2, 0, 0.0001),
    ).toThrow(RangeError);
    expect(() =>
      fundingPayment('long' as PositionSide, 2, 0, 0.0001),
    ).toThrow(/markPrice/);

    expect(() =>
      fundingPayment('long' as PositionSide, 2, 100, NaN),
    ).toThrow(RangeError);
    expect(() =>
      fundingPayment('long' as PositionSide, 2, 100, NaN),
    ).toThrow(/rate/);
  });
});

describe('realisedPnlOnClose', () => {
  it('calculates realised pnl on close deducting fees and funding', () => {
    const longPnl = realisedPnlOnClose('long', 2, 100, 110, 0.3, 0.05);
    expect(longPnl).toBeCloseTo(19.65, 9);

    const shortPnl = realisedPnlOnClose('short', 2, 100, 110, 0.3, -0.05);
    expect(shortPnl).toBeCloseTo(-20.25, 9);
  });

  it('throws RangeError for invalid parameters', () => {
    expect(() =>
      realisedPnlOnClose('long', 0, 100, 110, 0.3, 0.05),
    ).toThrow(RangeError);
    expect(() =>
      realisedPnlOnClose('long', 0, 100, 110, 0.3, 0.05),
    ).toThrow(/qty/);

    expect(() =>
      realisedPnlOnClose('long', 2, -10, 110, 0.3, 0.05),
    ).toThrow(RangeError);
    expect(() =>
      realisedPnlOnClose('long', 2, -10, 110, 0.3, 0.05),
    ).toThrow(/entryPrice/);

    expect(() =>
      realisedPnlOnClose('long', 2, 100, 0, 0.3, 0.05),
    ).toThrow(RangeError);
    expect(() =>
      realisedPnlOnClose('long', 2, 100, 0, 0.3, 0.05),
    ).toThrow(/exitPrice/);

    expect(() =>
      realisedPnlOnClose('long', 2, 100, 110, NaN, 0.05),
    ).toThrow(RangeError);
    expect(() =>
      realisedPnlOnClose('long', 2, 100, 110, NaN, 0.05),
    ).toThrow(/fees/);

    expect(() =>
      realisedPnlOnClose('long', 2, 100, 110, 0.3, Infinity),
    ).toThrow(RangeError);
    expect(() =>
      realisedPnlOnClose('long', 2, 100, 110, 0.3, Infinity),
    ).toThrow(/funding/);
  });
});

describe('liquidationFee', () => {
  it('calculates liquidation fee on notional at liquidation price', () => {
    const config: MarginConfig = {
      leverage: 5,
      maintenanceMarginRate: 0.01,
      liquidationFeeRate: 0.0125,
    };
    expect(liquidationFee(2, 80, config)).toBeCloseTo(2, 9);
  });

  it('throws RangeError for invalid qty, liq, or config', () => {
    const config: MarginConfig = {
      leverage: 5,
      maintenanceMarginRate: 0.01,
      liquidationFeeRate: 0.0125,
    };

    expect(() => liquidationFee(0, 80, config)).toThrow(RangeError);
    expect(() => liquidationFee(0, 80, config)).toThrow(/qty/);

    expect(() => liquidationFee(2, 0, config)).toThrow(RangeError);
    expect(() => liquidationFee(2, 0, config)).toThrow(/liq/);

    expect(() =>
      liquidationFee(2, 80, { ...config, liquidationFeeRate: -0.01 }),
    ).toThrow(RangeError);
  });
});

describe('bookAccount', () => {
  it('computes account values when no open positions exist', () => {
    const account = bookAccount(1000, 0, []);
    expect(account).toEqual({
      walletBalance: 1000,
      unrealisedPnl: 0,
      equity: 1000,
      openNotional: 0,
      marginUsed: 0,
      freeMargin: 1000,
      effectiveLeverage: 0,
    });
  });

  it('computes account values for open positions with fees and funding', () => {
    const openPositions: PositionMark[] = [
      {
        side: 'long',
        qty: 1,
        entryPrice: 100,
        markPrice: 104,
        feesPaid: 0.05,
        fundingPaid: 0.01,
        leverage: 1,
      },
      {
        side: 'short',
        qty: 2,
        entryPrice: 50,
        markPrice: 51,
        feesPaid: 0.05,
        fundingPaid: -0.02,
        leverage: 1,
      },
    ];

    const account = bookAccount(1000, -12.5, openPositions);

    expect(account.walletBalance).toBeCloseTo(987.41, 9);
    expect(account.unrealisedPnl).toBeCloseTo(2, 9);
    expect(account.equity).toBeCloseTo(989.41, 9);
    expect(account.openNotional).toBeCloseTo(206, 9);
    expect(account.marginUsed).toBeCloseTo(200, 9);
    expect(account.freeMargin).toBeCloseTo(789.41, 9);
    expect(account.effectiveLeverage).not.toBeNull();
    expect(account.effectiveLeverage!).toBeCloseTo(206 / 989.41, 9);
  });

  it('counts qty * entryPrice / leverage towards marginUsed for leverage > 1', () => {
    const openPositions: PositionMark[] = [
      {
        side: 'long',
        qty: 2,
        entryPrice: 100,
        markPrice: 100,
        feesPaid: 0,
        fundingPaid: 0,
        leverage: 5,
      },
    ];

    const account = bookAccount(1000, 0, openPositions);
    expect(account.marginUsed).toBeCloseTo(40, 9);
  });

  it('returns null for effectiveLeverage when equity is at or below 0', () => {
    const zeroEquityAccount = bookAccount(1000, -1000, []);
    expect(zeroEquityAccount.equity).toBe(0);
    expect(zeroEquityAccount.effectiveLeverage).toBeNull();

    const negativeEquityAccount = bookAccount(1000, -1200, []);
    expect(negativeEquityAccount.equity).toBe(-200);
    expect(negativeEquityAccount.effectiveLeverage).toBeNull();

    const openPosNegativeEquity: PositionMark[] = [
      {
        side: 'long',
        qty: 10,
        entryPrice: 100,
        markPrice: 10,
        feesPaid: 0,
        fundingPaid: 0,
        leverage: 1,
      },
    ];
    const openAccount = bookAccount(500, 0, openPosNegativeEquity);
    expect(openAccount.equity).toBe(-400);
    expect(openAccount.effectiveLeverage).toBeNull();
  });

  it('throws RangeError for invalid startBalance, realisedClosed, or position fields', () => {
    expect(() => bookAccount(0, 0, [])).toThrow(RangeError);
    expect(() => bookAccount(0, 0, [])).toThrow(/startBalance/);

    expect(() => bookAccount(-100, 0, [])).toThrow(RangeError);
    expect(() => bookAccount(-100, 0, [])).toThrow(/startBalance/);

    expect(() => bookAccount(1000, NaN, [])).toThrow(RangeError);
    expect(() => bookAccount(1000, NaN, [])).toThrow(/realisedClosed/);

    expect(() =>
      bookAccount(1000, 0, [
        {
          side: 'long',
          qty: -1,
          entryPrice: 100,
          markPrice: 100,
          feesPaid: 0,
          fundingPaid: 0,
          leverage: 1,
        },
      ]),
    ).toThrow(RangeError);
    expect(() =>
      bookAccount(1000, 0, [
        {
          side: 'long',
          qty: -1,
          entryPrice: 100,
          markPrice: 100,
          feesPaid: 0,
          fundingPaid: 0,
          leverage: 1,
        },
      ]),
    ).toThrow(/qty/);

    expect(() =>
      bookAccount(1000, 0, [
        {
          side: 'long',
          qty: 1,
          entryPrice: 0,
          markPrice: 100,
          feesPaid: 0,
          fundingPaid: 0,
          leverage: 1,
        },
      ]),
    ).toThrow(RangeError);
    expect(() =>
      bookAccount(1000, 0, [
        {
          side: 'long',
          qty: 1,
          entryPrice: 0,
          markPrice: 100,
          feesPaid: 0,
          fundingPaid: 0,
          leverage: 1,
        },
      ]),
    ).toThrow(/entryPrice/);

    expect(() =>
      bookAccount(1000, 0, [
        {
          side: 'long',
          qty: 1,
          entryPrice: 100,
          markPrice: 100,
          feesPaid: 0,
          fundingPaid: 0,
          leverage: 25,
        },
      ]),
    ).toThrow(RangeError);
    expect(() =>
      bookAccount(1000, 0, [
        {
          side: 'long',
          qty: 1,
          entryPrice: 100,
          markPrice: 100,
          feesPaid: 0,
          fundingPaid: 0,
          leverage: 25,
        },
      ]),
    ).toThrow(/leverage/);
  });
});
