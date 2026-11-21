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
  TraderBookScreen: () => <div data-testid="trader-book-screen" />,
}));

import BookPage, { generateMetadata } from './page';

describe('/trader/books/[book] page', () => {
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
      BookPage({
        params: Promise.resolve({ book: 'control' }),
        searchParams: Promise.resolve({}),
      })
    ).rejects.toThrow('NEXT_REDIRECT:/dashboard');

    expect(mockRedirect).toHaveBeenCalledWith('/dashboard');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('calls notFound when book is not in TRADER_BOOKS (book=nope)', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(
      BookPage({
        params: Promise.resolve({ book: 'nope' }),
        searchParams: Promise.resolve({}),
      })
    ).rejects.toThrow('NEXT_NOT_FOUND');

    expect(mockNotFound).toHaveBeenCalledTimes(1);
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('does not redirect admin and passes book and version to buildView', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockResolvedValue({
      book: 'control',
      selection: { version: 2 },
      positions: [],
      counts: {},
    });

    const result = await BookPage({
      params: Promise.resolve({ book: 'control' }),
      searchParams: Promise.resolve({ version: '2' }),
    });

    expect(mockRedirect).not.toHaveBeenCalled();
    expect(mockBuildView).toHaveBeenCalledWith(
      'book',
      expect.any(URLSearchParams)
    );
    const searchParamsArg = mockBuildView.mock.calls[0][1] as URLSearchParams;
    expect(searchParamsArg.get('book')).toBe('control');
    expect(searchParamsArg.get('version')).toBe('2');
    expect(result).toBeTruthy();
  });

  it('calls notFound when buildView throws ViewParamError', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockRejectedValue(new ViewParamError('version must be 1 to 6 or all'));

    await expect(
      BookPage({
        params: Promise.resolve({ book: 'control' }),
        searchParams: Promise.resolve({ version: '999' }),
      })
    ).rejects.toThrow('NEXT_NOT_FOUND');

    expect(mockNotFound).toHaveBeenCalledTimes(1);
  });

  it('generateMetadata returns the book in title', async () => {
    const meta = await generateMetadata({
      params: Promise.resolve({ book: 'control' }),
      searchParams: Promise.resolve({}),
    });

    expect(meta.title).toBe('control | Trader | CryptoWithAlgo');
  });
});
