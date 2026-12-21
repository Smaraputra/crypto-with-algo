import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import React, { Suspense } from 'react';
import { requireAdmin } from '@/lib/admin-auth';
import { parseBook, parsePage, parseVersion, ViewParamError } from '@/lib/trader/web/views';
import { TraderScreenSkeleton } from '@/components/trader-v2';
import { PositionsSection } from '../_sections';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Positions | Trader | CryptoWithAlgo' };

export interface PositionsPageProps {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

function firstParam(val: string | string[] | undefined): string {
  if (Array.isArray(val)) return val[0] ?? '';
  return val ?? '';
}

export default async function PositionsPage(props: PositionsPageProps) {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/market');

  const sp = await props.searchParams;
  const book = firstParam(sp.book);
  const status = firstParam(sp.status);
  const symbol = firstParam(sp.symbol);
  const version = firstParam(sp.version);
  const page = firstParam(sp.page);

  try {
    parseBook(book || null);
    if (status !== '' && status !== 'open' && status !== 'closed') throw new ViewParamError('status must be open or closed');
    parseVersion(version || null);
    parsePage(page || null);
  } catch (err) {
    if (err instanceof ViewParamError) notFound();
    throw err;
  }

  return (
    <Suspense fallback={<TraderScreenSkeleton title="Positions" nav="positions" />}>
      <PositionsSection book={book} status={status} symbol={symbol} version={version} page={page} />
    </Suspense>
  );
}
