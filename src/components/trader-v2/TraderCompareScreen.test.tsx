import { render, screen, fireEvent, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { VersionCell, VersionsData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { OtherStatsTable, PairDiffsTable, RuleSettingsMatrix, TraderCompareScreen } from './TraderCompareScreen';

const mockReplace = vi.hoisted(() => vi.fn());
vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: mockReplace }),
}));

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

vi.mock('@/lib/chart-theme', async (importOriginal) => {
  const mod = await importOriginal<typeof import('@/lib/chart-theme')>();
  return { ...mod, useChartTheme: () => mod.LIGHT_CHART_THEME_FALLBACK };
});

const CUR = 9;
const DAY = 86_400_000;

function cell(over: Partial<VersionCell>): VersionCell {
  return { book: 't80d', version: CUR, closed: 3, entriesPerDay: [], ...over };
}

const stats = {
  mean: 0.42, sd: 1.2, n: 118,
  interval: [0.2, 0.64] as [number, number],
  hitRate: 0.55, avgHoldMs: 9 * 3_600_000, feesPerTrade: 0.83,
  exits: { time_stop: 60, stop: 34, information: 18, target: 6 },
};

const versionsData: VersionsData = {
  nowMs: 1_700_000_000_000,
  versions: [9, 8, 4],
  current: CUR,
  cells: [
    cell({ book: 'control', version: 9, closed: 35, result: { basis: 'net-usdt', value: 612.3, n: 35, withheld: null }, stats: { ...stats, n: 35 }, entriesPerDay: [{ day: 1000 * DAY, long: 20, short: 15 }] }),
    cell({ book: 't80d', version: 9, closed: 118, result: { basis: 'gross-pct', value: 0.42, n: 118, withheld: null }, stats, entriesPerDay: [{ day: 1000 * DAY, long: 6, short: 2 }, { day: 1002 * DAY, long: 3, short: 1 }] }),
    cell({ book: 't80', version: 9, closed: 2, withheld: 'pairs', pairs: { signal: 't80', closed: 57, min: 100 }, entriesPerDay: [{ day: 1000 * DAY, long: 1, short: 1 }] }),
    cell({ book: 'p1a', version: 9, closed: 4, withheld: 'p1a-rule' }),
    cell({ book: 't80d', version: 4, closed: 40, result: { basis: 'gross-pct', value: 0.1, n: 40, withheld: null }, stats: { ...stats, n: 40, interval: null } }),
  ],
  pairDiffs: [
    // diff is a fraction of entry notional, as the pair report computes it (0.0011 = +0.11%).
    { signal: 't80', version: 9, staticBook: 't80', dynamicBook: 't80d', closedPairs: 104, min: 100, diff: { mean: 0.0011, interval: [-0.0008, 0.003] } },
    { signal: 'pc90', version: 9, staticBook: 'pc90', dynamicBook: 'pc90d', closedPairs: 57, min: 100 },
    { signal: 't80', version: 4, staticBook: 't80', dynamicBook: 't80d', closedPairs: 118, min: 100, diff: { mean: 0.0018, interval: null } },
  ],
  ruleSettings: {
    engineVersion: 9,
    twins: { t80: 't80d', t80d: 't80' },
    rows: [
      {
        group: 'signal', key: 'hold', label: 'Hold time',
        values: {
          t80: { short: '1 bar', full: 'at most 1 bar (4 h) after the signal bar closed' },
          t80d: { short: '24 bars', full: 'at most 24 bars (4 d) after the signal bar closed' },
          control: { short: '3 bars', full: 'at most 3 bars after the signal bar closed' },
        },
      },
      {
        group: 'signal', key: 'leverage', label: 'Leverage',
        values: {
          t80: { short: '1x', full: 'a leverage of 1' },
          t80d: { short: '1x', full: 'a leverage of 1' },
        },
      },
      {
        group: 'exit', key: 'stop', label: 'Protective stop',
        values: {
          t80: { short: 'none', full: 'no protective stop' },
        },
      },
    ],
  },
  truncatedBooks: [],
};

