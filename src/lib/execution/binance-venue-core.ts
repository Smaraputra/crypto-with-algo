import { createHmac } from 'node:crypto';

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
/** A pause of 418 without a usable Retry-After header. */
export const BAN_DEFAULT_PAUSE_MS = 600_000;
/** No pause is longer than this, whatever the header says. */
export const MAX_PAUSE_MS = 3_600_000;
/** A clock offset older than this is measured again before the next signed request. */
export const CLOCK_MAX_AGE_MS = 600_000;
/** A write is refused while the measured offset is further from 0 than this. */
export const CLOCK_MAX_OFFSET_MS = 1_000;

/** The venue answered with a status outside 200 to 299. For a write with status 500 or above the outcome is UNKNOWN. */
export class VenueError extends Error {
  readonly status: number;
  readonly code: number | null;
  constructor(message: string, status: number, code: number | null) {
    super(message);
    this.name = 'VenueError';
    this.status = status;
    this.code = code;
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

export type VenueParam = string | number | boolean;

export interface VenueTransportOptions {
  venue: Venue;
  apiKey: string;
  apiSecret: string;
  /** Every request made with write: true throws while this is false. Default false. */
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
 */
export function formatVenueNumber(value: number): string {
  if (!Number.isFinite(value) || Math.abs(value) >= 1e15) {
    throw new RangeError('formatVenueNumber requires a finite number with Math.abs(value) < 1e15');
  }
  const v = Number(value.toPrecision(15));
  if (v === 0) {
    return '0';
  }
  const text = String(v);
  const at = text.search(/e/i);
  if (at === -1) {
    return text;
  }
  // Only a magnitude below 1e-6 reaches here: the bound above keeps large numbers out of exponent form.
  const mantissa = text.slice(0, at);
  const exponent = Number(text.slice(at + 1));
  const dot = mantissa.indexOf('.');
  const mantissaDecimals = dot === -1 ? 0 : mantissa.length - dot - 1;
  return v.toFixed(Math.min(100, mantissaDecimals - exponent));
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

export class VenueTransport {
  readonly venue: Venue;
  readonly writesEnabled: boolean;
  private readonly apiKey: string;
  private readonly apiSecret: string;
  private readonly recvWindow: number;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly now: () => number;

  private storedClockOffset: number | null = null;
  private clockMeasuredAt: number | null = null;
  private clockIsStale = false;
  private currentPause: { reason: 'rate_limit' | 'banned'; until: number } | null = null;
  private lastUsedWeight1m: number | null = null;

  constructor(options: VenueTransportOptions) {
    if (!isVenue(options.venue)) {
      throw new VenueConfigError(redactSecrets(`invalid venue: ${options.venue}`));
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

    this.venue = options.venue;
    this.apiKey = options.apiKey;
    this.apiSecret = options.apiSecret;
    this.writesEnabled = options.writesEnabled ?? false;
    this.recvWindow = options.recvWindow ?? 5000;
    this.timeoutMs = options.timeoutMs ?? 10000;
    this.fetchImpl = options.fetchImpl ?? fetch;
    this.now = options.now ?? Date.now;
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
      throw new VenueConfigError(redactSecrets(`invalid venue: ${venue}`));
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
    return redactSecrets(text, this.apiKey, this.apiSecret);
  }

  /** Server time minus local time in ms, or null before the first measurement. */
  clockOffsetMs(): number | null {
    return this.storedClockOffset;
  }

  /** The running pause, or null. A pause that has ended reads null. */
  pause(): { reason: 'rate_limit' | 'banned'; until: number } | null {
    if (this.currentPause && this.now() < this.currentPause.until) {
      return this.currentPause;
    }
    return null;
  }

  /** The last X-MBX-USED-WEIGHT-1M header seen, or null. */
  usedWeight1m(): number | null {
    return this.lastUsedWeight1m;
  }

  /** Measures the clock offset with an unsigned GET /fapi/v1/time and stores it. Returns the offset in ms. */
  async syncClock(): Promise<number> {
    const t0 = this.now();
    const body = await this.request<unknown>('GET', '/fapi/v1/time', undefined, { signed: false });
    const t1 = this.now();
    if (
      typeof body !== 'object' ||
      body === null ||
      !('serverTime' in body) ||
      typeof (body as { serverTime: unknown }).serverTime !== 'number' ||
      !Number.isFinite((body as { serverTime: number }).serverTime) ||
      (body as { serverTime: number }).serverTime <= 0
    ) {
      throw new VenueError(this.redact('GET /fapi/v1/time returned no server time'), 200, null);
    }
    const serverTime = (body as { serverTime: number }).serverTime;
    const offset = Math.round(serverTime - (t0 + t1) / 2);
    this.storedClockOffset = offset;
    this.clockMeasuredAt = t1;
    this.clockIsStale = false;
    return offset;
  }

  async request<T>(
    method: 'GET' | 'POST' | 'DELETE',
    path: string,
    params?: Record<string, VenueParam>,
    options?: { signed?: boolean; write?: boolean }
  ): Promise<T> {
    if (!path.startsWith('/fapi/') || /[?#\s]|\.\./.test(path)) {
      throw new RangeError(this.redact(`Invalid path: ${path}`));
    }

    const isWrite = options?.write ?? false;
    const isSigned = options?.signed ?? true;

    if (isWrite && !this.writesEnabled) {
      throw new VenueWritesDisabledError(this.redact(`${method} ${path}`));
    }

    const activePause = this.pause();
    if (activePause) {
      throw new VenuePausedError(
        this.redact(`${method} ${path} paused: ${activePause.reason} until ${activePause.until}`),
        activePause.reason,
        activePause.until
      );
    }

    if (isSigned) {
      const needsSync =
        this.storedClockOffset === null ||
        this.clockMeasuredAt === null ||
        this.clockIsStale ||
        this.now() - this.clockMeasuredAt > CLOCK_MAX_AGE_MS;

      if (needsSync) {
        try {
          await this.syncClock();
        } catch (err) {
          if (isWrite) {
            throw new VenuePausedError(
              this.redact(`${method} ${path} not sent: clock offset unknown`),
              'clock',
              this.now()
            );
          }
          if (this.storedClockOffset === null) {
            throw err;
          }
        }
      }

      if (isWrite && Math.abs(this.storedClockOffset!) > CLOCK_MAX_OFFSET_MS) {
        throw new VenuePausedError(
          this.redact(`${method} ${path} not sent: clock offset ${this.storedClockOffset} ms`),
          'clock',
          this.now()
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
      const offset = this.storedClockOffset ?? 0;
      const timestamp = Math.round(this.now() + offset);
      pairs.push(`timestamp=${timestamp}`);
      pairs.push(`recvWindow=${this.recvWindow}`);
      const queryBeforeSig = pairs.join('&');
      const signature = createHmac('sha256', this.apiSecret)
        .update(queryBeforeSig)
        .digest('hex');
      pairs.push(`signature=${signature}`);
    }

    const query = pairs.join('&');
    const url = query
      ? `${VENUE_HOSTS[this.venue]}${path}?${query}`
      : `${VENUE_HOSTS[this.venue]}${path}`;

    const headers: Record<string, string> = {};
    if (isSigned) {
      headers['X-MBX-APIKEY'] = this.apiKey;
    }

    const controller = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, this.timeoutMs);

    let res: Response;
    let text: string;
    try {
      res = await this.fetchImpl(url, {
        method,
        headers,
        redirect: 'error',
        signal: controller.signal,
      });
      // The timer stays armed while the body is read: a body that never ends is a timeout too.
      text = await res.text();
    } catch (err) {
      if (timedOut) {
        throw new VenueNetworkError(
          this.redact(`${method} ${path} timed out after ${this.timeoutMs} ms`),
          true
        );
      }
      const cause = err instanceof Error ? err.message : String(err);
      throw new VenueNetworkError(this.redact(`${method} ${path} failed: ${cause}`), false);
    } finally {
      clearTimeout(timer);
    }

    if (res && typeof res.headers?.get === 'function') {
      const weightStr = res.headers.get('x-mbx-used-weight-1m');
      if (weightStr !== null && weightStr !== undefined && weightStr !== '') {
        const num = Number(weightStr);
        if (Number.isFinite(num)) {
          this.lastUsedWeight1m = num;
        }
      }
    }

    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }

    if (res.status < 200 || res.status > 299) {
      let code: number | null = null;
      if (typeof body === 'object' && body !== null && 'code' in body) {
        const c = Number((body as { code: unknown }).code);
        if (Number.isInteger(c)) {
          code = c;
        }
      }

      let msg: string;
      if (
        typeof body === 'object' &&
        body !== null &&
        'msg' in body &&
        (body as { msg: unknown }).msg !== undefined &&
        (body as { msg: unknown }).msg !== null
      ) {
        msg = String((body as { msg: unknown }).msg);
      } else if (typeof body === 'string' && body.length > 0) {
        msg = body.slice(0, 200);
      } else {
        msg = `HTTP ${res.status}`;
      }

      if (res.status === 429 || res.status === 418) {
        const newReason: 'rate_limit' | 'banned' = res.status === 418 ? 'banned' : 'rate_limit';
        const defaultMs = res.status === 418 ? BAN_DEFAULT_PAUSE_MS : RATE_LIMIT_DEFAULT_PAUSE_MS;
        let retryAfterSeconds: number | null = null;
        if (res.headers && typeof res.headers.get === 'function') {
          const h = res.headers.get('retry-after');
          if (h !== null && h !== undefined && h !== '') {
            const s = Number(h);
            if (Number.isFinite(s) && s > 0) {
              retryAfterSeconds = s;
            }
          }
        }

        let pauseMs = retryAfterSeconds !== null ? retryAfterSeconds * 1000 : defaultMs;
        if (pauseMs > MAX_PAUSE_MS) {
          pauseMs = MAX_PAUSE_MS;
        }
        const newUntil = this.now() + pauseMs;

        const currentActive = this.pause();
        if (currentActive) {
          if (currentActive.reason === 'banned') {
            if (newReason === 'banned') {
              this.currentPause = {
                reason: 'banned',
                until: Math.max(currentActive.until, newUntil),
              };
            }
          } else {
            if (newReason === 'banned') {
              this.currentPause = {
                reason: 'banned',
                until: Math.max(currentActive.until, newUntil),
              };
            } else {
              this.currentPause = {
                reason: 'rate_limit',
                until: Math.max(currentActive.until, newUntil),
              };
            }
          }
        } else {
          this.currentPause = {
            reason: newReason,
            until: newUntil,
          };
        }
      }

      if (isSigned && code === -1021) {
        this.clockIsStale = true;
      }

      throw new VenueError(this.redact(`${method} ${path} failed: ${msg}`), res.status, code);
    }

    return body as T;
  }
}
