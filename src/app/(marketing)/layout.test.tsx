import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import MarketingLayout from './layout';

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: null, status: 'unauthenticated' }),
}));

vi.mock('@/components/auth-v2/SessionScope', () => ({
  SessionScope: ({
    session,
    children,
  }: {
    session?: unknown;
    children: React.ReactNode;
  }) => (
    <div
      data-testid="session-scope"
      data-session={session === undefined ? 'undefined' : JSON.stringify(session)}
    >
      {children}
    </div>
  ),
}));

describe('MarketingLayout', () => {
  it('renders MarketingNav, main landmark with id="main-content", and MarketingFooter', () => {
    render(
      <MarketingLayout>
        <div>Content placeholder</div>
      </MarketingLayout>
    );

    expect(screen.getByRole('link', { name: /CryptoWithAlgo/ })).toBeInTheDocument();
    const main = screen.getByRole('main');
    expect(main).toHaveAttribute('id', 'main-content');
    expect(screen.getByText('Content placeholder')).toBeInTheDocument();
    expect(
      screen.queryByText('Not financial advice. Prices from Binance public market data.')
    ).not.toBeInTheDocument();
  });

  it('renders one SessionScope around nav, main, and footer with no session passed', () => {
    render(
      <MarketingLayout>
        <div>Content placeholder</div>
      </MarketingLayout>
    );

    const scopes = screen.getAllByTestId('session-scope');
    expect(scopes).toHaveLength(1);
    const scope = scopes[0];
    expect(scope).toHaveAttribute('data-session', 'undefined');
    expect(scope).toContainElement(screen.getByRole('navigation', { name: 'Main' }));
    expect(scope).toContainElement(screen.getByRole('main'));
    expect(scope).toContainElement(screen.getByRole('contentinfo'));
  });
});