function mockQuery(over: Record<string, unknown> = {}) {
  vi.mocked(useTraderView).mockReturnValue({
    data: versionsData,
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
    dataUpdatedAt: versionsData.nowMs,
    refetch: vi.fn(),
    ...over,
  } as unknown as ReturnType<typeof useTraderView>);
}

describe('TraderCompareScreen', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders heading, the compare nav tab, the version switch without all-versions, and the four panels', () => {
    mockQuery();
    render(<TraderCompareScreen initialData={versionsData} initialVersion={9} />);

    expect(screen.getByRole('heading', { level: 1, name: 'Compare books' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Compare' })).toHaveAttribute('aria-current', 'page');
    for (const name of ['Rule settings', 'Mean result a trade', 'Other statistics', 'Dynamic minus static, per pair']) {
      expect(screen.getByRole('heading', { level: 2, name })).toBeInTheDocument();
    }
    const radios = screen.getAllByRole('radio').map((r) => r.getAttribute('value'));
    expect(radios).toEqual(['9', '8', '4']);
  });

  it('a version change replaces the URL without scrolling and re-reads the versioned panels', () => {
    mockQuery();
    render(<TraderCompareScreen initialData={versionsData} initialVersion={9} />);

    fireEvent.click(screen.getByRole('radio', { name: 'v4' }));
    expect(mockReplace).toHaveBeenCalledWith('/trader/compare?version=4', { scroll: false });

    // v4 has one pair row (t80, diff with no interval) and no pc90 row.
    const pairTable = screen.getByRole('table', { name: /Dynamic minus static difference/ });
    expect(within(pairTable).getAllByRole('row')).toHaveLength(2); // header + one pair
    expect(within(pairTable).getByText('T80-DYN minus T80')).toBeInTheDocument();
    expect(within(pairTable).queryByText(/PC90/)).not.toBeInTheDocument();
  });

  it('renders error notice and retry when the versions view fails', () => {
    const refetch = vi.fn();
    mockQuery({ data: undefined, isError: true, error: new Error('down'), refetch });
    render(<TraderCompareScreen initialData={versionsData} initialVersion={9} />);

    expect(screen.getByText('The compare data did not load.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(refetch).toHaveBeenCalledTimes(1);
  });
});

describe('RuleSettingsMatrix', () => {
  it('groups rows by setting group, sticks to short text, and marks twin differences', () => {
    render(<RuleSettingsMatrix settings={versionsData.ruleSettings} />);

    for (const name of ['Signal', 'Exit']) {
      expect(screen.getByText(name, { selector: 'th > span' })).toBeInTheDocument();
    }
    expect(screen.getByText(/Settings of engine version 9 \(current\)/)).toBeInTheDocument();

    // Hold time: t80d differs from its twin t80 -> bold; t80 vs t80d also differs -> bold; control has no twin -> plain.
    const t80dHold = screen.getAllByTitle('at most 24 bars (4 d) after the signal bar closed')[0];
    expect(t80dHold).toHaveClass('font-semibold');
    const ctrlHold = screen.getAllByTitle('at most 3 bars after the signal bar closed')[0];
    expect(ctrlHold).toHaveClass('text-foreground');
    expect(ctrlHold).not.toHaveClass('font-semibold');

    // Leverage: twins equal -> muted for both.
    const lev = screen.getAllByTitle('a leverage of 1');
    expect(lev.length).toBeGreaterThanOrEqual(2);
    for (const el of lev) expect(el).toHaveClass('text-muted-foreground');

    // The full text is in the DOM for assistive tech, not just the title.
    expect(screen.getByText('(at most 1 bar (4 h) after the signal bar closed)')).toHaveClass('sr-only');
    // A book with no value for a row reads n/a.
    const stopRow = screen.getByRole('rowheader', { name: 'Protective stop' }).closest('tr')!;
    expect(within(stopRow).getAllByText('n/a').length).toBeGreaterThan(0);
  });
});

describe('OtherStatsTable', () => {
  it('shows stats for full cells and only counts for withheld ones', () => {
    const cells = versionsData.cells.filter((c) => c.version === 9);
    render(<OtherStatsTable cells={cells} />);

    // t80d: hit rate text + bar, hold, fees, entries a day (12 entries over 3 days -> 4.0), exits bar.
    const t80dRow = screen.getByRole('rowheader', { name: 'T80-DYN' }).closest('tr')!;
    expect(t80dRow).toHaveTextContent('55.0%');
    expect(t80dRow).toHaveTextContent('9h');
    expect(t80dRow).toHaveTextContent('0.83 USDT');
    expect(t80dRow).toHaveTextContent('4.0');
    expect(within(t80dRow).getByRole('img', { name: /T80-DYN: time stop 60, stop 34, information exit 18, take profit 6/ })).toBeInTheDocument();
    const targetSeg = within(t80dRow).getByTitle('take profit: 6');
    expect(targetSeg).toHaveClass('cell-absent');
    expect(within(t80dRow).getByTitle('time stop: 60')).toHaveClass('bg-foreground');

    // t80 withheld: closed + entries a day shown, everything else withheld.
    const t80Row = screen.getByRole('rowheader', { name: 'T80' }).closest('tr')!;
    expect(t80Row).toHaveTextContent('withheld');
    expect(t80Row).not.toHaveTextContent('55.0%');
    expect(t80Row).not.toHaveTextContent('0.83 USDT');
    // entries a day: 2 entries on one day -> 2.0; closed 2.
    expect(t80Row).toHaveTextContent('2.0');

    // P1-A reads never shown.
    const p1aRow = screen.getByRole('rowheader', { name: 'P1-A' }).closest('tr')!;
    expect(p1aRow).toHaveTextContent('never shown');
    expect(within(p1aRow).queryByRole('img')).not.toBeInTheDocument();

    // Books with no cell in the version are skipped entirely.
    expect(screen.queryByRole('rowheader', { name: 'PC90' })).not.toBeInTheDocument();
  });

  it('a full-access book with no closed trades reads n/a, never withheld', () => {
    render(<OtherStatsTable cells={[cell({ book: 't80x', closed: 0, result: { basis: 'none', value: null, n: 0, withheld: null } })]} />);
    const row = screen.getByRole('rowheader', { name: 'T80-X' }).closest('tr')!;
    expect(row).toHaveTextContent('n/a');
    expect(row).not.toHaveTextContent('withheld');
  });
});

describe('PairDiffsTable', () => {
  it('shows the diff with its interval at 100+ pairs and withheld below, with the progress rail', () => {
    const diffs = versionsData.pairDiffs.filter((d) => d.version === 9);
    render(<PairDiffsTable diffs={diffs} />);

    const t80Row = screen.getByRole('rowheader', { name: 'T80-DYN minus T80' }).closest('tr')!;
    expect(t80Row).toHaveTextContent('+0.11%');
    expect(t80Row).toHaveTextContent('95%: -0.08% to +0.30%');
    expect(within(t80Row).getByRole('img', { name: /104 of 100 closed pairs/ })).toBeInTheDocument();

    const pc90Row = screen.getByRole('rowheader', { name: 'PC90-DYN minus PC90' }).closest('tr')!;
    expect(pc90Row).toHaveTextContent('withheld');
    expect(pc90Row).not.toHaveTextContent('%');
    expect(pc90Row).toHaveTextContent('appears at 100 pairs');
    expect(within(pc90Row).getByRole('img', { name: /57 of 100 closed pairs/ })).toBeInTheDocument();

    // A diff without an interval prints the mean only.
    const v4 = versionsData.pairDiffs.filter((d) => d.version === 4);
    render(<PairDiffsTable diffs={v4} />);
    const v4Row = screen.getAllByRole('rowheader', { name: 'T80-DYN minus T80' })[1].closest('tr')!;
    expect(v4Row).toHaveTextContent('+0.18%');
    expect(v4Row).not.toHaveTextContent('95%');
  });
});
