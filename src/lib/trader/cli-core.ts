import { PAIR_SIGNALS, type PairSignal } from '@/lib/trader/pairs';
import {
  ORDER_STATUSES,
  POSITION_STATUSES,
  TRADER_BOOKS,
  type OrderStatus,
  type PositionStatus,
  type TraderBook,
} from './types';
import { SIGNAL_CALLER } from './signals/types';
import { LIVE_CALLER, LIVE_VENUES, type LiveVenue } from './live/types';

export type TraderCommand =
  | { name: 'status' }
  | { name: 'account'; book: TraderBook }
  | { name: 'positions'; book?: TraderBook; status?: PositionStatus; limit?: number }
  | { name: 'orders'; book?: TraderBook; status?: OrderStatus; fromMs?: number; toMs?: number; limit?: number }
  | { name: 'fills'; book?: TraderBook; fromMs?: number; toMs?: number; limit?: number }
  | { name: 'funding'; book?: TraderBook; fromMs?: number; toMs?: number; limit?: number }
  | { name: 'scores'; symbol?: string; fromMs?: number; toMs?: number; limit?: number }
  | { name: 'explain'; orderId: string }
  | { name: 'performance'; book: TraderBook; fromMs: number; toMs: number }
  | { name: 'audit'; kind?: string; fromMs?: number; toMs?: number; limit?: number }
  | { name: 'changes' }
  | { name: 'evaluate'; symbol: string }
  | { name: 'demo'; fromMs?: number; toMs?: number; limit?: number }
  | { name: 'signals'; limit?: number }
  | { name: 'pairs'; signal: PairSignal; fromMs?: number; toMs?: number; venue?: LiveVenue }
  | { name: 'live'; venue?: LiveVenue; limit?: number; tradeId?: string }
  | { name: 'live-halt'; venue?: LiveVenue }
  | { name: 'live-flatten'; venue: LiveVenue }
  | { name: 'live-unhalt'; venue: LiveVenue }
  | { name: 'pause' | 'resume' | 'kill' | 'unkill' | 'flatten' | 'demo-halt' | 'demo-unhalt' | 'demo-flatten' | 'signals-mute' | 'signals-unmute' };

export interface ParsedCli {
  command: TraderCommand;
  /** Label written to changedBy and the audit trail. */
  caller: string;
}

export const DEFAULT_CLI_CALLER = 'cli';

export const TRADER_USAGE = [
  'trader.ts status [--caller <caller>]',
  'trader.ts account --book <p1a|control|manual|t80|t80d|pc90|pc90d|mt90|mt90d|stf|stfd|t80t|t80e|t80x|pc90p|t80ep> [--caller <caller>]',
  'trader.ts positions [--book <p1a|control|manual|t80|t80d|pc90|pc90d|mt90|mt90d|stf|stfd|t80t|t80e|t80x|pc90p|t80ep>] [--status <open|closed>] [--limit <1..1000>] [--caller <caller>]',
  'trader.ts orders [--book <p1a|control|manual|t80|t80d|pc90|pc90d|mt90|mt90d|stf|stfd|t80t|t80e|t80x|pc90p|t80ep>] [--status <resting|filled|cancelled|expired|rejected>] [--from <time>] [--to <time>] [--limit <1..1000>] [--caller <caller>]',
  'trader.ts fills [--book <p1a|control|manual|t80|t80d|pc90|pc90d|mt90|mt90d|stf|stfd|t80t|t80e|t80x|pc90p|t80ep>] [--from <time>] [--to <time>] [--limit <1..1000>] [--caller <caller>]',
  'trader.ts funding [--book <p1a|control|manual|t80|t80d|pc90|pc90d|mt90|mt90d|stf|stfd|t80t|t80e|t80x|pc90p|t80ep>] [--from <time>] [--to <time>] [--limit <1..1000>] [--caller <caller>]',
  'trader.ts scores [--symbol <symbol>] [--from <time>] [--to <time>] [--limit <1..1000>] [--caller <caller>]',
  'trader.ts explain <orderId> [--caller <caller>]',
  'trader.ts performance --book <p1a|control|manual|t80|t80d|pc90|pc90d|mt90|mt90d|stf|stfd|t80t|t80e|t80x|pc90p|t80ep> --from <time> [--to <time>] [--caller <caller>]',
  'trader.ts audit [--kind <kind>] [--from <time>] [--to <time>] [--limit <1..1000>] [--caller <caller>]',
  'trader.ts changes [--caller <caller>]',
  'trader.ts evaluate <symbol> [--caller <caller>]',
  'trader.ts pause [--caller <caller>]',
  'trader.ts resume [--caller <caller>]',
  'trader.ts kill [--caller <caller>]',
  'trader.ts unkill [--caller <caller>]',
  'trader.ts flatten [--caller <caller>]',
  'trader.ts demo [--from <time>] [--to <time>] [--limit <1..1000>] [--caller <caller>]',
  'trader.ts demo-halt [--caller <caller>]',
  'trader.ts demo-flatten [--caller <caller>]',
  'trader.ts demo-unhalt [--caller <caller>]',
  'trader.ts live [--venue demo|live] [--limit <1..1000>] [--trade <tradeId>] [--caller <caller>]',
  'trader.ts live-halt [--venue demo|live] [--caller <caller>]',
  'trader.ts live-flatten --venue demo|live [--caller <caller>]',
  'trader.ts live-unhalt --venue demo|live [--caller <caller>]',
  'trader.ts signals [--limit <1..1000>] [--caller <caller>]',
  'trader.ts pairs --signal <t80|pc90|mt90|stf|t80t|t80e|t80x|pc90p|t80ep> [--from <time>] [--to <time>] [--venue demo|live] [--caller <caller>]',
  'trader.ts signals-mute [--caller <caller>]',
  'trader.ts signals-unmute [--caller <caller>]',
].join('\n');

