import { render, screen } from '@testing-library/react';
import type { Session } from 'next-auth';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('next-auth/react', () => ({
  SessionProvider: ({
    session,
    children,
  }: {
    session?: Session | null;
    children: React.ReactNode;
  }) => (
    <div
      data-testid="next-auth-session-provider"
      data-session={session === undefined ? 'undefined' : JSON.stringify(session)}
    >
      {children}
    </div>
  ),
  getSession: vi.fn().mockResolvedValue(null),
}));

import { getSession } from 'next-auth/react';
import { SessionScope } from './SessionScope';

const sampleSession: Session = {
  user: {
    id: 'user-1',
    email: 'user@example.com',
    name: 'Test User',
    isAdmin: false,
    tosAccepted: true,
  },
  expires: '2099-01-01T00:00:00.000Z',
};

describe('SessionScope', () => {
  beforeEach(() => {
    vi.mocked(getSession).mockReset().mockResolvedValue(null);
  });

  it('passes undefined to SessionProvider when no session prop is given, renders children, and does not call getSession', () => {
    render(
      <SessionScope>
        <div data-testid="child">Child content</div>
      </SessionScope>
    );

    const provider = screen.getByTestId('next-auth-session-provider');
    expect(provider).toHaveAttribute('data-session', 'undefined');
    expect(provider).toContainElement(screen.getByTestId('child'));
    expect(getSession).not.toHaveBeenCalled();
  });

  it('passes undefined to SessionProvider when session={null}, renders children, and does not call getSession', () => {
    render(
      <SessionScope session={null}>
        <div data-testid="child">Child content</div>
      </SessionScope>
    );

    const provider = screen.getByTestId('next-auth-session-provider');
    expect(provider).toHaveAttribute('data-session', 'undefined');
    expect(provider).toContainElement(screen.getByTestId('child'));
    expect(getSession).not.toHaveBeenCalled();
  });

  it('passes the session object to SessionProvider when provided, renders children, and calls getSession once with { broadcast: false }', () => {
    render(
      <SessionScope session={sampleSession}>
        <div data-testid="child">Child content</div>
      </SessionScope>
    );

    const provider = screen.getByTestId('next-auth-session-provider');
    expect(provider).toHaveAttribute('data-session', JSON.stringify(sampleSession));
    expect(provider).toContainElement(screen.getByTestId('child'));
    expect(getSession).toHaveBeenCalledTimes(1);
    expect(getSession).toHaveBeenCalledWith({ broadcast: false });
  });

  it('renders children and does not throw or leave an unhandled rejection when getSession rejects', async () => {
    vi.mocked(getSession).mockRejectedValueOnce(new Error('session refresh failed'));

    render(
      <SessionScope session={sampleSession}>
        <div data-testid="child">Child content</div>
      </SessionScope>
    );

    expect(screen.getByTestId('child')).toBeInTheDocument();
    expect(getSession).toHaveBeenCalledTimes(1);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
});
