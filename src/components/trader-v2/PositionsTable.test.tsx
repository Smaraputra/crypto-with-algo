import { fireEvent, render, screen, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import type { OpenPositionRow } from '@/lib/trader/web/views';
import { PositionsTable } from './PositionsTable';

const nowMs = 1700000000000;

const fullRow: OpenPositionRow = {
  position: {
    positionId: 'pos-1',
    book: 'control',
    engineVersion: 1,
    ruleId: 'rule-ctrl',
    symbol: 'BTCUSDT',
    side: 'long',
    entryPrice: 50000,
    entryT: nowMs,
    leverage: 1,
    status: 'open',
    exitT: null,
    exitReason: null,
    qty: 0.1,
    liquidationPrice: null,
    fees: 1,
    funding: 0,
    realisedPnl: null,
    exitPlan: {
      stopPrice: 48000,
      timeStopAt: nowMs + (2 * 60 + 58) * 60 * 1000, // 2h 58m
    },
  },
  access: 'full',
  mark: 52000,
  unrealisedUsdt: 200,
  unrealisedPct: 4,
};

const p1aRow: OpenPositionRow = {
  position: {
    positionId: 'pos-2',
    book: 'p1a',
    engineVersion: 1,
    ruleId: 'rule-p1a',
    symbol: 'ETHUSDT',
    side: 'short',
    entryPrice: 3125.55,
    entryT: nowMs + 1000,
    leverage: 1,
    status: 'open',
    exitT: null,
    exitReason: null,
    exitPlan: {
      timeStopAt: null,
    },
  },
  access: 'entry-only',
  mark: null,
  unrealisedUsdt: null,
  unrealisedPct: null,
};

const t80Row: OpenPositionRow = {
  position: {
    positionId: 'pos-3',
    book: 't80',
    engineVersion: 1,
    ruleId: 'rule-t80',
    symbol: 'SOLUSDT',
    side: 'long',
    entryPrice: 150,
    entryT: nowMs + 2000,
    leverage: 1,
    status: 'open',
    exitT: null,
    exitReason: null,
    exitPlan: {
      timeStopAt: null,
    },
  },
  access: 'entry-only',
  mark: null,
  unrealisedUsdt: null,
  unrealisedPct: null,
};

describe('PositionsTable', () => {
  it('renders a full row with mark, signed unrealised USDT/pct, direction colours, and time left', () => {
    render(<PositionsTable rows={[fullRow]} nowMs={nowMs} caption="Open positions" />);

    const table = screen.getByRole('table');
    const withinTable = within(table);

    expect(withinTable.getByText('CONTROL')).toBeInTheDocument();
    expect(withinTable.getByText('BTC')).toBeInTheDocument();
    expect(withinTable.getByText('Long')).toBeInTheDocument();
    expect(withinTable.getByText('50,000.00')).toBeInTheDocument();
    expect(withinTable.getByText('52,000.00')).toBeInTheDocument();

    const usdtEl = withinTable.getByText('+200.00 USDT');
    expect(usdtEl).toBeInTheDocument();
    expect(usdtEl).toHaveClass('text-up');

    const pctEl = withinTable.getByText('+4.00%');
    expect(pctEl).toBeInTheDocument();
    expect(pctEl).toHaveClass('text-up');

    expect(withinTable.getByText('48,000.00')).toBeInTheDocument();
    expect(withinTable.getByText('2h 58m')).toBeInTheDocument();
  });

  it('renders an entry-only p1a row with one withheld cell over Mark, Unrealised and Stop, and no 0.00', () => {
    render(<PositionsTable rows={[p1aRow]} nowMs={nowMs} caption="Open positions" />);

    const table = screen.getByRole('table');
    const withinTable = within(table);

    expect(withinTable.getByText('P1-A')).toBeInTheDocument();
    expect(withinTable.getByText('ETH')).toBeInTheDocument();
    expect(withinTable.getByText('Short')).toBeInTheDocument();

    const withheldEls = withinTable.getAllByText('not shown (P1-A rule)');
    expect(withheldEls).toHaveLength(1); // one cell spans Mark, Unrealised and Stop

    // Check that 0.00 is not in the row
    const rowEl = withinTable.getByText('P1-A').closest('tr');
    expect(rowEl?.textContent).not.toContain('0.00');
  });

  it('renders an entry-only t80 row with withheld until 100 pairs', () => {
    render(<PositionsTable rows={[t80Row]} nowMs={nowMs} caption="Open positions" />);

    const table = screen.getByRole('table');
    const withinTable = within(table);

    expect(withinTable.getByText('T80')).toBeInTheDocument();
    expect(withinTable.getByText('SOL')).toBeInTheDocument();

    const withheldEls = withinTable.getAllByText('withheld until 100 pairs');
    expect(withheldEls).toHaveLength(1);
  });

  it('renders empty notice when rows are empty', () => {
    render(<PositionsTable rows={[]} nowMs={nowMs} caption="Open positions" />);

    expect(screen.getByText('No open positions.')).toBeInTheDocument();
    expect(
      screen.getByText('The engine enters at a 4h close when a rule signals.')
    ).toBeInTheDocument();
  });

  it('grouped: one body per book in book order, full access open, entry-only closed until toggled', () => {
    render(
      <PositionsTable
        rows={[t80Row, fullRow, p1aRow]}
        nowMs={nowMs}
        caption="Open positions of every book"
        groupByBook
        pairsByBook={{ t80: { closed: 40, min: 100 } }}
      />
    );

    const table = screen.getByRole('table');
    const withinTable = within(table);

    const headers = [
      withinTable.getByRole('button', { name: 'CONTROL, 1 open, 1 long, 0 short' }),
      withinTable.getByRole('button', { name: 'P1-A, 1 open, 0 long, 1 short' }),
      withinTable.getByRole('button', { name: 'T80, 1 open, 1 long, 0 short' }),
    ];

    // Book order in the table follows BOOK_ORDER, not the order the rows came in.
    expect(headers.map((h) => h.textContent)).toEqual([
      'CONTROL, 1 open, 1 long, 0 short',
      'P1-A, 1 open, 0 long, 1 short',
      'T80, 1 open, 1 long, 0 short',
    ]);

    // Full access starts expanded, entry-only starts collapsed; the withheld book names its pair progress.
    expect(headers[0]).toHaveAttribute('aria-expanded', 'true');
    expect(headers[1]).toHaveAttribute('aria-expanded', 'false');
    expect(headers[2]).toHaveAttribute('aria-expanded', 'false');
    expect(withinTable.getByText('not shown (P1-A rule)')).toBeInTheDocument();
    expect(withinTable.getByText('withheld, 40 of 100 pairs')).toBeInTheDocument();

    // Every group toggle, desktop and phone, controls an element that exists while collapsed.
    for (const button of screen.getAllByRole('button', { hidden: true })) {
      const controls = button.getAttribute('aria-controls');
      if (controls) expect(document.getElementById(controls)).not.toBeNull();
    }

    // The collapsed book's row is hidden until its header is toggled.
    expect(withinTable.queryByText('SOL')).toBeNull();
    fireEvent.click(headers[2]);
    expect(headers[2]).toHaveAttribute('aria-expanded', 'true');
    expect(withinTable.getByText('SOL')).toBeInTheDocument();
  });

  it('renders phone card list with one card per row', () => {
    const { container } = render(
      <PositionsTable rows={[fullRow, p1aRow, t80Row]} nowMs={nowMs} caption="Open positions" />
    );

    const mobileList = container.querySelector('.md\\:hidden');
    expect(mobileList).toBeInTheDocument();
    const cards = mobileList?.querySelectorAll('[data-testid^="position-card-"]');
    expect(cards).toHaveLength(3);
  });
});

describe('timeLeft', () => {
  it('reads the time to the time stop, and "due" once it is reached or passed', async () => {
    const { timeLeft } = await import('./PositionsTable');
    expect(timeLeft(1_000 + 10_680_000, 1_000)).toBe('2h 58m');
    expect(timeLeft(5_000, 5_000)).toBe('due');
    expect(timeLeft(5_000, 9_000)).toBe('due');
  });
});

describe('PositionsTable compact variant', () => {
  it('groups by book, shows four columns only, and sums unrealised on a full-access group', () => {
    render(
      <PositionsTable
        rows={[
          fullRow,
          { ...fullRow, position: { ...fullRow.position, positionId: 'pos-9', symbol: 'ETHUSDT', side: 'short' }, unrealisedUsdt: -50 },
          p1aRow,
        ]}
        nowMs={nowMs}
        caption="Open positions of every book"
        variant="compact"
        pairsByBook={{ p1a: { closed: 4, min: 100 } }}
      />
    );

    const table = screen.getByRole('table');
    // Four columns only: no Rule, Entry, Mark or Stop header.
    for (const name of ['Coin', 'Side', 'Unrealised', 'Time left']) {
      expect(within(table).getByRole('columnheader', { name })).toBeInTheDocument();
    }
    for (const name of ['Rule', 'Entry', 'Mark', 'Stop']) {
      expect(within(table).queryByRole('columnheader', { name })).not.toBeInTheDocument();
    }

    // Full group starts expanded: two control rows, the group line carries the summed unrealised.
    expect(within(table).getByRole('button', { name: /CONTROL, 2 open, 1 long, 1 short/ })).toBeInTheDocument();
    expect(within(table).getByText('+150.00 USDT')).toBeInTheDocument();
    expect(within(table).getByText('BTC')).toBeInTheDocument();
    expect(within(table).getByText('ETH')).toBeInTheDocument();
    expect(within(table).getAllByText(/\+?-?\d+\.\d{2} USDT|\+?-?\d+\.\d{2}%/).length).toBeGreaterThan(0);

    // Withheld group starts collapsed; expanding shows the withheld cell, never a figure.
    expect(within(table).getByRole('button', { name: /P1-A, 1 open, 0 long, 1 short/ })).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(within(table).getByRole('button', { name: /P1-A, 1 open, 0 long, 1 short/ }));
    // The group header repeats the withheld reason; the row's is the span inside a 4-cell tr.
    const withheldCell = within(table)
      .getAllByText('not shown (P1-A rule)')
      .find((el) => el.closest('tr')?.querySelectorAll('td').length === 4)!;
    expect(withheldCell).toBeInTheDocument();
    // Four cells per row in the compact form.
    expect(withheldCell.closest('tr')!.querySelectorAll('td')).toHaveLength(4);
  });
});
