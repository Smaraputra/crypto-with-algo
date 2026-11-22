import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';

import { isAdminOnlyApi } from './policy';

/**
 * Static coverage for the admin API policy: every route file under
 * src/app/api whose URL path isAdminOnlyApi must call the guard (adminApiGuard,
 * or requireAdmin for routes that were already admin-gated), and no other
 * route file may gain the guard. This is what stops a future route under an
 * admin prefix from slipping through open.
 */

const API_ROOT = join(__dirname, '..', '..', 'app', 'api');

function routeFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      out.push(...routeFiles(full));
    } else if (entry === 'route.ts' || entry === 'route.tsx') {
      out.push(full);
    }
  }
  return out;
}

function urlPath(file: string): string {
  const rel = relative(API_ROOT, file).replace(/[/\\]route\.tsx?$/, '');
  const segments = rel.split(/[/\\]/).filter((s) => !/^\(.+\)$/.test(s));
  return `/api/${segments.join('/')}`.replace(/\/$/, '') || '/api';
}

const routes = routeFiles(API_ROOT).map((file) => ({
  file: relative(join(__dirname, '..', '..'), file),
  path: urlPath(file),
  source: readFileSync(file, 'utf8'),
}));

describe('admin API route coverage', () => {
  it('finds route files', () => {
    expect(routes.length).toBeGreaterThan(0);
    expect(routes.some((r) => r.path === '/api/signals/latest')).toBe(true);
  });

  it.each(routes)('%s enforces the policy', ({ file, path, source }) => {
    const guarded = source.includes('adminApiGuard(') || source.includes('requireAdmin(');
    if (isAdminOnlyApi(path)) {
      expect(guarded, `${file} (${path}) is admin-only and must call adminApiGuard`).toBe(true);
    } else {
      expect(
        !source.includes('adminApiGuard('),
        `${file} (${path}) is not admin-only and must not use adminApiGuard`
      ).toBe(true);
    }
  });
});
