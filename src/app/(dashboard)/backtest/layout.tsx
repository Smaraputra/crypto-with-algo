import { redirect } from 'next/navigation';

import { requireAdmin } from '@/lib/admin-auth';

export default async function BacktestLayout({ children }: { children: React.ReactNode }) {
  const admin = await requireAdmin();
  if (!admin.ok) {
    redirect('/market');
  }
  return children;
}
