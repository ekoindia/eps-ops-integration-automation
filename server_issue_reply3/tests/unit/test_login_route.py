"""`POST /api/v1/auth/login`, which had no test at all -- and no limit (M12).

Every attempt burns 600k PBKDF2 iterations in a threadpool slot, for unknown emails too, and a
failure logged nothing. Now: a per-account failure window, a concurrency cap, and a log line.
"""

from __future__ import annotations

import logging

import pytest

fastapi = pytest.importorskip("fastapi", reason="the operator API is the optional `api` extra")
from fastapi.testclient import TestClient

from app.api.factory import create_app
from app.api.login_limit import LoginLimiter
from app.config.settings import Settings
from app.users import UserStore
from tests.unit.test_api import ROOT, env_mapping

SECRET = "test-signing-secret-long-enough-to-be-real"
ACCOUNT = "someone@example.invalid"
PASSWORD = "not-a-real-password"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(tmp_path, clock) -> TestClient:
    settings = Settings.from_mapping(
        env_mapping(tmp_path, JWT_SECRET=SECRET, AUTH_DB_PATH=str(tmp_path / "auth.sqlite3"))
    )
    UserStore(tmp_path / "auth.sqlite3").create(ACCOUNT, PASSWORD)
    app = create_app(settings, cwd=ROOT)
    app.state.login_limiter = LoginLimiter(clock=clock)
    return TestClient(app)


def _login(client: TestClient, password: str = PASSWORD, email: str = ACCOUNT):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def test_the_right_password_gets_a_token(client):
    response = _login(client)
    assert response.status_code == 200
    assert response.json()["access_token"]


def test_a_wrong_password_is_a_401_and_is_logged(client, caplog):
    caplog.set_level(logging.WARNING)
    assert _login(client, "wrong-password").status_code == 401
    refused = [r for r in caplog.records if getattr(r, "event", None) == "api_login_refused"]
    assert refused and refused[0].email == ACCOUNT  # type: ignore[attr-defined]
    assert all("wrong-password" not in r.getMessage() for r in caplog.records)


def test_five_failures_lock_the_account_even_for_the_right_password(client, clock):
    for _ in range(5):
        assert _login(client, "wrong-password").status_code == 401
    locked = _login(client)
    assert locked.status_code == 429
    assert locked.json()["code"] == "rate_limited"
    clock.now += 901  # the window passes
    assert _login(client).status_code == 200


def test_a_success_clears_the_count(client):
    for _ in range(4):
        _login(client, "wrong-password")
    assert _login(client).status_code == 200
    for _ in range(4):
        assert _login(client, "wrong-password").status_code == 401  # not locked


def test_the_lock_is_per_account(client):
    for _ in range(5):
        _login(client, "wrong-password")
    assert _login(client, "x", email="other@example.invalid").status_code == 401


def test_a_full_house_is_refused_before_any_hashing(client):
    client.app.state.login_limiter = LoginLimiter(max_concurrent=0)
    busy = _login(client)
    assert busy.status_code == 429
    assert busy.json()["code"] == "rate_limited"
