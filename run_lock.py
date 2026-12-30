"""
One run at a time on this device, whoever starts it.

Runs share the hardware and the files in /tmp (see settings.py), so a second one,
even a dry run in a terminal, would disturb the first. The runner holds this
lock for the whole run. medusa-server looks at it before starting a run, and its
updater holds it while it changes the code.

The lock belongs to the process: Linux releases it when the process ends,
however it ends. The file itself means nothing and is never deleted.

A copy of MEDUSA/src/medusa_runner/run_lock.py; keep the two in sync.
"""

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class RunLocked(Exception):
    """Another run, or an update, holds the lock."""


@contextmanager
def run_lock(path: Path) -> Iterator[None]:
    """Hold the lock, or raise RunLocked at once if something else does."""
    try:
        # Read-only, so that it also works on a file another user created.
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        fd = os.open(path, os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunLocked(
                "another run is in progress on this device, or an update is being installed"
            ) from None
        yield
    finally:
        os.close(fd)
