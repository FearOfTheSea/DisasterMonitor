import importlib.util
import tarfile
from pathlib import Path

import pytest

_BACKUP_SCRIPT = Path(__file__).parents[4] / "scripts" / "operational_backup.py"
_BACKUP_SPEC = importlib.util.spec_from_file_location(
    "operational_backup_script", _BACKUP_SCRIPT
)
assert _BACKUP_SPEC is not None and _BACKUP_SPEC.loader is not None
_BACKUP_MODULE = importlib.util.module_from_spec(_BACKUP_SPEC)
_BACKUP_SPEC.loader.exec_module(_BACKUP_MODULE)
BackupError = _BACKUP_MODULE.BackupError
create_backup = _BACKUP_MODULE.create_backup
restore_backup = _BACKUP_MODULE.restore_backup
validate_backup = _BACKUP_MODULE.validate_backup


def _roots(tmp_path: Path) -> dict[str, Path]:
    roots = {
        "application_state": tmp_path / "state",
        "country_catalog": tmp_path / "catalog",
        "operational_blobs": tmp_path / "blobs",
        "event_media": tmp_path / "media",
        "ground_imagery": tmp_path / "ground",
        "field_reports": tmp_path / "field-reports",
        "operator_workspace": tmp_path / "operator-workspace",
    }
    for component, root in roots.items():
        root.mkdir(parents=True)
        (root / f"{component}.json").write_text(component, encoding="utf-8")
    return roots


def test_backup_validate_and_restore_round_trip_filesystem_components(
    tmp_path: Path,
) -> None:
    roots = _roots(tmp_path / "source")
    archive = tmp_path / "backup.tar.gz"

    create_backup(
        backup_path=archive,
        database_url=None,
        component_roots=roots,
        filesystem_only=True,
    )
    manifest = validate_backup(archive)
    assert manifest["schema_version"] == "dm.operational-backup.v4"
    assert set(manifest["included_components"]) == set(roots)
    assert manifest["database_contents"]
    assert manifest["database_mode"] == "filesystem_only"

    restored = _roots(tmp_path / "restored")
    for root in restored.values():
        next(root.iterdir()).write_text("old", encoding="utf-8")
    restore_backup(
        backup_path=archive,
        database_url=None,
        component_roots=restored,
        confirmation="REPLACE_OPERATIONAL_STATE",
    )
    for component, root in restored.items():
        assert next(root.iterdir()).read_text(encoding="utf-8") == component


def test_restore_requires_explicit_replacement_confirmation(tmp_path: Path) -> None:
    roots = _roots(tmp_path / "source")
    archive = tmp_path / "backup.tar.gz"
    create_backup(
        backup_path=archive,
        database_url=None,
        component_roots=roots,
        filesystem_only=True,
    )

    with pytest.raises(BackupError, match="REPLACE_OPERATIONAL_STATE"):
        restore_backup(
            backup_path=archive,
            database_url=None,
            component_roots=_roots(tmp_path / "restored"),
            confirmation="no",
        )


def test_legacy_archive_requires_explicit_partial_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roots = _roots(tmp_path / "source")
    archive = tmp_path / "legacy.tar.gz"
    with monkeypatch.context() as patch:
        patch.setattr(_BACKUP_MODULE, "SCHEMA_VERSION", "dm.operational-backup.v2")
        patch.setattr(_BACKUP_MODULE, "COMPONENTS", _BACKUP_MODULE.LEGACY_COMPONENTS)
        create_backup(
            backup_path=archive,
            database_url=None,
            component_roots=roots,
            filesystem_only=True,
        )
    assert validate_backup(archive)["schema_version"] == "dm.operational-backup.v2"
    restored = _roots(tmp_path / "restored")
    with pytest.raises(BackupError, match="allow-legacy-partial-restore"):
        restore_backup(
            backup_path=archive,
            database_url=None,
            component_roots=restored,
            confirmation="REPLACE_OPERATIONAL_STATE",
        )
    restore_backup(
        backup_path=archive,
        database_url=None,
        component_roots=restored,
        confirmation="REPLACE_OPERATIONAL_STATE",
        allow_legacy_partial_restore=True,
    )
    assert (restored["field_reports"] / "field_reports.json").read_text() == (
        "field_reports"
    )


