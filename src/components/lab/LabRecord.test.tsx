import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { LabRecord } from './LabRecord';
import * as usePublicLabRecordModule from '@/hooks/usePublicLabRecord';
import type { PublicLabHypothesis, PublicLabRecord } from '@/lib/signals/lab/public-record';
import { V8_STATUS } from '@/lib/signals/v8-status';

type RecordQueryResult = ReturnType<typeof usePublicLabRecordModule.usePublicLabRecord>;

vi.mock('@/hooks/usePublicLabRecord', () => ({
  usePublicLabRecord: vi.fn(),
}));

vi.mock('@/hooks/useTrackRecord', () => ({
  useTrackRecord: vi.fn(() => ({
    data: undefined,
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  })),
  isTrackRecordEligible: vi.fn(() => true),
}));

function mockQuery(overrides: Partial<RecordQueryResult>) {
  vi.mocked(usePublicLabRecordModule.usePublicLabRecord).mockReturnValue({
    data: undefined,
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
    ...overrides,
  } as unknown as RecordQueryResult);
}

describe('LabRecord', () => {
  const underTest: PublicLabHypothesis = {
    id: 'L3-8h',
    candidate: 'L3',
    timeframe: '8h',
    version: 'lab-v1',
    status: 'under_test',
    underTestSince: '2026-01-01T00:00:00.000Z',
    testEndsAt: '2028-01-01T00:00:00.000Z',
    gradedBars: 120,
    betBars: 14,
    e: 1.9,
    threshold: 800,
    latestBar: { barClose: '2026-10-23T08:00:00.000Z' },
  };

  const mockRecord: PublicLabRecord = {
    hypotheses: [
      underTest,
      {
        id: 'L1-8h',
        candidate: 'L1',
        timeframe: '8h',
        version: 'lab-v1',
        status: 'not_shown',
        underTestSince: '2024-01-01T00:00:00.000Z',
        testEndsAt: '2026-01-01T00:00:00.000Z',
        gradedBars: 200,
        betBars: 50,
        e: 12.4,
        threshold: 800,
        latestBar: null,
      },
      {
        id: 'N2-1w',
        candidate: 'N2',
        timeframe: '1w',
        version: 'lab-v2',
        status: 'under_test',
        underTestSince: '2026-02-01T00:00:00.000Z',
        testEndsAt: '2028-02-01T00:00:00.000Z',
        gradedBars: 30,
        betBars: 5,
        e: 1.1,
        threshold: 400,
        latestBar: null,
      },
      {
        id: 'F1-1d',
        candidate: 'F1',
        timeframe: '1d',
        version: 'lab-v3',
        status: 'not_started',
        underTestSince: null,
        testEndsAt: null,
        gradedBars: 0,
        betBars: 0,
        e: 1,
        threshold: 200,
        latestBar: null,
      },
      {
        id: 'S1-1h',
        candidate: 'S1',
        timeframe: '1h',
        version: 'lab-v4',
        status: 'under_test',
        underTestSince: '2026-03-01T00:00:00.000Z',
        testEndsAt: '2028-03-01T00:00:00.000Z',
        gradedBars: 80,
        betBars: 10,
        e: 2.5,
        threshold: 800,
        latestBar: null,
      },
    ],
    rejectedRule: { takerPercent: -15, makerPercent: -12 },
  };

  beforeEach(() => {
    vi.clearAllMocks();
    mockQuery({ data: mockRecord });
  });

  it('renders mapped display names such as "Volatility fade, 8 hours" for L3-8h', () => {
    render(<LabRecord />);
    expect(screen.getByText('Volatility fade, 8 hours')).toBeInTheDocument();
    expect(screen.getByText('Relative value ranking, 8 hours')).toBeInTheDocument();
    expect(screen.getByText('Weekly trend, weekly')).toBeInTheDocument();
    expect(screen.getByText('Funding carry, daily')).toBeInTheDocument();
    expect(screen.getByText('Swing break with taker flow, hourly')).toBeInTheDocument();
  });

  it('renders not_shown hypotheses under a "Not shown" chip with the ended line', () => {
    render(<LabRecord />);
    const notShownChips = screen.getAllByText('Not shown');
    expect(notShownChips.length).toBeGreaterThan(0);
    expect(
      screen.getByText('Its 24 months ended without reaching the bar. It keeps no claim.')
    ).toBeInTheDocument();
  });

  it('renders "0 validated" and "No idea has been validated yet." when 0 are validated', () => {
    render(<LabRecord />);
    expect(screen.getByText('0 validated')).toBeInTheDocument();
    expect(screen.getByText(/No idea has been validated yet\./)).toBeInTheDocument();
  });

  it('renders "1 validated" without "No idea has been validated yet." when one is validated', () => {
    mockQuery({ data: { ...mockRecord, hypotheses: [{ ...underTest, status: 'validated' }] } });

    render(<LabRecord />);
    expect(screen.getByText('1 validated')).toBeInTheDocument();
    expect(screen.queryByText(/No idea has been validated yet\./)).not.toBeInTheDocument();
  });

  it('Tape receives betCount and evidence/threshold giving fill width 0.2375% for 1.9 / 800', () => {
    render(<LabRecord />);
    const fills = screen.getAllByTestId('tape-fill');
    const fill800 = fills.find((f) => f.style.width === '0.2375%');
    expect(fill800).toBeDefined();
  });

  it('shows only the loading notice while the record loads, and the rejected rule after', () => {
    mockQuery({ isLoading: true });
    const { unmount } = render(<LabRecord />);
    expect(screen.getByText('Loading the lab record.')).toBeInTheDocument();
    expect(screen.queryByText('Relative value, 8 hours')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 2, name: 'Rejected' })).not.toBeInTheDocument();
    unmount();

    mockQuery({ data: mockRecord });
    render(<LabRecord />);
    expect(screen.getByRole('heading', { level: 2, name: 'Rejected' })).toBeInTheDocument();
    expect(screen.getByText('-15%')).toBeInTheDocument();
  });

  it('renders status group EvidenceChip in an h2 heading', () => {
    render(<LabRecord />);
    expect(
      screen.getByRole('heading', { level: 2, name: 'Under test' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 2, name: 'Not started' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 2, name: 'Not shown' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 2, name: 'Rejected' })
    ).toBeInTheDocument();
  });

  it('renders error state notice and calls refetch on Try again', () => {
    const refetch = vi.fn();
    mockQuery({ isError: true, refetch });

    render(<LabRecord />);
    expect(screen.getAllByText('The lab record did not load.')).toHaveLength(1);
    expect(
      screen.getByText('The lab service did not answer. Try again in a minute.')
    ).toBeInTheDocument();
    // A failed load says nothing about how many ideas are validated.
    expect(screen.queryByText('0 validated')).not.toBeInTheDocument();
    expect(screen.queryByText('No ideas are being tested right now.')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it('keeps the last record on screen when a later refresh fails', () => {
    mockQuery({ data: mockRecord, isError: true });

    render(<LabRecord />);
    expect(screen.getByText('The lab record did not load.')).toBeInTheDocument();
    expect(screen.getByText('Volatility fade, 8 hours')).toBeInTheDocument();
    expect(screen.getByText('0 validated')).toBeInTheDocument();
  });

  it('shows lab-v4 row note exactly once', () => {
    render(<LabRecord />);
    const notes = screen.getAllByText(
      'Lost money on historical data. Recorded forward anyway, so the outcome is public.'
    );
    expect(notes).toHaveLength(1);
  });

  it('shows lab-v2 row note', () => {
    render(<LabRecord />);
    const notes = screen.getAllByText(
      'An effect this small is unlikely to be confirmed within 24 months.'
    );
    expect(notes).toHaveLength(1);
  });

  it('renders empty state notice when the record holds no ideas', () => {
    mockQuery({ data: { hypotheses: [], rejectedRule: null } });

    render(<LabRecord />);
    expect(screen.getByText('No ideas are being tested right now.')).toBeInTheDocument();
  });

  it('renders rejected rule with sentence and chip', () => {
    render(<LabRecord />);
    expect(screen.getByText('Relative value, 8 hours')).toBeInTheDocument();
    expect(screen.getByText('Rejected')).toBeInTheDocument();
    expect(
      screen.getByText(
        'Failed its re-validation on 15 October 2026. Its paper record keeps running as a public record.'
      )
    ).toBeInTheDocument();
  });

  it('renders price score with "No edge (measured)" and every V8_STATUS study name in details', () => {
    render(<LabRecord />);
    expect(screen.getByText('No edge (measured)')).toBeInTheDocument();
    expect(screen.getByText('What was measured')).toBeInTheDocument();

    for (const study of V8_STATUS.studies) {
      expect(screen.getByText(study.name)).toBeInTheDocument();
    }
  });

  it('shows "Not started" exactly once inside its group, as the heading', () => {
    render(<LabRecord />);
    const heading = screen.getByRole('heading', { level: 2, name: 'Not started' });
    const group = heading.closest('section') as HTMLElement;
    expect(group).not.toBeNull();
    expect(within(group).getAllByText('Not started')).toHaveLength(1);
  });

  it('the panel title "Price score track record" renders', () => {
    render(<LabRecord />);
    expect(
      screen.getByRole('heading', { level: 2, name: 'Price score track record' })
    ).toBeInTheDocument();
  });

  it('hypotheses column carries lg:row-span-4 and grid carries four-row template', () => {
    const { container } = render(<LabRecord />);
    const grid = container.querySelector('.lg\\:grid-rows-\\[auto_auto_auto_1fr\\]');
    expect(grid).toBeInTheDocument();
    expect(grid).toHaveClass('lg:grid-cols-[1fr_1.6fr]');

    const hypothesesColumn = container.querySelector('.lg\\:row-span-4');
    expect(hypothesesColumn).toBeInTheDocument();
    expect(hypothesesColumn).toHaveClass('lg:col-start-2', 'lg:row-start-1');
  });
});

