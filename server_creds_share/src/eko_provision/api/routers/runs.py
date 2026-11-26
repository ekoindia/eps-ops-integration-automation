"""``/runs`` -- starting a poll cycle from the dashboard, and watching it.

**This is the most dangerous endpoint in the API and it is switched off by default.** On the rack
all three irreversible gates are ``1``: the run this starts creates a real 3scale account, takes the
application Live, and mails live production credentials to the address parsed out of an approval
mail. There is no human reading the draft any more. So ``API_ALLOW_RUN_TRIGGER`` sits beside
``ALLOW_ACCOUNT_CREATION`` and its siblings in ``.env`` -- default ``0``, and a 403 that names the
variable when it is off.

The run itself is spawned as ``cli run-once`` in a subprocess, which is what makes it safe to expose
at all: it takes the same ``flock`` cron takes, so a triggered run cannot land on top of the
scheduled one, and it enforces ``RUN_TIMEOUT_SECONDS`` with a signal that would not reach a worker
thread. See ``api/runner.py`` for the full reasoning.

Asynchronous, returning ``202`` and a job id. A poll cycle opens Chromium and can take minutes; an
HTTP request that waits for one is a request that dies to a proxy timeout while the run carries on
invisibly.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Path, status

from ..deps import State
from ..problems import conflict, gate_closed, not_found
from ..runner import RunJob
from ..schemas import RunRequest, RunStatusOut

router = APIRouter(prefix="/runs", tags=["runs"])


@router.get("/status", response_model=RunStatusOut, summary="Is anything running right now?")
def run_status(state: State) -> RunStatusOut:
    """Two different questions, answered separately on purpose.

    ``api_run_active`` means *you* already pressed the button. ``run_in_progress`` means the lock is
    held by anything at all, cron included. A dashboard that greys out its button should say which,
    because "wait for your own run" and "the scheduler is working" call for different patience.
    """
    return RunStatusOut(
        api_run_active=state.runs.busy,
        run_in_progress=state.run_in_progress,
        trigger_enabled=state.cfg.api.allow_run_trigger,
    )


@router.get("", response_model=list[RunJob], summary="Recently triggered runs, newest first")
def list_runs(state: State) -> list[RunJob]:
    """In-memory and capped; a restart forgets them.

    Deliberate. The durable record of what a run did is the state store, the transitions log and
    ``logs/`` -- this is a progress spinner, and a spinner that needed its own database would be the
    wrong trade.
    """
    return state.runs.jobs()


@router.get("/{job_id}", response_model=RunJob, summary="One triggered run")
def get_run(state: State, job_id: Annotated[str, Path(min_length=1, max_length=64)]) -> RunJob:
    job = state.runs.get(job_id)
    if job is None:
        raise not_found(f"no run job {job_id} in this process's history")
    return job


@router.post(
    "",
    response_model=RunJob,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a poll cycle in the background",
)
def start_run(state: State, body: Annotated[RunRequest | None, Body()] = None) -> RunJob:
    # No body means the safe default: a dry run of the newest approval mail. Making the DANGEROUS
    # mode the one you have to name is the same discipline as `--send` and `--write` elsewhere in
    # this project -- the expensive thing needs a flag, the safe thing is what you get by typing
    # less.
    request = body or RunRequest()
    if not state.cfg.api.allow_run_trigger:
        raise gate_closed(
            "refusing to start a run: API_ALLOW_RUN_TRIGGER is not set. This is the same run cron "
            "starts -- with ALLOW_EMAIL_SEND=1 it creates a 3scale account and mails live "
            "credentials to a partner. Set API_ALLOW_RUN_TRIGGER=1 in .env only when a dashboard "
            "button is deliberately allowed to do that."
        )
    if state.runs.busy:
        raise conflict("a run started from this API is still going; wait for it to finish")
    if state.run_in_progress:
        # The lock is held by something else -- almost always the hourly cron. Refusing here is
        # politeness, not protection: `cli run-once` would take the lock, fail to get it, and exit
        # cleanly anyway. The point is to say so before spawning a process that will do nothing.
        raise conflict(
            "the run lock is held -- the scheduled run is working. Try again once it finishes."
        )
    job = state.runs.submit(request.mode, message_id=request.message_id)
    if job is None:  # pragma: no cover -- lost the race against another submit
        raise conflict("a run started between the check and the submit; try again")
    return job
