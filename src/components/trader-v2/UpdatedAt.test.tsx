import { render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it } from 'vitest';
import { UpdatedAt } from './UpdatedAt';

describe('UpdatedAt', () => {
  const timestamp = Date.UTC(2026, 10, 21, 14, 5, 12); // 14:05:12 UTC

  it('renders "Updated 14:05:12 UTC" with text-muted-foreground when normal', () => {
    render(<UpdatedAt dataUpdatedAt={timestamp} isFetching={false} isError={false} />);

    const el = screen.getByText('Updated 14:05:12 UTC');
    expect(el).toBeInTheDocument();
    expect(el).toHaveClass('text-muted-foreground');
    expect(el).toHaveClass('tabular-nums');
    expect(el).toHaveAttribute('aria-live', 'polite');
  });

  it('renders ", refreshing" appended while fetching', () => {
    render(<UpdatedAt dataUpdatedAt={timestamp} isFetching={true} isError={false} />);

    const el = screen.getByText('Updated 14:05:12 UTC, refreshing');
    expect(el).toBeInTheDocument();
    expect(el).toHaveClass('text-muted-foreground');
  });

  it('renders "Last refresh failed, showing data from 14:05:12 UTC" with text-down when isError is true', () => {
    render(<UpdatedAt dataUpdatedAt={timestamp} isFetching={false} isError={true} />);

    const el = screen.getByText('Last refresh failed, showing data from 14:05:12 UTC');
    expect(el).toBeInTheDocument();
    expect(el).toHaveClass('text-down');
    expect(el).toHaveAttribute('aria-live', 'polite');
  });
});
