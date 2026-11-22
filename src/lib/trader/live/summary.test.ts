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
      byBook: {},
    });
  });

  it('3. byBook splits the closed rows per book with the mean net percent of margin', () => {
    const res = (net: number) => ({
      pnl: net,
      commission: 0,
      funding: 0,
      net,
      fills: 2,
      unmatchedFills: 0,
      fundingMissing: false,
      readAt: 2100,
    });
    const sized = { leverageConfirmed: 10, entry: { qty: 1, avgPrice: 100, t: 1000 } };
    const rows: LiveTradeRecord[] = [
      createMockTrade({ book: 'pc90d', closeSeq: 1, ...sized, result: res(2) }),
      createMockTrade({ book: 'pc90d', closeSeq: 2, ...sized, result: res(-1) }),
      createMockTrade({ book: 't80x', closeSeq: 3, result: null }),
      createMockTrade({ book: 'pc90d', closeSeq: null, ...sized, result: res(50) }),
    ];

    const { byBook, closed } = summariseLive(rows);
    expect(closed).toBe(3);
    expect(Object.keys(byBook).sort()).toEqual(['pc90d', 't80x']);
    // margin 100 * 1 / 10 = 10 USDT, so +2 is +20% and -1 is -10%.
    expect(byBook.pc90d.closed).toBe(2);
    expect(byBook.pc90d.withResult).toBe(2);
    expect(byBook.pc90d.wins).toBe(1);
    expect(byBook.pc90d.losses).toBe(1);
    expect(byBook.pc90d.flat).toBe(0);
    expect(byBook.pc90d.net).toBeCloseTo(1, 9);
    expect(byBook.pc90d.meanNetPctOfMargin).toBeCloseTo(5, 9);
    expect(byBook.t80x).toEqual({
      closed: 1,
      withResult: 0,
      wins: 0,
      losses: 0,
      flat: 0,
      // No result yet: never a fabricated 0.
      net: null,
      meanNetPctOfMargin: null,
    });
  });
});
