import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { BottomNav } from './BottomNav';

const mockUsePathname = vi.fn();
const mockUseSession = vi.fn();

vi.mock('next/navigation', () => ({
  usePathname: () => mockUsePathname(),
}));

vi.mock('next-auth/react', () => ({
  useSession: () => mockUseSession(),
  signOut: vi.fn(),
}));

vi.mock('@/components/theme/ThemeToggle', () => ({
  ThemeToggle: () => <button type="button">MockThemeToggle</button>,
}));

describe('BottomNav', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUsePathname.mockReturnValue('/market');
    mockUseSession.mockReturnValue({
      data: { user: { email: 'user@example.com', isAdmin: false } },
    });
  });

  it('renders five items: Market, Lab record, Portfolio, Notes, More for non-admin', () => {
    render(<BottomNav />);

    const nav = screen.getByRole('navigation', { name: 'Main' });
    expect(nav).toBeInTheDocument();

    expect(screen.getByRole('link', { name: 'Market' })).toHaveAttribute('href', '/market');
    expect(screen.queryByRole('link', { name: 'Research' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Lab record' })).toHaveAttribute('href', '/research/record');
    expect(screen.getByRole('link', { name: 'Portfolio' })).toHaveAttribute('href', '/portfolio');
    expect(screen.getByRole('link', { name: 'Notes' })).toHaveAttribute('href', '/journal/notes');
    expect(screen.queryByRole('link', { name: 'Journal' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Trader' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'More' })).toBeInTheDocument();
  });

  it('admin gets Market, Research, Trader, Portfolio and no Journal link in the bar', () => {
    mockUseSession.mockReturnValue({
      data: { user: { email: 'admin@example.com', isAdmin: true } },
    });
    render(<BottomNav />);

    expect(screen.getByRole('link', { name: 'Market' })).toHaveAttribute('href', '/market');
    expect(screen.getByRole('link', { name: 'Research' })).toHaveAttribute('href', '/research');
    expect(screen.getByRole('link', { name: 'Trader' })).toHaveAttribute('href', '/trader');
    expect(screen.getByRole('link', { name: 'Portfolio' })).toHaveAttribute('href', '/portfolio');
    expect(screen.queryByRole('link', { name: 'Journal' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'More' })).toBeInTheDocument();
  });

  it('on /trader (admin) Trader link has aria-current="page" and More is not active', () => {
    mockUseSession.mockReturnValue({
      data: { user: { email: 'admin@example.com', isAdmin: true } },
    });
    mockUsePathname.mockReturnValue('/trader');
    render(<BottomNav />);

    const traderLink = screen.getByRole('link', { name: 'Trader' });
    expect(traderLink).toHaveAttribute('aria-current', 'page');

    const moreButton = screen.getByRole('button', { name: 'More' });
    expect(moreButton).not.toHaveAttribute('data-active');
  });

  it('on /journal (admin) More is active (data-active="true")', () => {
    mockUseSession.mockReturnValue({
      data: { user: { email: 'admin@example.com', isAdmin: true } },
    });
    mockUsePathname.mockReturnValue('/journal');
    render(<BottomNav />);

    const moreButton = screen.getByRole('button', { name: 'More' });
    expect(moreButton).toHaveAttribute('data-active', 'true');
    expect(screen.queryByRole('link', { name: 'Journal' })).not.toBeInTheDocument();
  });

  it('sets aria-current on active item according to pathname', () => {
    mockUseSession.mockReturnValue({
      data: { user: { email: 'admin@example.com', isAdmin: true } },
    });
    mockUsePathname.mockReturnValue('/market');
    const { rerender } = render(<BottomNav />);
    expect(screen.getByRole('link', { name: 'Market' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Research' })).not.toHaveAttribute('aria-current');

    mockUsePathname.mockReturnValue('/research');
    rerender(<BottomNav />);
    expect(screen.getByRole('link', { name: 'Research' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Market' })).not.toHaveAttribute('aria-current');
  });

  it('clicking More opens the sheet listing the non-admin items: Alerts, no Cost Check and no Backtest, no Notes and no Signals', () => {
    render(<BottomNav />);

    const moreButton = screen.getByRole('button', { name: 'More' });
    fireEvent.click(moreButton);

    expect(screen.getByRole('heading', { name: 'More' })).toBeInTheDocument();

    expect(screen.getByRole('link', { name: 'Alerts' })).toHaveAttribute('href', '/alerts');
    expect(screen.queryByRole('link', { name: 'Cost Check' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Backtest' })).not.toBeInTheDocument();

    expect(screen.queryByRole('link', { name: 'Notes' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Signals' })).not.toBeInTheDocument();
  });

  it('handles active state on /alerts: More has data-active, no bottom link has aria-current, and More never has aria-current', () => {
    mockUsePathname.mockReturnValue('/alerts');
    render(<BottomNav />);

    const more = screen.getByRole('button', { name: 'More' });
    expect(more).toHaveAttribute('data-active');
    expect(more).not.toHaveAttribute('aria-current');

    const links = screen.getAllByRole('link');
    for (const link of links) {
      expect(link).not.toHaveAttribute('aria-current');
    }
  });

  it('More button never has aria-current across various routes', () => {
    const routes = [
      '/market',
      '/research',
      '/portfolio',
      '/journal',
      '/alerts',
      '/cost-check',
      '/admin/calibration',
    ];
    for (const route of routes) {
      mockUsePathname.mockReturnValue(route);
      const { unmount } = render(<BottomNav />);
      const more = screen.getByRole('button', { name: 'More' });
      expect(more).not.toHaveAttribute('aria-current');
      unmount();
    }
  });
});
