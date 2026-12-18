// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';

vi.mock('@/lib/auth', () => ({
  auth: vi.fn(),
}));

vi.mock('@/lib/mongodb', () => ({
  connectDB: vi.fn(),
}));

vi.mock('@/lib/models/journal-entry', () => ({
  JournalEntry: {
    findOne: vi.fn(),
    findOneAndUpdate: vi.fn(),
    findOneAndDelete: vi.fn(),
  },
  POSITION_ACTIONS: ['buy', 'sell'],
  isPositionAction: (action: string | null | undefined) => action === 'buy' || action === 'sell',
}));

vi.mock('@/lib/journal/screenshots', () => ({
  deleteScreenshotFile: vi.fn(),
}));

import { GET, PATCH, DELETE } from './route';
import { auth } from '@/lib/auth';
import { JournalEntry } from '@/lib/models/journal-entry';
import { deleteScreenshotFile } from '@/lib/journal/screenshots';

const mockSession = { user: { id: 'user-1', email: 'admin@example.com' } };
const params = Promise.resolve({ id: 'journal-1' });
const defaultCreatedAt = new Date('2026-01-01T00:00:00.000Z');

function makeRequest(method: string, body?: unknown): NextRequest {
  if (body) {
    return new NextRequest('http://localhost/api/journal/journal-1', {
      method,
      body: JSON.stringify(body),
      headers: { 'Content-Type': 'application/json' },
    });
  }
  return new NextRequest('http://localhost/api/journal/journal-1', { method });
}

process.env.ADMIN_EMAIL = 'admin@example.com';

beforeEach(() => {
  vi.clearAllMocks();
});

describe('GET /api/journal/[id]', () => {
  it('returns 401 when unauthenticated', async () => {
    vi.mocked(auth).mockResolvedValue(null as never);
    const res = await GET(makeRequest('GET'), { params });
    expect(res.status).toBe(401);
  });

  it('returns serialized entry', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      symbol: 'BTCUSDT',
      createdAt: defaultCreatedAt,
    } as never);

    const res = await GET(makeRequest('GET'), { params });
    expect(res.status).toBe(200);
    const data = await res.json();
    expect(data.entry.symbol).toBe('BTCUSDT');
    expect(new Date(data.entry.enteredAt).getTime()).toBe(defaultCreatedAt.getTime());
    expect(data.entry.exitedAt).toBeNull();
  });

  it('returns 404 when not found', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue(null);

    const res = await GET(makeRequest('GET'), { params });
    expect(res.status).toBe(404);
  });
});

