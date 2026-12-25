import { redirect } from 'next/navigation';
import { auth } from '@/lib/auth';
import { AppFrame } from '@/components/shell/AppFrame';
import { SessionScope } from '@/components/auth-v2/SessionScope';

export default async function DashboardLayout({ children }: { children: React.ReactNode }) {
  const session = await auth();

  if (session?.user && !session.user.tosAccepted) {
    redirect('/consent');
  }

  return (
    <SessionScope session={session}>
      <AppFrame>{children}</AppFrame>
    </SessionScope>
  );
}
