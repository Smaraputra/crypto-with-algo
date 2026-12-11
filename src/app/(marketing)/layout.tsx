import React from 'react';
import { MarketingNav, MarketingFooter } from '@/components/marketing-v2';
import { SessionScope } from '@/components/auth-v2/SessionScope';

export default function MarketingLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <SessionScope>
      <div className="flex min-h-screen flex-col bg-background text-foreground">
        <MarketingNav />
        <main id="main-content" className="flex-1">
          {children}
        </main>
        <MarketingFooter />
      </div>
    </SessionScope>
  );
}
