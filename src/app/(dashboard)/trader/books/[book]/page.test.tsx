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
  TraderScreenSkeleton: () => <div data-testid="trader-screen-skeleton" />,
  bookTag: (book: string) => book,
}));

import BookPage, { generateMetadata } from './page';
import { BookSection } from '../../_sections';

describe('/trader/books/[book] page', () => {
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
      BookPage({
        params: Promise.resolve({ book: 'control' }),
        searchParams: Promise.resolve({}),
      })
    ).rejects.toThrow('NEXT_REDIRECT:/market');

    expect(mockRedirect).toHaveBeenCalledWith('/market');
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

  it('does not redirect admin and streams the section without calling buildView itself', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    const result = await BookPage({
      params: Promise.resolve({ book: 'control' }),
      searchParams: Promise.resolve({ version: '2', page: '2' }),
    });

    expect(mockRedirect).not.toHaveBeenCalled();
    expect(mockBuildView).not.toHaveBeenCalled();
    expect(result).toBeTruthy();
  });

  it('calls notFound on a bad version or page before any build', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(
      BookPage({
        params: Promise.resolve({ book: 'control' }),
        searchParams: Promise.resolve({ version: '999' }),
      })
    ).rejects.toThrow('NEXT_NOT_FOUND');
    await expect(
      BookPage({
        params: Promise.resolve({ book: 'control' }),
        searchParams: Promise.resolve({ page: '0' }),
      })
    ).rejects.toThrow('NEXT_NOT_FOUND');

    expect(mockNotFound).toHaveBeenCalledTimes(2);
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('the book section passes book, version and page to buildView', async () => {
    mockBuildView.mockResolvedValue({
      book: 'control',
      selection: { version: 2 },
      positions: [],
      counts: {},
    });

    const result = await BookSection({ book: 'control', version: '2', page: '2', rmin: '', rmax: '' });

    expect(mockConnectDB).toHaveBeenCalled();
    expect(mockBuildView).toHaveBeenCalledWith('book', expect.any(URLSearchParams));
    const params = mockBuildView.mock.calls[0][1] as URLSearchParams;
    expect(params.get('book')).toBe('control');
    expect(params.get('version')).toBe('2');
    expect(params.get('page')).toBe('2');
    expect(result).toBeTruthy();
  });

  it('calls notFound on a malformed rmin or rmax before any build', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(
      BookPage({
        params: Promise.resolve({ book: 't80d' }),
        searchParams: Promise.resolve({ rmin: 'abc' }),
      })
    ).rejects.toThrow('NEXT_NOT_FOUND');
    await expect(
      BookPage({
        params: Promise.resolve({ book: 't80d' }),
        searchParams: Promise.resolve({ rmax: 'Infinity' }),
      })
    ).rejects.toThrow('NEXT_NOT_FOUND');

    expect(mockNotFound).toHaveBeenCalledTimes(2);
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('the book section forwards rmin and rmax to buildView', async () => {
    mockBuildView.mockResolvedValue({
      book: 't80d',
      selection: { version: 8 },
      positions: [],
      counts: {},
    });

    await BookSection({ book: 't80d', version: '8', page: '', rmin: '-1', rmax: '2.5' });

    const params = mockBuildView.mock.calls[0][1] as URLSearchParams;
    expect(params.get('rmin')).toBe('-1');
    expect(params.get('rmax')).toBe('2.5');
  });

  it('the book section calls notFound when buildView throws ViewParamError', async () => {
    mockBuildView.mockRejectedValue(new ViewParamError('version must be 1 to 6 or all'));

    await expect(BookSection({ book: 'control', version: '999', page: '', rmin: '', rmax: '' })).rejects.toThrow('NEXT_NOT_FOUND');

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