@pytest.mark.parametrize("mounted", [False, True])
def test_database_restore_failure_rolls_back_filesystem_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mounted: bool
) -> None:
    source = _roots(tmp_path / "source")
    archive = tmp_path / "backup.tar.gz"
    monkeypatch.setattr(
        _BACKUP_MODULE,
        "_dump_database",
        lambda database_url, target: target.write_bytes(b"fixture-dump"),
    )
    create_backup(
        backup_path=archive,
        database_url="postgresql://fixture",
        component_roots=source,
        writers_paused=True,
    )
    restored = _roots(tmp_path / "restored")
    for root in restored.values():
        next(root.iterdir()).write_text("original", encoding="utf-8")

    owners = {}
    if mounted:

        def assign(path, uid, gid, *, follow_symlinks):
            owners[path] = (uid, gid)

        monkeypatch.setenv("DM_BACKUP_VOLUME_ROOTS", "1")
        monkeypatch.setattr(_BACKUP_MODULE.os, "chown", assign)

    def fail_restore(database_url: str, dump_path: Path) -> None:
        raise BackupError("fixture database restore failed")

    monkeypatch.setattr(_BACKUP_MODULE, "_restore_database", fail_restore)
    with pytest.raises(BackupError, match="database restore failed"):
        restore_backup(
            backup_path=archive,
            database_url="postgresql://fixture",
            component_roots=restored,
            confirmation="REPLACE_OPERATIONAL_STATE",
            writers_paused=True,
        )

    if mounted:
        for root in restored.values():
            assert owners[root] == (root.stat().st_uid, root.stat().st_gid)
    assert all(
        next(root.iterdir()).read_text(encoding="utf-8") == "original"
        for root in restored.values()
    )


def test_unsafe_duplicate_archive_member_is_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "duplicate.tar.gz"
    with tarfile.open(archive, "w:gz") as output:
        output.addfile(tarfile.TarInfo("manifest.json"))
        member = tarfile.TarInfo("manifest.json")
        member.type = tarfile.SYMTYPE
        member.linkname = "/etc/passwd"
        output.addfile(member)

    with pytest.raises(BackupError, match="non-regular member"):
        validate_backup(archive)


def test_mounted_restore_replaces_contents_without_renaming_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _roots(tmp_path / "source")
    archive = tmp_path / "backup.tar.gz"
    create_backup(
        backup_path=archive,
        database_url=None,
        component_roots=source,
        filesystem_only=True,
    )
    restored = _roots(tmp_path / "restored")
    field_root = restored["field_reports"]
    (field_root / "field_reports.json").write_text("changed", encoding="utf-8")
    original_ismount = _BACKUP_MODULE.os.path.ismount
    monkeypatch.setattr(
        _BACKUP_MODULE.os.path,
        "ismount",
        lambda path: path == field_root or original_ismount(path),
    )

    restore_backup(
        backup_path=archive,
        database_url=None,
        component_roots=restored,
        confirmation="REPLACE_OPERATIONAL_STATE",
    )

    assert field_root.is_dir()
    assert (field_root / "field_reports.json").read_text() == "field_reports"
    assert (field_root / "field_reports.json").stat().st_uid == field_root.stat().st_uid


def test_unlisted_archive_files_are_rejected(tmp_path: Path) -> None:
    roots = _roots(tmp_path / "source")
    archive = create_backup(
        backup_path=tmp_path / "backup.tar.gz",
        database_url=None,
        component_roots=roots,
        filesystem_only=True,
    )
    altered = tmp_path / "altered.tar.gz"
    with tarfile.open(archive) as source, tarfile.open(altered, "w:gz") as target:
        for member in source:
            target.addfile(
                member, source.extractfile(member) if member.isfile() else None
            )
        target.addfile(tarfile.TarInfo("files/ground-imagery/extra"))
    with pytest.raises(BackupError, match="manifest"):
        validate_backup(altered)


