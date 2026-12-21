import { fireEvent, render, screen, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import type { VersionCell, VersionsData } from '@/lib/trader/web/views';
import { VersionMap } from './VersionMap';

const CUR = 9;

function cell(over: Partial<VersionCell>): VersionCell {
  return {
    book: 't80d',
    version: CUR,
    closed: 3,
    entriesPerDay: [],
    ...over,
  };
}

function data(cells: VersionCell[], versions = [CUR]): VersionsData {
  return {
    nowMs: 1_700_000_000_000,
    versions,
    current: CUR,
    cells,
    pairDiffs: [],
    ruleSettings: { engineVersion: CUR, twins: {}, rows: [] },
    truncatedBooks: [],
  };
}

describe('VersionMap', () => {
  it('renders the two row groups, the current column marker and the footnote', () => {
    render(<VersionMap data={data([cell({ book: 'control', result: { basis: 'net-usdt', value: 12.3, n: 3, withheld: null } })])} current={CUR} />);

    expect(screen.getByText('Control, net USDT')).toBeInTheDocument();
    expect(screen.getByText('Static and dynamic pairs, gross % a trade')).toBeInTheDocument();
    expect(screen.getAllByText('Groups are not ranked against each other: each reports on its own basis.')).toHaveLength(2);
    expect(screen.getByText('Counts are always shown. A result needs its own version to reach 100 closed pairs.')).toBeInTheDocument();

    const th = screen.getByRole('columnheader', { name: 'v9' });
    expect(th).toHaveClass('border-t-2');
    expect(th).toHaveClass('border-foreground');
  });

  it('a cell with a result links to the book page with an aria-label, signed and coloured', () => {
    render(
      <VersionMap
        data={data([
          cell({ book: 't80d', result: { basis: 'gross-pct', value: -0.42, n: 118, withheld: null }, closed: 118 }),
          cell({ book: 'control', result: { basis: 'net-usdt', value: 12.3, n: 3, withheld: null }, closed: 3 }),
        ])}
        current={CUR}
      />
    );

    const link = screen.getByRole('link', { name: /T80-DYN in v9: 118 closed, result -0.42%/ });
    expect(link).toHaveAttribute('href', '/trader/books/t80d?version=9');
    expect(within(link).getByText('-0.42%')).toHaveClass('text-down');
    expect(screen.getByRole('link', { name: /CONTROL in v9: 3 closed, result \+12.30 USDT/ })).toBeInTheDocument();
    expect(within(screen.getByRole('link', { name: /CONTROL/ })).getByText('+12.30 USDT')).toHaveClass('text-up');
  });

  it('a truncated count reads at least', () => {
    render(
      <VersionMap
        data={data([
          cell({ book: 't80d', closed: 1000, truncated: true, result: { basis: 'gross-pct', value: 0.1, n: 1000, withheld: null } }),
        ])}
        current={CUR}
      />
    );
    expect(screen.getByText('at least')).toBeInTheDocument();
  });

  it('withheld cells: P1-A text, a pair count with a rail, an unknown count as withheld only, and no result number anywhere', () => {
    render(
      <VersionMap
        data={data([
          cell({ book: 'p1a', withheld: 'p1a-rule', closed: 4 }),
          cell({ book: 't80', withheld: 'pairs', pairs: { signal: 't80', closed: 57, min: 100 }, closed: 2 }),
          cell({ book: 'stf', withheld: 'pairs', closed: 1 }),
        ])}
        current={CUR}
      />
    );

    expect(screen.getByText('result never shown (P1-A rule)')).toBeInTheDocument();
    // The pair progress prints once, inside the rail; the cell line just reads withheld.
    expect(screen.getByRole('img', { name: 'T80 in v9: 57 of 100 closed pairs' })).toBeInTheDocument();
    expect(screen.getAllByText(/57 of 100 pairs/)).toHaveLength(1);

    // The withheld cells carry no result number: the only digits are the pair progress.
    const stfRow = screen.getByRole('rowheader', { name: 'STF' }).closest('tr')!;
    expect(stfRow.textContent).toContain('withheld');
    expect(stfRow.textContent?.replace(/\d+/g, '')).toBe('STFwithheld');
    const t80Row = screen.getByRole('rowheader', { name: 'T80' }).closest('tr')!;
    expect(t80Row.textContent).not.toMatch(/%|USDT/);
    const p1aRow = screen.getByRole('rowheader', { name: 'P1-A' }).closest('tr')!;
    expect(p1aRow.textContent).not.toMatch(/%|USDT/);
  });

  it('a book before its version reads as a hatched cell, never a zero', () => {
    const { container } = render(
      <VersionMap
        data={data([cell({ book: 'control', result: { basis: 'none', value: null, n: 0, withheld: null }, closed: 0 })])}
        current={CUR}
      />
    );

    const absent = container.querySelectorAll('td.cell-absent');
    // Every pairs-group book has no cell in v9: one hatched cell per book.
    expect(absent.length).toBe(14);
    expect(within(absent[0] as HTMLElement).getByText(/was not in v9/)).toBeInTheDocument();
    // Control got a result with basis none: the figure reads n/a, never a fabricated zero.
    // The control cell exists with no basis: its count stays visible as 'no closed trades'.
    expect(screen.getByText('no closed trades')).toBeInTheDocument();
  });

  it('shows the newest columns and reveals the rest behind the toggle', () => {
    const versions = [9, 8, 7, 6, 5, 4, 3, 2, 1];
    render(
      <VersionMap
        data={data([cell({ book: 'control', version: 9 }), cell({ book: 'control', version: 1 })], versions)}
        current={9}
      />
    );

    expect(screen.getByRole('columnheader', { name: 'v3' })).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'v2' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Show v1 and v2' }));
    expect(screen.getByRole('columnheader', { name: 'v2' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'v1' })).toBeInTheDocument();
  });

  it('a cell whose result has no basis shows the count and a muted no-trades line, never a link', () => {
    render(
      <VersionMap
        data={data([
          cell({ book: 't80d', version: 9, closed: 0, result: { basis: 'none', value: null, n: 0, withheld: null } }),
        ])}
        current={9}
      />
    );

    const row = screen.getByRole('rowheader', { name: 'T80-DYN' }).closest('tr')!;
    expect(row).toHaveTextContent('0');
    expect(row).toHaveTextContent('no closed trades');
    expect(row.querySelector('a')).toBeNull();
    expect(row).not.toHaveTextContent('n/a');
  });
});
