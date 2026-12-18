import React from 'react';
import { cn } from '@/lib/utils';

export interface PairRailProps {
  closed: number;
  min: number;
  label: string;
  className?: string;
}

export function PairRail({ closed, min, label, className }: PairRailProps) {
  const fraction = min > 0 ? Math.min(Math.max(closed / min, 0), 1) : 0;
  const widthPct = `${fraction * 100}%`;
  const text =
    closed >= min ? `${closed} of ${min} pairs, results open` : `${closed} of ${min} pairs`;

  return (
    <div
      role="img"
      aria-label={`${label}: ${closed} of ${min} closed pairs`}
      className={cn('w-full', className)}
    >
      <div className="h-1.5 w-full rounded-full bg-muted">
        <div
          className="h-full rounded-full bg-brand-line"
          style={{ width: widthPct }}
        />
      </div>
      <div className="mt-1 text-[13px] text-muted-foreground tabular-nums">{text}</div>
    </div>
  );
}
