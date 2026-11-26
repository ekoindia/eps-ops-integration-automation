"""``/requests`` -- the provisioning table, and the one operator action on it.

The listing is paginated and filtered in SQL rather than in Python. That is not premature: the rack
carries a row per partner forever, ``transitions`` grows several rows per request, and a table that
loaded everything to slice the first fifty would get slower every week that the service works
correctly.

The whitelist history of a partner is a **separate** sub-resource rather than a field on the detail
body, and deliberately so: ``RequestDetail``'s field list is asserted against ``RequestRow`` by
``test_response_models_do_not_leak_new_state_columns``, which is the guard that makes accidental
exposure of a fingerprint impossible. Growing that model for convenience would mean widening the
guard, and the guard is worth more than the round trip.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query, status

from ...errors import ProvisionError
from ...models import Stage, normalise_csp_code
from ..deps import Paging, State
from ..paging import Page
from ..problems import bad_request, conflict, not_found
from ..schemas import (
    ActivityEntry,
    RequestDetail,
    RequestSummary,
    TransitionEntry,
    WhitelistOut,
    request_detail,
    request_summary,
    whitelist_out,
)

router = APIRouter(prefix="/requests", tags=["requests"])

CspCode = Annotated[str, Path(min_length=1, max_length=32, description="the CSP / Eko id")]


def _code(raw: str) -> str:
    """Normalise a path parameter through the SAME rule the parser uses.

    Imported, never re-implemented: two copies of the shape rule is how ``C7728001`` ends up
    accepted by one half of the system and quarantined by the other, and the shape here was already
    widened once from digits-only. A code that does not normalise is a 400 rather than a 404,
    because "that is not a CSP code" and "no such partner" are different answers.
    """
    normalised = normalise_csp_code(raw)
    if normalised is None:
        raise bad_request(
            f"{raw!r} is not shaped like a CSP/Eko id -- expected at least four alphanumerics "
            "with at least one digit"
        )
    return normalised


@router.get("", response_model=Page[RequestSummary], summary="Filtered, paginated requests")
def list_requests(
    state: State,
    paging: Paging,
    stage: Annotated[
        list[Stage] | None, Query(description="repeat to filter on several stages at once")
    ] = None,
    account_path: Annotated[
        str | None, Query(pattern="^(created|reused)$", description="did we create it or reuse it")
    ] = None,
    q: Annotated[str | None, Query(max_length=32, description="substring of the CSP code")] = None,
    created_after: Annotated[str | None, Query(description="ISO-8601, inclusive")] = None,
    created_before: Annotated[str | None, Query(description="ISO-8601, inclusive")] = None,
    has_error: Annotated[bool | None, Query(description="only rows carrying a last_error")] = None,
    sort: Annotated[str, Query(description="created_at|updated_at|completed_at|csp_code|attempts|stage")] = "created_at",
    order: Annotated[str, Query(pattern="^(asc|desc)$")] = "desc",
) -> Page[RequestSummary]:
    if not state.state_present:
        # An empty page, not a 404. A box that has provisioned nothing is a healthy box, and a
        # dashboard should draw an empty table rather than an error.
        return Page.build([], total=0, page=paging.page, page_size=paging.page_size)
    try:
        rows, total = state.store().query_requests(
            stages=tuple(stage or ()),
            account_path=account_path,
            search=q,
            created_after=created_after,
            created_before=created_before,
            has_error=has_error,
            sort=sort,
            descending=order == "desc",
            limit=paging.limit,
            offset=paging.offset,
        )
    except ProvisionError as e:
        raise bad_request(str(e)) from e
    return Page.build(
        [request_summary(r) for r in rows], total=total, page=paging.page, page_size=paging.page_size
    )


@router.get("/{csp_code}", response_model=RequestDetail, summary="One request, with its history")
def get_request(state: State, csp_code: CspCode) -> RequestDetail:
    code = _code(csp_code)
    store = state.store_or_404()
    row = store.get(code)
    if row is None:
        raise not_found(f"no request for CSP code {code}")
    return request_detail(row, store.transitions(code))


@router.get(
    "/{csp_code}/transitions",
    response_model=list[TransitionEntry],
    summary="One request's transitions, oldest first",
)
def get_transitions(state: State, csp_code: CspCode) -> list[TransitionEntry]:
    code = _code(csp_code)
    store = state.store_or_404()
    if store.get(code) is None:
        raise not_found(f"no request for CSP code {code}")
    return [TransitionEntry(**t) for t in store.transitions(code)]


@router.get(
    "/{csp_code}/whitelist-requests",
    response_model=list[WhitelistOut],
    summary="Standalone IP-whitelist requests from this partner, oldest first",
)
def get_whitelist_history(state: State, csp_code: CspCode) -> list[WhitelistOut]:
    code = _code(csp_code)
    store = state.store_or_404()
    return [whitelist_out(row) for row in store.whitelist_requests_for(code)]


@router.post(
    "/{csp_code}/revive",
    response_model=RequestDetail,
    status_code=status.HTTP_200_OK,
    summary="Move a PARKED request back to FAILED so the normal resume path takes over",
)
def revive(state: State, csp_code: CspCode) -> RequestDetail:
    """The one write this router offers, and it is deliberately the *only* one.

    ``PARKED -> FAILED`` is absent from ``state.LEGAL`` on purpose -- parking exists to stop the
    pipeline resuming something by itself, so the single edge out of it is an operator action. This
    endpoint is that action, and it does exactly what ``cli revive`` does: reset the attempt count
    and hand the row back to the resume path. It does not run anything.

    Per-code, and there is no bulk form, for the same reason ``cli intake-resolve`` has none: a
    bulk revive is how three broken requests become thirty-three browser launches against the shared
    3scale account.
    """
    code = _code(csp_code)
    store = state.store_or_404()
    row = store.get(code)
    if row is None:
        raise not_found(f"no request for CSP code {code}")
    if row.stage is not Stage.PARKED:
        raise conflict(
            f"cannot revive {code}: it is {row.stage.value}, not PARKED. Only a parked request "
            "needs reviving; a BLOCKED one clears by opening the gate in .env and re-running."
        )
    revived = store.revive(code)
    return request_detail(revived, store.transitions(code))


activity = APIRouter(prefix="/activity", tags=["activity"])


@activity.get("", response_model=Page[ActivityEntry], summary="Transitions across every request")
def list_activity(
    state: State,
    paging: Paging,
    csp_code: Annotated[str | None, Query(max_length=32)] = None,
) -> Page[ActivityEntry]:
    """The feed a dashboard opens with: what has this service been doing?

    Nothing could answer that before -- ``transitions`` was reachable only one partner at a time.
    Ordered by the autoincrement rather than by ``at``, because two transitions inside the same
    microsecond are ordinary during a resume and only the id keeps them in the order they happened.
    """
    if not state.state_present:
        return Page.build([], total=0, page=paging.page, page_size=paging.page_size)
    rows, total = state.store().recent_transitions(
        csp_code=_code(csp_code) if csp_code else None,
        limit=paging.limit,
        offset=paging.offset,
    )
    return Page.build(
        [ActivityEntry(**row) for row in rows],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )
