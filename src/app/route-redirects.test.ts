// @vitest-environment node
import { describe, expect, it } from 'vitest';
import nextConfig from '../../next.config';

const EXPECTED_REDIRECTS = [
  { source: '/analytics', destination: '/portfolio?tab=performance', permanent: false },
  { source: '/admin/optimization', destination: '/admin/calibration', permanent: false },
  { source: '/dashboard', destination: '/market', permanent: false },
  {
    source: '/focus',
    has: [{ type: 'query', key: 'symbol', value: '(?<symbol>[A-Z0-9]{2,20}USDT)' }],
    destination: '/market/:symbol',
    permanent: false,
  },
  { source: '/focus', destination: '/market', permanent: false },
  { source: '/signal', destination: '/research', permanent: false },
  { source: '/signals', destination: '/research', permanent: false },
  { source: '/signals/:path*', destination: '/research/:path*', permanent: false },
  { source: '/lab', destination: '/research/record', permanent: false },
  { source: '/notes', destination: '/journal/notes', permanent: false },
];

describe('route redirects', () => {
  it('redirects list matches the expected route map exactly', async () => {
    const redirects = await nextConfig.redirects!();
    expect(redirects).toEqual(EXPECTED_REDIRECTS);
  });

  it('contains no redirect with source /research', async () => {
    const redirects = await nextConfig.redirects!();
    const researchEntry = redirects.find((entry) => entry.source === '/research');
    expect(researchEntry).toBeUndefined();
  });

  it('validates the focus symbol query pattern matches expected symbols and rejects invalid', async () => {
    const redirects = await nextConfig.redirects!();
    const focusQueryEntry = redirects.find(
      (entry) => entry.source === '/focus' && entry.has && entry.has.length > 0
    );
    expect(focusQueryEntry).toBeDefined();
    const hasRule = focusQueryEntry!.has![0];
    expect(hasRule.type).toBe('query');
    expect(hasRule.key).toBe('symbol');
    expect(hasRule.value).toBeDefined();

    const pattern = new RegExp('^' + hasRule.value + '$');
    expect(pattern.test('ETHUSDT')).toBe(true);
    expect(pattern.test('1000PEPEUSDT')).toBe(true);
    expect(pattern.test('ethusdt')).toBe(false);
    expect(pattern.test('ETH')).toBe(false);
    expect(pattern.test('ETHUSDT/x')).toBe(false);
  });
});
