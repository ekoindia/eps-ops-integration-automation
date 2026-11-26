"""``/meta``, ``/config`` and ``/stats`` -- what the dashboard needs before it draws anything.

``/meta`` exists so a dashboard does not hardcode this codebase's vocabulary. Stage names, what each
one means, and which of them are terminal are decisions that live in ``state.LEGAL`` and
``models.Stage``; a UI that copies them into a TypeScript enum is a UI that renders a stage added
next month as a blank cell. The ``severity`` field is the part that carries a judgement: **BLOCKED is
a queue, not an error**, and a dashboard that colours it red re-creates the exact problem
``/health`` is designed to avoid.
"""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter

from ...intake import Outcome as IntakeOutcome
from ...models import Stage
from ...pipeline import Result
from ...runlock import read_heartbeat
from ...state import rank
from ..deps import State
from ..schemas import (
    ConfigOut,
    GatesOut,
    MetaOut,
    PeriodOut,
    PeriodsOut,
    StageCount,
    StageInfo,
    StatsOut,
)

router = APIRouter(tags=["meta"])

#: The office's clock. A fixed offset rather than ``zoneinfo``: India has no DST, and a box missing
#: tzdata would otherwise fail the whole of ``/stats`` over a lookup that can only ever say +05:30.
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def period_starts(now: dt.datetime) -> dict[str, str]:
    """Today, the last seven days and this month, as IST midnights rendered in UTC.

    UTC because every stored timestamp is ``now_iso()`` -- UTC ISO-8601 -- so a string comparison
    in SQL is the time comparison. The week includes today, so it starts six midnights back.
    """
    midnight = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    starts = {
        "today": midnight,
        "last_7_days": midnight - dt.timedelta(days=6),
        "month_to_date": midnight.replace(day=1),
    }
    return {name: start.astimezone(dt.UTC).isoformat() for name, start in starts.items()}

VERSION = "1.0.0"

#: Outcomes the whitelist table's CHECK constraint permits. Mirrored from ``state.SCHEMA`` as a
#: literal rather than parsed out of it: a dashboard filter offering an option the column cannot
#: hold would return an empty list forever with no error.
WHITELIST_OUTCOMES = ("added", "already_present", "no_account", "blocked", "failed")

#: How a UI should treat each stage. The mapping is a judgement, not a mechanical fact, which is why
#: it is written out rather than derived from ``rank()``.
_SEVERITY: dict[Stage, str] = {
    Stage.NEW: "pending",
    Stage.PARSED: "progress",
    Stage.DB_RESOLVED: "progress",
    Stage.ACCOUNT_CREATED: "progress",
    Stage.ACCOUNT_REUSED: "progress",
    Stage.APP_ACCEPTED: "progress",
    Stage.WHITELISTED: "progress",
    Stage.KEY_HARVESTED: "progress",
    Stage.CREDS_SENT: "progress",
    Stage.COMPLETED: "done",
    Stage.IGNORED: "ignored",
    Stage.QUARANTINED: "error",
    Stage.FAILED: "error",
    # Routine and expected: a gate refused and a person has to decide. Not an alarm.
    Stage.BLOCKED: "queue",
    Stage.PARKED: "error",
}

_DESCRIPTIONS: dict[Stage, str] = {
    Stage.NEW: "the approval mail has a row and nothing has happened to it yet",
    Stage.PARSED: "the mail was read into an approval request",
    Stage.DB_RESOLVED: "the Initiator ID and Authenticator Key came back from MySQL",
    Stage.ACCOUNT_CREATED: "a new 3scale account was created for this partner",
    Stage.ACCOUNT_REUSED: "an existing 3scale account was found and used (INV-2)",
    Stage.APP_ACCEPTED: "the application was taken Live",
    Stage.WHITELISTED: "the Indian IPs from the mail were added as Referrer Filters",
    Stage.KEY_HARVESTED: "the User Key was read from 3scale; it is never stored",
    Stage.CREDS_SENT: "the credential mail is out of our hands: built, and sent if the gate is on",
    Stage.COMPLETED: "both mails are accounted for; terminal",
    Stage.IGNORED: "not an approval mail",
    Stage.QUARANTINED: "ambiguous, so refusing to guess; needs a person; terminal",
    Stage.FAILED: "the last attempt failed and the request is still eligible to resume",
    Stage.BLOCKED: "a gate refused. ROUTINE: a work queue waiting on a person, not an alarm",
    Stage.PARKED: "MAX_ATTEMPTS exhausted; excluded from every run until `cli revive` is used",
}


