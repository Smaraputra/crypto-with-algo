import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import { requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { buildView, ViewParamError, type LiveData } from '@/lib/trader/web/views';
import { TraderLiveScreen } from '@/components/trader-v2';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Live follower | Trader | CryptoWithAlgo' };

export default async function LivePage() {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/dashboard');

  await connectDB();

  let data: LiveData;
  try {
    data = (await buildView('live', new URLSearchParams())) as LiveData;
  } catch (err) {
    if (err instanceof ViewParamError) {
      notFound();
    }
    throw err;
  }

  return <TraderLiveScreen initialData={data} />;
}
