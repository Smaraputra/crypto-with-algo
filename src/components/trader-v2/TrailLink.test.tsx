import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';

const linkProps = vi.hoisted(() => ({ captured: [] as Record<string, unknown>[] }));
vi.mock('next/link', () => ({
  default: ({ prefetch, children, ...rest }: Record<string, unknown> & { children?: React.ReactNode }) => {
    linkProps.captured.push({ prefetch, ...rest });
    return <a {...rest}>{children}</a>;
  },
}));

import { TrailLink } from './TrailLink';

describe('TrailLink', () => {
  it('links to the order trail without prefetching', () => {
    render(<TrailLink book="control" positionId="pos-1" symbol="BTCUSDT" />);

    expect(screen.getByRole('link', { name: 'Order trail of the CONTROL BTC position' })).toBeInTheDocument();
    expect(linkProps.captured).toHaveLength(1);
    expect(linkProps.captured[0].prefetch).toBe(false);
    expect(linkProps.captured[0].href).toBe('/trader/positions/pos-1?book=control');
  });
});
