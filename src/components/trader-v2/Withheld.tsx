import React from 'react';
import { cn } from '@/lib/utils';

export interface WithheldProps {
  reason: 'p1a-rule' | 'pairs' | null;
  pairs?: { closed: number; min: number } | null;
  className?: string;
}

export function Withheld({ reason, pairs, className }: WithheldProps) {
  let text = 'n/a';
  if (reason === 'p1a-rule') {
    text = 'not shown (P1-A rule)';
  } else if (reason === 'pairs') {
    if (pairs) {
      text = `withheld, ${pairs.closed} of ${pairs.min} pairs`;
    } else {
      text = 'withheld until 100 pairs';
    }
  }

  return <span className={cn('text-muted-foreground', className)}>{text}</span>;
}
