"""The host wrappers must preserve intentionally stopped services."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[4] / "scripts"


@pytest.mark.parametrize("operation", ["backup", "restore"])
@pytest.mark.parametrize("failure", [False, True])
def test_archive_command_only_resumes_active_writers(tmp_path, operation, failure):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for script in SCRIPTS.glob("*operational*.sh"):
        shutil.copy(script, scripts)
    archive = tmp_path / "data/backups/test.tar.gz"
    archive.parent.mkdir(parents=True)
    archive.touch()
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/bin/sh
echo "$*" >> commands
case "$*" in
    "compose ps "*) printf 'api\\nworker\\n' ;;
    *" run "*) exit "$ARCHIVE_STATUS" ;;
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
            "ARCHIVE_STATUS": "2" if failure else "0",
        },
        check=False,
    )
    assert result.returncode == (2 if failure else 0)
    commands = (tmp_path / "commands").read_text().splitlines()
    assert commands[-1] == "compose start api worker"
    assert any("stop api" in command for command in commands)
    assert any("--writers-paused" in command for command in commands)
