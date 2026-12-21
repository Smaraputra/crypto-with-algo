import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import type { HealthItem } from '@/lib/trader/web/health';
import type { DeployWindow } from '@/lib/trader/web/deploy-window';
import { StatusChips, statusHeadline } from './StatusChips';

const NOW = 1_700_000_000_000;

const deploy: DeployWindow = { state: 'open', nextCloseMs: NOW + 3_600_000, opensAtMs: null };

const okHealth: HealthItem[] = [
  { service: 'engine', level: 'ok', label: 'running', cause: null },
  { service: 'demo', level: 'ok', label: 'running', cause: null },
  { service: 'signals', level: 'ok', label: 'running', cause: null },
  { service: 'live', level: 'ok', label: 'running', cause: null },
];

describe('statusHeadline', () => {
  it('reads the down count, the held note and the default', () => {
    expect(statusHeadline(okHealth)).toBe('All running');
    expect(statusHeadline([{ service: 'demo', level: 'ok', label: 'halted', cause: null, note: 'Held by the owner' }])).toBe('Nothing needs you');
    expect(statusHeadline([{ service: 'demo', level: 'down', label: 'halted', cause: 'position_mismatch' }])).toBe('1 needs you');
    expect(
      statusHeadline([
        { service: 'demo', level: 'down', label: 'halted', cause: 'x' },
        { service: 'live', level: 'down', label: 'halted', cause: 'y' },
      ])
    ).toBe('2 need you');
  });
});

describe('StatusChips', () => {
  it('renders the four chips in order, the held note and the muted facts line', () => {
    render(
      <StatusChips
        health={[
          okHealth[0],
          { service: 'demo', level: 'ok', label: 'halted on demo', cause: null, note: 'Held by the owner' },
          okHealth[2],
          okHealth[3],
        ]}
        deploy={deploy}
        restingOrders={3}
        lastEvaluatedBarT={NOW - 3_600_000}
        nowMs={NOW}
      />
    );

    for (const name of ['Engine', 'Demo follower', 'Signals', 'Live follower']) {
      expect(screen.getByText(name)).toBeInTheDocument();
    }
    expect(screen.getByText('halted on demo')).toBeInTheDocument();
    expect(screen.getByText('Held by the owner')).toBeInTheDocument();
    expect(screen.getByText('Deploy window: open')).toBeInTheDocument();
    expect(screen.getByText('3 resting orders')).toBeInTheDocument();
    expect(screen.getByText(/Last bar /)).toBeInTheDocument();
  });

  it('shows the down cause in the chip and fills a missing service as not running', () => {
    render(
      <StatusChips
        health={[{ service: 'live', level: 'down', label: 'halted', cause: 'state_missing' }]}
        deploy={{ state: 'blocked', nextCloseMs: NOW, opensAtMs: null }}
        restingOrders={1}
        lastEvaluatedBarT={null}
        nowMs={NOW}
      />
    );

    expect(screen.getByText('Needs you: state_missing')).toBeInTheDocument();
    expect(screen.getAllByText('not running')).toHaveLength(3);
    expect(screen.getByText('Last bar n/a')).toBeInTheDocument();
    expect(screen.getByText('Deploy window: blocked, 1 resting order')).toBeInTheDocument();
    expect(screen.getByText('1 resting order')).toBeInTheDocument();
  });
});
