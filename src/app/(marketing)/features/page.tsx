import type { Metadata } from 'next';
import { FeaturesPage } from '@/components/marketing-v2';

export const metadata: Metadata = {
  title: 'Features | CryptoWithAlgo',
  description:
    'Live market tracking, an open research lab, portfolio tracking, price alerts, and notes.',
};

export default function MarketingFeaturesPage() {
  return <FeaturesPage />;
}
