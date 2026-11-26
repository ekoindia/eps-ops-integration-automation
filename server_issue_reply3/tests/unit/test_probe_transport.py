"""The transport and the wire classifier. Offline: the opener is replaced.

Nothing here opens a socket. `UrllibTransport._opener` is swapped for a stub
that returns or raises exactly what urllib would, so each failure class is
driven deliberately rather than hoped for.
"""

from __future__ import annotations

import io
import json
import socket
import ssl
import urllib.error

import pytest

from app.config.masking import Secret, register_secret
from app.domain.enums import TransportClass
from app.domain.models import NormalizedRequest
from app.execution.outcome import classify, reduce, shown
from app.execution.request import ProbeRequest
from app.execution.transport import RawResult, UrllibTransport

PINNED = frozenset({("staging.eko.in", 25004)})


def _request(url="https://staging.eko.in:25004/ekoapi/v3/tools/reference/banks"):
    return ProbeRequest(
        method="GET",
        host="staging.eko.in",
        port=25004,
        url=url,
        headers=(("developer_key", Secret("WIRE-secret-dev-key")),),
        shown=NormalizedRequest(url=url, method="GET"),
        fingerprint="f" * 32,
    )


class _Response(io.BytesIO):
    def __init__(self, status, body):
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.seen = []

    def open(self, request, timeout):
        self.seen.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _transport(*outcomes, max_bytes=1024):
    transport = UrllibTransport(allowed=PINNED, timeout=3, max_bytes=max_bytes)
    opener = _Opener(*outcomes)
    transport._opener = opener
    return transport, opener


def _http_error(code, body=b""):
    return urllib.error.HTTPError("u", code, "m", {}, io.BytesIO(body))


# -- pinning --------------------------------------------------------------------
@pytest.mark.parametrize(
    "url",
    [
        "http://staging.eko.in:25004/ekoapi/v3/x",  # not TLS
        "https://evil.example.com:25004/ekoapi/v3/x",  # not a pinned host
        "https://staging.eko.in:443/ekoapi/v3/x",  # pinned host, wrong port
    ],
)
def test_an_unpinned_url_is_refused_without_a_connection(url):
    transport, opener = _transport(_Response(200, b"{}"))
    result = transport.send(_request(url), retry_safe=True)
    assert result.failure is TransportClass.REFUSED and opener.seen == []


def test_the_secret_is_revealed_only_on_the_wire_and_the_agent_is_set():
    transport, opener = _transport(_Response(200, b'{"status": 0}'))
    transport.send(_request(), retry_safe=True)
    wire, timeout = opener.seen[0]
    assert wire.get_header("Developer_key") == "WIRE-secret-dev-key"
    assert "eps-issue-diagnosis" in wire.get_header("User-agent")
    assert timeout == 3


# -- failures -------------------------------------------------------------------
def test_a_redirect_is_reported_and_never_followed():
    transport, _ = _transport(_http_error(302))
    assert transport.send(_request(), retry_safe=True).failure is TransportClass.REFUSED


def test_a_timeout_is_classified_and_never_retried():
    transport, opener = _transport(urllib.error.URLError(TimeoutError("timed out")))
    result = transport.send(_request(), retry_safe=True)
    assert result.failure is TransportClass.TIMEOUT and len(opener.seen) == 1


def test_a_tls_failure_is_classified():
    transport, _ = _transport(urllib.error.URLError(ssl.SSLCertVerificationError("expired")))
    assert transport.send(_request(), retry_safe=True).failure is TransportClass.TLS_ERROR


def test_a_refused_connection_is_retried_exactly_once_when_safe():
    refused = urllib.error.URLError(ConnectionRefusedError("refused"))
    transport, opener = _transport(refused, refused, _Response(200, b"{}"))
    result = transport.send(_request(), retry_safe=True)
    assert result.failure is TransportClass.NETWORK_ERROR and result.attempts == 2
    assert len(opener.seen) == 2


def test_no_retry_when_the_entry_is_not_retry_safe():
    transport, opener = _transport(urllib.error.URLError(socket.gaierror("dns")))
    transport.send(_request(), retry_safe=False)
    assert len(opener.seen) == 1


def test_an_http_error_keeps_its_body():
    transport, _ = _transport(_http_error(500, b'{"message": "boom"}'))
    result = transport.send(_request(), retry_safe=True)
    assert result.status == 500 and result.body == b'{"message": "boom"}'


def test_a_response_over_the_cap_is_truncated():
    transport, _ = _transport(_Response(200, b"x" * 50), max_bytes=10)
    result = transport.send(_request(), retry_safe=True)
    assert result.truncated and len(result.body) == 10


# -- classification -------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (RawResult(status=200, body=b'{"status": 0, "response_type_id": 414}'),
         TransportClass.RESPONDED),
        (RawResult(status=200, body=b""), TransportClass.EMPTY),
        (RawResult(status=200, body=b"<html>oops</html>"), TransportClass.NOT_JSON),
        (RawResult(status=200, body=b'{"hello": 1}'), TransportClass.UNEXPECTED_SHAPE),
        (RawResult(status=200, body=b"[1, 2]"), TransportClass.NOT_JSON),
        (RawResult(status=500, body=b'{"status": 1}'), TransportClass.HTTP_ERROR),
        (RawResult(status=404, body=b"not found"), TransportClass.HTTP_ERROR),
        (RawResult(status=403, body=b'{"status": 403}'), TransportClass.HTTP_AUTH_REFUSED),
        (RawResult(status=401, body=b""), TransportClass.HTTP_AUTH_REFUSED),
        (RawResult(status=200, body=b'{"status": 1, "message": "Technical difficulties"}'),
         TransportClass.UPSTREAM_DEGRADED),
        (RawResult(status=200, body=b"{}", truncated=True), TransportClass.TRUNCATED),
        (RawResult(failure=TransportClass.TIMEOUT), TransportClass.TIMEOUT),
    ],
)
def test_the_wire_classes(raw, expected):
    assert classify(raw)[0] is expected


def test_http_200_with_a_failure_envelope_is_still_just_a_response():
    """Business meaning is decided in diagnosis, never from the status line."""
    kind, payload = classify(RawResult(status=200, body=b'{"status": 463, "message": "x"}'))
    assert kind is TransportClass.RESPONDED and payload["status"] == 463


def test_production_keeps_only_the_envelope_and_the_data_key_names():
    payload = {
        "status": 0, "response_type_id": 1, "message": "ok", "extra": "drop me",
        "data": {"name": "Customer Name", "mobile": "9000000000"},
    }
    kept = reduce(payload, production=True)
    assert kept == {
        "status": 0, "response_type_id": 1, "message": "ok",
        "data": {"keys": ["mobile", "name"]},
    }
    assert "Customer Name" not in json.dumps(kept)


def test_a_registered_secret_is_redacted_in_what_is_kept():
    register_secret("RESPONSE-leaked-SECRET-value")
    kept = reduce({"status": 0, "message": "key RESPONSE-leaked-SECRET-value"}, production=False)
    assert "RESPONSE-leaked-SECRET-value" not in shown(kept)
