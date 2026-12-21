import { render, screen, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { VersionCell, VersionsData } from '@/lib/trader/web/views';
import { CompareDotPlot, pairPlotRows } from './CompareDotPlot';

vi.mock('@/lib/chart-theme', () => ({
  useChartTheme: () => ({
    grid: '#E2E5E9',
    crosshair: '#7C8490',
    up: '#067346',
    down: '#C21F36',
    volume: '#E4E7EB',
    text: '#0F1114',
    mutedText: '#59606B',
    line: '#E2E5E9',
    accentLine: '#067346',
    ink2: '#454B55',
  }),
}));

vi.mock('recharts', async (importOriginal) => {
  const { rechartsWithSizedContainer } = await import('@/test/recharts');
  return rechartsWithSizedContainer(await importOriginal<Record<string, unknown>>());
});

const CUR = 9;

function cell(over: Partial<VersionCell>): VersionCell {
  return { book: 't80d', version: CUR, closed: 3, entriesPerDay: [], ...over };
}

function data(cells: VersionCell[]): VersionsData {
  return {
    nowMs: 1_700_000_000_000,
    versions: [CUR],
    current: CUR,
    cells,
    pairDiffs: [],
    ruleSettings: { engineVersion: CUR, twins: {}, rows: [] },
    truncatedBooks: [],
  };
}

const stats = { mean: 0.42, sd: 1.2, n: 118, interval: [0.2, 0.64] as [number, number], hitRate: 0.5, avgHoldMs: 1, feesPerTrade: 0.1, exits: {} };

describe('CompareDotPlot', () => {
  it('the hidden table reads the same numbers as the chart: mean, interval, trades, and the label rows', () => {
    render(
      <CompareDotPlot
        data={data([
          cell({ book: 't80d', closed: 118, result: { basis: 'gross-pct', value: 0.42, n: 118, withheld: null }, stats }),
          cell({ book: 'control', closed: 35, result: { basis: 'net-usdt', value: 612.3, n: 35, withheld: null }, stats: { ...stats, mean: 17.5, n: 35 } }),
          cell({ book: 't80', withheld: 'pairs', pairs: { signal: 't80', closed: 57, min: 100 }, closed: 2 }),
          cell({ book: 'p1a', withheld: 'p1a-rule', closed: 4 }),
          cell({ book: 'stf', withheld: 'pairs', closed: 1 }),
        ])}
        version={CUR}
      />
    );

    const table = screen.getByRole('table');
    expect(within(table).getByRole('rowheader', { name: 'T80-DYN' })).toBeInTheDocument();
    const t80dRow = within(table).getByRole('rowheader', { name: 'T80-DYN' }).closest('tr')!;
    expect(t80dRow).toHaveTextContent('+0.42%');
    expect(t80dRow).toHaveTextContent('+0.20% to +0.64%');
    expect(t80dRow).toHaveTextContent('118');

    const controlRow = within(table).getByRole('rowheader', { name: 'CONTROL' }).closest('tr')!;
    // The dot reads stats.mean (per trade), not result.value (the version total).
    expect(controlRow).toHaveTextContent('+17.50 USDT');
    expect(controlRow).not.toHaveTextContent('612.30');
    expect(controlRow).toHaveTextContent('+0.20 USDT to +0.64 USDT');

    const t80Row = within(table).getByRole('rowheader', { name: 'T80' }).closest('tr')!;
    expect(t80Row).toHaveTextContent('withheld, 57 of 100 pairs');

    const p1aRow = within(table).getByRole('rowheader', { name: 'P1-A' }).closest('tr')!;
    expect(p1aRow).toHaveTextContent('result never shown (P1-A rule)');

    const stfRow = within(table).getByRole('rowheader', { name: 'STF' }).closest('tr')!;
    expect(stfRow).toHaveTextContent('withheld');

    const mt90Row = within(table).getByRole('rowheader', { name: 'MT90' }).closest('tr')!;
    expect(mt90Row).toHaveTextContent('no closed trades');
  });

  it('a row with no stats draws no dot; its axis label reads the withheld note', () => {
    render(
      <CompareDotPlot
        data={data([
          cell({ book: 't80d', closed: 118, result: { basis: 'gross-pct', value: 0.42, n: 118, withheld: null }, stats }),
          cell({ book: 't80', withheld: 'pairs', pairs: { signal: 't80', closed: 57, min: 100 }, closed: 2 }),
        ])}
        version={CUR}
      />
    );

    // The withheld row's label renders on the axis tick (tspan) and in the hidden table.
    expect(screen.getAllByText(/withheld, 57 of 100 pairs/).length).toBeGreaterThanOrEqual(1);
    // One dot only (t80d has an interval -> one scatter series with an error bar).
    const { container } = render(
      <CompareDotPlot
        data={data([cell({ book: 't80d', closed: 118, result: { basis: 'gross-pct', value: 0.42, n: 118, withheld: null }, stats })])}
        version={CUR}
      />
    );
    expect(container.querySelectorAll('.recharts-errorBar').length).toBeGreaterThan(0);
  });

  it('a cell with statistics but no interval draws a dot without a bar', () => {
    const { container } = render(
      <CompareDotPlot
        data={data([
          cell({ book: 't80d', closed: 10, result: { basis: 'gross-pct', value: 0.42, n: 10, withheld: null }, stats: { ...stats, n: 10, interval: null } }),
        ])}
        version={CUR}
      />
    );
    expect(container.querySelectorAll('.recharts-errorBar')).toHaveLength(0);
  });

  it('compact adds the full-compare link and the noise note is always present', () => {
    render(<CompareDotPlot data={data([])} version={CUR} compact />);
    expect(screen.getByRole('link', { name: 'Open full compare' })).toHaveAttribute('href', '/trader/compare');
    expect(screen.getByText(/the order of the dots is not a ranking/)).toBeInTheDocument();
  });

  it('the control dot reads the per-trade mean, never the version total', () => {
    render(
      <CompareDotPlot
        data={data([
          cell({
            book: 'control',
            closed: 48,
            result: { basis: 'net-usdt', value: 120, n: 48, withheld: null },
            stats: { ...stats, mean: 2.5, n: 48, interval: [1.0, 4.0] as [number, number] },
          }),
        ])}
        version={CUR}
      />
    );

    const table = screen.getByRole('table');
    const controlRow = within(table).getByRole('rowheader', { name: 'CONTROL' }).closest('tr')!;
    expect(controlRow).toHaveTextContent('+2.50 USDT');
    expect(controlRow).toHaveTextContent('+1.00 USDT to +4.00 USDT');
    expect(controlRow).not.toHaveTextContent('120.00');
  });

  it('a muted family heading row leads every multi-book group on the axis, and never reaches the hidden table', () => {
    // Recharts renders no YAxis ticks in jsdom, so the labels are asserted on the rows the axis reads.
    const cells = [
      cell({ book: 't80d', closed: 118, result: { basis: 'gross-pct', value: 0.42, n: 118, withheld: null }, stats }),
    ];
    const rows = pairPlotRows(new Map(cells.map((c) => [`${c.book}|${c.version}`, c])), CUR);

    const familyTags = ['T80 family', 'PC90 family', 'MT90 family', 'STF family'];
    expect(rows.filter((r) => r.label).map((r) => r.tag)).toEqual(familyTags);
    // Each heading sits immediately before its family's first book row.
    expect(rows[0].tag).toBe('P1-A'); // single-book family: no heading
    expect(rows[1].tag).toBe('T80 family');
    expect(rows[2].tag).toBe('T80');
    expect(rows[rows.findIndex((r) => r.tag === 'PC90 family') + 1].tag).toBe('PC90');

    render(<CompareDotPlot data={data(cells)} version={CUR} />);
    const table = screen.getByRole('table');
    expect(within(table).queryByText(/family/)).not.toBeInTheDocument();
  });
});
