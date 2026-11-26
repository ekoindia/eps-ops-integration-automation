"""FastAPI surface: the dashboard API, the operator actions, and the legacy routes.

    uvicorn eko_provision.api:app --host 127.0.0.1 --port 8080

This was one module and is now a package; the import path is unchanged, and the response models
that ``tests/unit/test_api.py`` reaches for are re-exported here so ``from eko_provision.api import
RequestDetail`` still resolves.

**The design constraint that shapes all of it: the API must never expose a secret** (spec §5). The
state store's rows are not returned directly -- they carry ``password_fingerprint`` and
``user_key_fingerprint``, and while a truncated SHA-256 is not reversible, publishing a fingerprint
over HTTP still lets a caller confirm a guess. Every response model in ``schemas.py`` therefore
lists its fields explicitly rather than dumping a row, so a column added to the table cannot leak by
default. Draft ids and Gmail message ids are demoted to booleans for the same reason: each is a
handle into a real mailbox, and "does it exist" / "did it go out" is the whole operational question.

Authentication is a bearer token signed with ``JWT_SECRET`` on every route but ``/health`` and the
login route. It may be empty -- correct for a loopback bind behind nginx -- but
``Config.require_api_auth()`` refuses to start on a non-loopback bind with no secret, judged on the
address uvicorn actually binds (see ``__getattr__``).
"""

from __future__ import annotations

from ..config import Config, served_bind_host
from .factory import create_app
from .paging import Page
from .schemas import (
    ActivityEntry,
    ConfigOut,
    HealthResponse,
    IntakeOut,
    MetaOut,
    RequestDetail,
    RequestSummary,
    RunResult,
    StatsOut,
    TransitionEntry,
    WhitelistOut,
)

__all__ = [
    "ActivityEntry",
    "ConfigOut",
    "HealthResponse",
    "IntakeOut",
    "MetaOut",
    "Page",
    "RequestDetail",
    "RequestSummary",
    "RunResult",
    "StatsOut",
    "TransitionEntry",
    "WhitelistOut",
    "app",
    "create_app",
]

def __getattr__(name: str) -> object:
    """Build ``app`` on first access, not at import.

    ``uvicorn eko_provision.api:app`` still works -- uvicorn imports the module and reads the
    attribute, which is exactly what this intercepts -- and a missing ``.env`` still fails at
    startup naming the variable, because that is when uvicorn touches it.

    **Why lazy rather than eager.** The old module-level ``app = create_app()`` read the
    environment as a side effect of *importing the package*, so ``from eko_provision.api import
    create_app`` in a test module triggered a full ``Config.load()`` against the developer's real
    ``.env``. In the combined repo that was invisible: a ``.env`` was always present, so nobody
    noticed the import was doing it. In a fresh checkout the whole suite becomes uncollectable --
    which is the exact coupling ``conftest.py`` exists to prevent, since every test builds its
    Config from an explicit mapping precisely so no test can be influenced by, or leak, a real
    credential.

    **The module is ``factory.py``, not ``app.py``, and that rename is what makes this work at
    all.** A module-level ``__getattr__`` fires only when normal attribute lookup fails -- and
    importing a submodule *binds it on its parent package*, so while the factory lived in
    ``app.py`` the name ``app`` resolved to the **module** and this function was never reached.
    The eager ``app = create_app()`` had been hiding that by overwriting the binding; removing it
    left ``uvicorn ...api:app`` handing uvicorn a module, which fails per request with
    ``TypeError: 'module' object is not callable`` rather than at startup. Nothing in the suite
    caught it: every test imports ``create_app`` directly and none goes through ``:app``.
    ``test_the_asgi_entry_point_is_callable`` does now.
    """
    if name == "app":
        cfg = Config.load()
        bound = served_bind_host()
        if bound is not None and bound != cfg.api.host:
            # H3: the guard read `API_HOST` from .env while uvicorn bound its own `--host`, so
            # `uvicorn eko_provision.api:app --host 0.0.0.0` with an empty JWT_SECRET started
            # silently and served every partner's provisioning state to the network. The bound
            # address is the one that matters, so it is the one the guard is given.
            cfg = cfg.model_copy(update={"api": cfg.api.model_copy(update={"host": bound})})
        return create_app(cfg)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

