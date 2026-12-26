// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { sharedStreamSlots, STREAM_SLOT_LIMITS, StreamSlots } from './stream-slots';

const limits = { openPerUser: 2, openTotal: 3, newPerUser: 4, newTotal: 6, windowMs: 1_000 };

function mustAcquire(slots: StreamSlots, user: string, now: number): () => void {
  const slot = slots.acquire(user, now);
  if (!slot.ok) throw new Error(`refused: ${slot.reason}`);
  return slot.release;
}

describe('StreamSlots', () => {
  it('caps the open streams of one user and leaves the others alone', () => {
    const slots = new StreamSlots(limits);
    mustAcquire(slots, 'a', 0);
    mustAcquire(slots, 'a', 0);
    expect(slots.acquire('a', 0).ok).toBe(false);
    expect(slots.acquire('b', 0).ok).toBe(true);
  });

  it('caps the open streams of all users together', () => {
    const slots = new StreamSlots(limits);
    mustAcquire(slots, 'a', 0);
    mustAcquire(slots, 'b', 0);
    mustAcquire(slots, 'c', 0);
    expect(slots.acquire('d', 0).ok).toBe(false);
  });

  it('gives a released slot back once, however often release is called', () => {
    const slots = new StreamSlots(limits);
    const release = mustAcquire(slots, 'a', 0);
    mustAcquire(slots, 'a', 0);
    release();
    release();
    expect(slots.acquire('a', 0).ok).toBe(true);
    expect(slots.acquire('a', 0).ok).toBe(false);
  });

  it('limits how many new connections one user opens in a window, then lets them in again', () => {
    const slots = new StreamSlots(limits);
    for (let i = 0; i < 4; i++) mustAcquire(slots, 'a', i * 100)();
    const refused = slots.acquire('a', 500);
    expect(refused).toMatchObject({ ok: false, retryAfterSeconds: 1 });
    expect(slots.acquire('a', 1_001).ok).toBe(true);
  });

  it('limits the new connections of all users together', () => {
    const slots = new StreamSlots(limits);
    for (const user of ['a', 'a', 'b', 'b', 'c', 'c']) mustAcquire(slots, user, 0)();
    expect(slots.acquire('d', 0).ok).toBe(false);
  });

  it('keeps places for the admin when other accounts hold them all', () => {
    const slots = new StreamSlots(limits);
    for (const user of ['a', 'b', 'c']) mustAcquire(slots, user, 0);
    expect(slots.acquire('d', 0).ok).toBe(false);
    expect(slots.acquire('admin', 0, { isAdmin: true }).ok).toBe(true);
  });

  it('keeps new connections for the admin when other accounts used them up', () => {
    const slots = new StreamSlots(limits);
    for (const user of ['a', 'a', 'b', 'b', 'c', 'c']) mustAcquire(slots, user, 0)();
    expect(slots.acquire('d', 0).ok).toBe(false);
    expect(slots.acquire('admin', 0, { isAdmin: true }).ok).toBe(true);
  });

  it('holds the admin to the limits of one user', () => {
    const slots = new StreamSlots(limits);
    slots.acquire('admin', 0, { isAdmin: true });
    slots.acquire('admin', 0, { isAdmin: true });
    expect(slots.acquire('admin', 0, { isAdmin: true }).ok).toBe(false);
  });

  it('does not count a refused attempt, so retrying never extends the wait', () => {
    const slots = new StreamSlots(limits);
    for (let i = 0; i < 4; i++) mustAcquire(slots, 'a', 0)();
    for (let i = 1; i < 50; i++) expect(slots.acquire('a', i * 10).ok).toBe(false);
    expect(slots.acquire('a', 1_001).ok).toBe(true);
  });
});

describe('the limits in use', () => {
  it("stay under Binance's 300 new connections in 5 minutes, the admin included", () => {
    const { newTotal, newPerUser, windowMs } = STREAM_SLOT_LIMITS;
    expect(windowMs).toBe(5 * 60 * 1000);
    expect(newTotal + newPerUser).toBeLessThan(300);
  });

  it('take at least four accounts to use up for everyone', () => {
    const { newTotal, newPerUser, openTotal, openPerUser } = STREAM_SLOT_LIMITS;
    expect(newTotal / newPerUser).toBeGreaterThanOrEqual(4);
    expect(openTotal / openPerUser).toBeGreaterThanOrEqual(4);
  });

  it('are counted once for the process, also when a second bundle loads the module', async () => {
    const first = sharedStreamSlots();
    vi.resetModules();
    const secondBundle = await import('./stream-slots');
    expect(secondBundle.StreamSlots).not.toBe(StreamSlots);
    expect(secondBundle.sharedStreamSlots()).toBe(first);
  });
});
