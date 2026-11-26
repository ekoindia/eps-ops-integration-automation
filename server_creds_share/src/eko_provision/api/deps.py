"""What every route is handed: config, the two stores, the run registry.

Held on ``app.state`` and reached through a dependency rather than through a module global, so a
test can build a second app with a different configuration in the same process without the two
fighting over one variable.

**Stores are constructed per request, not held open.**  ``StateStore`` and ``IntakeLedger`` both
open a connection per operation by design -- that is what lets an overlapping cron run queue on the
busy timeout instead of crashing -- so constructing one is cheap and holding one buys nothing. It
would also be wrong: FastAPI serves sync routes from a threadpool, and a shared ``sqlite3``
connection is not safe across threads.

**Absence is a first-class answer.**  A box that has never processed an approval has no
``provisioning.sqlite3``, and ``StateStore.__init__`` would *create* one -- so the listing routes
check for the file first and answer with an empty page. Creating the store as a side effect of
somebody opening a dashboard would be a write performed by a read.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, Query, Request

from ..config import Config
from ..intake import IntakeLedger
from ..runlock import is_run_in_progress
from ..state import StateStore
from ..users import UserStore
from . import security
from .paging import PageParams
from .problems import not_found
from .runner import RunRegistry


@dataclass
class AppState:
    """Everything the routes share. One instance per app."""

    cfg: Config
    runs: RunRegistry
    #: Injected only by tests and by the legacy ``POST /run``; production builds one on demand so a
    #: box with no Gmail token can still serve every read route.
    pipeline: Any | None = None

    # -- stores --------------------------------------------------------------------------------

    @property
    def state_db_path(self) -> Path:
        return self.cfg.pipeline.state_db_path

    @property
    def state_present(self) -> bool:
        return self.state_db_path.exists()

    @property
    def intake_present(self) -> bool:
        return self.cfg.pipeline.intake_db_path.exists()

    def store(self) -> StateStore:
        return StateStore(self.state_db_path, max_attempts=self.cfg.pipeline.max_attempts)

    def ledger(self) -> IntakeLedger:
        return IntakeLedger(self.cfg.pipeline.intake_db_path)

    def users(self) -> UserStore:
        """Operator accounts. Constructing this CREATES the file if it is absent, unlike the
        two stores above -- an empty accounts database is a valid state that the login route
        answers 401 from, whereas an absent provisioning store is a fact about the box."""
        return UserStore(self.cfg.api.auth_db_path)

    def store_or_404(self) -> StateStore:
        if not self.state_present:
            raise not_found("no state store yet -- nothing has been provisioned on this box")
        return self.store()

    def ledger_or_404(self) -> IntakeLedger:
        if not self.intake_present:
            raise not_found("no intake ledger yet -- no mail has been seen on this box")
        return self.ledger()

    # -- derived facts -------------------------------------------------------------------------

    @property
    def run_in_progress(self) -> bool:
        return is_run_in_progress(self.state_db_path)

    def build_pipeline(self) -> Any:
        """The production pipeline, built on demand.

        Deliberately NOT built at startup: it needs a Gmail token, and a missing token must fail the
        one route that needs one rather than stopping the API from serving state at all. That
        ordering matters on a box where the token has expired -- the dashboard is then the thing
        telling you so.
        """
        if self.pipeline is not None:
            return self.pipeline
        from ..gmail.api import GmailApi
        from ..gmail.auth import build_service
        from ..pipeline import Pipeline, db_factory

        self.cfg.require_gmail()
        port = GmailApi(
            build_service(self.cfg.gmail, for_sending=self.cfg.email.allow_email_send)
        )
        return Pipeline(
            self.cfg,
            self.store(),
            port,
            lambda: db_factory(self.cfg),
            provisioner=None,
            intake=IntakeLedger(self.cfg.pipeline.intake_db_path),
        )


def get_app_state(request: Request) -> AppState:
    state: AppState = request.app.state.eko
    return state


State = Annotated[AppState, Depends(get_app_state)]


def authorised(request: Request, state: State) -> str | None:
    """Router-level dependency. Applied to everything except ``/health`` and ``/auth/login``.

    Returns the signed-in address, or ``None`` when ``JWT_SECRET`` is empty and
    authentication is therefore off. It is also stashed on ``request.state`` so a route
    that did not declare the dependency itself -- everything under a router-level
    ``dependencies=[Authorised]`` -- can still name who is calling.
    """
    secret = state.cfg.api.jwt_secret
    email = security.check(request, secret.get_secret_value() if secret else None)
    request.state.user_email = email
    return email


Authorised = Depends(authorised)

#: For a route that needs the caller's identity rather than just their right to be here.
CurrentUser = Annotated[str | None, Depends(authorised)]


def page_params(
    state: State,
    page: Annotated[int, Query(ge=1, description="1-based page number")] = 1,
    page_size: Annotated[
        int | None, Query(ge=1, description="rows per page; defaults to API_DEFAULT_PAGE_SIZE")
    ] = None,
) -> PageParams:
    """Resolve paging against the configured limits.

    Over the maximum is a 422 rather than a silent trim: a page quietly capped at 200 rows looks
    exactly like a complete answer, and a caller iterating on ``has_next`` would still be correct
    while a caller reading ``items`` alone would not.
    """
    limit = state.cfg.api.max_page_size
    size = page_size or state.cfg.api.default_page_size
    if size > limit:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=422,
            detail=f"page_size {size} exceeds API_MAX_PAGE_SIZE ({limit})",
        )
    return PageParams(page=page, page_size=size)


Paging = Annotated[PageParams, Depends(page_params)]
