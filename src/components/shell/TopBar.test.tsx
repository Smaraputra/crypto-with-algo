import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { TopBar } from './TopBar';

const mockUsePathname = vi.fn();
const mockUseSession = vi.fn();

vi.mock('next/navigation', () => ({
  usePathname: () => mockUsePathname(),
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock('next-auth/react', () => ({
  useSession: () => mockUseSession(),
  signOut: vi.fn(),
}));

vi.mock('@/hooks/useAlerts', () => ({
  useAlerts: () => ({ data: { alerts: [] }, isLoading: false, isError: false }),
  useUnreadAlertCount: () => 0,
  useAcknowledgeAlert: () => ({ mutate: vi.fn() }),
}));

vi.mock('@/hooks/useSymbols', () => ({
  useSymbols: () => ({ data: [], isLoading: false, isError: false }),
}));

vi.mock('@/hooks/useWatchlist', () => ({
  useWatchlist: () => ({ symbols: [], addSymbol: vi.fn(), removeSymbol: vi.fn() }),
}));

vi.mock('@/components/theme/ThemeToggle', () => ({
  ThemeToggle: () => <button type="button">MockThemeToggle</button>,
}));

describe('TopBar', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUsePathname.mockReturnValue('/market');
    mockUseSession.mockReturnValue({
      data: { user: { email: 'user@example.com', isAdmin: false } },
    });
  });

  it('renders the open links with the right hrefs plus Search and Account buttons for a non-admin', () => {
    render(<TopBar />);

    expect(screen.getByRole('link', { name: /CryptoWithAlgo/ })).toHaveAttribute(
      'href',
      '/market'
    );

    const market = screen.getByRole('link', { name: 'Market' });
    expect(market).toHaveAttribute('href', '/market');

    const portfolio = screen.getByRole('link', { name: 'Portfolio' });
    expect(portfolio).toHaveAttribute('href', '/portfolio');

    const notes = screen.getByRole('link', { name: 'Notes' });
    expect(notes).toHaveAttribute('href', '/journal/notes');
    expect(screen.queryByRole('link', { name: 'Journal' })).not.toBeInTheDocument();

    const alerts = screen.getByRole('link', { name: 'Alerts' });
    expect(alerts).toHaveAttribute('href', '/alerts');

    expect(screen.getByRole('link', { name: 'Lab record' })).toHaveAttribute('href', '/research/record');
    expect(screen.queryByRole('link', { name: 'Research' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Signals' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Lab' })).not.toBeInTheDocument();

    expect(screen.queryByRole('button', { name: /tools/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /search coins/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /account/i })).toBeInTheDocument();
  });

  it('shows the admin links (Research and the Tools menu) only for the admin', () => {
    const { rerender } = render(<TopBar />);
    expect(screen.queryByRole('link', { name: 'Research' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /tools/i })).not.toBeInTheDocument();

    mockUseSession.mockReturnValue({
      data: { user: { email: 'admin@example.com', isAdmin: true } },
    });
    rerender(<TopBar />);

    expect(screen.getByRole('link', { name: 'Research' })).toHaveAttribute(
      'href',
      '/research'
    );
    expect(screen.getByRole('button', { name: /tools/i })).toBeInTheDocument();
  });

  it('with isAdmin: false there is no link named Trader; with isAdmin: true a link Trader has href="/trader"', () => {
    mockUseSession.mockReturnValue({
      data: { user: { email: 'user@example.com', isAdmin: false } },
    });
    const { rerender } = render(<TopBar />);
    expect(screen.queryByRole('link', { name: 'Trader' })).not.toBeInTheDocument();

    mockUseSession.mockReturnValue({
      data: { user: { email: 'admin@example.com', isAdmin: true } },
    });
    rerender(<TopBar />);
    const traderLink = screen.getByRole('link', { name: 'Trader' });
    expect(traderLink).toBeInTheDocument();
    expect(traderLink).toHaveAttribute('href', '/trader');
  });

  it('sets aria-current on the active link according to usePathname', () => {
    mockUseSession.mockReturnValue({
      data: { user: { email: 'admin@example.com', isAdmin: true } },
    });
    mockUsePathname.mockReturnValue('/market');
    const { rerender } = render(<TopBar />);
    expect(screen.getByRole('link', { name: 'Market' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Research' })).not.toHaveAttribute('aria-current');

    mockUsePathname.mockReturnValue('/research');
    rerender(<TopBar />);
    expect(screen.getByRole('link', { name: 'Research' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'Market' })).not.toHaveAttribute('aria-current');

    mockUsePathname.mockReturnValue('/portfolio');
    rerender(<TopBar />);
    expect(screen.getByRole('link', { name: 'Portfolio' })).toHaveAttribute('aria-current', 'page');

    mockUsePathname.mockReturnValue('/journal');
    rerender(<TopBar />);
    expect(screen.getByRole('link', { name: 'Journal' })).toHaveAttribute('aria-current', 'page');

    mockUsePathname.mockReturnValue('/alerts');
    rerender(<TopBar />);
    expect(screen.getByRole('link', { name: 'Alerts' })).toHaveAttribute('aria-current', 'page');
  });
});
