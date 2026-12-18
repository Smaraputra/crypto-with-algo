import type { Metadata } from 'next';
import { redirect } from 'next/navigation';
import { LabRecord } from '@/components/lab';
import { requireAdmin } from '@/lib/admin-auth';

export const metadata: Metadata = {
  title: 'The lab record | CryptoWithAlgo',
};

// The guard sits in the page, not only in the layout: Next does not render a
// layout the client says it already holds, so a layout check can be skipped.
export default async function LabPage() {
  const admin = await requireAdmin();
  if (!admin.ok) {
    redirect('/market');
  }
  return <LabRecord />;
}
