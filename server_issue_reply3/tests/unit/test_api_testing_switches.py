"""The dashboard can see whether this box calls the EPS API -- and cannot change it.

BUG-API-001. `/health` and `/api/v1/config` report the switches the way the
send switches are reported: production is the **conjunction** with
`EXECUTE_FREE_APIS`, because that is how the gate reads it, and a chip reading
the production flag alone would show green on a box that calls nothing.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from app.api.factory import create_app
from app.config.settings import Settings
from tests.unit.test_api import ROOT, env_mapping


def _client(tmp_path, **env) -> TestClient:
    return TestClient(create_app(Settings.from_mapping(env_mapping(tmp_path, **env)), cwd=ROOT))


@pytest.mark.parametrize(
    ("staging", "production", "armed", "production_armed"),
    [
        ("0", "0", False, False),
        ("1", "0", True, False),
        ("0", "1", False, False),  # production alone calls nothing
        ("1", "1", True, True),
    ],
)
@pytest.mark.parametrize("route", ["/health", "/api/v1/config"])
def test_both_routes_report_the_conjunction(
    tmp_path, route, staging, production, armed, production_armed
):
    body = _client(
        tmp_path, EXECUTE_FREE_APIS=staging, EXECUTE_FREE_APIS_PRODUCTION=production
    ).get(route).json()
    assert body["api_testing_armed"] is armed
    assert body["api_testing_production_armed"] is production_armed


def test_the_callable_count_is_the_policy_s(tmp_path):
    from app.execution.policy import load

    body = _client(tmp_path).get("/health").json()
    assert body["api_testing_callable"] == load().counts()["executable"]


def test_the_api_imports_only_the_policy_loader_from_execution():
    """Nothing reachable over HTTP holds the gate, the runner or the transport."""
    for path in Path("app/api").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(
                "app.execution"
            ):
                assert node.module == "app.execution.policy", (path, node.module)
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith("app.execution") for a in node.names), path


def test_no_request_can_arm_api_testing(tmp_path):
    """The switches are settings on the box. No route accepts them."""
    client = _client(tmp_path)
    for route in ("/health", "/api/v1/config"):
        for method in (client.post, client.put, client.patch):
            assert method(route, json={"api_testing_armed": True}).status_code in (404, 405)
    assert client.get("/health").json()["api_testing_armed"] is False
