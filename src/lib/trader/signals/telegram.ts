export const TELEGRAM_API_BASE = 'https://api.telegram.org';
export const TELEGRAM_MAX_TEXT = 4096;
/** The longest timeout accepted. Node clamps a timer above 2^31 - 1 ms to 1 ms, which would make every call time out. */
export const TELEGRAM_MAX_TIMEOUT_MS = 120_000;

/** A surrogate half without its partner. JSON would carry it as an escape and Telegram refuses the text. */
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;
/**
 * Control characters of a foreign text (the Unicode category Cc: U+0000 to U+001F and U+007F to
 * U+009F): they could fake a second log line. Built from a string because the category escape
 * needs a newer compile target than this project's.
 */
const CONTROL_CHARS = new RegExp('\\p{Cc}+', 'gu');

const TOKEN_PATTERN = /^\d{5,20}:[A-Za-z0-9_-]{20,}$/;
const CHAT_ID_PATTERN = /^(?:-?\d{5,20}|@[A-Za-z0-9_]{5,32})$/;

/** Telegram answered and refused (HTTP 4xx, or ok: false). Nothing was sent. */
export class TelegramApiError extends Error {
  readonly status: number;
  readonly errorCode: number | null;
  /** Seconds Telegram asks to wait (flood control), or null. */
  readonly retryAfterSec: number | null;

  constructor(
    message: string,
    status: number,
    errorCode: number | null,
    retryAfterSec: number | null
  ) {
    super(message);
    this.name = 'TelegramApiError';
    this.status = status;
    this.errorCode = errorCode;
    this.retryAfterSec = retryAfterSec;
  }
}

/** The outcome is NOT known: a timeout, a network failure, an HTTP 5xx, or an answer that cannot be read. The message may or may not have been sent. */
export class TelegramUnknownOutcomeError extends Error {
  readonly timedOut: boolean;

  constructor(message: string, timedOut: boolean) {
    super(message);
    this.name = 'TelegramUnknownOutcomeError';
    this.timedOut = timedOut;
  }
}

export interface TelegramClientOptions {
  token: string;
  chatId: string;
  /** Default 10_000. A finite number above 0. */
  timeoutMs?: number;
  fetchImpl?: typeof fetch;
  /** Only TELEGRAM_API_BASE is accepted. Present so a test can assert the refusal of anything else. */
  baseUrl?: string;
}

export class TelegramClient {
  readonly #token: string;
  readonly #chatId: string;
  readonly #timeoutMs: number;
  readonly #fetchImpl: typeof fetch;

  constructor(options: TelegramClientOptions) {
    if (typeof options.token !== 'string' || !TOKEN_PATTERN.test(options.token)) {
      throw new RangeError('Invalid Telegram bot token format');
    }
    if (typeof options.chatId !== 'string' || !CHAT_ID_PATTERN.test(options.chatId)) {
      throw new RangeError('Invalid Telegram chat ID format');
    }
    const timeoutMs = options.timeoutMs ?? 10_000;
    if (!Number.isFinite(timeoutMs) || timeoutMs <= 0 || timeoutMs > TELEGRAM_MAX_TIMEOUT_MS) {
      throw new RangeError(`timeoutMs must be a finite number above 0 and at most ${TELEGRAM_MAX_TIMEOUT_MS}`);
    }
    if (options.baseUrl !== undefined && options.baseUrl !== TELEGRAM_API_BASE) {
      throw new RangeError('Refusing to build a Telegram client for another host');
    }

    this.#token = options.token;
    this.#chatId = options.chatId;
    this.#timeoutMs = timeoutMs;
    this.#fetchImpl = options.fetchImpl ?? fetch;
  }

