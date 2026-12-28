import { describe, expect, it } from 'vitest';
import { verificationEmail, passwordResetEmail } from './templates';

describe('verificationEmail', () => {
  it('includes the verify URL in html and text', () => {
    const { subject, html, text } = verificationEmail({
      url: 'https://app.test/verify-email?token=abc',
    });
    expect(subject).toMatch(/verify/i);
    expect(html).toContain('https://app.test/verify-email?token=abc');
    expect(text).toContain('https://app.test/verify-email?token=abc');
    expect(html).toContain('#00C57C');
    expect(html).not.toContain('#f0b90b');
  });
});

describe('passwordResetEmail', () => {
  it('includes the reset URL in html and text', () => {
    const { subject, html, text } = passwordResetEmail({
      url: 'https://app.test/reset-password?token=xyz',
    });
    expect(subject).toMatch(/reset/i);
    expect(html).toContain('https://app.test/reset-password?token=xyz');
    expect(text).toContain('https://app.test/reset-password?token=xyz');
    expect(html).toContain('#00C57C');
    expect(html).not.toContain('#f0b90b');
  });
});

describe('account emails', () => {
  it.each([
    ['verification', verificationEmail],
    ['password reset', passwordResetEmail],
  ])('the %s email carries no text a visitor chose', (_label, build) => {
    const name = '<a href="https://evil.test">Claim your prize at evil.test</a>';
    // A caller that still passes a name must not get it into the message.
    const { subject, html, text } = build({ url: 'https://app.test/x', name } as { url: string });
    for (const part of [subject, html, text]) expect(part).not.toContain('evil.test');
  });
});
