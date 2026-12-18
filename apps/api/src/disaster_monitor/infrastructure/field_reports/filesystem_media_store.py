"""Content-addressed field-media storage after privacy transformation."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from disaster_monitor.domain.field_reports import FieldMediaLineage
from disaster_monitor.infrastructure.private_files import (
    atomic_private_write,
    restrict_private_path,
    verify_private_path,
)

_DIGEST = re.compile(r"[0-9a-f]{64}")


class FilesystemFieldMediaStore:
    def __init__(
        self,
        root: Path,
        *,
        maximum_bytes: int = 100_000_000,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if maximum_bytes <= 0:
            raise ValueError("Field-media store byte limit must be positive.")
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        restrict_private_path(self._root)
        for existing in self._root.rglob("*"):
            if existing.is_file() and not verify_private_path(existing):
                restrict_private_path(existing, backup=True)
        self._maximum_bytes = maximum_bytes
        self._clock = clock
        self.purge_expired()

    def put(self, lineage: FieldMediaLineage, content: bytes) -> None:
        if sha256(content).hexdigest() != lineage.stored_sha256:
            raise ValueError("Field-media content does not match its lineage checksum.")
        target = self._path(lineage.media_id)
        if target.exists():
            if target.read_bytes() != content:
                raise RuntimeError("Field-media identity was reused.")
        else:
            self.purge_expired()
            used = sum(path.stat().st_size for path in self._root.rglob("*.bin"))
            if used + len(content) > self._maximum_bytes:
                raise ValueError("Field-media storage has reached its byte limit.")
            target.parent.mkdir(parents=True, exist_ok=True)
            self._atomic_write(target, content)
            metadata = json.dumps(
                {
                    "schema_version": "field-media-lineage.v1",
                    "media_id": lineage.media_id,
                    "media_type": lineage.media_type,
                    "retention_expires_at": lineage.retention_expires_at.isoformat(),
                },
                separators=(",", ":"),
            ).encode()
            self._atomic_write(self._metadata_path(lineage.media_id), metadata)

    def get(self, media_id: str) -> tuple[str, bytes] | None:
        target = self._path(media_id)
        if not target.is_file():
            return None
        media_type = self._retained_type(media_id)
        if media_type is None:
            self.delete(media_id)
            return None
        content = target.read_bytes()
        expected = media_id.removeprefix("field-media:")
        if sha256(content).hexdigest() != expected:
            return None
        return media_type, content

    def delete(self, media_id: str) -> None:
        target = self._path(media_id)
        if target.is_file():
            target.unlink()
        metadata = self._metadata_path(media_id)
        if metadata.is_file():
            metadata.unlink()

    def purge_expired(self) -> int:
        removed = 0
        for path in self._root.rglob("*.json"):
            # Derive the deletion target from the file, never from its contents.
            if not _DIGEST.fullmatch(path.stem):
                continue
            media_id = f"field-media:{path.stem}"
            if (
                path == self._metadata_path(media_id)
                and self._retained_type(media_id) is None
            ):
                self.delete(media_id)
                removed += 1
        for path in self._root.rglob("*.bin"):
            if not path.with_suffix(".json").is_file():
                path.unlink()
                removed += 1
        return removed

    def reconcile(self, referenced_media_ids: frozenset[str]) -> int:
        removed = self.purge_expired()
        for path in self._root.rglob("*.bin"):
            media_id = f"field-media:{path.stem}"
            if media_id not in referenced_media_ids:
                self.delete(media_id)
                removed += 1
        return removed

    def _path(self, media_id: str) -> Path:
        digest = media_id.removeprefix("field-media:")
        if not _DIGEST.fullmatch(digest):
            raise ValueError("Field-media identity is invalid.")
        return self._root / digest[:2] / f"{digest}.bin"

    def _metadata_path(self, media_id: str) -> Path:
        return self._path(media_id).with_suffix(".json")

    def _retained_type(self, media_id: str) -> str | None:
        try:
            metadata = json.loads(
                self._metadata_path(media_id).read_text(encoding="utf-8")
            )
            if not isinstance(metadata, dict) or (
                metadata.get("schema_version") != "field-media-lineage.v1"
                or metadata.get("media_id") != media_id
                or metadata.get("media_type") not in ("image/jpeg", "image/png")
            ):
                return None
            expires_at = datetime.fromisoformat(metadata["retention_expires_at"])
        except (KeyError, TypeError, ValueError, RecursionError, FileNotFoundError):
            return None
        if expires_at.utcoffset() is None or expires_at <= self._clock():
            return None
        return str(metadata["media_type"])

    @staticmethod
    def _atomic_write(path: Path, content: bytes) -> None:
        atomic_private_write(path, content)
