import { createHmac } from 'node:crypto';

/**
 * The signed transport of the two-venue Binance USDT-M futures client.
 *
 * It can send a request to exactly two hosts, chosen at construction by an explicit `venue`
 * argument: the DEMO venue for the trial and the LIVE venue for real money. Everything that makes a
 * request safe is decided here and not left to a caller:
 *
 *  1. The host is fixed at construction and held in a private field. No option, path or parameter
 *     can change it.
 *  2. A key pair belongs to one venue by the NAME of its environment variables.
 *  3. Every request that is not a GET is a write, whatever the caller says, and a write is sent
 *     only by a transport built with `writesEnabled: true`, on a clock that was measured.
 *  4. After a 429 or a 418 nothing is sent until the pause has ended.
 *  5. Nothing secret is ever part of an error.
 *  6. The transport never repeats a request by itself.
 */

export const VENUES = ['demo', 'live'] as const;
export type Venue = (typeof VENUES)[number];

/** The only two hosts this transport can reach. Frozen. */
export const VENUE_HOSTS: Readonly<Record<Venue, string>> = Object.freeze({
  demo: 'https://demo-fapi.binance.com',
  live: 'https://fapi.binance.com',
});

/** The environment names of each venue's key pair. Frozen (the inner objects too). */
export const VENUE_KEY_ENV: Readonly<Record<Venue, Readonly<{ key: string; secret: string }>>> = Object.freeze({
  demo: Object.freeze({ key: 'BINANCE_TRIAL_API_KEY', secret: 'BINANCE_TRIAL_API_SECRET' }),
  live: Object.freeze({ key: 'BINANCE_LIVE_API_KEY', secret: 'BINANCE_LIVE_API_SECRET' }),
});

export function isVenue(value: unknown): value is Venue {
  return value === 'demo' || value === 'live';
}

/** A pause of 429 without a usable Retry-After header. */
export const RATE_LIMIT_DEFAULT_PAUSE_MS = 60_000;
/** A pause of 418 without a usable Retry-After header or a "banned until" time. */
export const BAN_DEFAULT_PAUSE_MS = 600_000;
/** No pause of a 429 is longer than this, whatever the header says. */
export const MAX_PAUSE_MS = 3_600_000;
/** No pause of a 418 is longer than this: the venue's bans run from 2 minutes to 3 days. */
export const MAX_BAN_MS = 3 * 86_400_000;
/** A clock offset older than this is measured again before the next signed request. */
export const CLOCK_MAX_AGE_MS = 600_000;
/** A write is refused while the measured offset is further from 0 than this. */
export const CLOCK_MAX_OFFSET_MS = 1_000;
/** A measurement of the clock whose round trip took longer than this is too coarse and is not stored. */
export const CLOCK_MAX_ROUND_TRIP_MS = 2_000;

/** Parameter names the transport sets itself. A caller may not pass them. */
export const RESERVED_PARAMS: readonly string[] = Object.freeze(['timestamp', 'recvWindow', 'signature']);

/**
 * Venue codes of a 4xx answer that do NOT say the request was refused: the venue itself reports
 * that it does not know whether the request was executed, or that it timed out inside the venue.
 * The same list the demo follower uses.
 */
export const OUTCOME_UNKNOWN_CODES: readonly number[] = Object.freeze([-1000, -1001, -1006, -1007, -1008, -4116]);

/** The longest venue text kept on an error. */
const VENUE_TEXT_MAX = 300;

/**
 * The venue answered with a status outside 200 to 299, or with a 2xx body that cannot be read (then
 * the status is 200 and the code null). Use `venueOutcome` to tell a refusal from an unknown outcome.
 */
export class VenueError extends Error {
  readonly status: number;
  readonly code: number | null;
  /** The venue's own `msg`, redacted and cut short. Null when it sent none. */
  readonly venueMsg: string | null;
  constructor(message: string, status: number, code: number | null, venueMsg: string | null = null) {
    super(message);
    this.name = 'VenueError';
    this.status = status;
    this.code = code;
    this.venueMsg = venueMsg;
  }
}

