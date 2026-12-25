import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { NotebookEditor } from '@/features/operations/ui/NotebookEditor';
import {
  createNotebook,
  fetchNotebookEntries,
} from '@/features/operations/api/operatorWorkspaceClient';
vi.mock('@/features/operations/api/operatorWorkspaceClient', () => ({
  createNotebook: vi.fn(),
  fetchNotebookEntries: vi.fn().mockResolvedValue([]),
  addNotebookEntry: vi.fn(),
}));
it('creates a non-evidence notebook using the desktop editor', async () => {
  vi.mocked(createNotebook).mockResolvedValue({
    notebook_id: 'notebook:1',
    title: 'Flood review',
    created_by: 'local-operator',
    created_at: '2026-10-11T00:00:00Z',
    incident_ids: [],
    evidence: false,
  });
  render(<NotebookEditor notebooks={[]} onSaved={() => {}} />);
  await userEvent.type(screen.getByLabelText('New notebook title'), 'Flood review');
  await userEvent.click(screen.getByRole('button', { name: 'Create notebook' }));
  expect(createNotebook).toHaveBeenCalledWith(
    expect.objectContaining({ title: 'Flood review', created_by: 'local-operator' }),
  );
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
const notebooks = ['Đánh giá lũ', 'Báo cáo cầu'].map((title, index) => ({
  notebook_id: 'book-' + index,
  title,
  incident_ids: [],
  created_at: '2026-10-11T00:00:00Z',
  created_by: 'local-operator',
  evidence: false as const,
}));

it('isolates drafts by notebook and restores the first draft when returning', async () => {
  const user = userEvent.setup();
  render(<NotebookEditor notebooks={notebooks} onSaved={vi.fn()} />);
  const select = screen.getByLabelText('Notebook');
  await user.selectOptions(select, 'book-0');
  await user.selectOptions(screen.getByLabelText('Entry type'), 'question');
  await user.type(screen.getByLabelText('Entry title'), 'Quảng Ngãi');
  await user.type(screen.getByLabelText('Entry content'), 'Nước dâng cao');
  await user.selectOptions(select, 'book-1');
  expect(screen.getByLabelText('Entry content')).toHaveValue('');
  expect(screen.getByLabelText('Entry title')).toHaveValue('');
  expect(screen.getByLabelText('Entry type')).toHaveValue('conclusion');
  await user.selectOptions(select, 'book-0');
  expect(screen.getByLabelText('Entry title')).toHaveValue('Quảng Ngãi');
  expect(screen.getByLabelText('Entry content')).toHaveValue('Nước dâng cao');
  expect(screen.getByLabelText('Entry type')).toHaveValue('question');
});

it('ends loading on a failed read and retries without writing or losing a draft', async () => {
  vi.mocked(fetchNotebookEntries).mockRejectedValueOnce(new Error('Offline'));
  const user = userEvent.setup();
  const saved = vi.fn();
  render(<NotebookEditor notebooks={notebooks} onSaved={saved} />);
  await user.selectOptions(screen.getByLabelText('Notebook'), 'book-0');
  expect(screen.queryByText(/Loading notebook/)).toBeNull();
  expect(screen.getByRole('alert')).toHaveTextContent('Offline');
  await user.type(screen.getByLabelText('Entry title'), 'Draft');
  await user.click(screen.getByRole('button', { name: 'Retry notebook' }));
  expect(await screen.findByText('No entries yet.')).toBeVisible();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.getByLabelText('Entry title')).toHaveValue('Draft');
  expect(fetchNotebookEntries).toHaveBeenCalledTimes(2);
  expect(saved).not.toHaveBeenCalled();
});

it('shows a newly created notebook before the workspace list catches up', async () => {
  vi.mocked(createNotebook).mockResolvedValueOnce(notebooks[1]);
  const user = userEvent.setup();
  const view = render(<NotebookEditor notebooks={[]} onSaved={vi.fn()} />);
  await user.type(screen.getByLabelText('New notebook title'), notebooks[1].title);
  await user.click(screen.getByText('Create notebook'));
  expect(screen.getByLabelText('Notebook')).toHaveDisplayValue(notebooks[1].title);
  view.rerender(<NotebookEditor notebooks={notebooks} onSaved={vi.fn()} />);
  expect(screen.getAllByRole('option', { name: notebooks[1].title })).toHaveLength(1);
});

it('rejects entries attributed to another notebook', async () => {
  vi.mocked(fetchNotebookEntries).mockResolvedValueOnce([
    {
      entry_id: 'e',
      notebook_id: 'book-1',
      title: 'Different notebook',
      content: 'Unrelated note',
      kind: 'question',
      created_by: 'local-operator',
      created_at: '2026-10-11T00:00:00Z',
      reference_id: null,
      evidence: false,
      alters_canonical_state: false,
    },
  ]);
  render(<NotebookEditor notebooks={notebooks} onSaved={vi.fn()} />);
  await userEvent.selectOptions(screen.getByLabelText('Notebook'), 'book-0');
  expect(await screen.findByRole('alert')).toHaveTextContent(/different notebook/);
  expect(screen.queryByText('Unrelated note')).toBeNull();
});
