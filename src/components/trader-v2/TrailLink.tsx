import React from 'react';
import Link from 'next/link';
import { bookTag, coinOf } from './labels';

export interface TrailLinkProps {
  book: string;
  positionId: string;
  symbol: string;
}

/** The coin name of a position, linking to the trail of its orders. */
export function TrailLink({ book, positionId, symbol }: TrailLinkProps) {
  return (
    <Link
      prefetch={false}
      href={`/trader/positions/${encodeURIComponent(positionId)}?book=${encodeURIComponent(book)}`}
      aria-label={`Order trail of the ${bookTag(book)} ${coinOf(symbol)} position`}
      className="underline decoration-line underline-offset-4 hover:decoration-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring rounded-[4px]"
    >
      {coinOf(symbol)}
    </Link>
  );
}
