import type { Metadata } from 'next';
import { redirect } from 'next/navigation';
import React, { Suspense } from 'react';
import { requireAdmin } from '@/lib/admin-auth';
import { TraderScreenSkeleton } from '@/components/trader-v2';
import { OverviewSection } from './_sections';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Trader | CryptoWithAlgo' };

export default async function TraderPage() {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/market');
  return (
    <Suspense
      fallback={
        <TraderScreenSkeleton
          title="Trader"
          description="Paper books, the demo follower, the signal notifier and the live follower. Read only: nothing on these pages changes the trader."
          nav="overview"
        />
      }
    >
      <OverviewSection />
    </Suspense>
  );
}
