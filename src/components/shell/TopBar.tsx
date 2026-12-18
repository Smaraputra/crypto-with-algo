'use client';

import React from 'react';
import { useSession } from 'next-auth/react';
import { BrandMark } from '@/components/kit';
import { NavLink } from './NavLink';
import { ToolsMenu } from './ToolsMenu';
import { CoinSearch } from './CoinSearch';
import { AlertsBell } from './AlertsBell';
import { AccountMenu } from './AccountMenu';
import { PRIMARY_NAV_ITEMS, TOOLS_NAV_ITEMS, TRADER_NAV_ITEM, visibleNavItems } from './nav-items';

export function TopBar() {
  const { data: session } = useSession();
  const isAdmin = session?.user?.isAdmin === true;
  const primaryItems = visibleNavItems(PRIMARY_NAV_ITEMS, isAdmin);
  const toolsItems = visibleNavItems(TOOLS_NAV_ITEMS, isAdmin);

  return (
    <header className="sticky top-[env(safe-area-inset-top,0px)] z-40 hidden w-full border-b border-line bg-background lg:block">
      <div className="mx-auto flex h-16 w-full max-w-[1240px] items-center justify-between px-4 sm:px-6">
        {/* Left */}
        <div className="flex min-w-0 items-center gap-4 xl:gap-6">
          <BrandMark size="md" href="/market" className="text-[22px]" />
          <nav className="flex items-center gap-1 whitespace-nowrap" aria-label="Desktop primary">
            {primaryItems.map((item) => (
              <NavLink key={item.href} item={item} />
            ))}
            {isAdmin && <NavLink item={TRADER_NAV_ITEM} />}
            {toolsItems.length > 0 && <ToolsMenu items={toolsItems} />}
          </nav>
        </div>

        {/* Right */}
        <div className="flex items-center gap-3">
          <CoinSearch variant="desktop" />
          <AlertsBell />
          <AccountMenu />
        </div>
      </div>
    </header>
  );
}
