import type { Metadata } from 'next';
import { notFound } from 'next/navigation';
import { CoinStudy } from '@/components/coin';

export const metadata: Metadata = {
  title: 'Coin study | CryptoWithAlgo',
};

const SYMBOL_PATTERN = /^[A-Z0-9]{2,20}USDT$/;

export interface CoinPageProps {
  params: Promise<{ symbol: string }>;
}

export default async function CoinPage({ params }: CoinPageProps) {
  const { symbol } = await params;

  if (!SYMBOL_PATTERN.test(symbol)) {
    notFound();
  }

  return <CoinStudy symbol={symbol} />;
}
