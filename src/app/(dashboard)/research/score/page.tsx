import type { Metadata } from 'next';
import { redirect } from 'next/navigation';
import { ScorePage } from '@/components/score';
import { requireAdmin } from '@/lib/admin-auth';

export const metadata: Metadata = {
  title: 'Price score | CryptoWithAlgo',
};

// The guard sits in the page, not only in the layout: Next does not render a
// layout the client says it already holds, so a layout check can be skipped.
export default async function SignalsScorePage() {
  const admin = await requireAdmin();
  if (!admin.ok) {
    redirect('/market');
  }
  return <ScorePage />;
}
