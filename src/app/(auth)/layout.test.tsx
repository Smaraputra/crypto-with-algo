import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import AuthLayout from './layout';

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

describe('AuthLayout', () => {
  it('renders one SessionScope around children with no session passed', () => {
    render(
      <AuthLayout>
        <div data-testid="auth-child">Auth child</div>
      </AuthLayout>
    );

    const scopes = screen.getAllByTestId('session-scope');
    expect(scopes).toHaveLength(1);
    expect(scopes[0]).toHaveAttribute('data-session', 'undefined');
    expect(scopes[0]).toContainElement(screen.getByTestId('auth-child'));
  });

  it('renders children', () => {
    render(
      <AuthLayout>
        <div>Sign in form</div>
      </AuthLayout>
    );

    expect(screen.getByText('Sign in form')).toBeInTheDocument();
  });
});
