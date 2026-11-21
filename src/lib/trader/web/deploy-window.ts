import { intervalToMs } from '@/lib/intervals';

/** The deploy rule of the paper trader (local CLAUDE.md section 10): never within 20 minutes after a 4h close. */
export const DEPLOY_QUIET_MS = 20 * 60_000;

const BAR_MS = intervalToMs('4h');

export interface DeployWindow {
  /** closed: inside the 20 minutes after a close; blocked: orders are resting (a restart would lose them); open: neither. */
  state: 'open' | 'closed' | 'blocked';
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
  return { state: 'open', nextCloseMs, opensAtMs: null };
}
