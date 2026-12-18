import React from 'react';
import { cn } from '@/lib/utils';
import type { DeployWindow } from '@/lib/trader/web/deploy-window';
import type { HealthItem } from '@/lib/trader/web/health';
import { formatDuration, formatUtcTime } from './format';

export interface StatusLineProps {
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

export function StatusLine({
  health,
  deploy,
  restingOrders,
  lastEvaluatedBarT,
  nowMs,
  className,
}: StatusLineProps) {
  const downItems = health.filter((h) => h.level === 'down');
  let headingText = 'All running';
  if (downItems.length === 1) {
    headingText = '1 needs you';
  } else if (downItems.length > 1) {
    headingText = `${downItems.length} need you`;
  } else if (health.some((h) => h.note)) {
    headingText = 'Nothing needs you';
  }

  // Preserve order: Engine, Demo follower, Signals, Live follower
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
    <div className={cn('flex flex-col gap-4', className)}>
      <h2 className="text-[26px] font-semibold text-foreground tracking-tight">{headingText}</h2>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        {orderedHealth.map((item) => {
          const isDown = item.level === 'down';
          const isOff = item.level === 'off';
          const labelClass = isOff ? 'text-muted-foreground' : 'text-foreground';

          return (
            <div key={item.service} className="flex flex-col gap-0.5">
              <span className="text-[13px] text-ink-2 font-medium">
                {SERVICE_NAMES[item.service] ?? item.service}
              </span>
              <span className={cn('text-[14px]', labelClass)}>{item.label}</span>
              {isDown && item.cause ? (
                <span className="text-[13px] text-down">Needs you: {item.cause}</span>
              ) : null}
              {!isDown && item.note ? (
                <span className="text-[13px] text-ink-2">{item.note}</span>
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
