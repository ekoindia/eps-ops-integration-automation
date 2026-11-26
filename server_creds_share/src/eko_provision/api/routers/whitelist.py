"""``/whitelist-requests`` -- IPs that arrived after onboarding.

A partner with no IP ready at onboarding gets an account with no Referrer Filters, and writes in
weeks later. That mail is not an approval and its CSP row is already ``COMPLETED``, so it belongs to
neither of the tables beside it -- hence ``whitelist_requests``, keyed on the **Gmail message id**.
The unit of work is one request mail: the same partner may legitimately send three over a year,
which is precisely what INV-2 forbids for provisioning.

Read-only, and that is not an omission. Adding a filter is an **access control** change -- whoever
holds that address can call the API -- and it runs behind ``ALLOW_IP_WHITELIST``, which is ``0``
everywhere including the rack. ``bin/whitelist_ip.py`` is the tool for it, dry-run by default. An
HTTP button that grants API access to an address is not a thing this API offers.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query

from ..deps import Paging, State
from ..paging import Page
from ..problems import not_found
from ..schemas import WhitelistOut, whitelist_out
from .meta import WHITELIST_OUTCOMES

router = APIRouter(prefix="/whitelist-requests", tags=["whitelist"])


@router.get("", response_model=Page[WhitelistOut], summary="Whitelist requests, newest first")
def list_whitelist(
    state: State,
    paging: Paging,
    csp_code: Annotated[str | None, Query(max_length=32)] = None,
    outcome: Annotated[
        str | None, Query(description="|".join(WHITELIST_OUTCOMES))
    ] = None,
) -> Page[WhitelistOut]:
    if not state.state_present:
        return Page.build([], total=0, page=paging.page, page_size=paging.page_size)
    rows, total = state.store().query_whitelist_requests(
        csp_code=csp_code, outcome=outcome, limit=paging.limit, offset=paging.offset
    )
    return Page.build(
        [whitelist_out(r) for r in rows], total=total, page=paging.page, page_size=paging.page_size
    )


@router.get("/{message_id}", response_model=WhitelistOut, summary="One whitelist request")
def get_whitelist(
    state: State,
    message_id: Annotated[str, Path(min_length=1, max_length=64)],
) -> WhitelistOut:
    row = state.store_or_404().whitelist_request(message_id)
    if row is None:
        raise not_found(f"no whitelist request recorded for message {message_id}")
    return whitelist_out(row)
