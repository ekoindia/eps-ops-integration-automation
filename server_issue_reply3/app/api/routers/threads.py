"""``/threads`` -- what the pipeline decided, per ticket.

One row per thread-and-diagnosis, which is the grain the store keeps and the
grain that answers the question an operator actually asks: *twenty mails came
in, three got replies, why not the other seventeen?* Every row carries the
outcome code **and** its sentence, for the reason `runlog.py` prints both -- a
table whose reasons are all `refused_environment_unknown` needs a second
document to read, and a table that needs one is not read.

**No reply text.** It is in Gmail under the id these rows carry.

**The subject line and the partner's address are served**, reversed by the
owner on 2026-09-30 so a person can find a thread on the dashboard without
opening Gmail id by id. Until then neither was stored or served. The subject is
partner-written, so it goes through the same redactor `runlog.py` uses; the
address is taken off the envelope only (`app/pipeline/contact.py`).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.api import outcomes
from app.api.deps import CurrentUser, Paging, State
from app.api.paging import Page
from app.api.problems import ApiError
from app.api.schemas import (
    InformationOut,
    ReviewIn,
    ReviewOut,
    SendOut,
    ThreadDetail,
    ThreadOut,
)
from app.config.masking import redact
from app.storage.state import (
    InformationRecord,
    ProcessedRecord,
    SendRecord,
    SendState,
    ThreadContact,
)

router = APIRouter(prefix="/threads", tags=["threads"])


def _subject(contact: ThreadContact | None) -> str | None:
    return redact(contact.subject) if contact and contact.subject else None


def _email(contact: ThreadContact | None) -> str | None:
    return contact.partner_email if contact and contact.partner_email else None


def to_thread(record: ProcessedRecord, contact: ThreadContact | None = None) -> ThreadOut:
    return ThreadOut(
        thread_id=record.thread_id,
        diagnosis_id=record.diagnosis_id,
        outcome=record.outcome,
        meaning=outcomes.meaning(record.outcome),
        family=outcomes.family(record.outcome),
        detail=record.detail,
        sent_message_id=record.draft_id,
        knowledge_version=record.knowledge_version,
        processed_at=record.processed_at,
        subject=_subject(contact),
        partner_email=_email(contact),
    )


def to_send(record: SendRecord) -> SendOut:
    return SendOut(
        idempotency_key=record.idempotency_key,
        thread_id=record.thread_id,
        diagnosis_id=record.diagnosis_id,
        status=str(record.status),
        provider_message_id=record.provider_message_id,
        decision=record.decision,
        detail=record.detail,
        attempts=record.attempts,
        kind=record.kind,
        needs_a_human=_needs_a_human(record),
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def to_information(record: InformationRecord) -> InformationOut:
    return InformationOut(
        thread_id=record.thread_id,
        trigger_code=record.trigger_code,
        # Stored as a comma-separated string; split here so no client has to,
        # and so the empty case is an empty list rather than `[""]`.
        asks=[key for key in record.asks.split(",") if key],
        status=str(record.status),
        provider_message_id=record.provider_message_id,
        detail=record.detail,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _needs_a_human(record: SendRecord) -> bool:
    """The same predicate ``sends_needing_a_human`` selects on, per row.

    Duplicated deliberately rather than derived by membership: answering it for
    one row must not cost a second query over the whole table, and the store's
    own query is the authority for the *list*.
    """
    # Every FAILED row, as the store's list does: a refused reply with a retry
    # left is still a partner with nothing until that retry succeeds.
    return record.status in (SendState.AMBIGUOUS, SendState.IN_PROGRESS, SendState.FAILED)


@router.get("", response_model=Page[ThreadOut], summary="Decisions, newest first")
def list_threads(
    state: State,
    paging: Paging,
    outcome: Annotated[str | None, Query(description="exact outcome code")] = None,
    family: Annotated[
        str | None,
        Query(description="outcome family; `/meta` serves the list. Mutually exclusive with `outcome`."),
    ] = None,
) -> Page[ThreadOut]:
    # Both at once used to mean "whichever the code below happened to keep",
    # which is a filtered view that is not the filter the caller asked for.
    if outcome and family:
        raise ApiError(422, "validation_error", "pass outcome or family, not both")

    selector = outcomes.FamilyFilter()
    if family:
        try:
            selector = outcomes.filter_for(family)
        except KeyError:
            # Refused, never ignored. An unknown family used to fall through to
            # an unfiltered page carrying the full total -- the same class of
            # answer `deps.page_params` refuses when a page size is too large.
            raise ApiError(
                422,
                "validation_error",
                f"unknown family {family!r}; one of {', '.join(outcomes.families())}",
            ) from None

    store = state.store_or_empty()
    if store is None:
        return Page.build([], total=0, page=paging.page, page_size=paging.page_size)
    records, total = store.list_processed(
        outcome=outcome or selector.outcome,
        outcome_prefix=selector.prefix,
        outcome_not_prefixes=selector.not_prefixes,
        outcome_not_in=selector.not_in,
        limit=paging.limit,
        offset=paging.offset,
    )
    contacts = store.contacts([record.thread_id for record in records])
    return Page.build(
        [to_thread(record, contacts.get(record.thread_id)) for record in records],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


# Declared ABOVE `/{thread_id}`, and it has to be. FastAPI matches in
# declaration order, so the other way round `/threads/waiting` resolves to
# `get_thread("waiting")` and answers 200 with
# `{"thread_id": "waiting", "history": [], "sends": []}` -- a silently wrong
# answer rather than an error, which is the worst kind. Pinned by a test that
# asserts the body is a list.
@router.get(
    "/waiting",
    response_model=list[ThreadOut],
    summary="Threads waiting on a person",
)
def waiting_threads(
    state: State,
    older_than_hours: Annotated[
        int, Query(ge=0, le=720, description="how long a thread must have waited")
    ] = 6,
) -> list[ThreadOut]:
    """Threads the partner got nothing on, and that no later run will revisit.

    Unpaged, for the reason `/sends/backlog` is: a queue long enough to need a
    pager is an incident, and the answer to an incident is not a second page.

    The selection is the store's, not this router's -- latest row per thread,
    `refused_*` or `withheld_*`, older than the window, with no SENT send and no
    SENT ask. A thread that is later answered, by a run or by a person, drops
    out on its own, which is why there is no dismiss action here and must not be
    one: a dismiss flag would let a thread disappear while the partner waits.
    """
    store = state.store_or_empty()
    if store is None:
        return []
    records = store.withholds_needing_a_human(older_than_hours=older_than_hours)
    contacts = store.contacts([record.thread_id for record in records])
    return [to_thread(record, contacts.get(record.thread_id)) for record in records]


@router.get("/{thread_id}", response_model=ThreadDetail, summary="One thread, in full")
def get_thread(
    state: State, thread_id: Annotated[str, Path(min_length=1, max_length=128)]
) -> ThreadDetail:
    """Every decision and every send attempt on one thread.

    An empty result is a 200 with empty lists, not a 404: "this box has never
    seen that thread" is a true and useful answer, and a thread id is something
    a person pastes in from a mail rather than something the API issued.
    """
    store = state.store_or_empty()
    if store is None:
        return ThreadDetail(thread_id=thread_id, history=[], sends=[], information=None)
    ask = store.information_request(thread_id)
    contact = store.contacts([thread_id]).get(thread_id)
    return ThreadDetail(
        thread_id=thread_id,
        history=[to_thread(record, contact) for record in store.history(thread_id)],
        sends=[to_send(record) for record in store.sent_for_thread(thread_id)],
        information=to_information(ask) if ask else None,
        subject=_subject(contact),
        partner_email=_email(contact),
        reviews=[_review_out(review) for review in store.reviews_for(thread_id)],
    )


@router.post(
    "/{thread_id}/reviews",
    response_model=ReviewOut,
    summary="Mark one sent reply right or wrong",
)
def review_reply(
    state: State,
    user: CurrentUser,
    thread_id: Annotated[str, Path(min_length=1, max_length=128)],
    review: ReviewIn,
) -> ReviewOut:
    """Record a person's verdict on a reply the bot sent (owner, 2026-10-07).

    The second route here that writes, after ``POST /runs``, and the narrower:
    it writes one row of ``reply_review`` and nothing else -- it cannot send,
    arm, or change a decision. A 404 when the message is not a reply this box
    sent on this thread, so a verdict can never be filed against nothing.
    """
    store = state.store_or_empty()
    if store is None:
        raise ApiError(404, "not_found", "no state store on this box")
    recorded = store.record_review(
        thread_id,
        review.provider_message_id,
        review.verdict,
        note=redact(review.note),
        reviewer=user or "",
    )
    if recorded is None:
        raise ApiError(404, "not_found", "no reply sent on this thread with that message id")
    return _review_out(recorded)


def _review_out(record) -> ReviewOut:
    return ReviewOut(
        provider_message_id=record.provider_message_id,
        verdict=record.verdict,
        note=record.note,
        reviewer=record.reviewer,
        reviewed_at=record.reviewed_at,
    )
