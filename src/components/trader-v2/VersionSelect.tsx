import React from 'react';
import { cn } from '@/lib/utils';
import { SegmentedControl, type SegmentedControlOption } from '@/components/kit';
import type { VersionSelection } from '@/lib/trader/web/views';

export interface VersionSelectProps {
  selection: VersionSelection;
  onChange: (v: string) => void;
  className?: string;
}

export function VersionSelect({ selection, onChange, className }: VersionSelectProps) {
  const options: SegmentedControlOption[] = [
    ...selection.versions.map((v) => ({
      value: String(v),
      label: `v${v}`,
    })),
    {
      value: 'all',
      label: 'All versions',
    },
  ];

  return (
    <div className={cn('flex flex-col gap-2', className)}>
      <SegmentedControl
        options={options}
        value={String(selection.version)}
        onChange={onChange}
        legend="Engine version"
      />

      {selection.window === null ? (
        <p className="text-[13px] text-muted-foreground">
          No engine start recorded for this version: figures are empty.
        </p>
      ) : null}

      {selection.version === 'all' ? (
        <p className="text-[13px] text-muted-foreground">
          All versions mixes series that the project reads apart. Pair counts and what is shown are
          judged on the current version.
        </p>
      ) : null}
    </div>
  );
}
