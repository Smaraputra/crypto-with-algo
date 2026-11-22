import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import LabPage, { metadata } from './page';

const mockRedirect = vi.hoisted(() =>
  vi.fn((url: string) => {
    throw new Error(`NEXT_REDIRECT:${url}`);
  })
);
vi.mock('next/navigation', () => ({ redirect: mockRedirect }));

const mockAuth = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth', () => ({ auth: () => mockAuth() }));

vi.mock('@/components/lab', () => ({
  LabRecord: () => <div data-testid="lab-record-root">LabRecord</div>,
}));

describe('LabPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('declares the page metadata title', () => {
    expect(metadata.title).toBe('The lab record | CryptoWithAlgo');
  });

  it('redirects a signed-in non-admin to /market without rendering', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });

    await expect(LabPage()).rejects.toThrow('NEXT_REDIRECT:/market');
    expect(mockRedirect).toHaveBeenCalledWith('/market');
  });

  it('redirects when no session exists', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue(null);

    await expect(LabPage()).rejects.toThrow('NEXT_REDIRECT:/market');
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(LabPage()).rejects.toThrow('NEXT_REDIRECT:/market');
  });

  it('renders LabRecord for the admin', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    render(await LabPage());
    expect(screen.getByTestId('lab-record-root')).toBeInTheDocument();
    expect(mockRedirect).not.toHaveBeenCalled();
  });
});
