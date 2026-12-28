import { NextRequest } from 'next/server';
import { handlers } from '@/lib/auth';
import { createRateLimiter, rateLimit } from '@/lib/rate-limit';

const loginLimiter = createRateLimiter('login', 10, 60);
/** One IPv6 customer can hold 65,536 /64 networks, each with its own 10 tries. */
const loginNetworkLimiter = createRateLimiter('login-network', 30, 60);

export const { GET } = handlers;

export async function POST(req: NextRequest) {
  const limited =
    (await rateLimit(req, loginLimiter, { failClosed: true })) ??
    (await rateLimit(req, loginNetworkLimiter, { failClosed: true, ipv6Prefix: 48 }));
  if (limited) return limited;

  return handlers.POST(req);
}
