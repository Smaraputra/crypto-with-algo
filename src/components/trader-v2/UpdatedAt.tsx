import React from 'react';
import { cn } from '@/lib/utils';
import { formatUtcTime } from './format';

export interface UpdatedAtProps {
  dataUpdatedAt: number;
  isFetching: boolean;
  isError: boolean;
  className?: string;
}

export function UpdatedAt({
  dataUpdatedAt,
  isFetching,
  isError,
  className,
}: UpdatedAtProps) {
  const timeStr = formatUtcTime(dataUpdatedAt, { seconds: true });
  const refreshingSuffix = isFetching ? ', refreshing' : '';

  if (isError) {
    return (
      <span
        aria-live="polite"
        className={cn('text-[13px] text-down tabular-nums', className)}
      >
        Last refresh failed, showing data from {timeStr}
        {refreshingSuffix}
      </span>
    );
  }

  return (
    <span
      aria-live="polite"
      className={cn('text-[13px] text-muted-foreground tabular-nums', className)}
    >
      Updated {timeStr}
      {refreshingSuffix}
    </span>
  );
}
