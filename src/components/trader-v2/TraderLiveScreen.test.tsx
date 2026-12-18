import { render, screen, fireEvent, within } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import type { LiveTradeFigures } from '@/lib/trader/live/figures';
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
      summaryWindow: null,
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
          figures: null,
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
          figures: null,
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
      summaryWindow: null,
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

  it('describes the page as the leveraged follower on the Binance demo venue', () => {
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

    expect(
      screen.getByText(
        'The leveraged follower of the four dynamic books, on the Binance demo venue. No live key is on the server. Mode and halt state are shown per venue below.'
      )
    ).toBeInTheDocument();
  });

  it('shows the owner-held halt as held, not red', () => {
    const heldData: LiveData = {
      ...mockData,
      venues: [
        {
          ...mockData.venues[0],
          state: {
            ...mockData.venues[0].state,
            halted: true,
            haltReason: 'position_mismatch',
            haltedAt: 1_795_801_581_861,
          },
        },
        mockData.venues[1],
      ],
    };
    vi.mocked(useTraderView).mockReturnValue({
      data: heldData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: heldData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={heldData} />);

    const el = screen.getByText('Halted: position_mismatch, held by the owner until a registered pass');
    expect(el).toBeInTheDocument();
    expect(el).not.toHaveClass('text-down');
    expect(el).toHaveClass('text-foreground', 'font-medium');
  });

  it('shows any other halt in red, exactly as before', () => {
    const haltedData: LiveData = {
      ...mockData,
      venues: [
        {
          ...mockData.venues[0],
          state: {
            ...mockData.venues[0].state,
            halted: true,
            haltReason: 'position_mismatch',
            haltedAt: 1_795_801_581_862,
          },
        },
        mockData.venues[1],
      ],
    };
    vi.mocked(useTraderView).mockReturnValue({
      data: haltedData,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      dataUpdatedAt: haltedData.nowMs,
      refetch: vi.fn(),
    } as unknown as ReturnType<typeof useTraderView<LiveData>>);

    render(<TraderLiveScreen initialData={haltedData} />);

    const el = screen.getByText('Halted: position_mismatch');
    expect(el).toBeInTheDocument();
    expect(el).toHaveClass('text-down');
  });

  describe('follower figures', () => {
    const baseFigures: LiveTradeFigures = {
      leverage: null,
      leverageBasis: null,
      margin: null,
      marginBasis: null,
      notional: null,
      entryPrice: null,
      stopPrice: null,
      stopPctOfMargin: null,
      liquidationPrice: null,
      exitPrice: null,
      netUsdt: null,
      netPctOfMargin: null,
      fundingMissing: false,
      venueStopFirst: false,
    };
    type Row = LiveData['venues'][number]['finished'][number];
    const demo = mockData.venues[0];
    const mkFinished = (tradeId: string, symbol: string, overrides: Partial<Row['trade']>, figures: LiveTradeFigures): Row => ({
      kind: 'trade',
      figures,
      trade: { ...demo.active[0].trade, tradeId, symbol, side: 'short', phase: 'closed', active: false, closeCause: 'stop_fired', ...overrides },
    });
    const filled = mkFinished(
      'fin-filled',
      'ETHUSDT',
      {
        result: { pnl: -6.5, commission: 0.55, funding: 0, net: -7.05, fills: 4, unmatchedFills: 0, fundingMissing: false, readAt: 1 },
      },
      {
        ...baseFigures,
        leverage: 23,
        leverageBasis: 'confirmed',
        margin: 8.93,
        marginBasis: 'entry',
        liquidationPrice: 2150.5,
        exitPrice: 2063.12,
        netUsdt: -7.05,
        netPctOfMargin: -78.94,
        venueStopFirst: true,
      }
    );
    const noResult = mkFinished(
      'fin-noresult',
      'SOLUSDT',
      { closeCause: 'paper_exit', result: null },
      { ...baseFigures, leverage: 10, leverageBasis: 'confirmed', margin: 5, marginBasis: 'entry', fundingMissing: true }
    );
    const planned: LiveData['venues'][number]['active'][number] = {
      kind: 'trade',
      trade: { ...demo.active[0].trade, tradeId: 'act-planned', phase: 'planned', entry: null, stop: null, venueLiqPrice: null },
      figures: { ...baseFigures, leverage: 12, leverageBasis: 'planned', margin: 15, marginBasis: 'sized', stopPctOfMargin: -42.5 },
    };
    const data: LiveData = {
      ...mockData,
      venues: [
        {
          ...demo,
          active: [planned],
          finished: [filled, noResult, ...demo.finished],
          summaryWindow: { finishedRead: 37, cap: 200 },
          summary: {
            ...demo.summary,
            byBook: {
              t80x: { closed: 3, withResult: 2, wins: 1, losses: 1, flat: 0, net: -4.5, meanNetPctOfMargin: -12.34 },
              stfd: { closed: 1, withResult: 0, wins: 0, losses: 0, flat: 0, net: null, meanNetPctOfMargin: null },
            },
          },
        },
        mockData.venues[1],
      ],
    };

    function renderData(d: LiveData) {
      vi.mocked(useTraderView).mockReturnValue({
        data: d,
        isLoading: false,
        isFetching: false,
        isError: false,
        error: null,
        dataUpdatedAt: d.nowMs,
        refetch: vi.fn(),
      } as unknown as ReturnType<typeof useTraderView<LiveData>>);
      return render(<TraderLiveScreen initialData={d} />);
    }

    it('shows the new finished columns and the filled trade figures with direction colours', () => {
      renderData(data);
      for (const name of ['Leverage', 'Margin', 'Liq', 'Exit price', 'Net', 'Net % of margin']) {
        expect(screen.getAllByRole('columnheader', { name }).length).toBeGreaterThan(0);
      }
      const row = screen.getAllByTestId('finished-row-fin-filled')[0];
      expect(row).toHaveTextContent('23x');
      expect(row).toHaveTextContent('8.93 USDT');
      expect(row).toHaveTextContent('2,150.50');
      expect(row).toHaveTextContent('2,063.12');
      expect(row).toHaveTextContent('venue stop first');
      const net = within(row).getByText('-7.05 USDT');
      expect(net).toHaveClass('text-down');
      expect(within(row).getByText('-78.94%')).toHaveClass('text-down');
    });

    it('shows n/a, never a zero, for a trade with no result, and notes the missing funding', () => {
      renderData(data);
      const row = screen.getAllByTestId('finished-row-fin-noresult')[0];
      expect(row).toHaveTextContent('n/a');
      expect(row.textContent).not.toMatch(/(^|[^0-9,.])0\.00/);
      expect(row).toHaveTextContent('funding missing');
      expect(row).not.toHaveTextContent('venue stop first');
    });

    it('an active planned trade shows its sized margin with the basis note and the stop as a percentage of margin', () => {
      renderData(data);
      expect(screen.getAllByText('15.00 USDT').length).toBeGreaterThan(0);
      expect(screen.getAllByText('sized').length).toBeGreaterThan(0);
      expect(screen.getAllByText('-42.50%').length).toBeGreaterThan(0);
      expect(screen.getAllByText('before costs').length).toBeGreaterThan(0);
      expect(screen.queryByText(/at entry/)).toBeNull();
    });

    it('an active trade with no margin and no stop percentage shows n/a in muted text, not in normal text', () => {
      const bare: LiveData['venues'][number]['active'][number] = { ...planned, trade: { ...planned.trade, tradeId: 'act-bare' }, figures: baseFigures };
      renderData({ ...data, venues: [{ ...data.venues[0], active: [bare] }, data.venues[1]] });
      // The margin and the stop percentage cells of the table and of the phone cards: four muted spans.
      const cells = screen.getAllByText('n/a').filter((el) => el.tagName === 'SPAN');
      expect(cells.length).toBeGreaterThanOrEqual(4);
      for (const el of cells) {
        expect(el).toHaveClass('text-muted-foreground');
      }
    });

    it('renders the per-book table and the summary window line', () => {
      renderData(data);
      const t80x = screen.getByTestId('book-row-t80x');
      expect(t80x).toHaveTextContent('T80-X');
      expect(t80x).toHaveTextContent('-4.50 USDT');
      expect(within(t80x).getByText('-12.34%')).toHaveClass('text-down');
      const stfd = screen.getByTestId('book-row-stfd');
      expect(stfd).toHaveTextContent('n/a');
      expect(screen.getByText('Summary over the last 37 finished trades (at most 200).')).toBeInTheDocument();
    });

    it('adds no button or action', () => {
      renderData(data);
      expect(screen.queryAllByRole('button')).toHaveLength(0);
    });
  });
});
