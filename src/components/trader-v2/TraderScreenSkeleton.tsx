import React from 'react';
import { PageHeader } from '@/components/kit';
import { cn } from '@/lib/utils';
import { TraderNav, type TraderNavTab } from './TraderNav';

export interface TraderScreenSkeletonProps {
  title: string;
  description?: string;
  /** The nav tab to mark current; a book page passes none. */
  nav?: TraderNavTab;
  className?: string;
}

/** The streamed fallback of a trader page: header and nav at once, grey blocks where the data lands. */
export function TraderScreenSkeleton({ title, description, nav, className }: TraderScreenSkeletonProps) {
  return (
    <div className={cn('space-y-6', className)} aria-busy="true">
      <span className="sr-only">Loading the trader...</span>
      <PageHeader title={title} description={description} />
      <TraderNav current={nav} />
      <div className="bg-muted rounded-[14px] h-28 motion-safe:animate-pulse" aria-hidden="true" />
      <div className="bg-muted rounded-[14px] h-80 motion-safe:animate-pulse" aria-hidden="true" />
    </div>
  );
}
