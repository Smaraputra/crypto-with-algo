import React from 'react';
import { StateNotice } from '@/components/kit';
import { cn } from '@/lib/utils';
import type { TraderAuditRecord } from '@/lib/trader/types';
import { formatUtcDateTime } from './format';
import { bookTag, coinOf, eventLabel } from './labels';

export interface RecentEventsProps {
  events: TraderAuditRecord[];
  className?: string;
}

export function RecentEvents({ events, className }: RecentEventsProps) {
  if (events.length === 0) {
    return (
      <StateNotice
        kind="empty"
        title="No events yet."
        className={className}
      />
    );
  }

  return (
    <ol className={cn('divide-y divide-line text-[14px]', className)}>
      {events.map((event, index) => {
        return (
          <li
            key={`${event.t}-${event.kind}-${index}`}
            className="py-3 flex flex-wrap items-center gap-x-3 gap-y-1"
          >
            <span className="text-muted-foreground font-sans tabular-nums text-[13px]">
              {formatUtcDateTime(event.t)}
            </span>
            <span className="text-foreground font-medium">
              {eventLabel(event.kind)}
            </span>
            {event.book !== null && (
              <span className="text-ink-2 font-medium">
                {bookTag(event.book)}
              </span>
            )}
            {event.symbol !== null && (
              <span className="text-ink-2 font-medium">
                {coinOf(event.symbol)}
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}
