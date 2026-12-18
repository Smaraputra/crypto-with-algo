import { test, expect } from '@playwright/test';
import { isAdminUser } from './helpers/admin';
import { mockSymbols } from './helpers/live-data';

test.describe('Dashboard layout (authenticated)', () => {
  test('top bar shows product name link to /market', async ({ page }) => {
    await page.goto('/market');
    const brandLink = page.getByRole('link', { name: 'CryptoWithAlgo' }).first();
    await expect(brandLink).toBeVisible();
    await expect(brandLink).toHaveAttribute('href', '/market');
  });

  test('top bar shows navigation items', async ({ page, request }) => {
    const isAdmin = await isAdminUser(request);
    await page.goto('/market');
    const nav = page.getByRole('navigation', { name: 'Desktop primary' });
    await expect(nav.getByRole('link', { name: 'Market' })).toBeVisible();
    await expect(nav.getByRole('link', { name: 'Portfolio' })).toBeVisible();
    if (isAdmin) {
      await expect(nav.getByRole('link', { name: 'Journal' })).toBeVisible();
    } else {
      await expect(nav.getByRole('link', { name: 'Notes' })).toBeVisible();
      await expect(nav.getByRole('link', { name: 'Journal' })).toHaveCount(0);
    }
    await expect(nav.getByRole('link', { name: 'Alerts' })).toBeVisible();
    if (isAdmin) {
      await expect(nav.getByRole('link', { name: 'Research' })).toBeVisible();
      await expect(nav.getByRole('button', { name: 'Tools' })).toBeVisible();
    } else {
      await expect(nav.getByRole('link', { name: 'Research' })).toHaveCount(0);
      await expect(nav.getByRole('button', { name: 'Tools' })).toHaveCount(0);
    }
  });

  test('market page shows Market heading', async ({ page }) => {
    await page.goto('/market');
    await expect(page.getByRole('heading', { name: 'Market' })).toBeVisible();
  });

  test('coin search palette toggle changes watchlist state for a coin', async ({ page }) => {
    await mockSymbols(page);
    await page.goto('/market');
    await expect(page.getByRole('heading', { name: 'Market' })).toBeVisible({ timeout: 15000 });

    await page.getByRole('button', { name: 'Search coins' }).click();
    const dialog = page.getByRole('dialog', { name: 'Search coins' });
    await expect(dialog).toBeVisible();

    // BNB is outside the default watchlist (BTC, ETH, SOL). Other tests read the shared
    // test user's watchlist in parallel, so this adds BNB and removes it again.
    const toggle = dialog
      .getByRole('option')
      .filter({ hasText: 'BNB' })
      .getByRole('button', { name: /watchlist/i });
    await expect(toggle).toHaveText('Add to watchlist', { timeout: 10000 });
    await toggle.click();
    await expect(toggle).toHaveText('Remove from watchlist', { timeout: 10000 });
    await toggle.click();
    await expect(toggle).toHaveText('Add to watchlist', { timeout: 10000 });
  });

  test('top bar Account menu shows Log out', async ({ page }) => {
    await page.goto('/market');
    await expect(page.getByRole('heading', { name: 'Market' })).toBeVisible({ timeout: 15000 });

    await page.getByRole('button', { name: 'Account' }).click();
    await expect(page.getByRole('menuitem', { name: 'Log out' })).toBeVisible();
  });
});
