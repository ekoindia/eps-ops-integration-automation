"""Single-instance locking.

Kept in Python rather than the shell wrapper deliberately. The first version of
that wrapper used ``flock``, which does not exist on macOS -- and its absence
made the script report "another run is still in progress" and exit 0. A cron job
that silently does nothing while reporting success is the worst outcome
available: it looks healthy for as long as nobody checks.

``fcntl.flock`` is in the standard library on both macOS and Linux, the lock is
released by the kernel if the process dies, and a stale lock file cannot wedge
future runs.
"""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path


class AlreadyRunning(RuntimeError):
    """Another run holds the lock."""


@contextmanager
def single_instance(path: Path | str):
    """Hold an exclusive lock for the duration of the block.

    Raises :class:`AlreadyRunning` rather than waiting: an overlapping run would
    re-read the same threads while the first is still deciding whether it has
    already drafted them.
    """
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise AlreadyRunning(f"another run holds {lock_path}") from exc
        os.ftruncate(handle, 0)
        os.write(handle, str(os.getpid()).encode())
        yield
    finally:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            os.close(handle)


def is_locked(path: Path | str) -> bool:
    """Whether some other process is holding the run lock right now.

    Takes the lock non-blockingly and drops it again, which is the only honest
    way to ask: a PID file can be read, but a PID file left by a killed process
    says "running" forever, and that is exactly the failure this module was
    written to avoid.

    Only ever asked by the operator API, to say *why* a button is disabled --
    "the scheduled run is working" and "your own run is still going" are
    different things to tell somebody. It is never consulted by a decision: a
    run takes the real lock through :func:`single_instance`, and answering here
    is a report, not a reservation.
    """
    lock_path = Path(path)
    if not lock_path.exists():
        # Deliberately does not create it. This is a read, and a read that
        # leaves a file behind in `data/` is a write.
        return False
    handle = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False
    finally:
        os.close(handle)
