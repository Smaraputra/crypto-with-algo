import { PAIR_SIGNALS, type PairSignal } from '@/lib/trader/pairs';
import { z } from 'zod';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import { parseTimeValue, type TraderCommand } from './cli-core';
import {
  ORDER_STATUSES,
  POSITION_STATUSES,
  TRADER_BOOKS,
  type OrderStatus,
  type PositionStatus,
  type TraderBook,
} from './types';
import { LIVE_VENUES, type LiveVenue } from './live/types';

export const READ_COMMANDS = [
  'status',
  'account',
  'positions',
  'orders',
  'fills',
  'funding',
  'scores',
  'explain',
  'performance',
  'audit',
  'changes',
  'evaluate',
  'demo',
  'signals',
  'pairs',
  'live',
] as const;

/**
 * The controls an HTTP caller may send. `unkill` and `demo-unhalt` are absent on purpose (owner decision 2026-11-16),
 * and `signals-unmute` follows the same rule (signal notifier plan, 2026-11-17): undoing a kill, a halt or a mute
 * needs a shell on the server (the CLI), so a holder of the API secret can stop the engine, the follower or the
 * notifier but cannot start them again. Over HTTP the names answer 404 like any unknown command.
 * demo-flatten is allowed over HTTP because it also halts the follower, and only the CLI clears a halt.
 * live-unhalt is absent for the same reason, and live-flatten is allowed because it halts the venue first.
 */
export const CONTROL_COMMAND_NAMES = [
  'pause',
  'resume',
  'kill',
  'flatten',
  'demo-halt',
  'demo-flatten',
  'signals-mute',
  'live-halt',
  'live-flatten',
] as const;

export type TraderHttpMethod = 'GET' | 'POST';

export interface ApiIssue {
  param: string;
  message: string;
}

/** A refusal the route turns into a response. `status` is 400, 404 or 405. */
export class ApiCommandError extends Error {
  readonly status: 400 | 404 | 405;
  readonly issues: readonly ApiIssue[];
  /** Set for 405 only: the method the command accepts. */
  readonly allow: TraderHttpMethod | null;

  constructor(
    status: 400 | 404 | 405,
    message: string,
    issues: readonly ApiIssue[] = [],
    allow: TraderHttpMethod | null = null
  ) {
    super(message);
    this.name = 'ApiCommandError';
    this.status = status;
    this.issues = issues;
    this.allow = allow;
  }
}

const ALLOWED_PARAMS: Record<string, ReadonlySet<string>> = {
  status: new Set([]),
  changes: new Set([]),
  account: new Set(['book']),
  positions: new Set(['book', 'status', 'limit']),
  orders: new Set(['book', 'status', 'from', 'to', 'limit']),
  fills: new Set(['book', 'from', 'to', 'limit']),
  funding: new Set(['book', 'from', 'to', 'limit']),
  scores: new Set(['symbol', 'from', 'to', 'limit']),
  explain: new Set(['orderId']),
  performance: new Set(['book', 'from', 'to']),
  audit: new Set(['kind', 'from', 'to', 'limit']),
  evaluate: new Set(['symbol']),
  pause: new Set([]),
  resume: new Set([]),
  kill: new Set([]),
  flatten: new Set([]),
  demo: new Set(['from', 'to', 'limit']),
  'demo-halt': new Set([]),
  'demo-flatten': new Set([]),
  live: new Set(['venue', 'limit', 'trade']),
  'live-halt': new Set(['venue']),
  'live-flatten': new Set(['venue']),
  signals: new Set(['limit']),
  'signals-mute': new Set([]),
  pairs: new Set(['signal', 'from', 'to', 'venue']),
};

const REQUIRED_PARAMS: Record<string, readonly string[]> = {
  account: ['book'],
  explain: ['orderId'],
  performance: ['book', 'from'],
  evaluate: ['symbol'],
  pairs: ['signal'],
  'live-flatten': ['venue'],
};

