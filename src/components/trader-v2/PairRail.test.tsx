import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import { PairRail } from './PairRail';

describe('PairRail', () => {
  it('renders aria-label and fill width of 3% for 3 of 100', () => {
    const { container } = render(<PairRail closed={3} min={100} label="T80" />);
    const root = screen.getByRole('img', { name: 'T80: 3 of 100 closed pairs' });
    expect(root).toBeInTheDocument();

    const fill = container.querySelector('.bg-brand-line') as HTMLElement;
    expect(fill).toHaveStyle({ width: '3%' });

    expect(screen.getByText('3 of 100 pairs')).toBeInTheDocument();
  });

  it('renders fill width of 100% and results open text for 140 of 100', () => {
    const { container } = render(<PairRail closed={140} min={100} label="T80" />);
    const root = screen.getByRole('img', { name: 'T80: 140 of 100 closed pairs' });
    expect(root).toBeInTheDocument();

    const fill = container.querySelector('.bg-brand-line') as HTMLElement;
    expect(fill).toHaveStyle({ width: '100%' });

    expect(screen.getByText('140 of 100 pairs, results open')).toBeInTheDocument();
  });

  it('renders results open text for exactly 100 of 100', () => {
    render(<PairRail closed={100} min={100} label="PC90" />);
    expect(screen.getByText('100 of 100 pairs, results open')).toBeInTheDocument();
  });
});
