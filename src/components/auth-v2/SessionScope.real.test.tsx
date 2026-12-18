import { cleanup, render, screen, waitFor } from '@testing-library/react';
import type { Session } from 'next-auth';
import { useSession } from 'next-auth/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SessionScope } from './SessionScope';

const TEST_SESSION: Session = {
  user: {
    id: 'u1',
    email: 'a@example.test',
    isAdmin: true,
    tosAccepted: true,
  },
  expires: '2099-01-01T00:00:00.000Z',
};

function SessionConsumer({ statuses }: { statuses: string[] }) {
  const { data, status } = useSession();
  statuses.push(status);

  return (
    <div>
      <span data-testid="status">{status}</span>
      <span data-testid="email">{data?.user?.email ?? ''}</span>
    </div>
  );
}

describe('SessionScope (real SessionProvider)', () => {
  let requestedUrls: string[] = [];

  beforeEach(() => {
    requestedUrls = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url =
          typeof input === 'string'
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        requestedUrls.push(url);

        const body = url.includes('/api/auth/session') ? TEST_SESSION : {};
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      })
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('with a server session the first render is authenticated and nothing waits', async () => {
    const statuses: string[] = [];

    render(
      <SessionScope session={TEST_SESSION}>
        <SessionConsumer statuses={statuses} />
      </SessionScope>
    );

    expect(statuses[0]).toBe('authenticated');
    expect(statuses).not.toContain('loading');
    expect(screen.getByTestId('status')).toHaveTextContent('authenticated');
    expect(screen.getByTestId('email')).toHaveTextContent('a@example.test');

    await waitFor(() => {
      const sessionRequests = requestedUrls.filter((url) =>
        url.includes('/api/auth/session')
      );
      expect(sessionRequests).toHaveLength(1);
    });

    // The keep-fresh request tells no other tab, so the provider does not follow it with a second one.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(requestedUrls.filter((url) => url.includes('/api/auth/session'))).toHaveLength(1);
    expect(statuses).not.toContain('loading');
  });

  it('without a server session the provider asks the endpoint', async () => {
    const statuses: string[] = [];

    render(
      <SessionScope>
        <SessionConsumer statuses={statuses} />
      </SessionScope>
    );

    expect(statuses[0]).toBe('loading');

    await waitFor(() => {
      expect(screen.getByTestId('status')).toHaveTextContent('authenticated');
    });

    expect(screen.getByTestId('email')).toHaveTextContent('a@example.test');
    expect(statuses[statuses.length - 1]).toBe('authenticated');

    const sessionRequests = requestedUrls.filter((url) =>
      url.includes('/api/auth/session')
    );
    // No exact count: next-auth itself follows its first request with a second one (its own
    // broadcast reaches the provider's listener in the same page), as it did before this component.
    expect(sessionRequests.length).toBeGreaterThanOrEqual(1);
  });

  it('a null from the server behaves like no session', async () => {
    const statuses: string[] = [];

    render(
      <SessionScope session={null}>
        <SessionConsumer statuses={statuses} />
      </SessionScope>
    );

    expect(statuses[0]).toBe('loading');

    await waitFor(() => {
      expect(screen.getByTestId('status')).toHaveTextContent('authenticated');
    });

    expect(screen.getByTestId('email')).toHaveTextContent('a@example.test');
    expect(statuses[statuses.length - 1]).toBe('authenticated');

    const sessionRequests = requestedUrls.filter((url) =>
      url.includes('/api/auth/session')
    );
    // No exact count: next-auth itself follows its first request with a second one (its own
    // broadcast reaches the provider's listener in the same page), as it did before this component.
    expect(sessionRequests.length).toBeGreaterThanOrEqual(1);
  });
});
