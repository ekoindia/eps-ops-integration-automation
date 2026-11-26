"""Single-instance locking.

Regression cover for a wrapper that used `flock(1)`, which does not exist on
macOS -- and whose absence made the cron script report "another run is in
progress" and exit 0. A job that silently does nothing while reporting success
looks healthy for exactly as long as nobody checks.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap

import pytest

from app.pipeline.locking import single_instance


def test_the_lock_is_acquired_and_released(tmp_path):
    lock = tmp_path / "run.lock"
    with single_instance(lock):
        assert lock.exists()
        assert lock.read_text().strip() == str(os.getpid())
    # Released: it can be taken again immediately.
    with single_instance(lock):
        pass


def test_a_second_holder_is_refused_not_queued(tmp_path):
    """Waiting would let two runs re-read the same threads."""
    lock = tmp_path / "run.lock"
    with single_instance(lock):
        script = textwrap.dedent(
            f"""
            import sys
            sys.path.insert(0, {str(tmp_path.parents[0].parents[0])!r})
            sys.path.insert(0, {os.getcwd()!r})
            from app.pipeline.locking import AlreadyRunning, single_instance
            try:
                with single_instance({str(lock)!r}):
                    print("ACQUIRED")
            except AlreadyRunning:
                print("REFUSED")
            """
        )
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=30, check=False
        )
        assert "REFUSED" in result.stdout, result.stderr


def test_the_lock_is_released_when_the_block_raises(tmp_path):
    lock = tmp_path / "run.lock"
    with pytest.raises(ValueError), single_instance(lock):
        raise ValueError("boom")
    with single_instance(lock):
        pass  # still acquirable


def test_a_stale_lock_file_does_not_wedge_future_runs(tmp_path):
    """The kernel releases the lock with the process; the file left behind is inert."""
    lock = tmp_path / "run.lock"
    lock.write_text("999999")
    with single_instance(lock):
        pass


def test_the_lock_directory_is_created_if_absent(tmp_path):
    with single_instance(tmp_path / "nested" / "deeper" / "run.lock"):
        pass
