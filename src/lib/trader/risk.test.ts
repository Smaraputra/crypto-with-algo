// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  checkOrder,
  dailyLossStopHit,
  RISK_BLOCK_REASONS,
  type RiskCaps,
  type RiskOrder,
  type RiskState,
} from './risk';
import type { OrderRole } from './types';

function createBaseFixture(): { caps: RiskCaps; state: RiskState; order: RiskOrder } {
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
      openNotional: 0,
      pendingEntryNotional: 0,
      openPositions: 0,
      pendingEntries: 0,
      paused: false,
      killed: false,
    },
    order: {
      role: 'entry',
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
      notional: 100,
    };
    const decision = checkOrder(invalidRoleOrder, state, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('invalid_order');
      expect(RISK_BLOCK_REASONS).toContain(decision.reason);
      expect(typeof decision.detail).toBe('string');
      expect(decision.detail.length).toBeGreaterThan(0);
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

    const exitOrder: RiskOrder = { role: 'exit', notional: 100 };
    const exitDecision = checkOrder(exitOrder, killedState, caps);
    expect(exitDecision.allow).toBe(false);
    if (!exitDecision.allow) {
      expect(exitDecision.reason).toBe('killed');
      expect(RISK_BLOCK_REASONS).toContain(exitDecision.reason);
      expect(typeof exitDecision.detail).toBe('string');
      expect(exitDecision.detail.length).toBeGreaterThan(0);
    }
  });

  it('allows an exit when paused, loss stop hit, zero equity, and caps exceeded', () => {
    const { caps } = createBaseFixture();
    const extremeState: RiskState = {
      equity: 0,
      equityAtDayStart: 1000,
      openNotional: 5000,
      pendingEntryNotional: 2000,
      openPositions: 20,
      pendingEntries: 10,
      paused: true,
      killed: false,
    };
    const largeExitOrder: RiskOrder = { role: 'exit', notional: 500 };

    const decision = checkOrder(largeExitOrder, extremeState, caps);
    expect(decision).toEqual({ allow: true });
  });

  it('allows an exit even when the caps or the book state are invalid, and still blocks it when killed', () => {
    const { caps, state } = createBaseFixture();
    const exit: RiskOrder = { role: 'exit', notional: 50 };
    expect(checkOrder(exit, { ...state, equity: NaN, openNotional: -1 }, caps)).toEqual({ allow: true });
    expect(checkOrder(exit, state, { ...caps, maxGrossExposure: 0, dailyLossStop: NaN })).toEqual({ allow: true });
    const killed = checkOrder(exit, { ...state, equity: NaN, killed: true }, caps);
    expect(killed.allow).toBe(false);
    if (!killed.allow) expect(killed.reason).toBe('killed');
    // An entry with the same broken inputs is refused.
    const entry = checkOrder({ role: 'entry', notional: 50 }, { ...state, equity: NaN }, caps);
    expect(entry.allow).toBe(false);
    if (!entry.allow) expect(entry.reason).toBe('invalid_state');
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

    // killed and paused both true gives killed
    const killedAndPaused: RiskState = { ...state, killed: true, paused: true };
    const dec1 = checkOrder(order, killedAndPaused, caps);
    expect(dec1.allow).toBe(false);
    if (!dec1.allow) {
      expect(dec1.reason).toBe('killed');
    }

    // paused and loss stop both hit gives paused
    const pausedAndLossStop: RiskState = {
      ...state,
      paused: true,
      equity: 900,
      equityAtDayStart: 1000,
    };
    const dec2 = checkOrder(order, pausedAndLossStop, caps);
    expect(dec2.allow).toBe(false);
    if (!dec2.allow) {
      expect(dec2.reason).toBe('paused');
    }

    // invalid order with killed true gives invalid_order
    const invalidOrderAndKilled: RiskOrder = { ...order, notional: -10 };
    const dec3 = checkOrder(invalidOrderAndKilled, { ...state, killed: true }, caps);
    expect(dec3.allow).toBe(false);
    if (!dec3.allow) {
      expect(dec3.reason).toBe('invalid_order');
    }
  });

  it('evaluates daily loss stop correctly', () => {
    const { caps, state, order } = createBaseFixture();

    // equity 950 from 1000 blocks (exactly 5%)
    expect(
      dailyLossStopHit({ equity: 950, equityAtDayStart: 1000 }, { dailyLossStop: 0.05 }),
    ).toBe(true);
    const hitDecision = checkOrder(order, { ...state, equity: 950, equityAtDayStart: 1000 }, caps);
    expect(hitDecision.allow).toBe(false);
    if (!hitDecision.allow) {
      expect(hitDecision.reason).toBe('daily_loss_stop');
      expect(RISK_BLOCK_REASONS).toContain(hitDecision.reason);
      expect(typeof hitDecision.detail).toBe('string');
      expect(hitDecision.detail.length).toBeGreaterThan(0);
    }

    // equity 950.01 does not block
    expect(
      dailyLossStopHit({ equity: 950.01, equityAtDayStart: 1000 }, { dailyLossStop: 0.05 }),
    ).toBe(false);
    const missDecision = checkOrder(order, { ...state, equity: 950.01, equityAtDayStart: 1000 }, caps);
    expect(missDecision).toEqual({ allow: true });

    // equityAtDayStart 0 never triggers it
    expect(
      dailyLossStopHit({ equity: 0, equityAtDayStart: 0 }, { dailyLossStop: 0.05 }),
    ).toBe(false);
    expect(
      dailyLossStopHit({ equity: -100, equityAtDayStart: 0 }, { dailyLossStop: 0.05 }),
    ).toBe(false);
  });

  it('blocks entry with no_equity when equity is 0 and equityAtDayStart is 0', () => {
    const { caps, state, order } = createBaseFixture();
    const zeroEquityState: RiskState = {
      ...state,
      equity: 0,
      equityAtDayStart: 0,
    };
    const decision = checkOrder(order, zeroEquityState, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('no_equity');
      expect(RISK_BLOCK_REASONS).toContain(decision.reason);
      expect(typeof decision.detail).toBe('string');
      expect(decision.detail.length).toBeGreaterThan(0);
    }
  });

  it('enforces order_notional_cap with strict comparison', () => {
    const { caps, state } = createBaseFixture();

    const allowedDecision = checkOrder({ role: 'entry', notional: 100 }, state, caps);
    expect(allowedDecision).toEqual({ allow: true });

    const blockedDecision = checkOrder({ role: 'entry', notional: 100.01 }, state, caps);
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
      checkOrder({ role: 'entry', notional: 100 }, allowedState, caps),
    ).toEqual({ allow: true });

    // 800.01 open + 100 pending + 100 order = 1000.01 > 1000 -> blocked
    const blockedState: RiskState = {
      ...state,
      openNotional: 800.01,
      pendingEntryNotional: 100,
    };
    const decision = checkOrder({ role: 'entry', notional: 100 }, blockedState, caps);
    expect(decision.allow).toBe(false);
    if (!decision.allow) {
      expect(decision.reason).toBe('gross_exposure_cap');
      expect(RISK_BLOCK_REASONS).toContain(decision.reason);
      expect(typeof decision.detail).toBe('string');
      expect(decision.detail.length).toBeGreaterThan(0);
    }

    // With maxGrossExposure: 2, the same blocked case is allowed
    const higherCapDecision = checkOrder(
      { role: 'entry', notional: 100 },
      blockedState,
      { ...caps, maxGrossExposure: 2 },
    );
    expect(higherCapDecision).toEqual({ allow: true });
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
});
