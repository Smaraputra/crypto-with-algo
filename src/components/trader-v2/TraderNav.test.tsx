import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import { TraderNav } from './TraderNav';

describe('TraderNav', () => {
  it('renders six links with the expected hrefs and labels', () => {
    render(<TraderNav current="overview" />);

    const nav = screen.getByRole('navigation', { name: 'Trader pages' });
    expect(nav).toBeInTheDocument();

    const overviewLink = screen.getByRole('link', { name: 'Overview' });
    expect(overviewLink).toHaveAttribute('href', '/trader');

    const positionsLink = screen.getByRole('link', { name: 'Positions' });
    expect(positionsLink).toHaveAttribute('href', '/trader/positions');

    const demoLink = screen.getByRole('link', { name: 'Demo follower' });
    expect(demoLink).toHaveAttribute('href', '/trader/demo');

    const signalsLink = screen.getByRole('link', { name: 'Signals' });
    expect(signalsLink).toHaveAttribute('href', '/trader/signals');

    const engineLink = screen.getByRole('link', { name: 'Engine' });
    expect(engineLink).toHaveAttribute('href', '/trader/engine');

    const compareLink = screen.getByRole('link', { name: 'Compare' });
    expect(compareLink).toHaveAttribute('href', '/trader/compare');

    const liveLink = screen.getByRole('link', { name: 'Live follower' });
    expect(liveLink).toHaveAttribute('href', '/trader/live');
  });

  it('sets aria-current="page" only on the current link', () => {
    render(<TraderNav current="overview" />);

    const overviewLink = screen.getByRole('link', { name: 'Overview' });
    expect(overviewLink).toHaveAttribute('aria-current', 'page');

    const otherLinks = [
      screen.getByRole('link', { name: 'Compare' }),
      screen.getByRole('link', { name: 'Positions' }),
      screen.getByRole('link', { name: 'Demo follower' }),
      screen.getByRole('link', { name: 'Signals' }),
      screen.getByRole('link', { name: 'Engine' }),
      screen.getByRole('link', { name: 'Live follower' }),
    ];

    for (const link of otherLinks) {
      expect(link).not.toHaveAttribute('aria-current');
    }
  });

  it('sets aria-current="page" on compare when compare is current, between Overview and Positions', () => {
    render(<TraderNav current="compare" />);

    expect(screen.getByRole('link', { name: 'Compare' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Overview' })).not.toHaveAttribute('aria-current');

    // Compare sits between Overview and Positions in the tab order.
    const labels = screen.getAllByRole('link').map((l) => l.textContent);
    expect(labels.slice(0, 3)).toEqual(['Overview', 'Compare', 'Positions']);
  });

  it('sets aria-current="page" on positions when positions is current', () => {
    render(<TraderNav current="positions" />);

    expect(screen.getByRole('link', { name: 'Positions' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Overview' })).not.toHaveAttribute('aria-current');
  });

  it('does not set aria-current="page" on any link when current is omitted', () => {
    render(<TraderNav />);

    const links = screen.getAllByRole('link');
    for (const link of links) {
      expect(link).not.toHaveAttribute('aria-current');
    }
  });
});
