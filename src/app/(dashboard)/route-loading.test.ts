import { existsSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const NON_ADMIN_ROUTES = [
  'market',
  'market/[symbol]',
  'portfolio',
  'alerts',
  'journal',
  'journal/notes',
  'research',
  'research/record',
  'backtest',
  'cost-check',
] as const;

describe('route loading guards', () => {
  it('every non-admin dashboard route has a loading fallback', () => {
    for (const route of NON_ADMIN_ROUTES) {
      expect(existsSync(join(__dirname, ...route.split('/'), 'loading.tsx'))).toBe(true);
    }
  });

  // A loading boundary turns the admin redirect() into a late client-side redirect after streaming.
  it('admin routes have no loading boundary, so their access redirect stays an HTTP redirect', () => {
    expect(existsSync(join(__dirname, 'loading.tsx'))).toBe(false);
    expect(existsSync(join(__dirname, 'admin', 'loading.tsx'))).toBe(false);

    const adminEntries = readdirSync(join(__dirname, 'admin'), { withFileTypes: true });
    for (const entry of adminEntries) {
      if (entry.isDirectory()) {
        expect(existsSync(join(__dirname, 'admin', entry.name, 'loading.tsx'))).toBe(false);
      }
    }
  });

  // The /trader pages redirect a non-admin on the server too, so no folder under trader/ may hold a loading boundary.
  it('the admin-only trader routes have no loading boundary at any depth', () => {
    const walk = (dir: string) => {
      expect(existsSync(join(dir, 'loading.tsx'))).toBe(false);
      for (const entry of readdirSync(dir, { withFileTypes: true })) {
        if (entry.isDirectory()) walk(join(dir, entry.name));
      }
    };
    walk(join(__dirname, 'trader'));
  });
});
