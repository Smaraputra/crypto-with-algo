'use client';

import { useQuery } from '@tanstack/react-query';

import { fetchJson } from '@/lib/fetch-json';
import type { PublicLabRecord } from '@/lib/signals/lab/public-record';

export function usePublicLabRecord() {
  return useQuery<PublicLabRecord>({
    queryKey: ['public', 'lab-record'],
    queryFn: () => fetchJson('/api/public/lab-record'),
    staleTime: 5 * 60_000,
    refetchInterval: 5 * 60_000,
  });
}
