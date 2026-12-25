"""Create, validate, and explicitly restore an operational-state archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

SCHEMA_VERSION = "dm.operational-backup.v4"
V3_SCHEMA_VERSION = "dm.operational-backup.v3"
LEGACY_SCHEMA_VERSION = "dm.operational-backup.v2"
CONFIRMATION = "REPLACE_OPERATIONAL_STATE"
V3_COMPONENTS = {
    "operational_blobs": "files/operational-blobs",
    "event_media": "files/event-media",
    "ground_imagery": "files/ground-imagery",
    "field_reports": "files/field-reports",
    "operator_workspace": "files/operator-workspace",
}
COMPONENTS = {
    **V3_COMPONENTS,
    "application_state": "files/application-state",
    "country_catalog": "files/country-catalog",
}
LEGACY_COMPONENTS = {
    name: path
    for name, path in V3_COMPONENTS.items()
    if name not in {"field_reports", "operator_workspace"}
}
SCHEMAS = {
    SCHEMA_VERSION: COMPONENTS,
    V3_SCHEMA_VERSION: V3_COMPONENTS,
    LEGACY_SCHEMA_VERSION: LEGACY_COMPONENTS,
}
DATABASE_CONTENTS = (
    "incident_watches",
    "normalized_observations",
    "source_snapshots",
    "ground_imagery_metadata",
    "audit_events",
)


class BackupError(RuntimeError):
    """The requested backup operation failed closed."""


def create_backup(
    *,
    backup_path: Path,
    database_url: str | None,
    component_roots: dict[str, Path],
    filesystem_only: bool = False,
    writers_paused: bool = False,
) -> Path:
    """Build one self-describing archive from explicit operational roots."""
    if database_url is None and not filesystem_only:
        raise BackupError(
            "A database URL is required; pass --filesystem-only only for development."
        )
    if database_url is not None and not writers_paused:
        raise BackupError("Database-and-blob backup requires a confirmed writer pause.")
    # Resolve only the parent. An existing final symlink is never a destination.
    backup_path = backup_path.parent.resolve() / backup_path.name
    if backup_path.is_symlink() or backup_path.exists():
        raise BackupError("Backup destination already exists. Choose a new filename.")
    if any(
        backup_path.is_relative_to(root.resolve()) for root in component_roots.values()
    ):
        raise BackupError("Store backups outside the operational component roots.")
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="operational-backup-", dir=backup_path.parent
    ) as temporary:
        staging = Path(temporary)
        files_root = staging / "files"
        files_root.mkdir()
        copied_components: list[str] = []
        for component, relative_target in COMPONENTS.items():
            source = component_roots.get(component)
            if source is None:
                raise BackupError(f"Missing configured root for {component}.")
            target = staging / relative_target
            _copy_tree(source, target, component)
            copied_components.append(component)

        database_mode = "filesystem_only"
        if database_url is not None:
            database_mode = "pg_dump_custom"
            _dump_database(database_url, staging / "database.dump")
        manifest = _build_manifest(
            staging,
            database_mode=database_mode,
            included_components=tuple(copied_components),
        )
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary_archive = staging / "archive.tmp"
        try:
            with tarfile.open(temporary_archive, "w:gz") as archive:
                temporary_archive.chmod(0o600)
                for path in sorted(staging.rglob("*")):
                    if path == temporary_archive:
                        continue
                    archive.add(
                        path, arcname=path.relative_to(staging), recursive=False
                    )
            validate_backup(temporary_archive)
            owner = os.getenv("DM_BACKUP_OWNER_UID")
            if os.getenv("DM_BACKUP_VOLUME_ROOTS") == "1" and owner is not None:
                if (
                    not owner.isascii()
                    or not owner.isdecimal()
                    or len(owner) > 10
                    or int(owner) >= 2**32 - 1
                ):
                    raise BackupError("Invalid host backup owner.")
                # Publish with private permissions already in place. Never chown
                # the final path, which another process could have replaced.
                os.chown(temporary_archive, int(owner), -1, follow_symlinks=False)
            # Staging shares the destination filesystem. Publish atomically
            # without replacing a file created while we were taking the dump.
            try:
                backup_path.hardlink_to(temporary_archive)
            except FileExistsError as error:
                raise BackupError("Backup destination already exists.") from error
        finally:
            temporary_archive.unlink(missing_ok=True)
    return backup_path


def validate_backup(backup_path: Path) -> dict[str, Any]:
    """Validate archive paths, manifest checksums, and required components."""
    return _read_backup(backup_path)


def _read_backup(backup_path: Path, staging: Path | None = None) -> dict[str, Any]:
    """Stage the very bytes we check, without reopening the archive."""
    try:
        with tarfile.open(backup_path, "r:gz") as archive:
            return _validate_archive(archive, staging)
    except (EOFError, OSError, tarfile.TarError) as error:
        raise BackupError(f"Could not read backup archive: {backup_path}") from error


def _validate_archive(archive: tarfile.TarFile, staging: Path | None) -> dict[str, Any]:
    members = _archive_members(archive)
    if staging is not None:
        for entry_info in members.values():
            destination = (staging / entry_info.name).resolve()
            if not destination.is_relative_to(staging.resolve()):
                raise BackupError("Archive path escaped its staging root.")
            if entry_info.isdir():
                destination.mkdir(parents=True, exist_ok=True)
    manifest_member = members.get("manifest.json")
    if manifest_member is None:
        raise BackupError("Backup archive has no manifest.")
    handle = archive.extractfile(manifest_member)
    if handle is None:
        raise BackupError("Backup manifest could not be read.")
    try:
        manifest = json.loads(handle.read().decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise BackupError("Backup manifest is invalid JSON.") from error
    if (
        not isinstance(manifest, dict)
        or not isinstance(version := manifest.get("schema_version"), str)
        or version not in SCHEMAS
    ):
        raise BackupError("Unsupported operational backup schema.")
    if manifest.get("database_mode") not in ("pg_dump_custom", "filesystem_only"):
        raise BackupError("Unsupported database mode.")
    listed: set[str] = set()
    entries = manifest.get("files")
    if not isinstance(entries, list):
        raise BackupError("Backup manifest has no file checksums.")
    for entry in entries:
        if not isinstance(entry, dict):
            raise BackupError("Backup file manifest entry is invalid.")
        name = _required_text(entry, "path")
        if name in listed:
            raise BackupError("Duplicate file in backup manifest.")
        listed.add(name)
        member = members.get(name)
        if member is None or not member.isfile():
            raise BackupError(f"Backup file is missing: {name}")
        byte_count = entry.get("byte_count")
        if not isinstance(byte_count, int) or byte_count < 0:
            raise BackupError(f"Backup byte count is invalid: {name}")
        if member.size != byte_count:
            raise BackupError(f"Backup byte count mismatch: {name}")
        handle = archive.extractfile(member)
        if handle is None:
            raise BackupError(f"Backup file cannot be read: {name}")
        with handle:
            if staging is None:
                digest = _stream_sha256(handle)
            else:
                destination = staging / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("xb") as output:
                    destination.chmod(0o600)
                    digest = _stream_sha256(handle, output)
        if digest != _required_text(entry, "sha256"):
            raise BackupError(f"Backup checksum mismatch: {name}")
    if listed != {name for name, item in members.items() if item.isfile()} - {
        "manifest.json"
    }:
        raise BackupError("Archive files differ from the backup manifest.")
    for prefix in SCHEMAS[version].values():
        if prefix not in members or not members[prefix].isdir():
            raise BackupError(f"Backup component is missing: {prefix}")
    if manifest["database_mode"] == "pg_dump_custom" and "database.dump" not in listed:
        raise BackupError("Missing database dump.")
    return manifest


def restore_backup(
    *,
    backup_path: Path,
    database_url: str | None,
    component_roots: dict[str, Path],
    confirmation: str,
    writers_paused: bool = False,
    allow_legacy_partial_restore: bool = False,
) -> dict[str, Any]:
    """Restore an archive only after explicit replacement confirmation."""
    if confirmation != CONFIRMATION:
        raise BackupError(f"Pass {CONFIRMATION} to authorize replacement.")
    with tempfile.TemporaryDirectory(prefix="operational-restore-") as temporary:
        staging = Path(temporary)
        _validate_restore_paths(component_roots, backup_path, staging)
        manifest = _read_backup(backup_path, staging)
        legacy = manifest["schema_version"] != SCHEMA_VERSION
        if database_url and manifest["database_mode"] == "filesystem_only":
            raise BackupError(
                "Cannot restore filesystem-only data over a database deployment."
            )
        if legacy and not allow_legacy_partial_restore:
            raise BackupError(
                "This archive lacks some current state components; "
                "pass --allow-legacy-partial-restore to restore only included data."
            )
        if manifest.get("database_mode") == "pg_dump_custom" and database_url is None:
            raise BackupError("A database URL is required to restore database state.")
        if manifest.get("database_mode") == "pg_dump_custom" and not writers_paused:
            raise BackupError("Database restore requires a confirmed writer pause.")
        _restore_components(
            staging=staging,
            archive_directory=backup_path.resolve().parent,
            component_roots=component_roots,
            database_url=database_url,
            restore_database=manifest.get("database_mode") == "pg_dump_custom",
            components=SCHEMAS[manifest["schema_version"]],
        )
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("backup", "restore", "validate"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--archive", type=Path, required=True)
        if command != "validate":
            subparser.add_argument(
                "--database-url", default=os.getenv("OPERATIONAL_DATABASE_URL")
            )
            subparser.add_argument("--application-state", type=Path, required=True)
            subparser.add_argument("--country-catalog", type=Path, required=True)
            subparser.add_argument("--operational-blobs", type=Path, required=True)
            subparser.add_argument("--event-media", type=Path, required=True)
            subparser.add_argument("--ground-imagery", type=Path, required=True)
            subparser.add_argument("--field-reports", type=Path, required=True)
            subparser.add_argument("--operator-workspace", type=Path, required=True)
        if command == "backup":
            subparser.add_argument("--filesystem-only", action="store_true")
        if command in {"backup", "restore"}:
            subparser.add_argument("--writers-paused", action="store_true")
        if command == "restore":
            subparser.add_argument("--confirm", required=True)
            subparser.add_argument(
                "--allow-legacy-partial-restore", action="store_true"
            )
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "validate":
            manifest = validate_backup(arguments.archive)
            print(json.dumps(manifest, indent=2, sort_keys=True))
        else:
            roots = {
                "application_state": arguments.application_state,
                "country_catalog": arguments.country_catalog,
                "operational_blobs": arguments.operational_blobs,
                "event_media": arguments.event_media,
                "ground_imagery": arguments.ground_imagery,
                "field_reports": arguments.field_reports,
                "operator_workspace": arguments.operator_workspace,
            }
            if arguments.command == "backup":
                path = create_backup(
                    backup_path=arguments.archive,
                    database_url=arguments.database_url,
                    component_roots=roots,
                    filesystem_only=arguments.filesystem_only,
                    writers_paused=arguments.writers_paused,
                )
                print(f"Operational backup written to {path}")
            else:
                restore_backup(
                    backup_path=arguments.archive,
                    database_url=arguments.database_url,
                    component_roots=roots,
                    confirmation=arguments.confirm,
                    writers_paused=arguments.writers_paused,
                    allow_legacy_partial_restore=arguments.allow_legacy_partial_restore,
                )
                print(f"Operational state restored from {arguments.archive}")
    except (
        BackupError,
        OSError,
        subprocess.SubprocessError,
        tarfile.TarError,
    ) as error:
        print(f"Operational backup failed closed: {error}")
        return 2
    return 0


def _build_manifest(
    staging: Path, *, database_mode: str, included_components: tuple[str, ...]
) -> dict[str, Any]:
    files = []
    for path in sorted(staging.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(staging).as_posix()
        files.append(
            {
                "path": relative,
                "byte_count": path.stat().st_size,
                "sha256": _file_sha256(path),
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "database_mode": database_mode,
        "database_contents": list(DATABASE_CONTENTS),
        "included_components": list(included_components),
        "files": files,
    }


def _copy_tree(source: Path, target: Path, component: str) -> None:
    source = source.resolve()
    if not source.is_dir():
        raise BackupError(f"Configured {component} root is not a directory: {source}")
    symlinks = [path for path in source.rglob("*") if path.is_symlink()]
    if symlinks:
        raise BackupError(
            f"Configured {component} root contains a symbolic link: {symlinks[0]}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, symlinks=False)


def _dump_database(database_url: str, target: Path) -> None:
    completed = subprocess.run(
        ["pg_dump", "--format=custom", "--file", str(target), "--dbname", database_url],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise BackupError("pg_dump could not create the operational database dump.")


def _restore_database(database_url: str, dump_path: Path) -> None:
    completed = subprocess.run(
        [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--exit-on-error",
            "--single-transaction",
            "--dbname",
            database_url,
            str(dump_path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise BackupError("pg_restore could not replace the operational database.")


def _restore_components(
    *,
    staging: Path,
    archive_directory: Path,
    component_roots: dict[str, Path],
    database_url: str | None,
    restore_database: bool,
    components: dict[str, str],
) -> None:
    prepared: list[tuple[Path, Path, Path]] = []
    swapped: list[tuple[Path, Path, tuple[int, int] | None]] = []
    compose_volumes = os.getenv("DM_BACKUP_VOLUME_ROOTS") == "1"
    keep: set[Path] = set()
    recovery = None
    if compose_volumes:
        # Compose removes the tool container on exit. Place rollback data on
        # the backup bind mount so a failed recovery survives the container.
        recovery = archive_directory / f".operational-restore-{uuid4().hex}"
        recovery.mkdir(mode=0o700)
    try:
        for component, relative_source in components.items():
            source = staging / relative_source
            target = component_roots.get(component)
            if target is None:
                raise BackupError(f"Missing configured root for {component}.")
            target = target.resolve(strict=False)
            if not source.is_dir():
                raise BackupError(f"Restored component is missing: {source}")
            target.parent.mkdir(parents=True, exist_ok=True)
            candidate = target.parent / f".{target.name}.restore-{uuid4().hex}"
            backup = (
                recovery / component
                if recovery
                else target.parent / f".{target.name}.previous-{uuid4().hex}"
            )
            prepared.append((target, candidate, backup))
            shutil.copytree(source, candidate, symlinks=False)

        for target, candidate, backup in prepared:
            if compose_volumes or os.path.ismount(target):
                original = target.stat()
                owner = (original.st_uid, original.st_gid)
                shutil.copytree(target, backup, symlinks=False)
                swapped.append((target, backup, owner))
                # A recovery host can mount empty volumes before the API image
                # initializes them. Use the runtime identity in apps/api/Dockerfile.
                _replace_directory_contents(
                    target, candidate, (10001, 10001) if compose_volumes else owner
                )
            else:
                if target.exists():
                    target.replace(backup)
                swapped.append((target, backup, None))
                candidate.replace(target)

        if restore_database:
            assert database_url is not None
            _restore_database(database_url, staging / "database.dump")
    except Exception as error:
        for target, backup, previous_owner in reversed(swapped):
            try:
                if previous_owner is not None:
                    _replace_directory_contents(target, backup, previous_owner)
                else:
                    if target.exists():
                        shutil.rmtree(target)
                    if backup.exists():
                        backup.replace(target)
            except OSError:
                keep.add(backup)
        if keep:
            paths = ", ".join(str(path) for path in sorted(keep))
            raise BackupError(
                "Operational rollback incomplete. Keep writers stopped. "
                f"Inspect {paths}"
            ) from error
        raise
    finally:
        for _, candidate, backup in prepared:
            if candidate.exists():
                shutil.rmtree(candidate)
            if backup not in keep and backup.exists():
                shutil.rmtree(backup)
        if recovery and not keep:
            recovery.rmdir()


def _replace_directory_contents(
    target: Path, source: Path, owner: tuple[int, int]
) -> None:
    for child in target.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(source, target, symlinks=False, dirs_exist_ok=True)
    if sys.platform != "win32":
        os.chown(target, *owner, follow_symlinks=False)
        for child in target.rglob("*"):
            os.chown(child, *owner, follow_symlinks=False)


def _validate_restore_paths(
    roots: dict[str, Path], archive: Path, staging: Path
) -> None:
    # Check even omitted legacy components. Restoring a parent would otherwise
    # silently replace data that the partial archive does not contain.
    protected = (archive.absolute(), archive.resolve(), staging.resolve())
    seen: list[Path] = []
    for path in roots.values():
        if path.is_symlink():
            raise BackupError(f"Restore target cannot be a symbolic link: {path}")
        target = path.resolve()
        if (
            target == target.parent
            or Path.home().resolve().is_relative_to(target)
            or Path.cwd().is_relative_to(target)
        ):
            raise BackupError(f"Restore target is too broad: {target}")
        if target.exists() and not target.is_dir():
            raise BackupError(f"Restore target is not a directory: {target}")
        if any(item.is_relative_to(target) for item in protected) or any(
            other.is_relative_to(target) or target.is_relative_to(other)
            for other in seen
        ):
            raise BackupError(f"Restore paths overlap: {target}")
        seen.append(target)


def _validate_members(members: dict[str, tarfile.TarInfo]) -> None:
    for name, member in members.items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise BackupError(f"Backup archive path is unsafe: {name}")
        if not (member.isdir() or member.isfile()):
            raise BackupError(f"Backup archive contains a non-regular member: {name}")


def _archive_members(archive: tarfile.TarFile) -> dict[str, tarfile.TarInfo]:
    members = archive.getmembers()
    for member in members:
        _validate_members({member.name: member})
    indexed = {member.name: member for member in members}
    if len(indexed) != len(members):
        raise BackupError("Duplicate archive member.")
    return indexed


def _file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return _stream_sha256(handle)


def _stream_sha256(handle: Any, output: Any = None) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: handle.read(1024 * 1024), b""):
        if output is not None:
            output.write(block)
        digest.update(block)
    return "sha256:" + digest.hexdigest()


def _required_text(value: dict[str, Any], key: str) -> str:
    item = value.get(key)
    if not isinstance(item, str) or not item.strip():
        raise BackupError(f"Backup manifest field {key} is invalid.")
    return item


if __name__ == "__main__":
    raise SystemExit(main())
