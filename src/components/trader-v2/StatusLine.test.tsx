import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import type { DeployWindow } from '@/lib/trader/web/deploy-window';
import type { HealthItem } from '@/lib/trader/web/health';
import { StatusLine } from './StatusLine';

const BASE_HEALTH_OK: HealthItem[] = [
  { service: 'engine', level: 'ok', label: 'v7', cause: null },
  { service: 'demo', level: 'ok', label: 'sending', cause: null },
  { service: 'signals', level: 'ok', label: 'live', cause: null },
  { service: 'live', level: 'off', label: 'not running', cause: null },
];

const BASE_DEPLOY_OPEN: DeployWindow = {
  state: 'open',
  nextCloseMs: 1795276800000, // 16:00 UTC
  opensAtMs: null,
};

describe('StatusLine', () => {
  it('renders all-ok heading "All running" when no items are down', () => {
    render(
      <StatusLine
        health={BASE_HEALTH_OK}
        deploy={BASE_DEPLOY_OPEN}
        restingOrders={0}
        lastEvaluatedBarT={1795248000000} // 08:00 UTC -> bar close 12:00 UTC
        nowMs={1795266120000} // 13:02 UTC -> 2h 58m to 16:00 UTC
      />
    );

    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('All running');
    expect(screen.getByText('Last bar 12:00 UTC')).toBeInTheDocument();
    expect(screen.getByText('Next close 16:00 UTC (in 2h 58m)')).toBeInTheDocument();
    expect(screen.getByText('Deploy window: open')).toBeInTheDocument();
    expect(screen.getByText('0 resting orders')).toBeInTheDocument();
  });

  it('renders a warn item\'s note without red and the heading "Nothing needs you"', () => {
    const healthWithNote: HealthItem[] = [
      { service: 'engine', level: 'ok', label: 'v7', cause: null },
      { service: 'demo', level: 'ok', label: 'sending', cause: null },
      { service: 'signals', level: 'ok', label: 'live', cause: null },
      {
        service: 'live',
        level: 'warn',
        label: 'halted on demo, held',
        cause: null,
        note: 'Held by the owner until a registered pass: position_mismatch since 2026-11-27 17:46 UTC',
      },
    ];

    render(
      <StatusLine
        health={healthWithNote}
        deploy={BASE_DEPLOY_OPEN}
        restingOrders={0}
        lastEvaluatedBarT={1795248000000}
        nowMs={1795266120000}
      />
    );

    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('Nothing needs you');
    const note = screen.getByText('Held by the owner until a registered pass: position_mismatch since 2026-11-27 17:46 UTC');
    expect(note).toBeInTheDocument();
    expect(note).not.toHaveClass('text-down');
    expect(note).toHaveClass('text-ink-2');
    expect(screen.queryByText(/^Needs you:/)).not.toBeInTheDocument();
  });

  it('renders "1 needs you" and cause text with Needs you: marker for one down item', () => {
    const healthWithDown: HealthItem[] = [
      { service: 'engine', level: 'down', label: 'v7', cause: 'killed' },
      { service: 'demo', level: 'ok', label: 'sending', cause: null },
      { service: 'signals', level: 'ok', label: 'live', cause: null },
      { service: 'live', level: 'off', label: 'not running', cause: null },
    ];

    render(
      <StatusLine
        health={healthWithDown}
        deploy={BASE_DEPLOY_OPEN}
        restingOrders={0}
        lastEvaluatedBarT={1795248000000}
        nowMs={1795266120000}
      />
    );

    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('1 needs you');
    expect(screen.getByText('Needs you: killed')).toBeInTheDocument();
    expect(screen.getByText('Needs you: killed')).toHaveClass('text-down');
  });

  it('renders "2 need you" for two down items', () => {
    const healthWithTwoDown: HealthItem[] = [
      { service: 'engine', level: 'down', label: 'v7', cause: 'paused' },
      { service: 'demo', level: 'down', label: 'demo', cause: 'last reconcile failed' },
      { service: 'signals', level: 'ok', label: 'live', cause: null },
      { service: 'live', level: 'off', label: 'not running', cause: null },
    ];

    render(
      <StatusLine
        health={healthWithTwoDown}
        deploy={BASE_DEPLOY_OPEN}
        restingOrders={0}
        lastEvaluatedBarT={1795248000000}
        nowMs={1795266120000}
      />
    );

    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('2 need you');
    expect(screen.getByText('Needs you: paused')).toBeInTheDocument();
    expect(screen.getByText('Needs you: last reconcile failed')).toBeInTheDocument();
  });

  it('renders deploy closed text with the open time', () => {
    const deployClosed: DeployWindow = {
      state: 'closed',
      nextCloseMs: 1795276800000,
      opensAtMs: 1795263600000, // 12:20 UTC
    };

    render(
      <StatusLine
        health={BASE_HEALTH_OK}
        deploy={deployClosed}
        restingOrders={0}
        lastEvaluatedBarT={1795248000000}
        nowMs={1795262400000}
      />
    );

    expect(screen.getByText('Deploy window: closed until 12:20 UTC')).toBeInTheDocument();
  });

  it('renders deploy blocked text with resting orders count', () => {
    const deployBlocked: DeployWindow = {
      state: 'blocked',
      nextCloseMs: 1795276800000,
      opensAtMs: null,
    };

    render(
      <StatusLine
        health={BASE_HEALTH_OK}
        deploy={deployBlocked}
        restingOrders={2}
        lastEvaluatedBarT={1795248000000}
        nowMs={1795266120000}
      />
    );

    expect(screen.getByText('Deploy window: blocked, 2 resting orders')).toBeInTheDocument();
    expect(screen.getByText('2 resting orders')).toBeInTheDocument();
  });

  it('renders "Last bar n/a" when lastEvaluatedBarT is null', () => {
    render(
      <StatusLine
        health={BASE_HEALTH_OK}
        deploy={BASE_DEPLOY_OPEN}
        restingOrders={0}
        lastEvaluatedBarT={null}
        nowMs={1795266120000}
      />
    );

    expect(screen.getByText('Last bar n/a')).toBeInTheDocument();
  });

  it('renders the closing state with the time the next window opens', () => {
    const deployClosing: DeployWindow = {
      state: 'closing',
      nextCloseMs: 1795276800000, // 16:00 UTC
      opensAtMs: 1795278000000, // 16:20 UTC
    };
    render(
      <StatusLine health={BASE_HEALTH_OK} deploy={deployClosing} restingOrders={0} lastEvaluatedBarT={1795248000000} nowMs={1795276200000} />
    );
    expect(screen.getByText('Deploy window: closing, next opens 16:20 UTC')).toBeInTheDocument();
  });
});
