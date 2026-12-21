import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import React, { Suspense } from 'react';
import { requireAdmin } from '@/lib/admin-auth';
import { parseVersion, ViewParamError } from '@/lib/trader/web/views';
import { TraderScreenSkeleton } from '@/components/trader-v2';
import { CompareSection } from '../_sections';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Compare | Trader | CryptoWithAlgo' };

export interface ComparePageProps {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

function firstParam(val: string | string[] | undefined): string {
  if (Array.isArray(val)) return val[0] ?? '';
  return val ?? '';
}

export default async function ComparePage(props: ComparePageProps) {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/market');

  const sp = await props.searchParams;
  const version = firstParam(sp.version);

  // 'all' is not offered on this page: empty and 'all' open on the current version; anything malformed is 404.
  let initialVersion: number | null = null;
  if (version !== '' && version !== 'all') {
    try {
      initialVersion = parseVersion(version) as number;
    } catch (err) {
      if (err instanceof ViewParamError) notFound();
      throw err;
    }
  }

  return (
    <Suspense fallback={<TraderScreenSkeleton title="Compare books" nav="compare" />}>
      <CompareSection version={initialVersion} />
    </Suspense>
  );
}
