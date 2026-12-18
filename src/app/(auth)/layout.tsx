import React from 'react';
import type { Metadata } from 'next';
import { SessionScope } from '@/components/auth-v2/SessionScope';

export const metadata: Metadata = {
  robots: {
    index: false,
    follow: false,
  },
};

export default function AuthLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <SessionScope>
      <div className="min-h-screen bg-background text-foreground flex flex-col justify-center py-12 sm:px-6 lg:px-8">
        {children}
      </div>
    </SessionScope>
  );
}
