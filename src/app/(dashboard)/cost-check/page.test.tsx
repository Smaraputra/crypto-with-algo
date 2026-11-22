import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import CostCheckPage, { metadata } from './page';

const mockRedirect = vi.hoisted(() =>
  vi.fn((url: string) => {
    throw new Error(`NEXT_REDIRECT:${url}`);
  })
);
vi.mock('next/navigation', () => ({ redirect: mockRedirect }));

const mockAuth = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth', () => ({ auth: () => mockAuth() }));

vi.mock('@/components/cost-check-v2/CostCheckClient', () => ({
  CostCheckClient: () => <div data-testid="cost-check-client">CostCheckClient</div>,
}));

describe('CostCheckPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('declares the page metadata title', () => {
    expect(metadata.title).toBe('Cost Check | CryptoWithAlgo');
  });

  it('redirects a signed-in non-admin to /market without rendering', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });

    await expect(CostCheckPage()).rejects.toThrow('NEXT_REDIRECT:/market');
    expect(mockRedirect).toHaveBeenCalledWith('/market');
  });

  it('redirects when no session exists', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue(null);

    await expect(CostCheckPage()).rejects.toThrow('NEXT_REDIRECT:/market');
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(CostCheckPage()).rejects.toThrow('NEXT_REDIRECT:/market');
  });

  it('renders CostCheckClient for the admin', async () => {
    process.env.ADMIN_EMAIL = 'admin@example.com';
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    render(await CostCheckPage());
    expect(screen.getByTestId('cost-check-client')).toBeInTheDocument();
    expect(mockRedirect).not.toHaveBeenCalled();
  });
});
