import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';

const mockRedirect = vi.hoisted(() =>
  vi.fn((url: string) => {
    throw new Error(`NEXT_REDIRECT:${url}`);
  })
);
vi.mock('next/navigation', () => ({ redirect: mockRedirect }));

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
  TraderOverviewScreen: () => <div data-testid="trader-overview-screen" />,
  TraderScreenSkeleton: () => <div data-testid="trader-screen-skeleton" />,
}));

import TraderPage from './page';
import { OverviewSection } from './_sections';

describe('/trader page', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('redirects non-admin to /market and does not call buildView', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });

    await expect(TraderPage()).rejects.toThrow('NEXT_REDIRECT:/market');

    expect(mockRedirect).toHaveBeenCalledWith('/market');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    delete process.env.ADMIN_EMAIL;
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(TraderPage()).rejects.toThrow('NEXT_REDIRECT:/market');

    expect(mockRedirect).toHaveBeenCalledWith('/market');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('does not redirect admin and streams the section without calling buildView itself', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    const result = await TraderPage();

    expect(mockRedirect).not.toHaveBeenCalled();
    // The view build runs in the Suspense'd section, not in the page that answers the redirect.
    expect(mockBuildView).not.toHaveBeenCalled();
    expect(result).toBeTruthy();
  });

  it('the overview section calls buildView with overview', async () => {
    mockBuildView.mockResolvedValue({ selection: { version: 1 } });

    const result = await OverviewSection();

    expect(mockConnectDB).toHaveBeenCalled();
    expect(mockBuildView).toHaveBeenCalledWith('overview', expect.any(URLSearchParams));
    expect(result).toBeTruthy();
  });
});
