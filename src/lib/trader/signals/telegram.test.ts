// @vitest-environment node
import { describe, it, expect, vi, afterEach } from 'vitest';
import {
  TELEGRAM_API_BASE,
  TELEGRAM_MAX_TEXT,
  TelegramApiError,
  TelegramUnknownOutcomeError,
  TelegramClient,
  isTelegramRefusal,
  telegramFromEnv,
} from './telegram';

const TOKEN = '123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw_test';
const CHAT = '-1001234567890';

interface RecordedCall {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: unknown;
  redirect?: RequestRedirect;
  hasSignal: boolean;
}

function stubFetch(
  body: unknown,
  init: { ok?: boolean; status?: number; headers?: Record<string, string> } = {}
) {
  const calls: RecordedCall[] = [];
  const impl = vi.fn(async (url: string | URL | Request, options?: RequestInit) => {
    let parsedBody: unknown = undefined;
    if (typeof options?.body === 'string') {
      try {
        parsedBody = JSON.parse(options.body);
      } catch {
        parsedBody = options.body;
      }
    }
    const headers: Record<string, string> = {};
    if (options?.headers) {
      if (options.headers instanceof Headers) {
        options.headers.forEach((v, k) => {
          headers[k] = v;
        });
      } else if (Array.isArray(options.headers)) {
        for (const [k, v] of options.headers) headers[k] = v;
      } else {
        Object.assign(headers, options.headers);
      }
    }
    calls.push({
      url: String(url),
      method: options?.method ?? 'GET',
      headers,
      body: parsedBody,
      redirect: options?.redirect,
      hasSignal: Boolean(options?.signal),
    });
    const status = init.status ?? 200;
    const ok = init.ok ?? (status >= 200 && status < 300);
    return {
      ok,
      status,
      headers: new Headers(init.headers),
      text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
    } as Response;
  });
  return { impl: impl as unknown as typeof fetch, calls };
}

function createClient(
  body: unknown = { ok: true, result: {} },
  init: { ok?: boolean; status?: number } = {},
  overrides: Partial<ConstructorParameters<typeof TelegramClient>[0]> = {}
) {
  const { impl, calls } = stubFetch(body, init);
  const client = new TelegramClient({
    token: TOKEN,
    chatId: CHAT,
    fetchImpl: impl,
    ...overrides,
  });
  return { client, calls };
}

/** Any control character (Unicode category Cc). */
const ANY_CONTROL_CHAR = new RegExp('\\p{Cc}', 'u');