  /** Strips the token (and anything shaped like bot<digits>:<chars>) and the chat id out of text bound for a log or an error. */
  redact(text: string): string {
    let out = text;
    out = out.replace(/bot\d+:[A-Za-z0-9_-]+/g, '[redacted]');
    if (this.#token) {
      out = out.split(this.#token).join('[redacted]');
      const secretPart = this.#token.split(':')[1];
      if (secretPart && secretPart.length >= 20) {
        out = out.split(secretPart).join('[redacted]');
      }
    }
    // The chat id is an address and not a credential, but it has no place in a log or a stored error either.
    out = out.split(this.#chatId).join('[chat]');
    return out;
  }

  async #request<T>(method: string, body: Record<string, unknown>): Promise<T> {
    const url = `${TELEGRAM_API_BASE}/bot${this.#token}/${method}`;
    const controller = new AbortController();
    let didTimeout = false;
    const timer = setTimeout(() => {
      didTimeout = true;
      controller.abort();
    }, this.#timeoutMs);

    let res: Response;
    let text: string;
    try {
      res = await this.#fetchImpl(url, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(body),
        signal: controller.signal,
        redirect: 'error',
      });
      text = await res.text();
    } catch (err: unknown) {
      if (didTimeout) {
        throw new TelegramUnknownOutcomeError(
          `${method} timed out after ${this.#timeoutMs} ms`,
          true
        );
      }
      const msg = err instanceof Error ? err.message : String(err);
      throw new TelegramUnknownOutcomeError(
        this.redact(`${method} failed: ${msg}`).replace(CONTROL_CHARS, ' ').slice(0, 300),
        false
      );
    } finally {
      clearTimeout(timer);
    }

    let json: unknown = null;
    let isJson = false;
    try {
      json = JSON.parse(text);
      isJson = true;
    } catch {
      isJson = false;
    }

    const isObject = isJson && json !== null && typeof json === 'object' && !Array.isArray(json);
    const bodyObj = isObject ? (json as Record<string, unknown>) : null;

    const own = (key: string): unknown =>
      bodyObj !== null && Object.prototype.hasOwnProperty.call(bodyObj, key) ? bodyObj[key] : undefined;

    if (res.status >= 200 && res.status < 300 && own('ok') === true) {
      const result = own('result');
      if (result !== undefined) {
        return result as T;
      }
      throw new TelegramUnknownOutcomeError(
        `${method} answered HTTP ${res.status} without a usable result`,
        false
      );
    }

    // A refusal is an answer that says so: a 4xx that does not claim success, or a 2xx with ok false.
    // A 4xx that claims success and a 3xx say nothing that can be relied on.
    const refused =
      (res.status >= 400 && res.status < 500 && own('ok') !== true) ||
      (res.status >= 200 && res.status < 300 && own('ok') === false);
    if (refused) {
      const rawCode = own('error_code');
      const errorCode =
        typeof rawCode === 'number' && Number.isInteger(rawCode) ? rawCode : null;

      const rawParams = own('parameters');
      const rawRetry =
        rawParams && typeof rawParams === 'object' && !Array.isArray(rawParams)
          ? Object.prototype.hasOwnProperty.call(rawParams, 'retry_after')
            ? (rawParams as Record<string, unknown>).retry_after
            : undefined
          : undefined;
      const retryAfterSec =
        typeof rawRetry === 'number' && Number.isFinite(rawRetry) && rawRetry > 0
          ? rawRetry
          : null;

      const rawDesc = own('description');
      const desc = typeof rawDesc === 'string' && rawDesc.length > 0 ? rawDesc : null;
      // Redacted BEFORE it is cut (a cut could split a token and leave half of it), and without
      // control characters.
      const message = desc
        ? `${method} refused: ${this.redact(desc).replace(CONTROL_CHARS, ' ').slice(0, 200)}`
        : `${method} refused: HTTP ${res.status}`;

      throw new TelegramApiError(message, res.status, errorCode, retryAfterSec);
    }

    throw new TelegramUnknownOutcomeError(
      `${method} answered HTTP ${res.status} without a usable result`,
      false
    );
  }

