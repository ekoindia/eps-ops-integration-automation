"""The run lock, and the one honest way to ask whether a run is happening.

``cli`` has held an exclusive ``flock`` around every run since the cron went hourly, so that a
manual ``run-once`` over SSH cannot land on top of the scheduled one. The name and the path lived
inside ``cli.py`` while it was the only thing that needed them; the HTTP API needs them too --
a dashboard has to be able to grey out its own run button while cron is working -- so they live
here, and ``cli`` imports them.

``is_run_in_progress`` answers by **trying to take the lock and immediately dropping it**. There is
no way to ask the kernel "is this locked" without attempting it, and no pidfile to go stale. The
answer is a snapshot: a run can start the microsecond after it is read. That is fine for a status
panel and is exactly why the API does not use it as a guard -- the real protection is that a
triggered run goes through ``cli run-once``, which takes the lock properly and exits if it cannot.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

#: Name of the in-process run lock, kept beside the state store it protects.
RUN_LOCK_NAME: Final = ".run.lock"


def run_lock_path(state_db_path: Path) -> Path:
    return Path(state_db_path).parent / RUN_LOCK_NAME


def is_run_in_progress(state_db_path: Path) -> bool:
    """True when something already holds the run lock -- cron, a shell, or the API.

    False also when the lock file does not exist yet, which is the state of a box that has never
    run. Never raises: this feeds a status panel, and a status panel that 500s because a directory
    is missing is worse than one that says "idle".
    """
    import fcntl

    path = run_lock_path(state_db_path)
    if not path.parent.exists():
        return False
    try:
        handle = path.open("a")
    except OSError:
        return False
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        handle.close()


@contextmanager
def hold_run_lock(state_db_path: Path) -> Iterator[bool]:
    """Hold the run lock, exclusive and non-blocking, for the body.  Yields False if it is taken.

    The one implementation of *taking* the lock, shared by ``cli`` and the legacy in-process
    ``POST /run``. That route ran the pipeline with no lock at all, so a press landing during the
    cron could process the same approval twice at once -- two runs each believing the listing
    search had excluded the other. Two spellings of this would be two processes that think they
    exclude each other and do not, which is why it lives here rather than being copied.

    ``flock`` rather than a pidfile: the kernel releases it when the process dies, so there is no
    stale-lock recovery path to get wrong.
    """
    import fcntl

    path = run_lock_path(state_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        handle.close()


# -- the heartbeat ---------------------------------------------------------------------------------
#
# "When did anything last move?" and "when did the cron last run?" are different questions, and the
# dashboard only had the first. ``last_activity_at`` is the newest stage transition, so on a quiet
# day -- six runs between 17:30 and 19:00 IST on 2026-09-23, none of them finding work -- it read
# "17:30, 1 hour ago" and judged the cron by it. A run that finds nothing writes no transition, which
# is exactly the run that most needs to be seen. So every run leaves this file behind, whatever it
# found. A file rather than a table: the provisioning store is read by reply3 at a pinned schema
# version, and a liveness stamp is not worth a migration on the credentials database.

HEARTBEAT_NAME: Final = "last_run.json"


def heartbeat_path(state_db_path: Path) -> Path:
    return Path(state_db_path).parent / HEARTBEAT_NAME


def write_heartbeat(state_db_path: Path, *, finished_at: str, ok: bool) -> None:
    """Record that a run finished, and whether it finished cleanly.

    Never raises: a run that did its work and then failed to stamp a file must not be reported as a
    failed run. Written to a temporary file and renamed, so a reader never sees half of one.
    """
    import json
    import os

    path = heartbeat_path(state_db_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"finished_at": finished_at, "ok": ok}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return


def read_heartbeat(state_db_path: Path) -> tuple[str | None, bool | None]:
    """``(finished_at, ok)`` of the last run, or ``(None, None)`` when there is no readable one."""
    import json

    try:
        data = json.loads(heartbeat_path(state_db_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    finished_at = data.get("finished_at")
    ok = data.get("ok")
    return (
        finished_at if isinstance(finished_at, str) else None,
        ok if isinstance(ok, bool) else None,
    )
