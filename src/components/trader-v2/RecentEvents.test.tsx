import { fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import type { TraderAuditRecord } from '@/lib/trader/types';
import { RecentEvents } from './RecentEvents';

const mockEvents: TraderAuditRecord[] = [
  {
    t: 1700000000000,
    kind: 'order_filled',
    caller: 'engine',
    engineVersion: 1,
    book: 'control',
    symbol: 'BTCUSDT',
    detail: { orderId: 'ord-1' },
  },
  {
    t: 1700000060000,
    kind: 'engine_start',
    caller: 'engine',
    engineVersion: 1,
    book: null,
    symbol: null,
    detail: {},
  },
  {
    t: 1700000120000,
    kind: 'position_opened',
    caller: 'engine',
    engineVersion: 1,
    book: 'p1a',
    symbol: 'ETHUSDT',
    detail: {},
  },
];

describe('RecentEvents', () => {
  it('renders an empty notice when there are no events', () => {
    render(<RecentEvents events={[]} />);

    expect(screen.getByText('No events yet.')).toBeInTheDocument();
  });

  it('renders events with utc date time, event label, book tag, and coin', () => {
    render(<RecentEvents events={mockEvents} />);

    expect(screen.getByText('Order filled')).toBeInTheDocument();
    expect(screen.getByText('CONTROL')).toBeInTheDocument();
    expect(screen.getByText('BTC')).toBeInTheDocument();

    expect(screen.getByText('Engine started')).toBeInTheDocument();

    expect(screen.getByText('Position opened')).toBeInTheDocument();
    expect(screen.getByText('P1-A')).toBeInTheDocument();
    expect(screen.getByText('ETH')).toBeInTheDocument();
  });

  it('does not render detail values', () => {
    render(<RecentEvents events={mockEvents} />);

    expect(screen.queryByText('ord-1')).toBeNull();
  });

  it('shows 20 events, then a "Show 20 more" button reveals 20 more and disappears at the end', () => {
    const many: TraderAuditRecord[] = Array.from({ length: 45 }, (_, i) => ({
      t: 1700000000000 + i * 1000,
      kind: 'position_opened',
      caller: 'engine',
      engineVersion: 1,
      book: 'control',
      symbol: 'BTCUSDT',
      detail: { n: i },
    }));
    render(<RecentEvents events={many} />);

    expect(screen.getAllByText('Position opened')).toHaveLength(20);
    const more = screen.getByRole('button', { name: 'Show 20 more' });
    fireEvent.click(more);
    expect(screen.getAllByText('Position opened')).toHaveLength(40);
    fireEvent.click(screen.getByRole('button', { name: 'Show 20 more' }));
    expect(screen.getAllByText('Position opened')).toHaveLength(45);
    expect(screen.queryByRole('button', { name: 'Show 20 more' })).toBeNull();
  });
});
