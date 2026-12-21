import React from 'react';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

export interface PagerProps {
  page: number;
  pageCount: number;
  /** Rows across every page, read out after the page position. */
  total: number;
  /** What the rows are, e.g. "closed". */
  noun: string;
  /** Disables both buttons while the next page loads (the old page still shows under keepPreviousData). */
  busy?: boolean;
  onChange: (page: number) => void;
  className?: string;
}

/** Previous/next paging of a server-paged table; the buttons hide when one page holds every row. */
export function Pager({ page, pageCount, total, noun, busy = false, onChange, className }: PagerProps) {
  if (total === 0) return null;
  return (
    <nav
      aria-label={`Pages of ${noun} positions`}
      className={cn('flex flex-wrap items-center justify-between gap-3', className)}
    >
      <span className="text-[13px] text-muted-foreground tabular-nums">
        Page {page} of {pageCount}, {total.toLocaleString('en-US')} {noun}
      </span>
      {pageCount > 1 && (
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={busy || page <= 1}
            onClick={() => onChange(page - 1)}
            className="min-h-[44px] px-4 rounded-[12px] font-semibold"
          >
            Previous
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={busy || page >= pageCount}
            onClick={() => onChange(page + 1)}
            className="min-h-[44px] px-4 rounded-[12px] font-semibold"
          >
            Next
          </Button>
        </div>
      )}
    </nav>
  );
}
