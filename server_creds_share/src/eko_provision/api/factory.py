"""The application factory.

Layout of the surface, and why it is in two halves:

* ``/health`` -- unauthenticated, because it is a liveness probe.
* ``/requests``, ``/requests/{code}``, ``/run`` -- the pre-dashboard routes, unchanged in shape and
  now behind the key. Deprecated in the schema, still working.
* ``/api/v1/*`` -- everything the dashboard needs: stats, requests, activity, intake, whitelist
  requests, runs and meta/config.

Three cross-cutting behaviours are installed here and nowhere else, so there is one place to read
them:

**No response is cacheable.** Every body on this API is partner provisioning state, and a browser
or an intermediate proxy holding a copy of it is a copy nobody is managing. ``Cache-Control:
no-store`` goes on everything rather than being remembered per route.

**Every request carries an id**, echoed as ``X-Request-ID`` and included in every error body, so a
dashboard can quote it and the matching log line can be found. An id supplied by the caller is
accepted -- that is how a trace survives a reverse proxy -- but it is length-capped and stripped of
anything but the characters an id needs, because it lands in log records.

**CORS is opt-in and never ``*``.** With a static bearer key in play, a wildcard origin would let
any page a browser happens to load read the entire store.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from ..config import Config
from ..logging_setup import get_logger, setup_logging
from . import problems
from .deps import AppState, Authorised
from .login_limit import LoginLimiter
from .routers import auth, health, intake, legacy, meta, requests, runs, whitelist
from .runner import Launcher, RunRegistry

log = get_logger(__name__)

TITLE = "Eko API credential provisioning"
DESCRIPTION = (
    "Operational API for the onboarding-approval pipeline. "
    "Every route except /health and /api/v1/auth/login needs a bearer token from "
    "POST /api/v1/auth/login when JWT_SECRET is set. No response ever carries a credential, "
    "a fingerprint, a draft id or a Gmail message id."
)

#: Characters allowed through from a caller-supplied request id. It ends up in log records, so it
#: is filtered rather than trusted -- a newline in a log line is how one record becomes two.
_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def create_app(
    cfg: Config | None = None,
    pipeline: Any | None = None,
    *,
    launcher: Launcher | None = None,
    cwd: Path | None = None,
) -> FastAPI:
    """Build the app. Every dependency is injectable so tests need no credentials."""
    configuration = cfg or Config.load()
    setup_logging(configuration.logging)
    # Refuses exactly one configuration: reachable from the network AND unauthenticated. A loopback
    # bind with no signing secret is the rack's working setup and stays allowed.
    configuration.require_api_auth()

    app = FastAPI(
        title=TITLE,
        version=meta.VERSION,
        description=DESCRIPTION,
        docs_url="/docs" if configuration.api.docs_enabled else None,
        redoc_url="/redoc" if configuration.api.docs_enabled else None,
        openapi_url="/openapi.json" if configuration.api.docs_enabled else None,
    )
    app.state.login_limiter = LoginLimiter()
    app.state.eko = AppState(
        cfg=configuration,
        runs=RunRegistry(configuration, launcher=launcher, cwd=cwd),
        pipeline=pipeline,
    )

    problems.install(app)
    _install_middleware(app, configuration)

    # Unauthenticated, at both addresses. A probe that needs a credential reports the credential's
    # health rather than the service's.
    app.include_router(health.router)
    app.include_router(health.router, prefix="/api/v1", include_in_schema=False)

    # The pre-dashboard routes, now behind the key so enabling auth does not leave a second,
    # unauthenticated door onto the same rows.
    app.include_router(legacy.router, dependencies=[Authorised])

    # Login is mounted OUTSIDE the authenticated router, not exempted from inside it: the one
    # route that cannot require a token should not depend on somebody remembering to exclude it.
    unauthenticated_v1 = APIRouter(prefix="/api/v1")
    unauthenticated_v1.include_router(auth.login_router)
    app.include_router(unauthenticated_v1)

    v1 = APIRouter(prefix="/api/v1", dependencies=[Authorised])
    v1.include_router(auth.router)
    v1.include_router(meta.router)
    v1.include_router(requests.router)
    v1.include_router(requests.activity)
    v1.include_router(intake.router)
    v1.include_router(whitelist.router)
    v1.include_router(runs.router)
    app.include_router(v1)

    log.info(
        "API ready",
        extra={
            "event": "api_started",
            "auth_enabled": configuration.api.auth_enabled,
            "cors_origins": len(configuration.api.cors_origins),
            "run_trigger_enabled": configuration.api.allow_run_trigger,
            "host": configuration.api.host,
            "port": configuration.api.port,
        },
    )
    return app


def _install_middleware(app: FastAPI, cfg: Config) -> None:
    if cfg.api.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(cfg.api.cors_origins),
            # Credentials off, deliberately. Authentication here is a header the dashboard sets
            # itself, not a cookie the browser attaches -- so nothing needs credentialed CORS, and
            # allowing it would make a stolen origin far more valuable.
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
        # Partner state, in a browser. Nothing here should sit in a cache anybody has to manage.
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"

        # The query string is deliberately absent from this line. Corpus search puts a partner's
        # own words there, and an access log is the one file nobody thinks of as holding mail.
        log.info(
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
