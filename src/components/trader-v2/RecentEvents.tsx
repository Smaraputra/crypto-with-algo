'use client';

import React, { useState } from 'react';
import { StateNotice } from '@/components/kit';
import type { TraderAuditRecord } from '@/lib/trader/types';
import { formatUtcDateTime } from './format';
import { bookTag, coinOf, eventLabel } from './labels';

export interface RecentEventsProps {
  events: TraderAuditRecord[];
  className?: string;
}

/** Events shown at first paint; each click adds this many more without another read. */
const EVENTS_STEP = 20;

export function RecentEvents({ events, className }: RecentEventsProps) {
  const [shown, setShown] = useState(EVENTS_STEP);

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
    <div className={className}>
      <ol className="divide-y divide-line text-[14px]">
        {events.slice(0, shown).map((event, index) => {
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
      {shown < events.length && (
        <button
          type="button"
          onClick={() => setShown((s) => s + EVENTS_STEP)}
          className="mt-3 min-h-[44px] rounded-[12px] px-4 text-[14px] font-semibold text-ink-2 hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          Show {EVENTS_STEP} more
        </button>
      )}
    </div>
  );
}
