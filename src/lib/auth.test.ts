// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Mock next-auth and its ecosystem before any imports
vi.mock('next-auth', () => ({
  default: vi.fn(() => ({
    handlers: { GET: vi.fn(), POST: vi.fn() },
    auth: vi.fn(),
    signIn: vi.fn(),
    signOut: vi.fn(),
  })),
  CredentialsSignin: class CredentialsSignin extends Error {},
}));
vi.mock('next-auth/providers/credentials', () => ({
  default: vi.fn((config) => config),
}));
vi.mock('next-auth/providers/google', () => ({ default: vi.fn() }));
vi.mock('next-auth/providers/github', () => ({ default: vi.fn() }));
vi.mock('@auth/mongodb-adapter', () => ({
  MongoDBAdapter: vi.fn(),
}));

vi.mock('./mongodb', () => ({
  connectDB: vi.fn(),
}));

const mockFindById = vi.fn();
vi.mock('./models/user', () => ({
  User: {
    findOne: vi.fn(),
    exists: vi.fn(),
    findById: (...args: unknown[]) => mockFindById(...args),
    updateOne: vi.fn(),
  },
}));

vi.mock('bcryptjs', () => ({
  default: { compare: vi.fn() },
}));

import { loginSchema, authorizeCredentials, EmailNotVerifiedError, oauthEmailVerified } from './auth';
import { User } from './models/user';
import bcrypt from 'bcryptjs';
import NextAuth from 'next-auth';
import type { NextAuthConfig } from 'next-auth';

// Capture NextAuth config before clearAllMocks wipes call history.
// We know our auth.ts passes a plain object (not a function), so cast accordingly.
const nextAuthConfig = vi.mocked(NextAuth).mock.calls[0]?.[0] as
  | NextAuthConfig
  | undefined;

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubEnv('ALLOW_REGISTRATION', 'true');
});

afterEach(() => {
  vi.unstubAllEnvs();
});

describe('loginSchema', () => {
  it('accepts valid email and password', () => {
    const result = loginSchema.safeParse({
      email: 'test@example.com',
      password: 'secret123',
    });
    expect(result.success).toBe(true);
  });

  it('rejects missing email', () => {
    const result = loginSchema.safeParse({ password: 'secret123' });
    expect(result.success).toBe(false);
  });

  it('rejects invalid email format', () => {
    const result = loginSchema.safeParse({
      email: 'not-an-email',
      password: 'secret123',
    });
    expect(result.success).toBe(false);
  });

  it('rejects password shorter than 6 characters', () => {
    const result = loginSchema.safeParse({
      email: 'test@example.com',
      password: '12345',
    });
    expect(result.success).toBe(false);
  });
});

