import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import type { MarketContext } from '@/lib/trader/web/market-context';
import type { OverviewData } from '@/lib/trader/web/views';
import { ContextStrip } from './ContextStrip';

const MOCK_MARKET: MarketContext = {
  btc24hPct: 2.79,
  btc7dPct: -13.1,
  asOfMs: 1795266120000,
};

const ALL_SHORT_DIRECTIONS: OverviewData['directions'] = {
  open: { long: 0, short: 15 },
  closed: { long: 0, short: 27 },
};

const MIXED_DIRECTIONS: OverviewData['directions'] = {
  open: { long: 1, short: 15 },
  closed: { long: 0, short: 27 },
};

const ALL_LONG_DIRECTIONS: OverviewData['directions'] = {
  open: { long: 5, short: 0 },
  closed: { long: 10, short: 0 },
};

describe('ContextStrip', () => {
  it('renders signed BTC figures and their classes', () => {
    render(<ContextStrip market={MOCK_MARKET} directions={ALL_SHORT_DIRECTIONS} />);

    expect(screen.getByText('BTC perp, 24h')).toBeInTheDocument();
    const btc24hEl = screen.getByText('+2.79%');
    expect(btc24hEl).toBeInTheDocument();
    expect(btc24hEl).toHaveClass('text-up');

    expect(screen.getByText('BTC perp, 7 days')).toBeInTheDocument();
    const btc7dEl = screen.getByText('-13.10%');
    expect(btc7dEl).toBeInTheDocument();
    expect(btc7dEl).toHaveClass('text-down');

    expect(screen.getByText('Open positions')).toBeInTheDocument();
    expect(screen.getByText('0 long, 15 short')).toBeInTheDocument();

    expect(screen.getByText('Closed in this version')).toBeInTheDocument();
    expect(screen.getByText('0 long, 27 short')).toBeInTheDocument();
  });

  it('renders one-sided sentence when all positions are short', () => {
    render(<ContextStrip market={MOCK_MARKET} directions={ALL_SHORT_DIRECTIONS} />);

    expect(
      screen.getByText(
        "Every position is short while BTC moved -13.10% in 7 days. Results so far mostly follow the market's direction."
      )
    ).toBeInTheDocument();
  });

  it('renders one-sided sentence when all positions are long', () => {
    render(<ContextStrip market={MOCK_MARKET} directions={ALL_LONG_DIRECTIONS} />);

    expect(
      screen.getByText(
        "Every position is long while BTC moved -13.10% in 7 days. Results so far mostly follow the market's direction."
      )
    ).toBeInTheDocument();
  });

  it('omits one-sided sentence when positions are mixed (at least one long and one short)', () => {
    render(<ContextStrip market={MOCK_MARKET} directions={MIXED_DIRECTIONS} />);

    expect(
      screen.queryByText(/mostly follow the market's direction/)
    ).not.toBeInTheDocument();
  });

  it('shows n/a for BTC figures and omits BTC clause when market is null', () => {
    render(<ContextStrip market={null} directions={ALL_SHORT_DIRECTIONS} />);

    const naElements = screen.getAllByText('n/a');
    expect(naElements.length).toBeGreaterThanOrEqual(2);

    expect(
      screen.getByText(
        "Every position is short. Results so far mostly follow the market's direction."
      )
    ).toBeInTheDocument();
  });

  it('names the version the closed count covers', () => {
    const { rerender } = render(<ContextStrip market={MOCK_MARKET} directions={ALL_SHORT_DIRECTIONS} version={7} />);
    expect(screen.getByText('Closed in v7')).toBeInTheDocument();
    rerender(<ContextStrip market={MOCK_MARKET} directions={ALL_SHORT_DIRECTIONS} version="all" />);
    expect(screen.getByText('Closed in all versions')).toBeInTheDocument();
  });
});
