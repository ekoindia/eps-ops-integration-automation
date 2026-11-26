"""``/sends`` -- the send lifecycle, and the backlog nothing will touch again.

``/sends/backlog`` is the one route here worth having on a screen by itself. It
is the cost of claiming a send *before* making it: an ambiguous provider
result, a row a crashed process left ``IN_PROGRESS``, or one the provider
refused twice. Each is one partner who is not being answered, none of them
resolves itself, and the only thing that resolves any of them is a person
reading the mailbox.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import Paging, State
from app.api.paging import Page
from app.api.routers.threads import to_send
from app.api.schemas import SendOut

router = APIRouter(prefix="/sends", tags=["sends"])


@router.get("", response_model=Page[SendOut], summary="Send attempts, newest first")
def list_sends(
    state: State,
    paging: Paging,
    status: Annotated[
        str | None, Query(description="IN_PROGRESS | SENT | FAILED | AMBIGUOUS")
    ] = None,
    thread_id: Annotated[str | None, Query(max_length=128)] = None,
) -> Page[SendOut]:
    store = state.store_or_empty()
    if store is None:
        return Page.build([], total=0, page=paging.page, page_size=paging.page_size)
    records, total = store.list_sends(
        status=status, thread_id=thread_id, limit=paging.limit, offset=paging.offset
    )
    return Page.build(
        [to_send(record) for record in records],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


@router.get(
    "/backlog",
    response_model=list[SendOut],
    summary="Sends nothing automatic will touch again",
)
def backlog(state: State) -> list[SendOut]:
    """Not paged, on purpose. A backlog long enough to need a pager is an
    incident, and the answer to it is not a second page."""
    store = state.store_or_empty()
    if store is None:
        return []
    return [to_send(record) for record in store.sends_needing_a_human()]