describe('authorizeCredentials', () => {
  it('returns null for invalid schema input', async () => {
    const result = await authorizeCredentials({ email: 'bad', password: '1' });
    expect(result).toBeNull();
  });

  it('returns null when user is not found', async () => {
    vi.mocked(User.findOne).mockResolvedValue(null);

    const result = await authorizeCredentials({
      email: 'nobody@example.com',
      password: 'secret123',
    });
    expect(result).toBeNull();
  });

  it('returns null when user has no password (OAuth user)', async () => {
    vi.mocked(User.findOne).mockResolvedValue({
      _id: { toString: () => '123' },
      name: 'OAuth User',
      email: 'oauth@example.com',
      password: undefined,
    });

    const result = await authorizeCredentials({
      email: 'oauth@example.com',
      password: 'secret123',
    });
    expect(result).toBeNull();
  });

  it('returns null when password does not match', async () => {
    vi.mocked(User.findOne).mockResolvedValue({
      _id: { toString: () => '123' },
      name: 'Test User',
      email: 'test@example.com',
      password: '$2a$12$hashedpassword',
    });
    vi.mocked(bcrypt.compare).mockResolvedValue(false as never);

    const result = await authorizeCredentials({
      email: 'test@example.com',
      password: 'wrongpass',
    });
    expect(result).toBeNull();
  });

  it('returns user object on correct credentials', async () => {
    vi.mocked(User.findOne).mockResolvedValue({
      _id: { toString: () => 'user-id-123' },
      name: 'Test User',
      email: 'test@example.com',
      password: '$2a$12$hashedpassword',
      image: 'https://example.com/avatar.jpg',
      emailVerified: new Date(),
    });
    vi.mocked(bcrypt.compare).mockResolvedValue(true as never);

    const result = await authorizeCredentials({
      email: 'test@example.com',
      password: 'correct123',
    });
    expect(result).toEqual({
      id: 'user-id-123',
      name: 'Test User',
      email: 'test@example.com',
      image: 'https://example.com/avatar.jpg',
    });
  });

  it('returns the user when password matches and email is verified', async () => {
    vi.mocked(User.findOne).mockResolvedValue({ _id: { toString: () => 'u1' }, name: 'A', email: 'a@b.com', password: 'h', emailVerified: new Date() });
    vi.mocked(bcrypt.compare).mockResolvedValue(true as never);
    const result = await authorizeCredentials({ email: 'a@b.com', password: 'pw1234' });
    expect(result).toMatchObject({ id: 'u1', email: 'a@b.com' });
  });

  it('throws EmailNotVerifiedError when password matches but email is unverified', async () => {
    vi.mocked(User.findOne).mockResolvedValue({ _id: { toString: () => 'u1' }, name: 'A', email: 'a@b.com', password: 'h', emailVerified: undefined });
    vi.mocked(bcrypt.compare).mockResolvedValue(true as never);
    await expect(authorizeCredentials({ email: 'a@b.com', password: 'pw1234' })).rejects.toBeInstanceOf(EmailNotVerifiedError);
  });

  it('returns null on wrong password (not the unverified error)', async () => {
    vi.mocked(User.findOne).mockResolvedValue({ _id: { toString: () => 'u1' }, name: 'A', email: 'a@b.com', password: 'h', emailVerified: undefined });
    vi.mocked(bcrypt.compare).mockResolvedValue(false as never);
    expect(await authorizeCredentials({ email: 'a@b.com', password: 'bad' })).toBeNull();
  });
});

