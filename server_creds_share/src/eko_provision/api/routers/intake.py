"""``/intake`` -- every candidate message seen, and what became of it.

This is the ledger that exists because an unreadable approval used to write **nothing anywhere**:
``parse_approval`` returns ``None`` before ``store.begin()`` is reached, so there was no request row
and no processed-messages row, only a log line. Combined with a seven-day poll window, a real
approval became indistinguishable from a quiet week, and CSP 40790001 sat in that state until
somebody found it by accident.

Two filters here matter more than the rest. ``needs_human=true`` is the **work queue** -- unparsed
or quarantined, and not yet resolved -- and it is ordered oldest-first, because the mail nearest to
falling out of the poll window is the one to look at. Everything else is a feed and reads
newest-first.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Path, Query

from ...intake import Outcome as IntakeOutcome
from ..deps import Paging, State
from ..paging import Page
from ..problems import not_found
from ..schemas import IntakeOut, ResolveBody, intake_out

router = APIRouter(prefix="/intake", tags=["intake"])

MessageId = Annotated[str, Path(min_length=1, max_length=64, description="the Gmail message id")]


@router.get("", response_model=Page[IntakeOut], summary="The intake ledger, filtered")
def list_intake(
    state: State,
    paging: Paging,
    outcome: Annotated[IntakeOutcome | None, Query(description="parsed|unparsed|ignored|quarantined")] = None,
    needs_human: Annotated[
        bool | None,
        Query(description="true = the work queue: unresolved unparsed/quarantined mail, oldest first"),
    ] = None,
    q: Annotated[str | None, Query(max_length=200, description="substring of subject, sender or id")] = None,
) -> Page[IntakeOut]:
    if not state.intake_present:
        return Page.build([], total=0, page=paging.page, page_size=paging.page_size)
    rows, total = state.ledger().query(
        outcome=outcome,
        needs_human=needs_human,
        search=q,
        limit=paging.limit,
        offset=paging.offset,
    )
    return Page.build(
        [intake_out(r) for r in rows], total=total, page=paging.page, page_size=paging.page_size
    )


@router.get("/{message_id}", response_model=IntakeOut, summary="One ledger row")
def get_intake(state: State, message_id: MessageId) -> IntakeOut:
    row = state.ledger_or_404().get(message_id)
    if row is None:
        raise not_found(f"no intake row for message {message_id}")
    return intake_out(row)


@router.post(
    "/{message_id}/resolve",
    response_model=IntakeOut,
    summary="Mark an unreadable mail as dealt with by hand",
)
def resolve(
    state: State,
    message_id: MessageId,
    # Optional body: resolving with no note is the common case, and requiring `{}` to be posted
    # would make the simplest operator action the fiddliest one.
    body: Annotated[ResolveBody | None, Body()] = None,
) -> IntakeOut:
    """Clear one row from the work queue, so it stops holding ``/health`` degraded.

    **The outcome is left alone.** A resolved row keeps its ``unparsed`` outcome: the mail really
    was unreadable, and rewriting that would erase the evidence of the parser gap that caused it.
    Only ``resolved_at`` moves.

    Per-message, and deliberately no bulk form -- ``cli intake-resolve`` has none either. A bulk
    clear turns the ledger back into the silence it was built to replace.

    Note the row **stays a live candidate** afterwards: ``unprocessed()`` filters on
    ``processed_messages`` alone, so fixing the parser still clears the backlog by itself.
    """
    ledger = state.ledger_or_404()
    if ledger.get(message_id) is None:
        raise not_found(f"no intake row for message {message_id}")
    return intake_out(ledger.resolve(message_id, note=body.note if body else None))
