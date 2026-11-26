"""`POST /api/v1/auth/login` is rate limited (M12).

Every attempt burns 600k PBKDF2 iterations in a threadpool slot, for unknown emails too, and a
failure logged nothing. Now: a per-account failure window, a concurrency cap, and a log line.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from eko_provision.api.factory import create_app
from eko_provision.api.login_limit import LoginLimiter
from eko_provision.config import Config

from .test_api_v1 import ACCOUNT, PASSWORD, _authed_env, env  # noqa: F401  (env is a fixture)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(env: dict[str, str], tmp_path: Path, clock: Clock) -> TestClient:  # noqa: F811
    app = create_app(Config.load(env=_authed_env(env, tmp_path)))
    app.state.login_limiter = LoginLimiter(clock=clock)
    return TestClient(app)


def _login(client: TestClient, password: str = PASSWORD, email: str = ACCOUNT):  # type: ignore[no-untyped-def]
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def test_a_wrong_password_is_a_401_and_is_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="eko_provision")
    assert _login(client, "wrong-password").status_code == 401
    refused = [r for r in caplog.records if getattr(r, "event", None) == "api_login_refused"]
    assert refused and refused[0].email == ACCOUNT  # type: ignore[attr-defined]


def test_five_failures_lock_the_account_even_for_the_right_password(
    client: TestClient, clock: Clock
) -> None:
    for _ in range(5):
        assert _login(client, "wrong-password").status_code == 401
    locked = _login(client)
    assert locked.status_code == 429
    assert locked.json()["code"] == "rate_limited"
    clock.now += 901
    assert _login(client).status_code == 200


def test_a_success_clears_the_count(client: TestClient) -> None:
    for _ in range(4):
        _login(client, "wrong-password")
    assert _login(client).status_code == 200
    for _ in range(4):
        assert _login(client, "wrong-password").status_code == 401


def test_a_full_house_is_refused_before_any_hashing(client: TestClient) -> None:
    client.app.state.login_limiter = LoginLimiter(max_concurrent=0)  # type: ignore[attr-defined]
    assert _login(client).status_code == 429
