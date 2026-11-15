// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { NextRequest, NextResponse } from 'next/server';

const mocks = vi.hoisted(() => ({
  connectDB: vi.fn(),
  runTraderCommand: vi.fn(),
  defaultTraderDeps: vi.fn(),
}));

vi.mock('@/lib/mongodb', () => ({
  connectDB: (...args: unknown[]) => mocks.connectDB(...args),
}));

vi.mock('@/lib/trader/commands', () => ({
  runTraderCommand: (...args: unknown[]) => mocks.runTraderCommand(...args),
  defaultTraderDeps: (...args: unknown[]) => mocks.defaultTraderDeps(...args),
}));

describe('/api/trader/[command] route', () => {
  const TEST_SECRET = '0123456789012345678901234567890123456789'; // 40 chars
  const CRON_SECRET = 'abcdefabcdefabcdefabcdefabcdefabcdefabcd'; // 40 chars
  const authHeaders = { authorization: `Bearer ${TEST_SECRET}` };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubEnv('TRADER_API_SECRET', TEST_SECRET);
    vi.stubEnv('CRON_SECRET', CRON_SECRET);
    mocks.connectDB.mockResolvedValue(undefined);
    mocks.defaultTraderDeps.mockReturnValue({
      now: () => 1763208000000,
      fetchTop: vi.fn(),
      scoreBars: vi.fn(),
    });
    mocks.runTraderCommand.mockResolvedValue({ status: 'ok' });
  });

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  describe('A. The route wall', () => {
    function findRouteFiles(dir: string): string[] {
      const results: string[] = [];
      if (!fs.existsSync(dir)) return results;
      const entries = fs.readdirSync(dir, { withFileTypes: true });
      for (const entry of entries) {
        const fullPath = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          results.push(...findRouteFiles(fullPath));
        } else if (entry.isFile() && entry.name === 'route.ts') {
          results.push(fullPath);
        }
      }
      return results;
    }

    it('finds every route.ts under src/app/api/trader/ and proves each handler enforces the wall', async () => {
      const traderDir = path.resolve(process.cwd(), 'src/app/api/trader');
      const routeFiles = findRouteFiles(traderDir);
      expect(routeFiles.length).toBeGreaterThan(0);

      const disallowedMethods = ['PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'];

      for (const file of routeFiles) {
        const source = fs.readFileSync(file, 'utf8');
        expect(source).toContain('createTraderHandler');

        const mod = (await import(file)) as Record<string, unknown>;

        for (const disallowed of disallowedMethods) {
          expect(mod[disallowed]).toBeUndefined();
        }

        const methodsToTest = ['GET', 'POST'] as const;
        // A route file that exports no handler at all would pass the loop below without a check.
        expect(methodsToTest.some((m) => typeof mod[m] === 'function')).toBe(true);
        for (const method of methodsToTest) {
          const handler = mod[method] as
            | ((req: NextRequest, ctx: { params: Promise<{ command: string }> }) => Promise<NextResponse>)
            | undefined;
          if (!handler) continue;

          // 1. No Authorization header
          {
            const thenFn = vi.fn();
            const fakeCtx = {
              params: { then: thenFn } as unknown as Promise<{ command: string }>,
            };
            const req = new NextRequest('http://localhost/api/trader/status', { method });
            const res = await handler(req, fakeCtx);
            expect(res.status).toBe(401);
            expect(await res.json()).toEqual({ error: 'Unauthorized' });
            expect(res.headers.get('Cache-Control')).toBe('no-store');
            expect(mocks.runTraderCommand).not.toHaveBeenCalled();
            expect(mocks.connectDB).not.toHaveBeenCalled();
            expect(thenFn).not.toHaveBeenCalled();
          }

          // 2. Authorization: Bearer <wrong value of the same length>
          {
            const thenFn = vi.fn();
            const fakeCtx = {
              params: { then: thenFn } as unknown as Promise<{ command: string }>,
            };
            const req = new NextRequest('http://localhost/api/trader/status', {
              method,
              headers: { authorization: `Bearer ${'x'.repeat(40)}` },
            });
            const res = await handler(req, fakeCtx);
            expect(res.status).toBe(401);
            expect(await res.json()).toEqual({ error: 'Unauthorized' });
            expect(res.headers.get('Cache-Control')).toBe('no-store');
            expect(mocks.runTraderCommand).not.toHaveBeenCalled();
            expect(mocks.connectDB).not.toHaveBeenCalled();
            expect(thenFn).not.toHaveBeenCalled();
          }

          // 3. Authorization: Bearer <the CRON_SECRET value>
          {
            const thenFn = vi.fn();
            const fakeCtx = {
              params: { then: thenFn } as unknown as Promise<{ command: string }>,
            };
            const req = new NextRequest('http://localhost/api/trader/status', {
              method,
              headers: { authorization: `Bearer ${CRON_SECRET}` },
            });
            const res = await handler(req, fakeCtx);
            expect(res.status).toBe(401);
            expect(await res.json()).toEqual({ error: 'Unauthorized' });
            expect(res.headers.get('Cache-Control')).toBe('no-store');
            expect(mocks.runTraderCommand).not.toHaveBeenCalled();
            expect(mocks.connectDB).not.toHaveBeenCalled();
            expect(thenFn).not.toHaveBeenCalled();
          }

          // 4. The right header while TRADER_API_SECRET is unset
          {
            vi.stubEnv('TRADER_API_SECRET', '');
            const thenFn = vi.fn();
            const fakeCtx = {
              params: { then: thenFn } as unknown as Promise<{ command: string }>,
            };
            const req = new NextRequest('http://localhost/api/trader/status', {
              method,
              headers: { authorization: `Bearer ${TEST_SECRET}` },
            });
            const res = await handler(req, fakeCtx);
            expect(res.status).toBe(401);
            expect(await res.json()).toEqual({ error: 'Unauthorized' });
            expect(res.headers.get('Cache-Control')).toBe('no-store');
            expect(mocks.runTraderCommand).not.toHaveBeenCalled();
            expect(mocks.connectDB).not.toHaveBeenCalled();
            expect(thenFn).not.toHaveBeenCalled();
            vi.stubEnv('TRADER_API_SECRET', TEST_SECRET);
          }
        }
      }
    });
  });

  describe('B. With the right header', () => {
    it('1. GET /api/trader/status: 200, returns data, connects DB before running command', async () => {
      const { GET } = await import('./route');

      const callOrder: string[] = [];
      mocks.connectDB.mockImplementation(async () => {
        callOrder.push('connectDB');
      });
      mocks.runTraderCommand.mockImplementation(async () => {
        callOrder.push('runTraderCommand');
        return { engineState: 'running' };
      });

      const req = new NextRequest('http://localhost/api/trader/status', {
        method: 'GET',
        headers: authHeaders,
      });
      const res = await GET(req, { params: Promise.resolve({ command: 'status' }) });

      expect(res.status).toBe(200);
      expect(await res.json()).toEqual({ data: { engineState: 'running' } });
      expect(callOrder).toEqual(['connectDB', 'runTraderCommand']);
      expect(mocks.runTraderCommand).toHaveBeenCalledWith(
        { command: { name: 'status' }, caller: 'api' },
        expect.any(Object),
        'api'
      );
      expect(res.headers.get('Cache-Control')).toBe('no-store');
    });

    it('2. Caller label extraction: valid header passes through, reserved or invalid fall back to api', async () => {
      const { GET } = await import('./route');

      // owner-phone
      {
        mocks.runTraderCommand.mockClear();
        const req = new NextRequest('http://localhost/api/trader/status', {
          method: 'GET',
          headers: { ...authHeaders, 'x-trader-caller': 'owner-phone' },
        });
        await GET(req, { params: Promise.resolve({ command: 'status' }) });
        expect(mocks.runTraderCommand).toHaveBeenCalledWith(
          expect.objectContaining({ caller: 'owner-phone' }),
          expect.any(Object),
          'api'
        );
      }

      // reserved labels or bad label
      for (const bad of ['engine', 'API', 'cli', 'bad label!']) {
        mocks.runTraderCommand.mockClear();
        const req = new NextRequest('http://localhost/api/trader/status', {
          method: 'GET',
          headers: { ...authHeaders, 'x-trader-caller': bad },
        });
        await GET(req, { params: Promise.resolve({ command: 'status' }) });
        expect(mocks.runTraderCommand).toHaveBeenCalledWith(
          expect.objectContaining({ caller: 'api' }),
          expect.any(Object),
          'api'
        );
      }
    });

    it('3. GET /api/trader/positions?book=control&limit=5 parses command correctly', async () => {
      const { GET } = await import('./route');
      const req = new NextRequest('http://localhost/api/trader/positions?book=control&limit=5', {
        method: 'GET',
        headers: authHeaders,
      });
      const res = await GET(req, { params: Promise.resolve({ command: 'positions' }) });

      expect(res.status).toBe(200);
      expect(mocks.runTraderCommand).toHaveBeenCalledWith(
        { command: { name: 'positions', book: 'control', limit: 5 }, caller: 'api' },
        expect.any(Object),
        'api'
      );
      expect(res.headers.get('Cache-Control')).toBe('no-store');
    });

    it('4. POST /api/trader/kill succeeds; GET /kill and POST /status 405 with Allow header', async () => {
      const { GET, POST } = await import('./route');

      // POST /kill
      const reqKill = new NextRequest('http://localhost/api/trader/kill', {
        method: 'POST',
        headers: authHeaders,
      });
      const resKill = await POST(reqKill, { params: Promise.resolve({ command: 'kill' }) });
      expect(resKill.status).toBe(200);
      expect(mocks.runTraderCommand).toHaveBeenCalledWith(
        expect.objectContaining({ command: { name: 'kill' } }),
        expect.any(Object),
        'api'
      );

      // GET /kill -> 405 Allow: POST
      mocks.runTraderCommand.mockClear();
      mocks.connectDB.mockClear();
      const reqGetKill = new NextRequest('http://localhost/api/trader/kill', {
        method: 'GET',
        headers: authHeaders,
      });
      const resGetKill = await GET(reqGetKill, { params: Promise.resolve({ command: 'kill' }) });
      expect(resGetKill.status).toBe(405);
      expect(resGetKill.headers.get('Allow')).toBe('POST');
      expect(await resGetKill.json()).toEqual({ error: 'Method not allowed' });
      expect(mocks.runTraderCommand).not.toHaveBeenCalled();
      expect(mocks.connectDB).not.toHaveBeenCalled();

      // POST /status -> 405 Allow: GET
      const reqPostStatus = new NextRequest('http://localhost/api/trader/status', {
        method: 'POST',
        headers: authHeaders,
      });
      const resPostStatus = await POST(reqPostStatus, {
        params: Promise.resolve({ command: 'status' }),
      });
      expect(resPostStatus.status).toBe(405);
      expect(resPostStatus.headers.get('Allow')).toBe('GET');
      expect(await resPostStatus.json()).toEqual({ error: 'Method not allowed' });
      expect(mocks.runTraderCommand).not.toHaveBeenCalled();
      expect(mocks.connectDB).not.toHaveBeenCalled();
    });

    it('5. GET /api/trader/nope returns 404 without connecting DB or running command', async () => {
      const { GET } = await import('./route');
      const req = new NextRequest('http://localhost/api/trader/nope', {
        method: 'GET',
        headers: authHeaders,
      });
      const res = await GET(req, { params: Promise.resolve({ command: 'nope' }) });

      expect(res.status).toBe(404);
      expect(await res.json()).toEqual({ error: 'Unknown command' });
      expect(mocks.connectDB).not.toHaveBeenCalled();
      expect(mocks.runTraderCommand).not.toHaveBeenCalled();
      expect(res.headers.get('Cache-Control')).toBe('no-store');
    });

    it('6. GET /api/trader/scores?symbol=btcusdt returns 400 Invalid request without echoing bad input', async () => {
      const { GET } = await import('./route');
      const req = new NextRequest('http://localhost/api/trader/scores?symbol=btcusdt', {
        method: 'GET',
        headers: authHeaders,
      });
      const res = await GET(req, { params: Promise.resolve({ command: 'scores' }) });

      expect(res.status).toBe(400);
      const bodyText = await res.text();
      expect(bodyText).not.toContain('btcusdt');
      const json = JSON.parse(bodyText);
      expect(json.error).toBe('Invalid request');
      expect(json.issues).toBeDefined();
      expect(mocks.connectDB).not.toHaveBeenCalled();
      expect(mocks.runTraderCommand).not.toHaveBeenCalled();
      expect(res.headers.get('Cache-Control')).toBe('no-store');
    });

    it('7. GET /api/trader/explain?orderId=o1 with mock returning null returns 404 Order not found', async () => {
      const { GET } = await import('./route');
      mocks.runTraderCommand.mockResolvedValueOnce(null);

      const req = new NextRequest('http://localhost/api/trader/explain?orderId=o1', {
        method: 'GET',
        headers: authHeaders,
      });
      const res = await GET(req, { params: Promise.resolve({ command: 'explain' }) });

      expect(res.status).toBe(404);
      expect(await res.json()).toEqual({ error: 'Order not found' });
      expect(res.headers.get('Cache-Control')).toBe('no-store');
    });

    it('8. Thrown errors return 500 without leaking error details, and log with console.error', async () => {
      const { GET } = await import('./route');
      const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      const errorsToThrow = [
        new Error('E11000 secret-detail'),
        new TypeError('x secret-detail'),
        new RangeError('y secret-detail'),
      ];

      for (const err of errorsToThrow) {
        consoleErrorSpy.mockClear();
        mocks.runTraderCommand.mockRejectedValueOnce(err);

        const req = new NextRequest('http://localhost/api/trader/status', {
          method: 'GET',
          headers: authHeaders,
        });
        const res = await GET(req, { params: Promise.resolve({ command: 'status' }) });

        expect(res.status).toBe(500);
        const text = await res.text();
        expect(text).not.toContain('secret-detail');
        expect(JSON.parse(text)).toEqual({ error: 'Internal error' });
        expect(consoleErrorSpy).toHaveBeenCalledTimes(1);
        expect(consoleErrorSpy).toHaveBeenCalledWith('trader api failed:', 'status', err);
        expect(res.headers.get('Cache-Control')).toBe('no-store');
      }

      consoleErrorSpy.mockRestore();
    });

    it('9. connectDB rejecting returns 500 and does not call runTraderCommand', async () => {
      const { GET } = await import('./route');
      const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      mocks.connectDB.mockRejectedValueOnce(new Error('db connection error'));

      const req = new NextRequest('http://localhost/api/trader/status', {
        method: 'GET',
        headers: authHeaders,
      });
      const res = await GET(req, { params: Promise.resolve({ command: 'status' }) });

      expect(res.status).toBe(500);
      expect(await res.json()).toEqual({ error: 'Internal error' });
      expect(mocks.runTraderCommand).not.toHaveBeenCalled();
      expect(consoleErrorSpy).toHaveBeenCalledTimes(1);

      consoleErrorSpy.mockRestore();
    });

    it('10. POST with JSON body to /api/trader/kill ignores the body and executes kill command', async () => {
      const { POST } = await import('./route');
      const req = new NextRequest('http://localhost/api/trader/kill', {
        method: 'POST',
        headers: { ...authHeaders, 'content-type': 'application/json' },
        body: JSON.stringify({ paused: false, killed: false }),
      });
      const res = await POST(req, { params: Promise.resolve({ command: 'kill' }) });

      expect(res.status).toBe(200);
      expect(mocks.runTraderCommand).toHaveBeenCalledWith(
        expect.objectContaining({ command: { name: 'kill' } }),
        expect.any(Object),
        'api'
      );
      expect(res.headers.get('Cache-Control')).toBe('no-store');
    });

    it('11. Every response carries Cache-Control: no-store', async () => {
      const { GET } = await import('./route');
      const req = new NextRequest('http://localhost/api/trader/status', {
        method: 'GET',
        headers: authHeaders,
      });
      const res = await GET(req, { params: Promise.resolve({ command: 'status' }) });
      expect(res.headers.get('Cache-Control')).toBe('no-store');
    });
  });
});
