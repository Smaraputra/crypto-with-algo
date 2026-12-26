/**
 * Server-Sent Events relay for Binance market streams.
 *
 * Why this relay exists:
 * The owner's ISP blocks direct browser access to Binance endpoints.
 * The server VPS can reach Binance directly, so these routes connect to
 * the Binance WebSocket stream upstream and relay market data frames
 * down to the browser as Server-Sent Events from the app's own origin.
 *
 * Architecture and lifecycle:
 * - One upstream WebSocket connection per browser client, inside the limits of
 *   stream-slots.ts: over them the browser gets 429 and retries with a backoff.
 * - A browser that stops reading is dropped once MAX_UNREAD_BYTES wait for it.
 * - Heartbeat: sends SSE comment ping (: ping\n\n) every 15,000 ms to prevent
 *   Cloudflare, reverse proxies, and firewalls from dropping idle streams.
 * - Upstream lifetime: Binance closes raw WebSocket connections after 24 hours.
 *   When the upstream socket closes or errors, this route emits an
 *   upstream-closed event and terminates the SSE stream, allowing the
 *   browser EventSource to reconnect cleanly using the configured retry delay.
 *   A connection that never delivered a frame asks for a longer delay first.
 */

import { NextRequest, NextResponse } from 'next/server';
import { auth } from '@/lib/auth';
import {
  parseStreams,
  upstreamUrl,
  sseData,
  SSE_PING,
} from './streams';
import { sharedStreamSlots, type StreamSlots } from './stream-slots';

export interface RelayOptions {
  envVar: string;
  defaultBase: string;
  /** Defaults to the counter all relays of this process share. */
  slots?: StreamSlots;
}

const HEARTBEAT_INTERVAL_MS = 15000;
/** Frames held for a browser that reads too slowly before it is dropped. */
export const MAX_UNREAD_BYTES = 1024 * 1024;
const RETRY_FRAME = 'retry: 3000\n\n';
/** Sent when Binance never delivered: retrying every 3 s would use up the user's connections. */
const RETRY_LATER = 'retry: 30000\n';
const UPSTREAM_CLOSED_FRAME = 'event: upstream-closed\ndata: {}\n\n';

export function createStreamRelayHandler(
  options: RelayOptions
): (req: NextRequest) => Promise<Response> {
  return async function GET(req: NextRequest): Promise<Response> {
    // Next answers HEAD with this handler and drops the body without cancelling
    // it, so the Binance connection and its slot would stay open for a day.
    if (req.method === 'HEAD') {
      return new Response(null, { status: 405, headers: { Allow: 'GET' } });
    }

    const session = await auth();
    if (!session?.user?.id) {
      return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
    }

    const parsed = parseStreams(req.nextUrl.searchParams.get('streams'));
    if (!parsed.ok) {
      return NextResponse.json({ error: parsed.error }, { status: 400 });
    }

    const { id: userId, isAdmin } = session.user;
    const slots = options.slots ?? sharedStreamSlots();
    const slot = slots.acquire(userId, Date.now(), { isAdmin });
    if (!slot.ok) {
      return NextResponse.json(
        { error: slot.reason },
        { status: 429, headers: { 'Retry-After': String(slot.retryAfterSeconds) } }
      );
    }

    const releaseSlot = slot.release;

    const base = process.env[options.envVar] || options.defaultBase;
    let ws: WebSocket;
    try {
      ws = new WebSocket(upstreamUrl(base, parsed.streams));
    } catch (error) {
      releaseSlot();
      console.error('Market stream connection failed:', error);
      return NextResponse.json({ error: 'Live data is unavailable' }, { status: 502 });
    }

    const encoder = new TextEncoder();
    let closed = false;
    let delivered = false;
    let intervalId: ReturnType<typeof setInterval> | null = null;
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;

    /** Ends both sides once and frees the slot. An error also drops what is still queued. */
    function finish(error?: Error) {
      if (closed) return;
      closed = true;
      if (intervalId !== null) clearInterval(intervalId);
      releaseSlot();
      try {
        ws.close();
      } catch {
        // already closed
      }
      try {
        if (error) streamController?.error(error);
        else streamController?.close();
      } catch {
        // the browser side is already gone
      }
    }

    function send(data: string) {
      if (closed || !streamController) return;
      if ((streamController.desiredSize ?? 0) <= 0) {
        finish(new Error('The browser reads the stream too slowly'));
        return;
      }
      streamController.enqueue(encoder.encode(data));
    }

    const onUpstreamEnd = () => {
      send(delivered ? UPSTREAM_CLOSED_FRAME : RETRY_LATER + UPSTREAM_CLOSED_FRAME);
      finish();
    };
    ws.addEventListener('message', (event: MessageEvent | { data: unknown }) => {
      delivered = true;
      send(sseData(String(event.data)));
    });
    ws.addEventListener('close', onUpstreamEnd);
    ws.addEventListener('error', onUpstreamEnd);

    if (req.signal.aborted) finish();
    else req.signal.addEventListener('abort', () => finish(), { once: true });

    const stream = new ReadableStream<Uint8Array>(
      {
        start(controller) {
          streamController = controller;
          if (closed) {
            controller.close();
            return;
          }
          send(RETRY_FRAME);
          intervalId = setInterval(() => send(SSE_PING), HEARTBEAT_INTERVAL_MS);
        },
        cancel() {
          finish();
        },
      },
      new ByteLengthQueuingStrategy({ highWaterMark: MAX_UNREAD_BYTES })
    );

    return new Response(stream, {
      status: 200,
      headers: {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache, no-transform',
        'Connection': 'keep-alive',
        'X-Accel-Buffering': 'no',
      },
    });
  };
}
