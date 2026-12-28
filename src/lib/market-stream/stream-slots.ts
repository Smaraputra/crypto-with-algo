/**
 * Limits on the relay's connections to Binance. Every browser stream opens one,
 * and Binance allows 300 new connections in 5 minutes for the whole server
 * address, which the trader and the recorders share.
 */
export interface StreamSlotLimits {
  openPerUser: number;
  openTotal: number;
  newPerUser: number;
  newTotal: number;
  windowMs: number;
}

export const STREAM_SLOT_LIMITS: StreamSlotLimits = {
  openPerUser: 12, // a browser tab holds at most two (spot and perp)
  openTotal: 200,
  newPerUser: 50, // each coin or interval switch opens a new one
  newTotal: 200, // with the admin's own 50, still under Binance's 300
  windowMs: 5 * 60 * 1000,
};

export type StreamSlot =
  | { ok: true; release: () => void }
  | { ok: false; reason: string; retryAfterSeconds: number };

const RETRY_WHEN_FULL_SECONDS = 30;

export class StreamSlots {
  private readonly openByUser = new Map<string, number>();
  private openCount = 0;
  /** Connections opened inside the window, oldest first. */
  private opened: Array<{ userId: string; at: number }> = [];

  constructor(private readonly limits: StreamSlotLimits = STREAM_SLOT_LIMITS) {}

  /**
   * The admin is held to the limits of one user only: a few accounts that use up
   * the totals must not take the owner's live prices away.
   */
  acquire(
    userId: string,
    now: number = Date.now(),
    options?: { isAdmin?: boolean }
  ): StreamSlot {
    const { openPerUser, newPerUser, windowMs } = this.limits;
    const openTotal = options?.isAdmin ? Infinity : this.limits.openTotal;
    const newTotal = options?.isAdmin ? Infinity : this.limits.newTotal;
    this.opened = this.opened.filter((entry) => now - entry.at < windowMs);

    const openForUser = this.openByUser.get(userId) ?? 0;
    if (openForUser >= openPerUser || this.openCount >= openTotal) {
      return {
        ok: false,
        reason: 'Too many open live streams',
        retryAfterSeconds: RETRY_WHEN_FULL_SECONDS,
      };
    }

    const mine = this.opened.filter((entry) => entry.userId === userId);
    const oldest =
      mine.length >= newPerUser ? mine[0] : this.opened.length >= newTotal ? this.opened[0] : null;
    if (oldest) {
      return {
        ok: false,
        reason: 'Too many new live streams',
        retryAfterSeconds: Math.max(1, Math.ceil((oldest.at + windowMs - now) / 1000)),
      };
    }

    this.opened.push({ userId, at: now });
    this.openByUser.set(userId, openForUser + 1);
    this.openCount += 1;

    let released = false;
    return {
      ok: true,
      release: () => {
        if (released) return;
        released = true;
        this.openCount -= 1;
        const left = (this.openByUser.get(userId) ?? 1) - 1;
        if (left > 0) this.openByUser.set(userId, left);
        else this.openByUser.delete(userId);
      },
    };
  }
}

const shared = globalThis as typeof globalThis & { __marketStreamSlots?: StreamSlots };

/** One counter for the process: the spot and perp routes are built as separate bundles. */
export function sharedStreamSlots(): StreamSlots {
  return (shared.__marketStreamSlots ??= new StreamSlots());
}