def test_filesystem_archive_cannot_replace_database_backed_state(
    tmp_path: Path,
) -> None:
    archive = create_backup(
        backup_path=tmp_path / "backup.tar.gz",
        database_url=None,
        component_roots=_roots(tmp_path / "source"),
        filesystem_only=True,
    )
    with pytest.raises(BackupError, match="filesystem-only"):
        restore_backup(
            backup_path=archive,
            database_url="postgresql://fixture",
            component_roots=_roots(tmp_path / "target"),
            writers_paused=True,
            confirmation="REPLACE_OPERATIONAL_STATE",
        )


@pytest.mark.parametrize("destination", ["existing", "alias", "concurrent"])
def test_backup_never_overwrites_existing_data(tmp_path, monkeypatch, destination):
    roots = _roots(tmp_path / "source")
    archive = tmp_path / "backup.tar.gz"
    original = tmp_path / "original" if destination == "alias" else archive
    if destination == "concurrent":

        def publish_first(path):
            manifest = validate_backup(path)
            original.write_bytes(b"previous")
            return manifest

        monkeypatch.setattr(_BACKUP_MODULE, "validate_backup", publish_first)
    else:
        original.write_bytes(b"previous")
        if destination == "alias":
            archive.symlink_to(original)

    with pytest.raises(BackupError, match="already exists"):
        create_backup(
            backup_path=archive,
            database_url=None,
            component_roots=roots,
            filesystem_only=True,
        )
    assert original.read_bytes() == b"previous"
    assert archive.is_symlink() == (destination == "alias")


def test_backup_cannot_stage_inside_a_component(tmp_path):
    roots = _roots(tmp_path / "source")
    archive = roots["ground_imagery"] / "nested" / "backup.tar.gz"
    with pytest.raises(BackupError, match="outside"):
        create_backup(
            backup_path=archive,
            database_url=None,
            component_roots=roots,
            filesystem_only=True,
        )
    assert not archive.parent.exists()


def test_compose_restore_assigns_fresh_volume_roots_and_files_to_api_user(
    tmp_path, monkeypatch
):
    archive = create_backup(
        backup_path=tmp_path / "backup.tar.gz",
        database_url=None,
        component_roots=_roots(tmp_path / "source"),
        filesystem_only=True,
    )
    restored = {name: tmp_path / name for name in _BACKUP_MODULE.COMPONENTS}
    for root in restored.values():
        root.mkdir()
    owners = {}

    def assign(path, uid, gid, *, follow_symlinks):
        assert not follow_symlinks
        owners[path] = (uid, gid)

    monkeypatch.setenv("DM_BACKUP_VOLUME_ROOTS", "1")
    monkeypatch.setattr(_BACKUP_MODULE.os, "chown", assign)
    restore_backup(
        backup_path=archive,
        database_url=None,
        component_roots=restored,
        confirmation="REPLACE_OPERATIONAL_STATE",
    )
    for component, root in restored.items():
        assert owners.get(root) == (10001, 10001)
        assert owners[root / f"{component}.json"] == (10001, 10001)


@pytest.mark.parametrize("conflict", ["duplicate", "nested", "archive", "alias"])
def test_restore_rejects_overlapping_paths_before_writing(tmp_path, conflict):
    restored = _roots(tmp_path / "restored")
    ground = restored["ground_imagery"]
    (ground / "original").write_bytes(b"retain")
    archive = (ground if conflict == "archive" else tmp_path) / "backup.tar.gz"
    create_backup(
        backup_path=archive,
        database_url=None,
        component_roots=_roots(tmp_path / "source"),
        filesystem_only=True,
    )
    if conflict == "duplicate":
        restored["event_media"] = ground
    elif conflict == "nested":
        restored["event_media"] = ground / "nested"
    elif conflict == "alias":
        alias = tmp_path / "alias"
        alias.symlink_to(ground, target_is_directory=True)
        restored["event_media"] = alias / "nested"

    with pytest.raises(BackupError, match="overlap"):
        restore_backup(
            backup_path=archive,
            database_url=None,
            component_roots=restored,
            confirmation="REPLACE_OPERATIONAL_STATE",
        )
    assert (ground / "original").read_bytes() == b"retain"
    assert archive.is_file()
    assert not (ground / "nested").exists()


