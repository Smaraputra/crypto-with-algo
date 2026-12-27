import type { Metadata } from 'next';
import { LabRecord } from '@/components/lab';

export const metadata: Metadata = {
  title: 'The lab record | CryptoWithAlgo',
  description:
    'Every trading idea the lab is testing on live prices, with its evidence so far, and the ones that failed.',
};

export default function LabRecordPage() {
  return <LabRecord />;
}
