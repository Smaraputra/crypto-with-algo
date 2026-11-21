import { render, screen, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import type { BookRow } from '@/lib/trader/web/views';
import { BooksTable } from './BooksTable';

const mockBooks: BookRow[] = [
  {
    book: 'control',
    ruleTag: 'CONTROL',
    access: 'full',
    entries: 10,
    open: 2,
    closed: 8,
    long: 6,
    short: 4,
    result: {
      basis: 'net-usdt',
      value: 7.82,
      n: 5,
      withheld: null,
    },
    beatBtc: null,
    pairs: null,
  },
  {
    book: 't80d',
    ruleTag: 'T80-DYN',
    access: 'full',
    entries: 12,
    open: 1,
    closed: 11,
    long: 5,
    short: 7,
    result: {
      basis: 'gross-pct',
      value: -1.38,
      n: 7,
      withheld: null,
    },
    beatBtc: {
      above: 1,
      counted: 5,
    },
    pairs: null,
  },
  {
    book: 'p1a',
    ruleTag: 'P1-A',
    access: 'entry-only',
    entries: 5,
    open: 1,
    closed: 4,
    long: 2,
    short: 3,
    result: {
      basis: 'withheld',
      value: null,
      n: 4,
      withheld: 'p1a-rule',
    },
    beatBtc: null,
    pairs: null,
  },
  {
    book: 't80',
    ruleTag: 'T80',
    access: 'entry-only',
    entries: 6,
    open: 1,
    closed: 5,
    long: 3,
    short: 3,
    result: {
      basis: 'withheld',
      value: null,
      n: 5,
      withheld: 'pairs',
    },
    beatBtc: null,
    pairs: {
      signal: 't80' as NonNullable<BookRow['pairs']>['signal'],
      closed: 3,
      min: 100,
    },
  },
];

describe('BooksTable', () => {
  it('a withheld static twin shows its beat-BTC count as withheld, never a number of trades that beat BTC', () => {
    const twin: BookRow = {
      book: 'pc90', ruleTag: 'PC90', access: 'entry-only', entries: 5, open: 0, closed: 5, long: 0, short: 5,
      result: { basis: 'withheld', value: null, n: 5, withheld: 'pairs' },
      beatBtc: { above: null, counted: 5 },
      pairs: { signal: 'pc90', closed: 4, min: 100 },
    };
    const { container } = render(<BooksTable books={[twin]} />);
    expect(container.textContent).not.toMatch(/of 5/);
    expect(screen.getAllByText('withheld, 4 of 100 pairs').length).toBeGreaterThan(1);
  });

  it('renders net-usdt with +7.82 USDT and "net, 5 closed"', () => {
    render(<BooksTable books={mockBooks} />);
    const withinTable = within(screen.getByRole('table'));

    expect(withinTable.getByText('+7.82 USDT')).toBeInTheDocument();
    expect(withinTable.getByText('net, 5 closed')).toBeInTheDocument();
  });

  it('renders gross-pct with -1.38% (text-down) and "gross a trade, 7 closed"', () => {
    render(<BooksTable books={mockBooks} />);
    const withinTable = within(screen.getByRole('table'));

    const pctEl = withinTable.getByText('-1.38%');
    expect(pctEl).toBeInTheDocument();
    expect(pctEl).toHaveClass('text-down');
    expect(withinTable.getByText('gross a trade, 7 closed')).toBeInTheDocument();
  });

  it('renders withheld p1a as "not shown (P1-A rule)"', () => {
    render(<BooksTable books={mockBooks} />);
    const withinTable = within(screen.getByRole('table'));

    expect(withinTable.getByText('not shown (P1-A rule)')).toBeInTheDocument();
  });

  it('renders withheld t80 with pairs as "withheld, 3 of 100 pairs"', () => {
    render(<BooksTable books={mockBooks} />);
    const withinTable = within(screen.getByRole('table'));

    expect(withinTable.getByText('withheld, 3 of 100 pairs')).toBeInTheDocument();
  });

  it('renders rule links to /trader/books/${book}', () => {
    render(<BooksTable books={mockBooks} />);
    const withinTable = within(screen.getByRole('table'));

    const t80dLink = withinTable.getByRole('link', { name: 'T80-DYN' });
    expect(t80dLink).toHaveAttribute('href', '/trader/books/t80d');
  });

  it('has no element with aria-sort and no button in the table', () => {
    render(<BooksTable books={mockBooks} />);

    const table = screen.getByRole('table');
    expect(table.querySelector('[aria-sort]')).toBeNull();
    expect(table.querySelector('button')).toBeNull();
  });

  it('renders the muted note text under the table', () => {
    render(<BooksTable books={mockBooks} />);

    expect(
      screen.getByText(
        'Results use different bases and are not ranked. Every figure is a paper record, not the return of a validated rule.'
      )
    ).toBeInTheDocument();
  });
});
