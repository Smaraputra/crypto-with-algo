import { auth } from '@/lib/auth';
import { MarketingFooter, MarketingNav } from '@/components/marketing-v2';
import { SessionScope } from '@/components/auth-v2/SessionScope';
import { AppFrame } from '@/components/shell/AppFrame';

/**
 * Pages anyone may read at the same address: a signed-in user keeps the app
 * navigation, everyone else gets the public site around them. The session only
 * picks the frame here, it guards nothing.
 */
export default async function OpenLayout({ children }: { children: React.ReactNode }) {
  const session = await auth();

  return (
    <SessionScope session={session}>
      {session?.user?.tosAccepted ? (
        <AppFrame>{children}</AppFrame>
      ) : (
        <div className="flex min-h-screen flex-col bg-background text-foreground">
          <MarketingNav />
          <main id="main-content" className="mx-auto w-full max-w-6xl flex-1 px-4 py-10 sm:px-6 sm:py-12">
            {children}
          </main>
          <MarketingFooter />
        </div>
      )}
    </SessionScope>
  );
}
