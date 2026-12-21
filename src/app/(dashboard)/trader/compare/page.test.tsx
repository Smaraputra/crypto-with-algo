import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';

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
  TraderCompareScreen: () => <div data-testid="trader-compare-screen" />,
  TraderScreenSkeleton: () => <div data-testid="trader-screen-skeleton" />,
}));

import ComparePage from './page';
import { CompareSection } from '../_sections';

describe('/trader/compare page', () => {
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
      ComparePage({ searchParams: Promise.resolve({}) })
    ).rejects.toThrow('NEXT_REDIRECT:/market');

    expect(mockRedirect).toHaveBeenCalledWith('/market');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    delete process.env.ADMIN_EMAIL;
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(
      ComparePage({ searchParams: Promise.resolve({}) })
    ).rejects.toThrow('NEXT_REDIRECT:/market');

    expect(mockRedirect).toHaveBeenCalledWith('/market');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('does not redirect admin and streams the section without calling buildView itself', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    const result = await ComparePage({ searchParams: Promise.resolve({ version: '4' }) });

    expect(mockRedirect).not.toHaveBeenCalled();
    expect(mockBuildView).not.toHaveBeenCalled();
    expect(result).toBeTruthy();
  });

  it('treats empty and "all" as the current version (no 404), and calls notFound on a malformed version', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(ComparePage({ searchParams: Promise.resolve({}) })).resolves.toBeTruthy();
    await expect(ComparePage({ searchParams: Promise.resolve({ version: 'all' }) })).resolves.toBeTruthy();

    for (const sp of [{ version: 'x' }, { version: '0' }, { version: '999' }]) {
      await expect(ComparePage({ searchParams: Promise.resolve(sp) })).rejects.toThrow('NEXT_NOT_FOUND');
    }
    expect(mockNotFound).toHaveBeenCalledTimes(3);
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('the compare section calls buildView with versions and no params', async () => {
    mockBuildView.mockResolvedValue({ current: 9 });

    const result = await CompareSection({ version: null });

    expect(mockConnectDB).toHaveBeenCalled();
    expect(mockBuildView).toHaveBeenCalledWith('versions', expect.any(URLSearchParams));
    expect((mockBuildView.mock.calls[0][1] as URLSearchParams).toString()).toBe('');
    expect(result).toBeTruthy();
  });

  it('the section opens on the named version, or the current one when the URL gave none', async () => {
    mockBuildView.mockResolvedValue({ current: 9 });

    const named = (await CompareSection({ version: 4 })) as React.ReactElement<{ initialVersion: number }>;
    expect(named.props.initialVersion).toBe(4);

    const fallback = (await CompareSection({ version: null })) as React.ReactElement<{ initialVersion: number }>;
    expect(fallback.props.initialVersion).toBe(9);
  });
});
