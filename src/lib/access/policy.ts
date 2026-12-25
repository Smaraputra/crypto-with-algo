/**
 * Which parts of the app are admin-only ("high value": research, models and
 * heavy compute) versus open to any signed-in user. Pure module: it is read by
 * server guards (layouts, api-guard, the route coverage test) and by client
 * navigation so the menu and the policy cannot drift.
 *
 * Matching is on path-segment boundaries: a prefix matches when the pathname
 * equals it or starts with it followed by '/'. That is what keeps
 * '/research-notes' open while '/research' is admin-only, and keeps
 * '/api/candles' and '/api/candles/range' open while '/api/candles/backfill'
 * is not. OPEN_PAGE_EXCEPTIONS wins over the page prefixes on the same
 * boundary rule: '/journal/notes' (and its children) stays open to any
 * signed-in user while the rest of '/journal' is admin-only.
 *
 * PUBLIC_PAGES are open to anyone, signed in or not. The middleware reads the
 * same list, and both match the whole path: '/research/record' is public while
 * '/research' and anything below '/research/record/' stay admin-only.
 */

export const ADMIN_PAGE_PREFIXES = [
  '/research',
  '/backtest',
  '/cost-check',
  '/trader',
  '/admin',
  '/journal',
] as const;

export const OPEN_PAGE_EXCEPTIONS = ['/journal/notes'] as const;

export const PUBLIC_PAGES = ['/research/record'] as const;

export const ADMIN_API_PREFIXES = [
  '/api/signals',
  '/api/signal-templates',
  '/api/historical-snapshots',
  '/api/trade-plan',
  '/api/focus',
  '/api/market/levels',
  '/api/indicators',
  '/api/backtests',
  '/api/strategies',
  '/api/candles/backfill',
  '/api/cost-check',
  '/api/journal',
] as const;

function normalizePathname(pathname: string): string {
  const path = pathname.split('?')[0].split('#')[0];
  if (path.length > 1 && path.endsWith('/')) {
    return path.slice(0, -1);
  }
  return path;
}

function matchesPrefix(pathname: string, prefixes: readonly string[]): boolean {
  const path = normalizePathname(pathname);
  return prefixes.some((prefix) => path === prefix || path.startsWith(`${prefix}/`));
}

export function isPublicPage(pathname: string): boolean {
  return (PUBLIC_PAGES as readonly string[]).includes(normalizePathname(pathname));
}

export function isAdminOnlyPage(pathname: string): boolean {
  if (isPublicPage(pathname) || matchesPrefix(pathname, OPEN_PAGE_EXCEPTIONS)) {
    return false;
  }
  return matchesPrefix(pathname, ADMIN_PAGE_PREFIXES);
}

export function isAdminOnlyApi(pathname: string): boolean {
  return matchesPrefix(pathname, ADMIN_API_PREFIXES);
}
