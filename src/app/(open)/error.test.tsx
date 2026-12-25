import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import OpenPageError from './error';

describe('OpenPageError', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('logs the error, hides its message from the reader and retries', async () => {
    const log = vi.spyOn(console, 'error').mockImplementation(() => {});
    const reset = vi.fn();
    const error = Object.assign(new Error('secret detail'), { digest: 'd-1' });

    render(<OpenPageError error={error} reset={reset} />);

    expect(screen.getByText('This page did not load.')).toBeInTheDocument();
    expect(screen.queryByText('secret detail')).not.toBeInTheDocument();
    expect(log).toHaveBeenCalledWith(error);
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(reset).toHaveBeenCalledOnce();
  });
});
