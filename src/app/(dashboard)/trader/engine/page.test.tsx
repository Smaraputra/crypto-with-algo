import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';
import { ViewParamError } from '@/lib/trader/web/views';

const mockRedirect = vi.hoisted(() =>
  vi.fn((url: string) => {
    throw new Error(`NEXT_REDIRECT:${url}`);
  })
);
const mockNotFound = vi.hoisted(() =>
  vi.fn(() => {
    throw new Error('NEXT_NOT_FOUND');
  })
);
vi.mock('next/navigation', () => ({
  redirect: mockRedirect,
  notFound: mockNotFound,
}));

const mockAuth = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth', () => ({ auth: () => mockAuth() }));

const mockConnectDB = vi.hoisted(() => vi.fn());
vi.mock('@/lib/mongodb', () => ({ default: mockConnectDB, connectDB: mockConnectDB }));

const mockBuildView = vi.hoisted(() => vi.fn());
vi.mock('@/lib/trader/web/views', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/trader/web/views')>();
  return {
    ...actual,
    buildView: mockBuildView,
  };
});

vi.mock('@/components/trader-v2', () => ({
  TraderEngineScreen: () => <div data-testid="trader-engine-screen" />,
}));

import EnginePage from './page';

describe('/trader/engine page', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('redirects non-admin to /dashboard and does not call buildView', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });

    await expect(
      EnginePage({ searchParams: Promise.resolve({}) })
    ).rejects.toThrow('NEXT_REDIRECT:/dashboard');

    expect(mockRedirect).toHaveBeenCalledWith('/dashboard');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    delete process.env.ADMIN_EMAIL;
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(
      EnginePage({ searchParams: Promise.resolve({}) })
    ).rejects.toThrow('NEXT_REDIRECT:/dashboard');

    expect(mockRedirect).toHaveBeenCalledWith('/dashboard');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('calls buildView with engine and kind searchParam', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockResolvedValue({
      nowMs: 1000,
      engineVersion: 7,
      changes: [],
      starts: [],
      audit: [],
    });

    const result = await EnginePage({
      searchParams: Promise.resolve({ kind: 'order_filled' }),
    });

    expect(mockRedirect).not.toHaveBeenCalled();
    expect(mockBuildView).toHaveBeenCalledWith('engine', expect.any(URLSearchParams));
    const searchParamsArg = mockBuildView.mock.calls[0][1] as URLSearchParams;
    expect(searchParamsArg.get('kind')).toBe('order_filled');
    expect(result).toBeTruthy();
  });

  it('calls notFound when buildView throws ViewParamError', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockRejectedValue(new ViewParamError('kind is malformed'));

    await expect(
      EnginePage({
        searchParams: Promise.resolve({ kind: 'invalid@kind!' }),
      })
    ).rejects.toThrow('NEXT_NOT_FOUND');

    expect(mockNotFound).toHaveBeenCalled();
  });
});
