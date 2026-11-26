"""``/categories`` -- what partners write in about, per period (added 2026-10-07).

Owner request: one place showing which kinds of issue partners raise (BBPS bill
fetch, AePS, IP whitelisting, live keys...) for Today / Last 7 days / Month to
date, and the threads behind each count.

Anchored on the inbox, not on decisions: account mail (`skipped_ops_request`)
writes no decision row, so a view built on `processed_thread` would leave out
the very topics -- whitelisting, keys -- the owner named first. The categories
themselves are written by `orchestrator._remember_category`; the words come
from `pipeline.issue_category.GROUPS`, the one place a group's name lives.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app.api.deps import Paging, State
from app.api.paging import Page
from app.api.routers.meta import period_starts
from app.api.schemas import (
    CategoriesResponse,
    CategoryGroup,
    CategoryThreadOut,
    CategoryTopic,
)
from app.config.masking import redact
from app.partners.provisioning_store import ProvisioningStore
from app.pipeline.issue_category import GROUPS
from app.storage.state import CategoryRow, StateStore

router = APIRouter(prefix="/categories", tags=["categories"])

PeriodName = Literal["today", "last_7_days", "month_to_date"]


@router.get("", response_model=CategoriesResponse, summary="Issue categories for a period")
def categories(
    state: State,
    period: Annotated[PeriodName, Query(description="the window, in IST")] = "today",
) -> CategoriesResponse:
    since = period_starts(datetime.now(UTC))[period]
    store = state.store_or_empty()
    if store is None:
        return CategoriesResponse(period=period, since=since, total=0, groups=[])
    rows = store.category_rows(since)
    status = _status_of(store, _creds_stages(state, rows))

    by_group: dict[str, list[CategoryRow]] = {}
    for row in rows:
        by_group.setdefault(row.group, []).append(row)

    groups = []
    for key, members in by_group.items():
        statuses = Counter(status(row.thread_id) for row in members)
        topics = Counter((row.topic, row.endpoint_slug) for row in members)
        groups.append(
            CategoryGroup(
                key=key,
                label=GROUPS.get(key, key),
                count=len(members),
                answered=statuses["answered"],
                asked=statuses["asked"],
                waiting=statuses["waiting"],
                with_staff=statuses["with_staff"],
                creds_shared=statuses["creds_shared"],
                topics=[
                    CategoryTopic(label=label, count=count, endpoint_slug=slug)
                    for (label, slug), count in topics.most_common()
                ],
            )
        )
    # Biggest first; `GROUPS` order breaks a tie, so the list does not reshuffle
    # between two polls that returned the same counts.
    order = list(GROUPS)
    groups.sort(key=lambda g: (-g.count, order.index(g.key) if g.key in order else len(order)))
    return CategoriesResponse(period=period, since=since, total=len(rows), groups=groups)


@router.get(
    "/threads",
    response_model=Page[CategoryThreadOut],
    summary="The conversations behind a category count",
)
def category_threads(
    state: State,
    paging: Paging,
    period: Annotated[PeriodName, Query(description="the window, in IST")] = "today",
    group: Annotated[str | None, Query(description="a group key from /categories")] = None,
    topic: Annotated[str | None, Query(description="a topic label inside the group")] = None,
) -> Page[CategoryThreadOut]:
    since = period_starts(datetime.now(UTC))[period]
    store = state.store_or_empty()
    if store is None:
        return Page.build([], total=0, page=paging.page, page_size=paging.page_size)
    rows = store.category_rows(since, group=group, topic=topic)
    page_rows = rows[paging.offset : paging.offset + paging.limit]
    status = _status_of(store, _creds_stages(state, page_rows))
    contacts = store.contacts([row.thread_id for row in page_rows])
    items = []
    for row in page_rows:
        contact = contacts.get(row.thread_id)
        items.append(
            CategoryThreadOut(
                thread_id=row.thread_id,
                first_message_at=row.first_message_at,
                group=row.group,
                group_label=GROUPS.get(row.group, row.group),
                topic=row.topic,
                basis=row.basis,
                endpoint_slug=row.endpoint_slug,
                status=status(row.thread_id),
                # Partner-written, so it goes through the same redactor the
                # thread listing uses: partners paste keys into subjects.
                subject=redact(contact.subject) if contact and contact.subject else None,
                partner_email=(contact.partner_email or None) if contact else None,
            )
        )
    return Page.build(items, total=len(rows), page=paging.page, page_size=paging.page_size)


def _creds_stages(state, rows: list[CategoryRow]) -> dict[str, str]:
    """Phase 1's stage for each onboarding approval among ``rows``.

    Read-only, from `PROVISIONING_DB_PATH`. Absent or unreadable gives ``{}``,
    and those threads fall back to the ordinary statuses.
    """
    approvals = [row.thread_id for row in rows if row.basis == "approval"]
    if not approvals:
        return {}
    return ProvisioningStore(state.settings.provisioning_db_path).stages_for_threads(approvals)


def _status_of(store: StateStore, creds: dict[str, str] | None = None):
    """One word per thread, strongest first: answered, asked, waiting, with staff, open.

    An onboarding approval is Phase 1's, so its status is Phase 1's first:
    `creds_shared` once the credentials mail went (`COMPLETED`), and
    `creds_not_shared` when Phase 1 stopped (`FAILED`, `QUARANTINED`). Until
    2026-10-12 a shared approval read "Sent to staff", from a notice reply3
    should never have sent for it.

    `waiting` is the same de-duplicated union `/stats.needs_a_human_threads`
    serves, so the two screens cannot disagree about who is waiting.
    """
    creds = creds or {}
    answered, asked = store.reply_status_sets()
    waiting = {record.thread_id for record in store.withholds_needing_a_human()} | {
        record.thread_id for record in store.sends_needing_a_human()
    }
    staff = store.staff_notified_threads()

    def status(thread_id: str) -> str:
        stage = creds.get(thread_id)
        if stage == "COMPLETED":
            return "creds_shared"
        if stage in ("FAILED", "QUARANTINED"):
            return "creds_not_shared"
        if thread_id in answered:
            return "answered"
        if thread_id in asked:
            return "asked"
        if thread_id in waiting:
            return "waiting"
        if thread_id in staff:
            return "with_staff"
        return "open"

    return status
