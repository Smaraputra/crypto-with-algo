import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';

const mockRedirect = vi.hoisted(() => vi.fn((url: string) => { throw new Error(`NEXT_REDIRECT:${url}`); }));
const mockNotFound = vi.hoisted(() => vi.fn(() => { throw new Error('NEXT_NOT_FOUND'); }));
vi.mock('next/navigation', () => ({ redirect: mockRedirect, notFound: mockNotFound }));
const mockAuth = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth', () => ({ auth: () => mockAuth() }));
const mockConnectDB = vi.hoisted(() => vi.fn());
vi.mock('@/lib/mongodb', () => ({ connectDB: mockConnectDB }));
const mockBuildView = vi.hoisted(() => vi.fn());
vi.mock('@/lib/trader/web/views', async (importOriginal) => ({ ...(await importOriginal<typeof import('@/lib/trader/web/views')>()), buildView: mockBuildView }));
vi.mock('@/components/trader-v2', () => ({ TraderTrailScreen: () => <div data-testid="trail" /> }));
// The follower panel itself is covered by TraderTrailScreen.test.tsx; here the page only has to hand the screen what the view built.

import TrailPage from './page';

const call = (positionId: string, book?: string) =>
  TrailPage({ params: Promise.resolve({ positionId }), searchParams: Promise.resolve(book === undefined ? {} : { book }) });

describe('/trader/positions/[positionId] page', () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(() => { delete process.env.ADMIN_EMAIL; });

  it('redirects a non-admin and reads nothing', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });
    await expect(call('pos-1', 'control')).rejects.toThrow('NEXT_REDIRECT:/market');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('a missing or unknown book is not found', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    await expect(call('pos-1')).rejects.toThrow('NEXT_NOT_FOUND');
    await expect(call('pos-1', 'nope')).rejects.toThrow('NEXT_NOT_FOUND');
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('the admin gets the trail view of that position and book', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    mockBuildView.mockResolvedValue({ position: null, orders: [] });
    const out = (await call('pos-1', 'control')) as React.ReactElement;
    expect(out).toBeTruthy();
    const [view, params] = mockBuildView.mock.calls[0];
    expect(view).toBe('trail');
    expect((params as URLSearchParams).get('positionId')).toBe('pos-1');
    expect((params as URLSearchParams).get('book')).toBe('control');
  });

  it('hands the screen the follower rows of the trail view unchanged, and an empty list when not followed', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
    const followed = { position: null, orders: [], follower: [{ venue: 'demo', trade: { tradeId: 'pos-1' }, figures: { leverage: 23 } }] };
    mockBuildView.mockResolvedValueOnce(followed);
    const out = (await call('pos-1', 't80x')) as React.ReactElement<{ initialData: typeof followed }>;
    expect(out.props.initialData.follower).toEqual(followed.follower);

    mockBuildView.mockResolvedValueOnce({ position: null, orders: [], follower: [] });
    const none = (await call('pos-2', 'control')) as React.ReactElement<{ initialData: { follower: unknown[] } }>;
    expect(none.props.initialData.follower).toEqual([]);
  });
});
