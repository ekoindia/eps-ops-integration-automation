"""Starting a run from HTTP, without becoming a second way to run the pipeline.

**A triggered run is spawned as ``python -m eko_provision.cli run-once``, in a subprocess.**  That
looks like the long way round and it is the only correct one, for four reasons that are each a real
failure mode:

* ``cli`` already takes the ``flock``.  An in-process run would need its own copy of that logic, and
  a second implementation of a mutual-exclusion primitive is two processes that each believe they
  are excluding the other. Going through the CLI means a dashboard-triggered run and the hourly cron
  contend for exactly one lock.
* ``cli`` enforces ``RUN_TIMEOUT_SECONDS`` with ``SIGALRM``, and **signals only arrive on the main
  thread**. A run started in an API worker thread could not be time-boxed at all, so a browser wedged
  against 3scale would hold the lock until somebody restarted uvicorn.
* Playwright drives a real Chromium. A crash in it takes down the process it lives in; in a
  subprocess that costs one run, in the API process it costs the dashboard.
* The run's log lines, exit code and summary already exist in a shape somebody debugs with. Nothing
  is reinvented here.

What this module owns is therefore only bookkeeping: a job id, whether the process is still going,
its exit code, and the tail of what it printed.

**Jobs are in memory and do not survive a restart.**  Deliberate: the durable record of what a run
did is the state store, the transitions log and ``logs/``. This is a progress spinner, and a
progress spinner that needed its own database would be the wrong trade.
"""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ..config import Config
from ..logging_setup import get_logger
from ..redact import REDACTOR

log = get_logger(__name__)

RunMode = Literal["run-once", "dry-run"]
JobStatus = Literal["running", "succeeded", "failed"]

#: How many finished jobs to remember. A dashboard shows the last handful; beyond that the state
#: store and the log are the record.
HISTORY = 50

#: Characters of the child's output kept on the job. Enough for the CLI's summary lines and a
#: traceback, bounded so a chatty failure cannot grow the process without limit.
OUTPUT_TAIL = 4000


class RunJob(BaseModel):
    """One triggered run. Carries no secret: the child's output is scrubbed before it lands here."""

    model_config = ConfigDict(extra="forbid")

    id: str
    mode: RunMode
    message_id: str | None
    status: JobStatus
    started_at: str
    finished_at: str | None = None
    exit_code: int | None = None
    #: Tail of combined stdout/stderr, scrubbed. ``cli`` prints its per-request outcome lines here,
    #: which is what makes a failed job diagnosable without SSH.
    output: str = ""


class Launcher(Protocol):
    """How a run is actually started. A protocol so tests never spawn a process."""

    def launch(self, argv: list[str], *, cwd: Path, timeout: int) -> tuple[int, str]:
        """Run to completion; return ``(exit_code, combined_output)``."""


class SubprocessLauncher:
    """The real one."""

    def launch(self, argv: list[str], *, cwd: Path, timeout: int) -> tuple[int, str]:
        try:
            completed = subprocess.run(
                argv,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as e:
            # The child has its own SIGALRM budget from RUN_TIMEOUT_SECONDS and should never reach
            # this. Reaching it means the child is wedged somewhere signals do not interrupt, so
            # report it as a distinct failure rather than as an ordinary non-zero exit.
            #
            # `TimeoutExpired.stdout` is bytes even under `text=True` -- the exception is raised
            # before the decoding step -- so it is decoded by hand rather than concatenated.
            captured = _as_text(e.stdout) + _as_text(e.stderr)
            return -1, f"{captured}\n[run exceeded {timeout}s and was killed]"
        return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


class RunRegistry:
    """Starts runs and remembers what happened. One at a time, by construction."""

    def __init__(self, cfg: Config, launcher: Launcher | None = None, cwd: Path | None = None) -> None:
        self._cfg = cfg
        self._launcher = launcher or SubprocessLauncher()
        self._cwd = cwd or Path.cwd()
        self._lock = threading.Lock()
        self._jobs: deque[RunJob] = deque(maxlen=HISTORY)
        self._active: str | None = None

    # -- reads ---------------------------------------------------------------------------------

    @property
    def busy(self) -> bool:
        """Whether *this process* has a run in flight.

        Not the same question as ``runlock.is_run_in_progress``, which also sees cron. Both are
        reported, because "the button is disabled because you already pressed it" and "the button is
        disabled because the scheduler is working" are different things to tell somebody.
        """
        with self._lock:
            return self._active is not None

    def jobs(self) -> list[RunJob]:
        with self._lock:
            return list(reversed(self._jobs))

    def get(self, job_id: str) -> RunJob | None:
        with self._lock:
            return next((j for j in self._jobs if j.id == job_id), None)

    # -- writes --------------------------------------------------------------------------------

    def submit(self, mode: RunMode, *, message_id: str | None = None) -> RunJob | None:
        """Start a run in the background. ``None`` when one is already in flight here."""
        job = RunJob(
            id=uuid.uuid4().hex[:12],
            mode=mode,
            message_id=message_id,
            status="running",
            started_at=_now(),
        )
        with self._lock:
            if self._active is not None:
                return None
            self._active = job.id
            self._jobs.append(job)

        thread = threading.Thread(target=self._execute, args=(job,), name=f"run-{job.id}", daemon=True)
        thread.start()
        return job

    def _argv(self, job: RunJob) -> list[str]:
        argv = [sys.executable, "-m", "eko_provision.cli"]
        if job.mode == "dry-run":
            argv.append("dry-run")
            argv.extend(["--message-id", job.message_id] if job.message_id else ["--latest"])
        else:
            # `run-once`, never `watch`: watch is an unbounded loop that retries even a rejected
            # 3scale login forever, and nothing should be able to start one of those over HTTP.
            argv.append("run-once")
        return argv

    def _execute(self, job: RunJob) -> None:
        argv = self._argv(job)
        log.info(
            "starting a run triggered over HTTP",
            extra={"event": "api_run_started", "job_id": job.id, "mode": job.mode},
        )
        try:
            # A margin over the child's own budget: the child aborts itself at RUN_TIMEOUT_SECONDS,
            # so this only fires if that mechanism failed, and firing early would kill healthy runs.
            timeout = self._cfg.pipeline.run_timeout_seconds + 120
            exit_code, output = self._launcher.launch(argv, cwd=self._cwd, timeout=timeout)
        except Exception as e:
            exit_code, output = -1, f"could not start the run: {e}"
        finally:
            with self._lock:
                self._active = None

        # Scrubbed on the way in, not on the way out: the tail is held in memory and served more
        # than once, and a credential in a traceback should never be resident, not merely unserved.
        job.output = REDACTOR.scrub(output)[-OUTPUT_TAIL:]
        job.exit_code = exit_code
        job.status = "succeeded" if exit_code == 0 else "failed"
        job.finished_at = _now()
        log.info(
            "a run triggered over HTTP finished",
            extra={
                "event": "api_run_finished",
                "job_id": job.id,
                "mode": job.mode,
                "exit_code": exit_code,
            },
        )


def _as_text(chunk: str | bytes | None) -> str:
    """Decode whatever ``subprocess`` handed back. ``replace`` because this is only ever read."""
    if chunk is None:
        return ""
    return chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace")


def _now() -> str:
    return dt.datetime.now(tz=dt.UTC).isoformat()
