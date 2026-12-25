import { test, expect } from '@playwright/test';
import { isAdminUser } from './helpers/admin';

test.describe('AppShell desktop (authenticated)', () => {
  test('primary links are visible with aria-current on Market; the admin set adds Research and a Tools menu', async ({
    page,
    request,
  }) => {
    const isAdmin = await isAdminUser(request);
    await page.goto('/market');
    await expect(page.getByRole('heading', { name: 'Market' })).toBeVisible({ timeout: 15000 });

    const nav = page.getByRole('navigation', { name: 'Desktop primary' });
    await expect(nav).toBeVisible();

    // The open primary links are visible; the admin set swaps Notes for Journal
    const links = ['Market', 'Portfolio', isAdmin ? 'Journal' : 'Notes', 'Alerts'];
    for (const name of links) {
      await expect(nav.getByRole('link', { name })).toBeVisible();
    }

    // aria-current="page" is on Market at /market
    await expect(nav.getByRole('link', { name: 'Market' })).toHaveAttribute('aria-current', 'page');

    if (isAdmin) {
      // The admin sees Research and the Tools menu, which opens with Enter and closes with Escape
      await expect(nav.getByRole('link', { name: 'Research' })).toBeVisible();
      const toolsButton = nav.getByRole('button', { name: 'Tools' });
      await toolsButton.focus();
      await page.keyboard.press('Enter');
      await expect(page.getByRole('menuitem', { name: 'Cost Check' })).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(page.getByRole('menuitem', { name: 'Cost Check' })).not.toBeVisible();
    } else {
      // A non-admin gets the open lab record in Research's place, and no Tools menu (all its items are admin-only)
      await expect(nav.getByRole('link', { name: 'Lab record' })).toHaveAttribute('href', '/research/record');
      await expect(nav.getByRole('link', { name: 'Research' })).toHaveCount(0);
      await expect(nav.getByRole('button', { name: 'Tools' })).toHaveCount(0);
    }
  });

  test('Control+K opens the coin palette and Escape closes it', async ({ page }) => {
    await page.goto('/market');
    await expect(page.getByRole('heading', { name: 'Market' })).toBeVisible({ timeout: 15000 });

    await page.keyboard.press('Control+k');
    const palette = page.getByRole('dialog', { name: 'Search coins' });
    await expect(palette).toBeVisible();

    await page.keyboard.press('Escape');
    await expect(palette).not.toBeVisible();
  });
});

test.describe('AppShell phone (authenticated)', () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test('bottom navigation shows the open items plus More, the More sheet lists Alerts and Log out, and top bar links are hidden', async ({
    page,
    request,
  }) => {
    const isAdmin = await isAdminUser(request);
    await page.goto('/market');
    await expect(page.getByRole('heading', { name: 'Market' })).toBeVisible({ timeout: 15000 });

    // Top bar links are hidden
    await expect(page.getByRole('navigation', { name: 'Desktop primary' })).not.toBeVisible();

    // Bottom navigation (nav named "Main") shows the open items and More;
    // the admin set swaps in Research and Trader
    const bottomNav = page.getByRole('navigation', { name: 'Main' });
    await expect(bottomNav).toBeVisible();
    await expect(bottomNav.getByRole('link', { name: 'Market' })).toBeVisible();
    await expect(bottomNav.getByRole('link', { name: 'Portfolio' })).toBeVisible();
    await expect(bottomNav.getByRole('button', { name: 'More' })).toBeVisible();
    if (isAdmin) {
      await expect(bottomNav.getByRole('link', { name: 'Research' })).toBeVisible();
      await expect(bottomNav.getByRole('link', { name: 'Trader' })).toBeVisible();
      await expect(bottomNav.getByRole('link', { name: 'Journal' })).toHaveCount(0);
      await expect(bottomNav.getByRole('link', { name: 'Notes' })).toHaveCount(0);
    } else {
      await expect(bottomNav.getByRole('link', { name: 'Lab record' })).toBeVisible();
      await expect(bottomNav.getByRole('link', { name: 'Notes' })).toBeVisible();
      await expect(bottomNav.getByRole('link', { name: 'Journal' })).toHaveCount(0);
      await expect(bottomNav.getByRole('link', { name: 'Research' })).toHaveCount(0);
      await expect(bottomNav.getByRole('link', { name: 'Trader' })).toHaveCount(0);
    }

    // More opens a sheet titled "More" listing Alerts and Log out; the admin set adds Cost Check and Backtest
    await bottomNav.getByRole('button', { name: 'More' }).click();
    const sheet = page.getByRole('dialog');
    await expect(sheet).toBeVisible();
    await expect(sheet.getByRole('heading', { name: 'More' })).toBeVisible();
    await expect(sheet.getByRole('link', { name: 'Alerts' })).toBeVisible();
    await expect(sheet.getByRole('button', { name: 'Log out' })).toBeVisible();
    if (isAdmin) {
      await expect(sheet.getByRole('link', { name: 'Cost Check' })).toBeVisible();
      await expect(sheet.getByRole('link', { name: 'Backtest' })).toBeVisible();
    } else {
      await expect(sheet.getByRole('link', { name: 'Cost Check' })).toHaveCount(0);
      await expect(sheet.getByRole('link', { name: 'Backtest' })).toHaveCount(0);
    }

    // Escape closes the sheet
    await page.keyboard.press('Escape');
    await expect(sheet).not.toBeVisible();
  });

  test('Control+K opens the coin palette and Escape closes it', async ({ page }) => {
    await page.goto('/market');
    await expect(page.getByRole('heading', { name: 'Market' })).toBeVisible({ timeout: 15000 });

    await page.keyboard.press('Control+k');
    const palette = page.getByRole('dialog', { name: 'Search coins' });
    await expect(palette).toBeVisible();

    await page.keyboard.press('Escape');
    await expect(palette).not.toBeVisible();
  });
});
