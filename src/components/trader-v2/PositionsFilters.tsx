import React, { useId } from 'react';
import { SegmentedControl, type SegmentedControlOption } from '@/components/kit';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { cn } from '@/lib/utils';
import { bookTag, coinOf } from './labels';

export interface PositionsFiltersProps {
  value: {
    book: string;
    status: string;
    symbol: string;
  };
  onChange: (next: { book: string; status: string; symbol: string }) => void;
  className?: string;
}

const BOOKS = [
  'control',
  'p1a',
  'manual',
  't80',
  't80d',
  'pc90',
  'pc90d',
  'mt90',
  'mt90d',
  'stf',
  'stfd',
  't80t',
  't80e',
  't80x',
  'pc90p',
  't80ep',
] as const;

const STATUS_OPTIONS: SegmentedControlOption[] = [
  { value: '', label: 'All' },
  { value: 'open', label: 'Open' },
  { value: 'closed', label: 'Closed' },
];

export function PositionsFilters({ value, onChange, className }: PositionsFiltersProps) {
  const bookId = useId();
  const coinId = useId();

  return (
    <div className={cn('flex flex-wrap items-end gap-4', className)}>
      <div>
        <SegmentedControl
          legend="Status"
          options={STATUS_OPTIONS}
          value={value.status}
          onChange={(status) => onChange({ ...value, status })}
        />
      </div>

      <div className="flex flex-col gap-1.5 min-w-[160px]">
        <label htmlFor={bookId} className="text-[13px] font-semibold text-muted-foreground">
          Book
        </label>
        <select
          id={bookId}
          value={value.book}
          onChange={(e) => onChange({ ...value, book: e.target.value })}
          className="min-h-[44px] rounded-[12px] border border-edge bg-background px-3 text-foreground focus-visible:outline-3 focus-visible:outline-ring"
        >
          <option value="">All books</option>
          {BOOKS.map((b) => (
            <option key={b} value={b}>
              {bookTag(b)}
            </option>
          ))}
        </select>
      </div>

      <div className="flex flex-col gap-1.5 min-w-[160px]">
        <label htmlFor={coinId} className="text-[13px] font-semibold text-muted-foreground">
          Coin
        </label>
        <select
          id={coinId}
          value={value.symbol}
          onChange={(e) => onChange({ ...value, symbol: e.target.value })}
          className="min-h-[44px] rounded-[12px] border border-edge bg-background px-3 text-foreground focus-visible:outline-3 focus-visible:outline-ring"
        >
          <option value="">All coins</option>
          {SIGNAL_SYMBOLS.map((s) => (
            <option key={s} value={s}>
              {coinOf(s)}
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}
