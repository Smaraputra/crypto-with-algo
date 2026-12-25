import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { RejectedRule } from './RejectedRule';

describe('RejectedRule', () => {
  it('renders title, chip, and sentence without figures when the book is missing', () => {
    render(<RejectedRule record={null} />);

    expect(
      screen.getByRole('heading', { level: 3, name: 'Relative value, 8 hours' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { level: 2, name: 'Rejected' })
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'Failed its re-validation on 15 October 2026. Its paper record keeps running as a public record.'
      )
    ).toBeInTheDocument();
    expect(screen.queryByText('Taker result')).not.toBeInTheDocument();
  });

  it('renders the paper results with their sign when the record provides them', () => {
    render(<RejectedRule record={{ takerPercent: -22, makerPercent: 3 }} />);

    expect(screen.getByText('Taker result')).toBeInTheDocument();
    expect(screen.getByText('-22%')).toBeInTheDocument();
    expect(screen.getByText('Maker result')).toBeInTheDocument();
    expect(screen.getByText('+3%')).toBeInTheDocument();
  });
});