describe('NextAuth configuration', () => {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  type CallbackFn = (...args: any[]) => Promise<any>;

  it('passes JWT callbacks that inject user.id into token', async () => {
    expect(nextAuthConfig).toBeDefined();
    mockFindById.mockReturnValue({
      select: () => ({ lean: () => Promise.resolve({ tosAcceptedAt: new Date() }) }),
    });

    const jwtCallback = nextAuthConfig!.callbacks!.jwt! as CallbackFn;
    const token = await jwtCallback({
      token: { sub: 'sub-123' },
      user: { id: 'user-id-456' },
    });
    expect(token.id).toBe('user-id-456');
  });

  it('passes JWT callback that preserves token when no user', async () => {
    const jwtCallback = nextAuthConfig!.callbacks!.jwt! as CallbackFn;

    const token = await jwtCallback({
      token: { sub: 'sub-123', id: 'existing-id', tosAccepted: true },
      user: undefined,
    });
    expect(token.id).toBe('existing-id');
  });

  it('migrates pre-consent JWTs by checking DB when tosAccepted is undefined', async () => {
    mockFindById.mockReturnValue({
      select: () => ({ lean: () => Promise.resolve({ tosAcceptedAt: new Date() }) }),
    });

    const jwtCallback = nextAuthConfig!.callbacks!.jwt! as CallbackFn;
    const token = await jwtCallback({
      token: { sub: 'sub-123', id: 'existing-id' },
      user: undefined,
    });
    expect(token.tosAccepted).toBe(true);
    expect(mockFindById).toHaveBeenCalledWith('existing-id');
  });

  it('sets tosAccepted true when user has tosAcceptedAt on sign-in', async () => {
    mockFindById.mockReturnValue({
      select: () => ({ lean: () => Promise.resolve({ tosAcceptedAt: new Date() }) }),
    });

    const jwtCallback = nextAuthConfig!.callbacks!.jwt! as CallbackFn;
    const token = await jwtCallback({
      token: { sub: 'sub-123' },
      user: { id: 'user-id-456' },
    });
    expect(token.tosAccepted).toBe(true);
  });

  it('sets tosAccepted false when user has no tosAcceptedAt on sign-in', async () => {
    mockFindById.mockReturnValue({
      select: () => ({ lean: () => Promise.resolve({}) }),
    });

    const jwtCallback = nextAuthConfig!.callbacks!.jwt! as CallbackFn;
    const token = await jwtCallback({
      token: { sub: 'sub-123' },
      user: { id: 'user-id-456' },
    });
    expect(token.tosAccepted).toBe(false);
  });

  it('re-checks tosAccepted on session update trigger with data', async () => {
    mockFindById.mockReturnValue({
      select: () => ({ lean: () => Promise.resolve({ tosAcceptedAt: new Date() }) }),
    });

    const jwtCallback = nextAuthConfig!.callbacks!.jwt! as CallbackFn;
    const token = await jwtCallback({
      token: { sub: 'sub-123', id: 'existing-id', tosAccepted: false },
      user: undefined,
      trigger: 'update',
      session: { tosAccepted: true },
    });
    expect(token.tosAccepted).toBe(true);
  });

  it('ignores update trigger without tosAccepted data', async () => {
    const jwtCallback = nextAuthConfig!.callbacks!.jwt! as CallbackFn;
    const token = await jwtCallback({
      token: { sub: 'sub-123', id: 'existing-id', tosAccepted: false },
      user: undefined,
      trigger: 'update',
      session: {},
    });
    expect(token.tosAccepted).toBe(false);
  });

  it('passes session callback that injects token.id into session.user', async () => {
    const sessionCallback = nextAuthConfig!.callbacks!.session! as CallbackFn;

    const session = await sessionCallback({
      session: { user: { name: 'Test' } },
      token: { id: 'token-id-789' },
    });
    expect(session.user.id).toBe('token-id-789');
  });

  it('passes tosAccepted from token to session', async () => {
    const sessionCallback = nextAuthConfig!.callbacks!.session! as CallbackFn;

    const session = await sessionCallback({
      session: { user: { name: 'Test' } },
      token: { id: 'token-id-789', tosAccepted: true },
    });
    expect(session.user.tosAccepted).toBe(true);
  });

  it('defaults tosAccepted to false if not in token', async () => {
    const sessionCallback = nextAuthConfig!.callbacks!.session! as CallbackFn;

    const session = await sessionCallback({
      session: { user: { name: 'Test' } },
      token: { id: 'token-id-789' },
    });
    expect(session.user.tosAccepted).toBe(false);
  });

  it('uses JWT session strategy', () => {
    expect(nextAuthConfig!.session!.strategy).toBe('jwt');
  });

  it('auto-verifies OAuth users via the signIn callback', async () => {
    const signInCallback = nextAuthConfig!.callbacks!.signIn! as CallbackFn;
    const ok = await signInCallback({
      user: { id: 'u1', email: 'a@example.com' },
      account: { provider: 'google' },
      profile: { email_verified: true, email: 'a@example.com' },
    });
    expect(ok).toBe(true);
    expect(User.updateOne).toHaveBeenCalledWith(
      { _id: 'u1', emailVerified: null },
      { $set: { emailVerified: expect.any(Date) } }
    );
  });

  it('does not auto-verify credentials sign-ins', async () => {
    const signInCallback = nextAuthConfig!.callbacks!.signIn! as CallbackFn;
    const ok = await signInCallback({ user: { id: 'u1' }, account: { provider: 'credentials' } });
    expect(ok).toBe(true);
    expect(User.updateOne).not.toHaveBeenCalled();
  });

  it('refuses a Google sign-in whose email Google did not verify, and stores nothing', async () => {
    const signInCallback = nextAuthConfig!.callbacks!.signIn! as CallbackFn;
    const ok = await signInCallback({
      user: { id: 'u1', email: 'admin@example.com' },
      account: { provider: 'google' },
      profile: { email_verified: false },
    });
    expect(ok).toBe(false);
    expect(User.updateOne).not.toHaveBeenCalled();
  });

  it('refuses a Google sign-in without a profile verification flag', async () => {
    const signInCallback = nextAuthConfig!.callbacks!.signIn! as CallbackFn;
    const ok = await signInCallback({
      user: { id: 'u1', email: 'admin@example.com' },
      account: { provider: 'google' },
    });
    expect(ok).toBe(false);
  });

  it('accepts a GitHub sign-in whose email GitHub lists as verified, asking with the sign-in token', async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => [{ email: 'gh@example.com', verified: true, primary: true }],
    }));
    vi.stubGlobal('fetch', fetchMock);
    try {
      const signInCallback = nextAuthConfig!.callbacks!.signIn! as CallbackFn;
      const ok = await signInCallback({
        user: { id: 'u2', email: 'gh@example.com' },
        account: { provider: 'github', access_token: 'gh-token-9' },
        profile: { email: 'someone-else@example.com' },
      });
      expect(ok).toBe(true);
      expect(fetchMock).toHaveBeenCalledWith(
        'https://api.github.com/user/emails',
        expect.objectContaining({
          headers: expect.objectContaining({ Authorization: 'Bearer gh-token-9' }),
        })
      );
      expect(User.updateOne).toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('refuses a GitHub sign-in when the verified address is not the presented user email', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        json: async () => [{ email: 'someone-else@example.com', verified: true, primary: true }],
      }))
    );
    try {
      const signInCallback = nextAuthConfig!.callbacks!.signIn! as CallbackFn;
      const ok = await signInCallback({
        user: { id: 'u2', email: 'admin@example.com' },
        account: { provider: 'github', access_token: 'gh-token-9' },
        profile: { email: 'someone-else@example.com' },
      });
      expect(ok).toBe(false);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('refuses a returning Google identity whose verified Google address is not the stored email', async () => {
    const signInCallback = nextAuthConfig!.callbacks!.signIn! as CallbackFn;
    const ok = await signInCallback({
      user: { id: 'u1', email: 'admin@example.com' },
      account: { provider: 'google' },
      profile: { email_verified: true, email: 'new-address@example.com' },
    });
    expect(ok).toBe(false);
    expect(User.updateOne).not.toHaveBeenCalled();
  });

  it('refuses a GitHub sign-in without an access token', async () => {
    const signInCallback = nextAuthConfig!.callbacks!.signIn! as CallbackFn;
    const ok = await signInCallback({
      user: { id: 'u1', email: 'admin@example.com' },
      account: { provider: 'github' },
      profile: {},
    });
    expect(ok).toBe(false);
    expect(User.updateOne).not.toHaveBeenCalled();
  });
});

