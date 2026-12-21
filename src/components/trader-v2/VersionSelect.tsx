import React from 'react';
import { cn } from '@/lib/utils';
import { SegmentedControl, type SegmentedControlOption } from '@/components/kit';
import type { VersionSelection } from '@/lib/trader/web/views';

export interface VersionSelectProps {
  selection: VersionSelection;
  onChange: (v: string) => void;
  /** Shows the version just clicked while its data still loads; defaults to the data's version. */
  value?: string;
  className?: string;
}

export function VersionSelect({ selection, onChange, value, className }: VersionSelectProps) {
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
      <div className="max-w-full overflow-x-auto">
        <SegmentedControl
        options={options}
        value={value ?? String(selection.version)}
        onChange={onChange}
        legend="Engine version"
        />
      </div>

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
