import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { BookData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { TraderBookScreen } from './TraderBookScreen';

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

const mockReplace = vi.fn();
vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
  }),
}));

const baseMockBook: BookData = {
  nowMs: 1700000000000,
  book: 'control',
  ruleTag: 'CONTROL',
  ruleId: 'control-1',
  description: 'Fixed stop and target control rule.',
  access: 'full',
  withheld: null,
  selection: {
    version: 1,
    window: { fromMs: 1690000000000, toMs: 1700000000000 },
    accessSegments: [{ fromMs: 1690000000000, toMs: 1700000000000 }],
    versions: [1],
  },
  counts: {
    entries: 10,
    open: 2,
    closed: 8,
    long: 6,
    short: 4,
  },
  exitReasons: {
    stop: 3,
    time: 5,
  },
  orders: {
    'entry limit filled': 9,
    'exit market filled': 8,
  },
  result: {
    basis: 'net-usdt',
    value: 125.5,
    n: 8,
    withheld: null,
  },
  btc: {
    book: 'control',
    closed: 8,
    counted: 5,
    above: 1,
    long: 3,
    short: 2,
  },
  pair: null,
  performance: {
    closedTrades: 8,
    withPnl: 8,
    wins: 5,
    hitRate: 0.625,
    netPnl: 125.5,
    fees: 4.2,
    funding: 1.1,
    avgHoldMs: 7200000,
    entryOrders: {
      filled: 9,
      expired: 0,
      cancelled: 1,
      rejected: 0,
      resting: 0,
    },
  },
  positions: [],
  closedTotal: 8,
  page: 1,
  pageCount: 1,
  truncated: false,
};

