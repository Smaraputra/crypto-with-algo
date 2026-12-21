import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useTraderView } from './useTraderView';

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return React.createElement(QueryClientProvider, { client: queryClient }, children);
  };
}

describe('useTraderView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('returns initialData first', () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ data: { message: 'fresh' } }), { status: 200 })
      )
    );

    const initial = { message: 'initial' };
    const { result } = renderHook(
      () => useTraderView('overview', { version: '7' }, initial),
      { wrapper: createWrapper() }
    );

    expect(result.current.data).toEqual(initial);
  });

  it('calls /api/trader-view/overview?version=7 with method GET (no method or GET) and unwraps data', async () => {
    const fetched = { value: 42 };
    vi.spyOn(globalThis, 'fetch').mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ data: fetched }), { status: 200 })
      )
    );

    // No initial data (another version selected): the view is fetched at once.
    const { result } = renderHook(
      () => useTraderView<{ value: number }>('overview', { version: '7' }),
      { wrapper: createWrapper() }
    );

    await waitFor(() => expect(result.current.data).toEqual(fetched));

    expect(vi.mocked(globalThis.fetch)).toHaveBeenCalled();
    const [url, init] = vi.mocked(globalThis.fetch).mock.calls[0];
    expect(url).toBe('/api/trader-view/overview?version=7');
    const method = init?.method ? String(init.method).toUpperCase() : 'GET';
    expect(method).toBe('GET');
  });

  it('server-rendered initial data is fresh: no fetch on mount, the first refresh after 30 000 ms, the next 30 000 ms later', async () => {
    vi.useFakeTimers();

    vi.spyOn(globalThis, 'fetch').mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ data: { count: 1 } }), { status: 200 })
      )
    );

    renderHook(() => useTraderView('overview', { version: '7' }, { count: 0 }), { wrapper: createWrapper() });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(vi.mocked(globalThis.fetch)).toHaveBeenCalledTimes(0);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(vi.mocked(globalThis.fetch)).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(vi.mocked(globalThis.fetch)).toHaveBeenCalledTimes(2);
  });

  it('options override the defaults: a custom refetchInterval refreshes on it, not on 30 s', async () => {
    vi.useFakeTimers();

    vi.spyOn(globalThis, 'fetch').mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ data: { count: 1 } }), { status: 200 })
      )
    );

    renderHook(
      () => useTraderView('versions', {}, { count: 0 }, { staleTime: 60_000, refetchInterval: 300_000 }),
      { wrapper: createWrapper() }
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(vi.mocked(globalThis.fetch)).toHaveBeenCalledTimes(0);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(270_000);
    });
    expect(vi.mocked(globalThis.fetch)).toHaveBeenCalledTimes(1);
  });

  it('stamps server-rendered data at its nowMs, so server and client print the same update time', () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(() =>
      Promise.resolve(
        new Response(JSON.stringify({ data: { nowMs: 1700000060000 } }), { status: 200 })
      )
    );

    const { result } = renderHook(
      () => useTraderView('overview', { version: '7' }, { nowMs: 1700000000000 }),
      { wrapper: createWrapper() }
    );

    expect(result.current.dataUpdatedAt).toBe(1700000000000);
  });
});
