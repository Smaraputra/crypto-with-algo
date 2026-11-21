import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NavLink } from './NavLink';

const mockUsePathname = vi.fn();
const mockUseLinkStatus = vi.fn();

vi.mock('next/navigation', () => ({
  usePathname: () => mockUsePathname(),
}));

vi.mock('next/link', async () => {
  const actual = await vi.importActual<typeof import('next/link')>('next/link');
  return {
    ...actual,
    useLinkStatus: () => mockUseLinkStatus(),
  };
});

describe('NavLink', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUsePathname.mockReturnValue('/market');
    mockUseLinkStatus.mockReturnValue({ pending: false });
  });

  it('renders link with text and correct href', () => {
    render(<NavLink href="/market">Market</NavLink>);
    const link = screen.getByRole('link', { name: /market/i });
    expect(link).toBeInTheDocument();
    expect(link).toHaveAttribute('href', '/market');
  });

  it('sets aria-current="page" when active', () => {
    mockUsePathname.mockReturnValue('/market');
    render(<NavLink item={{ label: 'Market', href: '/market', matchPaths: ['/market'] }} />);
    const link = screen.getByRole('link', { name: /market/i });
    expect(link).toHaveAttribute('aria-current', 'page');
  });

  it('does not set aria-current when idle', () => {
    mockUsePathname.mockReturnValue('/research');
    render(<NavLink item={{ label: 'Market', href: '/market', matchPaths: ['/market'] }} />);
    const link = screen.getByRole('link', { name: /market/i });
    expect(link).not.toHaveAttribute('aria-current');
  });

  it('data-pending follows mocked useLinkStatus', () => {
    // When pending is false
    mockUseLinkStatus.mockReturnValue({ pending: false });
    const { rerender } = render(<NavLink href="/research">Research</NavLink>);
    const indicatorFalse = screen.getByTestId('nav-pending-indicator');
    expect(indicatorFalse).not.toHaveAttribute('data-pending');

    // When pending is true
    mockUseLinkStatus.mockReturnValue({ pending: true });
    rerender(<NavLink href="/research">Research</NavLink>);
    const indicatorTrue = screen.getByTestId('nav-pending-indicator');
    expect(indicatorTrue).toHaveAttribute('data-pending');
  });

  it('no style element is rendered inside the link', () => {
    mockUseLinkStatus.mockReturnValue({ pending: false });
    const { container, rerender } = render(<NavLink href="/research">Research</NavLink>);
    expect(container.querySelector('style')).toBeNull();

    mockUseLinkStatus.mockReturnValue({ pending: true });
    rerender(<NavLink href="/research">Research</NavLink>);
    expect(container.querySelector('style')).toBeNull();

    const link = screen.getByRole('link', { name: /research/i });
    expect(link.querySelector('style')).toBeNull();
  });
});
