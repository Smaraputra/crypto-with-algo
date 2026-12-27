import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockAuth = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth', () => ({ auth: () => mockAuth() }));

vi.mock('@/components/shell/AppShell', () => ({
  AppShell: () => <div data-testid="app-shell">AppShellMock</div>,
}));

vi.mock('@/components/marketing-v2', () => ({
  MarketingNav: () => <div data-testid="site-nav">SiteNavMock</div>,
  MarketingFooter: () => <div data-testid="site-footer">SiteFooterMock</div>,
}));

vi.mock('@/components/auth-v2/SessionScope', () => ({
  SessionScope: ({ session, children }: { session?: unknown; children: React.ReactNode }) => (
    <div data-testid="session-scope" data-session={JSON.stringify(session)}>
      {children}
    </div>
  ),
}));

import OpenLayout from './layout';

async function renderLayout(session: unknown) {
  mockAuth.mockResolvedValue(session);
  render(await OpenLayout({ children: <p>Record</p> }));
}

describe('OpenLayout', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('gives a signed-out visitor the public site frame', async () => {
    await renderLayout(null);
    expect(screen.getByTestId('site-nav')).toBeInTheDocument();
    expect(screen.getByTestId('site-footer')).toBeInTheDocument();
    expect(screen.queryByTestId('app-shell')).not.toBeInTheDocument();
    expect(screen.getByRole('main')).toHaveAttribute('id', 'main-content');
    expect(screen.getByRole('main')).toHaveTextContent('Record');
  });

  it('keeps a signed-in user inside the app frame', async () => {
    const session = { user: { id: 'u1', tosAccepted: true }, expires: '2099-01-01T00:00:00.000Z' };
    await renderLayout(session);
    expect(screen.getByTestId('app-shell')).toBeInTheDocument();
    expect(screen.queryByTestId('site-nav')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Skip to content' })).toHaveAttribute('href', '#main-content');
    expect(screen.getByRole('main')).toHaveTextContent('Record');
    expect(screen.getByTestId('session-scope')).toHaveAttribute('data-session', JSON.stringify(session));
  });

  it('shows the public frame, not a redirect, to a user who has not accepted the terms', async () => {
    await renderLayout({ user: { id: 'u1', tosAccepted: false }, expires: '2099-01-01T00:00:00.000Z' });
    expect(screen.getByTestId('site-nav')).toBeInTheDocument();
    expect(screen.queryByTestId('app-shell')).not.toBeInTheDocument();
    expect(screen.getByRole('main')).toHaveTextContent('Record');
  });
});
