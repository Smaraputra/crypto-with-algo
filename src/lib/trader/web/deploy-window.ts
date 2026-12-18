import { intervalToMs } from '@/lib/intervals';

/** The deploy rule of the paper trader (`.claude/skills/trader-ops/engine.md`): never within 20 minutes after a 4h close. */
export const DEPLOY_QUIET_MS = 20 * 60_000;
/** A deploy (image build and restart) takes minutes, so the window reads as closing this long before a 4h close. */
export const DEPLOY_LEAD_MS = 15 * 60_000;

const BAR_MS = intervalToMs('4h');

export interface DeployWindow {
  /**
   * closed: inside the 20 minutes after a close; closing: within 15 minutes of the next close, too late to start a
   * deploy; blocked: orders are resting (a restart would lose them); open: none of these.
   */
  state: 'open' | 'closed' | 'closing' | 'blocked';
  nextCloseMs: number;
  /** When a closed window opens; null otherwise. */
  opensAtMs: number | null;
}

export function deployWindow(nowMs: number, restingOrders: number): DeployWindow {
  const lastClose = Math.floor(nowMs / BAR_MS) * BAR_MS;
  const nextCloseMs = lastClose + BAR_MS;
  const opensAt = lastClose + DEPLOY_QUIET_MS;
  if (nowMs < opensAt) return { state: 'closed', nextCloseMs, opensAtMs: opensAt };
  if (restingOrders > 0) return { state: 'blocked', nextCloseMs, opensAtMs: null };
  if (nextCloseMs - nowMs <= DEPLOY_LEAD_MS) return { state: 'closing', nextCloseMs, opensAtMs: nextCloseMs + DEPLOY_QUIET_MS };
  return { state: 'open', nextCloseMs, opensAtMs: null };
}
