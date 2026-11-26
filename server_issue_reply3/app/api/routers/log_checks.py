"""``/log-checks`` -- threads whose logs our team should read (owner, 2026-10-08).

Every staff notice already says "Check our server logs: YES / not needed" and
what to search them by (`pipeline.escalation_facts`). The notice body is never
stored, so until now that answer reached the people on the notice list and
nobody else. `orchestrator._remember_log_check` keeps it in `log_check`, and
this router serves it.

**No credential value.** The search keys served are the call time, the
`client_ref_id` and the API path. Which of `initiator_id`, `user_code` and
`developer_key` the partner wrote is served by **name** only; the values are in
the staff notice, which goes only to `@eko.co.in`.

**Marking a thread checked is not the dismiss flag `/threads/waiting` forbids.**
It says a person has read our logs, and nothing else: it does not touch
`processed_thread`, so a partner still waiting on a reply stays on the waiting
list until somebody answers them.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query

from app.api import outcomes
from app.api.deps import CurrentUser, State
from app.api.problems import ApiError
from app.api.schemas import LogCheckIn, LogCheckOut, LogSearchOut
from app.config.masking import redact
from app.pipeline.escalation import TITLE, Issue
from app.storage.state import LogCheckRecord, ThreadContact

router = APIRouter(prefix="/log-checks", tags=["log-checks"])

LogCheckState = Literal["open", "checked", "all"]


def _title(issue: str) -> str:
    try:
        return TITLE[Issue(issue)]
    except (KeyError, ValueError):
        return issue


def to_log_check(record: LogCheckRecord, contact: ThreadContact | None) -> LogCheckOut:
    return LogCheckOut(
        thread_id=record.thread_id,
        subject=redact(contact.subject) if contact and contact.subject else None,
        partner_email=contact.partner_email if contact and contact.partner_email else None,
        issue=record.issue,
        issue_title=_title(record.issue),
        outcome=record.outcome,
        meaning=outcomes.meaning(record.outcome),
        family=outcomes.family(record.outcome),
        reason=record.reason,
        search=LogSearchOut(
            call_time=record.call_time or None,
            call_time_exact=record.call_time_exact,
            # Partner-written, so through the redactor like the subject: a
            # pasted key in the wrong field must not reach a browser.
            client_ref_id=redact(record.client_ref_id) or None,
            api_path=redact(record.api_path) or None,
            credentials_in_notice=list(record.credentials_named),
        ),
        created_at=record.created_at,
        checked_at=record.checked_at,
        checked_by=(record.checked_by or None) if record.checked_at else None,
        note=(record.note or None) if record.checked_at else None,
    )


@router.get("", response_model=list[LogCheckOut], summary="Threads whose logs need reading")
def list_log_checks(
    state: State,
    status: Annotated[
        LogCheckState, Query(description="open (nobody has looked), checked, or all")
    ] = "open",
) -> list[LogCheckOut]:
    """The latest partner message on each thread that points at our side.

    Unpaged, for the reason `/threads/waiting` is: a queue long enough to need
    a pager is an incident. Newest first.
    """
    store = state.store_or_empty()
    if store is None:
        return []
    records = store.log_checks(status)
    contacts = store.contacts([record.thread_id for record in records])
    return [to_log_check(record, contacts.get(record.thread_id)) for record in records]


@router.post(
    "/{thread_id}", response_model=LogCheckOut, summary="Mark a thread's logs as checked"
)
def mark_checked(
    state: State,
    user: CurrentUser,
    thread_id: Annotated[str, Path(min_length=1, max_length=128)],
    body: LogCheckIn,
) -> LogCheckOut:
    """Record that a person has read our logs for this thread's latest message.

    Writes three columns of one `log_check` row and nothing else -- it cannot
    send, arm, or change a decision. A 404 when the thread's latest message
    needs no log check, so a mark is never filed against nothing. Marking
    again replaces the note.
    """
    store = state.store_or_empty()
    if store is None:
        raise ApiError(404, "not_found", "no state store on this box")
    record = store.mark_log_checked(thread_id, checked_by=user or "", note=redact(body.note))
    if record is None:
        raise ApiError(404, "not_found", "no log check is open on this thread")
    contact = store.contacts([thread_id]).get(thread_id)
    return to_log_check(record, contact)
