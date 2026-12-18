import type { APIRequestContext } from '@playwright/test';

export const ADMIN_ONLY = 'requires ADMIN_EMAIL to match the E2E test user';

/**
 * True when the E2E user is the admin: an admin-only API answers 401 for any
 * other signed-in user. A 5xx answers neither way (the guard gives 500 when the
 * server has no ADMIN_EMAIL), so it fails the test with that reason.
 */
export async function isAdminUser(request: APIRequestContext): Promise<boolean> {
  const status = (await request.get('/api/signals/latest?symbol=BTCUSDT')).status();
  if (status >= 500) {
    throw new Error(
      `The admin probe answered ${status}. A server without ADMIN_EMAIL answers 500 on admin routes: set it to the test user, or to an address no user has.`
    );
  }
  return status !== 401;
}
