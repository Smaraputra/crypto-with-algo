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

import BacktestLayout from './layout';

describe('/backtest layout', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('redirects a non-admin to /market', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });

    await expect(BacktestLayout({ children: <div /> })).rejects.toThrow(
      'NEXT_REDIRECT:/market'
    );
    expect(mockRedirect).toHaveBeenCalledWith('/market');
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    delete process.env.ADMIN_EMAIL;
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(BacktestLayout({ children: <div /> })).rejects.toThrow(
      'NEXT_REDIRECT:/market'
    );
    expect(mockRedirect).toHaveBeenCalledWith('/market');
  });

  it('renders children for the admin', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    const child = <div data-testid="child" />;
    const result = await BacktestLayout({ children: child });

    expect(mockRedirect).not.toHaveBeenCalled();
    expect(result).toBe(child);
  });
});
