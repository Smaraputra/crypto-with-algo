import { test, expect } from '@playwright/test';

test.describe('Navigation feedback', () => {
  test('top bar link shows a pending indicator while the next page loads', async ({ page }) => {
    // Production prefetches links in view, and a completed prefetch skips the link's pending state
    // (Next.js useLinkStatus). Block every prefetch of /journal and hold the real navigation's RSC
    // payload for 1.5 s, so the pending indicator is observable. Installed before the first load.
    await page.route('**/journal**', async (route) => {
      const headers = route.request().headers();
      if (headers['next-router-prefetch']) {
        await route.abort();
        return;
      }
      if (headers['rsc']) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
      await route.continue();
    });

    await page.goto('/dashboard');
    const nav = page.getByRole('navigation', { name: 'Desktop primary' });
    await expect(nav.getByRole('link', { name: 'Journal' })).toBeVisible({ timeout: 15000 });

    const link = nav.getByRole('link', { name: 'Journal' });
    const indicator = link.getByTestId('nav-pending-indicator');
    await expect(indicator).not.toHaveAttribute('data-pending', 'true');

    await link.click();
    await expect(indicator).toHaveAttribute('data-pending', 'true', { timeout: 1000 });

    await expect(page).toHaveURL(/\/journal$/, { timeout: 15000 });
    await expect(indicator).not.toHaveAttribute('data-pending', 'true', { timeout: 5000 });
  });
});
