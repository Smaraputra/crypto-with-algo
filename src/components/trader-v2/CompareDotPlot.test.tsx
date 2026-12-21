import { render, screen, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { VersionCell, VersionsData } from '@/lib/trader/web/views';
import { CompareDotPlot, pairPlotRows } from './CompareDotPlot';

vi.mock('@/lib/chart-theme', async (importOriginal) => {
  const mod = await importOriginal<typeof import('@/lib/chart-theme')>();
  return {
    ...mod,
    useChartTheme: () => ({
      ...mod.LIGHT_CHART_THEME_FALLBACK,
    }),
  };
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
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('every row renders its label: dotted, withheld, never-shown and no-trades', () => {
    render(
      <CompareDotPlot
        data={data([
          cell({ book: 't80d', closed: 118, result: { basis: 'gross-pct', value: 0.42, n: 118, withheld: null }, stats }),
          cell({ book: 't80', withheld: 'pairs', pairs: { signal: 't80', closed: 57, min: 100 }, closed: 2 }),
          cell({ book: 'p1a', withheld: 'p1a-rule', closed: 4 }),
          cell({ book: 'stf', withheld: 'pairs', closed: 1 }),
        ])}
        version={CUR}
      />
    );

    // Book tags render as DOM text for every row, dotted or not.
    expect(screen.getAllByText('T80-DYN').length).toBeGreaterThanOrEqual(1);
    // The note renders on the row label and again in the hidden table.
    expect(screen.getAllByText(/withheld, 57 of 100 pairs/).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText(/result never shown \(P1-A rule\)/).length).toBeGreaterThanOrEqual(1);
    // Withheld without a pair count reads as unknown, never "0 pairs".
    expect(screen.getAllByText(/^STF$/)[0].parentElement).toHaveTextContent('withheld');
    // Books absent from the version still name themselves.
    expect(screen.getAllByText('no closed trades').length).toBeGreaterThan(0);
    // Family headings render for the multi-book families.
    for (const name of ['T80 family', 'PC90 family', 'MT90 family', 'STF family']) {
      expect(screen.getByText(name)).toBeInTheDocument();
    }
  });

  it('dots land left to right in the order of their means, with intervals only where stats.interval exists', () => {
    const { container } = render(
      <CompareDotPlot
        data={data([
          cell({ book: 't80d', closed: 118, result: { basis: 'gross-pct', value: 0.42, n: 118, withheld: null }, stats }),
          cell({ book: 'pc90d', closed: 50, result: { basis: 'gross-pct', value: -0.3, n: 50, withheld: null }, stats: { ...stats, mean: -0.3, n: 50, interval: null } }),
          cell({ book: 'stf', closed: 90, result: { basis: 'gross-pct', value: 0.9, n: 90, withheld: null }, stats: { ...stats, mean: 0.9, n: 90 } }),
        ])}
        version={CUR}
      />
    );

    const dots = [...container.querySelectorAll<HTMLElement>('[data-dot]')].map((el) => ({
      book: el.dataset.book,
      value: Number(el.dataset.value),
      left: parseFloat(el.style.left),
    }));
    // The DOM order stays the book order (never sorted by value); positions follow the means.
    expect(dots.map((d) => d.book)).toEqual(['t80d', 'pc90d', 'stf']);
    const byBook = new Map(dots.map((d) => [d.book, d]));
    expect(byBook.get('pc90d')!.left).toBeLessThan(byBook.get('t80d')!.left);
    expect(byBook.get('t80d')!.left).toBeLessThan(byBook.get('stf')!.left);

    // Intervals only where stats.interval is non-null.
    const intervals = [...container.querySelectorAll<HTMLElement>('[data-interval]')].map((el) => el.dataset.book);
    expect(intervals).toEqual(['t80d', 'stf']);

    // Dotted rows are focusable and carry the tooltip facts for assistive tech.
    const track = container.querySelector('[aria-label*="T80-DYN: mean a trade +0.42%"]');
    expect(track).not.toBeNull();
    expect(track).toHaveAttribute('tabindex', '0');
  });

  it('the hidden table reads the same numbers: per-trade mean, exact interval, trades, and the label rows', () => {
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

  it('the control dot reads the per-trade mean, never the version total', () => {
    const { container } = render(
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

    const dot = container.querySelector<HTMLElement>('[data-dot][data-book="control"]')!;
    expect(dot.dataset.value).toBe('2.5');
    expect(container.querySelector('[data-interval][data-book="control"]')).not.toBeNull();

    const table = screen.getByRole('table');
    const controlRow = within(table).getByRole('rowheader', { name: 'CONTROL' }).closest('tr')!;
    expect(controlRow).toHaveTextContent('+2.50 USDT');
    expect(controlRow).toHaveTextContent('+1.00 USDT to +4.00 USDT');
    expect(controlRow).not.toHaveTextContent('120.00');
  });

  it('a family heading row leads every multi-book group on the axis, and never reaches the hidden table', () => {
    const cells = [
      cell({ book: 't80d', closed: 118, result: { basis: 'gross-pct', value: 0.42, n: 118, withheld: null }, stats }),
    ];
    const rows = pairPlotRows(new Map(cells.map((c) => [`${c.book}|${c.version}`, c])), CUR);

    expect(rows.filter((r) => r.label).map((r) => r.tag)).toEqual(['T80 family', 'PC90 family', 'MT90 family', 'STF family']);
    expect(rows[0].tag).toBe('P1-A'); // single-book family: no heading
    expect(rows[1].tag).toBe('T80 family');
    expect(rows[2].tag).toBe('T80');
    expect(rows[rows.findIndex((r) => r.tag === 'PC90 family') + 1].tag).toBe('PC90');

    render(<CompareDotPlot data={data(cells)} version={CUR} />);
    const table = screen.getByRole('table');
    expect(within(table).queryByText(/family/)).not.toBeInTheDocument();
  });

  it('compact adds the full-compare link and the noise note is always present', () => {
    render(<CompareDotPlot data={data([])} version={CUR} compact />);
    expect(screen.getByRole('link', { name: 'Open full compare' })).toHaveAttribute('href', '/trader/compare');
    expect(screen.getByText(/the order of the dots is not a ranking/)).toBeInTheDocument();
  });
});
