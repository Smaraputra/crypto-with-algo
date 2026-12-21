import { render, screen, fireEvent, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { OverviewData, VersionsData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { TraderOverviewScreen } from './TraderOverviewScreen';

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

vi.mock('next/dynamic', () => ({
  default: () => () => <div data-testid="compare-dot-plot" />,
}));

const mockData: OverviewData = {
  nowMs: 1700000000000,
  health: [
    { service: 'engine', level: 'ok', label: 'running', cause: null },
    { service: 'demo', level: 'ok', label: 'halted on demo', cause: null, note: 'Held by the owner' },
    { service: 'signals', level: 'ok', label: 'running', cause: null },
    { service: 'live', level: 'ok', label: 'running', cause: null },
  ],
  deploy: {
    state: 'open',
    nextCloseMs: 1700000000000 + 3600000,
    opensAtMs: null,
  },
  restingOrders: 0,
  lastEvaluatedBarT: 1700000000000 - 3600000,
  market: {
    btc24hPct: 2.5,
    btc7dPct: 5.0,
    asOfMs: 1700000000000,
  },
  directions: {
    open: { long: 1, short: 0 },
    closed: { long: 2, short: 1 },
  },
  selection: {
    version: 1,
    window: { fromMs: 1690000000000, toMs: 1700000000000 },
    accessSegments: [{ fromMs: 1690000000000, toMs: 1700000000000 }],
    versions: [1],
  },
  openPositions: [],
  books: [],
  btc: { minutesAsked: 40, minutesFound: 40 },
  events: [],
  truncated: false,
  truncatedBooks: [],
};

const versionsData: VersionsData = {
  nowMs: 1700000000000,
  versions: [1],
  current: 1,
  cells: [],
  pairDiffs: [],
  ruleSettings: { engineVersion: 1, twins: {}, rows: [] },
  truncatedBooks: [],
};

type QueryShape = {
  data: unknown;
  isLoading: boolean;
  isFetching: boolean;
  isPlaceholderData?: boolean;
  isError: boolean;
  error: Error | null;
  dataUpdatedAt: number;
  refetch: () => void;
};

function queryResult(over: Partial<QueryShape> = {}): QueryShape {
  return {
    data: undefined,
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
    dataUpdatedAt: 0,
    refetch: vi.fn(),
    ...over,
  };
}

function mockQueries(overview: QueryShape, versions: QueryShape) {
  vi.mocked(useTraderView).mockImplementation(((view: string) =>
    view === 'versions' ? versions : overview) as unknown as typeof useTraderView);
}

describe('TraderOverviewScreen', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders heading h1 Trader, the sticky health line, and every level-2 section heading with data', () => {
    mockQueries(
      queryResult({ data: mockData, dataUpdatedAt: mockData.nowMs }),
      queryResult({ data: versionsData, dataUpdatedAt: versionsData.nowMs })
    );

    render(<TraderOverviewScreen initialData={mockData} />);

    expect(screen.getByRole('heading', { level: 1, name: 'Trader' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Nothing needs you' })).toBeInTheDocument();
    for (const name of ['Books by version', 'Open positions', 'Compare books', 'Recent events', 'Books', 'All open positions']) {
      expect(screen.getByRole('heading', { level: 2, name })).toBeInTheDocument();
    }
  });

  it('renders the four status chips, the KPI figures and the scrollable events region', () => {
    mockQueries(
      queryResult({ data: mockData, dataUpdatedAt: mockData.nowMs }),
      queryResult({ data: versionsData, dataUpdatedAt: versionsData.nowMs })
    );

    render(<TraderOverviewScreen initialData={mockData} />);

    for (const name of ['Engine', 'Demo follower', 'Signals', 'Live follower']) {
      // 'Engine' and 'Signals' also name nav links; the chip label adds a match.
      expect(screen.getAllByText(name).length).toBeGreaterThanOrEqual(1);
    }
    expect(screen.getByText('Held by the owner')).toBeInTheDocument();
    expect(screen.getByText('BTC perp, 24h')).toBeInTheDocument();
    expect(screen.getByText('+2.50%')).toBeInTheDocument();
    expect(screen.getByText('1 long, 0 short')).toBeInTheDocument();

    const region = screen.getByRole('region', { name: 'Recent events' });
    expect(region).toHaveClass('overflow-y-auto');
    expect(region).toHaveAttribute('tabindex', '0');
  });

  it('shows placeholders while the versions view loads, then the map and the compact compare', () => {
    mockQueries(
      queryResult({ data: mockData, dataUpdatedAt: mockData.nowMs }),
      queryResult({ isLoading: true, isFetching: true })
    );

    render(<TraderOverviewScreen initialData={mockData} />);
    expect(screen.getByText('Loading the books by version')).toBeInTheDocument();
    expect(screen.getByText('Loading the book comparison')).toBeInTheDocument();
  });

  it('a versions-view error gives a StateNotice with a retry in both panels', () => {
    const refetch = vi.fn();
    mockQueries(
      queryResult({ data: mockData, dataUpdatedAt: mockData.nowMs }),
      queryResult({ isError: true, error: new Error('down'), refetch })
    );

    render(<TraderOverviewScreen initialData={mockData} />);
    const notices = screen.getAllByText('The versions data did not load.');
    expect(notices).toHaveLength(2);
    fireEvent.click(screen.getAllByRole('button', { name: 'Try again' })[0]);
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it('the books and open-positions tables sit behind expanded toggles', () => {
    mockQueries(
      queryResult({ data: mockData, dataUpdatedAt: mockData.nowMs }),
      queryResult({ data: versionsData, dataUpdatedAt: versionsData.nowMs })
    );

    render(<TraderOverviewScreen initialData={mockData} />);

    const booksBtn = screen.getByRole('button', { name: 'Show the books table' });
    expect(booksBtn).toHaveAttribute('aria-expanded', 'false');
    // aria-controls must point at real elements even while collapsed.
    for (const id of ['books-table-region', 'all-open-positions-region']) {
      expect(document.getElementById(id)).not.toBeNull();
    }
    fireEvent.click(booksBtn);
    expect(booksBtn).toHaveAttribute('aria-expanded', 'true');

    const openBtn = screen.getByRole('button', { name: 'Show the open positions table' });
    expect(openBtn).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(openBtn);
    expect(openBtn).toHaveAttribute('aria-expanded', 'true');

    // "Open the full table" expands the same section.
    fireEvent.click(screen.getByRole('link', { name: 'Open the full table' }));
    expect(openBtn).toHaveAttribute('aria-expanded', 'true');
  });

  it('renders loading notice when loading with no data', () => {
    mockQueries(
      queryResult({ data: undefined, isLoading: true, isFetching: true }),
      queryResult({})
    );

    render(<TraderOverviewScreen initialData={mockData} />);

    expect(screen.getByText('Loading the trader...')).toBeInTheDocument();
  });

  it('renders error notice and Try again button calling refetch once when error with no data', () => {
    const refetch = vi.fn();
    mockQueries(
      queryResult({ isError: true, error: new Error('Network failure'), refetch }),
      queryResult({})
    );

    render(<TraderOverviewScreen initialData={mockData} />);

    expect(screen.getByText('The trader data did not load.')).toBeInTheDocument();
    expect(screen.getByText('Network failure')).toBeInTheDocument();

    const buttons = screen.getAllByRole('button');
    expect(buttons.map((b) => b.textContent?.trim())).toEqual(['Try again']);

    const tryAgainBtn = buttons[0];
    fireEvent.click(tryAgainBtn);
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it('offers no control that changes the trader when data is present', () => {
    mockQueries(
      queryResult({ data: mockData, dataUpdatedAt: mockData.nowMs }),
      queryResult({ data: versionsData, dataUpdatedAt: versionsData.nowMs })
    );

    render(<TraderOverviewScreen initialData={mockData} />);

    // Only disclosure buttons exist; nothing that touches the trader.
    const buttons = screen.getAllByRole('button');
    for (const b of buttons) {
      expect(b.textContent ?? '').not.toMatch(/pause|resume|kill|flatten|halt|mute/i);
    }

    const radios = screen.getAllByRole('radio');
    expect(radios.map((r) => r.getAttribute('value'))).toEqual(['1', 'all']);
  });

  it('renders truncated and btc notes when conditions are met', () => {
    const truncatedAndBtcData: OverviewData = {
      ...mockData,
      truncated: true,
      truncatedBooks: ['t80d'],
      btc: { minutesAsked: 40, minutesFound: 28 },
    };

    mockQueries(
      queryResult({ data: truncatedAndBtcData, dataUpdatedAt: mockData.nowMs }),
      queryResult({ data: versionsData, dataUpdatedAt: versionsData.nowMs })
    );

    render(<TraderOverviewScreen initialData={truncatedAndBtcData} />);

    expect(
      screen.getByText('Figures for T80-DYN cover only the newest 1,000 positions of each book, so their counts and results are not complete.')
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'BTC prices found for 28 of 40 minutes. Beat-BTC counts fill in on later refreshes.'
      )
    ).toBeInTheDocument();
  });

  it('marks the old rows busy while the version just clicked still loads', () => {
    mockQueries(
      queryResult({ data: mockData, isFetching: true, isPlaceholderData: true, dataUpdatedAt: mockData.nowMs }),
      queryResult({ data: versionsData, dataUpdatedAt: versionsData.nowMs })
    );

    const { container } = render(<TraderOverviewScreen initialData={mockData} />);

    const busy = container.querySelector('[aria-busy="true"]') as HTMLElement;
    expect(busy).not.toBeNull();
    expect(busy).toHaveClass('opacity-60');
    expect(within(busy).getByRole('heading', { level: 2, name: 'Open positions' })).toBeInTheDocument();
  });

  it('the compact compare reads the current version and says so when all versions is selected', () => {
    mockQueries(
      queryResult({ data: mockData, dataUpdatedAt: mockData.nowMs }),
      queryResult({ data: versionsData, dataUpdatedAt: versionsData.nowMs })
    );

    render(<TraderOverviewScreen initialData={mockData} />);

    // version=all: the muted line and the lazily loaded plot for data.current.
    fireEvent.click(screen.getByRole('radio', { name: 'All versions' }));
    expect(screen.getByText('Showing the current version.')).toBeInTheDocument();
    expect(screen.getByTestId('compare-dot-plot')).toBeInTheDocument();
  });
});