/** No answer: a timeout or a network failure. For a write the outcome is UNKNOWN. */
export class VenueNetworkError extends Error {
  readonly timedOut: boolean;
  constructor(message: string, timedOut: boolean) {
    super(message);
    this.name = 'VenueNetworkError';
    this.timedOut = timedOut;
  }
}

/** A write was asked of a transport built without writes. Nothing was sent. */
export class VenueWritesDisabledError extends Error {
  constructor(action: string) {
    super(action);
    this.name = 'VenueWritesDisabledError';
  }
}

export type VenuePauseReason = 'rate_limit' | 'banned' | 'clock';

/** The request was NOT sent: the transport is pausing, or the clock is not usable. */
export class VenuePausedError extends Error {
  readonly reason: VenuePauseReason;
  /** Epoch ms until which the pause lasts. For 'clock' it is the time of the refusal. */
  readonly until: number;
  constructor(message: string, reason: VenuePauseReason, until: number) {
    super(message);
    this.name = 'VenuePausedError';
    this.reason = reason;
    this.until = until;
  }
}

/** The environment or the options cannot give a safe transport. */
export class VenueConfigError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'VenueConfigError';
  }
}

/**
 * What an error of a request says about the request itself.
 *
 * not_sent: the request never left (writes off, a pause, an unusable clock, a bad argument).
 * refused: the venue answered that it did not execute the request.
 * unknown: the request may or may not have been executed. A caller must ask the venue before it
 *          sends again, and must never read this as a refusal.
 */
export type VenueOutcome = 'not_sent' | 'refused' | 'unknown';

export function venueOutcome(err: unknown): VenueOutcome {
  if (err instanceof VenueWritesDisabledError || err instanceof VenuePausedError || err instanceof RangeError) {
    return 'not_sent';
  }
  if (err instanceof VenueError) {
    // 408 is a timeout inside the venue. 5xx, a 3xx and an unreadable 2xx say nothing.
    if (err.status < 400 || err.status > 499 || err.status === 408) {
      return 'unknown';
    }
    // A 4xx without a whole-number code is not the venue's own refusal (a proxy page, for example).
    if (typeof err.code !== 'number' || !Number.isInteger(err.code)) {
      return 'unknown';
    }
    if (OUTCOME_UNKNOWN_CODES.includes(err.code)) {
      return 'unknown';
    }
    return 'refused';
  }
  // A network error, a timeout and anything this module does not know.
  return 'unknown';
}

export type VenueParam = string | number | boolean;

export interface VenueTransportOptions {
  venue: Venue;
  apiKey: string;
  apiSecret: string;
  /** Every request that is not a GET throws while this is false. Default false. */
  writesEnabled?: boolean;
  /** Default 5000. */
  recvWindow?: number;
  /** Default 10000. */
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
  /** Default Date.now. */
  now?: () => number;
}

/**
 * Formats a number for a query string without an exponent and without binary noise: the shortest
 * decimal form of its 15 significant digits. A price or quantity already on the venue's grid is
 * written exactly as it reads (97123.4 stays 97123.4, never 97123.399999999994).
 *
 * A value that does not survive that rounding (more than 15 significant digits, or so small that it
 * would be written as zero) throws: it cannot be a number on a venue's grid, and sending a rounded
 * neighbour of it would be a different order.
 *
 * A whole number is written digit for digit up to Number.MAX_SAFE_INTEGER. The venue's ids of
 * conditional orders are whole numbers of 16 digits (1000000296245676 on the demo venue, seen
 * 2026-11-21), so no smaller bound may apply to them: with a bound of 1e15 no stop could be cancelled.
 */
