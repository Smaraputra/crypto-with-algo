import type { Metadata } from 'next';
import { Suspense } from 'react';
import { ResearchHub } from '@/components/signals-hub';

export const metadata: Metadata = {
  title: 'Research | CryptoWithAlgo',
};

export default function SignalsPage() {
  return (
    <Suspense>
      <ResearchHub />
    </Suspense>
  );
}
