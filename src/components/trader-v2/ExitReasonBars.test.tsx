import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import { ExitReasonBars } from './ExitReasonBars';

describe('ExitReasonBars', () => {
  it('renders one row per category with plain labels and count-plus-share text', () => {
    render(
      <ExitReasonBars
        exitReasons={{
          time_stop: 5,
          stop: 3,
          take_profit: 2,
          odd_new_reason: 1,
        }}
      />
    );

    expect(screen.getByText('time stop')).toBeInTheDocument();
    expect(screen.getByText('stop')).toBeInTheDocument();
    expect(screen.getByText('take profit')).toBeInTheDocument();
    // Unknown categories still render, spaced out.
    expect(screen.getByText('odd new reason')).toBeInTheDocument();
    // Counts and shares at the bar end.
    expect(screen.getByText('5 of 11 (45%)')).toBeInTheDocument();
    expect(screen.getByText('1 of 11 (9%)')).toBeInTheDocument();
  });

  it('renders n/a when empty', () => {
    render(<ExitReasonBars exitReasons={{}} />);
    expect(screen.getByText('n/a')).toBeInTheDocument();
  });
});