export function formatVenueNumber(value: number): string {
  if (!Number.isFinite(value)) {
    throw new RangeError('formatVenueNumber requires a finite number');
  }
  if (value === 0) {
    return '0';
  }
  // A whole number (a leverage, an order id, a time in ms) is written digit for digit.
  if (Number.isSafeInteger(value)) {
    return String(value);
  }
  // A whole number beyond the safe range has lost digits already: it is not the id the venue sent.
  if (Number.isInteger(value)) {
    throw new RangeError('formatVenueNumber: a whole number beyond Number.MAX_SAFE_INTEGER has lost digits');
  }
  // A fraction needs room for its decimals inside 15 significant digits.
  if (Math.abs(value) >= 1e9) {
    throw new RangeError('formatVenueNumber: a number with a fraction must be below 1e9 in magnitude');
  }
  const v = Number(value.toPrecision(15));
  let text = String(v);
  const at = text.search(/e/i);
  if (at !== -1) {
    // Only a magnitude below 1e-6 reaches here: the bound above keeps large numbers out of exponent form.
    const mantissa = text.slice(0, at);
    const exponent = Number(text.slice(at + 1));
    const dot = mantissa.indexOf('.');
    const mantissaDecimals = dot === -1 ? 0 : mantissa.length - dot - 1;
    text = v.toFixed(Math.min(100, mantissaDecimals - exponent));
  }
  // A few units in the last place is float noise (0.1 + 0.2). Anything more is another number.
  if (!(Math.abs(Number(text) - value) <= 4 * Number.EPSILON * Math.abs(value))) {
    throw new RangeError('formatVenueNumber: the value has more precision than a venue number can carry');
  }
  return text;
}

function redactSecrets(text: string, apiKey?: string, apiSecret?: string): string {
  let result = text;
  if (apiKey && apiKey.length > 4) {
    result = result.replaceAll(apiKey, '[redacted]');
  }
  if (apiSecret && apiSecret.length > 4) {
    result = result.replaceAll(apiSecret, '[redacted]');
  }
  result = result.replace(/signature=[0-9a-fA-F]+/gi, 'signature=[redacted]');
  return result;
}

/** A path this transport will call: /fapi/v<digit>/ and then letters and slashes only. */
const PATH_PATTERN = /^\/fapi\/v\d\/[A-Za-z]+(\/[A-Za-z]+)*$/;

/** The venue's code of an error body: a whole number, or a string of digits with an optional minus. */
function readVenueCode(body: unknown): number | null {
  if (typeof body !== 'object' || body === null || Array.isArray(body) || !('code' in body)) {
    return null;
  }
  const raw = (body as { code: unknown }).code;
  if (typeof raw === 'number') {
    return Number.isInteger(raw) ? raw : null;
  }
  if (typeof raw === 'string' && /^-?\d+$/.test(raw)) {
    const n = Number(raw);
    return Number.isSafeInteger(n) ? n : null;
  }
  return null;
}

export class VenueTransport {
  readonly writesEnabled: boolean;
  // Private fields: nothing outside this class can read the keys or change the host after construction.
  readonly #venue: Venue;
  readonly #host: string;
  readonly #apiKey: string;
  readonly #apiSecret: string;
  readonly #recvWindow: number;
  readonly #timeoutMs: number;
  readonly #fetchImpl: typeof fetch;
  readonly #now: () => number;

  #clockOffset: number | null = null;
  #clockMeasuredAt: number | null = null;
  #clockIsStale = false;
  #pause: { reason: 'rate_limit' | 'banned'; until: number } | null = null;
  #usedWeight1m: number | null = null;

  constructor(options: VenueTransportOptions) {
    if (!isVenue(options.venue)) {
      throw new VenueConfigError('invalid venue');
    }
    if (
      typeof options.apiKey !== 'string' ||
      options.apiKey.length === 0 ||
      typeof options.apiSecret !== 'string' ||
      options.apiSecret.length === 0
    ) {
      throw new VenueConfigError('apiKey and apiSecret must be non-empty strings');
    }
    if (
      options.timeoutMs !== undefined &&
      (!Number.isFinite(options.timeoutMs) || options.timeoutMs <= 0)
    ) {
      throw new RangeError('timeoutMs must be a finite number > 0');
    }
    if (
      options.recvWindow !== undefined &&
      (!Number.isFinite(options.recvWindow) || options.recvWindow <= 0)
    ) {
      throw new RangeError('recvWindow must be a finite number > 0');
    }

    this.#venue = options.venue;
    this.#host = VENUE_HOSTS[options.venue];
    this.#apiKey = options.apiKey;
    this.#apiSecret = options.apiSecret;
    this.writesEnabled = options.writesEnabled === true;
    this.#recvWindow = options.recvWindow ?? 5000;
    this.#timeoutMs = options.timeoutMs ?? 10000;
    this.#fetchImpl = options.fetchImpl ?? fetch;
    this.#now = options.now ?? Date.now;
    // The public fields cannot be reassigned at runtime either.
    Object.freeze(this);
  }

