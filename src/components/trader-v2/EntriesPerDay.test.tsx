import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import { EntriesPerDay } from './EntriesPerDay';

const day = (d: number, long: number, short: number) => ({ day: Date.UTC(2026, 0, d), long, short });

describe('EntriesPerDay', () => {
  it('stacks long over short per day and labels the two series', () => {
    render(<EntriesPerDay days={[day(1, 3, 1), day(2, 0, 4), day(3, 2, 2)]} />);
    expect(screen.getByText('Long')).toBeInTheDocument();
    expect(screen.getByText('Short')).toBeInTheDocument();
    expect(screen.getByText(/Counts only/)).toBeInTheDocument();
    const img = screen.getByRole('img');
    expect(img).toHaveAttribute('aria-label', expect.stringContaining('Jan 1 3 long 1 short'));
    expect(img).toHaveAttribute('aria-label', expect.stringContaining('Jan 2 0 long 4 short'));
  });

  it('renders n/a for no days', () => {
    render(<EntriesPerDay days={[]} />);
    expect(screen.getByText('n/a')).toBeInTheDocument();
  });
});
