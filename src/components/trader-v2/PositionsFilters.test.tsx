import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { PositionsFilters } from './PositionsFilters';

describe('PositionsFilters', () => {
  it('renders three controls with accessible names Status, Book, Coin', () => {
    const onChange = vi.fn();
    render(
      <PositionsFilters
        value={{ book: '', status: '', symbol: '' }}
        onChange={onChange}
      />
    );

    expect(screen.getByRole('group', { name: 'Status' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Book' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Coin' })).toBeInTheDocument();
  });

  it('choosing Closed calls onChange with status closed', () => {
    const onChange = vi.fn();
    render(
      <PositionsFilters
        value={{ book: '', status: '', symbol: '' }}
        onChange={onChange}
      />
    );

    const closedRadio = screen.getByLabelText('Closed');
    fireEvent.click(closedRadio);

    expect(onChange).toHaveBeenCalledWith({
      book: '',
      status: 'closed',
      symbol: '',
    });
  });

  it('choosing the book T80-DYN calls onChange with book t80d', () => {
    const onChange = vi.fn();
    render(
      <PositionsFilters
        value={{ book: '', status: '', symbol: '' }}
        onChange={onChange}
      />
    );

    const bookSelect = screen.getByRole('combobox', { name: 'Book' });
    fireEvent.change(bookSelect, { target: { value: 't80d' } });

    expect(onChange).toHaveBeenCalledWith({
      book: 't80d',
      status: '',
      symbol: '',
    });
  });

  it('choosing a coin calls onChange with symbol', () => {
    const onChange = vi.fn();
    render(
      <PositionsFilters
        value={{ book: '', status: '', symbol: '' }}
        onChange={onChange}
      />
    );

    const coinSelect = screen.getByRole('combobox', { name: 'Coin' });
    fireEvent.change(coinSelect, { target: { value: 'BTCUSDT' } });

    expect(onChange).toHaveBeenCalledWith({
      book: '',
      status: '',
      symbol: 'BTCUSDT',
    });
  });
});