  /** The bot identity. Used as the start-up check of the token. */
  async getMe(): Promise<{ id: number; username: string | null }> {
    const raw = await this.#request<unknown>('getMe', {});
    if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new TelegramUnknownOutcomeError('getMe result was not an object', false);
    }
    const rawId = (raw as Record<string, unknown>).id;
    if (typeof rawId !== 'number' || !Number.isSafeInteger(rawId) || rawId <= 0) {
      throw new TelegramUnknownOutcomeError('getMe result carried no usable user id', false);
    }
    const rawUsername = (raw as Record<string, unknown>).username;
    const username = typeof rawUsername === 'string' ? rawUsername : null;
    return { id: rawId, username };
  }

  /**
   * Asks Telegram for the configured chat. Resolves when the bot can see it. getMe proves the
   * token only: a wrong chat id, or a bot that was removed from the channel, shows here.
   */
  async checkChat(): Promise<void> {
    const raw = await this.#request<unknown>('getChat', { chat_id: this.#chatId });
    if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new TelegramUnknownOutcomeError('getChat result was not an object', false);
    }
  }

  /** Sends plain text to the configured chat. Resolves with Telegram message id. */
  async sendMessage(args: {
    text: string;
    replyToMessageId?: number;
    silent?: boolean;
  }): Promise<{ messageId: number }> {
    if (
      typeof args?.text !== 'string' ||
      args.text.length < 1 ||
      args.text.length > TELEGRAM_MAX_TEXT
    ) {
      throw new RangeError(
        `text must be a string of 1 to ${TELEGRAM_MAX_TEXT} characters`
      );
    }
    if (args.text.trim().length === 0 || LONE_SURROGATE.test(args.text)) {
      throw new RangeError('text must hold visible, well-formed characters');
    }
    if (
      args.replyToMessageId !== undefined &&
      (typeof args.replyToMessageId !== 'number' ||
        !Number.isSafeInteger(args.replyToMessageId) ||
        args.replyToMessageId <= 0)
    ) {
      throw new RangeError('replyToMessageId must be a whole number above 0');
    }

    const body: Record<string, unknown> = {
      chat_id: this.#chatId,
      text: args.text,
      link_preview_options: { is_disabled: true },
    };
    if (args.silent) {
      body.disable_notification = true;
    }
    if (args.replyToMessageId !== undefined) {
      body.reply_parameters = {
        message_id: args.replyToMessageId,
        allow_sending_without_reply: true,
      };
    }

    const raw = await this.#request<unknown>('sendMessage', body);
    if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new TelegramUnknownOutcomeError('sendMessage result was not an object', false);
    }
    const rawId = (raw as Record<string, unknown>).message_id;
    if (typeof rawId !== 'number' || !Number.isSafeInteger(rawId) || rawId <= 0) {
      throw new TelegramUnknownOutcomeError(
        'sendMessage result carried no usable message id',
        false
      );
    }
    return { messageId: rawId };
  }

  /** Pins a message in the configured chat. */
  async pinMessage(messageId: number, options?: { silent?: boolean }): Promise<void> {
    if (typeof messageId !== 'number' || !Number.isSafeInteger(messageId) || messageId <= 0) {
      throw new RangeError('messageId must be a whole number above 0');
    }
    const silent = options?.silent !== false;
    const body: Record<string, unknown> = {
      chat_id: this.#chatId,
      message_id: messageId,
    };
    if (silent) {
      body.disable_notification = true;
    }
    const raw = await this.#request<unknown>('pinChatMessage', body);
    if (raw !== true) {
      throw new TelegramUnknownOutcomeError('pinChatMessage did not confirm the pin', false);
    }
  }
}

/** True only for a TelegramApiError: the one case in which a caller may be sure nothing was sent. */
export function isTelegramRefusal(err: unknown): err is TelegramApiError {
  return err instanceof TelegramApiError;
}

/**
 * Builds a client from TELEGRAM_BOT_TOKEN and TELEGRAM_SIGNAL_CHAT_ID.
 * { client: null, reason: 'missing' } when either is absent or empty,
 * { client: null, reason: 'invalid' } when either has the wrong shape. Never throws and never
 * returns or logs a value.
 */
export function telegramFromEnv(
  env: Record<string, string | undefined>,
  options?: { timeoutMs?: number; fetchImpl?: typeof fetch }
): { client: TelegramClient; reason: null } | { client: null; reason: 'missing' | 'invalid' } {
  const token = env?.TELEGRAM_BOT_TOKEN;
  const chatId = env?.TELEGRAM_SIGNAL_CHAT_ID;
  if (!token || !chatId) {
    return { client: null, reason: 'missing' };
  }
  try {
    const client = new TelegramClient({
      token,
      chatId,
      timeoutMs: options?.timeoutMs,
      fetchImpl: options?.fetchImpl,
    });
    return { client, reason: null };
  } catch {
    return { client: null, reason: 'invalid' };
  }
}