describe('OAuth sign-in while registration is closed', () => {
  const google = (email: string) => ({
    user: { id: 'u1', email },
    account: { provider: 'google' },
    profile: { email_verified: true, email },
  });
  const signIn = (args: unknown) =>
    (nextAuthConfig!.callbacks!.signIn! as (a: unknown) => Promise<unknown>)(args);

  beforeEach(() => {
    vi.stubEnv('ALLOW_REGISTRATION', '');
  });

  it('refuses a new account and stores nothing', async () => {
    vi.mocked(User.exists).mockResolvedValue(null);
    expect(await signIn(google('stranger@example.com'))).toBe(false);
    expect(User.exists).toHaveBeenCalledWith({ email: 'stranger@example.com' });
    expect(User.updateOne).not.toHaveBeenCalled();
  });

  it('lets an existing account in', async () => {
    vi.mocked(User.exists).mockResolvedValue({ _id: 'u1' } as never);
    expect(await signIn(google('owner@example.com'))).toBe(true);
  });

  it('refuses when the account cannot be looked up', async () => {
    const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.mocked(User.exists).mockRejectedValue(new Error('db down'));
    expect(await signIn(google('stranger@example.com'))).toBe(false);
    consoleSpy.mockRestore();
  });

  it('does not touch password sign-ins', async () => {
    expect(await signIn({ user: { id: 'u1' }, account: { provider: 'credentials' } })).toBe(true);
    expect(User.exists).not.toHaveBeenCalled();
  });
});

