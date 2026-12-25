import { render, screen } from '@testing-library/react';
import type { ComponentType } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { isAdminOnlyPage } from '@/lib/access/policy';
import { DocsPage } from './DocsPage';
import { FeaturesPage } from './FeaturesPage';
import { HomePage } from './HomePage';
import { HowItWorksPage } from './HowItWorksPage';

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: null, status: 'unauthenticated' }),
}));
vi.mock('./hero/HeroGlobe', () => ({ HeroGlobe: () => null }));
vi.mock('./LiveTicker', () => ({ LiveTicker: () => null }));
vi.mock('./LiveCandles', () => ({ LiveCandles: () => null }));
vi.mock('@/hooks/usePublicLabCounts', () => ({
  usePublicLabCounts: () => ({ data: undefined, isLoading: false, isError: true }),
}));

/**
 * The public pages may promise a visitor only what the access policy gives them.
 * Cost Check, the backtest and the journal are admin-only, so a page that names
 * one says whose it is.
 */
const PAGES: ReadonlyArray<[string, ComponentType]> = [
  ['HomePage', HomePage],
  ['FeaturesPage', FeaturesPage],
  ['HowItWorksPage', HowItWorksPage],
  ['DocsPage', DocsPage],
];

const PRIVATE_TOOLS: ReadonlyArray<{ path: string; name: RegExp }> = [
  { path: '/cost-check', name: /cost check|trading costs?|round-trip|slippage/i },
  { path: '/backtest', name: /backtest/i },
  { path: '/journal', name: /journal|mistake tag|tag mistakes|discipline/i },
];

describe.each(PAGES)('access claims on %s', (_name, Page) => {
  it.each(PRIVATE_TOOLS)('names $path only as private while it is admin-only', ({ path, name }) => {
    const { container } = render(<Page />);
    const text = container.textContent ?? '';
    expect(isAdminOnlyPage(path)).toBe(true);
    if (name.test(text)) {
      expect(text).toMatch(/owner's account only/i);
    }
  });

  it('links to the lab record and asks for no sign-in to read it', () => {
    const { container } = render(<Page />);
    const links = screen.getAllByRole('link').filter((a) => a.getAttribute('href') === '/research/record');
    expect(links.length).toBeGreaterThan(0);
    expect(isAdminOnlyPage('/research/record')).toBe(false);
    expect(container.textContent).not.toMatch(/after you sign in/i);
  });

  it('does not call every feature free to use', () => {
    const { container } = render(<Page />);
    expect(container.textContent).not.toMatch(/all features are free/i);
  });
});

describe('what the free account is said to include', () => {
  it('step 3 and 4 of How it works name no private tool', () => {
    const { container } = render(<HowItWorksPage />);
    expect(container.textContent).not.toMatch(/cost check|journal|backtest|price score/i);
  });
});
