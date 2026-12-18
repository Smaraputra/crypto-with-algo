import { describe, expect, it } from 'vitest';
import {
  loginSchema,
  registerSchema,
  resetSchema,
  safeCallbackUrl,
} from './schemas';

describe('safeCallbackUrl', () => {
  it('keeps allowed same-site paths', () => {
    expect(safeCallbackUrl('/portfolio?tab=performance')).toBe('/portfolio?tab=performance');
    expect(safeCallbackUrl('/dashboard')).toBe('/dashboard');
  });

  it('rejects off-site and malformed urls returning /market', () => {
    expect(safeCallbackUrl('https://evil.example')).toBe('/market');
    expect(safeCallbackUrl('//evil.example')).toBe('/market');
    expect(safeCallbackUrl('/\\evil.example')).toBe('/market');
    expect(safeCallbackUrl('javascript:alert(1)')).toBe('/market');
    expect(safeCallbackUrl(null)).toBe('/market');
    expect(safeCallbackUrl('')).toBe('/market');
    expect(safeCallbackUrl(undefined)).toBe('/market');
    expect(safeCallbackUrl('/path\\with\\backslash')).toBe('/market');
  });

  it('rejects a control character or space that a browser strips before resolving (an open redirect after login)', () => {
    // searchParams.get decodes %09 and %0A, and new URL('/\t/evil.com', origin) resolves to https://evil.com/.
    expect(safeCallbackUrl('/\t/evil.com')).toBe('/market');
    expect(safeCallbackUrl('/\n/evil.com')).toBe('/market');
    expect(safeCallbackUrl('/\r/evil.com')).toBe('/market');
    expect(safeCallbackUrl('/ /evil.com')).toBe('/market');
    expect(safeCallbackUrl('/\u0000/evil.com')).toBe('/market');
    expect(safeCallbackUrl('/\u007f/evil.com')).toBe('/market');
  });

  it('keeps an encoded path that stays on the site', () => {
    expect(safeCallbackUrl('/%2F%2Fevil.com')).toBe('/%2F%2Fevil.com');
    expect(safeCallbackUrl('/research?status=rejected')).toBe('/research?status=rejected');
  });
});

describe('loginSchema', () => {
  it('accepts valid credentials', () => {
    const result = loginSchema.safeParse({
      email: 'user@example.com',
      password: 'password123',
    });
    expect(result.success).toBe(true);
  });

  it('rejects invalid email with representative message', () => {
    const result = loginSchema.safeParse({
      email: 'not-an-email',
      password: 'password123',
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe('Invalid email address');
    }
  });

  it('rejects short password with representative message', () => {
    const result = loginSchema.safeParse({
      email: 'user@example.com',
      password: '123',
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe(
        'Password must be at least 6 characters'
      );
    }
  });
});

describe('registerSchema', () => {
  const validData = {
    name: 'Jane Doe',
    email: 'jane@example.com',
    password: 'Secret123!',
    confirmPassword: 'Secret123!',
    tosAccepted: true,
  };

  it('accepts valid registration data', () => {
    const result = registerSchema.safeParse(validData);
    expect(result.success).toBe(true);
  });

  it('rejects short name with representative message', () => {
    const result = registerSchema.safeParse({
      ...validData,
      name: 'A',
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe(
        'Name must be at least 2 characters'
      );
    }
  });

  it('rejects invalid email with representative message', () => {
    const result = registerSchema.safeParse({
      ...validData,
      email: 'invalid-email',
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe('Invalid email address');
    }
  });

  it('rejects weak password with representative message', () => {
    const result = registerSchema.safeParse({
      ...validData,
      password: 'weakpassword',
      confirmPassword: 'weakpassword',
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe(
        'Password must contain at least one uppercase letter, one digit, and one special character'
      );
    }
  });

  it('rejects password mismatch with representative message', () => {
    const result = registerSchema.safeParse({
      ...validData,
      confirmPassword: 'MismatchPassword123!',
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe('Passwords do not match');
    }
  });

  it('rejects unaccepted terms with representative message', () => {
    const result = registerSchema.safeParse({
      ...validData,
      tosAccepted: false,
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe(
        'You must accept the Terms of Service and Privacy Policy'
      );
    }
  });
});

describe('resetSchema', () => {
  const validReset = {
    password: 'NewPassword123!',
    confirm: 'NewPassword123!',
  };

  it('accepts valid password reset data', () => {
    const result = resetSchema.safeParse(validReset);
    expect(result.success).toBe(true);
  });

  it('rejects weak password with representative message', () => {
    const result = resetSchema.safeParse({
      password: 'passwordonly',
      confirm: 'passwordonly',
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe(
        'Password must contain at least one uppercase letter, one digit, and one special character'
      );
    }
  });

  it('rejects mismatched passwords with representative message', () => {
    const result = resetSchema.safeParse({
      password: 'NewPassword123!',
      confirm: 'DifferentPassword123!',
    });
    expect(result.success).toBe(false);
    if (!result.success) {
      expect(result.error.issues[0].message).toBe('Passwords do not match');
    }
  });
});
