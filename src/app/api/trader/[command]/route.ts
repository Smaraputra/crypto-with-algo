import { createTraderHandler } from '@/lib/trader/api-route';

export const dynamic = 'force-dynamic';

export const GET = createTraderHandler('GET');
export const POST = createTraderHandler('POST');
