'use client';

import React from 'react';
import { cn } from '@/lib/utils';
import { EXIT_CATEGORY_LABELS, EXIT_CATEGORY_ORDER } from './labels';

export interface ExitReasonBarsProps {
  /** Counts per exit category (category keys, never the raw reasons). */
  exitReasons: Record<string, number>;
  className?: string;
}

/** One horizontal bar per exit category, count and share of all closed trades at the bar end. */
export function ExitReasonBars({ exitReasons, className }: ExitReasonBarsProps) {
  const rows = EXIT_CATEGORY_ORDER.map((key) => ({ key, count: exitReasons[key] ?? 0 })).filter(
    (r) => r.count > 0
  );
  // Categories outside the known list still render, after the known ones.
  for (const [key, count] of Object.entries(exitReasons)) {
    if (count > 0 && !rows.some((r) => r.key === key)) rows.push({ key, count });
  }
  if (rows.length === 0) return <span className={cn('text-muted-foreground text-[14px]', className)}>n/a</span>;

  const total = rows.reduce((s, r) => s + r.count, 0);
  const max = Math.max(...rows.map((r) => r.count));

  return (
    <ul className={cn('space-y-2', className)}>
      {rows.map((r) => (
        <li key={r.key} className="grid items-center gap-x-3" style={{ gridTemplateColumns: '110px minmax(0,1fr) auto' }}>
          <span className="text-[13px] text-muted-foreground text-right leading-tight">
            {EXIT_CATEGORY_LABELS[r.key] ?? r.key.replace(/_/g, ' ')}
          </span>
          <span className="relative h-4 rounded-[3px] bg-muted min-w-[40px]">
            <span
              className="absolute inset-y-0 left-0 rounded-[3px] bg-ink-2"
              style={{ width: `${Math.max((r.count / max) * 100, 2)}%` }}
            />
          </span>
          <span className="text-[13px] font-sans tabular-nums text-muted-foreground whitespace-nowrap">
            {r.count} of {total} ({((r.count / total) * 100).toFixed(0)}%)
          </span>
        </li>
      ))}
    </ul>
  );
}
