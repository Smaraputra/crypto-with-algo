'use client';

import { useEffect } from 'react';
import type { Session } from 'next-auth';
import { SessionProvider, getSession } from 'next-auth/react';

export interface SessionScopeProps {
  /**
   * The session the server already read for this request. With one, the provider starts as loaded and the
   * page does not wait for a session request. Without one (`undefined` or `null`) the provider asks the
   * session endpoint from the browser, as it always did: `null` is not passed on, because a server that found
   * no session behind an existing cookie must still let the endpoint clear that cookie.
   */
  session?: Session | null;
  children: React.ReactNode;
}

/**
 * The session cookie's expiry moves forward only when the browser asks the session endpoint, which a provider
 * that starts with a session does not do on a full page load. One request after mount keeps the expiry sliding. It waits for
 * nothing and changes no state, and other tabs are not told (nothing changed for them).
 */
function KeepSessionFresh() {
  useEffect(() => {
    void getSession({ broadcast: false }).catch(() => undefined);
  }, []);
  return null;
}

/**
 * The session provider of ONE route group. next-auth keeps the client session in a single module-level
 * object that every SessionProvider writes, so there must never be two of these mounted at once: each
 * route group layout renders exactly one, and the root layout renders none.
 */
export function SessionScope({ session, children }: SessionScopeProps) {
  return (
    <SessionProvider session={session ?? undefined}>
      {session ? <KeepSessionFresh /> : null}
      {children}
    </SessionProvider>
  );
}
