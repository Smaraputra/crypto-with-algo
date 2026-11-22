import { NextResponse } from 'next/server';
import { adminApiGuard } from '@/lib/access/api-guard';
import { connectDB } from '@/lib/mongodb';
import { SignalTemplate } from '@/lib/models/signal-template';

/**
 * GET /api/signal-templates
 * List all active signal templates
 */
export async function GET() {
  const denied = await adminApiGuard();
  if (denied) return denied;

  try {
    await connectDB();

    const templates = await SignalTemplate.find({ active: true })
      .sort({ tradingStyle: 1 })
      .lean();

    return NextResponse.json({ templates });
  } catch (error) {
    console.error('Failed to fetch signal templates:', error instanceof Error ? error.message : 'Unknown error');
    return NextResponse.json(
      { error: 'Failed to fetch signal templates' },
      { status: 500 }
    );
  }
}
