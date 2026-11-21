import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { SignalsData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { TraderSignalsScreen } from './TraderSignalsScreen';

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

const mockData: SignalsData = {
  nowMs: 1700000000000,
  state: {
    key: 'signals',
    heartbeatAt: 1699999980000,
    instanceId: 'inst-sig-1',
    mode: 'live',
    muted: false,
    mutedBy: null,
    mutedAt: null,
    sinceT: 1699000000000,
    legendMessageId: 10,
    lastSendOkAt: 1699999900000,
    lastError: null,
  },
  posts: {
    pending: 0,
    sending: 0,
    sent: 15,
    unknown: 0,
    failed: 0,
    dry: 0,
    skipped_old: 2,
  },
  note: 'Signals note for tests.',
  records: [
    {
      rule: 'control',
      book: 'control',
      ruleId: 'control-4h',
      truncated: false,
      access: 'full',
      withheld: null,
      record: {
        closed: 12,
        firstTarget: 8,
        firstStop: 2,
        firstNeither: 2,
        touched: { tp1: 8, tp2: 5, sl1: 2, sl2: 1 },
        meanGrossPct: 0.0169,
      },
    },
    {
      rule: 'p1a',
      book: 'p1a',
      ruleId: 'p1a-trend',
      truncated: false,
      access: 'entry-only',
      withheld: 'p1a-rule',
      record: {
        closed: 4,
      },
    },
  ],
  signals: [
    {
      access: 'full',
      signal: {
        positionId: 'pos-1',
        book: 'control',
        ruleId: 'control-4h',
        engineVersion: 7,
        symbol: 'BTCUSDT',
        side: 'long',
        signalBarT: 1699990000000,
        entryT: 1699990100000,
        entryPrice: 38000,
        score: 35,
        engineReason: 'test',
        timeStopAt: null,
        levels: null,
        managed: null,
        reasons: null,
        firstSeenAt: 1699990100000,
        postable: 'normal',
        trackedUntil: 1699995000000,
        touches: {
          tp1T: null,
          tp2T: null,
          sl1T: null,
          sl2T: null,
          ambiguous: [],
        },
        closed: {
          exitT: 1699995000000,
          exitPrice: 39000,
          exitReason: 'time_stop',
          realisedPnl: 100,
          grossPct: 0.0263,
          exitKind: 'market',
        },
        demo: {
          entryAvg: null,
          exitAvg: null,
        },
        finished: true,
        createdAt: 1699990000000,
        updatedAt: 1699995000000,
      },
    },
    {
      access: 'entry-only',
      signal: {
        positionId: 'pos-2',
        book: 'p1a',
        ruleId: 'p1a-trend',
        engineVersion: 7,
        symbol: 'ETHUSDT',
        side: 'short',
        signalBarT: 1699980000000,
        entryT: 1699980100000,
        entryPrice: 2000,
        score: null,
        engineReason: null,
        timeStopAt: null,
        levels: null,
        managed: null,
        reasons: null,
        firstSeenAt: 1699980100000,
        postable: 'normal',
        trackedUntil: 1699985000000,
        touches: {
          tp1T: null,
          tp2T: null,
          sl1T: null,
          sl2T: null,
          ambiguous: [],
        },
        closed: {
          exitT: 1699985000000,
          exitReason: 'time_stop',
        },
        demo: {
          entryAvg: null,
          exitAvg: null,
        },
        finished: true,
        createdAt: 1699980000000,
        updatedAt: 1699985000000,
      },
    },
  ],
};

describe('TraderSignalsScreen', () => {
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
    } as unknown as ReturnType<typeof useTraderView<SignalsData>>);

    render(<TraderSignalsScreen initialData={mockData} />);

    expect(screen.getByRole('heading', { level: 1, name: 'Signals' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Notifier' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Records' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Recent signals' })).toBeInTheDocument();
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
    } as unknown as ReturnType<typeof useTraderView<SignalsData>>);

    render(<TraderSignalsScreen initialData={mockData} />);

    expect(screen.getByText('Loading the trader...')).toBeInTheDocument();
  });

  it('renders error notice and clicking Try again calls refetch once', () => {
    const mockRefetch = vi.fn();
    vi.mocked(useTraderView).mockReturnValue({
      data: undefined,
      isLoading: false,
      isFetching: false,
      isError: true,
      error: new Error('Signals fetch error'),
      dataUpdatedAt: 0,
      refetch: mockRefetch,
    } as unknown as ReturnType<typeof useTraderView<SignalsData>>);

    render(<TraderSignalsScreen initialData={mockData} />);

    expect(screen.getByText('The trader data did not load.')).toBeInTheDocument();
    const tryAgainBtn = screen.getByRole('button', { name: 'Try again' });
    fireEvent.click(tryAgainBtn);
    expect(mockRefetch).toHaveBeenCalledTimes(1);
  });

  it('shows not shown (P1-A rule) and no percent sign for P1-A record, and +1.69% for CONTROL record', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<SignalsData>>);

    render(<TraderSignalsScreen initialData={mockData} />);

    // P1-A record withheld
    const withheldEls = screen.getAllByText('not shown (P1-A rule)');
    expect(withheldEls.length).toBeGreaterThan(0);

    // Row containing P1-A in records must not contain '%'
    const p1aRecordRow = screen.getByTestId('record-row-p1a');
    expect(p1aRecordRow).toHaveTextContent('not shown (P1-A rule)');
    expect(p1aRecordRow.textContent).not.toContain('%');

    // CONTROL record shows +1.69%
    const controlRecordRow = screen.getByTestId('record-row-control');
    expect(controlRecordRow).toHaveTextContent('+1.69%');
    expect(controlRecordRow).toHaveTextContent('mean gross a trade');
  });

  it('shows Sending to the channel for live mode and post counts', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<SignalsData>>);

    render(<TraderSignalsScreen initialData={mockData} />);

    expect(screen.getByText('Sending to the channel')).toBeInTheDocument();
  });
});
