// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';
import { callerLabel, DEFAULT_CALLER, verifyTraderSecret } from './api-auth';

describe('trader api auth', () => {
  const originalTraderSecret = process.env.TRADER_API_SECRET;
  const originalCronSecret = process.env.CRON_SECRET;
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    delete process.env.TRADER_API_SECRET;
    delete process.env.CRON_SECRET;
    consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(() => {
    if (originalTraderSecret !== undefined) {
      process.env.TRADER_API_SECRET = originalTraderSecret;
    } else {
      delete process.env.TRADER_API_SECRET;
    }
    if (originalCronSecret !== undefined) {
      process.env.CRON_SECRET = originalCronSecret;
    } else {
      delete process.env.CRON_SECRET;
    }
    consoleErrorSpy.mockRestore();
  });

  it('secret unset returns false and calls console.error once with a message that does not contain Bearer', () => {
    delete process.env.TRADER_API_SECRET;
    const req = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: 'Bearer secret-value' },
    });
    const result = verifyTraderSecret(req);
    expect(result).toBe(false);
    expect(consoleErrorSpy).toHaveBeenCalledTimes(1);
    const msg = consoleErrorSpy.mock.calls[0]?.[0] as string;
    expect(msg).toBeDefined();
    expect(msg).not.toContain('Bearer');
  });

  it('secret of 31 characters returns false even when request carries exactly that secret', () => {
    const shortSecret = 'a'.repeat(31);
    process.env.TRADER_API_SECRET = shortSecret;
    const req = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `Bearer ${shortSecret}` },
    });
    const result = verifyTraderSecret(req);
    expect(result).toBe(false);
    expect(consoleErrorSpy).toHaveBeenCalledTimes(1);
    const msg = consoleErrorSpy.mock.calls[0]?.[0] as string;
    expect(msg).toBeDefined();
    expect(msg).not.toContain(shortSecret);
  });

  it('secret of 32 characters and matching bearer header returns true, wrong variations return false', () => {
    const validSecret = '12345678901234567890123456789012';
    process.env.TRADER_API_SECRET = validSecret;

    // Matching bearer header
    const validReq = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `Bearer ${validSecret}` },
    });
    expect(verifyTraderSecret(validReq)).toBe(true);

    // One character changed
    const wrongCharSecret = '12345678901234567890123456789013';
    const changedReq = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `Bearer ${wrongCharSecret}` },
    });
    expect(verifyTraderSecret(changedReq)).toBe(false);

    // No header
    const noHeaderReq = new NextRequest('http://localhost/api/trader/status');
    expect(verifyTraderSecret(noHeaderReq)).toBe(false);

    // Lowercase 'bearer'
    const lowerCaseReq = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `bearer ${validSecret}` },
    });
    expect(verifyTraderSecret(lowerCaseReq)).toBe(false);

    // Secret but no 'Bearer ' prefix
    const noPrefixReq = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: validSecret },
    });
    expect(verifyTraderSecret(noPrefixReq)).toBe(false);
  });

  it('CRON_SECRET set to token and TRADER_API_SECRET unset returns false', () => {
    const token = '12345678901234567890123456789012';
    process.env.CRON_SECRET = token;
    delete process.env.TRADER_API_SECRET;

    const req = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `Bearer ${token}` },
    });
    expect(verifyTraderSecret(req)).toBe(false);
  });

  it('with a 40-character secret and wrong token, nothing passed to console.error contains the secret', () => {
    const secret40 = '0123456789012345678901234567890123456789';
    process.env.TRADER_API_SECRET = secret40;

    const req = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: 'Bearer wrong-token-value-here' },
    });
    const result = verifyTraderSecret(req);
    expect(result).toBe(false);

    for (const call of consoleErrorSpy.mock.calls) {
      for (const arg of call) {
        expect(String(arg)).not.toContain(secret40);
      }
    }
  });

  it('secret with trailing newline in environment verifies true with matching bearer token', () => {
    const secret40 = 'a'.repeat(40);
    process.env.TRADER_API_SECRET = `${secret40}\n`;
    const req = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `Bearer ${secret40}` },
    });
    expect(verifyTraderSecret(req)).toBe(true);
  });

  it('secret that is 32 spaces verifies false', () => {
    process.env.TRADER_API_SECRET = ' '.repeat(32);
    const req = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `Bearer ${' '.repeat(32)}` },
    });
    expect(verifyTraderSecret(req)).toBe(false);
    // Refused as not configured (the trim), not merely as a bearer mismatch
    expect(consoleErrorSpy).toHaveBeenCalledWith(
      'TRADER_API_SECRET is not configured or shorter than 32 characters'
    );
  });

  it('TRADER_API_SECRET equal to CRON_SECRET verifies false and does not log the secret', () => {
    const secret40 = 'b'.repeat(40);
    process.env.TRADER_API_SECRET = secret40;
    process.env.CRON_SECRET = secret40;
    const req = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `Bearer ${secret40}` },
    });
    expect(verifyTraderSecret(req)).toBe(false);
    expect(consoleErrorSpy).toHaveBeenCalledWith('TRADER_API_SECRET must not equal CRON_SECRET');
    for (const call of consoleErrorSpy.mock.calls) {
      for (const arg of call) {
        expect(String(arg)).not.toContain(secret40);
      }
    }
  });

  it('CRON_SECRET unset leaves verification behaviour unchanged', () => {
    delete process.env.CRON_SECRET;
    const secret40 = 'c'.repeat(40);
    process.env.TRADER_API_SECRET = secret40;
    const req = new NextRequest('http://localhost/api/trader/status', {
      headers: { authorization: `Bearer ${secret40}` },
    });
    expect(verifyTraderSecret(req)).toBe(true);
  });

  it('8b. A header x-trader-caller: signals (and Signals) gives the default caller api', () => {
    for (const reserved of ['signals', 'Signals', 'SIGNALS']) {
      const req = new NextRequest('http://localhost/api/trader/status', {
        headers: { 'x-trader-caller': reserved },
      });
      expect(callerLabel(req)).toBe(DEFAULT_CALLER);
    }
  });

  it('8. callerLabel: a caller cannot claim a reserved label (header x-trader-caller: demo and Demo gives default caller api)', () => {
    for (const reserved of ['engine', 'ENGINE', 'Engine', 'api', 'cli', 'CLI', 'demo', 'Demo', 'DEMO', 'live', 'Live', 'LIVE']) {
      const req = new NextRequest('http://localhost/api/trader/status', {
        headers: { 'x-trader-caller': reserved },
      });
      expect(callerLabel(req)).toBe(DEFAULT_CALLER);
    }
    const near = new NextRequest('http://localhost/api/trader/status', {
      headers: { 'x-trader-caller': 'engine-2' },
    });
    expect(callerLabel(near)).toBe('engine-2');
  });

  it('callerLabel: returns matching header or DEFAULT_CALLER', () => {
    expect(DEFAULT_CALLER).toBe('api');

    // Matching label
    const req1 = new NextRequest('http://localhost/api/trader/status', {
      headers: { 'x-trader-caller': 'claude-session:abc_1.2' },
    });
    expect(callerLabel(req1)).toBe('claude-session:abc_1.2');

    // Missing header
    const reqMissing = new NextRequest('http://localhost/api/trader/status');
    expect(callerLabel(reqMissing)).toBe(DEFAULT_CALLER);

    // Empty header
    const reqEmpty = new NextRequest('http://localhost/api/trader/status', {
      headers: { 'x-trader-caller': '' },
    });
    expect(callerLabel(reqEmpty)).toBe(DEFAULT_CALLER);

    // 65 characters header (exceeds 64)
    const req65 = new NextRequest('http://localhost/api/trader/status', {
      headers: { 'x-trader-caller': 'a'.repeat(65) },
    });
    expect(callerLabel(req65)).toBe(DEFAULT_CALLER);

    // Bad label with space
    const reqSpace = new NextRequest('http://localhost/api/trader/status', {
      headers: { 'x-trader-caller': 'bad label' },
    });
    expect(callerLabel(reqSpace)).toBe(DEFAULT_CALLER);

    // Bad label with html/script
    const reqScript = new NextRequest('http://localhost/api/trader/status', {
      headers: { 'x-trader-caller': 'x<script>' },
    });
    expect(callerLabel(reqScript)).toBe(DEFAULT_CALLER);
  });
});
