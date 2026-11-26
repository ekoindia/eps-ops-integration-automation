"""``/health`` -- the one unauthenticated route.

It is a liveness probe: the rack's deploy check calls it, and a probe that needs a credential
reports the credential's health rather than the service's. It carries counts and switch positions,
never a row.

**What degrades ``status`` is the whole design of this endpoint**, and two of the three counts here
deliberately do not. ``blocked_count`` is a work queue -- under the cron division of labour every
new-account partner lands there and waits for a person -- so counting it would leave the signal red
most weeks, and a signal that is red most weeks stops being read within a fortnight. ``parked_count``
and ``unparsed_count`` are abnormal, and each is the only evidence its failure leaves anywhere.
"""

from __future__ import annotations

from fastapi import APIRouter

from ...intake import IntakeLedger
from ...models import Stage
from ..deps import State
from ..schemas import HealthResponse

router = APIRouter(tags=["health"])

VERSION = "0.1.0"


@router.get("/health", response_model=HealthResponse, summary="Liveness and the gate positions")
def health(state: State) -> HealthResponse:
    cfg = state.cfg
    token_present = cfg.gmail.token_path.expanduser().exists()
    store_present = state.state_present
    blocked = parked = 0
    if store_present:
        counts = state.store().stage_counts()
        blocked = counts.get(Stage.BLOCKED.value, 0)
        parked = counts.get(Stage.PARKED.value, 0)
    unparsed = 0
    if state.intake_present:
        unparsed = IntakeLedger(cfg.pipeline.intake_db_path).unresolved_count()
    return HealthResponse(
        # Degraded on a parked row but NOT on a blocked one -- see the module docstring.
        status="ok" if token_present and parked == 0 and unparsed == 0 else "degraded",
        version=VERSION,
        dry_run=cfg.pipeline.dry_run,
        account_creation_enabled=cfg.threescale.allow_account_creation,
        email_send_enabled=cfg.email.allow_email_send,
        state_store_present=store_present,
        gmail_token_present=token_present,
        blocked_count=blocked,
        parked_count=parked,
        unparsed_count=unparsed,
        auth_enabled=cfg.api.auth_enabled,
        ip_whitelist_enabled=cfg.threescale.allow_ip_whitelist,
        application_accept_enabled=cfg.threescale.allow_application_accept,
        run_trigger_enabled=cfg.api.allow_run_trigger,
        run_in_progress=state.run_in_progress,
    )
