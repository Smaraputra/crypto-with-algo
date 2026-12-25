import React from 'react';
import { AppShell } from './AppShell';

/** The signed-in page frame: skip link, app navigation and the main landmark. */
export function AppFrame({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-background text-foreground">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:rounded-md focus:bg-primary focus:px-4 focus:py-2 focus:text-primary-foreground"
      >
        Skip to content
      </a>
      <AppShell />
      <main
        id="main-content"
        tabIndex={-1}
        className="mx-auto w-full max-w-[1240px] px-4 sm:px-6 pb-28 lg:pb-12 pt-6 outline-none"
      >
        {children}
      </main>
    </div>
  );
}
