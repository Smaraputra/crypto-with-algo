import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import { RESEARCH_CATALOG } from '@/content/research/catalog';
import { ResearchDetail } from '@/components/signals-hub';
import { requireAdmin } from '@/lib/admin-auth';

interface PageProps {
  params: Promise<{ id: string }> | { id: string };
}

export async function generateMetadata({ params }: PageProps): Promise<Metadata> {
  // A non-admin gets the generic title, so the entry name never reaches them.
  const admin = await requireAdmin();
  if (!admin.ok) {
    return {
      title: 'Research | CryptoWithAlgo',
    };
  }
  const resolvedParams = await params;
  const entry = RESEARCH_CATALOG.find((e) => e.id === resolvedParams.id);
  if (!entry) {
    return {
      title: 'Page not found | CryptoWithAlgo',
    };
  }
  return {
    title: `${entry.name} | CryptoWithAlgo`,
  };
}

export function generateStaticParams(): Array<{ id: string }> {
  return RESEARCH_CATALOG.map((entry) => ({ id: entry.id }));
}

// The guard sits in the page, not only in the layout: Next does not render a
// layout the client says it already holds, so a layout check can be skipped.
export default async function ResearchDetailPage({ params }: PageProps) {
  const admin = await requireAdmin();
  if (!admin.ok) {
    redirect('/market');
  }
  const resolvedParams = await params;
  const entry = RESEARCH_CATALOG.find((e) => e.id === resolvedParams.id);
  if (!entry) {
    notFound();
  }
  return <ResearchDetail entry={entry} />;
}
