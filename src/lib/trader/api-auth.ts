import { timingSafeEqual } from 'node:crypto';
import { verifyBearerSecret } from '@/lib/cron-auth';
import type { NextRequest } from 'next/server';
import { SIGNAL_CALLER } from '@/lib/trader/signals/types';
import { LIVE_CALLER } from '@/lib/trader/live/types';

const MIN_SECRET_LENGTH = 32;
const CALLER_REGEX = /^[A-Za-z0-9._:-]{1,64}$/;

export const DEFAULT_CALLER = 'api';
/** Labels the engine, the interface, the CLI, the followers and the signal notifier write themselves. A caller cannot claim them. */
export const RESERVED_CALLERS: readonly string[] = ['engine', 'api', 'cli', 'demo', LIVE_CALLER, SIGNAL_CALLER];

/** True only when TRADER_API_SECRET is set (at least 32 characters) and the request carries it as a bearer token. */
export function verifyTraderSecret(req: NextRequest): boolean {
  const rawSecret = process.env.TRADER_API_SECRET;
  const secret = rawSecret ? rawSecret.trim() : '';
  if (!secret || secret.length < MIN_SECRET_LENGTH) {
    console.error('TRADER_API_SECRET is not configured or shorter than 32 characters');
    return false;
  }

  const rawCronSecret = process.env.CRON_SECRET;
  if (rawCronSecret !== undefined) {
    const cronSecret = rawCronSecret.trim();
    if (cronSecret.length > 0) {
      const a = Buffer.from(secret);
      const b = Buffer.from(cronSecret);
      if (a.length === b.length && timingSafeEqual(a, b)) {
        console.error('TRADER_API_SECRET must not equal CRON_SECRET');
        return false;
      }
    }
  }

  return verifyBearerSecret(req, secret);
}

/** The caller label for the audit trail: header `x-trader-caller` when it matches /^[A-Za-z0-9._:-]{1,64}$/ and is not a reserved label (any case), else DEFAULT_CALLER. */
export function callerLabel(req: NextRequest): string {
  try {
    const val = req.headers.get('x-trader-caller');
    if (val && CALLER_REGEX.test(val) && !RESERVED_CALLERS.includes(val.toLowerCase())) {
      return val;
    }
  } catch {
    // callerLabel never throws
  }
  return DEFAULT_CALLER;
}