const COMMAND_NAMES = new Set<string>([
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
  'pause',
  'resume',
  'kill',
  'unkill',
  'flatten',
  'demo',
  'demo-halt',
  'demo-flatten',
  'demo-unhalt',
  'live',
  'live-halt',
  'live-flatten',
  'live-unhalt',
  'signals',
  'signals-mute',
  'signals-unmute',
  'pairs',
]);

const ALLOWED_FLAGS: Record<string, ReadonlySet<string>> = {
  status: new Set(['--caller']),
  account: new Set(['--caller', '--book']),
  positions: new Set(['--caller', '--book', '--status', '--limit']),
  orders: new Set(['--caller', '--book', '--status', '--from', '--to', '--limit']),
  fills: new Set(['--caller', '--book', '--from', '--to', '--limit']),
  funding: new Set(['--caller', '--book', '--from', '--to', '--limit']),
  scores: new Set(['--caller', '--symbol', '--from', '--to', '--limit']),
  explain: new Set(['--caller']),
  performance: new Set(['--caller', '--book', '--from', '--to']),
  audit: new Set(['--caller', '--kind', '--from', '--to', '--limit']),
  changes: new Set(['--caller']),
  evaluate: new Set(['--caller']),
  pause: new Set(['--caller']),
  resume: new Set(['--caller']),
  kill: new Set(['--caller']),
  unkill: new Set(['--caller']),
  flatten: new Set(['--caller']),
  demo: new Set(['--caller', '--from', '--to', '--limit']),
  'demo-halt': new Set(['--caller']),
  'demo-flatten': new Set(['--caller']),
  'demo-unhalt': new Set(['--caller']),
  live: new Set(['--caller', '--venue', '--limit', '--trade']),
  'live-halt': new Set(['--caller', '--venue']),
  'live-flatten': new Set(['--caller', '--venue']),
  'live-unhalt': new Set(['--caller', '--venue']),
  signals: new Set(['--caller', '--limit']),
  'signals-mute': new Set(['--caller']),
  'signals-unmute': new Set(['--caller']),
  pairs: new Set(['--caller', '--signal', '--from', '--to', '--venue']),
};

const CALLER_REGEX = /^[A-Za-z0-9._:-]{1,64}$/;
const SYMBOL_REGEX = /^[A-Z0-9]{2,30}$/;
const KIND_REGEX = /^[a-z0-9_]{1,64}$/;

