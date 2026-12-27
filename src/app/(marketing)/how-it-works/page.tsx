import type { Metadata } from 'next';
import { HowItWorksPage } from '@/components/marketing-v2';

export const metadata: Metadata = {
  title: 'How it works | CryptoWithAlgo',
  description:
    'Learn how to create an account, track coins, study their charts, and follow the open research lab.',
};

export default function MarketingHowItWorksPage() {
  return <HowItWorksPage />;
}
