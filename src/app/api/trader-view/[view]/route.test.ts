// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { NextRequest } from 'next/server';

const mockConnectDB = vi.hoisted(() => vi.fn());
vi.mock('@/lib/mongodb', () => ({ connectDB: () => mockConnectDB() }));

const mockAuth = vi.hoisted(() => vi.fn());
vi.mock('@/lib/auth', () => ({ auth: () => mockAuth() }));

const mockBuildView = vi.hoisted(() => vi.fn());
vi.mock('@/lib/trader/web/views', async () => {
  const actual = await vi.importActual<typeof import('@/lib/trader/web/views')>('@/lib/trader/web/views');
  return { ...actual, buildView: (...args: unknown[]) => mockBuildView(...args) };
});

import * as route from './route';
import { ViewParamError } from '@/lib/trader/web/views';

const ADMIN = 'admin@example.com';

function call(view: string, query = '') {
  const req = new NextRequest(`http://localhost/api/trader-view/${view}${query}`);
  return route.GET(req, { params: Promise.resolve({ view }) });
}

describe('GET /api/trader-view/[view]', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockConnectDB.mockResolvedValue(undefined);
    mockBuildView.mockResolvedValue({ ok: true });
    process.env.ADMIN_EMAIL = ADMIN;
  });

  afterEach(() => {
    delete process.env.ADMIN_EMAIL;
  });

  it('1. ADMIN_EMAIL unset: 500, and nothing is read', async () => {
    delete process.env.ADMIN_EMAIL;
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAuth.mockResolvedValue({ user: { email: ADMIN } });
    const res = await call('overview');
    expect(res.status).toBe(500);
    expect(mockConnectDB).not.toHaveBeenCalled();
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('2. no session: 401, and nothing is read', async () => {
    mockAuth.mockResolvedValue(null);
    const res = await call('overview');
    expect(res.status).toBe(401);
    expect((await res.json()).error).toBe('Unauthorized');
    expect(mockConnectDB).not.toHaveBeenCalled();
  });

  it('3. a user who is not the admin: 401, and nothing is read', async () => {
    mockAuth.mockResolvedValue({ user: { email: 'someone@example.com' } });
    const res = await call('overview');
    expect(res.status).toBe(401);
    expect(mockConnectDB).not.toHaveBeenCalled();
  });

  it('4. the admin gets { data } with private, no-store and the query passed through', async () => {
    mockAuth.mockResolvedValue({ user: { email: ADMIN } });
    const res = await call('book', '?book=control&version=7');
    expect(res.status).toBe(200);
    expect(res.headers.get('Cache-Control')).toBe('private, no-store');
    expect(await res.json()).toEqual({ data: { ok: true } });
    const [view, params] = mockBuildView.mock.calls[0];
    expect(view).toBe('book');
    expect((params as URLSearchParams).get('book')).toBe('control');
  });

  it('5. an unknown view: 404 after the auth check, and nothing is read', async () => {
    mockAuth.mockResolvedValue({ user: { email: ADMIN } });
    const res = await call('flatten');
    expect(res.status).toBe(404);
    expect(mockConnectDB).not.toHaveBeenCalled();
    expect(mockBuildView).not.toHaveBeenCalled();
  });

  it('6. a malformed parameter: 400 with its message', async () => {
    mockAuth.mockResolvedValue({ user: { email: ADMIN } });
    mockBuildView.mockRejectedValue(new ViewParamError('unknown book'));
    const res = await call('book', '?book=nope');
    expect(res.status).toBe(400);
    expect((await res.json()).error).toBe('unknown book');
  });

  it('6b. a refused result filter: 400 with its message', async () => {
    mockAuth.mockResolvedValue({ user: { email: ADMIN } });
    mockBuildView.mockRejectedValue(new ViewParamError('result filter is not available for this book'));
    const res = await call('book', '?book=t80&rmin=0&rmax=1');
    expect(res.status).toBe(400);
    expect((await res.json()).error).toBe('result filter is not available for this book');
  });

  it('7. any other failure: 500 without its message', async () => {
    mockAuth.mockResolvedValue({ user: { email: ADMIN } });
    vi.spyOn(console, 'error').mockImplementation(() => {});
    mockBuildView.mockRejectedValue(new Error('mongo password in a stack trace'));
    const res = await call('overview');
    expect(res.status).toBe(500);
    expect((await res.json()).error).toBe('Internal server error');
  });

  it('8. the route exports GET only: no POST, PUT, PATCH or DELETE handler exists', () => {
    const exported = Object.keys(route);
    for (const method of ['POST', 'PUT', 'PATCH', 'DELETE']) {
      expect(exported).not.toContain(method);
    }
  });
});

/** Every file of the web side of the trader: the route, the pages, the screens and the hook. */
function webFiles(): string[] {
  const roots = ['src/app/api/trader-view', 'src/app/(dashboard)/trader', 'src/components/trader-v2', 'src/hooks/useTraderView.ts'];
  const out: string[] = [];
  const walk = (p: string) => {
    let st;
    try {
      st = statSync(p);
    } catch {
      return;
    }
    if (st.isDirectory()) for (const f of readdirSync(p)) walk(join(p, f));
    else if (/\.(ts|tsx)$/.test(p) && !/\.test\.(ts|tsx)$/.test(p)) out.push(p);
  };
  roots.forEach(walk);
  return out;
}

describe('the web side of the trader cannot reach a control (owner: "no trade actions should happen in the website")', () => {
  it('9. no web file imports the trader command runner, the bearer route or a store writer, and none names a control command', () => {
    const files = webFiles();
    expect(files.length).toBeGreaterThan(0);
    const forbidden = [
      /@\/lib\/trader\/commands/,
      /runTraderCommand/,
      /\/api\/trader\//,
      /@\/lib\/trader\/(store|engine|execution)/,
      /['"`](pause|resume|kill|unkill|flatten|demo-halt|demo-flatten|demo-unhalt|live-halt|live-flatten|live-unhalt|signals-mute|signals-unmute|evaluate)['"`]/,
      /method:\s*['"`](POST|PUT|PATCH|DELETE)['"`]/i,
    ];
    for (const file of files) {
      const text = readFileSync(file, 'utf8');
      for (const re of forbidden) {
        expect({ file, pattern: String(re), match: re.test(text) }).toEqual({ file, pattern: String(re), match: false });
      }
    }
  });
});
