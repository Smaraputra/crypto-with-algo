import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { PositionsData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { TraderPositionsScreen } from './TraderPositionsScreen';

const mockReplace = vi.fn();
vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
  }),
}));

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

const mockData: PositionsData = {
  nowMs: 1700000000000,
  selection: {
    version: 1,
    window: { fromMs: 1690000000000, toMs: 1700000000000 },
    accessSegments: [{ fromMs: 1690000000000, toMs: 1700000000000 }],
    versions: [1],
  },
  open: [],
  closed: [],
  closedTotal: 0,
  page: 1,
  pageCount: 1,
  truncated: false,
};

describe('TraderPositionsScreen', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // jsdom has no scrollIntoView; a page change asks the closed panel to scroll into view.
    window.HTMLElement.prototype.scrollIntoView = vi.fn();
  });

  it('renders headings Positions, Open, Closed when data is present', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<PositionsData>>);

    render(
      <TraderPositionsScreen
        initialData={mockData}
        initialFilters={{ book: '', status: '', symbol: '', version: '1', page: '1' }}
      />
    );

    expect(screen.getByRole('heading', { level: 1, name: 'Positions' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Open' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Closed' })).toBeInTheDocument();
  });

  it('changing the status to open hides the Closed panel and calls replace with a URL containing status=open', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<PositionsData>>);

    render(
      <TraderPositionsScreen
        initialData={mockData}
        initialFilters={{ book: '', status: '', symbol: '', version: '1', page: '1' }}
      />
    );

    const openRadio = screen.getByLabelText('Open');
    fireEvent.click(openRadio);

    // Closed panel should be hidden
    expect(screen.queryByRole('heading', { level: 2, name: 'Closed' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Open' })).toBeInTheDocument();

    // router.replace should have been called with status=open
    expect(mockReplace).toHaveBeenCalledTimes(1);
    expect(mockReplace).toHaveBeenCalledWith(
      expect.stringContaining('status=open'),
      { scroll: false }
    );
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
    } as unknown as ReturnType<typeof useTraderView<PositionsData>>);

    render(
      <TraderPositionsScreen
        initialData={mockData}
        initialFilters={{ book: '', status: '', symbol: '', version: '1', page: '1' }}
      />
    );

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
    } as unknown as ReturnType<typeof useTraderView<PositionsData>>);

    render(
      <TraderPositionsScreen
        initialData={mockData}
        initialFilters={{ book: '', status: '', symbol: '', version: '1', page: '1' }}
      />
    );

    expect(screen.getByText('The trader data did not load.')).toBeInTheDocument();
    expect(screen.getByText('Network failure')).toBeInTheDocument();

    const buttons = screen.getAllByRole('button');
    expect(buttons.map((b) => b.textContent?.trim())).toEqual(['Try again']);

    fireEvent.click(buttons[0]);
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it('a filter change on page 2 goes back to page 1: the replace URL carries no page', () => {
    const pageTwo: PositionsData = { ...mockData, closedTotal: 60, page: 2, pageCount: 2 };
    vi.mocked(useTraderView).mockReturnValue({
      data: pageTwo,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: pageTwo.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<PositionsData>>);

    render(
      <TraderPositionsScreen
        initialData={pageTwo}
        initialFilters={{ book: '', status: '', symbol: '', version: '1', page: '2' }}
      />
    );

    fireEvent.click(screen.getByLabelText('Open'));

    expect(mockReplace).toHaveBeenCalledTimes(1);
    expect(mockReplace).toHaveBeenCalledWith(
      expect.not.stringContaining('page='),
      { scroll: false }
    );
  });

  it('the Pager asks for the next page and the URL gains page=3', () => {
    const pageTwo: PositionsData = { ...mockData, closedTotal: 60, page: 2, pageCount: 3 };
    vi.mocked(useTraderView).mockReturnValue({
      data: pageTwo,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: pageTwo.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<PositionsData>>);

    render(
      <TraderPositionsScreen
        initialData={pageTwo}
        initialFilters={{ book: '', status: '', symbol: '', version: '1', page: '2' }}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(mockReplace).toHaveBeenCalledTimes(1);
    expect(mockReplace).toHaveBeenCalledWith(
      expect.stringContaining('page=3'),
      { scroll: false }
    );
  });
});
