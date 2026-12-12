"""Durable local storage for explicitly non-evidence operator state."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from disaster_monitor.domain.operator_workspace import (
    AnalystNote,
    CaseNotebook,
    NotebookEntry,
    NotebookEntryKind,
    OperatorBookmark,
    RunbookTemplate,
)
from disaster_monitor.infrastructure.operator_workspace.memory_store import (
    InMemoryOperatorWorkspaceStore,
    WorkspaceRecords,
)
from disaster_monitor.infrastructure.private_files import (
    private_state_path,
    write_private_records,
)


class JsonOperatorWorkspaceStore(InMemoryOperatorWorkspaceStore):
    def __init__(self, path: Path) -> None:
        self._path = private_state_path(path)
        super().__init__()
        self._load()

    def _store_record[Record](
        self, records: dict[str, Record], key: str, record: Record
    ) -> dict[str, Record]:
        """A durable update replaces an existing record atomically."""
        return {**records, key: record}

    def _commit(self, state: WorkspaceRecords) -> None:
        self._persist(state)
        super()._commit(state)

    def _load(self) -> None:
        if not self._path.is_file():
            return
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        if raw.get("schema_version") not in {
            "operator-workspace-store.v1",
            "operator-workspace-store.v2",
        }:
            raise ValueError("Unsupported operator-workspace store schema.")
        self._state = WorkspaceRecords(
            notes={
                item["note_id"]: AnalystNote(
                    note_id=item["note_id"],
                    incident_id=item.get("incident_id"),
                    text=item["text"],
                    tags=tuple(item.get("tags", [])),
                    created_at=datetime.fromisoformat(item["created_at"]),
                    evidence=item.get("evidence", False),
                )
                for item in raw.get("notes", [])
            },
            bookmarks={
                item["bookmark_id"]: OperatorBookmark(
                    bookmark_id=item["bookmark_id"],
                    incident_id=item.get("incident_id"),
                    target_type=item["target_type"],
                    target_id=item["target_id"],
                    label=item["label"],
                    created_at=datetime.fromisoformat(item["created_at"]),
                    evidence=item.get("evidence", False),
                )
                for item in raw.get("bookmarks", [])
            },
            runbooks={
                item["template_id"]: RunbookTemplate(
                    template_id=item["template_id"],
                    name=item["name"],
                    steps=tuple(item["steps"]),
                    created_at=datetime.fromisoformat(item["created_at"]),
                    autonomous_actions=item.get("autonomous_actions", False),
                )
                for item in raw.get("runbooks", [])
            },
            notebooks={
                item["notebook_id"]: CaseNotebook(
                    notebook_id=item["notebook_id"],
                    title=item["title"],
                    created_by=item["created_by"],
                    created_at=datetime.fromisoformat(item["created_at"]),
                    incident_ids=tuple(item.get("incident_ids", [])),
                    evidence=item.get("evidence", False),
                )
                for item in raw.get("notebooks", [])
            },
            notebook_entries={
                item["entry_id"]: NotebookEntry(
                    entry_id=item["entry_id"],
                    notebook_id=item["notebook_id"],
                    kind=NotebookEntryKind(item["kind"]),
                    title=item["title"],
                    content=item["content"],
                    reference_id=item.get("reference_id"),
                    created_by=item["created_by"],
                    created_at=datetime.fromisoformat(item["created_at"]),
                    evidence=item.get("evidence", False),
                    alters_canonical_state=item.get("alters_canonical_state", False),
                )
                for item in raw.get("notebook_entries", [])
            },
        )

    def _persist(self, state: WorkspaceRecords) -> None:
        write_private_records(
            self._path,
            "operator-workspace-store.v2",
            notes=list(state.notes.values()),
            bookmarks=list(state.bookmarks.values()),
            runbooks=list(state.runbooks.values()),
            notebooks=list(state.notebooks.values()),
            notebook_entries=list(state.notebook_entries.values()),
        )
