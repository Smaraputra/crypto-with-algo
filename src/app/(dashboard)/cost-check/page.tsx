import type { Metadata } from 'next';
import { redirect } from 'next/navigation';
import { CostCheckClient } from '@/components/cost-check-v2/CostCheckClient';
import { requireAdmin } from '@/lib/admin-auth';

export const metadata: Metadata = {
  title: 'Cost Check | CryptoWithAlgo',
};

// The guard sits in the page, not only in the layout: Next does not render a
// layout the client says it already holds, so a layout check can be skipped.
export default async function CostCheckPage() {
  const admin = await requireAdmin();
  if (!admin.ok) {
    redirect('/market');
  }
  return <CostCheckClient />;
}
