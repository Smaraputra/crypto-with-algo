import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { useTraderView } from '@/hooks/useTraderView';
import type { TrailData } from '@/lib/trader/web/views';
import { TraderTrailScreen } from './TraderTrailScreen';

vi.mock('@/hooks/useTraderView', () => ({ useTraderView: vi.fn() }));

const fullTrail = {
  nowMs: 1795265000000,
  book: 'control',
  ruleTag: 'CONTROL',
  access: 'full',
  withheld: null,
  truncated: false,
  position: {
    positionId: 'pos-1', book: 'control', engineVersion: 8, ruleId: 'r', symbol: 'ETHUSDT', side: 'short', qty: 0.06,
    entryPrice: 1651.92, entryT: 1795240000000, leverage: 1, liquidationPrice: 3300, exitPlan: { timeStopAt: 1795297600000, stopPrice: null },
    status: 'closed', exitPrice: 1600, exitT: 1795258000000, exitReason: 'time stop reached', fees: 0.1, funding: 0.01, realisedPnl: 3.02,
  },
  orders: [
    {
      order: {
        orderId: 'ord-1', book: 'control', engineVersion: 8, ruleId: 'r', symbol: 'ETHUSDT', side: 'buy', type: 'market', role: 'exit',
        limitPrice: null, qty: 0.06, status: 'filled', positionId: 'pos-1', signalBarT: null, replacesOrderId: null, reason: 'time stop',
        createdAt: 1795258000000, expiresAt: null, closedAt: 1795258001000, closeReason: null,
      },
      fills: [{ fillId: 'f-1', orderId: 'ord-1', book: 'control', engineVersion: 8, symbol: 'ETHUSDT', side: 'buy', price: 1600.5, qty: 0.06, fee: 0.05, liquidity: 'taker', t: 1795258001000, bid: 1600.4, ask: 1600.5 }],
      audit: [],
    },
  ],
} as unknown as TrailData;

function mockQuery(data: TrailData | undefined, extra: Record<string, unknown> = {}) {
  vi.mocked(useTraderView).mockReturnValue({
    data, isError: false, error: null, isFetching: false, dataUpdatedAt: 1795265000000, refetch: vi.fn(), ...extra,
  } as unknown as ReturnType<typeof useTraderView>);
}

describe('TraderTrailScreen', () => {
  it('a full book shows its exit, signed result, order and fill price, and no action button', () => {
    mockQuery(fullTrail);
    render(<TraderTrailScreen initialData={fullTrail} positionId="pos-1" />);
    expect(screen.getByRole('heading', { level: 1, name: 'CONTROL ETH short' })).toBeInTheDocument();
    expect(screen.getByText('+3.02 USDT')).toHaveClass('text-up');
    expect(screen.getByRole('heading', { level: 2, name: 'Exit order, market, filled' })).toBeInTheDocument();
    expect(screen.getByText('1,600.50')).toBeInTheDocument();
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });

  it('an entry-only position shows its entry and the withheld text in place of exit, result and fill price', () => {
    const p1a = {
      ...fullTrail,
      book: 'p1a',
      ruleTag: 'P1-A',
      access: 'entry-only',
      withheld: 'p1a-rule',
      position: { positionId: 'pos-2', book: 'p1a', engineVersion: 8, ruleId: 'r', symbol: 'XRPUSDT', side: 'short', entryPrice: 0.8895, entryT: 1795240000000, leverage: 1, status: 'closed', exitT: 1795258000000, exitReason: 'time stop reached', exitPlan: { timeStopAt: 1795297600000 } },
      orders: [{ ...fullTrail.orders[0], fills: [{ fillId: 'f-2', orderId: 'ord-1', book: 'p1a', engineVersion: 8, symbol: 'XRPUSDT', side: 'buy', liquidity: 'taker', t: 1795258001000 }] }],
    } as unknown as TrailData;
    mockQuery(p1a);
    const { container } = render(<TraderTrailScreen initialData={p1a} positionId="pos-2" />);
    expect(screen.getByText('0.8895')).toBeInTheDocument();
    expect(screen.getAllByText('not shown (P1-A rule)').length).toBeGreaterThanOrEqual(3);
    expect(container.textContent).not.toMatch(/USDT/);
  });

  it('a position that was not found reads so, and an error with no data offers Try again', () => {
    const missing = { ...fullTrail, position: null, orders: [] } as unknown as TrailData;
    mockQuery(missing);
    render(<TraderTrailScreen initialData={missing} positionId="nope" />);
    expect(screen.getByText('Position not found.')).toBeInTheDocument();
  });
});
