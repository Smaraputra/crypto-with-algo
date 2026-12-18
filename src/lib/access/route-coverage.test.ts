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

/** Exported route handlers (GET, POST, ...) in a route file, in either export style. */
function handlerCount(source: string): number {
  return (
    source.match(/^export\s+(?:async\s+function|const)\s+(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b/gm) ??
    []
  ).length;
}

function callCount(source: string, guards: readonly string[]): number {
  return guards.reduce((n, g) => n + source.split(`${g}(`).length - 1, 0);
}

/**
 * Prefixes outside ADMIN_API_PREFIXES that are guarded by their own means:
 * the admin panel (requireAdmin, or the LLM panel's own check), the read-only
 * trader view (requireAdmin) and the trader control API (the TRADER_API_SECRET
 * bearer inside createTraderHandler). A new route under one of them without
 * its guard fails here.
 */
const OTHER_GUARDED_PREFIXES: ReadonlyArray<{ prefix: string; guards: readonly string[] }> = [
  { prefix: '/api/admin', guards: ['requireAdmin', 'adminApiGuard', 'authorizeLlmPanel'] },
  { prefix: '/api/trader-view', guards: ['requireAdmin'] },
  { prefix: '/api/trader', guards: ['createTraderHandler'] },
];

function otherGuards(path: string): readonly string[] | null {
  const hit = OTHER_GUARDED_PREFIXES.find(
    ({ prefix }) => path === prefix || path.startsWith(`${prefix}/`)
  );
  return hit ? hit.guards : null;
}

describe('admin API route coverage', () => {
  it('finds route files', () => {
    expect(routes.length).toBeGreaterThan(0);
    expect(routes.some((r) => r.path === '/api/signals/latest')).toBe(true);
  });

  it.each(routes)('%s enforces the policy', ({ file, path, source }) => {
    const guarded = source.includes('adminApiGuard(') || source.includes('requireAdmin(');
    if (isAdminOnlyApi(path)) {
      expect(guarded, `${file} (${path}) is admin-only and must call adminApiGuard`).toBe(true);
      expect(
        callCount(source, ['adminApiGuard', 'requireAdmin']),
        `${file} (${path}) needs one guard call per exported handler`
      ).toBeGreaterThanOrEqual(handlerCount(source));
    } else {
      expect(
        !source.includes('adminApiGuard('),
        `${file} (${path}) is not admin-only and must not use adminApiGuard`
      ).toBe(true);
    }
  });
});

describe('other guarded API prefixes', () => {
  const guardedRoutes = routes.filter((r) => otherGuards(r.path) !== null);

  it('finds routes under every prefix', () => {
    for (const { prefix } of OTHER_GUARDED_PREFIXES) {
      expect(
        guardedRoutes.some((r) => r.path === prefix || r.path.startsWith(`${prefix}/`)),
        prefix
      ).toBe(true);
    }
  });

  it.each(guardedRoutes)('%s calls its guard in every handler', ({ file, path, source }) => {
    const guards = otherGuards(path) ?? [];
    expect(handlerCount(source), `${file} exports no handler`).toBeGreaterThan(0);
    expect(
      callCount(source, guards),
      `${file} (${path}) needs one of ${guards.join(', ')} per exported handler`
    ).toBeGreaterThanOrEqual(handlerCount(source));
  });
});
