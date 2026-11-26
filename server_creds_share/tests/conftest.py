"""Shared fixtures.

Every test builds its Config from ``valid_env`` -- an explicit mapping -- so no test can be
influenced by the developer's real ``.env`` or by the process environment.  That matters here
more than usual: a test that accidentally read the live ``.env`` would both pass for the wrong
reason and put a production credential into pytest's output on failure.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from eko_provision.config import Config
from eko_provision.intake import IntakeLedger
from eko_provision.logging_setup import reset_logging
from eko_provision.models import CspRecord, IncomingMessage
from eko_provision.redact import REDACTOR
from eko_provision.state import StateStore

#: A recognisable, high-entropy string that must never appear in a log, artifact, or db file.
SENTINEL = "SENTINEL-a1b2c3d4-DO-NOT-LEAK"


@pytest.fixture(autouse=True)
def _clean_redactor() -> Iterator[None]:
    """Registrations must not leak between tests -- a secret registered in one test would
    otherwise redact an unrelated assertion in the next."""
    REDACTOR.reset()
    yield
    REDACTOR.reset()


@pytest.fixture(autouse=True)
def _clean_logging() -> Iterator[None]:
    reset_logging()
    yield
    reset_logging()


@pytest.fixture
def valid_env() -> dict[str, str]:
    """A complete, syntactically valid environment with obviously-fake credentials."""
    return {
        "GMAIL_ACCOUNT": "eps.support@eko.co.in",
        "GMAIL_CLIENT_ID": "123456789012-testclientid.apps.googleusercontent.com",
        "GMAIL_CLIENT_SECRET": "GOCSPX-test-client-secret-value",
        "GMAIL_CLIENT_SECRETS_PATH": "",
        "GMAIL_TOKEN_PATH": ".secrets/gmail_token.json",
        "APPROVAL_SENDER": "onboarding.teamsupport@eko.co.in",
        "GMAIL_SEARCH_WINDOW": "7d",
        "POLL_INTERVAL_SECONDS": "300",
        "SSH_BASTION_HOST": "198.51.100.10",
        "SSH_BASTION_PORT": "22022",
        "SSH_BASTION_USER": "deploy",
        "SSH_BASTION_KEY_PATH": "",
        "SSH_BASTION_PASSWORD": "bastion-test-pw",
        "SSH_INTERNAL_HOST": "10.0.0.5",
        "SSH_INTERNAL_PORT": "22",
        "SSH_INTERNAL_USER": "deploy",
        "SSH_INTERNAL_KEY_PATH": "",
        "SSH_INTERNAL_PASSWORD": "internal-test-pw",
        "SSH_CONNECT_TIMEOUT_SECONDS": "20",
        "DB_TRANSPORT": "tunnel",
        "MYSQL_HOST": "127.0.0.1",
        "MYSQL_PORT": "3306",
        "MYSQL_USER": "deploy",
        "MYSQL_PASSWORD": "mysql-test-pw#with-hash",
        "MYSQL_DATABASE": "ekodb_icici",
        "MYSQL_CONNECT_TIMEOUT_SECONDS": "20",
        "MYSQL_READ_ONLY": "1",
        "THREESCALE_ADMIN_URL": "https://example-admin.3scale.net/",
        "THREESCALE_USERNAME": "admin@example.com",
        "THREESCALE_PASSWORD": "threescale-test-pw",
        "THREESCALE_PASSWORD_LENGTH": "15",
        "HEADED": "0",
        "BROWSER_TIMEOUT_MS": "30000",
        "TRACE_ON_FAILURE": "1",
        "ARTIFACT_DIR": "artifacts",
        "BROWSER_MAX_ATTEMPTS": "3",
        "STATE_DB_PATH": "state/provisioning.sqlite3",
        "INTAKE_DB_PATH": "state/intake.sqlite3",
        "DRY_RUN": "0",
        "MAX_ATTEMPTS": "3",
        "CREDENTIALS_SUBJECT": "Production Credentials for Eko API",
        "PRODUCTION_BASE_URL": "https://api.eko.in:25002/ekoicici",
        "DEVELOPER_PORTAL_URL": "https://eps.eko.in/docs",
        "AUTH_GUIDE_URL": "https://eps.eko.in/docs/how-auth-works",
        "POSTMAN_SUPPORT_EMAIL": "eps.support@eko.co.in",
        "LOG_LEVEL": "INFO",
        "LOG_FORMAT": "json",
        "LOG_DIR": "",
        "API_HOST": "127.0.0.1",
        "API_PORT": "8080",
    }


@pytest.fixture
def cfg(valid_env: dict[str, str]) -> Config:
    return Config.load(env=valid_env)


@pytest.fixture
def message() -> IncomingMessage:
    return IncomingMessage(
        message_id="gmail-msg-1",
        thread_id="gmail-thread-1",
        rfc822_message_id="<abc123@mail.example.com>",
        from_addr="onboarding.teamsupport@eko.co.in",
        to=("eps.support@eko.co.in",),
        cc=("priya.mehta@eko.co.in",),
        subject="Re: Request to Activate Account_ZENTRO FINTECH PRIVATE LIMITED_41570001",
        body_text="Dear Team,\nI have approved this account for the credentials\n",
    )


@pytest.fixture
def csp_record() -> CspRecord:
    return CspRecord(
        display_name="ZENTRO FINTECH PRIVATE LIMITED (41570001)",
        service_provider="51744",
        cell="9990001111",
    )


@pytest.fixture
def store(tmp_path) -> StateStore:  # type: ignore[no-untyped-def]
    return StateStore(tmp_path / "state" / "test.sqlite3")


@pytest.fixture
def ledger(tmp_path) -> IntakeLedger:  # type: ignore[no-untyped-def]
    return IntakeLedger(tmp_path / "state" / "test-intake.sqlite3")
