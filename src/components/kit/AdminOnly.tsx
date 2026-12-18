'use client';

import React from 'react';
import { useSession } from 'next-auth/react';

export interface AdminOnlyProps {
  children: React.ReactNode;
}

/**
 * Renders children only for the admin (session.user.isAdmin, a client hint;
 * the layouts and API guards are the enforcement). While the session loads
 * nothing renders, so admin-only chrome never flashes for a non-admin. Use
 * this to keep panels whose data comes from an admin-only API off the open
 * pages, and pair it with an `enabled` flag on hooks that fire inside
 * components that also render open content.
 */
export function AdminOnly({ children }: AdminOnlyProps) {
  const { data: session } = useSession();
  if (session?.user?.isAdmin !== true) {
    return null;
  }
  return children;
}