describe('PATCH /api/journal/[id]', () => {
  it('returns 401 when unauthenticated', async () => {
    vi.mocked(auth).mockResolvedValue(null as never);
    const res = await PATCH(makeRequest('PATCH', { notes: 'updated' }), { params });
    expect(res.status).toBe(401);
  });

  it('updates entry and serializes result', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      lessonsLearned: '',
      reviewedAt: null,
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      notes: 'updated',
      createdAt: defaultCreatedAt,
    } as never);

    const res = await PATCH(makeRequest('PATCH', { notes: 'updated' }), { params });
    expect(res.status).toBe(200);
    const data = await res.json();
    expect(data.entry.notes).toBe('updated');
    expect(data.entry.enteredAt).toBeDefined();
    expect(data.entry.exitedAt).toBeNull();
  });

  it('returns 404 when not found', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue(null);

    const res = await PATCH(makeRequest('PATCH', { notes: 'updated' }), { params });
    expect(res.status).toBe(404);
  });

  it('returns 400 for invalid update', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    const res = await PATCH(makeRequest('PATCH', { exitPrice: -100 }), { params });
    expect(res.status).toBe(400);
  });

  it('auto-computes P&L for buy action', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: 40000,
      action: 'buy',
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      exitPrice: 44000,
      outcomePnlPercent: 10,
      createdAt: defaultCreatedAt,
    } as never);

    await PATCH(makeRequest('PATCH', { exitPrice: 44000 }), { params });
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      expect.objectContaining({ outcomePnlPercent: 10 }),
      { returnDocument: 'after' }
    );
  });

  it('auto-computes P&L for sell action (inverted)', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: 2200,
      action: 'sell',
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      exitPrice: 2100,
      outcomePnlPercent: expect.any(Number),
      createdAt: defaultCreatedAt,
    } as never);

    await PATCH(makeRequest('PATCH', { exitPrice: 2100 }), { params });
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      expect.objectContaining({
        outcomePnlPercent: expect.closeTo(4.545, 2),
      }),
      { returnDocument: 'after' }
    );
  });

  it('recomputes outcomePnlPercent when editing entryPrice for a closed buy', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: 40000,
      exitPrice: 50000,
      action: 'buy',
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: 45000,
      exitPrice: 50000,
      outcomePnlPercent: ((50000 - 45000) / 45000) * 100,
      createdAt: defaultCreatedAt,
    } as never);

    await PATCH(makeRequest('PATCH', { entryPrice: 45000 }), { params });
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      expect.objectContaining({
        entryPrice: 45000,
        outcomePnlPercent: expect.closeTo(11.11, 2),
      }),
      { returnDocument: 'after' }
    );
  });

  it('allows setting exitPrice when entryPrice is provided in the same PATCH', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: null,
      action: 'buy',
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: 40000,
      exitPrice: 44000,
      outcomePnlPercent: 10,
      createdAt: defaultCreatedAt,
    } as never);

    const res = await PATCH(
      makeRequest('PATCH', { entryPrice: 40000, exitPrice: 44000 }),
      { params }
    );
    expect(res.status).toBe(200);
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      expect.objectContaining({
        entryPrice: 40000,
        exitPrice: 44000,
        outcomePnlPercent: 10,
      }),
      { returnDocument: 'after' }
    );
  });

  it('returns 400 when setting exitPrice on entry without entryPrice', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: null,
      action: 'buy',
      createdAt: defaultCreatedAt,
    } as never);

    const res = await PATCH(makeRequest('PATCH', { exitPrice: 44000 }), { params });
    expect(res.status).toBe(400);
    const data = await res.json();
    expect(data.error).toContain('entry price');
    expect(JournalEntry.findOneAndUpdate).not.toHaveBeenCalled();
  });

  it('rejects exitedAt before enteredAt with 400', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      action: 'buy',
      enteredAt: new Date('2026-01-10T12:00:00.000Z'),
      createdAt: defaultCreatedAt,
    } as never);

    const res = await PATCH(
      makeRequest('PATCH', { exitedAt: '2026-01-10T11:00:00.000Z' }),
      { params }
    );
    expect(res.status).toBe(400);
    const data = await res.json();
    expect(data.error).toBe('Exited at must be after entered at.');
  });

  it('rejects exitedAt on a skip with 400', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      action: 'skip',
      createdAt: defaultCreatedAt,
    } as never);

    const res = await PATCH(
      makeRequest('PATCH', { exitedAt: '2026-01-10T15:00:00.000Z' }),
      { params }
    );
    expect(res.status).toBe(400);
    const data = await res.json();
    expect(data.error).toBe('Only a buy or sell can have an exit time.');
  });

  it('rejects exitedAt on a hold with 400', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      action: 'hold',
      createdAt: defaultCreatedAt,
    } as never);

    const res = await PATCH(
      makeRequest('PATCH', { exitedAt: '2026-01-10T15:00:00.000Z' }),
      { params }
    );
    expect(res.status).toBe(400);
    const data = await res.json();
    expect(data.error).toBe('Only a buy or sell can have an exit time.');
  });

  it('does not compute P&L for hold action', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: 40000,
      action: 'hold',
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      exitPrice: 44000,
      createdAt: defaultCreatedAt,
    } as never);

    await PATCH(makeRequest('PATCH', { exitPrice: 44000 }), { params });
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      expect.not.objectContaining({ outcomePnlPercent: expect.anything() }),
      { returnDocument: 'after' }
    );
  });

  it('does not compute P&L for skip action', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      entryPrice: 40000,
      action: 'skip',
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      exitPrice: 44000,
      createdAt: defaultCreatedAt,
    } as never);

    await PATCH(makeRequest('PATCH', { exitPrice: 44000 }), { params });
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      expect.not.objectContaining({ outcomePnlPercent: expect.anything() }),
      { returnDocument: 'after' }
    );
  });

  it('pushes previous review to reviewHistory when updating lessonsLearned', async () => {
    const existingReviewedAt = new Date('2025-01-15T00:00:00Z');
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      lessonsLearned: 'First review',
      reviewedAt: existingReviewedAt,
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      lessonsLearned: 'Second review',
      reviewHistory: [{ lessonsLearned: 'First review', reviewedAt: existingReviewedAt }],
      createdAt: defaultCreatedAt,
    } as never);

    const res = await PATCH(
      makeRequest('PATCH', { lessonsLearned: 'Second review', reviewedAt: new Date().toISOString() }),
      { params }
    );
    expect(res.status).toBe(200);
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      {
        $set: expect.objectContaining({ lessonsLearned: 'Second review' }),
        $push: {
          reviewHistory: {
            lessonsLearned: 'First review',
            reviewedAt: existingReviewedAt,
          },
        },
      },
      { returnDocument: 'after' }
    );
  });

  it('does not push reviewHistory on first review', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      lessonsLearned: '',
      reviewedAt: null,
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      lessonsLearned: 'First review',
      createdAt: defaultCreatedAt,
    } as never);

    await PATCH(
      makeRequest('PATCH', { lessonsLearned: 'First review', reviewedAt: new Date().toISOString() }),
      { params }
    );
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      expect.objectContaining({ lessonsLearned: 'First review' }),
      { returnDocument: 'after' }
    );
    const updateArg = vi.mocked(JournalEntry.findOneAndUpdate).mock.calls[0][1] as Record<string, unknown>;
    expect(updateArg.$push).toBeUndefined();
  });

  it('updates new fields (tags, lessonsLearned)', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOne).mockResolvedValue({
      _id: 'journal-1',
      lessonsLearned: '',
      reviewedAt: null,
      createdAt: defaultCreatedAt,
    } as never);
    vi.mocked(JournalEntry.findOneAndUpdate).mockResolvedValue({
      _id: 'journal-1',
      tags: ['breakout'],
      lessonsLearned: 'Good timing',
      createdAt: defaultCreatedAt,
    } as never);

    const res = await PATCH(
      makeRequest('PATCH', {
        tags: ['breakout'],
        lessonsLearned: 'Good timing',
      }),
      { params }
    );
    expect(res.status).toBe(200);
    expect(JournalEntry.findOneAndUpdate).toHaveBeenCalledWith(
      { _id: 'journal-1', userId: 'user-1' },
      expect.objectContaining({
        tags: ['breakout'],
        lessonsLearned: 'Good timing',
      }),
      { returnDocument: 'after' }
    );
  });
});

