"""The broker client: what it refuses, what it sends, and what it never prints.

The interesting cases here are all refusals.  The happy path is one HTTP call and one integer;
everything worth a test is a thing this client declines to do -- write with the gate off, write a
value that is not a key, treat a settled policy refusal as something worth retrying, or let a
Developer Key reach a log line.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from eko_provision.config import QuerygateConfig
from eko_provision.db.querygate import QuerygateClient
from eko_provision.errors import ProvisionError, TransientError

#: A 32-hex value in the shape of a real User Key.  Assembled rather than written out: a literal
#: 32-hex run in a tracked file is exactly what ``test_no_real_credentials_are_committed`` flags,
#: and it is right to -- nothing can tell an illustrative key from a live one by looking.
FAKE_KEY = "abc123" * 5 + "ab"


def _config(**overrides: Any) -> QuerygateConfig:
    base: dict[str, Any] = {
        "base_url": "http://broker.invalid:8095",
        "api_key": SecretStr("aqg_test-key"),
        "database_id": None,
        "timeout_seconds": 5.0,
        "allow_developer_key_write": True,
        "ca_bundle": None,
    }
    base.update(overrides)
    return QuerygateConfig(**base)


def _client(handler: Any, **overrides: Any) -> QuerygateClient:
    transport = httpx.MockTransport(handler)
    return QuerygateClient(_config(**overrides), client=httpx.Client(transport=transport))


# -- the gate ------------------------------------------------------------------------------------


def test_the_write_refuses_while_the_gate_is_off() -> None:
    """And it refuses *before* any request, so a gate-off run cannot even be seen by the broker."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"affected_rows": 1})

    client = _client(handler, allow_developer_key_write=False)
    with pytest.raises(ProvisionError, match="ALLOW_DEVELOPER_KEY_WRITE is off"):
        client.set_developer_key("1234", FAKE_KEY, csp_code="48820001", reason="test")
    assert seen == [], "the gate must be checked before the HTTP call, not after"


# -- what may be written -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "443a5**************8622",  # a partner's redacted paste, arriving by the wrong route
        "ABC123" * 5 + "AB",  # uppercase: not the shape 3scale issues
        "abc123" * 4,  # truncated harvest
        FAKE_KEY + "0",  # one character too long
    ],
)
def test_a_value_that_is_not_a_key_is_never_sent(bad_key: str) -> None:
    """Refusing is the safe direction: a wrong key here breaks every integration reading the row."""

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("a malformed key reached the broker")

    with pytest.raises(ProvisionError, match="not 32 hex characters"):
        _client(handler).set_developer_key("1234", bad_key, csp_code="48820001", reason="test")


def test_the_refusal_message_does_not_quote_the_key() -> None:
    """The message lands in a log and a state row; neither is a place for a credential."""

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("unreachable")

    almost = FAKE_KEY + "0"
    with pytest.raises(ProvisionError) as excinfo:
        _client(handler).set_developer_key("1234", almost, csp_code="48820001", reason="test")
    assert almost not in str(excinfo.value)


