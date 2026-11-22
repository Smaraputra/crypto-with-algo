import { NextResponse } from 'next/server';

import { adminAuthError, adminAuthStatus, requireAdmin } from '@/lib/admin-auth';

/**
 * First line of every handler under the admin-only API prefixes
 * (ADMIN_API_PREFIXES in ./policy): resolves to a response to return, or null
 * when the caller is the admin and the handler may continue.
 *
 *     const denied = await adminApiGuard();
 *     if (denied) return denied;
 *
 * Keeps the requireAdmin convention: 500 when ADMIN_EMAIL is not configured,
 * 401 for anyone else. Handlers that still need the session (user id for
 * scoping or rate limits) call auth() themselves afterwards.
 */
export async function adminApiGuard(): Promise<NextResponse | null> {
  const result = await requireAdmin();
  if (result.ok) {
    return null;
  }
  return NextResponse.json(adminAuthError(result), { status: adminAuthStatus(result) });
}
