"""``/health`` -- the one unauthenticated route.

A liveness probe: a deploy check calls it, monitoring calls it, and a probe
that needs a credential reports the credential's health rather than the
service's. It carries counts and switch positions, never a row.

**What degrades ``status`` is the whole design of this endpoint.** It is
``app.observability.health`` -- the same checks ``run_pipeline.py --health``
prints, so the dashboard and the command line cannot disagree about whether
this box is ready. In that set exactly one check can fail on a healthy
deployment's own data: the send backlog, and each row in it is one partner not
being answered by anything that will ever run again.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import State
from app.api.probes import api_testing_switches
from app.api.schemas import CheckOut, HealthResponse
from app.observability import health as readiness

router = APIRouter(tags=["health"])

VERSION = "0.1.0"


@router.get("/health", response_model=HealthResponse, summary="Readiness and the gate positions")
def health(state: State) -> HealthResponse:
    settings = state.settings
    checks = readiness.run(settings)
    backlog = 0
    store = state.store_or_empty()
    if store is not None:
        backlog = len(store.sends_needing_a_human())
    return HealthResponse(
        status="ok" if all(check.ok for check in checks) else "degraded",
        version=VERSION,
        send_armed=settings.send_replies,
        information_requests_armed=settings.send_replies
        and settings.send_information_requests,
        doc_answers_armed=settings.send_replies and settings.send_doc_answers,
        escalations_armed=settings.send_replies and settings.send_escalations,
        **api_testing_switches(settings),
        run_trigger_enabled=settings.api.allow_run_trigger,
        auth_enabled=settings.api.auth_enabled,
        state_store_present=state.state_present,
        gmail_token_present=settings.gmail_token_path.exists(),
        send_backlog=backlog,
        checks=[CheckOut(name=c.name, ok=c.ok, detail=c.detail) for c in checks],
    )
