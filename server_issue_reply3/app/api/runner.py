"""Starting a run from HTTP, without becoming a second way to run the pipeline.

**A triggered run is spawned as ``python scripts/run_pipeline.py``, in a
subprocess.** That looks like the long way round and it is the only correct
one, for reasons that are each a real failure mode:

* ``run_pipeline.py`` already takes the ``flock``. An in-process run would need
  its own copy of that logic, and a second implementation of a
  mutual-exclusion primitive is two processes that each believe they are
  excluding the other. Going through the script means a dashboard-triggered run
  and the cron run contend for exactly one lock.
* A run opens SSH tunnels, calls Groq, and shells out to the Claude CLI. A
  crash in any of those costs one run in a subprocess and the whole dashboard
  in-process.
* The run's operator log, exit code and summary already exist in a shape
  somebody debugs with. Nothing is reinvented here.

**Nothing this module spawns can arm a deployment that is not already armed.**
``--send`` is never passed, in either mode; ``dry-run`` additionally passes
``--no-send``, which forces sending off whatever ``.env`` says. Arming stays an
act performed on the box, by a person, in a file.

**Jobs are in memory and do not survive a restart.** Deliberate: the durable
record of what a run did is the state store and ``data/logs/runs.log``. This is
a progress spinner, and a spinner that needed its own database would be the
wrong trade.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from app.config.masking import redact

logger = logging.getLogger(__name__)

RunMode = Literal["dry-run", "run"]
JobStatus = Literal["running", "succeeded", "failed"]

#: How many finished jobs to remember. A dashboard shows the last handful;
#: beyond that the state store and the operator log are the record.
HISTORY = 50

#: Characters of the child's output kept on the job. Enough for the summary
#: lines and a traceback, bounded so a chatty failure cannot grow the process
#: without limit.
OUTPUT_TAIL = 8000

#: Wall-clock ceiling for a triggered run. The pipeline has no signal-based
#: budget of its own, so this is the only thing that stops a run wedged against
#: an SSH hop from holding the registry's one slot forever. Generous, because a
#: full mailbox with OCR and an LLM call per ticket is genuinely slow.
DEFAULT_TIMEOUT_SECONDS = 1800


class RunJob(BaseModel):
    """One triggered run. Carries no secret: the child's output is redacted."""

    model_config = ConfigDict(extra="forbid")

    id: str
    mode: RunMode
    threads: list[str] = []
    status: JobStatus
    started_at: str
    finished_at: str | None = None
    exit_code: int | None = None
    #: Tail of combined stdout/stderr, redacted. The script prints one outcome
    #: line per thread here, which is what makes a failed job diagnosable
    #: without SSH.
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
        except subprocess.TimeoutExpired as exc:
            # `TimeoutExpired.stdout` is bytes even under `text=True` -- the
            # exception is raised before the decoding step -- so it is decoded
            # by hand rather than concatenated.
            captured = _as_text(exc.stdout) + _as_text(exc.stderr)
            return -1, f"{captured}\n[run exceeded {timeout}s and was killed]"
        return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


class RunRegistry:
    """Starts runs and remembers what happened. One at a time, by construction."""

    def __init__(
        self,
        *,
        env_path: str = ".env",
        cwd: Path | None = None,
        launcher: Launcher | None = None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._env_path = env_path
        self._cwd = cwd or Path.cwd()
        self._launcher = launcher or SubprocessLauncher()
        self._timeout = timeout_seconds
        self._lock = threading.Lock()
        self._jobs: deque[RunJob] = deque(maxlen=HISTORY)
        self._active: str | None = None

    # -- reads -------------------------------------------------------------
    @property
    def busy(self) -> bool:
        """Whether *this process* has a run in flight.

        Not the same question as ``locking.is_locked``, which also sees cron.
        Both are reported, because "the button is disabled because you already
        pressed it" and "the scheduler is working" are different things to tell
        somebody.
        """
        with self._lock:
            return self._active is not None

    def jobs(self) -> list[RunJob]:
        with self._lock:
            return list(reversed(self._jobs))

    def get(self, job_id: str) -> RunJob | None:
        with self._lock:
            return next((job for job in self._jobs if job.id == job_id), None)

    # -- writes ------------------------------------------------------------
    def submit(self, mode: RunMode, *, threads: list[str] | None = None) -> RunJob | None:
        """Start a run in the background. ``None`` when one is already in flight here."""
        job = RunJob(
            id=uuid.uuid4().hex[:12],
            mode=mode,
            threads=list(threads or ()),
            status="running",
            started_at=_now(),
        )
        with self._lock:
            if self._active is not None:
                return None
            self._active = job.id
            self._jobs.append(job)

        thread = threading.Thread(
            target=self._execute, args=(job,), name=f"run-{job.id}", daemon=True
        )
        thread.start()
        return job

    def argv(self, job: RunJob) -> list[str]:
        argv = [sys.executable, "scripts/run_pipeline.py", "--env", self._env_path]
        if job.mode == "dry-run":
            # Forces sending off for this run whatever the configuration says.
            # The opposite flag, `--send`, is deliberately unreachable from
            # HTTP: an API that can arm a deployment is an API that can mail a
            # partner because somebody clicked the wrong button.
            argv.append("--no-send")
            # And no call to the EPS API either: a dry run is for reading
            # decisions, and a button must not be what spends a request.
            argv.append("--no-probe")
        for thread_id in job.threads:
            argv.extend(["--thread", thread_id])
        return argv

    def _execute(self, job: RunJob) -> None:
        argv = self.argv(job)
        logger.info(
            "starting a run triggered over HTTP",
            extra={"event": "api_run_started", "job_id": job.id, "mode": job.mode},
        )
        try:
            exit_code, output = self._launcher.launch(
                argv, cwd=self._cwd, timeout=self._timeout
            )
        except Exception as exc:  # noqa: BLE001 - a failed spawn is a failed job, not a crash
            exit_code, output = -1, f"could not start the run: {exc}"
        finally:
            with self._lock:
                self._active = None

        # Redacted on the way in, not on the way out: the tail is held in
        # memory and served more than once, and a credential in a traceback
        # should never be resident, not merely unserved.
        job.output = redact(output)[-OUTPUT_TAIL:]
        job.exit_code = exit_code
        job.status = "succeeded" if exit_code == 0 else "failed"
        job.finished_at = _now()
        logger.info(
            "a run triggered over HTTP finished",
            extra={
                "event": "api_run_finished",
                "job_id": job.id,
                "mode": job.mode,
                "exit_code": exit_code,
            },
        )


def _as_text(chunk: str | bytes | None) -> str:
    """Decode whatever ``subprocess`` handed back. ``replace`` because this is only read."""
    if chunk is None:
        return ""
    return chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace")


def _now() -> str:
    return datetime.now(UTC).isoformat()
