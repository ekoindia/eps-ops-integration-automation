"""The pre-dashboard routes, kept working.

``/requests``, ``/requests/{csp_code}`` and ``/run`` existed before ``/api/v1`` did, and the rack's
tooling and ``tests/unit/test_api.py`` both call them. They are unchanged in shape -- an unpaginated
list, a bare detail body, a synchronous run -- and they carry the API key requirement like every
other authenticated route, so turning ``API_KEY`` on does not leave an unauthenticated door open
onto the same data.

**``POST /run`` is synchronous and stays that way.** Its replacement is ``POST /api/v1/runs``, which
spawns ``cli run-once`` in a subprocess and therefore inherits the run lock and the wall-clock
timeout. This one runs the pipeline in-process and cannot be time-boxed, because ``SIGALRM`` only
reaches the main thread. That is the reason the new endpoint exists. Prefer it.

**A real run from here is behind ``API_ALLOW_RUN_TRIGGER`` since 2026-09-24**, the same gate as
``POST /api/v1/runs``. It had none: any authenticated caller -- or anyone at all while ``JWT_SECRET``
is empty, which is how the rack runs -- started a non-dry run with no lock. The pipeline it builds
has no provisioner, and a missing provisioner used to be a ``ProvisionError`` that spent an attempt,
so three presses parked every pending approval in the window. The pipeline now refuses that case
without writing anything; this route now refuses the run itself unless the gate is open, and holds
the run lock for it so it cannot land on top of the cron. A dry run needs neither: it writes no
provisioning state, which is the whole definition of one.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from ...models import Stage
from ...pipeline import Outcome
from ...runlock import hold_run_lock
from ..deps import State
from ..problems import conflict, gate_closed, not_found
from ..schemas import RequestDetail, RequestSummary, RunResult, request_detail, request_summary

router = APIRouter(tags=["legacy"], deprecated=True)


@router.get("/requests", response_model=list[RequestSummary], summary="(legacy) every request")
def list_requests(
    state: State,
    stage: Annotated[Stage | None, Query(description="filter by stage")] = None,
) -> list[RequestSummary]:
    if not state.state_present:
        return []
    return [request_summary(row) for row in state.store().list_requests(stage)]


@router.get("/requests/{csp_code}", response_model=RequestDetail, summary="(legacy) one request")
def get_request(state: State, csp_code: str) -> RequestDetail:
    if not state.state_present:
        raise not_found("no state store yet")
    store = state.store()
    row = store.get(csp_code)
    if row is None:
        raise not_found(f"no request for CSP code {csp_code}")
    return request_detail(row, store.transitions(csp_code))


@router.post("/run", response_model=list[RunResult], summary="(legacy) synchronous poll cycle")
def run(
    state: State,
    dry_run: Annotated[bool, Query(description="resolve everything, create nothing")] = False,
    message_id: Annotated[str | None, Query(description="one message instead of a poll")] = None,
) -> list[RunResult]:
    if dry_run:
        engine = state.build_pipeline()
        return [_run_result(o) for o in _launch(engine, message_id, dry_run=True)]
    if not state.cfg.api.allow_run_trigger:
        raise gate_closed(
            "refusing a non-dry run: API_ALLOW_RUN_TRIGGER is not set. This is the same gate "
            "POST /api/v1/runs honours; pass dry_run=true to resolve without creating anything."
        )
    with hold_run_lock(state.state_db_path) as acquired:
        if not acquired:
            raise conflict(
                "the run lock is held -- the scheduled run is working. Try again once it finishes."
            )
        engine = state.build_pipeline()
        return [_run_result(o) for o in _launch(engine, message_id, dry_run=False)]


def _launch(engine: Any, message_id: str | None, *, dry_run: bool) -> list[Outcome]:
    if message_id:
        return [engine.process(message_id, dry_run=dry_run)]
    return list(engine.run_once(dry_run=dry_run))


def _run_result(outcome: Outcome) -> RunResult:
    """Note what is dropped: ``Outcome.plan``.

    The dry-run plan is masked, but it is still a rendered credential email; the CLI is the right
    place to look at one, not an HTTP response that might be logged by something upstream.
    """
    return RunResult(
        result=outcome.result.value,
        message_id=outcome.message_id,
        csp_code=outcome.csp_code,
        detail=outcome.detail,
    )
