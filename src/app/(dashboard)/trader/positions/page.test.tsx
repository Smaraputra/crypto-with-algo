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
  TraderPositionsScreen: () => <div data-testid="trader-positions-screen" />,
}));

import PositionsPage from './page';

describe('/trader/positions page', () => {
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
      PositionsPage({ searchParams: Promise.resolve({}) })
    ).rejects.toThrow('NEXT_REDIRECT:/dashboard');

    expect(mockRedirect).toHaveBeenCalledWith('/dashboard');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    delete process.env.ADMIN_EMAIL;
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(
      PositionsPage({ searchParams: Promise.resolve({}) })
    ).rejects.toThrow('NEXT_REDIRECT:/dashboard');

    expect(mockRedirect).toHaveBeenCalledWith('/dashboard');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('does not redirect admin and calls buildView with positions and searchParams', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockResolvedValue({ selection: { version: 1 }, open: [], closed: [] });

    const result = await PositionsPage({
      searchParams: Promise.resolve({
        book: 'control',
        status: 'open',
        symbol: 'BTCUSDT',
        version: '1',
      }),
    });

    expect(mockRedirect).not.toHaveBeenCalled();
    expect(mockBuildView).toHaveBeenCalledWith(
      'positions',
      expect.any(URLSearchParams)
    );
    const searchParamsArg = mockBuildView.mock.calls[0][1] as URLSearchParams;
    expect(searchParamsArg.get('book')).toBe('control');
    expect(searchParamsArg.get('status')).toBe('open');
    expect(searchParamsArg.get('symbol')).toBe('BTCUSDT');
    expect(searchParamsArg.get('version')).toBe('1');
    expect(result).toBeTruthy();
  });

  it('without a version in the URL it hands the screen the version the server used, so the server data is reused', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockResolvedValue({ selection: { version: 7 }, open: [], closed: [] });

    const result = (await PositionsPage({ searchParams: Promise.resolve({}) })) as React.ReactElement<{
      initialFilters: { book: string; status: string; symbol: string; version: string };
    }>;

    expect((mockBuildView.mock.calls[0][1] as URLSearchParams).get('version')).toBeNull();
    expect(result.props.initialFilters).toEqual({ book: '', status: '', symbol: '', version: '7' });
  });

  it('calls notFound when buildView throws ViewParamError', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockRejectedValue(new ViewParamError('status must be open or closed'));

    await expect(
      PositionsPage({
        searchParams: Promise.resolve({ status: 'invalid' }),
      })
    ).rejects.toThrow('NEXT_NOT_FOUND');

    expect(mockNotFound).toHaveBeenCalledTimes(1);
  });
});
