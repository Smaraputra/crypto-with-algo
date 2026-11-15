// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  applyAllowed,
  applyAllowedExit,
  buildOperatorFlatten,
  consumeOperatorFlatten,
  checkOrder,
  dailyLossStopHit,
  isOperatorFlatten,
  RISK_BLOCK_REASONS,
  type RiskCaps,
  type RiskOrder,
  type RiskPosition,
  type RiskState,
} from './risk';
import type { OrderRole, OrderSide } from './types';

function createBaseFixture(): {
  caps: RiskCaps;
  state: RiskState;
  order: { role: 'entry'; symbol: string; notional: number };
} {
  return {
    caps: {
      maxGrossExposure: 1,
      maxOrderNotional: 100,
      maxOpenPositions: 10,
      dailyLossStop: 0.05,
    },
    state: {
      equity: 1000,
      equityAtDayStart: 1000,
      dayLowEquity: 1000,
      openNotional: 0,
      pendingEntryNotional: 0,
      openPositions: 0,
      pendingEntries: 0,
      paused: false,
      killed: false,
      busySymbols: [],
    },
    order: {
      role: 'entry',
      symbol: 'BTCUSDT',
      notional: 100,
    },
  };
}

describe('checkOrder and dailyLossStopHit', () => {
  it('allows the base case', () => {
    const { caps, state, order } = createBaseFixture();
    const decision = checkOrder(order, state, caps);
    expect(decision).toEqual({ allow: true });
  });

  it('rejects invalid caps with invalid_caps', () => {
    const { caps, state, order } = createBaseFixture();

    const invalidCases: Partial<RiskCaps>[] = [
      { maxGrossExposure: 0 },
      { maxGrossExposure: -1 },
      { maxGrossExposure: Number.NaN },
      { maxOrderNotional: Number.NaN },
      { maxOrderNotional: 0 },
      { maxOrderNotional: -10 },
      { maxOpenPositions: 0 },
      { maxOpenPositions: 1.5 },
      { maxOpenPositions: -2 },
      { dailyLossStop: 0 },
      { dailyLossStop: -0.1 },
      { dailyLossStop: 1.01 },
      { dailyLossStop: Number.NaN },
    ];

    for (const patch of invalidCases) {
      const decision = checkOrder(order, state, { ...caps, ...patch });
      expect(decision.allow).toBe(false);
      if (!decision.allow) {
        expect(decision.reason).toBe('invalid_caps');
        expect(RISK_BLOCK_REASONS).toContain(decision.reason);
        expect(typeof decision.detail).toBe('string');
        expect(decision.detail.length).toBeGreaterThan(0);
      }
    }
  });

  it('rejects invalid state with invalid_state', () => {
    const { caps, state, order } = createBaseFixture();

    const invalidCases: Partial<RiskState>[] = [
      { equity: Number.NaN },
      { equityAtDayStart: Number.NaN },
      { equityAtDayStart: 0 },
      { equityAtDayStart: -1 },
      { dayLowEquity: Number.NaN },
      { openNotional: -1 },
      { openNotional: Number.NaN },
      { pendingEntryNotional: -1 },
      { pendingEntryNotional: Number.NaN },
      { openPositions: 1.5 },
      { openPositions: -1 },
      { pendingEntries: -1 },
      { pendingEntries: 2.2 },
    ];

    for (const patch of invalidCases) {
      const decision = checkOrder(order, { ...state, ...patch }, caps);
      expect(decision.allow).toBe(false);
      if (!decision.allow) {
        expect(decision.reason).toBe('invalid_state');
        expect(RISK_BLOCK_REASONS).toContain(decision.reason);
        expect(typeof decision.detail).toBe('string');
        expect(decision.detail.length).toBeGreaterThan(0);
      }
    }
  });

  it('rejects invalid order with invalid_order', () => {
    const { caps, state, order } = createBaseFixture();

    const invalidNotionals = [0, -5, Number.NaN, Number.POSITIVE_INFINITY];
    for (const notional of invalidNotionals) {
      const decision = checkOrder({ ...order, notional }, state, caps);
      expect(decision.allow).toBe(false);
      if (!decision.allow) {
        expect(decision.reason).toBe('invalid_order');
        expect(RISK_BLOCK_REASONS).toContain(decision.reason);
        expect(typeof decision.detail).toBe('string');
        expect(decision.detail.length).toBeGreaterThan(0);
      }
    }

    const invalidRoleOrder: RiskOrder = {
      role: 'stop' as unknown as OrderRole,
      symbol: 'BTCUSDT',
      notional: 100,
    } as unknown as RiskOrder;
    const decisionRole = checkOrder(invalidRoleOrder, state, caps);
    expect(decisionRole.allow).toBe(false);
    if (!decisionRole.allow) {
      expect(decisionRole.reason).toBe('invalid_order');
      expect(RISK_BLOCK_REASONS).toContain(decisionRole.reason);
    }

    const posLong: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 2, pendingExitQty: 0 };
    const invalidExitQtyZero: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 0, position: posLong };
    const decisionQtyZero = checkOrder(invalidExitQtyZero, state, caps);
    expect(decisionQtyZero.allow).toBe(false);
    if (!decisionQtyZero.allow) {
      expect(decisionQtyZero.reason).toBe('invalid_order');
      expect(RISK_BLOCK_REASONS).toContain(decisionQtyZero.reason);
    }

    const invalidExitQtyNan: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: Number.NaN, position: posLong };
    const decisionQtyNan = checkOrder(invalidExitQtyNan, state, caps);
    expect(decisionQtyNan.allow).toBe(false);
    if (!decisionQtyNan.allow) {
      expect(decisionQtyNan.reason).toBe('invalid_order');
      expect(RISK_BLOCK_REASONS).toContain(decisionQtyNan.reason);
    }

    const invalidExitSide: RiskOrder = {
      role: 'exit',
      symbol: 'BTCUSDT',
      side: 'hold' as unknown as OrderSide,
      qty: 1,
      position: posLong,
    };
    const decisionSide = checkOrder(invalidExitSide, state, caps);
    expect(decisionSide.allow).toBe(false);
    if (!decisionSide.allow) {
      expect(decisionSide.reason).toBe('invalid_order');
      expect(RISK_BLOCK_REASONS).toContain(decisionSide.reason);
    }
  });

  it('killed blocks an entry and an exit', () => {
    const { caps, state, order } = createBaseFixture();
    const killedState: RiskState = { ...state, killed: true };

    const entryDecision = checkOrder(order, killedState, caps);
    expect(entryDecision.allow).toBe(false);
    if (!entryDecision.allow) {
      expect(entryDecision.reason).toBe('killed');
      expect(RISK_BLOCK_REASONS).toContain(entryDecision.reason);
      expect(typeof entryDecision.detail).toBe('string');
      expect(entryDecision.detail.length).toBeGreaterThan(0);
    }

    const posLong: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 2, pendingExitQty: 0 };
    const exitOrder: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posLong };
    const exitDecision = checkOrder(exitOrder, killedState, caps);
    expect(exitDecision.allow).toBe(false);
    if (!exitDecision.allow) {
      expect(exitDecision.reason).toBe('killed');
      expect(RISK_BLOCK_REASONS).toContain(exitDecision.reason);
      expect(typeof exitDecision.detail).toBe('string');
      expect(exitDecision.detail.length).toBeGreaterThan(0);
    }
  });

  it('flags fail closed for killed and paused', () => {
    const { caps, state, order } = createBaseFixture();
    const posLong: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 2, pendingExitQty: 0 };
    const reducingExit: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posLong };

    const invalidKilledValues = [undefined, null, 'no'];
    for (const val of invalidKilledValues) {
      const badKilledState: RiskState = { ...state, killed: val as unknown as boolean };
      const entryDec = checkOrder(order, badKilledState, caps);
      expect(entryDec.allow).toBe(false);
      if (!entryDec.allow) {
        expect(entryDec.reason).toBe('killed');
      }

      const exitDec = checkOrder(reducingExit, badKilledState, caps);
      expect(exitDec.allow).toBe(false);
      if (!exitDec.allow) {
        expect(exitDec.reason).toBe('killed');
      }
    }

    const badPausedState: RiskState = { ...state, paused: undefined as unknown as boolean };
    const entryPausedDec = checkOrder(order, badPausedState, caps);
    expect(entryPausedDec.allow).toBe(false);
    if (!entryPausedDec.allow) {
      expect(entryPausedDec.reason).toBe('paused');
    }

    const exitPausedDec = checkOrder(reducingExit, badPausedState, caps);
    expect(exitPausedDec).toEqual({ allow: true });
  });

  it('enforces exit rules: position validation and reduction', () => {
    const { caps, state } = createBaseFixture();
    const posLong: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 2, pendingExitQty: 0 };

    // sell 2 allowed
    expect(checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 2, position: posLong }, state, caps)).toEqual({
      allow: true,
    });
    // sell 1 allowed
    expect(checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posLong }, state, caps)).toEqual({
      allow: true,
    });
    // sell 2.0000001 gives exit_not_reducing
    const overLong = checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 2.0000001, position: posLong }, state, caps);
    expect(overLong.allow).toBe(false);
    if (!overLong.allow) {
      expect(overLong.reason).toBe('exit_not_reducing');
      expect(RISK_BLOCK_REASONS).toContain(overLong.reason);
    }
    // buy 1 gives exit_not_reducing
    const wrongSide = checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'buy', qty: 1, position: posLong }, state, caps);
    expect(wrongSide.allow).toBe(false);
    if (!wrongSide.allow) {
      expect(wrongSide.reason).toBe('exit_not_reducing');
    }
    // position: null gives exit_not_reducing
    const nullPos = checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: null }, state, caps);
    expect(nullPos.allow).toBe(false);
    if (!nullPos.allow) {
      expect(nullPos.reason).toBe('exit_not_reducing');
    }

    // With pendingExitQty: 1.5
    const posPending: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 2, pendingExitQty: 1.5 };
    // sell 0.5 allowed
    expect(checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 0.5, position: posPending }, state, caps)).toEqual({
      allow: true,
    });
    // sell 0.6 blocked
    const overPending = checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 0.6, position: posPending }, state, caps);
    expect(overPending.allow).toBe(false);
    if (!overPending.allow) {
      expect(overPending.reason).toBe('exit_not_reducing');
    }

    // A short position
    const posShort: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'short', qty: 2, pendingExitQty: 0 };
    // buy 2 allowed
    expect(checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'buy', qty: 2, position: posShort }, state, caps)).toEqual({
      allow: true,
    });
    // sell 1 blocked
    const wrongShort = checkOrder({ role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posShort }, state, caps);
    expect(wrongShort.allow).toBe(false);
    if (!wrongShort.allow) {
      expect(wrongShort.reason).toBe('exit_not_reducing');
    }

    // A position with qty: NaN or pendingExitQty: -1 blocks
    const nanQty = checkOrder(
      { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: Number.NaN, pendingExitQty: 0 } },
      state,
      caps,
    );
    expect(nanQty.allow).toBe(false);
    if (!nanQty.allow) {
      expect(nanQty.reason).toBe('exit_not_reducing');
    }

    const negPending = checkOrder(
      { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 2, pendingExitQty: -1 } },
      state,
      caps,
    );
    expect(negPending.allow).toBe(false);
    if (!negPending.allow) {
      expect(negPending.reason).toBe('exit_not_reducing');
    }
  });

  it('allows a reducing exit when paused, loss stop hit, invalid caps, or NaN equity, and blocks non-reducing', () => {
    const { caps, state } = createBaseFixture();
    const posLong: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 2, pendingExitQty: 0 };
    const reducingExit: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posLong };
    const nonReducingExit: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 3, position: posLong };

    const problemStates: RiskState[] = [
      { ...state, paused: true },
      { ...state, equity: 940, equityAtDayStart: 1000, dayLowEquity: 940 },
      { ...state, equity: Number.NaN },
    ];

    for (const testState of problemStates) {
      expect(checkOrder(reducingExit, testState, caps)).toEqual({ allow: true });
      const blocked = checkOrder(nonReducingExit, testState, caps);
      expect(blocked.allow).toBe(false);
      if (!blocked.allow) {
        expect(blocked.reason).toBe('exit_not_reducing');
      }
    }

    // With invalid caps
    const invalidCaps: RiskCaps = { ...caps, maxGrossExposure: 0, dailyLossStop: Number.NaN };
    expect(checkOrder(reducingExit, state, invalidCaps)).toEqual({ allow: true });
    const blockedCaps = checkOrder(nonReducingExit, state, invalidCaps);
    expect(blockedCaps.allow).toBe(false);
    if (!blockedCaps.allow) {
      expect(blockedCaps.reason).toBe('exit_not_reducing');
    }
  });

  it('paused blocks an entry', () => {
    const { caps, state, order } = createBaseFixture();
    const pausedState: RiskState = { ...state, paused: true };

    const decision = checkOrder(order, pausedState, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('paused');
      expect(RISK_BLOCK_REASONS).toContain(decision.reason);
      expect(typeof decision.detail).toBe('string');
      expect(decision.detail.length).toBeGreaterThan(0);
    }
  });

  it('enforces check order precedence', () => {
    const { caps, state, order } = createBaseFixture();

    // invalid entry with killed: true gives invalid_order
    const invalidEntryAndKilled: RiskOrder = { ...order, notional: -10 };
    const dec1 = checkOrder(invalidEntryAndKilled, { ...state, killed: true }, caps);
    expect(dec1.allow).toBe(false);
    if (!dec1.allow) {
      expect(dec1.reason).toBe('invalid_order');
    }

    // killed: true and paused: true gives killed
    const killedAndPaused: RiskState = { ...state, killed: true, paused: true };
    const dec2 = checkOrder(order, killedAndPaused, caps);
    expect(dec2.allow).toBe(false);
    if (!dec2.allow) {
      expect(dec2.reason).toBe('killed');
    }

    // paused with invalid caps gives invalid_caps for an entry
    const pausedAndInvalidCaps = checkOrder(
      order,
      { ...state, paused: true },
      { ...caps, maxGrossExposure: 0 },
    );
    expect(pausedAndInvalidCaps.allow).toBe(false);
    if (!pausedAndInvalidCaps.allow) {
      expect(pausedAndInvalidCaps.reason).toBe('invalid_caps');
    }
  });

  it('evaluates daily loss stop and latch correctly', () => {
    const { caps, state, order } = createBaseFixture();

    // equityAtDayStart: 1000, equity: 960, dayLowEquity: 940 gives daily_loss_stop
    const hitDecision = checkOrder(
      order,
      { ...state, equityAtDayStart: 1000, equity: 960, dayLowEquity: 940 },
      caps,
    );
    expect(hitDecision.allow).toBe(false);
    if (!hitDecision.allow) {
      expect(hitDecision.reason).toBe('daily_loss_stop');
      expect(RISK_BLOCK_REASONS).toContain(hitDecision.reason);
      expect(typeof hitDecision.detail).toBe('string');
      expect(hitDecision.detail.length).toBeGreaterThan(0);
    }

    // dayLowEquity: 960, equity: 960 is allowed (loss is 40 / 1000 = 0.04 < 0.05)
    const allowedDecision = checkOrder(
      order,
      { ...state, equityAtDayStart: 1000, equity: 960, dayLowEquity: 960 },
      caps,
    );
    expect(allowedDecision).toEqual({ allow: true });

    // dailyLossStopHit with a NaN dayLowEquity is true (fail closed)
    expect(
      dailyLossStopHit(
        { equity: 940, equityAtDayStart: 1000, dayLowEquity: Number.NaN },
        { dailyLossStop: 0.05 },
      ),
    ).toBe(true);

    // equity 950 from 1000 blocks (exactly 5%)
    expect(
      dailyLossStopHit({ equity: 950, equityAtDayStart: 1000, dayLowEquity: 1000 }, { dailyLossStop: 0.05 }),
    ).toBe(true);

    // equity 950.01 does not block
    expect(
      dailyLossStopHit({ equity: 950.01, equityAtDayStart: 1000, dayLowEquity: 1000 }, { dailyLossStop: 0.05 }),
    ).toBe(false);

    // equityAtDayStart 0 triggers fail closed
    expect(
      dailyLossStopHit({ equity: 0, equityAtDayStart: 0, dayLowEquity: 0 }, { dailyLossStop: 0.05 }),
    ).toBe(true);
    expect(
      dailyLossStopHit({ equity: -100, equityAtDayStart: 0, dayLowEquity: -100 }, { dailyLossStop: 0.05 }),
    ).toBe(true);
  });

  it('enforces order_notional_cap with strict comparison', () => {
    const { caps, state } = createBaseFixture();

    const allowedDecision = checkOrder({ role: 'entry', symbol: 'BTCUSDT', notional: 100 }, state, caps);
    expect(allowedDecision).toEqual({ allow: true });

    const blockedDecision = checkOrder({ role: 'entry', symbol: 'BTCUSDT', notional: 100.01 }, state, caps);
    expect(blockedDecision.allow).toBe(false);
    if (!blockedDecision.allow) {
      expect(blockedDecision.reason).toBe('order_notional_cap');
      expect(RISK_BLOCK_REASONS).toContain(blockedDecision.reason);
      expect(typeof blockedDecision.detail).toBe('string');
      expect(blockedDecision.detail.length).toBeGreaterThan(0);
    }
  });

  it('enforces open_positions_cap with strict comparison', () => {
    const { caps, state, order } = createBaseFixture();

    // 6 open + 3 pending + 1 order = 10, cap is 10 -> allowed
    const allowedState: RiskState = {
      ...state,
      openPositions: 6,
      pendingEntries: 3,
    };
    expect(checkOrder(order, allowedState, caps)).toEqual({ allow: true });

    // 6 open + 4 pending + 1 order = 11, cap is 10 -> blocked
    const blockedState: RiskState = {
      ...state,
      openPositions: 6,
      pendingEntries: 4,
    };
    const decision = checkOrder(order, blockedState, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('open_positions_cap');
      expect(RISK_BLOCK_REASONS).toContain(decision.reason);
      expect(typeof decision.detail).toBe('string');
      expect(decision.detail.length).toBeGreaterThan(0);
    }
  });

  it('enforces gross_exposure_cap with strict comparison and allows with higher cap', () => {
    const { caps, state } = createBaseFixture();

    // 800 open + 100 pending + 100 order = 1000, equity is 1000, maxGrossExposure is 1.0 -> allowed
    const allowedState: RiskState = {
      ...state,
      openNotional: 800,
      pendingEntryNotional: 100,
    };
    expect(
      checkOrder({ role: 'entry', symbol: 'BTCUSDT', notional: 100 }, allowedState, caps),
    ).toEqual({ allow: true });

    // 800.01 open + 100 pending + 100 order = 1000.01 > 1000 -> blocked
    const blockedState: RiskState = {
      ...state,
      openNotional: 800.01,
      pendingEntryNotional: 100,
    };
    const decision = checkOrder({ role: 'entry', symbol: 'BTCUSDT', notional: 100 }, blockedState, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('gross_exposure_cap');
      expect(RISK_BLOCK_REASONS).toContain(decision.reason);
      expect(typeof decision.detail).toBe('string');
      expect(decision.detail.length).toBeGreaterThan(0);
    }

    // With maxGrossExposure: 2, the same blocked case is allowed
    const higherCapDecision = checkOrder(
      { role: 'entry', symbol: 'BTCUSDT', notional: 100 },
      blockedState,
      { ...caps, maxGrossExposure: 2 },
    );
    expect(higherCapDecision).toEqual({ allow: true });
  });

  it('applyAllowed updates pending state for entry and leaves exit unchanged', () => {
    const { state, caps, order } = createBaseFixture();
    const frozenState = Object.freeze({ ...state });

    // Entry of 100 on base state
    const nextState = applyAllowed(frozenState, order);
    expect(nextState).not.toBe(frozenState);
    expect(nextState.pendingEntryNotional).toBe(100);
    expect(nextState.pendingEntries).toBe(1);
    expect(nextState.busySymbols).toEqual(['BTCUSDT']);
    expect(frozenState.pendingEntryNotional).toBe(0);
    expect(frozenState.pendingEntries).toBe(0);
    expect(frozenState.busySymbols).toEqual([]);

    // Exit returns equal copy
    const posLong: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 2, pendingExitQty: 0 };
    const exitOrder: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posLong };
    const exitNextState = applyAllowed(frozenState, exitOrder);
    expect(exitNextState).not.toBe(frozenState);
    expect(exitNextState).toEqual(frozenState);

    // Sequence: with openPositions: 9 and maxOpenPositions: 10 (second entry on another symbol)
    const seqState: RiskState = { ...state, openPositions: 9, pendingEntries: 0 };
    const firstDecision = checkOrder(order, seqState, caps);
    expect(firstDecision).toEqual({ allow: true });
    const stateAfterFirst = applyAllowed(seqState, order);
    const secondOrder: RiskOrder = { role: 'entry', symbol: 'ETHUSDT', notional: 100 };
    const secondDecision = checkOrder(secondOrder, stateAfterFirst, caps);
    expect(secondDecision.allow).toBe(false);
    if (!secondDecision.allow) {
      expect(secondDecision.reason).toBe('open_positions_cap');
    }
  });

  it('does not mutate its three arguments', () => {
    const { caps, state, order } = createBaseFixture();
    const frozenCaps = Object.freeze({ ...caps });
    const frozenState = Object.freeze({ ...state });
    const frozenOrder = Object.freeze({ ...order });

    expect(() => checkOrder(frozenOrder, frozenState, frozenCaps)).not.toThrow();
    const decision = checkOrder(frozenOrder, frozenState, frozenCaps);
    expect(decision).toEqual({ allow: true });
  });

  it('blocks an exit whose position is undefined instead of throwing', () => {
    const { caps, state } = createBaseFixture();
    const order = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: undefined } as unknown as RiskOrder;
    const decision = checkOrder(order, state, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) expect(decision.reason).toBe('exit_not_reducing');
  });

  it('allows reducing exit within floating point tolerance', () => {
    const { caps, state } = createBaseFixture();
    const pos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 0.3, pendingExitQty: 0.1 };
    const order: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 0.2, position: pos };
    expect(checkOrder(order, state, caps)).toEqual({ allow: true });
  });

  it('blocks exit when pendingExitQty is above qty for any sell quantity', () => {
    const { caps, state } = createBaseFixture();
    const pos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 1.5 };
    const order: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 0.1, position: pos };
    const decision = checkOrder(order, state, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('exit_not_reducing');
      expect(decision.detail).toBe('nothing left to reduce');
    }
  });

  it('blocks dust exit when nothing is left to reduce', () => {
    const { caps, state } = createBaseFixture();
    const pos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 1 };
    const order: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1e-9, position: pos };
    const decision = checkOrder(order, state, caps);
    expect(decision).toEqual({
      allow: false,
      reason: 'exit_not_reducing',
      detail: 'nothing left to reduce',
    });
  });

  it('handles two exits against one position in one tick via applyAllowedExit', () => {
    const { caps, state } = createBaseFixture();
    const pos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const exit1: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: pos };
    expect(checkOrder(exit1, state, caps)).toEqual({ allow: true });

    const posAfter1 = applyAllowedExit(pos, exit1);
    expect(posAfter1.pendingExitQty).toBe(1);

    const exit2: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posAfter1 };
    const dec2 = checkOrder(exit2, state, caps);
    expect(dec2.allow).toBe(false);
    if (!dec2.allow) {
      expect(dec2.reason).toBe('exit_not_reducing');
      expect(dec2.detail).toBe('nothing left to reduce');
    }

    // Two sells of 0.5 are allowed, third is blocked
    const posHalf: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const exitHalf1: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 0.5, position: posHalf };
    expect(checkOrder(exitHalf1, state, caps)).toEqual({ allow: true });
    const posAfterHalf1 = applyAllowedExit(posHalf, exitHalf1);

    const exitHalf2: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 0.5, position: posAfterHalf1 };
    expect(checkOrder(exitHalf2, state, caps)).toEqual({ allow: true });
    const posAfterHalf2 = applyAllowedExit(posAfterHalf1, exitHalf2);

    const exitHalf3: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 0.5, position: posAfterHalf2 };
    const decHalf3 = checkOrder(exitHalf3, state, caps);
    expect(decHalf3.allow).toBe(false);
    if (!decHalf3.allow) {
      expect(decHalf3.reason).toBe('exit_not_reducing');
      expect(decHalf3.detail).toBe('nothing left to reduce');
    }
  });

  it('blocks exit on a closed position', () => {
    const { caps, state } = createBaseFixture();
    const posClosed: RiskPosition = { symbol: 'BTCUSDT', status: 'closed', side: 'long', qty: 1, pendingExitQty: 0 };
    const order: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posClosed };
    const decision = checkOrder(order, state, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('exit_not_reducing');
      expect(decision.detail).toBe('exit requires a valid open position');
    }
  });

  it('blocks exit on symbol mismatch between position and order', () => {
    const { caps, state } = createBaseFixture();
    const posEth: RiskPosition = { symbol: 'ETHUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const orderBtc: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: posEth };
    const decision = checkOrder(orderBtc, state, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('exit_not_reducing');
      expect(decision.detail).toContain('BTCUSDT');
      expect(decision.detail).toContain('ETHUSDT');
    }
  });

  it('blocks entry or exit with empty symbol as invalid_order', () => {
    const { caps, state } = createBaseFixture();
    const badEntry: RiskOrder = { role: 'entry', symbol: '', notional: 100 };
    const decEntry = checkOrder(badEntry, state, caps);
    expect(decEntry.allow).toBe(false);
    if (!decEntry.allow) {
      expect(decEntry.reason).toBe('invalid_order');
      expect(decEntry.detail).toContain('symbol');
    }

    const posLong: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const badExit: RiskOrder = { role: 'exit', symbol: '', side: 'sell', qty: 1, position: posLong };
    const decExit = checkOrder(badExit, state, caps);
    expect(decExit.allow).toBe(false);
    if (!decExit.allow) {
      expect(decExit.reason).toBe('invalid_order');
      expect(decExit.detail).toContain('symbol');
    }
  });

  it('blocks entry on busy symbol with symbol_busy and allows other symbol', () => {
    const { caps, state } = createBaseFixture();
    const busyState: RiskState = { ...state, busySymbols: ['BTCUSDT'] };
    const btcEntry: RiskOrder = { role: 'entry', symbol: 'BTCUSDT', notional: 100 };
    const btcDec = checkOrder(btcEntry, busyState, caps);
    expect(btcDec.allow).toBe(false);
    if (!btcDec.allow) {
      expect(btcDec.reason).toBe('symbol_busy');
      expect(RISK_BLOCK_REASONS).toContain(btcDec.reason);
      expect(btcDec.detail).toContain('BTCUSDT');
    }

    const ethEntry: RiskOrder = { role: 'entry', symbol: 'ETHUSDT', notional: 100 };
    expect(checkOrder(ethEntry, busyState, caps)).toEqual({ allow: true });
  });

  it('blocks two entries on the same symbol in one tick via applyAllowed', () => {
    const { caps, state } = createBaseFixture();
    const initialBusy: readonly string[] = Object.freeze([]);
    const tickState: RiskState = { ...state, busySymbols: initialBusy };
    const entry1: RiskOrder = { role: 'entry', symbol: 'BTCUSDT', notional: 50 };
    expect(checkOrder(entry1, tickState, caps)).toEqual({ allow: true });

    const stateAfter1 = applyAllowed(tickState, entry1);
    expect(stateAfter1.busySymbols).toContain('BTCUSDT');
    expect(initialBusy).toEqual([]);

    const entry2: RiskOrder = { role: 'entry', symbol: 'BTCUSDT', notional: 50 };
    const dec2 = checkOrder(entry2, stateAfter1, caps);
    expect(dec2.allow).toBe(false);
    if (!dec2.allow) {
      expect(dec2.reason).toBe('symbol_busy');
      expect(dec2.detail).toContain('BTCUSDT');
    }
  });

  it('rejects invalid busySymbols for entries and does not block a valid exit', () => {
    const { caps, state } = createBaseFixture();
    const badBusyCases = [null, [1]];
    const validPos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const validExit: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: validPos };
    const entryOrder: RiskOrder = { role: 'entry', symbol: 'BTCUSDT', notional: 100 };

    for (const badBusy of badBusyCases) {
      const badState = { ...state, busySymbols: badBusy as unknown as readonly string[] };
      const entryDec = checkOrder(entryOrder, badState, caps);
      expect(entryDec.allow).toBe(false);
      if (!entryDec.allow) {
        expect(entryDec.reason).toBe('invalid_state');
        expect(entryDec.detail).toContain('busySymbols');
      }
      expect(checkOrder(validExit, badState, caps)).toEqual({ allow: true });
    }
  });

  it('enforces kill rule with exception only for operator flatten', () => {
    const { caps, state } = createBaseFixture();
    const pos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const handExit: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: pos };
    const flattenOrder = buildOperatorFlatten(pos)!;
    expect(flattenOrder).not.toBeNull();
    const spreadCopy: RiskOrder = { ...flattenOrder };

    const killedState: RiskState = { ...state, killed: true };
    const handDec = checkOrder(handExit, killedState, caps);
    expect(handDec.allow).toBe(false);
    if (!handDec.allow) expect(handDec.reason).toBe('killed');

    expect(checkOrder(flattenOrder, killedState, caps)).toEqual({ allow: true });

    const spreadDec = checkOrder(spreadCopy, killedState, caps);
    expect(spreadDec.allow).toBe(false);
    if (!spreadDec.allow) expect(spreadDec.reason).toBe('killed');

    const killedNullState: RiskState = { ...state, killed: null as unknown as boolean };
    const handNullDec = checkOrder(handExit, killedNullState, caps);
    expect(handNullDec.allow).toBe(false);
    if (!handNullDec.allow) expect(handNullDec.reason).toBe('killed');

    expect(checkOrder(flattenOrder, killedNullState, caps)).toEqual({ allow: true });
  });

  it('validates buildOperatorFlatten behavior and freeze guarantees', () => {
    const closedPos: RiskPosition = { symbol: 'BTCUSDT', status: 'closed', side: 'long', qty: 1, pendingExitQty: 0 };
    expect(buildOperatorFlatten(closedPos)).toBeNull();

    const fullyPendingPos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 1 };
    expect(buildOperatorFlatten(fullyPendingPos)).toBeNull();

    const partialPos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0.4 };
    const flatten = buildOperatorFlatten(partialPos);
    expect(flatten).toMatchObject({ role: 'exit', symbol: 'BTCUSDT', side: 'sell' });
    const built = flatten as Extract<RiskOrder, { role: 'exit' }>;
    expect(built.qty).toBeCloseTo(0.6, 12);
    expect(built.position).not.toBeNull();
    expect(Object.isFrozen(built.position)).toBe(true);
    expect(Object.isFrozen(built)).toBe(true);
    expect(isOperatorFlatten(built)).toBe(true);
    expect(isOperatorFlatten({ ...built })).toBe(false);
    // The caller's own object is copied, never frozen.
    expect(Object.isFrozen(partialPos)).toBe(false);
    expect(built.position).not.toBe(partialPos);
  });

  it('builds a buy flatten for a short and allows it while killed', () => {
    const { caps, state } = createBaseFixture();
    const shortPos: RiskPosition = { symbol: 'ETHUSDT', status: 'open', side: 'short', qty: 2, pendingExitQty: 0.5 };
    const flatten = buildOperatorFlatten(shortPos);
    expect(flatten).toMatchObject({ role: 'exit', symbol: 'ETHUSDT', side: 'buy' });
    expect((flatten as Extract<RiskOrder, { role: 'exit' }>).qty).toBeCloseTo(1.5, 12);
    expect(checkOrder(flatten as RiskOrder, { ...state, killed: true }, caps)).toEqual({ allow: true });
  });

  it('a consumed flatten no longer passes a killed check', () => {
    const { caps, state } = createBaseFixture();
    const pos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const flatten = buildOperatorFlatten(pos) as RiskOrder;
    const killed: RiskState = { ...state, killed: true };
    expect(checkOrder(flatten, killed, caps)).toEqual({ allow: true });
    expect(consumeOperatorFlatten(flatten)).toBe(true);
    expect(isOperatorFlatten(flatten)).toBe(false);
    const second = checkOrder(flatten, killed, caps);
    expect(second.allow).toBe(false);
    if (!second.allow) expect(second.reason).toBe('killed');
    expect(consumeOperatorFlatten(flatten)).toBe(false);
    expect(consumeOperatorFlatten({ ...flatten })).toBe(false);
    expect(consumeOperatorFlatten(null as unknown as RiskOrder)).toBe(false);
  });

  it('a patched WeakSet prototype cannot forge the flatten marker', () => {
    const { caps, state } = createBaseFixture();
    const pos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const handExit: RiskOrder = { role: 'exit', symbol: 'BTCUSDT', side: 'sell', qty: 1, position: pos };
    const original = WeakSet.prototype.has;
    WeakSet.prototype.has = () => true;
    try {
      const decision = checkOrder(handExit, { ...state, killed: true }, caps);
      expect(decision.allow).toBe(false);
      if (!decision.allow) expect(decision.reason).toBe('killed');
      expect(isOperatorFlatten(handExit)).toBe(false);
    } finally {
      WeakSet.prototype.has = original;
    }
  });

  it('reads each field of the flatten input once and builds from that snapshot', () => {
    let reads = 0;
    const shifty = {
      symbol: 'BTCUSDT',
      status: 'open',
      side: 'long',
      pendingExitQty: 0,
      get qty() {
        reads += 1;
        return reads === 1 ? 1 : 100;
      },
    } as unknown as RiskPosition;
    const flatten = buildOperatorFlatten(shifty) as Extract<RiskOrder, { role: 'exit' }>;
    expect(reads).toBe(1);
    expect(flatten.qty).toBe(1);
    expect(flatten.position?.qty).toBe(1);
    // Extra fields of the input are not carried into the frozen copy.
    const withExtra = {
      symbol: 'BTCUSDT',
      status: 'open',
      side: 'long',
      qty: 1,
      pendingExitQty: 0,
      exitPlan: { a: 1 },
    } as unknown as RiskPosition;
    const fromExtra = buildOperatorFlatten(withExtra) as Extract<RiskOrder, { role: 'exit' }>;
    expect(Object.keys(fromExtra.position as object).sort()).toEqual([
      'pendingExitQty',
      'qty',
      'side',
      'status',
      'symbol',
    ]);
    expect(buildOperatorFlatten(null as unknown as RiskPosition)).toBeNull();
  });

  it('rejects a symbol that is not upper-case alphanumeric', () => {
    const { caps, state } = createBaseFixture();
    for (const symbol of ['btcusdt', 'BTCUSDT ', 'BTC/USDT', 'B']) {
      const decision = checkOrder({ role: 'entry', symbol, notional: 100 }, state, caps);
      expect(decision.allow).toBe(false);
      if (!decision.allow) expect(decision.reason).toBe('invalid_order');
    }
    const lower: RiskPosition = { symbol: 'btcusdt', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    expect(buildOperatorFlatten(lower)).toBeNull();
  });

  it('applyAllowedExit ignores an exit on another symbol', () => {
    const btc: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const ethExit: RiskOrder = { role: 'exit', symbol: 'ETHUSDT', side: 'sell', qty: 5, position: null };
    const after = applyAllowedExit(btc, ethExit);
    expect(after.pendingExitQty).toBe(0);
    expect(after).not.toBe(btc);
  });

  it('dailyLossStopHit fails closed on every broken input', () => {
    const good = { equity: 1000, equityAtDayStart: 1000, dayLowEquity: 1000 };
    expect(dailyLossStopHit(good, { dailyLossStop: 0.05 })).toBe(false);
    expect(dailyLossStopHit({ ...good, equityAtDayStart: Number.NaN }, { dailyLossStop: 0.05 })).toBe(true);
    expect(
      dailyLossStopHit({ ...good, equityAtDayStart: Number.POSITIVE_INFINITY }, { dailyLossStop: 0.05 })
    ).toBe(true);
    expect(dailyLossStopHit({ ...good, dayLowEquity: Number.NaN }, { dailyLossStop: 0.05 })).toBe(true);
    expect(dailyLossStopHit(good, { dailyLossStop: Number.NaN })).toBe(true);
    expect(dailyLossStopHit(null as never, { dailyLossStop: 0.05 })).toBe(true);
    expect(dailyLossStopHit(good, null as never)).toBe(true);
  });

  it('allows an operator flatten when paused or when equity is NaN', () => {
    const { caps, state } = createBaseFixture();
    const pos: RiskPosition = { symbol: 'BTCUSDT', status: 'open', side: 'long', qty: 1, pendingExitQty: 0 };
    const flatten = buildOperatorFlatten(pos)!;

    const pausedState: RiskState = { ...state, paused: true };
    expect(checkOrder(flatten, pausedState, caps)).toEqual({ allow: true });

    const nanEquityState: RiskState = { ...state, equity: Number.NaN };
    expect(checkOrder(flatten, nanEquityState, caps)).toEqual({ allow: true });
  });

  it('fails closed on invalid inputs and calculates correct percentages in dailyLossStopHit', () => {
    expect(dailyLossStopHit({ equity: Number.NaN, equityAtDayStart: 1000, dayLowEquity: 1000 }, { dailyLossStop: 0.05 })).toBe(true);
    expect(dailyLossStopHit({ equity: 1000, equityAtDayStart: 0, dayLowEquity: 1000 }, { dailyLossStop: 0.05 })).toBe(true);
    expect(dailyLossStopHit({ equity: 1000, equityAtDayStart: 1000, dayLowEquity: 1000 }, { dailyLossStop: 0 })).toBe(true);
    expect(dailyLossStopHit({ equity: 1000, equityAtDayStart: 1000, dayLowEquity: 1000 }, { dailyLossStop: 1.5 })).toBe(true);
    expect(dailyLossStopHit({ equity: 951, equityAtDayStart: 1000, dayLowEquity: 951 }, { dailyLossStop: 0.05 })).toBe(false);
    expect(dailyLossStopHit({ equity: 950, equityAtDayStart: 1000, dayLowEquity: 950 }, { dailyLossStop: 0.05 })).toBe(true);
    expect(dailyLossStopHit({ equity: 1000, equityAtDayStart: 1000, dayLowEquity: 950 }, { dailyLossStop: 0.05 })).toBe(true);
  });
});
