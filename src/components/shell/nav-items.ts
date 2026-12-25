import { isAdminOnlyPage } from '@/lib/access/policy';

export interface NavItem {
  label: string;
  href: string;
  matchPaths?: string[];
  interim?: boolean;
  removalReason?: string;
  /** What a non-admin sees in this item's place, when the item itself is admin-only. */
  openFallback?: NavItem;
}

/**
 * What a signed-in user may see in the menus: everything for the admin, and
 * for anyone else only items the page policy leaves open. Filtering here, off
 * the same isAdminOnlyPage the layouts enforce, keeps the nav and the gates
 * from drifting. An admin-only item that names an openFallback is swapped for
 * it rather than dropped, so the non-admin menu keeps its shape (the Journal
 * item becomes Notes and Research becomes the lab record, which are open).
 */
export function visibleNavItems(items: NavItem[], isAdmin: boolean): NavItem[] {
  if (isAdmin) return items;
  return items.flatMap((item) => {
    if (!isAdminOnlyPage(item.href)) {
      return [item];
    }
    return item.openFallback && !isAdminOnlyPage(item.openFallback.href)
      ? [item.openFallback]
      : [];
  });
}

export const PRIMARY_NAV_ITEMS: NavItem[] = [
  { label: 'Market', href: '/market', matchPaths: ['/market'] },
  {
    label: 'Research',
    href: '/research',
    matchPaths: ['/research'],
    openFallback: { label: 'Lab record', href: '/research/record', matchPaths: ['/research/record'] },
  },
  { label: 'Portfolio', href: '/portfolio', matchPaths: ['/portfolio', '/analytics'] },
  {
    label: 'Journal',
    href: '/journal',
    matchPaths: ['/journal'],
    openFallback: { label: 'Notes', href: '/journal/notes', matchPaths: ['/journal/notes'] },
  },
  { label: 'Alerts', href: '/alerts', matchPaths: ['/alerts'] },
];

export const TOOLS_NAV_ITEMS: NavItem[] = [
  { label: 'Cost Check', href: '/cost-check' },
  { label: 'Backtest', href: '/backtest' },
];

export const TOOLS_MATCH_PATHS = ['/cost-check', '/backtest'];

export const PHONE_NAV_ITEMS: NavItem[] = [
  PRIMARY_NAV_ITEMS.find((i) => i.label === 'Market')!,
  PRIMARY_NAV_ITEMS.find((i) => i.label === 'Research')!,
  PRIMARY_NAV_ITEMS.find((i) => i.label === 'Portfolio')!,
  PRIMARY_NAV_ITEMS.find((i) => i.label === 'Journal')!,
];

export const TRADER_NAV_ITEM: NavItem = {
  label: 'Trader',
  href: '/trader',
  matchPaths: ['/trader'],
};

export const JOURNAL_NAV_ITEM: NavItem =
  PRIMARY_NAV_ITEMS.find((i) => i.label === 'Journal')!;

export const ADMIN_PHONE_NAV_ITEMS: NavItem[] = [
  PRIMARY_NAV_ITEMS.find((i) => i.label === 'Market')!,
  PRIMARY_NAV_ITEMS.find((i) => i.label === 'Research')!,
  TRADER_NAV_ITEM,
  PRIMARY_NAV_ITEMS.find((i) => i.label === 'Portfolio')!,
];

export const MORE_SHEET_ITEMS: NavItem[] = [
  { label: 'Alerts', href: '/alerts' },
  { label: 'Cost Check', href: '/cost-check' },
  { label: 'Backtest', href: '/backtest' },
];

export const ADMIN_NAV_ITEMS: NavItem[] = [
  TRADER_NAV_ITEM,
  { label: 'Admin calibration', href: '/admin/calibration' },
  { label: 'Admin paper desk', href: '/admin/paper-desk' },
];

function normalizePath(rawPath: string): string {
  const withoutQueryOrHash = rawPath.split('?')[0].split('#')[0];
  if (withoutQueryOrHash.length > 1 && withoutQueryOrHash.endsWith('/')) {
    return withoutQueryOrHash.slice(0, -1);
  }
  return withoutQueryOrHash;
}

export function isNavActive(pathname: string, item: NavItem | string): boolean {
  const norm = normalizePath(pathname);

  if (typeof item === 'string') {
    if (item === 'Tools' || item === '/tools') {
      return TOOLS_MATCH_PATHS.some((p) => norm === p || norm.startsWith(`${p}/`));
    }
    const found = [
      ...PRIMARY_NAV_ITEMS,
      ...TOOLS_NAV_ITEMS,
      { label: 'Tools', href: '/cost-check', matchPaths: TOOLS_MATCH_PATHS },
    ].find((i) => i.href === item || i.label.toLowerCase() === item.toLowerCase());

    if (found) {
      return isNavActive(pathname, found);
    }
    const target = normalizePath(item);
    return norm === target || norm.startsWith(`${target}/`);
  }

  if (item.label === 'Tools') {
    return TOOLS_MATCH_PATHS.some((p) => norm === p || norm.startsWith(`${p}/`));
  }

  if (item.matchPaths && item.matchPaths.length > 0) {
    return item.matchPaths.some((p) => norm === p || norm.startsWith(`${p}/`));
  }

  const target = normalizePath(item.href);
  return norm === target || norm.startsWith(`${target}/`);
}