function parseCaller(raw: string): string {
  if (!CALLER_REGEX.test(raw)) {
    throw new RangeError(`--caller must match /^[A-Za-z0-9._:-]{1,64}$/, got ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
  }
  const lower = raw.toLowerCase();
  if (lower === 'engine' || lower === 'api' || lower === 'demo' || lower === LIVE_CALLER || lower === SIGNAL_CALLER) {
    throw new RangeError(`--caller must not be reserved label ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
  }
  return raw;
}

function parseVenue(raw: string): LiveVenue {
  if (!(LIVE_VENUES as readonly string[]).includes(raw)) {
    throw new RangeError(`--venue must be one of ${LIVE_VENUES.join(', ')}, got ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
  }
  return raw as LiveVenue;
}

const TRADE_ID_REGEX = /^[A-Za-z0-9-]{1,64}$/;

function parseTradeId(raw: string): string {
  if (!TRADE_ID_REGEX.test(raw)) {
    throw new RangeError(`--trade must match /^[A-Za-z0-9-]{1,64}$/, got ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
  }
  return raw;
}

function parseBook(raw: string): TraderBook {
  if (!(TRADER_BOOKS as readonly string[]).includes(raw)) {
    throw new RangeError(`--book must be one of ${TRADER_BOOKS.join(', ')}, got ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
  }
  return raw as TraderBook;
}

function parseSymbol(raw: string, flagOrArg = 'symbol'): string {
  if (!SYMBOL_REGEX.test(raw)) {
    throw new RangeError(`${flagOrArg} must match /^[A-Z0-9]{2,30}$/, got ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
  }
  return raw;
}

function parseKind(raw: string): string {
  if (!KIND_REGEX.test(raw)) {
    throw new RangeError(`--kind must match /^[a-z0-9_]{1,64}$/, got ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
  }
  return raw;
}

function parseLimit(raw: string): number {
  if (!/^\d+$/.test(raw)) {
    throw new RangeError(`--limit must be a whole number from 1 to 1000, got ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
  }
  const val = Number(raw);
  if (!Number.isSafeInteger(val) || val < 1 || val > 1000) {
    throw new RangeError(`--limit must be a whole number from 1 to 1000, got ${val}\n\n${TRADER_USAGE}`);
  }
  return val;
}

function parseOrderId(raw: string): string {
  if (raw.length < 1 || raw.length > 128) {
    throw new RangeError(`orderId must be 1 to 128 characters, got ${raw.length} chars\n\n${TRADER_USAGE}`);
  }
  return raw;
}

/** Epoch milliseconds for a digits-only string, a YYYY-MM-DD date (00:00 UTC) or an ISO date-time (no zone means UTC). Null for anything else. */
export function parseTimeValue(raw: string): number | null {
  if (/^\d+$/.test(raw)) {
    const ms = Number(raw);
    if (Number.isSafeInteger(ms) && ms >= 0) {
      return ms;
    }
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) {
    const ms = Date.parse(`${raw}T00:00:00.000Z`);
    if (!Number.isNaN(ms)) {
      return ms;
    }
  }
  const isoDateTimeRegex = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$/;
  if (isoDateTimeRegex.test(raw)) {
    const toParse = raw.endsWith('Z') || /[+-]\d{2}:?\d{2}$/.test(raw) ? raw : `${raw}Z`;
    const ms = Date.parse(toParse);
    if (!Number.isNaN(ms)) {
      return ms;
    }
  }
  return null;
}

function parseTime(flag: string, raw: string): number {
  const ms = parseTimeValue(raw);
  if (ms !== null) {
    return ms;
  }
  throw new RangeError(`invalid ${flag} timestamp ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
}

/** Parses the arguments after the script name. Throws a RangeError with a usage hint on anything it does not accept. `nowMs` resolves a missing --to. */
export function parseTraderArgs(argv: readonly string[], nowMs: number): ParsedCli {
  if (!argv || argv.length === 0) {
    throw new RangeError(`No command provided\n\n${TRADER_USAGE}`);
  }

  const commandName = argv[0];
  if (!COMMAND_NAMES.has(commandName)) {
    throw new RangeError(`Unknown command "${commandName}"\n\n${TRADER_USAGE}`);
  }

  let positional: string | null = null;
  const flags = new Map<string, string>();
  const rawArgs = argv.slice(1);

  for (let i = 0; i < rawArgs.length; i++) {
    const arg = rawArgs[i];
    if (arg.startsWith('--')) {
      if (flags.has(arg)) {
        throw new RangeError(`Repeated flag "${arg}"\n\n${TRADER_USAGE}`);
      }
      const next = rawArgs[i + 1];
      if (next === undefined || next.startsWith('--')) {
        throw new RangeError(`Flag "${arg}" requires a value\n\n${TRADER_USAGE}`);
      }
      flags.set(arg, next);
      i++;
    } else {
      if (commandName === 'explain' || commandName === 'evaluate') {
        if (positional !== null) {
          throw new RangeError(`Unexpected argument "${arg}"\n\n${TRADER_USAGE}`);
        }
        positional = arg;
      } else {
        throw new RangeError(`Unexpected argument "${arg}"\n\n${TRADER_USAGE}`);
      }
    }
  }

  const allowed = ALLOWED_FLAGS[commandName];
  for (const flag of flags.keys()) {
    if (!allowed.has(flag)) {
      throw new RangeError(`Unknown flag "${flag}" for command "${commandName}"\n\n${TRADER_USAGE}`);
    }
  }

  const caller = flags.has('--caller') ? parseCaller(flags.get('--caller')!) : DEFAULT_CLI_CALLER;

  let command: TraderCommand;

  switch (commandName) {
    case 'status': {
      command = { name: 'status' };
      break;
    }
    case 'account': {
      if (!flags.has('--book')) {
        throw new RangeError(`account command requires --book\n\n${TRADER_USAGE}`);
      }
      const book = parseBook(flags.get('--book')!);
      command = { name: 'account', book };
      break;
    }
    case 'positions': {
      const book = flags.has('--book') ? parseBook(flags.get('--book')!) : undefined;
      let status: PositionStatus | undefined;
      if (flags.has('--status')) {
        const rawStatus = flags.get('--status')!;
        if (!(POSITION_STATUSES as readonly string[]).includes(rawStatus)) {
          throw new RangeError(`--status for positions must be one of ${POSITION_STATUSES.join(', ')}, got ${JSON.stringify(rawStatus)}\n\n${TRADER_USAGE}`);
        }
        status = rawStatus as PositionStatus;
      }
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      command = {
        name: 'positions',
        ...(book && { book }),
        ...(status && { status }),
        ...(limit !== undefined && { limit }),
      };
      break;
    }
    case 'orders': {
      const book = flags.has('--book') ? parseBook(flags.get('--book')!) : undefined;
      let status: OrderStatus | undefined;
      if (flags.has('--status')) {
        const rawStatus = flags.get('--status')!;
        if (!(ORDER_STATUSES as readonly string[]).includes(rawStatus)) {
          throw new RangeError(`--status for orders must be one of ${ORDER_STATUSES.join(', ')}, got ${JSON.stringify(rawStatus)}\n\n${TRADER_USAGE}`);
        }
        status = rawStatus as OrderStatus;
      }
      const fromMs = flags.has('--from') ? parseTime('--from', flags.get('--from')!) : undefined;
      const toMs = flags.has('--to') ? parseTime('--to', flags.get('--to')!) : undefined;
      if (fromMs !== undefined && toMs !== undefined && toMs <= fromMs) {
        throw new RangeError(`--to (${toMs}) must be strictly after --from (${fromMs})\n\n${TRADER_USAGE}`);
      }
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      command = {
        name: 'orders',
        ...(book && { book }),
        ...(status && { status }),
        ...(fromMs !== undefined && { fromMs }),
        ...(toMs !== undefined && { toMs }),
        ...(limit !== undefined && { limit }),
      };
      break;
    }
    case 'fills': {
      const book = flags.has('--book') ? parseBook(flags.get('--book')!) : undefined;
      const fromMs = flags.has('--from') ? parseTime('--from', flags.get('--from')!) : undefined;
      const toMs = flags.has('--to') ? parseTime('--to', flags.get('--to')!) : undefined;
      if (fromMs !== undefined && toMs !== undefined && toMs <= fromMs) {
        throw new RangeError(`--to (${toMs}) must be strictly after --from (${fromMs})\n\n${TRADER_USAGE}`);
      }
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      command = {
        name: 'fills',
        ...(book && { book }),
        ...(fromMs !== undefined && { fromMs }),
        ...(toMs !== undefined && { toMs }),
        ...(limit !== undefined && { limit }),
      };
      break;
    }
    case 'funding': {
      const book = flags.has('--book') ? parseBook(flags.get('--book')!) : undefined;
      const fromMs = flags.has('--from') ? parseTime('--from', flags.get('--from')!) : undefined;
      const toMs = flags.has('--to') ? parseTime('--to', flags.get('--to')!) : undefined;
      if (fromMs !== undefined && toMs !== undefined && toMs <= fromMs) {
        throw new RangeError(`--to (${toMs}) must be strictly after --from (${fromMs})\n\n${TRADER_USAGE}`);
      }
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      command = {
        name: 'funding',
        ...(book && { book }),
        ...(fromMs !== undefined && { fromMs }),
        ...(toMs !== undefined && { toMs }),
        ...(limit !== undefined && { limit }),
      };
      break;
    }
    case 'scores': {
      const symbol = flags.has('--symbol') ? parseSymbol(flags.get('--symbol')!, '--symbol') : undefined;
      const fromMs = flags.has('--from') ? parseTime('--from', flags.get('--from')!) : undefined;
      const toMs = flags.has('--to') ? parseTime('--to', flags.get('--to')!) : undefined;
      if (fromMs !== undefined && toMs !== undefined && toMs <= fromMs) {
        throw new RangeError(`--to (${toMs}) must be strictly after --from (${fromMs})\n\n${TRADER_USAGE}`);
      }
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      command = {
        name: 'scores',
        ...(symbol && { symbol }),
        ...(fromMs !== undefined && { fromMs }),
        ...(toMs !== undefined && { toMs }),
        ...(limit !== undefined && { limit }),
      };
      break;
    }
    case 'explain': {
      if (positional === null) {
        throw new RangeError(`explain command requires <orderId>\n\n${TRADER_USAGE}`);
      }
      const orderId = parseOrderId(positional);
      command = { name: 'explain', orderId };
      break;
    }
    case 'performance': {
      if (!flags.has('--book')) {
        throw new RangeError(`performance command requires --book\n\n${TRADER_USAGE}`);
      }
      if (!flags.has('--from')) {
        throw new RangeError(`performance command requires --from\n\n${TRADER_USAGE}`);
      }
      const book = parseBook(flags.get('--book')!);
      const fromMs = parseTime('--from', flags.get('--from')!);
      let toMs: number;
      if (flags.has('--to')) {
        toMs = parseTime('--to', flags.get('--to')!);
      } else {
        if (typeof nowMs !== 'number' || !Number.isFinite(nowMs)) {
          throw new RangeError(`nowMs must be a finite number\n\n${TRADER_USAGE}`);
        }
        toMs = nowMs;
      }
      if (toMs <= fromMs) {
        throw new RangeError(`--to (${toMs}) must be strictly after --from (${fromMs})\n\n${TRADER_USAGE}`);
      }
      command = { name: 'performance', book, fromMs, toMs };
      break;
    }
    case 'audit': {
      const kind = flags.has('--kind') ? parseKind(flags.get('--kind')!) : undefined;
      const fromMs = flags.has('--from') ? parseTime('--from', flags.get('--from')!) : undefined;
      const toMs = flags.has('--to') ? parseTime('--to', flags.get('--to')!) : undefined;
      if (fromMs !== undefined && toMs !== undefined && toMs <= fromMs) {
        throw new RangeError(`--to (${toMs}) must be strictly after --from (${fromMs})\n\n${TRADER_USAGE}`);
      }
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      command = {
        name: 'audit',
        ...(kind && { kind }),
        ...(fromMs !== undefined && { fromMs }),
        ...(toMs !== undefined && { toMs }),
        ...(limit !== undefined && { limit }),
      };
      break;
    }
    case 'changes': {
      command = { name: 'changes' };
      break;
    }
    case 'pairs': {
      if (!flags.has('--signal')) {
        throw new RangeError(`pairs command requires --signal\n\n${TRADER_USAGE}`);
      }
      const raw = flags.get('--signal')!;
      if (!Object.prototype.hasOwnProperty.call(PAIR_SIGNALS, raw)) {
        throw new RangeError(`--signal must be one of ${Object.keys(PAIR_SIGNALS).join(', ')}, got ${JSON.stringify(raw)}\n\n${TRADER_USAGE}`);
      }
      const fromMs = flags.has('--from') ? parseTime('--from', flags.get('--from')!) : undefined;
      const toMs = flags.has('--to') ? parseTime('--to', flags.get('--to')!) : undefined;
      if (fromMs !== undefined && toMs !== undefined && toMs <= fromMs) {
        throw new RangeError(`--to (${toMs}) must be strictly after --from (${fromMs})\n\n${TRADER_USAGE}`);
      }
      const venue = flags.has('--venue') ? parseVenue(flags.get('--venue')!) : undefined;
      command = {
        name: 'pairs',
        signal: raw as PairSignal,
        ...(fromMs !== undefined && { fromMs }),
        ...(toMs !== undefined && { toMs }),
        ...(venue && { venue }),
      };
      break;
    }
    case 'evaluate': {
      if (positional === null) {
        throw new RangeError(`evaluate command requires <symbol>\n\n${TRADER_USAGE}`);
      }
      const symbol = parseSymbol(positional, 'evaluate symbol');
      command = { name: 'evaluate', symbol };
      break;
    }
    case 'demo': {
      const fromMs = flags.has('--from') ? parseTime('--from', flags.get('--from')!) : undefined;
      const toMs = flags.has('--to') ? parseTime('--to', flags.get('--to')!) : undefined;
      if (fromMs !== undefined && toMs !== undefined && toMs <= fromMs) {
        throw new RangeError(`--to (${toMs}) must be strictly after --from (${fromMs})\n\n${TRADER_USAGE}`);
      }
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      command = {
        name: 'demo',
        ...(fromMs !== undefined && { fromMs }),
        ...(toMs !== undefined && { toMs }),
        ...(limit !== undefined && { limit }),
      };
      break;
    }
    case 'live': {
      const venue = flags.has('--venue') ? parseVenue(flags.get('--venue')!) : undefined;
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      const tradeId = flags.has('--trade') ? parseTradeId(flags.get('--trade')!) : undefined;
      command = {
        name: 'live',
        ...(venue && { venue }),
        ...(limit !== undefined && { limit }),
        ...(tradeId !== undefined && { tradeId }),
      };
      break;
    }
    case 'live-halt': {
      const venue = flags.has('--venue') ? parseVenue(flags.get('--venue')!) : undefined;
      command = {
        name: 'live-halt',
        ...(venue && { venue }),
      };
      break;
    }
    case 'live-flatten': {
      if (!flags.has('--venue')) {
        throw new RangeError(`live-flatten command requires --venue\n\n${TRADER_USAGE}`);
      }
      const venue = parseVenue(flags.get('--venue')!);
      command = { name: 'live-flatten', venue };
      break;
    }
    case 'live-unhalt': {
      if (!flags.has('--venue')) {
        throw new RangeError(`live-unhalt command requires --venue\n\n${TRADER_USAGE}`);
      }
      const venue = parseVenue(flags.get('--venue')!);
      command = { name: 'live-unhalt', venue };
      break;
    }
    case 'signals': {
      const limit = flags.has('--limit') ? parseLimit(flags.get('--limit')!) : undefined;
      command = {
        name: 'signals',
        ...(limit !== undefined && { limit }),
      };
      break;
    }
    case 'pause':
    case 'resume':
    case 'kill':
    case 'unkill':
    case 'flatten':
    case 'demo-halt':
    case 'demo-flatten':
    case 'demo-unhalt':
    case 'signals-mute':
    case 'signals-unmute': {
      command = { name: commandName };
      break;
    }
    default: {
      throw new RangeError(`Unknown command "${commandName}"\n\n${TRADER_USAGE}`);
    }
  }

  return { command, caller };
}
