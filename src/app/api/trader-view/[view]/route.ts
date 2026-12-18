import { NextRequest, NextResponse } from 'next/server';
import { adminAuthError, adminAuthStatus, requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { ViewParamError, buildView, isTraderView } from '@/lib/trader/web/views';

export const dynamic = 'force-dynamic';

const HEADERS = { 'Cache-Control': 'private, no-store' };

interface RouteContext {
  params: Promise<{ view: string }>;
}

/**
 * The read-only data of the /trader pages, for the admin's own session. GET only: the website never
 * changes the trader (owner 2026-11-21). The bearer controls under /api/trader are a separate route for
 * AI sessions and are not reachable from here.
 */
export async function GET(req: NextRequest, ctx: RouteContext): Promise<NextResponse> {
  const admin = await requireAdmin();
  if (!admin.ok) {
    return NextResponse.json(adminAuthError(admin), { status: adminAuthStatus(admin), headers: HEADERS });
  }

  const { view } = await ctx.params;
  if (!isTraderView(view)) {
    return NextResponse.json({ error: 'Not found' }, { status: 404, headers: HEADERS });
  }

  try {
    await connectDB();
    const data = await buildView(view, req.nextUrl.searchParams);
    return NextResponse.json({ data }, { status: 200, headers: HEADERS });
  } catch (err) {
    if (err instanceof ViewParamError) {
      return NextResponse.json({ error: err.message }, { status: 400, headers: HEADERS });
    }
    console.error('trader-view failed', view, err);
    return NextResponse.json({ error: 'Internal server error' }, { status: 500, headers: HEADERS });
  }
}
