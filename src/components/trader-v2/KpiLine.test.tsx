import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import { KpiLine } from './KpiLine';

const directions = {
  open: { long: 21, short: 12 },
  closed: { long: 118, short: 74 },
};

describe('KpiLine', () => {
  it('renders the four figures, signed and up/down coloured, with the version in the closed label', () => {
    render(<KpiLine market={{ btc24hPct: -1.82, btc7dPct: 2.5, asOfMs: 1 }} directions={directions} version={9} />);

    expect(screen.getByText('BTC perp, 24h')).toBeInTheDocument();
    expect(screen.getByText('BTC perp, 7 days')).toBeInTheDocument();
    expect(screen.getByText('Open positions')).toBeInTheDocument();
    expect(screen.getByText('Closed in v9')).toBeInTheDocument();

    const d24 = screen.getByText('-1.82%');
    expect(d24).toHaveClass('text-down');
    const d7 = screen.getByText('+2.50%');
    expect(d7).toHaveClass('text-up');
    expect(screen.getByText('21 long, 12 short')).toBeInTheDocument();
    expect(screen.getByText('118 long, 74 short')).toBeInTheDocument();
  });

  it('reads n/a without a market and names all versions', () => {
    render(<KpiLine market={null} directions={directions} version="all" />);
    expect(screen.getAllByText('n/a')).toHaveLength(2);
    expect(screen.getByText('Closed in all versions')).toBeInTheDocument();
  });
});
