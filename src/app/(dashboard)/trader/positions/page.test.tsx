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
  TraderScreenSkeleton: () => <div data-testid="trader-screen-skeleton" />,
}));

import PositionsPage from './page';
import { PositionsSection } from '../_sections';

describe('/trader/positions page', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('redirects non-admin to /market and does not call buildView', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });

    await expect(
      PositionsPage({ searchParams: Promise.resolve({}) })
    ).rejects.toThrow('NEXT_REDIRECT:/market');

    expect(mockRedirect).toHaveBeenCalledWith('/market');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    delete process.env.ADMIN_EMAIL;
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(
      PositionsPage({ searchParams: Promise.resolve({}) })
    ).rejects.toThrow('NEXT_REDIRECT:/market');

    expect(mockRedirect).toHaveBeenCalledWith('/market');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('does not redirect admin and streams the section without calling buildView itself', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    const result = await PositionsPage({
      searchParams: Promise.resolve({
        book: 'control',
        status: 'open',
        symbol: 'BTCUSDT',
        version: '1',
      }),
    });

    expect(mockRedirect).not.toHaveBeenCalled();
    expect(mockBuildView).not.toHaveBeenCalled();
    expect(result).toBeTruthy();
  });

  it('calls notFound on a bad status, book, version or page before any build', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    for (const sp of [
      { status: 'invalid' },
      { book: 'nope' },
      { version: '999' },
      { page: '0' },
      { page: 'x' },
    ]) {
      await expect(PositionsPage({ searchParams: Promise.resolve(sp) })).rejects.toThrow('NEXT_NOT_FOUND');
    }

    expect(mockNotFound).toHaveBeenCalledTimes(5);
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('the positions section calls buildView with positions and the search params', async () => {
    mockBuildView.mockResolvedValue({ selection: { version: 1 }, open: [], closed: [], page: 1 });

    const result = await PositionsSection({ book: 'control', status: 'open', symbol: 'BTCUSDT', version: '1', page: '2' });

    expect(mockConnectDB).toHaveBeenCalled();
    expect(mockBuildView).toHaveBeenCalledWith('positions', expect.any(URLSearchParams));
    const params = mockBuildView.mock.calls[0][1] as URLSearchParams;
    expect(params.get('book')).toBe('control');
    expect(params.get('status')).toBe('open');
    expect(params.get('symbol')).toBe('BTCUSDT');
    expect(params.get('version')).toBe('1');
    expect(params.get('page')).toBe('2');
    expect(result).toBeTruthy();
  });

  it('without a version in the URL the screen gets the version the server used, so the server data is reused', async () => {
    mockBuildView.mockResolvedValue({ selection: { version: 7 }, open: [], closed: [], page: 1 });

    const result = (await PositionsSection({ book: '', status: '', symbol: '', version: '', page: '' })) as React.ReactElement<{
      initialFilters: { book: string; status: string; symbol: string; version: string; page: string };
    }>;

    expect((mockBuildView.mock.calls[0][1] as URLSearchParams).get('version')).toBeNull();
    expect(result.props.initialFilters).toEqual({ book: '', status: '', symbol: '', version: '7', page: '1' });
  });

  it('the positions section calls notFound when buildView throws ViewParamError', async () => {
    mockBuildView.mockRejectedValue(new ViewParamError('status must be open or closed'));

    await expect(
      PositionsSection({ book: '', status: 'invalid', symbol: '', version: '', page: '' })
    ).rejects.toThrow('NEXT_NOT_FOUND');

    expect(mockNotFound).toHaveBeenCalledTimes(1);
  });
});
