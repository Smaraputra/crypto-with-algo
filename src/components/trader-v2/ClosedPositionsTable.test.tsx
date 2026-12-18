import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import type { PositionsData } from '@/lib/trader/web/views';
import { ClosedPositionsTable } from './ClosedPositionsTable';

describe('ClosedPositionsTable', () => {
  it('renders empty notice when rows are empty', () => {
    render(<ClosedPositionsTable rows={[]} caption="Closed positions" />);

    expect(
      screen.getByText('No closed positions for this filter.')
    ).toBeInTheDocument();
  });

  it('renders full row showing exit and signed result coloured', () => {
    const fullRows: PositionsData['closed'] = [
      {
        access: 'full',
        position: {
          positionId: 'pos-1',
          book: 'control',
          engineVersion: 1,
          ruleId: 'rule-ctrl',
          symbol: 'BTCUSDT',
          side: 'long',
          entryPrice: 50000,
          entryT: 1700000000000,
          leverage: 1,
          status: 'closed',
          exitT: 1700003600000,
          exitReason: 'take profit',
          exitPrice: 51000,
          realisedPnl: 100,
          qty: 0.1,
          fees: 2,
          funding: 0,
        } as unknown as PositionsData['closed'][number]['position'],
      },
    ];

    const { container } = render(
      <ClosedPositionsTable rows={fullRows} caption="Closed positions" />
    );

    // Coin and rule
    expect(screen.getAllByText('BTC').length).toBeGreaterThan(0);
    expect(screen.getAllByText('CONTROL').length).toBeGreaterThan(0);

    // Exit price
    expect(screen.getAllByText('51,000.00').length).toBeGreaterThan(0);

    // Signed result with USDT
    expect(screen.getAllByText('+100.00 USDT').length).toBeGreaterThan(0);

    // Check coloured class text-up
    const resultElement = container.querySelector('.text-up');
    expect(resultElement).toBeInTheDocument();
    expect(resultElement).toHaveTextContent('+100.00 USDT');

    // Exit reason
    expect(screen.getAllByText('take profit').length).toBeGreaterThan(0);
  });

  it('renders entry-only p1a row showing not shown (P1-A rule) in Exit and Result and contains no USDT text', () => {
    const entryOnlyRows: PositionsData['closed'] = [
      {
        access: 'entry-only',
        position: {
          positionId: 'pos-p1a',
          book: 'p1a',
          engineVersion: 1,
          ruleId: 'rule-p1a',
          symbol: 'ETHUSDT',
          side: 'short',
          entryPrice: 3000,
          entryT: 1700000000000,
          leverage: 1,
          status: 'closed',
          exitT: 1700007200000,
          exitReason: 'time stop reached',
          exitPlan: { timeStopAt: null },
        } as unknown as PositionsData['closed'][number]['position'],
      },
    ];

    const { container } = render(
      <ClosedPositionsTable rows={entryOnlyRows} caption="Closed positions" />
    );

    expect(screen.getAllByText('ETH').length).toBeGreaterThan(0);
    expect(screen.getAllByText('P1-A').length).toBeGreaterThan(0);

    // "not shown (P1-A rule)" appears in Exit and Result (at least 2 in desktop, plus mobile cards)
    const withheldSpans = screen.getAllByText('not shown (P1-A rule)');
    expect(withheldSpans.length).toBeGreaterThanOrEqual(2);

    // Must contain NO "USDT" text
    expect(container.textContent).not.toContain('USDT');
  });

  it('each coin links to the order trail of its position', () => {
    const one = [
      {
        access: 'full',
        position: { positionId: 'pos-9', book: 'control', engineVersion: 8, symbol: 'ETHUSDT', side: 'short', entryPrice: 1650, entryT: 1, status: 'closed', exitT: 2, exitReason: null, exitPrice: 1600, realisedPnl: 3 },
      },
    ] as unknown as PositionsData['closed'];
    render(<ClosedPositionsTable rows={one} caption="Closed" />);
    const links = screen.getAllByRole('link', { name: 'Order trail of the CONTROL ETH position' });
    expect(links.length).toBeGreaterThan(0);
    for (const link of links) expect(link.getAttribute('href')).toBe('/trader/positions/pos-9?book=control');
  });
});
