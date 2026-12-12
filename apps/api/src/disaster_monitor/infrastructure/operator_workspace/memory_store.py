"""State transitions and queries for non-evidence operator workspace storage."""

import asyncio
from dataclasses import dataclass, field, replace

from disaster_monitor.domain.operator_workspace import (
    AnalystNote,
    CaseNotebook,
    NotebookEntry,
    OperatorBookmark,
    RunbookTemplate,
)


@dataclass(frozen=True, slots=True)
class WorkspaceRecords:
    notes: dict[str, AnalystNote] = field(default_factory=dict)
    bookmarks: dict[str, OperatorBookmark] = field(default_factory=dict)
    runbooks: dict[str, RunbookTemplate] = field(default_factory=dict)
    notebooks: dict[str, CaseNotebook] = field(default_factory=dict)
    notebook_entries: dict[str, NotebookEntry] = field(default_factory=dict)


class InMemoryOperatorWorkspaceStore:
    def __init__(self) -> None:
        self._state = WorkspaceRecords()
        self._lock = asyncio.Lock()

    async def add_note(self, note: AnalystNote) -> None:
        async with self._lock:
            notes = self._store_record(self._state.notes, note.note_id, note)
            self._commit(replace(self._state, notes=notes))

    async def add_bookmark(self, bookmark: OperatorBookmark) -> None:
        async with self._lock:
            bookmarks = self._store_record(
                self._state.bookmarks, bookmark.bookmark_id, bookmark
            )
            self._commit(replace(self._state, bookmarks=bookmarks))

    async def add_runbook(self, runbook: RunbookTemplate) -> None:
        async with self._lock:
            runbooks = self._store_record(
                self._state.runbooks, runbook.template_id, runbook
            )
            self._commit(replace(self._state, runbooks=runbooks))

    async def add_notebook(self, notebook: CaseNotebook) -> None:
        async with self._lock:
            notebooks = self._store_record(
                self._state.notebooks, notebook.notebook_id, notebook
            )
            self._commit(replace(self._state, notebooks=notebooks))

    async def add_notebook_entry(self, entry: NotebookEntry) -> None:
        async with self._lock:
            if entry.notebook_id not in self._state.notebooks:
                raise LookupError(entry.notebook_id)
            entries = self._store_record(
                self._state.notebook_entries, entry.entry_id, entry
            )
            self._commit(replace(self._state, notebook_entries=entries))

    async def notes(self, incident_id: str | None) -> tuple[AnalystNote, ...]:
        return tuple(
            note
            for note in self._state.notes.values()
            if note.incident_id == incident_id
        )

    async def bookmarks(
        self, incident_id: str | None, *, all_scopes: bool = False
    ) -> tuple[OperatorBookmark, ...]:
        return tuple(
            bookmark
            for bookmark in self._state.bookmarks.values()
            if all_scopes or bookmark.incident_id == incident_id
        )

    async def runbooks(self) -> tuple[RunbookTemplate, ...]:
        return tuple(self._state.runbooks.values())

    async def notebooks(self) -> tuple[CaseNotebook, ...]:
        return tuple(self._state.notebooks.values())

    async def notebook_entries(self, notebook_id: str) -> tuple[NotebookEntry, ...]:
        return tuple(
            entry
            for entry in self._state.notebook_entries.values()
            if entry.notebook_id == notebook_id
        )

    def _store_record[Record](
        self, records: dict[str, Record], key: str, record: Record
    ) -> dict[str, Record]:
        """In-memory additions are idempotent on record identity."""
        records.setdefault(key, record)
        return records

    def _commit(self, state: WorkspaceRecords) -> None:
        self._state = state
