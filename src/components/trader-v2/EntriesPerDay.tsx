'use client';

import React from 'react';
import { cn } from '@/lib/utils';

export interface EntryDay {
  day: number;
  long: number;
  short: number;
}

export interface EntriesPerDayProps {
  days: EntryDay[];
  className?: string;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function dayLabel(ms: number): string {
  const d = new Date(ms);
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()}`;
}

/** Stacked entries per UTC day: long solid ink, short hatched. Counts only, so a withheld book shows it too. */
export function EntriesPerDay({ days, className }: EntriesPerDayProps) {
  const maxTotal = Math.max(1, ...days.map((d) => d.long + d.short));
  const BAR_H = 120;
  const labelEvery = Math.ceil(days.length / 8);

  return (
    <div className={cn('space-y-3', className)}>
      <div className="flex items-center gap-x-4 text-[13px] text-muted-foreground">
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block w-3 h-3 rounded-[2px] bg-foreground" aria-hidden="true" /> Long
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block w-3 h-3 rounded-[2px] cell-absent" aria-hidden="true" /> Short
        </span>
      </div>
      {days.length === 0 ? (
        <span className="text-muted-foreground text-[14px]">n/a</span>
      ) : (
        <div className="overflow-x-auto">
          <div
            className="flex items-end gap-[2px] min-w-max"
            role="img"
            aria-label={`Entries per day: ${days.map((d) => `${dayLabel(d.day)} ${d.long} long ${d.short} short`).join('; ')}`}
          >
            {days.map((d, i) => {
              return (
                <div key={d.day} className="flex flex-col items-center w-4 shrink-0">
                  <div className="flex flex-col-reverse w-full" style={{ height: BAR_H }}>
                    <div
                      className="w-full bg-foreground"
                      style={{ height: `${(d.long / maxTotal) * BAR_H}px` }}
                      title={`${dayLabel(d.day)}: ${d.long} long`}
                    />
                    <div
                      className="w-full cell-absent"
                      style={{ height: `${(d.short / maxTotal) * BAR_H}px` }}
                      title={`${dayLabel(d.day)}: ${d.short} short`}
                    />
                  </div>
                  <span className="text-[11px] text-muted-foreground mt-1 whitespace-nowrap">
                    {i % labelEvery === 0 || i === days.length - 1 ? dayLabel(d.day) : ''}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}
      <p className="text-[13px] text-muted-foreground">
        Counts only, so this is shown for withheld books too.
      </p>
    </div>
  );
}
