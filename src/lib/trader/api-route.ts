import { NextRequest, NextResponse } from 'next/server';
import { connectDB } from '@/lib/mongodb';
import { callerLabel, verifyTraderSecret } from './api-auth';
import { ApiCommandError, parseApiCommand, type TraderHttpMethod } from './api-core';
import { defaultTraderDeps, runTraderCommand, type TraderCliDeps } from './commands';

export interface TraderRouteContext {
  params: Promise<{ command: string }>;
}

export interface TraderRouteOptions {
  /** Defaults to defaultTraderDeps(). */
  deps?: TraderCliDeps;
  /** Defaults to connectDB from '@/lib/mongodb'. */
  connect?: () => Promise<unknown>;
}

/** The one way to build a trader route handler. Checks the secret before anything else. */
export function createTraderHandler(
  method: TraderHttpMethod,
  options?: TraderRouteOptions
): (req: NextRequest, ctx: TraderRouteContext) => Promise<NextResponse> {
  return async (req: NextRequest, ctx: TraderRouteContext): Promise<NextResponse> => {
    // 1. Secret check FIRST: before ctx.params, req.nextUrl, or connect()
    if (!verifyTraderSecret(req)) {
      return NextResponse.json(
        { error: 'Unauthorized' },
        { status: 401, headers: { 'Cache-Control': 'no-store' } }
      );
    }

    const deps = options?.deps ?? defaultTraderDeps();
    const connect = options?.connect ?? connectDB;

    let validatedCommandName: string | 'unparsed' = 'unparsed';
    try {
      const { command } = await ctx.params;
      const now = deps.now();
      const parsedCommand = parseApiCommand(command, method, req.nextUrl.searchParams, now);
      validatedCommandName = parsedCommand.name;

      await connect();
      const result = await runTraderCommand(
        { command: parsedCommand, caller: callerLabel(req) },
        deps,
        'api'
      );

      if (parsedCommand.name === 'explain' && result === null) {
        return NextResponse.json(
          { error: 'Order not found' },
          { status: 404, headers: { 'Cache-Control': 'no-store' } }
        );
      }

      return NextResponse.json(
        { data: result },
        { status: 200, headers: { 'Cache-Control': 'no-store' } }
      );
    } catch (err) {
      if (err instanceof ApiCommandError) {
        if (err.status === 404) {
          return NextResponse.json(
            { error: 'Unknown command' },
            { status: 404, headers: { 'Cache-Control': 'no-store' } }
          );
        }
        if (err.status === 405) {
          return NextResponse.json(
            { error: 'Method not allowed' },
            {
              status: 405,
              headers: {
                'Cache-Control': 'no-store',
                ...(err.allow && { Allow: err.allow }),
              },
            }
          );
        }
        if (err.status === 400) {
          return NextResponse.json(
            { error: 'Invalid request', issues: err.issues },
            { status: 400, headers: { 'Cache-Control': 'no-store' } }
          );
        }
      }

      console.error('trader api failed:', validatedCommandName, err);
      return NextResponse.json(
        { error: 'Internal error' },
        { status: 500, headers: { 'Cache-Control': 'no-store' } }
      );
    }
  };
}
