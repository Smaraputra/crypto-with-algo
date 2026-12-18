'use client';

import { useQuery, type UseQueryResult } from '@tanstack/react-query';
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
  initialData?: T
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
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
    staleTime: 15_000,
  });
}