@router.get("/meta", response_model=MetaOut, summary="Enumerations and their meanings")
def meta(state: State) -> MetaOut:
    return MetaOut(
        version=VERSION,
        stages=[
            StageInfo(
                stage=stage,
                rank=rank(stage),
                terminal=stage in {Stage.COMPLETED, Stage.IGNORED, Stage.QUARANTINED, Stage.PARKED},
                severity=_SEVERITY[stage],  # type: ignore[arg-type]
                description=_DESCRIPTIONS[stage],
            )
            for stage in Stage
        ],
        run_results=[r.value for r in Result],
        intake_outcomes=[o.value for o in IntakeOutcome],
        whitelist_outcomes=list(WHITELIST_OUTCOMES),
    )


@router.get("/config", response_model=ConfigOut, summary="Non-secret runtime configuration")
def configuration(state: State) -> ConfigOut:
    cfg = state.cfg
    return ConfigOut(
        version=VERSION,
        dry_run=cfg.pipeline.dry_run,
        gates=_gates(state),
        # Whether credentials are being redirected is operationally important; the address is not
        # the dashboard's business, and printing it would put a real inbox in a browser tab.
        credential_recipient_override_set=cfg.email.recipient_override is not None,
        max_attempts=cfg.pipeline.max_attempts,
        max_sends_per_run=cfg.pipeline.max_sends_per_run,
        run_timeout_seconds=cfg.pipeline.run_timeout_seconds,
        gmail_search_window=cfg.gmail.search_window,
        process_only_after=cfg.gmail.process_only_after,
        approval_sender=str(cfg.gmail.approval_sender),
        gmail_account=str(cfg.gmail.account),
        api={
            "auth_enabled": cfg.api.auth_enabled,
            "cors_origins": list(cfg.api.cors_origins),
            "default_page_size": cfg.api.default_page_size,
            "max_page_size": cfg.api.max_page_size,
            "run_trigger_enabled": cfg.api.allow_run_trigger,
            "docs_enabled": cfg.api.docs_enabled,
        },
    )


@router.get("/stats", response_model=StatsOut, summary="The dashboard summary, in one call")
def stats(state: State) -> StatsOut:
    now = dt.datetime.now(tz=dt.UTC)
    by_stage: dict[str, int] = {}
    completed_total = day = week = month = 0
    whitelist_counts: dict[str, int] = {}
    last_activity: str | None = None
    starts = period_starts(now)
    periods = {
        name: PeriodOut(since=since, received=0, credentials_shared=0, ips_whitelisted=0)
        for name, since in starts.items()
    }

    if state.state_present:
        store = state.store()
        by_stage = store.stage_counts()
        completed_total = by_stage.get(Stage.COMPLETED.value, 0)
        day = store.completed_since((now - dt.timedelta(days=1)).isoformat())
        week = store.completed_since((now - dt.timedelta(days=7)).isoformat())
        month = store.completed_since((now - dt.timedelta(days=30)).isoformat())
        whitelist_counts = store.whitelist_outcome_counts()
        last_activity = store.last_activity_at()
        periods = {
            name: PeriodOut(since=since, **store.period_counts(since))
            for name, since in starts.items()
        }
    else:
        by_stage = {stage.value: 0 for stage in Stage}

    intake_counts: dict[str, int] = {o.value: 0 for o in IntakeOutcome}
    unresolved = 0
    if state.intake_present:
        ledger = state.ledger()
        intake_counts = ledger.counts()
        unresolved = ledger.unresolved_count()

    last_run_at, last_run_ok = read_heartbeat(state.state_db_path)

    parked = by_stage.get(Stage.PARKED.value, 0)
    quarantined = by_stage.get(Stage.QUARANTINED.value, 0)
    blocked = by_stage.get(Stage.BLOCKED.value, 0)

    return StatsOut(
        generated_at=now.isoformat(),
        total_requests=sum(by_stage.values()),
        by_stage=[StageCount(stage=Stage(k), count=v) for k, v in by_stage.items()],
        completed_total=completed_total,
        completed_last_24h=day,
        completed_last_7d=week,
        completed_last_30d=month,
        periods=PeriodsOut(**periods),
        # BLOCKED is excluded on purpose -- see /health. Including it would make this number
        # permanently non-zero on the rack, where every new-account partner queues there.
        needs_attention=parked + quarantined + unresolved,
        blocked=blocked,
        parked=parked,
        quarantined=quarantined,
        failed=by_stage.get(Stage.FAILED.value, 0),
        intake_by_outcome=intake_counts,
        intake_unresolved=unresolved,
        whitelist_by_outcome=whitelist_counts,
        whitelist_total=sum(whitelist_counts.values()),
        last_activity_at=last_activity,
        last_run_at=last_run_at,
        last_run_ok=last_run_ok,
        run_in_progress=state.run_in_progress,
        gates=_gates(state),
    )


def _gates(state: State) -> GatesOut:
    cfg = state.cfg
    return GatesOut(
        allow_account_creation=cfg.threescale.allow_account_creation,
        allow_application_accept=cfg.threescale.allow_application_accept,
        allow_ip_whitelist=cfg.threescale.allow_ip_whitelist,
        allow_email_send=cfg.email.allow_email_send,
    )
