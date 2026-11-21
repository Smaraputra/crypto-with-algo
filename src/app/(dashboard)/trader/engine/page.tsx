import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import { requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { buildView, ViewParamError, type EngineData } from '@/lib/trader/web/views';
import { TraderEngineScreen } from '@/components/trader-v2';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Engine | Trader | CryptoWithAlgo' };

export interface EnginePageProps {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

function firstParam(val: string | string[] | undefined): string {
  if (Array.isArray(val)) return val[0] ?? '';
  return val ?? '';
}

export default async function EnginePage(props: EnginePageProps) {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/dashboard');

  const sp = await props.searchParams;
  const kind = firstParam(sp.kind);

  const params = new URLSearchParams();
  if (kind) params.set('kind', kind);

  await connectDB();

  let data: EngineData;
  try {
    data = (await buildView('engine', params)) as EngineData;
  } catch (err) {
    if (err instanceof ViewParamError) {
      notFound();
    }
    throw err;
  }

  return <TraderEngineScreen initialData={data} initialKind={kind} />;
}
