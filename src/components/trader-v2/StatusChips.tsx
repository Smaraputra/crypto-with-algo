'use client';

import React from 'react';
import { cn } from '@/lib/utils';
import type { DeployWindow } from '@/lib/trader/web/deploy-window';
import type { HealthItem } from '@/lib/trader/web/health';
import { formatDuration, formatUtcTime } from './format';

export interface StatusChipsProps {
  health: HealthItem[];
  deploy: DeployWindow;
  restingOrders: number;
  lastEvaluatedBarT: number | null;
  nowMs: number;
  className?: string;
}

const SERVICE_NAMES: Record<HealthItem['service'], string> = {
  engine: 'Engine',
  demo: 'Demo follower',
  signals: 'Signals',
  live: 'Live follower',
};

const SERVICE_ORDER: HealthItem['service'][] = ['engine', 'demo', 'signals', 'live'];

/** The one-sentence health read of the status row (the sticky row's headline). */
export function statusHeadline(health: HealthItem[]): string {
  const downItems = health.filter((h) => h.level === 'down');
  if (downItems.length === 1) return '1 needs you';
  if (downItems.length > 1) return `${downItems.length} need you`;
  if (health.some((h) => h.note)) return 'Nothing needs you';
  return 'All running';
}

/**
 * The four services as compact chips, with the facts (last bar, next close, deploy window, resting orders)
 * in one muted line under them. Same wording as StatusLine, no results.
 */
export function StatusChips({ health, deploy, restingOrders, lastEvaluatedBarT, nowMs, className }: StatusChipsProps) {
  const healthMap = new Map(health.map((h) => [h.service, h]));
  const orderedHealth = SERVICE_ORDER.map(
    (service) =>
      healthMap.get(service) ?? {
        service,
        level: 'off' as const,
        label: 'not running',
        cause: null,
      }
  );

  const lastBarText =
    lastEvaluatedBarT === null
      ? 'Last bar n/a'
      : `Last bar ${formatUtcTime(lastEvaluatedBarT + 4 * 3_600_000)}`;

  const nextCloseText = `Next close ${formatUtcTime(deploy.nextCloseMs)} (in ${formatDuration(deploy.nextCloseMs - nowMs)})`;

  let deployText = 'Deploy window: open';
  if (deploy.state === 'closed') {
    deployText =
      deploy.opensAtMs !== null
        ? `Deploy window: closed until ${formatUtcTime(deploy.opensAtMs)}`
        : 'Deploy window: closed';
  } else if (deploy.state === 'closing') {
    deployText =
      deploy.opensAtMs !== null
        ? `Deploy window: closing, next opens ${formatUtcTime(deploy.opensAtMs)}`
        : 'Deploy window: closing';
  } else if (deploy.state === 'blocked') {
    deployText = `Deploy window: blocked, ${restingOrders} resting ${restingOrders === 1 ? 'order' : 'orders'}`;
  }

  const restingText = `${restingOrders} resting ${restingOrders === 1 ? 'order' : 'orders'}`;

  return (
    <div className={cn('flex flex-col gap-2', className)}>
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        {orderedHealth.map((item) => {
          const isDown = item.level === 'down';
          const isOff = item.level === 'off';
          const note = isDown ? (item.cause ? `Needs you: ${item.cause}` : null) : (item.note ?? null);
          return (
            <div key={item.service} className="bg-card rounded-[14px] p-3 border border-line flex flex-col gap-0.5">
              <span className="text-[12px] text-muted-foreground">{SERVICE_NAMES[item.service] ?? item.service}</span>
              <span className={cn('text-[14px] font-semibold', isOff ? 'text-muted-foreground' : 'text-foreground')}>
                {item.label}
              </span>
              {note ? (
                <span className={cn('text-[13px]', isDown ? 'text-down' : 'text-muted-foreground')}>{note}</span>
              ) : null}
            </div>
          );
        })}
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[13px] text-ink-2 tabular-nums">
        <span>{lastBarText}</span>
        <span>{nextCloseText}</span>
        <span>{deployText}</span>
        <span>{restingText}</span>
      </div>
    </div>
  );
}
