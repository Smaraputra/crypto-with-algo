import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { DemoData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { TraderDemoScreen } from './TraderDemoScreen';

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

const mockData: DemoData = {
  nowMs: 1700000000000,
  demo: {
    state: {
      key: 'demo',
      halted: false,
      haltReason: null,
      haltedAt: null,
      changedBy: null,
      changedAt: null,
      heartbeatAt: 1699999988000, // 12s ago
      instanceId: 'inst-1',
      enabled: false,
      lastReconcileAt: 1699999900000,
      lastReconcileOk: true,
      lastMismatches: [],
      flattenRequestedAt: null,
      flattenRequestedBy: null,
      flattenHandledAt: null,
      flattenResult: null,
    },
    positions: [{ symbol: 'BTCUSDT', qty: 0.5 }],
    fromMs: 1699000000000,
    toMs: 1700000000000,
    summary: {
      rows: 10,
      byStatus: {
        pending: 0,
        unknown: 0,
        filled: 8,
        partial: 0,
        rejected: 1,
        skipped: 1,
      },
      skipReasons: { disabled: 1 },
      rejectReasons: { venue_refused: 1 },
      late: 1,
      compared: 8,
      gapBps: null,
      venueSlipBps: null,
      basisBps: null,
      delayMs: null,
      commission: 12.34,
    },
    truncated: false,
    rows: [
      {
        paperOrderId: 'order-1',
        paperPositionId: 'pos-1',
        book: 'control',
        engineVersion: 7,
        symbol: 'BTCUSDT',
        side: 'buy',
        role: 'entry',
        clientOrderId: 'td-1',
        paperQty: 0.5,
        paperPrice: 40000,
        paperT: 1699999000000,
        qty: 0.5,
        reduceOnly: false,
        status: 'filled',
        reason: null,
        venueCode: null,
        venueOrderId: 101,
        venueStatus: 'FILLED',
        executedQty: 0.5,
        avgPrice: 40010,
        commission: 1.2,
        venueBid: 40000,
        venueAsk: 40010,
        attempts: 1,
        claimedBy: null,
        claimedAt: null,
        sentAt: 1699999001000,
        venueT: 1699999002000,
        late: false,
        createdAt: 1699999000000,
        updatedAt: 1699999002000,
      },
    ],
    note: 'Demo follower note for tests.',
  },
};

describe('TraderDemoScreen', () => {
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
    } as unknown as ReturnType<typeof useTraderView<DemoData>>);

    render(<TraderDemoScreen initialData={mockData} />);

    expect(screen.getByRole('heading', { level: 1, name: 'Demo follower' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'State' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Venue positions' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Fills against paper' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Orders' })).toBeInTheDocument();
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
    } as unknown as ReturnType<typeof useTraderView<DemoData>>);

    render(<TraderDemoScreen initialData={mockData} />);

    expect(screen.getByText('Loading the trader...')).toBeInTheDocument();
  });

  it('renders error notice and clicking Try again calls refetch once', () => {
    const mockRefetch = vi.fn();
    vi.mocked(useTraderView).mockReturnValue({
      data: undefined,
      isLoading: false,
      isFetching: false,
      isError: true,
      error: new Error('Network error'),
      dataUpdatedAt: 0,
      refetch: mockRefetch,
    } as unknown as ReturnType<typeof useTraderView<DemoData>>);

    render(<TraderDemoScreen initialData={mockData} />);

    expect(screen.getByText('The trader data did not load.')).toBeInTheDocument();
    const tryAgainBtn = screen.getByRole('button', { name: 'Try again' });
    fireEvent.click(tryAgainBtn);
    expect(mockRefetch).toHaveBeenCalledTimes(1);
  });

  it('shows Dry run when enabled is false, Heartbeat 12s ago, and n/a for gapBps when null', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<DemoData>>);

    render(<TraderDemoScreen initialData={mockData} />);

    expect(screen.getByText('Dry run')).toBeInTheDocument();
    expect(screen.getByText('Heartbeat 12s ago')).toBeInTheDocument();
    expect(screen.getAllByText('n/a').length).toBeGreaterThan(0);
  });

  it('shows Halted: position_mismatch when halted', () => {
    const haltedData: DemoData = {
      ...mockData,
      demo: {
        ...mockData.demo,
        state: {
          ...mockData.demo.state,
          halted: true,
          haltReason: 'position_mismatch',
        },
      },
    };

    vi.mocked(useTraderView).mockReturnValue({
      data: haltedData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: haltedData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<DemoData>>);

    render(<TraderDemoScreen initialData={haltedData} />);

    expect(screen.getByText('Halted: position_mismatch')).toBeInTheDocument();
  });

  it('shows Flat message when positions are empty', () => {
    const flatData: DemoData = {
      ...mockData,
      demo: {
        ...mockData.demo,
        positions: [],
      },
    };

    vi.mocked(useTraderView).mockReturnValue({
      data: flatData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: flatData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<DemoData>>);

    render(<TraderDemoScreen initialData={flatData} />);

    expect(screen.getByText('Flat: no position on the demo venue.')).toBeInTheDocument();
  });
});
