import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import JournalPage, { metadata } from './page';

const mockRedirect = vi.hoisted(() =>
  vi.fn((url: string) => {
    throw new Error(`NEXT_REDIRECT:${url}`);
  })
);
vi.mock('next/navigation', () => ({ redirect: mockRedirect }));

const mockAuth = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth', () => ({ auth: () => mockAuth() }));

vi.mock('@/components/journal-v2', () => ({
  JournalScreen: () => <div data-testid="journal-screen">Journal Screen Mock</div>,
}));

describe('JournalPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('has the correct metadata title', () => {
    expect(metadata.title).toBe('Journal | CryptoWithAlgo');
  });

  it('redirects a non-admin to /market', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });

    await expect(JournalPage()).rejects.toThrow('NEXT_REDIRECT:/market');
    expect(mockRedirect).toHaveBeenCalledWith('/market');
  });

  it('renders JournalScreen for the admin', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    render(await JournalPage());
    expect(screen.getByTestId('journal-screen')).toBeInTheDocument();
    expect(mockRedirect).not.toHaveBeenCalled();
  });
});
