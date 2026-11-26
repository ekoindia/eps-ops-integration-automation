"""The application factory.

Layout of the surface:

* ``/health`` -- unauthenticated, because it is a liveness probe. Served at
  both ``/health`` and ``/api/v1/health``.
* ``/api/v1/*`` -- everything else, behind the key: meta, config, stats,
  threads, sends, endpoints and runs.

Three cross-cutting behaviours are installed here and nowhere else, so there is
one place to read them:

**No response is cacheable.** Every body on this API is decision state about
partner tickets, and a browser or intermediate proxy holding a copy of it is a
copy nobody is managing. ``Cache-Control: no-store`` goes on everything rather
than being remembered per route.

**Every request carries an id**, echoed as ``X-Request-ID`` and included in
every error body, so a dashboard can quote one and the matching log line can be
found. A caller-supplied id is accepted -- that is how a trace survives a
reverse proxy -- but it is length-capped and stripped of anything but the
characters an id needs, because it lands in log records and a newline in a log
line is how one record becomes two.

**CORS is opt-in and never ``*``.** With a static bearer key in play, a
wildcard origin would let any page a browser happens to load read every
decision this box has made.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api import problems
from app.api.deps import AppState, Authorised
from app.api.login_limit import LoginLimiter
from app.api.routers import (
    auth,
    categories,
    endpoints,
    health,
    log_checks,
    meta,
    runs,
    sends,
    threads,
)
from app.api.runner import Launcher, RunRegistry
from app.config.settings import Settings

logger = logging.getLogger(__name__)

TITLE = "EPS partner issue diagnosis"
DESCRIPTION = (
    "Operational API for the ticket-diagnosis pipeline. Every route except /health needs the "
    "bearer token from POST /api/v1/auth/login when JWT_SECRET is set. No response ever "
    "carries a credential, a reply body or a "
    "partner email address."
)

#: Characters allowed through from a caller-supplied request id.
_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def create_app(
    settings: Settings | None = None,
    *,
    env_path: str = ".env",
    launcher: Launcher | None = None,
    cwd: Path | None = None,
) -> FastAPI:
    """Build the app. Every dependency is injectable, so tests need no credentials."""
    configuration = settings or Settings.load(env_path)
    # Refuses exactly one configuration: reachable from the network AND
    # unauthenticated. A loopback bind with no key stays allowed.
    configuration.api.require_auth()

    app = FastAPI(
        title=TITLE,
        version=health.VERSION,
        description=DESCRIPTION,
        docs_url="/docs" if configuration.api.docs_enabled else None,
        redoc_url="/redoc" if configuration.api.docs_enabled else None,
        openapi_url="/openapi.json" if configuration.api.docs_enabled else None,
    )
    app.state.login_limiter = LoginLimiter()
    app.state.eko = AppState(
        settings=configuration,
        runs=RunRegistry(env_path=env_path, cwd=cwd, launcher=launcher),
    )

    problems.install(app)
    _install_middleware(app, configuration)

    # Unauthenticated, at both addresses. A probe that needs a credential
    # reports the credential's health rather than the service's.
    app.include_router(health.router)
    app.include_router(health.router, prefix="/api/v1", include_in_schema=False)

    # Login is mounted OUTSIDE the authenticated router, not exempted from inside it:

    # the one route that cannot require a token should not depend on somebody

    # remembering to exclude it.

    unauthenticated_v1 = APIRouter(prefix="/api/v1")

    unauthenticated_v1.include_router(auth.login_router)

    app.include_router(unauthenticated_v1)


    v1 = APIRouter(prefix="/api/v1", dependencies=[Authorised])
    v1.include_router(auth.router)
    v1.include_router(meta.router)
    v1.include_router(threads.router)
    v1.include_router(log_checks.router)
    v1.include_router(categories.router)
    v1.include_router(sends.router)
    v1.include_router(endpoints.router)
    v1.include_router(runs.router)
    app.include_router(v1)

    logger.info(
        "API ready",
        extra={
            "event": "api_started",
            "auth_enabled": configuration.api.auth_enabled,
            "cors_origins": len(configuration.api.cors_origins),
            "run_trigger_enabled": configuration.api.allow_run_trigger,
            "send_armed": configuration.send_replies,
            "host": configuration.api.host,
            "port": configuration.api.port,
        },
    )
    return app


def _install_middleware(app: FastAPI, settings: Settings) -> None:
    if settings.api.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.api.cors_origins),
            # Credentials off, deliberately. Authentication here is a header the
            # dashboard sets itself, not a cookie the browser attaches -- so
            # nothing needs credentialed CORS, and allowing it would make a
            # stolen origin far more valuable.
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
            max_age=600,
        )

    @app.middleware("http")
    async def _observability(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        supplied = _ID_SAFE.sub("", request.headers.get("X-Request-ID", ""))[:64]
        request_id = supplied or uuid.uuid4().hex[:16]
        request.state.request_id = request_id

        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000

        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"

        # The query string is deliberately absent from this line: an endpoint
        # search puts free text there, and an access log is the one file nobody
        # thinks of as holding a partner's words.
        logger.info(
            "api request",
            extra={
                "event": "api_request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "ms": round(elapsed_ms, 1),
            },
        )
        return response
