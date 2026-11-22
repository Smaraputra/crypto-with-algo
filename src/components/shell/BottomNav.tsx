'use client';

import React, { useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import { useSession } from 'next-auth/react';
import {
  PHONE_NAV_ITEMS,
  ADMIN_PHONE_NAV_ITEMS,
  JOURNAL_NAV_ITEM,
  MORE_SHEET_ITEMS,
  ADMIN_NAV_ITEMS,
  isNavActive,
  visibleNavItems,
} from './nav-items';
import { MoreSheet } from './MoreSheet';
import { cn } from '@/lib/utils';

export function BottomNav() {
  const pathname = usePathname();
  const { data: session } = useSession();
  const isAdmin = session?.user?.isAdmin === true;
  const [moreOpen, setMoreOpen] = useState(false);

  const items = isAdmin ? ADMIN_PHONE_NAV_ITEMS : visibleNavItems(PHONE_NAV_ITEMS, false);
  const moreItems = visibleNavItems(MORE_SHEET_ITEMS, isAdmin);

  const hasPhoneMatch = items.some((item) => isNavActive(pathname, item));
  const hasMoreMatch =
    !hasPhoneMatch &&
    (moreItems.some((item) => isNavActive(pathname, item)) ||
      (isAdmin && isNavActive(pathname, JOURNAL_NAV_ITEM)) ||
      ADMIN_NAV_ITEMS.some((item) => isNavActive(pathname, item)));
  const isMoreActive = moreOpen || hasMoreMatch;

  return (
    <>
      <nav
        aria-label="Main"
        className="fixed inset-x-0 bottom-0 z-40 grid h-[calc(72px+env(safe-area-inset-bottom,0px))] border-t border-line bg-background pb-[env(safe-area-inset-bottom,0px)] lg:hidden"
        style={{ gridTemplateColumns: `repeat(${items.length + 1}, minmax(0, 1fr))` }}
      >
        {items.map((item) => {
          const active = isNavActive(pathname, item);
          return (
            <Link
              key={item.href}
              href={item.href}
              aria-current={active ? 'page' : undefined}
              className={cn(
                'relative flex h-full flex-col items-center justify-center text-xs font-semibold select-none',
                'transition-colors duration-120 active:scale-[0.98] motion-reduce:active:scale-100',
                'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring',
                active ? 'text-foreground' : 'text-ink-2 hover:text-foreground'
              )}
            >
              {active && (
                <span
                  aria-hidden="true"
                  className="pointer-events-none absolute top-0 inset-x-[22%] h-[3px] bg-brand-line"
                />
              )}
              <span>{item.label}</span>
            </Link>
          );
        })}

        <button
          type="button"
          onClick={() => setMoreOpen(true)}
          data-active={isMoreActive ? 'true' : undefined}
          className={cn(
            'relative flex h-full flex-col items-center justify-center text-xs font-semibold select-none cursor-pointer',
            'transition-colors duration-120 active:scale-[0.98] motion-reduce:active:scale-100',
            'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring',
            'text-ink-2 hover:text-foreground data-[active]:text-foreground'
          )}
        >
          {isMoreActive && (
            <span
              aria-hidden="true"
              className="pointer-events-none absolute top-0 inset-x-[22%] h-[3px] bg-brand-line"
            />
          )}
          <span>More</span>
        </button>
      </nav>

      <MoreSheet open={moreOpen} onOpenChange={setMoreOpen} />
    </>
  );
}
