import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import LabRecordPage, { metadata } from './page';

vi.mock('@/components/lab', () => ({
  LabRecord: () => <div data-testid="lab-record-root">LabRecord</div>,
}));

describe('LabRecordPage', () => {
  it('declares a title and a description for shared links', () => {
    expect(metadata.title).toBe('The lab record | CryptoWithAlgo');
    expect(metadata.description).toBeTruthy();
  });

  it('renders the record without asking who is reading', () => {
    render(<LabRecordPage />);
    expect(screen.getByTestId('lab-record-root')).toBeInTheDocument();
  });
});
