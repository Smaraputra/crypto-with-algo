import { describe, expect, it } from 'vitest';
import {
  isNavActive,
  visibleNavItems,
  PRIMARY_NAV_ITEMS,
  PHONE_NAV_ITEMS,
  MORE_SHEET_ITEMS,
  TOOLS_NAV_ITEMS,
  TRADER_NAV_ITEM,
  ADMIN_NAV_ITEMS,
  ADMIN_PHONE_NAV_ITEMS,
} from './nav-items';

function navItem(label: string) {
  const item = PRIMARY_NAV_ITEMS.find((i) => i.label === label);
  if (!item) throw new Error(`No primary nav item "${label}"`);
  return item;
}

describe('nav-items and isNavActive', () => {
  const marketItem = navItem('Market');
  const researchItem = navItem('Research');
  const portfolioItem = navItem('Portfolio');
  const journalItem = navItem('Journal');
  const alertsItem = navItem('Alerts');
  const toolsItem = { label: 'Tools', href: '/cost-check' };

  it('Market is active on /market and /market/ETHUSDT, and not on /research', () => {
    expect(isNavActive('/market', marketItem)).toBe(true);
    expect(isNavActive('/market/ETHUSDT', marketItem)).toBe(true);
    expect(isNavActive('/research', marketItem)).toBe(false);
    expect(isNavActive('/portfolio', marketItem)).toBe(false);
  });

  it('Research is active on /research, /research/score, /research/record, /research/rv-v1-revalidation and /research?status=rejected, and not on /market', () => {
    expect(isNavActive('/research', researchItem)).toBe(true);
    expect(isNavActive('/research/score', researchItem)).toBe(true);
    expect(isNavActive('/research/record', researchItem)).toBe(true);
    expect(isNavActive('/research/rv-v1-revalidation', researchItem)).toBe(true);
    expect(isNavActive('/research?status=rejected', researchItem)).toBe(true);

    expect(isNavActive('/market', researchItem)).toBe(false);
    expect(isNavActive('/portfolio', researchItem)).toBe(false);
  });

  it('Portfolio is active on /portfolio and /analytics', () => {
    expect(isNavActive('/portfolio', portfolioItem)).toBe(true);
    expect(isNavActive('/analytics', portfolioItem)).toBe(true);

    expect(isNavActive('/journal', portfolioItem)).toBe(false);
    expect(isNavActive('/research', portfolioItem)).toBe(false);
  });

  it('Journal is active on /journal and /journal/notes, and not on /research', () => {
    expect(isNavActive('/journal', journalItem)).toBe(true);
    expect(isNavActive('/journal/notes', journalItem)).toBe(true);

    expect(isNavActive('/market', journalItem)).toBe(false);
    expect(isNavActive('/research', journalItem)).toBe(false);
    expect(isNavActive('/alerts', journalItem)).toBe(false);
  });

  it('Alerts is active on /alerts', () => {
    expect(isNavActive('/alerts', alertsItem)).toBe(true);

    expect(isNavActive('/market', alertsItem)).toBe(false);
    expect(isNavActive('/cost-check', alertsItem)).toBe(false);
  });

  it('Tools is active on /cost-check and /backtest', () => {
    expect(isNavActive('/cost-check', toolsItem)).toBe(true);
    expect(isNavActive('/backtest', toolsItem)).toBe(true);
    expect(isNavActive('/cost-check', 'Tools')).toBe(true);
    expect(isNavActive('/backtest', 'Tools')).toBe(true);

    expect(isNavActive('/market', toolsItem)).toBe(false);
    expect(isNavActive('/portfolio', toolsItem)).toBe(false);
  });

  it('the raw phone bar list is Market, Research, Portfolio, Journal', () => {
    expect(PHONE_NAV_ITEMS.map((i) => i.label)).toEqual([
      'Market',
      'Research',
      'Portfolio',
      'Journal',
    ]);
  });

  it('The More sheet holds Alerts, Cost Check and Backtest, with no Notes and no Signals', () => {
    expect(MORE_SHEET_ITEMS.map((i) => i.label)).toEqual([
      'Alerts',
      'Cost Check',
      'Backtest',
    ]);
    expect(MORE_SHEET_ITEMS.find((i) => i.label === 'Notes')).toBeUndefined();
    expect(MORE_SHEET_ITEMS.find((i) => i.label === 'Signals')).toBeUndefined();
    expect(MORE_SHEET_ITEMS.find((i) => i.label === 'Analytics')).toBeUndefined();
  });

  it('Trader is active on /trader and subpaths', () => {
    expect(isNavActive('/trader', TRADER_NAV_ITEM)).toBe(true);
    expect(isNavActive('/trader/books/t80d', TRADER_NAV_ITEM)).toBe(true);
    expect(isNavActive('/market', TRADER_NAV_ITEM)).toBe(false);
  });

  it('ADMIN_PHONE_NAV_ITEMS has Market, Research, Trader, Portfolio', () => {
    expect(ADMIN_PHONE_NAV_ITEMS.map((i) => i.label)).toEqual([
      'Market',
      'Research',
      'Trader',
      'Portfolio',
    ]);
  });

  it('ADMIN_NAV_ITEMS has TRADER_NAV_ITEM as first item', () => {
    expect(ADMIN_NAV_ITEMS[0]).toBe(TRADER_NAV_ITEM);
  });
});

