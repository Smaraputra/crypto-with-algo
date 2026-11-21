import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';

const mockRedirect = vi.hoisted(() =>
  vi.fn((url: string) => {
    throw new Error(`NEXT_REDIRECT:${url}`);
  })
);
vi.mock('next/navigation', () => ({
  redirect: mockRedirect,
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
  TraderSignalsScreen: () => <div data-testid="trader-signals-screen" />,
}));

import SignalsPage from './page';

describe('/trader/signals page', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('redirects non-admin to /dashboard and does not call buildView', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });

    await expect(SignalsPage()).rejects.toThrow('NEXT_REDIRECT:/dashboard');

    expect(mockRedirect).toHaveBeenCalledWith('/dashboard');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    delete process.env.ADMIN_EMAIL;
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(SignalsPage()).rejects.toThrow('NEXT_REDIRECT:/dashboard');

    expect(mockRedirect).toHaveBeenCalledWith('/dashboard');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('does not redirect admin and calls buildView with signals', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockResolvedValue({ nowMs: 1000, state: {}, posts: {}, records: [], signals: [] });

    const result = await SignalsPage();

    expect(mockRedirect).not.toHaveBeenCalled();
    expect(mockBuildView).toHaveBeenCalledWith('signals', expect.any(URLSearchParams));
    expect(result).toBeTruthy();
  });
});
