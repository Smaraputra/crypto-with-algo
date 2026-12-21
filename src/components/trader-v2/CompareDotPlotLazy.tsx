'use client';

import dynamic from 'next/dynamic';
import type { CompareDotPlotProps } from './CompareDotPlot';
import { CompareDotPlotPlaceholder } from './CompareDotPlot';

/**
 * The compare dot plot behind a lazy boundary: recharts does not render server-side, so the chunk loads
 * after paint and the grey block stands in.
 */
export const LazyCompareDotPlot = dynamic<CompareDotPlotProps>(
  () => import('./CompareDotPlot').then((m) => m.CompareDotPlot),
  { ssr: false, loading: () => <CompareDotPlotPlaceholder /> }
);
