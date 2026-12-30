// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Plays a whole OAuth sign-in through the REAL Auth.js core with our own config. Faked are only the
// provider's answers (fetch) and the database (an adapter that keeps what it is given).
vi.mock('next-auth', () => ({
  default: vi.fn(() => ({ handlers: {}, auth: vi.fn(), signIn: vi.fn(), signOut: vi.fn() })),
  CredentialsSignin: class CredentialsSignin extends Error {},
}));
vi.mock('@auth/mongodb-adapter', () => ({ MongoDBAdapter: vi.fn() }));
vi.mock('./mongodb', () => ({ connectDB: vi.fn() }));
vi.mock('./models/user', () => ({
  User: {
    findOne: vi.fn(),
    exists: vi.fn(),
    findById: vi.fn(() => ({ select: () => ({ lean: async () => null }) })),
    updateOne: vi.fn(),
  },
}));

vi.stubEnv('GITHUB_CLIENT_ID', 'github-client');
vi.stubEnv('GITHUB_CLIENT_SECRET', 'github-client-pass');
vi.stubEnv('GOOGLE_CLIENT_ID', 'google-client');
vi.stubEnv('GOOGLE_CLIENT_SECRET', 'google-client-pass');

const { Auth } = await import('@auth/core');
const { default: NextAuth } = await import('next-auth');
await import('./auth');
type AuthConfig = Parameters<typeof Auth>[1];
const ourConfig = vi.mocked(NextAuth).mock.calls[0]?.[0] as unknown as AuthConfig;

const SITE = 'https://site.example';
const EMAIL = 'person@example.com';
const HANDED_OUT = {
  access_token: 'fresh-access-token',
  refresh_token: 'fresh-refresh-token',
  token_type: 'bearer',
};

interface Stored {
  links: Record<string, unknown>[];
  users: Record<string, unknown>[];
}

function memoryAdapter(stored: Stored) {
  return {
    getUserByAccount: async (key: { provider: string; providerAccountId: string }) => {
      const link = stored.links.find(
        (l) => l.provider === key.provider && l.providerAccountId === key.providerAccountId
      );
      return link ? (stored.users.find((u) => u.id === link.userId) ?? null) : null;
    },
    getUserByEmail: async (email: string) => stored.users.find((u) => u.email === email) ?? null,
    getUser: async (id: string) => stored.users.find((u) => u.id === id) ?? null,
    createUser: async (user: Record<string, unknown>) => {
      stored.users.push(user);
      return user;
    },
    updateUser: async (user: Record<string, unknown>) => user,
    linkAccount: async (link: Record<string, unknown>) => {
      stored.links.push(link);
    },
  } as unknown as NonNullable<AuthConfig['adapter']>;
}

const json = (body: unknown) => Response.json(body);
const part = (value: unknown) => Buffer.from(JSON.stringify(value)).toString('base64url');

/**
 * What GitHub and Google answer. The ID token carries no real signature: Auth.js checks its claims only,
 * because it comes straight from the provider. `calls` keeps the address and the Authorization
 * header of each request. `addresses` is GitHub's answer to the question for the mail addresses.
 */
function fakeProviders(
  calls: { url: string; authorization: string | null }[],
  addresses = () => json([{ email: EMAIL, primary: true, verified: true }])
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input instanceof Request ? input.url : input);
    calls.push({ url, authorization: new Headers(init?.headers).get('authorization') });
    if (url === 'https://github.com/login/oauth/access_token') {
      return json({
        ...HANDED_OUT,
        expires_in: 28800,
        refresh_token_expires_in: 15811200,
        scope: 'read:user,user:email',
      });
    }
    if (url === 'https://api.github.com/user') {
      return json({ id: 4711, login: 'person', name: 'Person', email: EMAIL, avatar_url: null });
    }
    if (url === 'https://api.github.com/user/emails') {
      return addresses();
    }
    if (url === 'https://accounts.google.com/.well-known/openid-configuration') {
      return json({
        issuer: 'https://accounts.google.com',
        authorization_endpoint: 'https://accounts.google.com/o/oauth2/v2/auth',
        token_endpoint: 'https://oauth2.googleapis.com/token',
        userinfo_endpoint: 'https://openidconnect.googleapis.com/v1/userinfo',
        jwks_uri: 'https://www.googleapis.com/oauth2/v3/certs',
        id_token_signing_alg_values_supported: ['RS256'],
      });
    }
    if (url === 'https://oauth2.googleapis.com/token') {
      const now = Math.floor(Date.now() / 1000);
      const claims = {
        iss: 'https://accounts.google.com',
        aud: 'google-client',
        sub: '4712',
        iat: now,
        exp: now + 3600,
        email: EMAIL,
        email_verified: true,
        name: 'Person',
      };
      return json({
        ...HANDED_OUT,
        expires_in: 3599,
        session_state: 'fresh-session-state',
        scope: 'openid profile email',
        id_token: `${part({ alg: 'RS256', typ: 'JWT' })}.${part(claims)}.c2lnbmF0dXJl`,
      });
    }
    throw new Error(`unexpected request to ${url}`);
  });
}

