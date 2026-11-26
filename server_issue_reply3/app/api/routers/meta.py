"""``/meta``, ``/config``, ``/stats`` -- what this service is, how it is set up,
and what it has done.

``/meta`` exists so a dashboard does not hard-code this project's vocabulary. A
UI that ships its own copy of the outcome codes renders `withheld_fact_guard`
as a raw string the day that block is added, and nobody notices until somebody
asks why a column is blank. The sentences come from `runlog.MEANINGS`, which is
already the single place they live.

``/config`` reports switch positions and paths. **No secret is served**, and
none is masked either -- a masked value still says how long it is and what it
starts with, and there is no question a dashboard asks that a hint answers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from fastapi import APIRouter

from app.api import outcomes
from app.api.deps import State
from app.api.probes import api_testing_switches
from app.api.routers.health import VERSION
from app.api.schemas import (
    ConfigResponse,
    MetaResponse,
    OutcomeMeaning,
    PeriodCounts,
    Periods,
    StatsResponse,
)
from app.domain.errors import DocumentationError
from app.storage.state import SendState, StateStore

router = APIRouter(tags=["meta"])

#: The office's clock. India has no DST, so a fixed offset is exact and needs
#: no tzdata on the box.
IST = timezone(timedelta(hours=5, minutes=30))


def period_starts(now: datetime) -> dict[str, str]:
    """Today, the last seven days and this month, as IST midnights in UTC.

    UTC because every stored timestamp is `_now()` -- UTC ISO-8601 -- so the
    string comparison in SQL is the time comparison. The week includes today.
    """
    midnight = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    starts = {
        "today": midnight,
        "last_7_days": midnight - timedelta(days=6),
        "month_to_date": midnight.replace(day=1),
    }
    return {name: start.astimezone(UTC).isoformat() for name, start in starts.items()}


def _periods(store: StateStore | None) -> Periods:
    starts = period_starts(datetime.now(UTC))
    return Periods(
        **{
            name: PeriodCounts(
                since=since,
                **(
                    store.period_counts(since)
                    if store is not None
                    else {"threads_handled": 0, "replies_sent": 0, "asks_sent": 0}
                ),
            )
            for name, since in starts.items()
        }
    )


@router.get("/meta", response_model=MetaResponse, summary="Service identity and vocabulary")
def meta(state: State) -> MetaResponse:
    docs_version, endpoint_count = "unavailable", 0
    try:
        registry = state.registry()
    except (DocumentationError, OSError):
        # A missing snapshot is a real condition on a half-deployed box, and
        # the dashboard is the thing that should say so -- not a 503 that makes
        # the whole screen unavailable because one field could not be filled.
        pass
    else:
        docs_version, endpoint_count = registry.docs_version, len(registry)
    return MetaResponse(
        service="server_issue_reply3",
        version=VERSION,
        docs_version=docs_version,
        endpoint_count=endpoint_count,
        outcomes=[OutcomeMeaning(**entry) for entry in outcomes.catalogue()],
        families=outcomes.families(),
        send_states=[str(value) for value in SendState],
    )


@router.get("/config", response_model=ConfigResponse, summary="Switch positions and paths")
def config(state: State) -> ConfigResponse:
    settings = state.settings
    return ConfigResponse(
        environment=settings.environment,
        send_armed=settings.send_replies,
        information_requests_armed=settings.send_replies
        and settings.send_information_requests,
        doc_answers_armed=settings.send_replies and settings.send_doc_answers,
        escalations_armed=settings.send_replies and settings.send_escalations,
        **api_testing_switches(settings),
        email_provider=settings.email_provider,
        gmail_account=settings.gmail_account,
        gmail_query=settings.gmail_query,
        max_emails_per_run=settings.max_emails_per_run,
        llm_provider=settings.llm_provider,
        claude_model=settings.claude_model,
        ocr_model=settings.groq_model,
        ocr_enabled=bool(settings.groq_model) and not settings.groq_api_key.is_empty,
        partner_source=(
            f"{settings.partner_db.database} (live)"
            if settings.partner_db.configured
            else str(settings.partner_store_path)
        ),
        bundle_package=settings.bundle_package,
        bundle_version=settings.bundle_version,
        production_base_url=settings.production_profile().base_url(),
        staging_base_url=settings.staging_profile().base_url(),
        db_path=str(settings.db_path),
        run_log_path=str(state.run_log_path),
        auth_enabled=settings.api.auth_enabled,
        run_trigger_enabled=settings.api.allow_run_trigger,
        cors_origins=list(settings.api.cors_origins),
    )


@router.get("/stats", response_model=StatsResponse, summary="What this box has decided")
def stats(state: State) -> StatsResponse:
    store = state.store_or_empty()
    if store is None:
        # A box that has never run is not a broken box. Every field is zeroed
        # rather than omitted, so a dashboard renders "nothing yet" instead of
        # an error -- and this read does not create the store on its way past.
        return StatsResponse(
            threads_processed=0,
            outcomes={},
            families={},
            sends={},
            sent=0,
            send_backlog=0,
            threads_seen=0,
            threads_answered=0,
            threads_asked=0,
            threads_not_answered=0,
            information_requests={},
            information_sent=0,
            waiting_on_a_human=0,
            needs_a_human_threads=0,
            last_processed_at=None,
            periods=_periods(None),
        )
    by_outcome = store.outcome_counts()
    by_status = store.send_status_counts()
    by_information = store.information_status_counts()
    totals = store.thread_totals()

    by_family: dict[str, int] = {}
    for code, count in by_outcome.items():
        # Folded through the same `family` the rest of the API uses, so this is
        # guaranteed to sum to `outcomes` and guaranteed to agree with `/meta`.
        by_family[outcomes.family(code)] = by_family.get(outcomes.family(code), 0) + count

    stuck_sends = store.sends_needing_a_human()
    waiting = store.withholds_needing_a_human()
    # The two lists OVERLAP: a thread whose send went AMBIGUOUS and whose latest
    # outcome is `withheld_prior_send_ambiguous` is selected by both. Union them
    # here, once, rather than leaving every caller to add two numbers and
    # over-count exactly the case that is hardest to spot.
    needs_a_human = {record.thread_id for record in stuck_sends} | {
        record.thread_id for record in waiting
    }

    return StatsResponse(
        threads_processed=sum(by_outcome.values()),
        outcomes=by_outcome,
        families=by_family,
        sends=by_status,
        sent=by_status.get(str(SendState.SENT), 0),
        send_backlog=len(stuck_sends),
        threads_seen=totals.seen,
        threads_answered=totals.answered,
        threads_asked=totals.asked,
        threads_closed=totals.closed,
        threads_not_answered=totals.silent,
        information_requests=by_information,
        information_sent=by_information.get(str(SendState.SENT), 0),
        waiting_on_a_human=len(waiting),
        needs_a_human_threads=len(needs_a_human),
        closed_threads=store.closed_thread_counts(),
        reviews=store.review_counts(),
        log_checks_open=store.log_check_counts()["open"],
        last_processed_at=store.last_processed_at(),
        periods=_periods(store),
    )
