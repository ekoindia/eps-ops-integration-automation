"""What every route is handed: settings, the state store, the run registry.

Held on ``app.state`` and reached through a dependency rather than a module
global, so a test can build a second app with different settings in the same
process without the two fighting over one variable.

**The store is constructed per request, not held open.** ``StateStore`` opens a
connection per operation by design -- that is what lets an overlapping cron run
queue on the busy timeout instead of crashing -- so constructing one is cheap
and holding one buys nothing. It would also be wrong: FastAPI serves sync
routes from a threadpool, and a ``sqlite3`` connection is not safe across
threads.

**Absence is a first-class answer.** A box that has never processed a thread
has no ``data/app.sqlite3``, and ``StateStore.__init__`` would *create* one --
so the listing routes check for the file first and answer with an empty page.
Creating the store as a side effect of somebody opening a dashboard would be a
write performed by a read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Query, Request

from app.api.paging import PageParams
from app.api.problems import ApiError
from app.api.runner import RunRegistry
from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.pipeline.locking import is_locked
from app.storage.state import StateStore
from app.users import UserStore


@dataclass
class AppState:
    """Everything the routes share. One instance per app."""

    settings: Settings
    runs: RunRegistry
    #: Cached after the first successful load. The bundle is a pinned file that
    #: cannot change under a running process, and re-reading a 101-endpoint
    #: snapshot per request would be work performed for nothing.
    _registry: EndpointRegistry | None = field(default=None, repr=False)

    # -- paths -------------------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.settings.db_path

    @property
    def state_present(self) -> bool:
        return self.db_path.exists()

    @property
    def run_log_path(self) -> Path:
        return self.db_path.parent / "logs" / "runs.log"

    @property
    def lock_path(self) -> Path:
        return self.db_path.parent / ".pipeline.lock"

    @property
    def run_lock_held(self) -> bool:
        return is_locked(self.lock_path)

    # -- stores ------------------------------------------------------------
    def store(self) -> StateStore:
        return StateStore(self.db_path)

    def store_or_empty(self) -> StateStore | None:
        """The store, or ``None`` when this box has never decided anything."""
        return self.store() if self.state_present else None

    def registry(self) -> EndpointRegistry:
        """The documentation snapshot.

        Deliberately loaded on demand rather than at startup: a missing or
        malformed bundle must fail the routes that read it, not stop the API
        from serving state at all. On a box whose snapshot has gone missing,
        the dashboard is then the thing telling you so.
        """
        if self._registry is None:
            self._registry = EndpointRegistry.load(self.settings.bundle_path)
        return self._registry

    def users(self) -> UserStore:
        """Operator accounts. Constructing this CREATES the file if absent: an empty accounts
        database is a valid state the login route answers 401 from."""
        return UserStore(self.settings.api.auth_db_path)


def get_app_state(request: Request) -> AppState:
    state: AppState = request.app.state.eko
    return state


State = Annotated[AppState, Depends(get_app_state)]


def authorised(request: Request, state: State) -> str | None:
    """Router-level dependency. Applied to everything except ``/health`` and ``/auth/login``.

    Returns the signed-in address, or ``None`` when ``JWT_SECRET`` is empty and
    authentication is therefore off. Also stashed on ``request.state`` so a route under a
    router-level ``dependencies=[Authorised]`` can still name who is calling.
    """
    from app.api import security

    email = security.check(request, state.settings.api.jwt_secret)
    request.state.user_email = email
    return email


Authorised = Depends(authorised)

#: For a route that needs the caller's identity rather than just their right to be here.
CurrentUser = Annotated[str | None, Depends(authorised)]


def page_params(
    state: State,
    page: Annotated[int, Query(ge=1, description="1-based page number")] = 1,
    page_size: Annotated[
        int | None,
        Query(ge=1, description="rows per page; defaults to API_DEFAULT_PAGE_SIZE"),
    ] = None,
) -> PageParams:
    """Resolve paging against the configured limits.

    Over the maximum is a 422 rather than a silent trim: a page quietly capped
    at 200 rows looks exactly like a complete answer, and a caller iterating on
    ``has_next`` would still be correct while one reading ``items`` alone would
    not.
    """
    limit = state.settings.api.max_page_size
    size = page_size or state.settings.api.default_page_size
    if size > limit:
        raise ApiError(
            422,
            "validation_error",
            f"page_size {size} exceeds API_MAX_PAGE_SIZE ({limit})",
        )
    return PageParams(page=page, page_size=size)


Paging = Annotated[PageParams, Depends(page_params)]
