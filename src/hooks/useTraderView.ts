'use client';

import { keepPreviousData, useQuery, type UseQueryResult } from '@tanstack/react-query';
import { fetchJson } from '@/lib/fetch-json';
import type { TraderView } from '@/lib/trader/web/views';

/**
 * Reads one read-only trader view and refreshes it every 30 s while the tab is visible. `initialData` is the
 * server-rendered copy: it counts as fresh from the moment of render, so the first refresh comes on the
 * interval, not on mount. Without it (another version selected), the view is fetched at once.
 */
export function useTraderView<T>(
  view: TraderView,
  params: Record<string, string>,
  initialData?: T,
  options?: { staleTime?: number; refetchInterval?: number }
): UseQueryResult<T> {
  return useQuery<T>({
    queryKey: ['traderView', view, params],
    queryFn: async () => {
      const search = new URLSearchParams(params).toString();
      const url = search ? `/api/trader-view/${view}?${search}` : `/api/trader-view/${view}`;
      const body = await fetchJson<{ data: T }>(url);
      return body.data;
    },
    initialData,
    // Server-rendered data stamps its update at the server's nowMs, so server and client print the same time.
    initialDataUpdatedAt:
      typeof (initialData as { nowMs?: unknown } | undefined)?.nowMs === 'number'
        ? (initialData as { nowMs?: unknown }).nowMs as number
        : undefined,
    // A parameter change (another version, another page) keeps the old rows up until the new data arrives.
    placeholderData: keepPreviousData,
    refetchInterval: options?.refetchInterval ?? 30_000,
    refetchIntervalInBackground: false,
    staleTime: options?.staleTime ?? 15_000,
  });
}
