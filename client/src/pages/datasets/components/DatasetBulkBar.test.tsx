import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import DatasetBulkBar from './DatasetBulkBar';

describe('DatasetBulkBar upload control', () => {
  it('shows upload for editable datasets and omits it when no upload action is supplied', () => {
    const onUpload = vi.fn();
    const { rerender } = render(
      <DatasetBulkBar onDownload={vi.fn()} onDownloadTemplate={vi.fn()} onUpload={onUpload} canEdit />,
    );

    fireEvent.click(screen.getByRole('button', { name: /upload/i }));
    expect(onUpload).toHaveBeenCalledOnce();

    rerender(<DatasetBulkBar onDownload={vi.fn()} onDownloadTemplate={vi.fn()} canEdit />);
    expect(screen.queryByRole('button', { name: /upload/i })).not.toBeInTheDocument();
  });
});
