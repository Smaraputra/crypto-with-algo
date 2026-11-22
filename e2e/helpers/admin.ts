import type { APIRequestContext } from '@playwright/test';

export const ADMIN_ONLY = 'requires ADMIN_EMAIL to match the E2E test user';

/**
 * True when the E2E user is the admin: an admin-only API answers 401 for any
 * other signed-in user, so any other status (200, 400 on missing params, or
 * 500 when ADMIN_EMAIL is unset) means the admin branch is reachable.
 */
export async function isAdminUser(request: APIRequestContext): Promise<boolean> {
  const probe = await request.get('/api/signals/latest?symbol=BTCUSDT');
  return probe.status() !== 401;
}
