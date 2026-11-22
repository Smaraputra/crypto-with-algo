// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';

const runTraderCommand = vi.hoisted(() => vi.fn());
vi.mock('@/lib/trader/commands', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/trader/commands')>()),
  runTraderCommand,
}));

import type { LiveTradeFigures } from '@/lib/trader/live/figures';
import type { LiveTradeRecord } from '@/lib/trader/live/types';
import { buildLive, type ViewDeps } from './views';

const deps = { now: () => 1_700_000_000_000, trader: {} } as unknown as ViewDeps;

const state = { heartbeatAt: 1, enabled: false, nakedSymbols: [], halted: false };
const trade = (tradeId: string, phase: string, endReason: string | null = null) =>
  ({ tradeId, venue: 'demo', book: 't80x', symbol: 'ETHUSDT', phase, endReason, active: false }) as unknown as LiveTradeRecord;
const figures = (over: Partial<LiveTradeFigures>): LiveTradeFigures => ({
  leverage: 23, leverageBasis: 'confirmed', margin: 8.93, marginBasis: 'entry', notional: 205.4, entryPrice: 2000, stopPrice: 2100, stopPctOfMargin: -115,
  liquidationPrice: 2150, exitPrice: 2063, netUsdt: -7.05, netPctOfMargin: -78.9, fundingMissing: false, venueStopFirst: true, ...over,
});

describe('buildLive', () => {
  it('attaches the figures to every active and finished row by trade id, and passes the summary window and byBook through', async () => {
    const byBook = { t80x: { closed: 2, withResult: 2, wins: 1, losses: 1, flat: 0, net: -3, meanNetPctOfMargin: -4 } };
    runTraderCommand.mockResolvedValue({
      note: 'n',
      venues: [
        {
          venue: 'demo',
          state,
          active: [trade('a-1', 'protected')],
          summary: { closed: 2, byBook },
          finished: [trade('f-1', 'closed'), trade('f-2', 'closed'), trade('f-3', 'ended', 'disabled')],
          openOrders: [],
          activeFigures: { 'a-1': figures({ venueStopFirst: false }) },
          finishedFigures: { 'f-1': figures({}), 'f-2': figures({ netUsdt: null, netPctOfMargin: null }) },
          summaryWindow: { finishedRead: 3, cap: 200 },
        },
      ],
    });
    const out = await buildLive(deps);
    const v = out.venues[0];
    expect(v.active[0].figures).toMatchObject({ leverage: 23, venueStopFirst: false });
    expect(v.finished.map((r) => r.figures?.netUsdt ?? null)).toEqual([-7.05, null, null]);
    expect(v.finished[2].figures).toBeNull();
    expect(v.finished.map((r) => r.kind)).toEqual(['trade', 'trade', 'would-have-sent']);
    expect(v.summaryWindow).toEqual({ finishedRead: 3, cap: 200 });
    expect(v.summary.byBook).toBe(byBook);
    expect(runTraderCommand.mock.calls[0][2]).toBe('web');
  });

  it('a venue answered without figures gives null on each row and a null window, never a made up figure', async () => {
    runTraderCommand.mockResolvedValue({
      note: 'n',
      venues: [{ venue: 'live', state, active: [trade('a-1', 'open')], summary: { closed: 0, byBook: {} }, finished: [], openOrders: [] }],
    });
    const v = (await buildLive(deps)).venues[0];
    expect(v.active[0].figures).toBeNull();
    expect(v.summaryWindow).toBeNull();
  });
});
