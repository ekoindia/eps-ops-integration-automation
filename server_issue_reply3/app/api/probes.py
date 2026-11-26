"""What the dashboard may know about API testing. Read-only, by construction.

Imports only the policy *loader* from `app.execution` -- never the gate, the
runner or the transport -- so nothing reachable over HTTP can make a call,
and `test_execution_boundary` holds that.
"""

from __future__ import annotations

from app.config.settings import Settings
from app.execution.policy import PolicyError, load


def api_testing_switches(settings: Settings) -> dict[str, object]:
    try:
        callable_count: int | None = load().counts()["executable"]
    except (PolicyError, OSError):
        callable_count = None
    return {
        "api_testing_armed": settings.execute_free_apis,
        # The conjunction: production is called only when both are on.
        "api_testing_production_armed": (
            settings.execute_free_apis and settings.execute_free_apis_production
        ),
        "api_testing_callable": callable_count,
    }
