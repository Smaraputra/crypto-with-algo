import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { EngineData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { TraderEngineScreen } from './TraderEngineScreen';

const mockReplace = vi.fn();
vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
  }),
}));

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

const mockData: EngineData = {
  nowMs: 1700000000000,
  engineVersion: 7,
  changes: [
    {
      version: 7,
      date: '2026-11-20',
      summary: 'Change of the fill path.',
    },
    {
      version: 6,
      date: '2026-11-19',
      summary: 'SuperTrend flip rule.',
    },
  ],
  starts: [
    {
      t: 1700000000000,
      engineVersion: 7,
      appendReadings: false,
    },
    {
      t: 1699900000000,
      engineVersion: 6,
      appendReadings: true,
    },
  ],
  audit: [
    {
      t: 1700000000000,
      engineVersion: 7,
      caller: 'engine',
      kind: 'order_filled',
      book: 'control',
      symbol: 'BTCUSDT',
      detail: { price: 40000 },
    },
  ],
};

describe('TraderEngineScreen', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders header h1 and panel h2 headings when data is present', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<EngineData>>);

    render(<TraderEngineScreen initialData={mockData} />);

    expect(screen.getByRole('heading', { level: 1, name: 'Engine' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Versions' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Starts' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Audit' })).toBeInTheDocument();
  });

  it('renders loading notice when loading without data', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: undefined,
      isLoading: true,
      isFetching: true,
      isError: false,
      error: null,
      dataUpdatedAt: 0,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<EngineData>>);

    render(<TraderEngineScreen initialData={mockData} />);

    expect(screen.getByText('Loading the trader...')).toBeInTheDocument();
  });

  it('renders error notice and clicking Try again calls refetch once', () => {
    const mockRefetch = vi.fn();
    vi.mocked(useTraderView).mockReturnValue({
      data: undefined,
      isLoading: false,
      isFetching: false,
      isError: true,
      error: new Error('Engine fetch error'),
      dataUpdatedAt: 0,
      refetch: mockRefetch,
    } as unknown as ReturnType<typeof useTraderView<EngineData>>);

    render(<TraderEngineScreen initialData={mockData} />);

    expect(screen.getByText('The trader data did not load.')).toBeInTheDocument();
    const tryAgainBtn = screen.getByRole('button', { name: 'Try again' });
    fireEvent.click(tryAgainBtn);
    expect(mockRefetch).toHaveBeenCalledTimes(1);
  });

  it('marks current beside v7 and shows readings off when appendReadings is false', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<EngineData>>);

    render(<TraderEngineScreen initialData={mockData} />);

    expect(screen.getByText('current')).toBeInTheDocument();
    expect(screen.getByText('readings off')).toBeInTheDocument();
  });

  it('choosing a kind calls replace with kind=order_filled', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<EngineData>>);

    render(<TraderEngineScreen initialData={mockData} />);

    const select = screen.getByLabelText('Kind');
    fireEvent.change(select, { target: { value: 'order_filled' } });

    expect(mockReplace).toHaveBeenCalledWith(
      expect.stringContaining('kind=order_filled'),
      { scroll: false }
    );
  });
});
