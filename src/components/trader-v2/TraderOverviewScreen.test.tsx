import { render, screen, fireEvent, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { OverviewData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { TraderOverviewScreen } from './TraderOverviewScreen';

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

const mockData: OverviewData = {
  nowMs: 1700000000000,
  health: [
    { service: 'engine', level: 'ok', label: 'running', cause: null },
    { service: 'demo', level: 'ok', label: 'running', cause: null },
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

describe('TraderOverviewScreen', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders heading h1 Trader, focal h2 All running, and level-2 section headings with data', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<OverviewData>>);

    render(<TraderOverviewScreen initialData={mockData} />);

    expect(screen.getByRole('heading', { level: 1, name: 'Trader' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'All running' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Open positions' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Books' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Recent events' })).toBeInTheDocument();
  });

  it('renders loading notice when loading with no data', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: undefined,
      isLoading: true,
      isFetching: true,
      isError: false,
      error: null,
      dataUpdatedAt: 0,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<OverviewData>>);

    render(<TraderOverviewScreen initialData={mockData} />);

    expect(screen.getByText('Loading the trader...')).toBeInTheDocument();
  });

  it('renders error notice and Try again button calling refetch once when error with no data', () => {
    const refetch = vi.fn();
    vi.mocked(useTraderView).mockReturnValue({
      data: undefined,
      isLoading: false,
      isFetching: false,
      isError: true,
      error: new Error('Network failure'),
      dataUpdatedAt: 0,
      refetch,
    } as unknown as ReturnType<typeof useTraderView<OverviewData>>);

    render(<TraderOverviewScreen initialData={mockData} />);

    expect(screen.getByText('The trader data did not load.')).toBeInTheDocument();
    expect(screen.getByText('Network failure')).toBeInTheDocument();

    const buttons = screen.getAllByRole('button');
    expect(buttons.map((b) => b.textContent?.trim())).toEqual(['Try again']);

    const tryAgainBtn = buttons[0];
    fireEvent.click(tryAgainBtn);
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it('renders no actionable trader buttons when data is present', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<OverviewData>>);

    render(<TraderOverviewScreen initialData={mockData} />);

    // In data view, no trade or mutation buttons exist
    const buttons = screen.queryAllByRole('button');
    expect(buttons).toHaveLength(0);

    // Version selector renders radio inputs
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

    vi.mocked(useTraderView).mockReturnValue({
      data: truncatedAndBtcData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<OverviewData>>);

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
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: true,
      isPlaceholderData: true,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<OverviewData>>);

    const { container } = render(<TraderOverviewScreen initialData={mockData} />);

    const busy = container.querySelector('[aria-busy="true"]') as HTMLElement;
    expect(busy).not.toBeNull();
    expect(busy).toHaveClass('opacity-60');
    expect(within(busy).getByRole('heading', { level: 2, name: 'Open positions' })).toBeInTheDocument();
  });
});
