'use client';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  createNotebook,
  fetchNotebookEntries,
  addNotebookEntry,
} from '@/features/operations/api/operatorWorkspaceClient';
import type { CaseNotebook, NotebookEntry } from '@/shared/types/operatorWorkspace';

type Draft = { title: string; content: string; kind: 'question' | 'conclusion' };
const blank: Draft = { title: '', content: '', kind: 'conclusion' };

export function NotebookEditor({
  notebooks,
  incidentId,
  onSaved,
}: {
  notebooks: CaseNotebook[];
  incidentId?: string;
  onSaved: () => void;
}) {
  const [notebookId, setNotebookId] = useState('');
  const [newTitle, setNewTitle] = useState('');
  const selector = useRef<HTMLSelectElement>(null);
  const [created, setCreated] = useState<CaseNotebook[]>([]);
  const choices = [
    ...notebooks,
    ...created.filter(
      (local) => !notebooks.some((item) => item.notebook_id === local.notebook_id),
    ),
  ];
  const [drafts, setDrafts] = useState(new Map<string, Draft>());
  const draft = drafts.get(notebookId) ?? blank;
  const { title: entryTitle, content, kind } = draft;
  function edit(change: Partial<Draft>) {
    setDrafts((previous) =>
      new Map(previous).set(notebookId, {
        ...(previous.get(notebookId) ?? blank),
        ...change,
      }),
    );
  }
  const [entries, setEntries] = useState<{
    notebookId: string;
    values: NotebookEntry[];
    error?: string;
  }>();
  const [revision, setRevision] = useState(0);
  const [message, setMessage] = useState('');
  const [saveError, setSaveError] = useState('');
  function refreshEntries() {
    setEntries(undefined);
    setRevision((value) => value + 1);
  }
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (!notebookId) return;
    const controller = new AbortController();
    void fetchNotebookEntries(notebookId, controller.signal)
      .then((values) => {
        if (controller.signal.aborted) return;
        if (
          !Array.isArray(values) ||
          values.some((entry) => entry?.notebook_id !== notebookId)
        )
          throw new Error('Received entries for a different notebook.');
        setEntries({ notebookId, values });
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setEntries({
            notebookId,
            values: [],
            error:
              error instanceof Error ? error.message : 'Notebook could not be loaded.',
          });
      });
    return () => controller.abort();
  }, [notebookId, revision]);
  async function save(event: FormEvent, create: boolean) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setSaveError('');
    setMessage('');
    try {
      if (create) {
        const notebook = await createNotebook({
          title: newTitle.trim(),
          created_by: 'local-operator',
          incident_ids: incidentId ? [incidentId] : [],
        });
        setCreated((previous) => [...previous, notebook]);
        setNotebookId(notebook.notebook_id);
        setNewTitle('');
      } else {
        await addNotebookEntry(notebookId, {
          kind,
          title: entryTitle.trim(),
          content: content.trim(),
          reference_id: null,
          created_by: 'local-operator',
        });
        edit({ title: '', content: '' });
        refreshEntries();
      }
      setMessage('Notebook saved as non-evidence.');
      onSaved();
    } catch (error) {
      setSaveError(
        error instanceof Error ? error.message : 'Notebook could not be saved.',
      );
    } finally {
      setSaving(false);
    }
  }
  return (
    <section className="notebook-editor" aria-label="Case notebooks">
      <h3>Case notebooks</h3>
      <p>
        Questions and conclusions remain analyst notes, separate from canonical
        evidence.
      </p>
      <form onSubmit={(event) => void save(event, true)}>
        <label>
          New notebook title
          <input
            aria-label="New notebook title"
            maxLength={500}
            readOnly={saving}
            value={newTitle}
            onChange={(event) => setNewTitle(event.target.value)}
          />
        </label>
        <button disabled={saving || !newTitle.trim()}>Create notebook</button>
      </form>
      <label>
        Notebook
        <select
          ref={selector}
          disabled={saving}
          aria-label="Notebook"
          value={notebookId}
          onChange={(event) => {
            setNotebookId(event.target.value);
            setEntries(undefined);
            setMessage('');
            setSaveError('');
          }}
        >
          <option value="">Select a notebook</option>
          {choices.map((item) => (
            <option key={item.notebook_id} value={item.notebook_id}>
              {item.title}
            </option>
          ))}
        </select>
      </label>
      {notebookId && (
        <>
          <form onSubmit={(event) => void save(event, false)}>
            <label>
              Entry type
              <select
                disabled={saving}
                value={kind}
                onChange={(event) =>
                  edit({ kind: event.target.value as Draft['kind'] })
                }
              >
                <option value="conclusion">Conclusion</option>
                <option value="question">Question</option>
              </select>
            </label>
            <label>
              Entry title
              <input
                aria-label="Entry title"
                readOnly={saving}
                value={entryTitle}
                maxLength={500}
                onChange={(event) => edit({ title: event.target.value })}
              />
            </label>
            <label>
              Entry content
              <textarea
                aria-label="Entry content"
                rows={5}
                maxLength={20000}
                readOnly={saving}
                value={content}
                onChange={(event) => edit({ content: event.target.value })}
              />
            </label>
            <button disabled={saving || !entryTitle.trim() || !content.trim()}>
              Add notebook entry
            </button>
          </form>
          {entries?.notebookId !== notebookId ? (
            <p role="status">Loading notebook…</p>
          ) : entries.error ? (
            <div>
              <p role="alert">{entries.error}</p>
              <button
                type="button"
                onClick={() => {
                  selector.current?.focus();
                  refreshEntries();
                }}
              >
                Retry notebook
              </button>
            </div>
          ) : entries.values.length ? (
            entries.values.map((item) => (
              <article key={item.entry_id}>
                <h4>{item.title}</h4>
                <p style={{ whiteSpace: 'pre-wrap' }}>{item.content}</p>
                <small>
                  {item.kind} · {item.created_by} · {item.created_at}
                </small>
              </article>
            ))
          ) : (
            <p role="status">No entries yet.</p>
          )}
        </>
      )}
      {saveError && <p role="alert">{saveError}</p>}
      {message && <p role="status">{message}</p>}
    </section>
  );
}
