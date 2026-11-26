"""``/runs`` -- starting a run from the dashboard, and watching it.

**This is the only route on the API that does anything, and it is switched off
by default.** ``API_ALLOW_RUN_TRIGGER`` sits beside ``SEND_REPLIES`` in
``.env`` -- default ``0``, and a 403 naming the variable when it is off.

Two guarantees, and the second is the one that matters:

* the run is spawned as ``scripts/run_pipeline.py`` in a subprocess, so it
  takes the same ``flock`` cron takes and a triggered run cannot land on top of
  the scheduled one. See ``app/api/runner.py``;
* **no mode reachable from here can arm a deployment that is not already
  armed.** ``--send`` is never passed; ``dry-run`` passes ``--no-send``, which
  forces sending off whatever ``.env`` says. So the worst a wrongly-clicked
  button can do on an armed box is start, early, the run cron would have
  started anyway -- and on an unarmed box it can deliver nothing at all.
  Arming stays an act performed on the box, by a person, in a file.

Asynchronous, returning ``202`` and a job id. A run reads a mailbox, OCRs
attachments and calls an LLM per ticket; an HTTP request that waits for one is
a request that dies to a proxy timeout while the run carries on invisibly.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Path, status

from app.api.deps import State
from app.api.problems import conflict, gate_closed, not_found
from app.api.runner import RunJob
from app.api.schemas import RunLogOut, RunRequest, RunStatusOut
from app.config.masking import redact

router = APIRouter(prefix="/runs", tags=["runs"])

#: Lines of ``runs.log`` served by ``/runs/log``. Roughly the last few runs at
#: observed volume -- enough to answer "what did the last cycle do?", bounded
#: because the file is 5 MB before it rotates and nothing should be able to ask
#: for all of it over HTTP.
MAX_LOG_LINES = 2000
DEFAULT_LOG_LINES = 300


@router.get("/status", response_model=RunStatusOut, summary="Is anything running right now?")
def run_status(state: State) -> RunStatusOut:
    """Two different questions, answered separately on purpose.

    ``api_run_active`` means *you* already pressed the button.
    ``run_lock_held`` means the lock is held by anything at all, cron included.
    A dashboard grey ing out its button should say which, because "wait for
    your own run" and "the scheduler is working" call for different patience.
    """
    return RunStatusOut(
        api_run_active=state.runs.busy,
        run_lock_held=state.run_lock_held,
        trigger_enabled=state.settings.api.allow_run_trigger,
        send_armed=state.settings.send_replies,
    )


@router.get("/log", response_model=RunLogOut, summary="The tail of the operator log")
def run_log(state: State, lines: int = DEFAULT_LOG_LINES) -> RunLogOut:
    """``data/logs/runs.log``, redacted, newest block last.

    The operator log rather than ``pipeline.log``: this is the file written to
    be read, one block per ticket with the reason in words. It carries no reply
    body, no credential and no partner address by construction -- and it goes
    through ``redact`` again here anyway, because a file being *designed* not
    to hold a secret is not the same as a response that cannot serve one.
    """
    path = state.run_log_path
    count = max(1, min(lines, MAX_LOG_LINES))
    if not path.exists():
        return RunLogOut(path=str(path), present=False, lines=0, text="")
    # Read whole and slice: the file rotates at 5 MB, so this is bounded by
    # construction, and a backwards-seeking reader is a second implementation
    # of `tail` to get wrong for no gain at that size.
    tail = path.read_text(encoding="utf-8", errors="replace").splitlines()[-count:]
    return RunLogOut(
        path=str(path), present=True, lines=len(tail), text=redact("\n".join(tail))
    )


@router.get("", response_model=list[RunJob], summary="Recently triggered runs, newest first")
def list_runs(state: State) -> list[RunJob]:
    """In memory and capped; a restart forgets them.

    Deliberate. The durable record of what a run did is the state store and
    ``runs.log`` -- this is a progress spinner, and a spinner that needed its
    own database would be the wrong trade.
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
    summary="Start a run in the background",
)
def start_run(state: State, body: Annotated[RunRequest | None, Body()] = None) -> RunJob:
    # No body means the safe default: a dry run. Making the delivering mode the
    # one you have to name is the same discipline as `--send` on the command
    # line -- the expensive thing needs a flag, the safe thing is what you get
    # by typing less.
    request = body or RunRequest()
    if not state.settings.api.allow_run_trigger:
        raise gate_closed(
            "refusing to start a run: API_ALLOW_RUN_TRIGGER is not set. This is the same run "
            "cron starts -- on a box with SEND_REPLIES=1 it replies to partners. Set "
            "API_ALLOW_RUN_TRIGGER=1 in .env only when a dashboard button is deliberately "
            "allowed to do that."
        )
    if state.runs.busy:
        raise conflict("a run started from this API is still going; wait for it to finish")
    if state.run_lock_held:
        # Held by something else, almost always cron. Refusing here is
        # politeness rather than protection: the script would take the lock,
        # fail to get it and exit 0 anyway. The point is to say so before
        # spawning a process that will do nothing.
        raise conflict(
            "the run lock is held -- a scheduled run is working. Try again once it finishes."
        )
    job = state.runs.submit(request.mode, threads=request.threads)
    if job is None:  # pragma: no cover -- lost the race against another submit
        raise conflict("a run started between the check and the submit; try again")
    return job