describe('TelegramClient', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('1. constructor validates token, chatId, timeoutMs and baseUrl', () => {
    expect(() => new TelegramClient({ token: TOKEN, chatId: CHAT })).not.toThrow();
    expect(() => new TelegramClient({ token: TOKEN, chatId: '@my_channel' })).not.toThrow();
    expect(
      () => new TelegramClient({ token: TOKEN, chatId: CHAT, baseUrl: TELEGRAM_API_BASE })
    ).not.toThrow();

    const badTokens = [
      '123456789AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw_test',
      '123456789:AAHdqTcv CH1vGWJxfSeofSAs0K5PALDsaw_test',
      '1234:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw_test',
      '12345:0123456789',
      '',
    ];
    for (const badToken of badTokens) {
      expect(
        () => new TelegramClient({ token: badToken, chatId: CHAT }),
        `token ${badToken}`
      ).toThrow(RangeError);
      try {
        new TelegramClient({ token: badToken, chatId: CHAT });
      } catch (err: unknown) {
        const msg = String((err as Error).message);
        expect(msg).not.toContain(TOKEN);
        expect(msg).not.toContain(CHAT);
      }
    }

    const badChats = ['abc', '12', '@ab', ''];
    for (const badChat of badChats) {
      expect(
        () => new TelegramClient({ token: TOKEN, chatId: badChat }),
        `chat ${badChat}`
      ).toThrow(RangeError);
      try {
        new TelegramClient({ token: TOKEN, chatId: badChat });
      } catch (err: unknown) {
        const msg = String((err as Error).message);
        expect(msg).not.toContain(TOKEN);
        expect(msg).not.toContain(CHAT);
      }
    }

    const badTimeouts = [0, -1, NaN, Infinity];
    for (const badTimeout of badTimeouts) {
      expect(
        () => new TelegramClient({ token: TOKEN, chatId: CHAT, timeoutMs: badTimeout }),
        `timeoutMs ${badTimeout}`
      ).toThrow(RangeError);
    }

    const badHosts = [
      'https://api.telegram.org.evil.example',
      'http://api.telegram.org',
      'https://example.com',
    ];
    for (const badHost of badHosts) {
      expect(
        () => new TelegramClient({ token: TOKEN, chatId: CHAT, baseUrl: badHost }),
        `baseUrl ${badHost}`
      ).toThrow(RangeError);
      try {
        new TelegramClient({ token: TOKEN, chatId: CHAT, baseUrl: badHost });
      } catch (err: unknown) {
        const msg = String((err as Error).message);
        expect(msg).not.toContain(TOKEN);
        expect(msg).not.toContain(CHAT);
      }
    }
  });

  it('2. sendMessage happy path: POST with headers, redirect error, signal, body shape and resolves messageId', async () => {
    const { client, calls } = createClient({ ok: true, result: { message_id: 42 } });
    const res = await client.sendMessage({ text: 'hello & <b>' });

    expect(res).toEqual({ messageId: 42 });
    expect(calls).toHaveLength(1);
    expect(calls[0].method).toBe('POST');
    expect(calls[0].url).toBe(`https://api.telegram.org/bot${TOKEN}/sendMessage`);
    expect(calls[0].headers['content-type']).toBe('application/json');
    expect(calls[0].redirect).toBe('error');
    expect(calls[0].hasSignal).toBe(true);
    expect(calls[0].body).toEqual({
      chat_id: CHAT,
      text: 'hello & <b>',
      link_preview_options: { is_disabled: true },
    });
    expect('parse_mode' in (calls[0].body as Record<string, unknown>)).toBe(false);
  });

  it('3. sendMessage with replyToMessageId and silent adds reply_parameters and disable_notification', async () => {
    const { client, calls } = createClient({ ok: true, result: { message_id: 43 } });
    await client.sendMessage({ text: 'reply text', replyToMessageId: 7, silent: true });

    expect(calls).toHaveLength(1);
    expect(calls[0].body).toEqual({
      chat_id: CHAT,
      text: 'reply text',
      link_preview_options: { is_disabled: true },
      disable_notification: true,
      reply_parameters: { message_id: 7, allow_sending_without_reply: true },
    });
  });

  it('4. sendMessage refuses empty, oversized or non-string text and invalid replyToMessageId before any fetch', async () => {
    const { client, calls } = createClient({ ok: true, result: { message_id: 100 } });

    await expect(client.sendMessage({ text: '' })).rejects.toThrow(RangeError);
    await expect(client.sendMessage({ text: 'a'.repeat(TELEGRAM_MAX_TEXT + 1) })).rejects.toThrow(RangeError);
    await expect(client.sendMessage({ text: 123 as unknown as string })).rejects.toThrow(RangeError);
    await expect(client.sendMessage({ text: 'hi', replyToMessageId: 0 })).rejects.toThrow(RangeError);
    await expect(client.sendMessage({ text: 'hi', replyToMessageId: 1.5 })).rejects.toThrow(RangeError);
    await expect(client.sendMessage({ text: 'hi', replyToMessageId: -3 })).rejects.toThrow(RangeError);
    expect(calls).toHaveLength(0);

    const maxText = 'a'.repeat(TELEGRAM_MAX_TEXT);
    await expect(client.sendMessage({ text: maxText })).resolves.toEqual({ messageId: 100 });
    expect(calls).toHaveLength(1);
  });

  it('5. HTTP 400 refusal rejects with TelegramApiError and isTelegramRefusal is true', async () => {
    const { client } = createClient(
      { ok: false, error_code: 400, description: 'Bad Request: chat not found' },
      { status: 400, ok: false }
    );

    const error = (await client.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramApiError;
    expect(error).toBeInstanceOf(TelegramApiError);
    expect(isTelegramRefusal(error)).toBe(true);
    expect(error.status).toBe(400);
    expect(error.errorCode).toBe(400);
    expect(error.retryAfterSec).toBeNull();
    expect(error.message).toBe('sendMessage refused: Bad Request: chat not found');
  });

  it('6. flood control HTTP 429 parses retryAfterSec from parameters.retry_after', async () => {
    const { client: cFlood } = createClient(
      {
        ok: false,
        error_code: 429,
        description: 'Too Many Requests: retry after 17',
        parameters: { retry_after: 17 },
      },
      { status: 429, ok: false }
    );
    const errFlood = (await cFlood.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramApiError;
    expect(errFlood).toBeInstanceOf(TelegramApiError);
    expect(errFlood.retryAfterSec).toBe(17);

    for (const badRetry of [0, -1, '17', undefined]) {
      const { client: cBad } = createClient(
        {
          ok: false,
          error_code: 429,
          description: 'Too Many Requests',
          ...(badRetry !== undefined ? { parameters: { retry_after: badRetry } } : {}),
        },
        { status: 429, ok: false }
      );
      const errBad = (await cBad.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramApiError;
      expect(errBad).toBeInstanceOf(TelegramApiError);
      expect(errBad.retryAfterSec).toBeNull();
    }
  });

  it('7. HTTP 401, 403, 200 with ok: false, and 400 with HTML body are TelegramApiError', async () => {
    const { client: c401 } = createClient(
      { ok: false, error_code: 401, description: 'Unauthorized' },
      { status: 401, ok: false }
    );
    const err401 = (await c401.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramApiError;
    expect(err401).toBeInstanceOf(TelegramApiError);
    expect(err401.status).toBe(401);

    const { client: c403 } = createClient(
      { ok: false, error_code: 403, description: 'Forbidden' },
      { status: 403, ok: false }
    );
    const err403 = (await c403.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramApiError;
    expect(err403).toBeInstanceOf(TelegramApiError);
    expect(err403.status).toBe(403);

    const { client: c200NotOk } = createClient(
      { ok: false, description: 'x' },
      { status: 200, ok: true }
    );
    const err200NotOk = (await c200NotOk.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramApiError;
    expect(err200NotOk).toBeInstanceOf(TelegramApiError);
    expect(err200NotOk.status).toBe(200);
    expect(err200NotOk.message).toBe('sendMessage refused: x');

    const { client: c400Html } = createClient('<html>Bad Request</html>', { status: 400, ok: false });
    const err400Html = (await c400Html.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramApiError;
    expect(err400Html).toBeInstanceOf(TelegramApiError);
    expect(err400Html.status).toBe(400);
    expect(err400Html.errorCode).toBeNull();
    expect(err400Html.message).toBe('sendMessage refused: HTTP 400');
  });

  it('8. unknown outcomes: HTTP 500, 502, empty body, null, missing result, invalid message_id, 302', async () => {
    const cases: Array<{ body: unknown; status: number; ok?: boolean }> = [
      { body: { ok: false }, status: 500, ok: false },
      { body: '<html>Bad Gateway</html>', status: 502, ok: false },
      { body: '', status: 200, ok: true },
      { body: 'null', status: 200, ok: true },
      { body: { ok: true }, status: 200, ok: true },
      { body: { ok: true, result: { message_id: 0 } }, status: 200, ok: true },
      { body: { ok: true, result: { message_id: '42' } }, status: 200, ok: true },
      { body: '', status: 302, ok: false },
    ];

    for (const c of cases) {
      const { client } = createClient(c.body, { status: c.status, ok: c.ok });
      const err = (await client.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramUnknownOutcomeError;
      expect(err, `case ${c.status} ${JSON.stringify(c.body)}`).toBeInstanceOf(TelegramUnknownOutcomeError);
      expect(err.timedOut).toBe(false);
      expect(isTelegramRefusal(err)).toBe(false);
      expect(err).not.toBeInstanceOf(TelegramApiError);
    }
  });

  it('9. fetch failure masks token and secret part from error message', async () => {
    const failingFetch = vi.fn().mockRejectedValue(
      new TypeError(`fetch failed: https://api.telegram.org/bot${TOKEN}/sendMessage`)
    );
    const client = new TelegramClient({
      token: TOKEN,
      chatId: CHAT,
      fetchImpl: failingFetch as unknown as typeof fetch,
    });

    const err = (await client.sendMessage({ text: 'test' }).catch((e) => e)) as TelegramUnknownOutcomeError;
    expect(err).toBeInstanceOf(TelegramUnknownOutcomeError);
    expect(err.timedOut).toBe(false);

    const secretPart = TOKEN.split(':')[1];
    expect(err.message).not.toContain(TOKEN);
    expect(err.message).not.toContain(secretPart);
  });

  it('10. timeout rejects with timedOut true and clears abort timer on all exit paths', async () => {
    vi.useFakeTimers();

    const hangingFetch = vi.fn((_url: string | URL | Request, init?: RequestInit) => {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted.', 'AbortError'));
        });
      });
    });
    const cTimeout = new TelegramClient({
      token: TOKEN,
      chatId: CHAT,
      timeoutMs: 1000,
      fetchImpl: hangingFetch as unknown as typeof fetch,
    });

    const pending = cTimeout.sendMessage({ text: 'timeout test' });
    vi.advanceTimersByTime(1000);
    const err = (await pending.catch((e) => e)) as TelegramUnknownOutcomeError;

    expect(err).toBeInstanceOf(TelegramUnknownOutcomeError);
    expect(err.timedOut).toBe(true);
    expect(err.message).toBe('sendMessage timed out after 1000 ms');

    const { client: cSuccess } = createClient({ ok: true, result: { message_id: 1 } });
    await cSuccess.sendMessage({ text: 'ok' });
    expect(vi.getTimerCount()).toBe(0);

    const { client: cRefusal } = createClient(
      { ok: false, error_code: 400, description: 'bad' },
      { status: 400, ok: false }
    );
    await cRefusal.sendMessage({ text: 'refused' }).catch(() => {});
    expect(vi.getTimerCount()).toBe(0);

    const failingFetch = vi.fn().mockRejectedValue(new TypeError('network fail'));
    const cNetwork = new TelegramClient({
      token: TOKEN,
      chatId: CHAT,
      fetchImpl: failingFetch as unknown as typeof fetch,
    });
    await cNetwork.sendMessage({ text: 'network' }).catch(() => {});
    expect(vi.getTimerCount()).toBe(0);
  });

  it('11. redact removes token, removes bot-prefixed token of another bot, and preserves ordinary text', () => {
    const client = new TelegramClient({ token: TOKEN, chatId: CHAT });
    const redactedToken = client.redact(`x ${TOKEN} y`);
    expect(redactedToken).not.toContain(TOKEN);
    expect(redactedToken).toContain('[redacted]');

    const otherToken = 'bot123456789:AAAAAAAAAAAAAAAAAAAAAAAAA';
    const redactedOther = client.redact(`another ${otherToken} token`);
    expect(redactedOther).not.toContain(otherToken);
    expect(redactedOther).toContain('[redacted]');

    const normalText = 'ordinary text without secrets';
    expect(client.redact(normalText)).toBe(normalText);

    // The chat id is stripped as well, the numeric form and the @name form.
    expect(client.redact(`Bad Request: chat ${CHAT} not found`)).toBe('Bad Request: chat [chat] not found');
    const named = new TelegramClient({ token: TOKEN, chatId: '@my_channel' });
    expect(named.redact('chat @my_channel not found')).toBe('chat [chat] not found');
  });

  it('12. no secret in enumerable properties, message, stack or string representation across errors', async () => {
    vi.useFakeTimers();

    const errorsToTest: Error[] = [];

    const { client: c5 } = createClient(
      { ok: false, error_code: 400, description: `Bad chat with token ${TOKEN}` },
      { status: 400, ok: false }
    );
    errorsToTest.push((await c5.sendMessage({ text: 't5' }).catch((e) => e)) as Error);

    const { client: c6 } = createClient(
      { ok: false, error_code: 429, description: `Retry ${TOKEN}`, parameters: { retry_after: 10 } },
      { status: 429, ok: false }
    );
    errorsToTest.push((await c6.sendMessage({ text: 't6' }).catch((e) => e)) as Error);

    const { client: c7 } = createClient(
      { ok: false, error_code: 401, description: `Unauthorized ${TOKEN}` },
      { status: 401, ok: false }
    );
    errorsToTest.push((await c7.sendMessage({ text: 't7' }).catch((e) => e)) as Error);

    const { client: c8 } = createClient({ ok: false }, { status: 500, ok: false });
    errorsToTest.push((await c8.sendMessage({ text: 't8' }).catch((e) => e)) as Error);

    const failingFetch = vi.fn().mockRejectedValue(
      new TypeError(`fetch failed: https://api.telegram.org/bot${TOKEN}/sendMessage`)
    );
    const c9 = new TelegramClient({
      token: TOKEN,
      chatId: CHAT,
      fetchImpl: failingFetch as unknown as typeof fetch,
    });
    errorsToTest.push((await c9.sendMessage({ text: 't9' }).catch((e) => e)) as Error);

    const hangingFetch = vi.fn((_url: string | URL | Request, init?: RequestInit) => {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('Aborted', 'AbortError'));
        });
      });
    });
    const c10 = new TelegramClient({
      token: TOKEN,
      chatId: CHAT,
      timeoutMs: 1000,
      fetchImpl: hangingFetch as unknown as typeof fetch,
    });
    const pending10 = c10.sendMessage({ text: 't10' });
    vi.advanceTimersByTime(1000);
    errorsToTest.push((await pending10.catch((e) => e)) as Error);

    expect(errorsToTest).toHaveLength(6);
    for (const err of errorsToTest) {
      expect(err).toBeInstanceOf(Error);
      expect(JSON.stringify(err)).not.toContain(TOKEN);
      expect(err.message).not.toContain(TOKEN);
      expect(String(err.stack)).not.toContain(TOKEN);
      expect(String(err)).not.toContain(TOKEN);
      expect((err as { cause?: unknown }).cause).toBeUndefined();
    }
  });

  it('13. pinMessage posts to pinChatMessage with silent default, validates messageId, propagates refusal', async () => {
    const { client, calls } = createClient({ ok: true, result: true });

    await client.pinMessage(42);
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`https://api.telegram.org/bot${TOKEN}/pinChatMessage`);
    expect(calls[0].body).toEqual({ chat_id: CHAT, message_id: 42, disable_notification: true });

    await client.pinMessage(42, { silent: false });
    expect(calls).toHaveLength(2);
    expect(calls[1].body).toEqual({ chat_id: CHAT, message_id: 42 });
    expect('disable_notification' in (calls[1].body as Record<string, unknown>)).toBe(false);

    await expect(client.pinMessage(0)).rejects.toThrow(RangeError);
    await expect(client.pinMessage(-1)).rejects.toThrow(RangeError);
    await expect(client.pinMessage(1.5)).rejects.toThrow(RangeError);
    expect(calls).toHaveLength(2);

    const { client: cRefused } = createClient(
      { ok: false, error_code: 400, description: 'Chat not found' },
      { status: 400, ok: false }
    );
    await expect(cRefused.pinMessage(42)).rejects.toBeInstanceOf(TelegramApiError);
  });

  it('14b. checkChat posts the chat id to getChat, resolves on an object, and tells a refusal from an unknown outcome', async () => {
    const { client, calls } = createClient({ ok: true, result: { id: -1001234567890, type: 'channel' } });
    await expect(client.checkChat()).resolves.toBeUndefined();
    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe(`https://api.telegram.org/bot${TOKEN}/getChat`);
    expect(calls[0].method).toBe('POST');
    expect(calls[0].body).toEqual({ chat_id: CHAT });

    const forbidden = createClient(
      { ok: false, error_code: 403, description: 'Forbidden: bot is not a member of the channel chat' },
      { status: 403 }
    );
    await expect(forbidden.client.checkChat()).rejects.toMatchObject({ name: 'TelegramApiError', status: 403 });

    const notFound = createClient({ ok: false, error_code: 400, description: 'Bad Request: chat not found' }, { status: 400 });
    await expect(notFound.client.checkChat()).rejects.toBeInstanceOf(TelegramApiError);

    const odd = createClient({ ok: true, result: true });
    await expect(odd.client.checkChat()).rejects.toBeInstanceOf(TelegramUnknownOutcomeError);
  });

  it('14. getMe posts to getMe with empty body, parses id and username, handles 401 and invalid result', async () => {
    const { client: c1, calls: calls1 } = createClient({
      ok: true,
      result: { id: 99, username: 'my_bot' },
    });
    const res1 = await c1.getMe();
    expect(res1).toEqual({ id: 99, username: 'my_bot' });
    expect(calls1[0].url).toBe(`https://api.telegram.org/bot${TOKEN}/getMe`);
    expect(calls1[0].body).toEqual({});

    const { client: c2 } = createClient({ ok: true, result: { id: 99 } });
    const res2 = await c2.getMe();
    expect(res2).toEqual({ id: 99, username: null });

    const { client: c401 } = createClient(
      { ok: false, error_code: 401, description: 'Unauthorized' },
      { status: 401, ok: false }
    );
    await expect(c401.getMe()).rejects.toBeInstanceOf(TelegramApiError);

    const { client: cNoId } = createClient({ ok: true, result: { username: 'my_bot' } });
    await expect(cNoId.getMe()).rejects.toBeInstanceOf(TelegramUnknownOutcomeError);
  });

  it('15. telegramFromEnv validates environment variables, handles missing and invalid, never leaks token', () => {
    const valid = telegramFromEnv({
      TELEGRAM_BOT_TOKEN: TOKEN,
      TELEGRAM_SIGNAL_CHAT_ID: CHAT,
    });
    expect(valid.reason).toBeNull();
    expect(valid.client).toBeInstanceOf(TelegramClient);

    const missingCases: Array<Record<string, string | undefined>> = [
      {},
      { TELEGRAM_SIGNAL_CHAT_ID: CHAT },
      { TELEGRAM_BOT_TOKEN: TOKEN },
      { TELEGRAM_BOT_TOKEN: '', TELEGRAM_SIGNAL_CHAT_ID: CHAT },
      { TELEGRAM_BOT_TOKEN: TOKEN, TELEGRAM_SIGNAL_CHAT_ID: '' },
    ];
    for (const env of missingCases) {
      const res = telegramFromEnv(env);
      expect(res).toEqual({ client: null, reason: 'missing' });
      expect(JSON.stringify(res)).not.toContain(TOKEN);
    }

    const invalidCases: Array<Record<string, string | undefined>> = [
      { TELEGRAM_BOT_TOKEN: 'bad_token', TELEGRAM_SIGNAL_CHAT_ID: CHAT },
      { TELEGRAM_BOT_TOKEN: TOKEN, TELEGRAM_SIGNAL_CHAT_ID: 'bad_chat' },
      { TELEGRAM_BOT_TOKEN: `${TOKEN} `, TELEGRAM_SIGNAL_CHAT_ID: CHAT },
    ];
    for (const env of invalidCases) {
      const res = telegramFromEnv(env);
      expect(res).toEqual({ client: null, reason: 'invalid' });
      expect(JSON.stringify(res)).not.toContain(TOKEN);
    }
  });

  it('16. client object does not expose token in JSON.stringify or Object.keys', () => {
    const client = new TelegramClient({ token: TOKEN, chatId: CHAT });
    expect(JSON.stringify(client)).not.toContain(TOKEN);
    expect(Object.keys(client)).not.toContain(TOKEN);
    expect(Object.getOwnPropertyNames(client)).not.toContain(TOKEN);
    expect(Object.values(client)).not.toContain(TOKEN);
  });

  // Main session review 2026-11-16.

  it('17. a success body on a server error status is still an unknown outcome', async () => {
    for (const status of [500, 502, 503]) {
      const { impl } = stubFetch({ ok: true, result: { message_id: 5 } }, { status });
      const client = new TelegramClient({ token: TOKEN, chatId: CHAT, fetchImpl: impl });
      const err = await client.sendMessage({ text: 'x' }).catch((e) => e);
      expect(err, String(status)).toBeInstanceOf(TelegramUnknownOutcomeError);
      expect(isTelegramRefusal(err), String(status)).toBe(false);
    }
  });

  it('18. a token or a chat id that merely contains a valid one is refused', () => {
    for (const chatId of ['abc-1001234567890xyz', 'x@my_channel', '-1001234567890 ', ' -1001234567890', '@my_channel!', '-100123456789012345678901']) {
      expect(() => new TelegramClient({ token: TOKEN, chatId }), JSON.stringify(chatId)).toThrow(RangeError);
    }
    for (const token of [`x${TOKEN}`, `${TOKEN} `, `${TOKEN}/sendMessage`, `bot${TOKEN}`]) {
      expect(() => new TelegramClient({ token, chatId: CHAT }), 'token variant').toThrow(RangeError);
    }
  });

  // Opus review 2026-11-16.

  const SECRET = TOKEN.split(':')[1];

  it('19. a token in a description is redacted BEFORE the text is cut, and the cut holds', async () => {
    // The token starts 165 characters in: a cut at 200 before redaction would leave its head.
    const { client } = createClient(
      { ok: false, error_code: 400, description: 'x'.repeat(165) + TOKEN },
      { status: 400 }
    );
    const err = (await client.sendMessage({ text: 'x' }).catch((e) => e)) as TelegramApiError;
    expect(err).toBeInstanceOf(TelegramApiError);
    expect(err.message).not.toContain(SECRET.slice(0, 12));
    expect(err.message).not.toContain('123456789:');

    const long = createClient({ ok: false, error_code: 400, description: 'y'.repeat(5000) }, { status: 400 });
    const err2 = (await long.client.sendMessage({ text: 'x' }).catch((e) => e)) as TelegramApiError;
    expect(err2.message.length).toBeLessThanOrEqual('sendMessage refused: '.length + 200);
  });

  it('20. redact removes a URL-encoded token, another bot token with _ and -, and the secret part alone', async () => {
    const failing = vi.fn().mockRejectedValue(new TypeError(`fetch failed for bot${encodeURIComponent(TOKEN)}`));
    const c = new TelegramClient({ token: TOKEN, chatId: CHAT, fetchImpl: failing as unknown as typeof fetch });
    const err = (await c.sendMessage({ text: 'x' }).catch((e) => e)) as Error;
    expect(err.message).not.toContain(SECRET);

    const other = createClient(
      { ok: false, error_code: 400, description: 'see bot987654321:AAA_bbbbbbbbbb-CCCCCCCCCC now' },
      { status: 400 }
    );
    const err2 = (await other.client.sendMessage({ text: 'x' }).catch((e) => e)) as Error;
    expect(err2.message).not.toContain('bbbbbbbbbb');
    expect(err2.message).not.toContain('CCCCCCCCCC');
    expect(c.redact(`only ${SECRET} here`)).not.toContain(SECRET);
  });

  it('21. a stall while the body is read is a timeout', async () => {
    vi.useFakeTimers();
    try {
      const impl = vi.fn(async (_url: string | URL | Request, options?: RequestInit) => {
        return {
          ok: true,
          status: 200,
          headers: new Headers(),
          text: () =>
            new Promise<string>((_resolve, reject) => {
              options?.signal?.addEventListener('abort', () => reject(new Error('aborted')));
            }),
        } as unknown as Response;
      });
      const c = new TelegramClient({ token: TOKEN, chatId: CHAT, timeoutMs: 50, fetchImpl: impl as unknown as typeof fetch });
      const p = c.sendMessage({ text: 'x' }).catch((e) => e);
      await vi.advanceTimersByTimeAsync(50);
      const err = (await p) as TelegramUnknownOutcomeError;
      expect(err).toBeInstanceOf(TelegramUnknownOutcomeError);
      expect(err.timedOut).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('22. a pin is done only when Telegram says true', async () => {
    for (const body of [{ ok: true }, { ok: true, result: false }, { ok: true, result: null }, { ok: true, result: {} }]) {
      const { client } = createClient(body);
      const err = await client.pinMessage(42).catch((e) => e);
      expect(err, JSON.stringify(body)).toBeInstanceOf(TelegramUnknownOutcomeError);
    }
    const good = createClient({ ok: true, result: true });
    await expect(good.client.pinMessage(42)).resolves.toBeUndefined();
  });

  it('23. odd numbers in an answer are not trusted: retry_after, error_code, message_id', async () => {
    const inf = createClient('{"ok":false,"error_code":429,"parameters":{"retry_after":1e999}}', { status: 429 });
    const e1 = (await inf.client.sendMessage({ text: 'x' }).catch((e) => e)) as TelegramApiError;
    expect(e1).toBeInstanceOf(TelegramApiError);
    expect(e1.retryAfterSec).toBeNull();

    const strCode = createClient({ ok: false, error_code: '400', description: 'd' }, { status: 400 });
    const e2 = (await strCode.client.sendMessage({ text: 'x' }).catch((e) => e)) as TelegramApiError;
    expect(e2.errorCode).toBeNull();

    for (const id of [1.5, 2 ** 60, 1e300]) {
      const frac = createClient({ ok: true, result: { message_id: id } });
      const e3 = await frac.client.sendMessage({ text: 'x' }).catch((e) => e);
      expect(e3, String(id)).toBeInstanceOf(TelegramUnknownOutcomeError);
    }
    const bigReply = createClient();
    await expect(bigReply.client.sendMessage({ text: 'x', replyToMessageId: 2 ** 60 })).rejects.toThrow(RangeError);
    expect(bigReply.calls).toHaveLength(0);
  });

  it('24. the text limit counts UTF-16 units, and a broken or empty text is refused before any call', async () => {
    const { client, calls } = createClient();
    // 2049 emoji are 4098 UTF-16 units and only 2049 code points.
    await expect(client.sendMessage({ text: '😀'.repeat(2049) })).rejects.toThrow(RangeError);
    await expect(client.sendMessage({ text: 'a\ud800b' })).rejects.toThrow(RangeError);
    await expect(client.sendMessage({ text: 'a\udc00' })).rejects.toThrow(RangeError);
    await expect(client.sendMessage({ text: '   \n\t ' })).rejects.toThrow(RangeError);
    expect(calls).toHaveLength(0);
    const ok = createClient({ ok: true, result: { message_id: 9 } });
    await expect(ok.client.sendMessage({ text: '😀'.repeat(2048) })).resolves.toEqual({ messageId: 9 });
  });

  it('25. silent false sends with a notification, silent true without', async () => {
    const loud = createClient({ ok: true, result: { message_id: 9 } });
    await loud.client.sendMessage({ text: 'x', silent: false });
    expect(loud.calls[0].body).not.toHaveProperty('disable_notification');
    const quiet = createClient({ ok: true, result: { message_id: 9 } });
    await quiet.client.sendMessage({ text: 'x', silent: true });
    expect((quiet.calls[0].body as Record<string, unknown>).disable_notification).toBe(true);
  });

  it('26. a malformed token is refused without being echoed, also with a line break around it', () => {
    for (const token of [`${TOKEN}\n`, `"${TOKEN}"`, `${TOKEN} `, `${TOKEN}\nx`, `x\n${TOKEN}`, `\n${TOKEN}`]) {
      let caught: unknown;
      try {
        new TelegramClient({ token, chatId: CHAT });
      } catch (e) {
        caught = e;
      }
      expect(caught, JSON.stringify(token.length)).toBeInstanceOf(RangeError);
      const err = caught as Error;
      expect(err.message).not.toContain(SECRET);
      expect(String(err.stack)).not.toContain(SECRET);
    }
    for (const chatId of [`${CHAT}\n`, `\n${CHAT}`, `${CHAT}\nx`]) {
      expect(() => new TelegramClient({ token: TOKEN, chatId })).toThrow(RangeError);
    }
  });

  it('27. telegramFromEnv hands its options on and never throws', async () => {
    const { impl, calls } = stubFetch({ ok: true, result: { message_id: 3 } });
    const globalFetch = vi.fn().mockRejectedValue(new Error('the real network must not be used'));
    vi.stubGlobal('fetch', globalFetch);
    try {
      const res = telegramFromEnv({ TELEGRAM_BOT_TOKEN: TOKEN, TELEGRAM_SIGNAL_CHAT_ID: CHAT }, { fetchImpl: impl });
      expect(res.client).not.toBeNull();
      await res.client!.sendMessage({ text: 'x' });
      expect(calls).toHaveLength(1);
      expect(globalFetch).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
    expect(
      telegramFromEnv({ TELEGRAM_BOT_TOKEN: TOKEN, TELEGRAM_SIGNAL_CHAT_ID: CHAT }, { timeoutMs: 0 })
    ).toEqual({ client: null, reason: 'invalid' });
    expect(telegramFromEnv(undefined as unknown as Record<string, string | undefined>)).toEqual({
      client: null,
      reason: 'missing',
    });
  });

  it('28. a timeout above two minutes is refused (Node would clamp a huge timer to 1 ms)', () => {
    for (const timeoutMs of [120_001, 3e9, 2 ** 31]) {
      expect(() => new TelegramClient({ token: TOKEN, chatId: CHAT, timeoutMs }), String(timeoutMs)).toThrow(RangeError);
    }
    expect(() => new TelegramClient({ token: TOKEN, chatId: CHAT, timeoutMs: 120_000 })).not.toThrow();
  });

  it('29. an answer is a refusal only when it says so: a 4xx that claims success and a 3xx are not known', async () => {
    const claims = createClient({ ok: true, result: { message_id: 5 } }, { status: 400 });
    const e1 = await claims.client.sendMessage({ text: 'x' }).catch((e) => e);
    expect(e1).toBeInstanceOf(TelegramUnknownOutcomeError);
    expect(isTelegramRefusal(e1)).toBe(false);

    const redirect = createClient({ ok: false, description: 'moved' }, { status: 300 });
    const e2 = await redirect.client.sendMessage({ text: 'x' }).catch((e) => e);
    expect(e2).toBeInstanceOf(TelegramUnknownOutcomeError);

    // The plain cases stay what they were.
    const plain = createClient({ ok: false, error_code: 409, description: 'conflict' }, { status: 409 });
    expect(await plain.client.sendMessage({ text: 'x' }).catch((e) => e)).toBeInstanceOf(TelegramApiError);
    const html = createClient('<html>bad</html>', { status: 400 });
    expect(await html.client.sendMessage({ text: 'x' }).catch((e) => e)).toBeInstanceOf(TelegramApiError);
  });

  it('30. only the answer own fields count, and control characters never reach a message', async () => {
    const proto = Object.prototype as unknown as Record<string, unknown>;
    proto.result = { message_id: 77 };
    try {
      const { client } = createClient({ ok: true });
      const err = await client.sendMessage({ text: 'x' }).catch((e) => e);
      expect(err).toBeInstanceOf(TelegramUnknownOutcomeError);
    } finally {
      delete proto.result;
    }

    const ctl = createClient(
      { ok: false, error_code: 400, description: 'bad\n{"event":"fake"}\u001b[31m red' },
      { status: 400 }
    );
    const e = (await ctl.client.sendMessage({ text: 'x' }).catch((er) => er)) as Error;
    expect(e.message).not.toMatch(ANY_CONTROL_CHAR);
    expect(e.message).toContain('bad');
  });

  it('32. a long network error message is cut and holds no control character', async () => {
    const failing = vi.fn().mockRejectedValue(new TypeError(`boom\n${'z'.repeat(2000)}`));
    const c = new TelegramClient({ token: TOKEN, chatId: CHAT, fetchImpl: failing as unknown as typeof fetch });
    const err = (await c.sendMessage({ text: 'x' }).catch((e) => e)) as Error;
    expect(err).toBeInstanceOf(TelegramUnknownOutcomeError);
    expect(err.message.length).toBeLessThanOrEqual(300);
    expect(err.message).not.toMatch(ANY_CONTROL_CHAR);
  });

  it('31. the request method cannot be reached from outside the class', () => {
    const client = new TelegramClient({ token: TOKEN, chatId: CHAT });
    expect((client as unknown as Record<string, unknown>).request).toBeUndefined();
  });
});
