import { fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { SeriesPoint } from '@/lib/trader/web/views';
import { binsOf, ResultHistogram } from './ResultHistogram';

const pt = (grossPct: number, i: number): SeriesPoint => ({
  positionId: `p${i}`,
  exitT: 1700000000000 + i * 1000,
  coin: 'BTC',
  side: 'long',
  grossPct,
  netUsdt: grossPct * 10,
});

describe('binsOf', () => {
  it('accounts for every value exactly once', () => {
    const values = [-5, -2.5, -0.1, 0, 0.4, 1.2, 3, 3, 7.7];
    const bins = binsOf(values);
    expect(bins.reduce((s, b) => s + b.count, 0)).toBe(values.length);
  });

  it('puts zero on a bin edge', () => {
    const bins = binsOf([-3.3, 4.4, 1]);
    for (const b of bins) {
      const r = (b.min * 1e9) / 1e9;
      // every edge is a multiple of the bin width, so zero is an edge
      const width = b.max - b.min;
      expect(Math.abs(b.min / width - Math.round(b.min / width))).toBeLessThan(1e-6);
      void r;
    }
  });
});

describe('ResultHistogram', () => {
  const points = [-4, -1, 0.5, 1, 1.2, 2, 3, 3.5].map(pt);

  it('renders one button per bin with the trades-in-range label and aria-pressed', () => {
    const onSelect = vi.fn();
    render(
      <ResultHistogram points={points} basis="gross-pct" selected={null} onSelect={onSelect} filterable />
    );
    const buttons = screen.getAllByRole('button');
    expect(buttons.length).toBeGreaterThan(3);
    for (const b of buttons) {
      expect(b).toHaveAttribute('aria-pressed', 'false');
      expect(b.getAttribute('aria-label')).toMatch(/^from .+ to .+: \d+ trades$/);
    }
    // picking a bin calls onSelect with its range
    fireEvent.click(buttons[0]);
    expect(onSelect).toHaveBeenCalledWith(
      expect.objectContaining({ min: expect.any(Number), max: expect.any(Number) })
    );
  });

  it('pressing the selected bin again clears the filter', () => {
    const onSelect = vi.fn();
    const bins = binsOf(points.map((p) => p.grossPct as number));
    const target = bins[1];
    render(
      <ResultHistogram
        points={points}
        basis="gross-pct"
        selected={{ min: target.min, max: target.max }}
        onSelect={onSelect}
        filterable
      />
    );
    const pressed = screen.getAllByRole('button').find((b) => b.getAttribute('aria-pressed') === 'true');
    expect(pressed).toBeDefined();
    fireEvent.click(pressed!);
    expect(onSelect).toHaveBeenCalledWith(null);
  });

  it('marks the selected bin aria-pressed', () => {
    const bins = binsOf(points.map((p) => p.grossPct as number));
    const target = bins[bins.length - 1];
    render(
      <ResultHistogram
        points={points}
        basis="gross-pct"
        selected={{ min: target.min, max: target.max }}
        onSelect={vi.fn()}
        filterable
      />
    );
    const pressed = screen.getAllByRole('button').filter((b) => b.getAttribute('aria-pressed') === 'true');
    expect(pressed).toHaveLength(1);
  });

  it('shows the median marker', () => {
    render(
      <ResultHistogram points={points} basis="gross-pct" selected={null} onSelect={vi.fn()} filterable />
    );
    expect(screen.getByText(/median/)).toBeInTheDocument();
  });

  it('renders plain bars, not buttons, when not filterable and says so', () => {
    render(
      <ResultHistogram
        points={points}
        basis="net-usdt"
        selected={null}
        onSelect={vi.fn()}
        filterable={false}
      />
    );
    expect(screen.queryAllByRole('button')).toHaveLength(0);
    expect(screen.getByText(/Filtering by result is available for books measured in gross %/)).toBeInTheDocument();
  });

  it('hatches negative bins (cell-absent class) and keeps positive ones solid', () => {
    const { container } = render(
      <ResultHistogram points={points} basis="gross-pct" selected={null} onSelect={vi.fn()} filterable />
    );
    expect(container.querySelectorAll('.cell-absent').length).toBeGreaterThan(0);
    expect(container.querySelectorAll('.bg-ink-2').length).toBeGreaterThan(0);
  });
});