describe('oauthEmailVerified', () => {
  function jsonResponse(body: unknown, ok = true): Response {
    return { ok, json: async () => body } as unknown as Response;
  }

  it('Google: true only when email_verified is true for that same address', async () => {
    const verified = { email_verified: true, email: 'A@example.com' };
    expect(await oauthEmailVerified('google', 'a@example.com', verified, undefined)).toBe(true);
    expect(await oauthEmailVerified('google', 'a@example.com', { ...verified, email_verified: false }, undefined)).toBe(false);
    expect(await oauthEmailVerified('google', 'a@example.com', { ...verified, email_verified: 'true' }, undefined)).toBe(false);
    expect(await oauthEmailVerified('google', 'a@example.com', { email_verified: true }, undefined)).toBe(false);
    expect(await oauthEmailVerified('google', 'a@example.com', { ...verified, email: 'b@example.com' }, undefined)).toBe(false);
    expect(await oauthEmailVerified('google', 'a@example.com', undefined, undefined)).toBe(false);
  });

  it('refuses a missing email for every provider', async () => {
    expect(await oauthEmailVerified('google', undefined, { email_verified: true }, 'tok')).toBe(false);
    expect(await oauthEmailVerified('github', null, {}, 'tok', vi.fn())).toBe(false);
  });

  it('GitHub: asks /user/emails with the sign-in token and accepts a verified match', async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse([
        { email: 'other@example.com', verified: false, primary: true },
        { email: 'Admin@Example.com', verified: true, primary: false },
      ])
    );
    expect(await oauthEmailVerified('github', 'ADMIN@example.COM', {}, 'tok-1', fetchImpl)).toBe(true);
    expect(fetchImpl).toHaveBeenCalledWith(
      'https://api.github.com/user/emails',
      expect.objectContaining({
        headers: expect.objectContaining({
          Authorization: 'Bearer tok-1',
          'User-Agent': 'cryptowithalgo',
        }),
        signal: expect.any(AbortSignal),
      })
    );
  });

  it('GitHub: refuses when the presented email is listed but not verified', async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse([
        { email: 'admin@example.com', verified: false, primary: true },
        { email: 'else@example.com', verified: true, primary: false },
      ])
    );
    expect(await oauthEmailVerified('github', 'admin@example.com', {}, 'tok', fetchImpl)).toBe(false);
  });

  it('GitHub: refuses when the email is not listed, the call fails, or the body is not a list', async () => {
    const notListed = vi.fn(async () => jsonResponse([{ email: 'else@example.com', verified: true }]));
    expect(await oauthEmailVerified('github', 'admin@example.com', {}, 'tok', notListed)).toBe(false);
    const httpError = vi.fn(async () => jsonResponse({ message: 'Bad credentials' }, false));
    expect(await oauthEmailVerified('github', 'admin@example.com', {}, 'tok', httpError)).toBe(false);
    const notAList = vi.fn(async () => jsonResponse({ email: 'admin@example.com', verified: true }));
    expect(await oauthEmailVerified('github', 'admin@example.com', {}, 'tok', notAList)).toBe(false);
    const thrown = vi.fn(async () => {
      throw new Error('network down');
    });
    vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(await oauthEmailVerified('github', 'admin@example.com', {}, 'tok', thrown)).toBe(false);
  });

  it('GitHub: refuses without an access token and never calls the API', async () => {
    const fetchImpl = vi.fn();
    expect(await oauthEmailVerified('github', 'admin@example.com', {}, undefined, fetchImpl)).toBe(false);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it('refuses any other provider', async () => {
    expect(
      await oauthEmailVerified('twitter', 'admin@example.com', { email_verified: true, email: 'admin@example.com' }, 'tok')
    ).toBe(false);
  });
});