def test_failed_volume_rollback_preserves_original_and_recovers_other_volumes(
    tmp_path, monkeypatch
):
    archive = tmp_path / "backups" / "backup.tar.gz"
    source = _roots(tmp_path / "source")
    restored = _roots(tmp_path / "restored")
    for root in restored.values():
        (root / "original").write_bytes(b"old")
    monkeypatch.setattr(
        _BACKUP_MODULE,
        "_dump_database",
        lambda url, path: path.write_bytes(b"fixture"),
    )
    create_backup(
        backup_path=archive,
        component_roots=source,
        database_url="postgresql://fixture",
        writers_paused=True,
    )

    def fail_database(*args):
        raise BackupError("fixture database error")

    replace = _BACKUP_MODULE._replace_directory_contents

    def fail_one(target, candidate, owner):
        if target == restored["country_catalog"] and (candidate / "original").exists():
            raise OSError("fixture rollback error")
        replace(target, candidate, owner)

    monkeypatch.setenv("DM_BACKUP_VOLUME_ROOTS", "1")
    monkeypatch.setattr(_BACKUP_MODULE.os, "chown", lambda *args, **kwargs: None)
    monkeypatch.setattr(_BACKUP_MODULE, "_restore_database", fail_database)
    monkeypatch.setattr(_BACKUP_MODULE, "_replace_directory_contents", fail_one)
    with pytest.raises(BackupError, match="rollback incomplete"):
        restore_backup(
            backup_path=archive,
            component_roots=restored,
            database_url="postgresql://fixture",
            writers_paused=True,
            confirmation="REPLACE_OPERATIONAL_STATE",
        )
    for name, root in restored.items():
        if name != "country_catalog":
            assert (root / "original").read_bytes() == b"old"
    (recovery,) = archive.parent.glob(".operational-restore-*")
    assert (recovery / "country_catalog" / "original").read_bytes() == b"old"
    assert recovery.stat().st_mode & 0o777 == 0o700


def test_restore_uses_only_the_validated_archive(tmp_path, monkeypatch):
    roots = _roots(tmp_path / "source")
    archive = create_backup(
        backup_path=tmp_path / "backup.tar.gz",
        component_roots=roots,
        database_url=None,
        filesystem_only=True,
    )
    (roots["ground_imagery"] / "ground_imagery.json").write_text("different")
    other = create_backup(
        backup_path=tmp_path / "other.tar.gz",
        component_roots=roots,
        database_url=None,
        filesystem_only=True,
    )
    original_open = tarfile.open
    opened = False

    def open_archive(path, *args, **kwargs):
        nonlocal opened
        if path == archive:
            if opened:
                return original_open(other, *args, **kwargs)
            opened = True
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(tarfile, "open", open_archive)
    restored = _roots(tmp_path / "restored")
    restore_backup(
        backup_path=archive,
        database_url=None,
        component_roots=restored,
        confirmation="REPLACE_OPERATIONAL_STATE",
    )
    assert (
        restored["ground_imagery"] / "ground_imagery.json"
    ).read_text() == "ground_imagery"


def test_truncated_archive_returns_controlled_validation_error(tmp_path):
    archive = create_backup(
        backup_path=tmp_path / "backup.tar.gz",
        component_roots=_roots(tmp_path / "source"),
        database_url=None,
        filesystem_only=True,
    )
    content = archive.read_bytes()
    archive.write_bytes(content[: len(content) // 2])
    with pytest.raises(BackupError):
        validate_backup(archive)


def test_compose_archive_is_private_and_owned_by_the_host_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "operator.tar.gz"
    owners: list[tuple[int, int]] = []

    def assign(path: Path, uid: int, gid: int, *, follow_symlinks: bool) -> None:
        assert not follow_symlinks
        assert not archive.exists()
        assert path.stat().st_mode & 0o777 == 0o600
        owners.append((uid, gid))

    monkeypatch.setenv("DM_BACKUP_VOLUME_ROOTS", "1")
    monkeypatch.setenv("DM_BACKUP_OWNER_UID", "1025")
    monkeypatch.setattr(_BACKUP_MODULE.os, "chown", assign, raising=False)
    create_backup(
        backup_path=archive,
        database_url=None,
        component_roots=_roots(tmp_path / "source"),
        filesystem_only=True,
    )
    assert owners == [(1025, -1)]
    assert archive.stat().st_mode & 0o777 == 0o600