const bookSchema = z
  .string()
  .refine((val) => (TRADER_BOOKS as readonly string[]).includes(val), {
    message: `must be one of ${TRADER_BOOKS.join(', ')}`,
  });

const positionStatusSchema = z
  .string()
  .refine((val) => (POSITION_STATUSES as readonly string[]).includes(val), {
    message: `must be one of ${POSITION_STATUSES.join(', ')}`,
  });

const orderStatusSchema = z
  .string()
  .refine((val) => (ORDER_STATUSES as readonly string[]).includes(val), {
    message: `must be one of ${ORDER_STATUSES.join(', ')}`,
  });

const symbolSchema = z
  .string()
  .regex(/^[A-Z0-9]{2,30}$/, { message: 'must match /^[A-Z0-9]{2,30}$/' });

const kindSchema = z
  .string()
  .regex(/^[a-z0-9_]{1,64}$/, { message: 'must match /^[a-z0-9_]{1,64}$/' });

const orderIdSchema = z
  .string()
  .regex(/^[A-Za-z0-9._:-]{1,128}$/, { message: 'must match /^[A-Za-z0-9._:-]{1,128}$/' });

const limitSchema = z
  .string()
  .regex(/^\d{1,4}$/, { message: 'must be a whole number from 1 to 1000' })
  .refine(
    (val) => {
      const n = Number(val);
      return Number.isSafeInteger(n) && n >= 1 && n <= 1000;
    },
    { message: 'must be a whole number from 1 to 1000' }
  );

const tradeIdSchema = z
  .string()
  .regex(/^[A-Za-z0-9-]{1,64}$/, { message: 'must match /^[A-Za-z0-9-]{1,64}$/' });

const venueSchema = z
  .string()
  .refine((val) => (LIVE_VENUES as readonly string[]).includes(val), {
    message: `must be one of ${LIVE_VENUES.join(', ')}`,
  });

const EVALUATE_SYMBOL_MESSAGE = `must be one of ${SIGNAL_SYMBOLS.join(', ')}`;

const timeSchema = z.string().refine((val) => parseTimeValue(val) !== null, {
  message: 'must be a valid timestamp (ms, YYYY-MM-DD, or ISO date-time)',
});

