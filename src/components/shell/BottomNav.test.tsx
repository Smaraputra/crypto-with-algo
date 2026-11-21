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
    mockUsePathname.mockReturnValue('/dashboard');
    mockUseSession.mockReturnValue({
      data: { user: { email: 'user@example.com', isAdmin: false } },
    });
  });

  it('renders five items: Market, Lab, Portfolio, Journal, More for non-admin', () => {
    render(<BottomNav />);

    const nav = screen.getByRole('navigation', { name: 'Main' });
    expect(nav).toBeInTheDocument();

    expect(screen.getByRole('link', { name: 'Market' })).toHaveAttribute('href', '/dashboard');
    expect(screen.getByRole('link', { name: 'Lab' })).toHaveAttribute('href', '/lab');
    expect(screen.getByRole('link', { name: 'Portfolio' })).toHaveAttribute('href', '/portfolio');
    expect(screen.getByRole('link', { name: 'Journal' })).toHaveAttribute('href', '/journal');
    expect(screen.queryByRole('link', { name: 'Trader' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'More' })).toBeInTheDocument();
  });

  it('admin gets Market, Lab, Trader, Portfolio and no Journal link in the bar', () => {
    mockUseSession.mockReturnValue({
      data: { user: { email: 'admin@example.com', isAdmin: true } },
    });
    render(<BottomNav />);

    expect(screen.getByRole('link', { name: 'Market' })).toHaveAttribute('href', '/dashboard');
    expect(screen.getByRole('link', { name: 'Lab' })).toHaveAttribute('href', '/lab');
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
    mockUsePathname.mockReturnValue('/dashboard');
    const { rerender } = render(<BottomNav />);
    expect(screen.getByRole('link', { name: 'Market' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Lab' })).not.toHaveAttribute('aria-current');

    mockUsePathname.mockReturnValue('/lab');
    rerender(<BottomNav />);
    expect(screen.getByRole('link', { name: 'Lab' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Market' })).not.toHaveAttribute('aria-current');
  });

  it('clicking More opens the sheet listing its items, with Notes linking to /notes', () => {
    render(<BottomNav />);

    const moreButton = screen.getByRole('button', { name: 'More' });
    fireEvent.click(moreButton);

    expect(screen.getByRole('heading', { name: 'More' })).toBeInTheDocument();

    const notesLink = screen.getByRole('link', { name: 'Notes' });
    expect(notesLink).toBeInTheDocument();
    expect(notesLink).toHaveAttribute('href', '/notes');

    expect(screen.getByRole('link', { name: 'Alerts' })).toHaveAttribute('href', '/alerts');
    expect(screen.getByRole('link', { name: 'Cost Check' })).toHaveAttribute('href', '/cost-check');
    expect(screen.getByRole('link', { name: 'Backtest' })).toHaveAttribute('href', '/backtest');
    expect(screen.getByRole('link', { name: 'Signals' })).toHaveAttribute('href', '/signals');
  });

  it('handles active state on /signals: More has data-active, no bottom link has aria-current, and More never has aria-current', () => {
    mockUsePathname.mockReturnValue('/signals');
    render(<BottomNav />);

    const market = screen.getByRole('link', { name: 'Market' });
    const more = screen.getByRole('button', { name: 'More' });

    expect(market).not.toHaveAttribute('aria-current');
    expect(more).toHaveAttribute('data-active');
    expect(more).not.toHaveAttribute('aria-current');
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
      '/dashboard',
      '/lab',
      '/portfolio',
      '/journal',
      '/signals',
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
