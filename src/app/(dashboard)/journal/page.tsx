import type { Metadata } from 'next';
import { redirect } from 'next/navigation';
import { Suspense } from 'react';
import { JournalScreen } from '@/components/journal-v2';
import { requireAdmin } from '@/lib/admin-auth';

export const metadata: Metadata = {
  title: 'Journal | CryptoWithAlgo',
};

export default async function JournalPage() {
  const admin = await requireAdmin();
  if (!admin.ok) {
    redirect('/market');
  }
  return (
    <Suspense fallback={null}>
      <JournalScreen />
    </Suspense>
  );
}