describe('DELETE /api/journal/[id]', () => {
  it('returns 401 when unauthenticated', async () => {
    vi.mocked(auth).mockResolvedValue(null as never);
    const res = await DELETE(makeRequest('DELETE'), { params });
    expect(res.status).toBe(401);
  });

  it('deletes entry', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOneAndDelete).mockResolvedValue({ _id: 'journal-1' } as never);

    const res = await DELETE(makeRequest('DELETE'), { params });
    expect(res.status).toBe(200);
    const data = await res.json();
    expect(data.success).toBe(true);
  });

  it('returns 404 when not found', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOneAndDelete).mockResolvedValue(null);

    const res = await DELETE(makeRequest('DELETE'), { params });
    expect(res.status).toBe(404);
  });

  it('deletes screenshot files when entry has screenshots', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOneAndDelete).mockResolvedValue({
      _id: 'journal-1',
      screenshots: [
        { fileId: 'shot-1' },
        { fileId: 'shot-2' },
      ],
    } as never);

    const res = await DELETE(makeRequest('DELETE'), { params });
    expect(res.status).toBe(200);
    expect(deleteScreenshotFile).toHaveBeenCalledWith('shot-1');
    expect(deleteScreenshotFile).toHaveBeenCalledWith('shot-2');
  });

  it('continues and returns 200 even if deleteScreenshotFile throws', async () => {
    vi.mocked(auth).mockResolvedValue(mockSession as never);
    vi.mocked(JournalEntry.findOneAndDelete).mockResolvedValue({
      _id: 'journal-1',
      screenshots: [{ fileId: 'shot-1' }],
    } as never);
    vi.mocked(deleteScreenshotFile).mockRejectedValueOnce(new Error('GridFS failure'));

    const res = await DELETE(makeRequest('DELETE'), { params });
    expect(res.status).toBe(200);
    const data = await res.json();
    expect(data.success).toBe(true);
  });
});