@pytest.mark.parametrize("bad_provider", ["", "abc", "12; DROP TABLE x", "-1", "1" * 11])
def test_a_service_provider_that_is_not_an_integer_is_never_sent(bad_provider: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("a malformed service_provider reached the broker")

    with pytest.raises(ProvisionError, match="positive integer"):
        _client(handler).set_developer_key(
            bad_provider, FAKE_KEY, csp_code="48820001", reason="test"
        )


# -- the statement that goes out -----------------------------------------------------------------


def test_the_update_names_one_table_one_column_and_one_row() -> None:
    """Belt and braces with the broker's policy: neither side relies on the other holding."""
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        sent.update(json.loads(request.content))
        assert request.headers["X-API-Key"] == "aqg_test-key"
        return httpx.Response(
            200,
            json={
                "affected_rows": 1,
                "data_before": [{"developer_key": "0" * 32}],
                "data_after": [{"developer_key": FAKE_KEY}],
            },
        )

    result = _client(handler).set_developer_key(
        "4021", FAKE_KEY, csp_code="48820001", reason="credentials mailed"
    )

    sql = sent["sql"]
    assert sql == (
        f"UPDATE serviceproviderauthenticator SET developer_key = '{FAKE_KEY}' "
        "WHERE service_provider = 4021"
    )
    assert "DELETE" not in sql.upper() and "password" not in sql
    assert sent["reason"] == "credentials mailed"
    assert "database_id" not in sent, "an empty database_id is a 404, so it must be omitted"
    assert result.affected_rows == 1


def test_the_database_id_is_sent_when_configured() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        import json

        assert json.loads(request.content)["database_id"] == "db-99"
        return httpx.Response(200, json={"affected_rows": 1})

    _client(handler, database_id="db-99").set_developer_key(
        "4021", FAKE_KEY, csp_code="48820001", reason="test"
    )


def test_a_write_that_touches_no_row_is_a_failure() -> None:
    """The row is known to exist -- ``password`` was read off it to derive the Secret Key.

    Zero rows means we matched on the wrong ``service_provider``, and the key just mailed to the
    partner is stored nowhere.  Reporting that as success is how it stays unnoticed.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"affected_rows": 0})

    with pytest.raises(ProvisionError, match="touched 0 rows"):
        _client(handler).set_developer_key("4021", FAKE_KEY, csp_code="48820001", reason="test")


def test_the_result_carries_edges_not_keys() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "affected_rows": 1,
                "data_before": [{"developer_key": "0" * 32}],
                "data_after": [{"developer_key": FAKE_KEY}],
            },
        )

    result = _client(handler).set_developer_key(
        "4021", FAKE_KEY, csp_code="48820001", reason="test"
    )
    assert "…" in result.after_edges
    assert FAKE_KEY not in result.after_edges
    assert len(result.after_edges) < len(FAKE_KEY)


# -- decision vs outage --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (403, "POLICY_DENIED"),
        (403, "FORBIDDEN"),
        (401, "UNAUTHORIZED"),
        (400, "BAD_REQUEST"),
        (422, "VALUE_VALIDATION_FAILED"),
    ],
)
def test_a_settled_refusal_is_not_retryable(status: int, code: str) -> None:
    """Retrying an identical statement gets an identical refusal; the attempts are better spent."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "nope", "code": code})

    with pytest.raises(ProvisionError) as excinfo:
        _client(handler).set_developer_key("4021", FAKE_KEY, csp_code="48820001", reason="test")
    assert not isinstance(excinfo.value, TransientError)


@pytest.mark.parametrize("status", [500, 502, 503])
def test_the_broker_being_down_is_retryable(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "boom"})

    with pytest.raises(TransientError):
        _client(handler).set_developer_key("4021", FAKE_KEY, csp_code="48820001", reason="test")


def test_a_timeout_is_retryable() -> None:
    """The shape the rack is in today: nothing answers, because nothing can reach the database."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out")

    with pytest.raises(TransientError, match="timed out"):
        _client(handler).health()


def test_a_missing_key_is_refused_before_the_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("a request went out with no API key")

    with pytest.raises(ProvisionError, match="QUERYGATE_API_KEY"):
        _client(handler, api_key=None).health()


# -- reading -------------------------------------------------------------------------------------


def test_the_read_is_a_select_and_needs_no_gate() -> None:
    """The step that proves the policy while the write gate is still off."""
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"rows": [{"developer_key": FAKE_KEY}], "rowCount": 1})

    client = _client(handler, allow_developer_key_write=False)
    assert client.read_developer_key("4021") == FAKE_KEY
    assert sent["sql"].startswith("SELECT developer_key FROM serviceproviderauthenticator")
    assert "UPDATE" not in sent["sql"].upper()


def test_an_empty_column_reads_as_none_not_an_error() -> None:
    """A partner provisioned before this feature existed -- expected, not a fault."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"rows": [{"developer_key": None}], "rowCount": 1})

    assert _client(handler).read_developer_key("4021") is None


def test_a_missing_row_raises() -> None:
    """Every caller has already proved the row exists by reading ``password`` from it."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"rows": [], "rowCount": 0})

    with pytest.raises(ProvisionError, match="no serviceproviderauthenticator row"):
        _client(handler).read_developer_key("4021")


def test_health_reports_the_agent_name() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/health"
        return httpx.Response(200, json={"status": "ok", "agent": "developer_key_save"})

    assert _client(handler).health() == "developer_key_save"
