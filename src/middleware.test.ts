// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { NextRequest } from 'next/server';
import { middleware } from './middleware';

function makeRequest(
  pathname: string,
  cookies?: Record<string, string>
): NextRequest {
  const req = new NextRequest(`http://localhost${pathname}`);
  if (cookies) {
    for (const [name, value] of Object.entries(cookies)) {
      req.cookies.set(name, value);
    }
  }
  return req;
}

describe('middleware', () => {
  it('allows / (landing page) without authentication', () => {
    const res = middleware(makeRequest('/'));
    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
  });

  it('allows /login without authentication', () => {
    const res = middleware(makeRequest('/login'));
    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
  });

  it('allows /register without authentication', () => {
    const res = middleware(makeRequest('/register'));
    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
  });

  it('redirects authenticated users from /login to /market', () => {
    const res = middleware(
      makeRequest('/login', { 'authjs.session-token': 'some-token' })
    );
    expect(res.status).toBe(307);
    const location = new URL(res.headers.get('location')!);
    expect(location.pathname).toBe('/market');
  });

  it('redirects authenticated users from /register to /market', () => {
    const res = middleware(
      makeRequest('/register', {
        '__Secure-authjs.session-token': 'some-token',
      })
    );
    expect(res.status).toBe(307);
    const location = new URL(res.headers.get('location')!);
    expect(location.pathname).toBe('/market');
  });

  it('redirects unauthenticated requests to /login', () => {
    const res = middleware(makeRequest('/market'));
    expect(res.status).toBe(307);
    const location = new URL(res.headers.get('location')!);
    expect(location.pathname).toBe('/login');
  });

  it('includes callbackUrl in redirect', () => {
    const res = middleware(makeRequest('/dashboard/portfolio'));
    const location = new URL(res.headers.get('location')!);
    expect(location.searchParams.get('callbackUrl')).toBe(
      '/dashboard/portfolio'
    );
  });

  it('allows requests with authjs.session-token cookie', () => {
    const res = middleware(
      makeRequest('/market', { 'authjs.session-token': 'some-token' })
    );
    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
  });

  it('allows requests with __Secure-authjs.session-token cookie', () => {
    const res = middleware(
      makeRequest('/market', {
        '__Secure-authjs.session-token': 'some-token',
      })
    );
    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
  });

  // '/api-reference' was whitelisted here and in middleware.ts but the route
  // never existed, so the entry made a nonexistent page publicly reachable.
  it.each(['/docs', '/blog', '/features', '/how-it-works'])(
    'allows %s without authentication',
    (path) => {
      const res = middleware(makeRequest(path));
      expect(res.status).toBe(200);
      expect(res.headers.get('location')).toBeNull();
    }
  );

  it('allows the lab record without authentication', () => {
    const res = middleware(makeRequest('/research/record'));
    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
  });

  it.each(['/research', '/research/score', '/research/lab-v4', '/research/recordx', '/research/record/x'])(
    'still sends a signed-out visitor from %s to /login',
    (path) => {
      const res = middleware(makeRequest(path));
      expect(res.status).toBe(307);
      expect(new URL(res.headers.get('location')!).pathname).toBe('/login');
    }
  );

  it('redirects unauthenticated users from /consent to /login', () => {
    const res = middleware(makeRequest('/consent'));
    expect(res.status).toBe(307);
    const location = new URL(res.headers.get('location')!);
    expect(location.pathname).toBe('/login');
  });

  it('allows authenticated users to access /consent', () => {
    const res = middleware(
      makeRequest('/consent', { 'authjs.session-token': 'some-token' })
    );
    expect(res.status).toBe(200);
    expect(res.headers.get('location')).toBeNull();
  });

  it.each(['/terms', '/privacy'])(
    'allows %s without authentication (legal pages)',
    (path) => {
      const res = middleware(makeRequest(path));
      expect(res.status).toBe(200);
      expect(res.headers.get('location')).toBeNull();
    }
  );
});