describe('TraderBookScreen', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.HTMLElement.prototype.scrollIntoView = vi.fn();
  });

  it('a full control book with performance shows Result, the net figure and the hit rate', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: baseMockBook,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: baseMockBook.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<BookData>>);

    render(<TraderBookScreen initialData={baseMockBook} />);

    // Page header title and description
    expect(screen.getByRole('heading', { level: 1, name: 'CONTROL' })).toBeInTheDocument();
    expect(screen.getByText('Fixed stop and target control rule.')).toBeInTheDocument();

    // Back link
    const backLink = screen.getByRole('link', { name: 'All books' });
    expect(backLink).toHaveAttribute('href', '/trader');

    // Section Result
    expect(screen.getByRole('heading', { level: 2, name: 'Result' })).toBeInTheDocument();
    expect(screen.getAllByText('+125.50 USDT').length).toBeGreaterThan(0);
    expect(screen.getByText('62.50%')).toBeInTheDocument();

    // Count tiles
    expect(screen.getByText('Entries')).toBeInTheDocument();
    expect(screen.getByText('Open')).toBeInTheDocument();
    expect(screen.getByText('Closed')).toBeInTheDocument();
    expect(screen.getByText('Long / short')).toBeInTheDocument();

    // Against BTC panel
    expect(screen.getByRole('heading', { level: 2, name: 'Against BTC' })).toBeInTheDocument();
    expect(screen.getByText('1 of 5 beat BTC')).toBeInTheDocument();

    // Pair panel is hidden when pair is null
    expect(screen.queryByRole('heading', { level: 2, name: 'Pair' })).not.toBeInTheDocument();
  });

  it('a p1a book shows the P1-A paragraph and no USDT anywhere', () => {
    const p1aBook: BookData = {
      ...baseMockBook,
      book: 'p1a',
      ruleTag: 'P1-A',
      access: 'entry-only',
      withheld: 'p1a-rule',
      result: {
        basis: 'withheld',
        value: null,
        n: 4,
        withheld: 'p1a-rule',
      },
      performance: null,
      btc: null,
      pair: null,
      positions: [
        {
          access: 'entry-only',
          position: {
            positionId: 'pos-p1a-1',
            book: 'p1a',
            engineVersion: 1,
            ruleId: 'p1a-r',
            symbol: 'ETHUSDT',
            side: 'long',
            entryPrice: 3000,
            entryT: 1700000000000,
            leverage: 1,
            status: 'closed',
            exitT: 1700003600000,
            exitReason: 'time stop',
            exitPlan: { timeStopAt: null },
          } as unknown as BookData['positions'][number]['position'],
        },
      ],
    };

    vi.mocked(useTraderView).mockReturnValue({
      data: p1aBook,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: p1aBook.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<BookData>>);

    const { container } = render(<TraderBookScreen initialData={p1aBook} />);

    // Shows P1-A muted paragraph
    expect(
      screen.getByText(
        'P1-A failed its registered test. The project never reads its return, so only counts and entries are shown.'
      )
    ).toBeInTheDocument();

    // No USDT anywhere
    expect(container.textContent).not.toContain('USDT');
  });

  it('a t80 book shows the pair panel with 3 of 100 pairs and the withheld means text', () => {
    const t80Book: BookData = {
      ...baseMockBook,
      book: 't80',
      ruleTag: 'T80',
      access: 'entry-only',
      withheld: 'pairs',
      result: {
        basis: 'withheld',
        value: null,
        n: 5,
        withheld: 'pairs',
      },
      performance: null,
      pair: {
        signal: 't80',
        staticBook: 't80',
        dynamicBook: 't80d',
        entries: { static: 5, dynamic: 5 },
        dynamicEntryKinds: { maker: 9, fallback: 4, market: 0 },
        pairs: 4,
        closedPairs: 3,
        min: 100,
        unpaired: { onlyStatic: {}, onlyDynamic: {} },
        exits: {
          static: {
            time_stop: 2,
            stop: 1,
            information: 0,
            liquidation: 0,
            flatten: 0,
            other: 0, trail: 0, target: 0,
          },
          dynamic: {
            time_stop: 1,
            stop: 2,
            information: 0,
            liquidation: 0,
            flatten: 0,
            other: 0, trail: 0, target: 0,
          },
        },
        dynamicExitKinds: { maker: 2, fallback: 1, forced: 0, market: 0 },
        means: null,
        meansWithheld: 'fewer than 100 closed pairs',
      },
    };

    vi.mocked(useTraderView).mockReturnValue({
      data: t80Book,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: t80Book.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<BookData>>);

    render(<TraderBookScreen initialData={t80Book} />);

    // Pairs muted paragraph
    expect(
      screen.getByText(
        'This is the fixed-exit twin of a pair. Its results stay withheld until the pair has 100 closed pairs in one engine version.'
      )
    ).toBeInTheDocument();

    // Pair panel
    expect(screen.getByRole('heading', { level: 2, name: 'Pair' })).toBeInTheDocument();
    expect(screen.getByText('3 of 100 pairs')).toBeInTheDocument();
    expect(screen.getByText('fewer than 100 closed pairs')).toBeInTheDocument();
    expect(screen.getByText(/9 limit fills, 4 market after the limit/)).toBeInTheDocument();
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
    } as unknown as ReturnType<typeof useTraderView<BookData>>);

    render(<TraderBookScreen initialData={baseMockBook} />);

    expect(screen.getByText('Loading the trader...')).toBeInTheDocument();
  });

  it('renders error notice and Try again button calling refetch once when error with no data', () => {
    const refetch = vi.fn();
    vi.mocked(useTraderView).mockReturnValue({
      data: undefined,
      isLoading: false,
      isFetching: false,
      isError: true,
      error: new Error('Failed to load book data'),
      dataUpdatedAt: 0,
      refetch,
    } as unknown as ReturnType<typeof useTraderView<BookData>>);

    render(<TraderBookScreen initialData={baseMockBook} />);

    expect(screen.getByText('The trader data did not load.')).toBeInTheDocument();
    expect(screen.getByText('Failed to load book data')).toBeInTheDocument();

    const buttons = screen.getAllByRole('button');
    expect(buttons.map((b) => b.textContent?.trim())).toEqual(['Try again']);

    fireEvent.click(buttons[0]);
    expect(refetch).toHaveBeenCalledTimes(1);
  });
});
