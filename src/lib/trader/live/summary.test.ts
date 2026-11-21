import { describe, expect, it } from 'vitest';
import { summariseLive } from './summary';
import type { LiveTradeRecord } from './types';

function createMockTrade(partial: Partial<LiveTradeRecord>): LiveTradeRecord {
  return {
    venue: 'demo',
    tradeId: '00000000-0000-0000-0000-000000000000',
    book: 't80d',
    ruleId: 't80d-trend-tail-managed-perp-4h',
    engineVersion: 1,
    symbol: 'BTCUSDT',
    side: 'long',
    paper: {
      entryPrice: 50000,
      entryT: 1000,
      qty: 1,
      stopPrice: 49000,
      signalBarT: 1000,
      reason: null,
    },
    active: false,
    phase: 'closed',
    endReason: null,
    plan: null,
    recovery: null,
    leverageConfirmed: null,
    leverageConfirmedAt: null,
    entry: null,
    stop: null,
    venueLiqPrice: null,
    closeCause: null,
    closeStartedAt: null,
    flatAt: 2000,
    closeSeq: 1,
    result: null,
    createdAt: 1000,
    updatedAt: 2000,
    ...partial,
  };
}

describe('summariseLive', () => {
  it('1. summariseLive counts closed trades, results, wins and losses, and sums the money', () => {
    const rows: LiveTradeRecord[] = [
      createMockTrade({
        closeSeq: 1,
        result: {
          pnl: 5.0,
          commission: 3.0,
          funding: 0.5,
          net: 2.5,
          fills: 2,
          unmatchedFills: 0,
          fundingMissing: false,
          readAt: 2100,
        },
      }),
      createMockTrade({
        closeSeq: 2,
        result: {
          pnl: -4.0,
          commission: 1.2,
          funding: 0.2,
          net: -5.0,
          fills: 2,
          unmatchedFills: 0,
          fundingMissing: false,
          readAt: 2200,
        },
      }),
      createMockTrade({
        closeSeq: 3,
        result: {
          pnl: 1.0,
          commission: 1.5,
          funding: 0.5,
          net: 0,
          fills: 2,
          unmatchedFills: 0,
          fundingMissing: false,
          readAt: 2300,
        },
      }),
      createMockTrade({
        closeSeq: 4,
        result: null,
      }),
    ];

    const summary = summariseLive(rows);
    expect(summary.closed).toBe(4);
    expect(summary.withResult).toBe(3);
    expect(summary.wins).toBe(1);
    expect(summary.losses).toBe(1);
    expect(summary.flat).toBe(1);
    expect(summary.net).toBeCloseTo(-2.5, 9);
    expect(summary.pnl).toBeCloseTo(2.0, 9);
    expect(summary.commission).toBeCloseTo(5.7, 9);
    expect(summary.funding).toBeCloseTo(1.2, 9);
  });

  it('2. recovery trades, close causes, missing funding and rows that are not finished', () => {
    const rows: LiveTradeRecord[] = [
      createMockTrade({
        closeSeq: 1,
        closeCause: 'stop_fired',
        recovery: { fromTradeId: '00000000-0000-0000-0000-000000000001', loss: 10 },
        result: {
          pnl: 5.0,
          commission: 1.5,
          funding: 0.5,
          net: 4.0,
          fills: 2,
          unmatchedFills: 0,
          fundingMissing: false,
          readAt: 2100,
        },
      }),
      createMockTrade({
        closeSeq: 2,
        closeCause: 'stop_fired',
        recovery: { fromTradeId: '00000000-0000-0000-0000-000000000002', loss: 15 },
        result: null,
      }),
      createMockTrade({
        closeSeq: 3,
        closeCause: 'paper_exit',
        recovery: null,
        result: {
          pnl: 2.0,
          commission: 1.0,
          funding: 0,
          net: 1.0,
          fills: 2,
          unmatchedFills: 0,
          fundingMissing: true,
          readAt: 2200,
        },
      }),
      createMockTrade({
        closeSeq: 4,
        closeCause: null,
        recovery: null,
        result: null,
      }),
      createMockTrade({
        closeSeq: null,
        phase: 'open',
        active: true,
        closeCause: null,
        recovery: { fromTradeId: '00000000-0000-0000-0000-000000000003', loss: 20 },
        result: null,
      }),
    ];

    const summary = summariseLive(rows);
    expect(summary.recoveryTrades).toBe(2);
    expect(summary.recoveryNet).toBeCloseTo(4.0, 9);
    expect(summary.byCause).toEqual({
      stop_fired: 2,
      paper_exit: 1,
      unknown: 1,
    });
    expect(summary.anyFundingMissing).toBe(true);

    const emptySummary = summariseLive([]);
    expect(emptySummary).toEqual({
      closed: 0,
      withResult: 0,
      wins: 0,
      losses: 0,
      flat: 0,
      pnl: 0,
      commission: 0,
      funding: 0,
      net: 0,
      recoveryTrades: 0,
      recoveryNet: 0,
      byCause: {},
      anyFundingMissing: false,
    });
  });
});