  /** The venue this transport was built for. It cannot be changed. */
  get venue(): Venue {
    return this.#venue;
  }

  /**
   * Builds a transport from the environment of ONE venue. Returns null when that venue's key or
   * secret is missing or empty. Throws VenueConfigError when `venue` is not a venue, or when the
   * OTHER venue's key or secret is present and not empty.
   */
  static fromEnv(
    venue: Venue,
    env: Record<string, string | undefined>,
    options?: { writesEnabled?: boolean; timeoutMs?: number; fetchImpl?: typeof fetch; now?: () => number }
  ): VenueTransport | null {
    if (!isVenue(venue)) {
      throw new VenueConfigError('invalid venue');
    }

    const otherVenue: Venue = venue === 'demo' ? 'live' : 'demo';
    const otherKeys = VENUE_KEY_ENV[otherVenue];
    const otherKeyVal = env[otherKeys.key];
    const otherSecretVal = env[otherKeys.secret];
    const otherPresent =
      (typeof otherKeyVal === 'string' && otherKeyVal.length > 0) ||
      (typeof otherSecretVal === 'string' && otherSecretVal.length > 0);

    if (otherPresent) {
      throw new VenueConfigError('both venue key pairs are present');
    }

    const ownKeys = VENUE_KEY_ENV[venue];
    const ownKey = env[ownKeys.key];
    const ownSecret = env[ownKeys.secret];

    if (!ownKey || !ownSecret || ownKey.length === 0 || ownSecret.length === 0) {
      return null;
    }

    return new VenueTransport({
      venue,
      apiKey: ownKey,
      apiSecret: ownSecret,
      writesEnabled: options?.writesEnabled,
      timeoutMs: options?.timeoutMs,
      fetchImpl: options?.fetchImpl,
      now: options?.now,
    });
  }

