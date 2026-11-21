import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import CoinPage, { metadata } from './page';

const NOT_FOUND_MARKER = 'NEXT_NOT_FOUND_SIGNAL';

vi.mock('next/navigation', () => ({
  notFound: () => {
    throw new Error(NOT_FOUND_MARKER);
  },
}));

vi.mock('@/components/coin', () => ({
  CoinStudy: ({ symbol }: { symbol?: string }) => (
    <div data-testid="coin-study" data-symbol={symbol ?? 'none'}>
      {symbol ?? 'undefined'}
    </div>
  ),
}));

describe('CoinPage', () => {
  it('has the approved metadata title', () => {
    expect(metadata.title).toBe('Coin study | CryptoWithAlgo');
  });

  it('renders CoinStudy with ETHUSDT', async () => {
    const pageJsx = await CoinPage({
      params: Promise.resolve({ symbol: 'ETHUSDT' }),
    });

    render(pageJsx);
    const element = screen.getByTestId('coin-study');
    expect(element).toHaveAttribute('data-symbol', 'ETHUSDT');
    expect(element).toHaveTextContent('ETHUSDT');
  });

  it.each(['ethusdt', 'ETH', 'BTC-USDT'])(
    'calls notFound for invalid symbol %s',
    async (symbol) => {
      await expect(
        CoinPage({
          params: Promise.resolve({ symbol }),
        })
      ).rejects.toThrow(NOT_FOUND_MARKER);
    }
  );
});
