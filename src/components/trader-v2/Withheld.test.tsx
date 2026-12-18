import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import { Withheld } from './Withheld';

describe('Withheld', () => {
  it('renders not shown (P1-A rule) for p1a-rule', () => {
    render(<Withheld reason="p1a-rule" />);
    const el = screen.getByText('not shown (P1-A rule)');
    expect(el).toBeInTheDocument();
    expect(el).toHaveClass('text-muted-foreground');
  });

  it('renders withheld, 3 of 100 pairs for pairs reason with pairs provided', () => {
    render(<Withheld reason="pairs" pairs={{ closed: 3, min: 100 }} />);
    const el = screen.getByText('withheld, 3 of 100 pairs');
    expect(el).toBeInTheDocument();
    expect(el).toHaveClass('text-muted-foreground');
  });

  it('renders withheld until 100 pairs for pairs reason without pairs', () => {
    render(<Withheld reason="pairs" />);
    const el = screen.getByText('withheld until 100 pairs');
    expect(el).toBeInTheDocument();
    expect(el).toHaveClass('text-muted-foreground');
  });

  it('renders n/a for null reason', () => {
    render(<Withheld reason={null} />);
    const el = screen.getByText('n/a');
    expect(el).toBeInTheDocument();
    expect(el).toHaveClass('text-muted-foreground');
  });
});
