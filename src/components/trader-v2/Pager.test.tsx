import { fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { Pager } from './Pager';

describe('Pager', () => {
  it('reads the page position and the row total', () => {
    render(<Pager page={2} pageCount={22} total={1083} noun="closed" onChange={vi.fn()} />);

    expect(screen.getByRole('navigation', { name: 'Pages of closed positions' })).toBeInTheDocument();
    expect(screen.getByText('Page 2 of 22, 1,083 closed')).toBeInTheDocument();
  });

  it('disables Previous on the first page and Next on the last', () => {
    const onChange = vi.fn();
    const { rerender } = render(<Pager page={1} pageCount={3} total={60} noun="closed" onChange={onChange} />);

    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();

    rerender(<Pager page={3} pageCount={3} total={60} noun="closed" onChange={onChange} />);
    expect(screen.getByRole('button', { name: 'Previous' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('calls onChange with the previous and next page numbers', () => {
    const onChange = vi.fn();
    render(<Pager page={2} pageCount={3} total={60} noun="closed" onChange={onChange} />);

    fireEvent.click(screen.getByRole('button', { name: 'Previous' }));
    expect(onChange).toHaveBeenCalledWith(1);
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(onChange).toHaveBeenCalledWith(3);
  });

  it('hides the buttons when one page holds every row', () => {
    render(<Pager page={1} pageCount={1} total={7} noun="closed" onChange={vi.fn()} />);

    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.getByText('Page 1 of 1, 7 closed')).toBeInTheDocument();
  });

  it('disables both buttons while the next page loads', () => {
    const onChange = vi.fn();
    render(<Pager page={2} pageCount={3} total={60} noun="closed" busy onChange={onChange} />);

    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    expect(screen.getByText('Page 2 of 3, 60 closed')).toBeInTheDocument();
  });

  it('renders nothing when there are no rows (the table shows its own empty notice)', () => {
    const { container } = render(<Pager page={1} pageCount={1} total={0} noun="closed" onChange={vi.fn()} />);

    expect(container).toBeEmptyDOMElement();
  });
});
