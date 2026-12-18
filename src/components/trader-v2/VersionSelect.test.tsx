import { fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { VersionSelection } from '@/lib/trader/web/views';
import { VersionSelect } from './VersionSelect';

const BASE_SELECTION: VersionSelection = {
  version: 7,
  versions: [7, 6],
  window: { fromMs: 1000, toMs: 2000 },
  accessSegments: [{ fromMs: 1000, toMs: 2000 }],
};

describe('VersionSelect', () => {
  it('renders options v7, v6, All versions and calls onChange when clicked', () => {
    const onChange = vi.fn();
    render(<VersionSelect selection={BASE_SELECTION} onChange={onChange} />);

    expect(screen.getByText('v7')).toBeInTheDocument();
    expect(screen.getByText('v6')).toBeInTheDocument();
    expect(screen.getByText('All versions')).toBeInTheDocument();

    fireEvent.click(screen.getByText('All versions'));
    expect(onChange).toHaveBeenCalledWith('all');
  });

  it('renders null-window muted line when selection.window is null', () => {
    const selectionNullWindow: VersionSelection = {
      ...BASE_SELECTION,
      window: null,
    };
    render(<VersionSelect selection={selectionNullWindow} onChange={vi.fn()} />);

    expect(
      screen.getByText('No engine start recorded for this version: figures are empty.')
    ).toBeInTheDocument();
  });

  it('renders all-versions explanatory line when selection.version is all', () => {
    const selectionAll: VersionSelection = {
      ...BASE_SELECTION,
      version: 'all',
    };
    render(<VersionSelect selection={selectionAll} onChange={vi.fn()} />);

    expect(
      screen.getByText(
        'All versions mixes series that the project reads apart. Pair counts and what is shown are judged on the current version.'
      )
    ).toBeInTheDocument();
  });
});
