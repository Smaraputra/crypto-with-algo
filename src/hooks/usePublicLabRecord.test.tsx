import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

import { usePublicLabRecord } from './usePublicLabRecord';

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe('usePublicLabRecord', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('reads the open route only', async () => {
    const record = { hypotheses: [], rejectedRule: null };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(record)));
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => usePublicLabRecord(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual(record);
    expect(fetchMock.mock.calls.map((call) => String((call as unknown[])[0]))).toEqual(['/api/public/lab-record']);
  });
});