/** Presses the button on the login page, comes back from the provider, returns the answer of our site. */
async function signInWith(
  provider: 'github' | 'google',
  stored: Stored,
  jar = new Map<string, string>()
) {
  const config: AuthConfig = {
    ...ourConfig,
    basePath: '/api/auth',
    secret: 'a-secret-only-for-this-test-0123456789',
    adapter: memoryAdapter(stored),
  };
  const send = async (path: string, init: RequestInit = {}) => {
    const res = await Auth(
      new Request(`${SITE}/api/auth${path}`, {
        ...init,
        headers: { ...init.headers, cookie: [...jar].map(([k, v]) => `${k}=${v}`).join('; ') },
      }),
      config
    );
    for (const line of res.headers.getSetCookie()) {
      const [pair] = line.split(';');
      jar.set(pair.slice(0, pair.indexOf('=')), pair.slice(pair.indexOf('=') + 1));
    }
    return res;
  };
  const { csrfToken } = (await (await send('/csrf')).json()) as { csrfToken: string };
  const away = await send(`/signin/${provider}`, {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ csrfToken, callbackUrl: `${SITE}/dashboard` }),
  });
  const providerPage = new URL(away.headers.get('location')!);
  const back = new URLSearchParams({ code: 'one-time-code' });
  const state = providerPage.searchParams.get('state');
  if (state) back.set('state', state);
  const answer = await send(`/callback/${provider}?${back}`);
  return { answer, jar, providerPage };
}

describe('what an OAuth sign-in leaves in the database', () => {
  let stored: Stored;
  let calls: { url: string; authorization: string | null }[];

  beforeEach(() => {
    stored = { links: [], users: [] };
    calls = [];
    vi.stubEnv('ALLOW_REGISTRATION', 'true');
    vi.stubGlobal('fetch', fakeProviders(calls));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    ['github', 'oauth', '4711'],
    ['google', 'oidc', '4712'],
  ] as const)('%s: only who the person is there, never a token', async (provider, type, theirId) => {
    const { answer, jar } = await signInWith(provider, stored);

    expect(answer.headers.get('location')).toBe(`${SITE}/dashboard`);
    expect([...jar.keys()].some((name) => name.includes('session-token'))).toBe(true);
    expect(stored.users).toHaveLength(1);
    expect(stored.links).toStrictEqual([
      { provider, type, providerAccountId: theirId, userId: stored.users[0].id },
    ]);
    // every token of the fake providers starts with "fresh-", an ID token with the JWT header
    expect(JSON.stringify(stored)).not.toMatch(/fresh-|eyJ/);
  });

  it('a second provider linked while signed in leaves no token either', async () => {
    const { jar } = await signInWith('github', stored);
    const { answer } = await signInWith('google', stored, jar);
    expect(answer.headers.get('location')).toBe(`${SITE}/dashboard`);
    expect(stored.users).toHaveLength(1);
    const userId = stored.users[0].id;
    expect(stored.links).toStrictEqual([
      { provider: 'github', type: 'oauth', providerAccountId: '4711', userId },
      { provider: 'google', type: 'oidc', providerAccountId: '4712', userId },
    ]);
  });

  it('github: the check of the address still gets the fresh token', async () => {
    await signInWith('github', stored);
    expect(calls).toContainEqual({
      url: 'https://api.github.com/user/emails',
      authorization: 'Bearer fresh-access-token',
    });
  });

  it.each(['github', 'google'] as const)(
    '%s: a second sign-in finds the same person and stores nothing more',
    async (provider) => {
      await signInWith(provider, stored);
      const { answer } = await signInWith(provider, stored);
      expect(answer.headers.get('location')).toBe(`${SITE}/dashboard`);
      expect(stored.users).toHaveLength(1);
      expect(stored.links).toHaveLength(1);
    }
  );

  it.each(['github', 'google'] as const)(
    '%s: a link with more fields still signs in and stays as it is',
    async (provider) => {
      stored.users.push({ id: 'u-old', email: EMAIL, name: 'Person', emailVerified: null });
      const link = {
        provider,
        type: provider === 'github' ? 'oauth' : 'oidc',
        providerAccountId: provider === 'github' ? '4711' : '4712',
        userId: 'u-old',
        ...HANDED_OUT,
      };
      stored.links.push({ ...link });
      const { answer } = await signInWith(provider, stored);
      expect(answer.headers.get('location')).toBe(`${SITE}/dashboard`);
      expect(stored.users).toHaveLength(1);
      expect(stored.links).toStrictEqual([link]);
    }
  );

  describe('a refused sign-in', () => {
    beforeEach(() => {
      // Auth.js and our own check both report a refusal there
      vi.spyOn(console, 'error').mockImplementation(() => {});
      vi.spyOn(console, 'warn').mockImplementation(() => {});
    });

    afterEach(() => {
      vi.mocked(console.error).mockRestore();
      vi.mocked(console.warn).mockRestore();
    });

    const refusedWith = ({ answer, jar }: Awaited<ReturnType<typeof signInWith>>) => {
      expect([...jar.keys()].some((name) => name.includes('session-token'))).toBe(false);
      return new URL(answer.headers.get('location')!, SITE).searchParams.get('error');
    };

    it.each([
      ['does not answer', () => new Response(null, { status: 500 })],
      ['has not verified it', () => json([{ email: EMAIL, primary: true, verified: false }])],
    ])('github, asked for the address, %s: no user and no link', async (_, addresses) => {
      vi.stubGlobal('fetch', fakeProviders(calls, addresses));
      expect(refusedWith(await signInWith('github', stored))).toBe('AccessDenied');
      expect(stored).toStrictEqual({ links: [], users: [] });
    });

    it.each(['github', 'google'] as const)(
      '%s: somebody else has the address already, so nothing is linked',
      async (provider) => {
        const owner = { id: 'u-password', email: EMAIL, name: 'Person', emailVerified: null };
        stored.users.push({ ...owner });
        expect(refusedWith(await signInWith(provider, stored))).toBe('OAuthAccountNotLinked');
        expect(stored).toStrictEqual({ links: [], users: [owner] });
      }
    );
  });

  it('github: asks for the profile and the addresses, nothing more', async () => {
    const { providerPage } = await signInWith('github', stored);
    expect(providerPage.searchParams.get('scope')).toBe('read:user user:email');
  });
});
