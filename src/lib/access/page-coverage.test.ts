import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';

import { isAdminOnlyPage } from './policy';

/**
 * Static coverage for the admin page policy: every page under src/app whose
 * URL isAdminOnlyPage must call requireAdmin itself or be covered by an
 * ancestor layout that does (up to but excluding the route group folder);
 * and no open page may sit under a guarding layout, which is what would catch
 * a /journal layout swallowing the open /journal/notes page.
 */

const APP_ROOT = join(__dirname, '..', '..', 'app');

function pageFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      out.push(...pageFiles(full));
    } else if (entry === 'page.tsx' || entry === 'page.ts') {
      out.push(full);
    }
  }
  return out;
}

function isRouteGroup(name: string): boolean {
  return /^\(.+\)$/.test(name);
}

function urlPath(file: string): string {
  const rel = relative(APP_ROOT, dirname(file));
  const segments = rel.split(/[/\\]/).filter((s) => s.length > 0 && !isRouteGroup(s));
  return `/${segments.join('/')}`;
}

/** Layout files that wrap the page, from its own folder up to but excluding the route-group folder. */
function ancestorLayouts(file: string): string[] {
  const out: string[] = [];
  let dir = dirname(file);
  while (dir.startsWith(APP_ROOT) && dir !== APP_ROOT) {
    if (isRouteGroup(relative(dirname(dir), dir))) {
      break;
    }
    const layout = join(dir, 'layout.tsx');
    try {
      if (statSync(layout).isFile()) {
        out.push(layout);
      }
    } catch {
      // no layout here
    }
    dir = dirname(dir);
  }
  return out;
}

const pages = pageFiles(APP_ROOT).map((file) => ({
  file: relative(join(__dirname, '..', '..'), file),
  path: urlPath(file),
  source: readFileSync(file, 'utf8'),
  guardedLayouts: ancestorLayouts(file).filter((l) =>
    readFileSync(l, 'utf8').includes('requireAdmin(')
  ),
}));

describe('admin page coverage', () => {
  it('finds pages', () => {
    expect(pages.length).toBeGreaterThan(0);
    expect(pages.some((p) => p.path === '/journal/notes')).toBe(true);
  });

  it.each(pages)('%s enforces the policy', ({ file, path, source, guardedLayouts }) => {
    if (isAdminOnlyPage(path)) {
      const covered = source.includes('requireAdmin(') || guardedLayouts.length > 0;
      expect(
        covered,
        `${file} (${path}) is admin-only and must call requireAdmin or sit under a guarding layout`
      ).toBe(true);
    } else {
      expect(
        guardedLayouts.length,
        `${file} (${path}) is open and must not sit under a guarding layout`
      ).toBe(0);
    }
  });
});
