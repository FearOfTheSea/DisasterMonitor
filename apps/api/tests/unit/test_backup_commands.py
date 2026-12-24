"""The host wrappers must preserve intentionally stopped services."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[4] / "scripts"


@pytest.mark.parametrize(
    "operation,failure",
    [
        ("backup", False),
        ("backup", True),
        ("restore", False),
        ("restore", True),
        ("restore", "incomplete"),
    ],
)
def test_archive_command_only_resumes_active_writers(tmp_path, operation, failure):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for script in SCRIPTS.glob("*operational*.sh"):
        shutil.copy(script, scripts)
    archive = tmp_path / "data/backups/test.tar.gz"
    archive.parent.mkdir(parents=True)
    if operation == "restore":
        archive.touch()
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/bin/sh
echo "$*" >> commands
case "$*" in
    "compose ps "*) printf 'api\\nworker\\n' ;;
    *" run "*)
      if [ "$LEAVE_RECOVERY" = "yes" ]; then
        mkdir data/backups/.operational-restore-test
      fi
      exit "$ARCHIVE_STATUS" ;;
esac
"""
    )
    docker.chmod(0o700)
    command = ["sh", str(scripts / f"{operation}_operational.sh"), archive.name]
    if operation == "restore":
        command.append("REPLACE_OPERATIONAL_STATE")
    result = subprocess.run(
        command,
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "LEAVE_RECOVERY": "yes" if failure == "incomplete" else "no",
            "ARCHIVE_STATUS": "2" if failure else "0",
        },
        check=False,
    )
    assert result.returncode == (2 if failure else 0)
    commands = (tmp_path / "commands").read_text().splitlines()
    if failure == "incomplete":
        assert not any("compose start" in command for command in commands)
    else:
        assert commands[-1] == "compose start api worker"
    assert any("stop api" in command for command in commands)
    assert any("--writers-paused" in command for command in commands)


@pytest.mark.parametrize(
    "operation,case",
    [
        ("backup", "existing"),
        ("backup", "elsewhere"),
        ("restore", "elsewhere"),
        ("restore", "symlink"),
    ],
)
def test_ambiguous_archive_paths_never_stop_writers(tmp_path, operation, case):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for script in SCRIPTS.glob("*operational*.sh"):
        shutil.copy(script, scripts)
    archive = tmp_path / "data/backups/test.tar.gz"
    archive.parent.mkdir(parents=True)
    other = tmp_path / archive.name
    other.write_bytes(b"different")
    if case == "symlink":
        archive.symlink_to(other)
    elif case == "existing" or operation == "restore":
        archive.write_bytes(b"existing")
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\necho invoked >> commands\n")
    docker.chmod(0o700)
    argument = str(other) if case == "elsewhere" else archive.name
    command = ["sh", str(scripts / f"{operation}_operational.sh"), argument]
    if operation == "restore":
        command.append("REPLACE_OPERATIONAL_STATE")
    result = subprocess.run(command, env={"PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert result.returncode == 2
    assert not (tmp_path / "commands").exists()