describe('visibleNavItems', () => {
  it('returns every item for the admin', () => {
    expect(visibleNavItems(PRIMARY_NAV_ITEMS, true)).toEqual(PRIMARY_NAV_ITEMS);
    expect(visibleNavItems(TOOLS_NAV_ITEMS, true)).toEqual(TOOLS_NAV_ITEMS);
    expect(visibleNavItems(MORE_SHEET_ITEMS, true)).toEqual(MORE_SHEET_ITEMS);
  });

  it('drops admin-only pages for a non-admin', () => {
    expect(visibleNavItems(PRIMARY_NAV_ITEMS, false).map((i) => i.label)).toEqual([
      'Market',
      'Lab record',
      'Portfolio',
      'Notes',
      'Alerts',
    ]);
    expect(visibleNavItems(TOOLS_NAV_ITEMS, false)).toEqual([]);
    expect(visibleNavItems(MORE_SHEET_ITEMS, false).map((i) => i.label)).toEqual([
      'Alerts',
    ]);
    expect(visibleNavItems(PHONE_NAV_ITEMS, false).map((i) => i.label)).toEqual([
      'Market',
      'Lab record',
      'Portfolio',
      'Notes',
    ]);
  });

  it('swaps the admin-only Journal for the open Notes item in the same slot', () => {
    const visible = visibleNavItems(PRIMARY_NAV_ITEMS, false);
    const notes = visible.find((i) => i.label === 'Notes');
    expect(notes).toBeDefined();
    expect(notes!.href).toBe('/journal/notes');
    expect(notes!.matchPaths).toEqual(['/journal/notes']);
    expect(visible.find((i) => i.label === 'Journal')).toBeUndefined();
    // the Notes item sits where the Journal item sat: after Portfolio, before Alerts
    expect(visible[visible.indexOf(notes!) - 1].label).toBe('Portfolio');
    expect(visible[visible.indexOf(notes!) + 1].label).toBe('Alerts');
    expect(isNavActive('/journal/notes', notes!)).toBe(true);
    expect(isNavActive('/journal', notes!)).toBe(false);
  });

  it('swaps the admin-only Research for the open lab record in the same slot', () => {
    const visible = visibleNavItems(PRIMARY_NAV_ITEMS, false);
    const record = visible.find((i) => i.label === 'Lab record');
    expect(record?.href).toBe('/research/record');
    expect(visible.find((i) => i.label === 'Research')).toBeUndefined();
    expect(visible[visible.indexOf(record!) - 1].label).toBe('Market');
    expect(isNavActive('/research/record', record!)).toBe(true);
    expect(isNavActive('/research', record!)).toBe(false);
  });

  it('keeps a page whose name shares a prefix with an admin page open', () => {
    const notes = [{ label: 'Notes', href: '/research-notes' }];
    expect(visibleNavItems(notes, false)).toEqual(notes);
  });
});
