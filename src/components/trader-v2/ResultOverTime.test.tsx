import { fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { SeriesPoint } from '@/lib/trader/web/views';
import { rechartsWithSizedContainer } from '@/test/recharts';
import { ResultOverTime, sampled } from './ResultOverTime';

vi.mock('recharts', async (importOriginal) => rechartsWithSizedContainer(await importOriginal()));

const lightTheme = {
  text: '#000000',
  mutedText: '#555555',
  grid: '#dddddd',
  line: '#dddddd',
  up: '#008800',
  down: '#cc0000',
  ink2: '#454b55',
  volume: 'rgba(0,0,0,0.1)',
  btc: '#f7931a',
};

vi.mock('@/lib/chart-theme', () => ({
  useChartTheme: () => lightTheme,
}));

const pt = (i: number, grossPct: number | null, netUsdt: number | null = 10, extra: Partial<SeriesPoint> = {}): SeriesPoint => ({
  positionId: `p${i}`,
  exitT: 1700000000000 + i * 3_600_000,
  coin: `C${i}`,
  side: i % 2 === 0 ? 'long' : 'short',
  grossPct,
  netUsdt,
  ...extra,
});

const twoVersionSeries = [
  {
    version: 3,
    points: [pt(1, 1), pt(2, -0.5), pt(3, 2)],
  },
  {
    version: 2,
    points: [pt(11, 0.5), pt(12, 0.5)],
  },
];

describe('ResultOverTime', () => {
  it('draws one unjoined Line per version segment and a version-start label', () => {
    const { container } = render(<ResultOverTime series={twoVersionSeries} />);
    // Two result Lines (one per segment); the segments are separate data arrays, never joined.
    expect(container.querySelectorAll('.recharts-line').length).toBe(2);
    expect(screen.getAllByText(/^v\d+$/).length).toBeGreaterThanOrEqual(2);
  });

  it('sums the trade percent in Sum mode and prints cumulative values in the hidden table', () => {
    render(<ResultOverTime series={twoVersionSeries} />);
    const caption = screen.getByText(/Cumulative result of the selected version/);
    const table = caption.closest('table')!;
    const wrap = table.parentElement!;
    expect(wrap).toHaveClass('sr-only');
    // cumulative after the three points: 1, 0.5, 2.5 -> last row shows +2.50%
    expect(table.textContent).toContain('+2.50%');
  });

  it('Net USDT mode sums netUsdt and skips null points', () => {
    const series = [
      { version: 3, points: [pt(1, 1, 10), pt(2, null, null), pt(3, 2, 5)] },
    ];
    render(<ResultOverTime series={series} />);
    fireEvent.click(screen.getByRole('radio', { name: 'Net USDT' }));
    const table = screen.getByText(/Cumulative result/).closest('table')!;
    // 10 + 5, the null trade never counted as 0 movement but also skipped
    expect(table.textContent).toContain('+15.00 USDT');
  });

  it('shows the minus-BTC checkbox only when points carry minusBtcPct, and only in Sum mode', () => {
    const series = [
      { version: 3, points: [pt(1, 1, 10, { minusBtcPct: 0.2 }), pt(2, 1, 10, { minusBtcPct: 0.3 })] },
    ];
    render(<ResultOverTime series={series} />);
    expect(screen.getByLabelText('Show minus BTC')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Show minus BTC'));
    expect(screen.getByText(/Minus BTC: \+0\.50%/)).toBeInTheDocument();
    // hidden in Net USDT mode
    fireEvent.click(screen.getByRole('radio', { name: 'Net USDT' }));
    expect(screen.queryByLabelText('Show minus BTC')).not.toBeInTheDocument();
  });

  it('hides the checkbox entirely when no point has minusBtcPct', () => {
    render(<ResultOverTime series={twoVersionSeries} />);
    expect(screen.queryByLabelText('Show minus BTC')).not.toBeInTheDocument();
  });

  it('samples at most 20 points for the hidden table', () => {
    const many = Array.from({ length: 50 }, (_, i) => pt(i, 1));
    const rows = sampled(many);
    expect(rows).toHaveLength(20);
    expect(rows[0]).toBe(many[0]);
    expect(rows[19]).toBe(many[47]);
  });
});
