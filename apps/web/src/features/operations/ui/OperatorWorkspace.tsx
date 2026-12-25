'use client';

import { FormEvent, useEffect, useRef, useState } from 'react';

import {
  addAnalystNote,
  addBookmark,
  createRunbook,
  fetchOperatorWorkspace,
} from '@/features/operations/api/operatorWorkspaceClient';
import type { OperatorWorkspaceState } from '@/shared/types/operatorWorkspace';
import { NotebookEditor } from '@/features/operations/ui/NotebookEditor';

type OperatorWorkspaceProps = {
  selectedIncidentId?: string;
  section?: 'workspace' | 'bookmarks' | 'all';
};

export function OperatorWorkspace({
  selectedIncidentId,
  section = 'all',
}: OperatorWorkspaceProps) {
  const queryIncidentId = section === 'bookmarks' ? undefined : selectedIncidentId;
  const heading = useRef<HTMLHeadingElement>(null);
  const [workspace, setWorkspace] = useState<OperatorWorkspaceState | null>(null);
  const [note, setNote] = useState('');
  const [tags, setTags] = useState('');
  const [bookmarkId, setBookmarkId] = useState('');
  const [bookmarkLabel, setBookmarkLabel] = useState('');
  const [runbookName, setRunbookName] = useState('');
  const [runbookSteps, setRunbookSteps] = useState('');
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<'note' | 'bookmark' | 'runbook' | null>(null);
  const [readFailure, setReadFailure] = useState<{
    incidentId?: string;
    message: string;
  }>();
  const [refreshRevision, setRefreshRevision] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    async function refresh() {
      try {
        const next = await fetchOperatorWorkspace(queryIncidentId, controller.signal);
        if (controller.signal.aborted) return;
        if (next.incident_id !== (queryIncidentId ?? null))
          throw new Error('Workspace does not match the selected incident.');
        setWorkspace(next);
        setReadFailure(undefined);
      } catch (caught) {
        if (!controller.signal.aborted) {
          setReadFailure({
            incidentId: queryIncidentId,
            message:
              caught instanceof Error ? caught.message : 'Workspace failed to load.',
          });
        }
      }
    }
    const timer = window.setTimeout(() => void refresh(), 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [queryIncidentId, refreshRevision]);

  const scopedWorkspace =
    workspace?.incident_id === (queryIncidentId ?? null) ? workspace : null;

  const readError =
    readFailure?.incidentId === queryIncidentId ? readFailure?.message : undefined;
  const bookmarksOnly = section === 'bookmarks';

  async function saveNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await runMutation(
      'note',
      async () => {
        await addAnalystNote({
          incident_id: selectedIncidentId ?? null,
          text: note.trim(),
          tags: tags
            .split(',')
            .map((tag) => tag.trim())
            .filter(Boolean),
        });
        setNote('');
        setTags('');
      },
      'Non-evidence note saved.',
    );
  }

  async function saveBookmark(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await runMutation(
      'bookmark',
      async () => {
        await addBookmark({
          incident_id: selectedIncidentId ?? null,
          target_type: 'evidence_reference',
          target_id: bookmarkId.trim(),
          label: bookmarkLabel.trim(),
        });
        setBookmarkId('');
        setBookmarkLabel('');
      },
      'Bookmark saved as non-evidence.',
    );
  }

  async function saveRunbook(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await runMutation(
      'runbook',
      async () => {
        await createRunbook({
          name: runbookName.trim(),
          steps: runbookSteps
            .split('\n')
            .map((step) => step.trim())
            .filter(Boolean),
        });
        setRunbookName('');
        setRunbookSteps('');
      },
      'Checklist template saved without autonomous actions.',
    );
  }

  async function runMutation(
    form: NonNullable<typeof saving>,
    action: () => Promise<void>,
    success: string,
  ) {
    if (saving) return;
    setSaving(form);
    setStatus(null);
    try {
      setError(null);
      await action();
      setStatus(success);
      setRefreshRevision((current) => current + 1);
    } catch (caught) {
      setStatus(null);
      setError(caught instanceof Error ? caught.message : 'Workspace update failed.');
    } finally {
      setSaving(null);
    }
  }

  return (
    <section className="operations-section operator-workspace">
      <div className="operations-heading">
        <div>
          <h3 ref={heading} tabIndex={-1}>
            {section === 'bookmarks' ? 'Bookmarks' : 'Operator workspace'}
          </h3>
          <p>Notes, tags, bookmarks, and checklists never enter canonical evidence.</p>
        </div>
        <span className="non-evidence-badge">Non-evidence operator state</span>
      </div>
      <details>
        <summary>
          {section === 'bookmarks'
            ? 'Add bookmark'
            : section === 'workspace'
              ? 'Add note or checklist'
              : 'Add note, bookmark, or checklist'}
        </summary>
        <div className="operator-workspace-forms">
          {section !== 'bookmarks' && (
            <form onSubmit={saveNote}>
              <strong>Analyst note</strong>
              <textarea
                aria-label="Analyst note"
                maxLength={10_000}
                rows={2}
                required
                readOnly={saving === 'note'}
                value={note}
                onChange={(event) => setNote(event.target.value)}
              />
              <input
                aria-label="Note tags"
                placeholder="Tags, comma separated"
                readOnly={saving === 'note'}
                value={tags}
                onChange={(event) => setTags(event.target.value)}
              />
              <button type="submit" disabled={!!saving || !note.trim()}>
                Save non-evidence note
              </button>
            </form>
          )}
          {section !== 'workspace' && (
            <form onSubmit={saveBookmark}>
              <strong>Evidence bookmark</strong>
              <input
                aria-label="Bookmark target ID"
                placeholder="Evidence, finding, or source ID"
                required
                readOnly={saving === 'bookmark'}
                value={bookmarkId}
                onChange={(event) => setBookmarkId(event.target.value)}
              />
              <input
                aria-label="Bookmark label"
                placeholder="Label"
                required
                readOnly={saving === 'bookmark'}
                value={bookmarkLabel}
                onChange={(event) => setBookmarkLabel(event.target.value)}
              />
              <button
                type="submit"
                disabled={!!saving || !bookmarkId.trim() || !bookmarkLabel.trim()}
              >
                Save non-evidence bookmark
              </button>
            </form>
          )}
          {section !== 'bookmarks' && (
            <form onSubmit={saveRunbook}>
              <strong>Checklist template</strong>
              <input
                aria-label="Checklist name"
                placeholder="Checklist name"
                required
                readOnly={saving === 'runbook'}
                value={runbookName}
                onChange={(event) => setRunbookName(event.target.value)}
              />
              <textarea
                aria-label="Checklist steps"
                placeholder="One step per line; evidence IDs may be referenced"
                rows={3}
                required
                readOnly={saving === 'runbook'}
                value={runbookSteps}
                onChange={(event) => setRunbookSteps(event.target.value)}
              />
              <button
                type="submit"
                disabled={!!saving || !runbookName.trim() || !runbookSteps.trim()}
              >
                Save non-autonomous checklist
              </button>
            </form>
          )}
        </div>
      </details>
      {readError ? (
        <div>
          <p role="alert">{readError}</p>
          <button
            type="button"
            onClick={() => {
              heading.current?.focus();
              setReadFailure(undefined);
              setRefreshRevision((value) => value + 1);
            }}
          >
            {bookmarksOnly ? 'Retry bookmarks' : 'Retry workspace'}
          </button>
        </div>
      ) : !scopedWorkspace ? (
        <p role="status">
          {bookmarksOnly ? 'Loading bookmarks…' : 'Loading workspace…'}
        </p>
      ) : bookmarksOnly && !scopedWorkspace.bookmarks.length ? (
        <p role="status">No bookmarks yet.</p>
      ) : null}
      <div className="operator-workspace-list">
        {section !== 'bookmarks' &&
          scopedWorkspace?.notes.map((item) => (
            <article key={item.note_id}>
              <p>{item.text}</p>
              <small>{item.tags.join(' · ') || 'No tags'} · non-evidence</small>
            </article>
          ))}
        {section !== 'workspace' &&
          scopedWorkspace?.bookmarks.map((item) => (
            <article key={item.bookmark_id}>
              <strong>{item.label}</strong>
              <small>{item.target_id} · non-evidence</small>
            </article>
          ))}
        {section !== 'bookmarks' &&
          scopedWorkspace?.runbooks.map((item) => (
            <details key={item.template_id}>
              <summary>
                <strong>{item.name}</strong>{' '}
                <small>
                  · {item.steps.length} manual{' '}
                  {item.steps.length === 1 ? 'step' : 'steps'} · no autonomous actions
                </small>
              </summary>
              <ol>
                {item.steps.map((step, index) => (
                  <li key={index}>{step}</li>
                ))}
              </ol>
            </details>
          ))}
      </div>
      {status && <p role="status">{status}</p>}
      {section !== 'bookmarks' && (
        <NotebookEditor
          notebooks={scopedWorkspace?.notebooks ?? []}
          incidentId={selectedIncidentId}
          onSaved={() => setRefreshRevision((value) => value + 1)}
        />
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
