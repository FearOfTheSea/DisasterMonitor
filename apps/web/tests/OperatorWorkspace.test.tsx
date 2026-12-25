import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  addAnalystNote,
  addBookmark,
  createRunbook,
  fetchOperatorWorkspace,
} from '@/features/operations/api/operatorWorkspaceClient';
import { OperatorWorkspace } from '@/features/operations/ui/OperatorWorkspace';
import type { OperatorWorkspaceState } from '@/shared/types/operatorWorkspace';

vi.mock('@/features/operations/api/operatorWorkspaceClient', () => ({
  addAnalystNote: vi.fn(),
  addBookmark: vi.fn(),
  createRunbook: vi.fn(),
  fetchOperatorWorkspace: vi.fn(),
}));

const workspace = {
  boundary: 'non_evidence_operator_state' as const,
  incident_id: 'event-1',
  notes: [
    {
      note_id: 'note:one',
      incident_id: 'event-1',
      text: 'Call the district desk.',
      tags: ['handoff'],
      created_at: '2026-09-16T08:00:00Z',
      evidence: false as const,
    },
  ],
  bookmarks: [],
  runbooks: [],
};

describe('OperatorWorkspace', () => {
  afterEach(() => cleanup());

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchOperatorWorkspace).mockResolvedValue(workspace);
    vi.mocked(addAnalystNote).mockResolvedValue(workspace.notes[0]);
    vi.mocked(addBookmark).mockResolvedValue({
      bookmark_id: 'bookmark:one',
      incident_id: 'event-1',
      target_type: 'source',
      target_id: 'snapshot:one',
      label: 'Situation report',
      created_at: '2026-09-16T08:00:00Z',
      evidence: false,
    });
    vi.mocked(createRunbook).mockResolvedValue({
      template_id: 'runbook:one',
      name: 'Review checklist',
      steps: ['Inspect finding:one'],
      created_at: '2026-09-16T08:00:00Z',
      autonomous_actions: false,
    });
  });

  it('keeps the selected incident when an earlier workspace request resolves late', async () => {
    let resolveEarlier!: (value: OperatorWorkspaceState) => void;
    const currentWorkspace = {
      ...workspace,
      incident_id: 'event-2',
      notes: [
        { ...workspace.notes[0], incident_id: 'event-2', text: 'Current event note.' },
      ],
    };
    vi.mocked(fetchOperatorWorkspace).mockImplementation((incidentId) =>
      incidentId === 'event-1'
        ? new Promise((resolve) => {
            resolveEarlier = resolve;
          })
        : Promise.resolve(currentWorkspace),
    );
    const view = render(<OperatorWorkspace selectedIncidentId="event-1" />);
    await waitFor(() => expect(fetchOperatorWorkspace).toHaveBeenCalled());

    view.rerender(<OperatorWorkspace selectedIncidentId="event-2" />);
    expect(await screen.findByText('Current event note.')).toBeVisible();
    await act(async () => resolveEarlier(workspace));

    expect(screen.getByText('Current event note.')).toBeVisible();
    expect(screen.queryByText('Call the district desk.')).not.toBeInTheDocument();
  });

  it('makes the non-evidence boundary visible and adds tagged notes', async () => {
    const user = userEvent.setup();
    render(<OperatorWorkspace selectedIncidentId="event-1" />);

    expect(await screen.findByText('Non-evidence operator state')).toBeInTheDocument();
    expect(await screen.findByText('Call the district desk.')).toBeInTheDocument();
    await user.click(screen.getByText('Add note, bookmark, or checklist'));
    await user.type(screen.getByLabelText('Analyst note'), 'Confirm bridge access.');
    await user.type(screen.getByLabelText('Note tags'), 'handoff, access');
    await user.click(screen.getByRole('button', { name: 'Save non-evidence note' }));

    await waitFor(() =>
      expect(addAnalystNote).toHaveBeenCalledWith({
        incident_id: 'event-1',
        text: 'Confirm bridge access.',
        tags: ['handoff', 'access'],
      }),
    );
  });

  it('posts one bookmark on double click and protects the label while saving', async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOperatorWorkspace).mockResolvedValue({
      ...workspace,
      incident_id: null,
    });
    let finish!: () => void;
    const pending = new Promise<void>((resolve) => {
      finish = resolve;
    });
    vi.mocked(addBookmark).mockImplementationOnce(async (body) => {
      await pending;
      return {
        ...body,
        bookmark_id: 'new',
        created_at: '2026-10-11T00:00:00Z',
        evidence: false,
      };
    });
    render(<OperatorWorkspace section="bookmarks" />);
    await user.click(screen.getByText('Add bookmark'));
    await user.type(screen.getByLabelText('Bookmark target ID'), 'source:example');
    const label = screen.getByLabelText('Bookmark label');
    await user.type(label, 'Báo cáo');
    await user.dblClick(screen.getByText('Save non-evidence bookmark'));
    expect(addBookmark).toHaveBeenCalledTimes(1);
    expect(label).toHaveAttribute('readonly');
    await act(async () => finish());
    expect(label).toHaveValue('');
    expect(label).not.toHaveAttribute('readonly');
  });

  it('retries an unavailable bookmark list without repeating a mutation', async () => {
    vi.mocked(fetchOperatorWorkspace)
      .mockRejectedValueOnce(new Error('Offline'))
      .mockResolvedValueOnce({ ...workspace, incident_id: null });
    render(<OperatorWorkspace section="bookmarks" />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Offline');
    await userEvent.click(screen.getByRole('button', { name: 'Retry bookmarks' }));
    expect(await screen.findByText('No bookmarks yet.')).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Bookmarks' })).toHaveFocus();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(addBookmark).not.toHaveBeenCalled();
  });

  it('lets readers reopen saved checklist steps in order without running anything', async () => {
    const user = userEvent.setup();
    const steps = ['Đọc tin địa phương', 'Xác minh thời gian', 'Đọc tin địa phương'];
    vi.mocked(fetchOperatorWorkspace).mockResolvedValueOnce({
      ...workspace,
      runbooks: [
        {
          template_id: 'check',
          name: 'Kiểm tra đường',
          steps,
          created_at: '2026-10-11T00:00:00Z',
          autonomous_actions: false,
        },
      ],
    });
    render(<OperatorWorkspace selectedIncidentId="event-1" />);
    const title = await screen.findByText('Kiểm tra đường');
    await user.click(title);
    expect(screen.getAllByRole('listitem').map((item) => item.textContent)).toEqual(
      steps,
    );
    expect(screen.getByText(/no autonomous actions/i)).toBeVisible();
    expect(createRunbook).not.toHaveBeenCalled();
  });

  it('does not show another incident’s results when retry returns the wrong workspace', async () => {
    vi.mocked(fetchOperatorWorkspace).mockResolvedValueOnce(workspace);
    render(<OperatorWorkspace selectedIncidentId="event-2" />);
    expect(await screen.findByRole('alert')).toHaveTextContent(/selected incident/);
    expect(screen.queryByText('Call the district desk.')).toBeNull();
  });
});
