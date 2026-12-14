import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { UploadModal } from './UploadModal';

describe('UploadModal', () => {
  it('validates the selected file before allowing the upload to be applied', async () => {
    const onSuccess = vi.fn();
    render(<UploadModal
      open
      onClose={vi.fn()}
      parseFile={async () => [{ name: 'Fly ash', value: '0.3' }]}
      validateRows={async rows => ({ validRows: rows, errors: [] })}
      onSuccess={onSuccess}
    />);

    const file = new File(['name,value\nFly ash,0.3'], 'factors.csv', { type: 'text/csv' });
    fireEvent.change(screen.getByLabelText(/upload file/i, { selector: 'input' }), { target: { files: [file] } });
    fireEvent.click(screen.getByRole('button', { name: 'Validate file' }));

    expect(await screen.findByRole('button', { name: 'Apply upload' })).toBeInTheDocument();
    expect(onSuccess).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Apply upload' }));
    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(
      [{ name: 'Fly ash', value: '0.3' }],
      undefined,
    ));
  });
});
