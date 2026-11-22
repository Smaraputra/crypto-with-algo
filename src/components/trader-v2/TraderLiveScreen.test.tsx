import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { LiveData } from '@/lib/trader/web/views';
import { useTraderView } from '@/hooks/useTraderView';
import { TraderLiveScreen } from './TraderLiveScreen';

vi.mock('@/hooks/useTraderView', () => ({
  useTraderView: vi.fn(),
}));

const mockData: LiveData = {
  nowMs: 1700000000000,
  note: 'Live follower note for tests.',
  venues: [
    {
      venue: 'demo',
      neverUsed: false,
      state: {
        key: 'live:demo',
        venue: 'demo',
        halted: false,
        haltReason: null,
        haltedAt: null,
        changedBy: null,
        changedAt: null,
        heartbeatAt: 1699999980000,
        instanceId: 'inst-live-demo',
        enabled: false,
        lastReconcileAt: 1699999900000,
        lastReconcileOk: true,
        lastFindings: [],
        nakedSymbols: ['BTCUSDT'],
        closeSeqCounter: 1,
        clockOffsetMs: 5,
        flattenRequestedAt: null,
        flattenRequestedBy: null,
        flattenHandledAt: null,
        flattenResult: null,
      },
      counts: {
        trades: 1,
        wouldHaveSent: 2,
        skipped: 1,
      },
      summary: {
        closed: 1,
        withResult: 1,
        wins: 1,
        losses: 0,
        flat: 0,
        pnl: 25.5,
        commission: 1.2,
        funding: -0.3,
        net: 24.0,
        recoveryTrades: 0,
        recoveryNet: 0,
        byCause: { stop: 1 },
        anyFundingMissing: false,
        byBook: {},
      },
      openOrders: [],
      active: [
        {
          kind: 'trade',
          trade: {
            venue: 'demo',
            tradeId: 'trade-1',
            book: 't80d',
            ruleId: 't80d-rule',
            engineVersion: 7,
            symbol: 'BTCUSDT',
            side: 'long',
            paper: {
              entryPrice: 40000,
              entryT: 1699990000000,
              qty: 0.005,
              stopPrice: 38000,
              signalBarT: 1699980000000,
              reason: 'test',
            },
            active: true,
            phase: 'protected',
            endReason: null,
            plan: {
              touch: 40000,
              stopPrice: 38000,
              stopDistance: 2000,
              buffer: 0.05,
              required: 10,
              mmr: 0.01,
              bracketMaxLeverage: 10,
              bracketNotionalCap: 50000,
              leverage: 2,
              availableBalance: 1000,
              marginInUse: 100,
              sizingBalance: 1000,
              baseMargin: 100,
              recoveryNotional: 0,
              margin: 100,
              capped: false,
              notional: 200,
              qty: 0.005,
            },
            recovery: null,
            leverageConfirmed: 2,
            leverageConfirmedAt: 1699990000000,
            entry: { qty: 0.005, avgPrice: 40000, t: 1699990001000 },
            stop: {
              clientAlgoId: 'stop-1',
              algoId: 55,
              triggerPrice: 38000,
              qty: 0.005,
              seq: 0,
              confirmedAt: 1699990002000,
            },
            venueLiqPrice: 20000,
            closeCause: null,
            closeStartedAt: null,
            flatAt: null,
            closeSeq: null,
            result: null,
            createdAt: 1699990000000,
            updatedAt: 1699990002000,
          },
        },
      ],
      finished: [
        {
          kind: 'would-have-sent',
          trade: {
            venue: 'demo',
            tradeId: 'trade-whs-1',
            book: 'pc90d',
            ruleId: 'pc90d-rule',
            engineVersion: 7,
            symbol: 'ETHUSDT',
            side: 'short',
            paper: {
              entryPrice: 2000,
              entryT: 1699980000000,
              qty: 0.1,
              stopPrice: 2100,
              signalBarT: 1699970000000,
              reason: 'test',
            },
            active: false,
            phase: 'ended',
            endReason: 'disabled',
            plan: null,
            recovery: null,
            leverageConfirmed: null,
            leverageConfirmedAt: null,
            entry: null,
            stop: null,
            venueLiqPrice: null,
            closeCause: null,
            closeStartedAt: null,
            flatAt: null,
            closeSeq: null,
            result: null,
            createdAt: 1699980000000,
            updatedAt: 1699980000000,
          },
        },
      ],
    },
    {
      venue: 'live',
      neverUsed: true,
      state: {
        key: 'live:live',
        venue: 'live',
        halted: false,
        haltReason: null,
        haltedAt: null,
        changedBy: null,
        changedAt: null,
        heartbeatAt: null,
        instanceId: null,
        enabled: null,
        lastReconcileAt: null,
        lastReconcileOk: null,
        lastFindings: [],
        nakedSymbols: [],
        closeSeqCounter: 0,
        clockOffsetMs: null,
        flattenRequestedAt: null,
        flattenRequestedBy: null,
        flattenHandledAt: null,
        flattenResult: null,
      },
      counts: {
        trades: 0,
        wouldHaveSent: 0,
        skipped: 0,
      },
      summary: {
        closed: 0,
        withResult: 0,
        wins: 0,
        losses: 0,
        flat: 0,
        pnl: 0,
        commission: 0,
        funding: 0,
        net: 0,
        recoveryTrades: 0,
        recoveryNet: 0,
        byCause: {},
        anyFundingMissing: false,
        byBook: {},
      },
      openOrders: [],
      active: [],
      finished: [],
    },
  ],
};

describe('TraderLiveScreen', () => {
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
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={mockData} />);

    expect(screen.getByRole('heading', { level: 1, name: 'Live follower' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Demo venue' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Live venue' })).toBeInTheDocument();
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
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={mockData} />);

    expect(screen.getByText('Loading the trader...')).toBeInTheDocument();
  });

  it('renders error notice and clicking Try again calls refetch once', () => {
    const mockRefetch = vi.fn();
    vi.mocked(useTraderView).mockReturnValue({
      data: undefined,
      isLoading: false,
      isFetching: false,
      isError: true,
      error: new Error('Live fetch error'),
      dataUpdatedAt: 0,
      refetch: mockRefetch,
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={mockData} />);

    expect(screen.getByText('The trader data did not load.')).toBeInTheDocument();
    const tryAgainBtn = screen.getByRole('button', { name: 'Try again' });
    fireEvent.click(tryAgainBtn);
    expect(mockRefetch).toHaveBeenCalledTimes(1);
  });

  it('shows Never used. for live venue where neverUsed is true', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={mockData} />);

    expect(screen.getByText('Never used.')).toBeInTheDocument();
  });

  it('shows Coins without a stop: BTCUSDT when nakedSymbols is not empty', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={mockData} />);

    expect(screen.getByText('Coins without a stop: BTCUSDT')).toBeInTheDocument();
  });

  it('shows counts line text', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={mockData} />);

    expect(screen.getByText('1 trades, 2 would have sent, 1 skipped')).toBeInTheDocument();
  });

  it('shows Would have sent and no USDT figure in finished row of kind would-have-sent', () => {
    vi.mocked(useTraderView).mockReturnValue({
      data: mockData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: mockData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={mockData} />);

    const whsRows = screen.getAllByTestId('finished-row-trade-whs-1');
    expect(whsRows.length).toBeGreaterThan(0);
    for (const row of whsRows) {
      expect(row).toHaveTextContent('Would have sent');
      expect(row.textContent).not.toContain('USDT');
    }
  });
});
