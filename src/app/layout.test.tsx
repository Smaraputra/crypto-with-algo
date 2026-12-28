import { describe, expect, it, vi } from 'vitest';

vi.mock('next/font/google', () => ({ Outfit: () => ({ variable: 'font-outfit' }) }));

import { metadata } from './layout';

describe('root layout metadata', () => {
  // Without it Next.js writes http://localhost:3000 into the preview picture of every shared link.
  it('gives share pictures the public address of the site', () => {
    expect(new URL('/opengraph-image.png', metadata.metadataBase ?? undefined).href).toBe(
      'https://cryptowithalgo.com/opengraph-image.png'
    );
  });
});
