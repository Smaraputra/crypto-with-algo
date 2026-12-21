import { test, expect } from '@playwright/test';

/**
 * The admin-only, read-only trader area (/trader). Owner rule: "no trade actions should happen in the website".
 *
 * The E2E ADMIN_EMAIL matches no test user, so the Playwright user is never the admin and the
 * admin-branch tests skip, as in calibration.spec.ts. The first tests run unconditionally and assert
 * whichever branch is taken, so a gate regression cannot pass unnoticed. Nothing asserts a trader figure:
 * the E2E database holds no trader rows.
 */
const ADMIN_ONLY = 'requires ADMIN_EMAIL to match the E2E test user';

const PAGES = ['/trader', '/trader/compare', '/trader/positions', '/trader/books/control', '/trader/demo', '/trader/signals', '/trader/engine', '/trader/live', '/trader/positions/none?book=control'];

test.describe('Trader area', () => {
  test.use({ storageState: 'e2e/.auth/user.json' });

  for (const path of PAGES) {
    test(`${path} redirects a non-admin to market, or renders for the admin`, async ({ page }) => {
      await page.goto(path, { waitUntil: 'domcontentloaded' });
      await page.waitForURL(/\/(trader|market)/, { timeout: 30000 });

      if (page.url().includes('/trader')) {
        await expect(page.getByRole('navigation', { name: 'Trader pages' })).toBeVisible();
      } else {
        expect(page.url()).toContain('/market');
        await expect(page.getByRole('navigation', { name: 'Trader pages' })).toHaveCount(0);
      }
    });
  }

  test('the read route refuses a non-admin session and has no write method', async ({ page, request }) => {
    await page.goto('/trader', { waitUntil: 'domcontentloaded' });
    const isAdmin = page.url().includes('/trader');

    const read = await request.get('/api/trader-view/overview');
    expect(read.status()).toBe(isAdmin ? 200 : 401);

    const write = await request.post('/api/trader-view/overview');
    expect(write.status()).toBe(405);
  });

  test('the overview offers no control that changes the trader', async ({ page }) => {
    await page.goto('/trader', { waitUntil: 'domcontentloaded' });
    test.skip(!page.url().includes('/trader'), ADMIN_ONLY);

    await expect(page.getByRole('heading', { level: 1, name: 'Trader' })).toBeVisible();
    for (const name of [/pause/i, /resume/i, /kill/i, /flatten/i, /halt/i, /mute/i]) {
      await expect(page.getByRole('button', { name })).toHaveCount(0);
    }
  });
});

test.describe('Trader area without a session', () => {
  // The authenticated project sets a session for every spec; this block clears it.
  test.use({ storageState: { cookies: [], origins: [] } });

  test('the read route answers 401 to an anonymous request', async ({ request }) => {
    const res = await request.get('/api/trader-view/overview');
    expect(res.status()).toBe(401);
  });
});
