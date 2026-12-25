import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

const EXPECTED_SCOPE_FILES = [
  '(auth)/layout.tsx',
  '(dashboard)/layout.tsx',
  '(marketing)/layout.tsx',
  '(open)/layout.tsx',
].sort();

const SINGLE_PROVIDER_REASON =
  'next-auth keeps a single module-level session state, so two providers must never be mounted at once; only the four route-group layouts may reference SessionScope or SessionProvider.';

function collectNonTestTsxFiles(dir: string): string[] {
  const results: string[] = [];

  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const fullPath = join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...collectNonTestTsxFiles(fullPath));
    } else if (
      entry.isFile() &&
      entry.name.endsWith('.tsx') &&
      !entry.name.endsWith('.test.tsx') &&
      !entry.name.endsWith('.spec.tsx')
    ) {
      results.push(fullPath);
    }
  }

  return results;
}

function collectNonTestSourceFiles(dir: string): string[] {
  const results: string[] = [];

  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const fullPath = join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...collectNonTestSourceFiles(fullPath));
    } else if (entry.isFile() && /\.tsx?$/.test(entry.name) && !/\.(?:test|spec)\.tsx?$/.test(entry.name)) {
      results.push(fullPath);
    }
  }

  return results;
}

function stripComments(source: string): string {
  return source.replace(
    /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|(\/\/.*|\/\*[\s\S]*?\*\/)/g,
    (match, comment) => (comment ? '' : match)
  );
}

function containsSessionProviderOrScope(source: string): boolean {
  const code = stripComments(source);
  return /\b(?:SessionScope|SessionProvider)\b/.test(code);
}

describe('SessionScope placement guards', () => {
  it('only the four route-group layouts under src/app reference SessionScope or SessionProvider', () => {
    const tsxFiles = collectNonTestTsxFiles(__dirname);
    const matchingFiles = tsxFiles
      .filter((filePath) => containsSessionProviderOrScope(readFileSync(filePath, 'utf8')))
      .map((filePath) => relative(__dirname, filePath).replace(/\\/g, '/'))
      .sort();

    expect(matchingFiles, SINGLE_PROVIDER_REASON).toEqual(EXPECTED_SCOPE_FILES);
  });

  it('root providers.tsx and layout.tsx contain neither SessionScope nor SessionProvider', () => {
    for (const rootFile of ['providers.tsx', 'layout.tsx']) {
      const source = readFileSync(join(__dirname, rootFile), 'utf8');
      expect(
        containsSessionProviderOrScope(source),
        `src/app/${rootFile} must not reference SessionScope or SessionProvider: ${SINGLE_PROVIDER_REASON}`
      ).toBe(false);
    }
  });

  it('outside src/app only SessionScope itself renders the next-auth SessionProvider', () => {
    const srcDir = join(__dirname, '..');
    const matchingFiles = collectNonTestSourceFiles(srcDir)
      .filter((filePath) => !filePath.startsWith(__dirname))
      .filter((filePath) => /\bSessionProvider\b/.test(stripComments(readFileSync(filePath, 'utf8'))))
      .map((filePath) => relative(srcDir, filePath).replace(/\\/g, '/'))
      .sort();

    expect(matchingFiles, SINGLE_PROVIDER_REASON).toEqual(['components/auth-v2/SessionScope.tsx']);
  });
});
