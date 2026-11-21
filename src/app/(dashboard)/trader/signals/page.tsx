import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import { requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { buildView, ViewParamError, type SignalsData } from '@/lib/trader/web/views';
import { TraderSignalsScreen } from '@/components/trader-v2';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Signals | Trader | CryptoWithAlgo' };

export default async function SignalsPage() {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/dashboard');

  await connectDB();

  let data: SignalsData;
  try {
    data = (await buildView('signals', new URLSearchParams())) as SignalsData;
  } catch (err) {
    if (err instanceof ViewParamError) {
      notFound();
    }
    throw err;
  }

  return <TraderSignalsScreen initialData={data} />;
}