  /** Strips the key, the secret and any signature out of a text. */
  redact(text: string): string {
    return redactSecrets(text, this.#apiKey, this.#apiSecret);
  }

  /** Server time minus local time in ms, or null before the first measurement. */
  clockOffsetMs(): number | null {
    return this.#clockOffset;
  }

  /** The running pause, or null. A pause that has ended reads null. */
  pause(): { reason: 'rate_limit' | 'banned'; until: number } | null {
    if (this.#pause && this.#now() < this.#pause.until) {
      return { reason: this.#pause.reason, until: this.#pause.until };
    }
    return null;
  }

  /** The last X-MBX-USED-WEIGHT-1M header seen, or null. */
  usedWeight1m(): number | null {
    return this.#usedWeight1m;
  }

  /**
   * Measures the clock offset with an unsigned GET /fapi/v1/time and stores it. Returns the offset
   * in ms. A measurement whose round trip took longer than CLOCK_MAX_ROUND_TRIP_MS is too coarse to
   * judge a 1 s limit by: it throws and stores nothing.
   */
  async syncClock(): Promise<number> {
    const t0 = this.#now();
    const body = await this.request<unknown>('GET', '/fapi/v1/time', undefined, { signed: false });
    const t1 = this.#now();
    if (
      typeof body !== 'object' ||
      body === null ||
      !('serverTime' in body) ||
      typeof (body as { serverTime: unknown }).serverTime !== 'number' ||
      !Number.isFinite((body as { serverTime: number }).serverTime) ||
      (body as { serverTime: number }).serverTime <= 0
    ) {
      throw new VenueError('GET /fapi/v1/time returned no server time', 200, null);
    }
    const roundTrip = t1 - t0;
    if (!(roundTrip >= 0 && roundTrip <= CLOCK_MAX_ROUND_TRIP_MS)) {
      throw new VenueError(`GET /fapi/v1/time took ${roundTrip} ms, too long to measure the clock`, 200, null);
    }
    const serverTime = (body as { serverTime: number }).serverTime;
    const offset = Math.round(serverTime - (t0 + t1) / 2);
    this.#clockOffset = offset;
    this.#clockMeasuredAt = t1;
    this.#clockIsStale = false;
    return offset;
  }

  /** Throws when a pause is running. */
  #refuseWhilePaused(method: string, path: string): void {
    const active = this.pause();
    if (active) {
      throw new VenuePausedError(
        `${method} ${path} paused: ${active.reason} until ${active.until}`,
        active.reason,
        active.until
      );
    }
  }

  /** Stores the pause a 429 or 418 asks for. A ban is never replaced, and no pause is ever shortened. */
  #storePause(status: number, retryAfterHeader: string | null | undefined, venueMsg: string | null): void {
    const banned = status === 418;
    const now = this.#now();
    const cap = banned ? MAX_BAN_MS : MAX_PAUSE_MS;

    let lengthMs: number | null = null;
    if (retryAfterHeader !== null && retryAfterHeader !== undefined && retryAfterHeader !== '') {
      const seconds = Number(retryAfterHeader);
      if (Number.isFinite(seconds) && seconds > 0) {
        lengthMs = seconds * 1000;
      }
    }
    // The venue's message of a ban carries the end of the ban: "... banned until 1700000000000 ...".
    if (venueMsg !== null) {
      const found = /banned until (\d{13})/i.exec(venueMsg);
      if (found) {
        const untilMs = Number(found[1]) - now;
        if (Number.isFinite(untilMs) && untilMs > 0 && (lengthMs === null || untilMs > lengthMs)) {
          lengthMs = untilMs;
        }
      }
    }
    if (lengthMs === null) {
      lengthMs = banned ? BAN_DEFAULT_PAUSE_MS : RATE_LIMIT_DEFAULT_PAUSE_MS;
    }
    const newUntil = now + Math.min(lengthMs, cap);

    const current = this.pause();
    if (!current) {
      this.#pause = { reason: banned ? 'banned' : 'rate_limit', until: newUntil };
      return;
    }
    const reason = current.reason === 'banned' || banned ? 'banned' : 'rate_limit';
    this.#pause = { reason, until: Math.max(current.until, newUntil) };
  }

