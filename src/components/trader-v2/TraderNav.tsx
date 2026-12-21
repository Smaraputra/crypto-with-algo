import React from 'react';
import Link from 'next/link';
import { cn } from '@/lib/utils';

export type TraderNavTab = 'overview' | 'compare' | 'positions' | 'demo' | 'signals' | 'engine' | 'live';

export interface TraderNavProps {
  current?: TraderNavTab;
  className?: string;
}

interface NavItem {
  id: TraderNavTab;
  label: string;
  href: string;
}

const NAV_ITEMS: readonly NavItem[] = [
  { id: 'overview', label: 'Overview', href: '/trader' },
  { id: 'compare', label: 'Compare', href: '/trader/compare' },
  { id: 'positions', label: 'Positions', href: '/trader/positions' },
  { id: 'demo', label: 'Demo follower', href: '/trader/demo' },
  { id: 'signals', label: 'Signals', href: '/trader/signals' },
  { id: 'engine', label: 'Engine', href: '/trader/engine' },
  { id: 'live', label: 'Live follower', href: '/trader/live' },
] as const;

export function TraderNav({ current, className }: TraderNavProps) {
  return (
    <nav aria-label="Trader pages" className={cn('overflow-x-auto', className)}>
      <div className="flex items-center gap-1 min-w-max">
        {NAV_ITEMS.map((item) => {
          const isCurrent = current === item.id;
          return (
            <Link
              key={item.id}
              href={item.href}
              aria-current={isCurrent ? 'page' : undefined}
              className={cn(
                'rounded-[12px] min-h-[44px] px-3 inline-flex items-center text-[14px] font-medium transition-colors focus-visible:outline-3 focus-visible:outline-ring',
                isCurrent
                  ? 'bg-foreground text-background'
                  : 'text-ink-2 hover:bg-muted'
              )}
            >
              {item.label}
            </Link>
          );
        })}
      </div>
    </nav>
  );
}
