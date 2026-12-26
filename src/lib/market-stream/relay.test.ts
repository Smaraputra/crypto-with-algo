// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';

const { mockAuth } = vi.hoisted(() => ({ mockAuth: vi.fn() }));
vi.mock('@/lib/auth', () => ({ auth: mockAuth }));

import { createStreamRelayHandler, MAX_UNREAD_BYTES } from './relay';
import { STREAM_SLOT_LIMITS, StreamSlots } from './stream-slots';

class FakeWebSocket {
  close = vi.fn();
  private listeners = new Map<string, Array<(event: unknown) => void>>();
  addEventListener(type: string, listener: (event: unknown) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  emit(type: string, event: unknown = {}) {
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }
}

let sockets: FakeWebSocket[] = [];

function relay(openPerUser = 1) {
  return createStreamRelayHandler({
    envVar: 'UNSET_RELAY_BASE',
    defaultBase: 'wss://upstream.test',
    slots: new StreamSlots({
      openPerUser,
      openTotal: 100,
      newPerUser: 100,
      newTotal: 100,
      windowMs: 60_000,
    }),
  });
}

const request = (signal?: AbortSignal) =>
  new NextRequest('http://localhost/api/stream?streams=btcusdt@ticker', { signal });

/** The reconnect delay a browser is left with after reading the whole stream. */
const lastRetry = (text: string) => Number([...text.matchAll(/^retry: (\d+)$/gm)].at(-1)?.[1]);

beforeEach(() => {
  sockets = [];
  mockAuth.mockResolvedValue({ user: { id: 'user-1' } });
  vi.stubGlobal('WebSocket', function () {
    const socket = new FakeWebSocket();
    sockets.push(socket);
    return socket;
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('stream relay limits', () => {
  it('answers 429 with Retry-After over the limit and opens no Binance connection', async () => {
    const GET = relay();
    expect((await GET(request())).status).toBe(200);

    const refused = await GET(request());
    expect(refused.status).toBe(429);
    expect(Number(refused.headers.get('Retry-After'))).toBeGreaterThan(0);
    expect(sockets).toHaveLength(1);
  });

  it('does not let one user use up the slots of another', async () => {
    const GET = relay();
    await GET(request());
    mockAuth.mockResolvedValue({ user: { id: 'user-2' } });
    expect((await GET(request())).status).toBe(200);
  });

  it('frees the slot when the browser disconnects', async () => {
    const GET = relay();
    const controller = new AbortController();
    await GET(request(controller.signal));
    controller.abort();
    expect((await GET(request())).status).toBe(200);
  });

  it('frees the slot when the response body is cancelled', async () => {
    const GET = relay();
    const res = await GET(request());
    await res.body!.cancel();
    expect(sockets[0].close).toHaveBeenCalled();
    expect((await GET(request())).status).toBe(200);
  });

  it('frees the slot when Binance closes the connection', async () => {
    const GET = relay();
    await GET(request());
    sockets[0].emit('close');
    expect((await GET(request())).status).toBe(200);
  });

  it('frees the slot when the connection cannot be created', async () => {
    const GET = relay();
    vi.stubGlobal('WebSocket', function () {
      throw new SyntaxError('bad url');
    });
    expect((await GET(request())).status).toBe(502);
    vi.stubGlobal('WebSocket', function () {
      return new FakeWebSocket();
    });
    expect((await GET(request())).status).toBe(200);
  });

  it('drops a browser that stops reading instead of buffering without end', async () => {
    const GET = relay();
    const res = await GET(request());
    const frame = 'x'.repeat(64 * 1024);
    const frames = Math.ceil(MAX_UNREAD_BYTES / frame.length) + 2;
    for (let i = 0; i < frames; i++) sockets[0].emit('message', { data: frame });

    expect(sockets[0].close).toHaveBeenCalled();
    await expect(res.body!.getReader().read()).rejects.toThrow('too slow');
    expect((await GET(request())).status).toBe(200);
  });

  it('answers a HEAD request without taking a slot or a Binance connection', async () => {
    const GET = relay();
    // Next answers HEAD with the GET handler and never reads or cancels the body.
    const head = await GET(
      new NextRequest('http://localhost/api/stream?streams=btcusdt@ticker', { method: 'HEAD' })
    );
    expect(head.status).toBe(405);
    expect(head.headers.get('Allow')).toBe('GET');
    expect(sockets).toHaveLength(0);
    expect((await GET(request())).status).toBe(200);
  });

  it('asks the browser to wait longer after a connection that never delivered', async () => {
    const failed = await relay()(request());
    sockets[0].emit('close');
    expect(lastRetry(await failed.text())).toBe(30_000);

    const worked = await relay()(request());
    sockets[1].emit('message', { data: '{"stream":"btcusdt@ticker","data":{}}' });
    sockets[1].emit('close');
    expect(lastRetry(await worked.text())).toBe(3_000);
  });

  it('counts the spot and the perp relay together when no counter is given', async () => {
    const options = { envVar: 'UNSET_RELAY_BASE', defaultBase: 'wss://upstream.test' };
    const [spot, perp] = [createStreamRelayHandler(options), createStreamRelayHandler(options)];
    mockAuth.mockResolvedValue({ user: { id: 'shared-counter-user' } });
    const statuses: number[] = [];
    for (let i = 0; i < STREAM_SLOT_LIMITS.openPerUser; i++) {
      statuses.push((await (i % 2 ? spot : perp)(request())).status);
    }
    expect(new Set(statuses)).toEqual(new Set([200]));
    expect((await spot(request())).status).toBe(429);
    expect((await perp(request())).status).toBe(429);
    sockets.forEach((socket) => socket.emit('close'));
  });

  it('keeps a place for the admin when the site is full', async () => {
    const GET = createStreamRelayHandler({
      envVar: 'UNSET_RELAY_BASE',
      defaultBase: 'wss://upstream.test',
      slots: new StreamSlots({ ...STREAM_SLOT_LIMITS, openTotal: 1 }),
    });
    expect((await GET(request())).status).toBe(200);
    mockAuth.mockResolvedValue({ user: { id: 'user-2', isAdmin: false } });
    expect((await GET(request())).status).toBe(429);
    mockAuth.mockResolvedValue({ user: { id: 'admin-1', isAdmin: true } });
    expect((await GET(request())).status).toBe(200);
  });
});