  async request<T>(
    method: 'GET' | 'POST' | 'DELETE',
    path: string,
    params?: Record<string, VenueParam>,
    options?: { signed?: boolean; write?: boolean }
  ): Promise<T> {
    if (method !== 'GET' && method !== 'POST' && method !== 'DELETE') {
      throw new RangeError('Invalid method');
    }
    if (typeof path !== 'string' || !PATH_PATTERN.test(path)) {
      throw new RangeError('Invalid path');
    }
    if (params) {
      for (const key of Object.keys(params)) {
        if (RESERVED_PARAMS.includes(key)) {
          throw new RangeError(`The parameter ${key} is set by the transport`);
        }
      }
    }

    // Every request that is not a GET changes something on the venue. The caller's flag can only
    // add to that: it can never turn a POST or a DELETE into a read.
    const isWrite = method !== 'GET' || options?.write === true;
    const isSigned = options?.signed ?? true;

    if (isWrite && !this.writesEnabled) {
      throw new VenueWritesDisabledError(`${method} ${path}`);
    }
    if (isWrite && !isSigned) {
      throw new RangeError('A write must be signed');
    }

    this.#refuseWhilePaused(method, path);

    if (isSigned) {
      const now = this.#now();
      const needsSync =
        this.#clockOffset === null ||
        this.#clockMeasuredAt === null ||
        this.#clockIsStale ||
        now - this.#clockMeasuredAt > CLOCK_MAX_AGE_MS ||
        // The local clock stepped back: the stored measurement says nothing about it any more.
        now < this.#clockMeasuredAt;

      if (needsSync) {
        try {
          await this.syncClock();
        } catch (err) {
          // The measurement may have been answered with a 429 or a 418: then nothing more is sent.
          this.#refuseWhilePaused(method, path);
          if (isWrite) {
            throw new VenuePausedError(`${method} ${path} not sent: clock offset unknown`, 'clock', this.#now());
          }
          if (this.#clockOffset === null) {
            throw err;
          }
        }
      }

      if (isWrite && !(Math.abs(this.#clockOffset as number) <= CLOCK_MAX_OFFSET_MS)) {
        throw new VenuePausedError(
          `${method} ${path} not sent: clock offset ${this.#clockOffset} ms`,
          'clock',
          this.#now()
        );
      }
    }

    const pairs: string[] = [];
    if (params) {
      for (const [key, value] of Object.entries(params)) {
        if (value === undefined || value === null) continue;
        let valStr: string;
        if (typeof value === 'number') {
          valStr = formatVenueNumber(value);
        } else if (typeof value === 'boolean') {
          valStr = value ? 'true' : 'false';
        } else {
          valStr = String(value);
        }
        // Encoded, so a value can never add a parameter of its own to a signed request.
        pairs.push(`${encodeURIComponent(key)}=${encodeURIComponent(valStr)}`);
      }
    }

    if (isSigned) {
      const offset = this.#clockOffset ?? 0;
      const timestamp = Math.round(this.#now() + offset);
      pairs.push(`timestamp=${timestamp}`);
      pairs.push(`recvWindow=${this.#recvWindow}`);
      const queryBeforeSig = pairs.join('&');
      const signature = createHmac('sha256', this.#apiSecret).update(queryBeforeSig).digest('hex');
      pairs.push(`signature=${signature}`);
    }

    const query = pairs.join('&');
    const url = query ? `${this.#host}${path}?${query}` : `${this.#host}${path}`;

    const headers: Record<string, string> = {};
    if (isSigned) {
      headers['X-MBX-APIKEY'] = this.#apiKey;
    }

    const controller = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, this.#timeoutMs);

    let res: Response;
    let text: string;
    try {
      res = await this.#fetchImpl(url, {
        method,
        headers,
        redirect: 'error',
        signal: controller.signal,
      });
      // The timer stays armed while the body is read: a body that never ends is a timeout too.
      text = await res.text();
    } catch (err) {
      if (timedOut) {
        throw new VenueNetworkError(`${method} ${path} timed out after ${this.#timeoutMs} ms`, true);
      }
      const cause = err instanceof Error ? err.message : String(err);
      throw new VenueNetworkError(this.redact(`${method} ${path} failed: ${cause}`).slice(0, VENUE_TEXT_MAX + 100), false);
    } finally {
      clearTimeout(timer);
    }

    const readHeader = (name: string): string | null => {
      if (res && typeof res.headers?.get === 'function') {
        const value = res.headers.get(name);
        return value === undefined ? null : value;
      }
      return null;
    };

    const weightStr = readHeader('x-mbx-used-weight-1m');
    if (weightStr !== null && weightStr !== '') {
      const num = Number(weightStr);
      if (Number.isFinite(num)) {
        this.#usedWeight1m = num;
      }
    }

    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }

    if (!(res.status >= 200 && res.status <= 299)) {
      const code = readVenueCode(body);

      // Redacted first and cut second: a secret that straddles the cut would otherwise survive in part.
      let venueMsg: string | null = null;
      if (
        typeof body === 'object' &&
        body !== null &&
        'msg' in body &&
        (body as { msg: unknown }).msg !== undefined &&
        (body as { msg: unknown }).msg !== null
      ) {
        venueMsg = this.redact(String((body as { msg: unknown }).msg)).slice(0, VENUE_TEXT_MAX);
      }
      let shown: string;
      if (venueMsg !== null) {
        shown = venueMsg;
      } else if (typeof body === 'string' && body.length > 0) {
        shown = this.redact(body).slice(0, 200);
      } else {
        shown = `HTTP ${res.status}`;
      }

      if (res.status === 429 || res.status === 418) {
        this.#storePause(res.status, readHeader('retry-after'), venueMsg);
      }

      if (isSigned && code === -1021) {
        this.#clockIsStale = true;
      }

      throw new VenueError(`${method} ${path} failed: ${shown}`, res.status, code, venueMsg);
    }

    return body as T;
  }
}
