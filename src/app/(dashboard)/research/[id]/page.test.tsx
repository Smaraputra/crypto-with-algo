import React from 'react';
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import ResearchDetailPage, { generateMetadata, generateStaticParams } from './page';
import { RESEARCH_CATALOG } from '@/content/research/catalog';

const mockNotFound = vi.hoisted(() => vi.fn());
const mockRedirect = vi.hoisted(() =>
  vi.fn((url: string) => {
    throw new Error(`NEXT_REDIRECT:${url}`);
  })
);
vi.mock('next/navigation', () => ({
  notFound: () => {
    mockNotFound();
    return null;
  },
  redirect: mockRedirect,
}));

const mockAuth = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth', () => ({ auth: () => mockAuth() }));

vi.mock('@/components/signals-hub', () => ({
  ResearchDetail: ({ entry }: { entry: { name: string } }) => (
    <div data-testid="mock-research-detail">
      <h1>{entry.name}</h1>
    </div>
  ),
}));

function asAdmin() {
  process.env.ADMIN_EMAIL = 'admin@example.com';
  mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });
}

function asNonAdmin() {
  process.env.ADMIN_EMAIL = 'admin@example.com';
  mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });
}

describe('ResearchDetailPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('renders entry name for a known id', async () => {
    asAdmin();
    const knownEntry = RESEARCH_CATALOG[0];
    const pageJsx = await ResearchDetailPage({
      params: Promise.resolve({ id: knownEntry.id }),
    });

    render(pageJsx);

    expect(screen.getByTestId('mock-research-detail')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: knownEntry.name })).toBeInTheDocument();
    expect(mockNotFound).not.toHaveBeenCalled();
    expect(mockRedirect).not.toHaveBeenCalled();
  });

  it('calls notFound for an unknown id', async () => {
    asAdmin();
    await ResearchDetailPage({
      params: Promise.resolve({ id: 'does-not-exist' }),
    });

    expect(mockNotFound).toHaveBeenCalledTimes(1);
  });

  it('redirects a signed-in non-admin to /market before looking up the entry', async () => {
    asNonAdmin();
    const knownEntry = RESEARCH_CATALOG[0];

    await expect(
      ResearchDetailPage({ params: Promise.resolve({ id: knownEntry.id }) })
    ).rejects.toThrow('NEXT_REDIRECT:/market');
    expect(mockNotFound).not.toHaveBeenCalled();
  });

  it('redirects when ADMIN_EMAIL is unset', async () => {
    mockAuth.mockResolvedValue({ user: { email: 'admin@example.com' } });

    await expect(
      ResearchDetailPage({ params: Promise.resolve({ id: RESEARCH_CATALOG[0].id }) })
    ).rejects.toThrow('NEXT_REDIRECT:/market');
  });

  it('generateMetadata sets title to "{entry.name} | CryptoWithAlgo" for a known id', async () => {
    asAdmin();
    const knownEntry = RESEARCH_CATALOG[0];
    const meta = await generateMetadata({
      params: Promise.resolve({ id: knownEntry.id }),
    });

    expect(meta.title).toBe(`${knownEntry.name} | CryptoWithAlgo`);
  });

  it('generateMetadata sets fallback title for an unknown id', async () => {
    asAdmin();
    const meta = await generateMetadata({
      params: Promise.resolve({ id: 'does-not-exist' }),
    });

    expect(meta.title).toBe('Page not found | CryptoWithAlgo');
  });

  it('generateMetadata gives a non-admin the generic title, never the entry name', async () => {
    asNonAdmin();
    const meta = await generateMetadata({
      params: Promise.resolve({ id: RESEARCH_CATALOG[0].id }),
    });

    expect(meta.title).toBe('Research | CryptoWithAlgo');
  });

  it('generateStaticParams returns an array of all catalog ids', () => {
    const params = generateStaticParams();
    expect(params).toHaveLength(RESEARCH_CATALOG.length);
    expect(params).toEqual(RESEARCH_CATALOG.map((entry) => ({ id: entry.id })));
  });

  it('does not define score or record catalog entries to avoid static collision', () => {
    const ids = RESEARCH_CATALOG.map((entry) => entry.id);
    expect(ids).not.toContain('score');
    expect(ids).not.toContain('record');
  });
});