/** Turns a command name, a method and a query into a validated command. Throws ApiCommandError on anything it does not accept. `nowMs` resolves a missing `to` of performance. */
export function parseApiCommand(
  name: string,
  method: TraderHttpMethod,
  query: URLSearchParams,
  nowMs: number
): TraderCommand {
  // 1. Name check
  const isRead = (READ_COMMANDS as readonly string[]).includes(name);
  const isControl = (CONTROL_COMMAND_NAMES as readonly string[]).includes(name);
  if (!isRead && !isControl) {
    throw new ApiCommandError(404, 'Unknown command');
  }

  // 2. Method check
  if (isRead && method !== 'GET') {
    throw new ApiCommandError(405, 'Method not allowed', [], 'GET');
  }
  if (isControl && method !== 'POST') {
    throw new ApiCommandError(405, 'Method not allowed', [], 'POST');
  }

  // 3. Query check
  const allowed = ALLOWED_PARAMS[name] ?? new Set<string>();
  const seenKeys = new Set<string>();
  const repeatedKeys = new Set<string>();
  const unknownKeys = new Set<string>();

  for (const key of query.keys()) {
    if (!allowed.has(key)) {
      unknownKeys.add(key);
    } else if (seenKeys.has(key)) {
      repeatedKeys.add(key);
    } else {
      seenKeys.add(key);
    }
  }

  const issues: ApiIssue[] = [];

  for (let i = 0; i < unknownKeys.size; i++) {
    issues.push({ param: '(unknown)', message: 'unknown parameter' });
  }

  for (const key of repeatedKeys) {
    issues.push({ param: key, message: 'repeated parameter' });
  }

  // Check required parameters
  const required = REQUIRED_PARAMS[name] ?? [];
  for (const reqKey of required) {
    if (!query.has(reqKey)) {
      issues.push({ param: reqKey, message: 'required' });
    }
  }

  // Value validations on single, non-repeated parameters
  let parsedBook: TraderBook | undefined;
  let parsedStatus: string | undefined;
  let parsedLimit: number | undefined;
  let parsedSymbol: string | undefined;
  let parsedKind: string | undefined;
  let parsedOrderId: string | undefined;
  let parsedFromMs: number | undefined;
  let parsedToMs: number | undefined;
  let parsedSignal: PairSignal | undefined;
  let parsedVenue: LiveVenue | undefined;
  let parsedTradeId: string | undefined;

  if (query.has('venue') && !repeatedKeys.has('venue')) {
    const raw = query.get('venue')!;
    const res = venueSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'venue', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedVenue = raw as LiveVenue;
    }
  }

  if (query.has('trade') && !repeatedKeys.has('trade')) {
    const raw = query.get('trade')!;
    const res = tradeIdSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'trade', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedTradeId = raw;
    }
  }

  if (query.has('signal') && !repeatedKeys.has('signal')) {
    const raw = query.get('signal')!;
    if (Object.prototype.hasOwnProperty.call(PAIR_SIGNALS, raw)) {
      parsedSignal = raw as PairSignal;
    } else {
      issues.push({ param: 'signal', message: `must be one of ${Object.keys(PAIR_SIGNALS).join(', ')}` });
    }
  }

  if (query.has('book') && !repeatedKeys.has('book')) {
    const raw = query.get('book')!;
    const res = bookSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'book', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedBook = raw as TraderBook;
    }
  }

  if (query.has('status') && !repeatedKeys.has('status')) {
    const raw = query.get('status')!;
    const schema = name === 'positions' ? positionStatusSchema : orderStatusSchema;
    const res = schema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'status', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedStatus = raw;
    }
  }

  if (query.has('limit') && !repeatedKeys.has('limit')) {
    const raw = query.get('limit')!;
    const res = limitSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'limit', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedLimit = Number(raw);
    }
  }

  if (query.has('symbol') && !repeatedKeys.has('symbol')) {
    const raw = query.get('symbol')!;
    const res = symbolSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'symbol', message: res.error.issues[0]?.message ?? 'invalid' });
    } else if (name === 'evaluate' && !(SIGNAL_SYMBOLS as readonly string[]).includes(raw)) {
      // A dry evaluation calls the venue. Over HTTP it is kept to the coins the engine trades.
      issues.push({ param: 'symbol', message: EVALUATE_SYMBOL_MESSAGE });
    } else {
      parsedSymbol = raw;
    }
  }

  if (query.has('kind') && !repeatedKeys.has('kind')) {
    const raw = query.get('kind')!;
    const res = kindSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'kind', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedKind = raw;
    }
  }

  if (query.has('orderId') && !repeatedKeys.has('orderId')) {
    const raw = query.get('orderId')!;
    const res = orderIdSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'orderId', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedOrderId = raw;
    }
  }

  if (query.has('from') && !repeatedKeys.has('from')) {
    const raw = query.get('from')!;
    const res = timeSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'from', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedFromMs = parseTimeValue(raw)!;
    }
  }

  if (query.has('to') && !repeatedKeys.has('to')) {
    const raw = query.get('to')!;
    const res = timeSchema.safeParse(raw);
    if (!res.success) {
      issues.push({ param: 'to', message: res.error.issues[0]?.message ?? 'invalid' });
    } else {
      parsedToMs = parseTimeValue(raw)!;
    }
  }

  // Performance toMs resolution
  if (name === 'performance') {
    if (parsedToMs === undefined && !query.has('to')) {
      if (typeof nowMs !== 'number' || !Number.isFinite(nowMs)) {
        throw new RangeError('nowMs must be a finite number');
      }
      parsedToMs = nowMs;
    }
  }

  // When both from and to are resolved, to must be strictly after from
  if (parsedFromMs !== undefined && parsedToMs !== undefined) {
    if (parsedToMs <= parsedFromMs) {
      issues.push({ param: 'to', message: 'must be strictly after from' });
    }
  }

  if (issues.length > 0) {
    throw new ApiCommandError(400, 'Invalid request', issues);
  }

  // 4. Construct command
  switch (name) {
    case 'status':
      return { name: 'status' };
    case 'account':
      return { name: 'account', book: parsedBook! };
    case 'positions':
      return {
        name: 'positions',
        ...(parsedBook && { book: parsedBook }),
        ...(parsedStatus && { status: parsedStatus as PositionStatus }),
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
      };
    case 'orders':
      return {
        name: 'orders',
        ...(parsedBook && { book: parsedBook }),
        ...(parsedStatus && { status: parsedStatus as OrderStatus }),
        ...(parsedFromMs !== undefined && { fromMs: parsedFromMs }),
        ...(parsedToMs !== undefined && { toMs: parsedToMs }),
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
      };
    case 'fills':
      return {
        name: 'fills',
        ...(parsedBook && { book: parsedBook }),
        ...(parsedFromMs !== undefined && { fromMs: parsedFromMs }),
        ...(parsedToMs !== undefined && { toMs: parsedToMs }),
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
      };
    case 'funding':
      return {
        name: 'funding',
        ...(parsedBook && { book: parsedBook }),
        ...(parsedFromMs !== undefined && { fromMs: parsedFromMs }),
        ...(parsedToMs !== undefined && { toMs: parsedToMs }),
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
      };
    case 'scores':
      return {
        name: 'scores',
        ...(parsedSymbol && { symbol: parsedSymbol }),
        ...(parsedFromMs !== undefined && { fromMs: parsedFromMs }),
        ...(parsedToMs !== undefined && { toMs: parsedToMs }),
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
      };
    case 'explain':
      return { name: 'explain', orderId: parsedOrderId! };
    case 'performance':
      return {
        name: 'performance',
        book: parsedBook!,
        fromMs: parsedFromMs!,
        toMs: parsedToMs!,
      };
    case 'audit':
      return {
        name: 'audit',
        ...(parsedKind && { kind: parsedKind }),
        ...(parsedFromMs !== undefined && { fromMs: parsedFromMs }),
        ...(parsedToMs !== undefined && { toMs: parsedToMs }),
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
      };
    case 'changes':
      return { name: 'changes' };
    case 'evaluate':
      return { name: 'evaluate', symbol: parsedSymbol! };
    case 'demo':
      return {
        name: 'demo',
        ...(parsedFromMs !== undefined && { fromMs: parsedFromMs }),
        ...(parsedToMs !== undefined && { toMs: parsedToMs }),
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
      };
    case 'live':
      return {
        name: 'live',
        ...(parsedVenue && { venue: parsedVenue }),
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
        ...(parsedTradeId !== undefined && { tradeId: parsedTradeId }),
      };
    case 'live-halt':
      return {
        name: 'live-halt',
        ...(parsedVenue && { venue: parsedVenue }),
      };
    case 'live-flatten':
      return {
        name: 'live-flatten',
        venue: parsedVenue!,
      };
    case 'signals':
      return {
        name: 'signals',
        ...(parsedLimit !== undefined && { limit: parsedLimit }),
      };
    case 'pairs':
      return {
        name: 'pairs',
        signal: parsedSignal!,
        ...(parsedFromMs !== undefined && { fromMs: parsedFromMs }),
        ...(parsedToMs !== undefined && { toMs: parsedToMs }),
        ...(parsedVenue && { venue: parsedVenue }),
      };
    case 'pause':
    case 'resume':
    case 'kill':
    case 'flatten':
    case 'demo-halt':
    case 'demo-flatten':
    case 'signals-mute':
      return { name };
    default:
      throw new ApiCommandError(404, 'Unknown command');
  }
}
