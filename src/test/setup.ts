import '@testing-library/jest-dom/vitest';
import { beforeEach } from 'vitest';

// sharedCachedFetch holds a failed request for a few seconds, which would answer the next test.
beforeEach(() => {
  delete (globalThis as { __sharedFetches?: unknown }).__sharedFetches;
});
