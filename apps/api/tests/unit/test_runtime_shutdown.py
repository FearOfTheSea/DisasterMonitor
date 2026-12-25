"""Exercise the production scheduler signal path outside pytest's process."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "posix", reason="Compose sends SIGTERM on Linux")
def test_scheduler_exits_idle_wait_on_sigterm(tmp_path: Path) -> None:
    program = """
import asyncio
import signal
import sys
from disaster_monitor.infrastructure.operations import runtime

class Scheduler:
    def __init__(self, *args):
        pass

    async def enqueue_due(self, **kwargs):
        print("enqueue", flush=True)

class LastScheduler(Scheduler):
    async def enqueue_due(self, **kwargs):
        asyncio.get_running_loop().call_later(0.05, signal.raise_signal, signal.SIGTERM)

runtime._postgres = lambda settings: None
runtime.build_breaking_news_feeds = lambda *args: ()
runtime.IncidentWatchScheduler = runtime.NewsFeedScheduler = Scheduler
runtime.WorldwideIncidentProjectionScheduler = LastScheduler
sys.argv = ["runtime", "scheduler"]
runtime.run()
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines().count("enqueue") == 2
