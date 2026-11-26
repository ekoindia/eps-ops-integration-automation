"""Regressions from the 2026-09-23 review of API testing -- one test per finding.

Each test failed on the code as first written. The finding it pins is named in
the docstring, so a future change that re-opens one says which.
"""

from __future__ import annotations

import http.client
import io
import json
import urllib.error
from dataclasses import replace

import pytest

from app.diagnosis.advisories import Advisory, AdvisoryRegistry, _normalise
from app.diagnosis.engine import diagnose
from app.drafting.drafter import build_draft
from app.drafting.guard import check
from app.drafting.templates import NOT_EXECUTED_NOTE
from app.execution.runner import REUSED, ProbeBudget, run_probe
from app.execution.transport import RawResult
from app.storage.state import StateStore
from tests.unit.probe_support import (
    IFSC,
    SENDER,
    SUCCESS,
    FakeTransport,
    context_for,
    ifsc_request,
    policy,
    responding,
)
from tests.unit.test_probe_transport import _http_error, _request, _transport


@pytest.fixture
def store(tmp_path):
    return StateStore(tmp_path / "state.sqlite3")


def _run(context, pol, transport, store, *, thread="T1", budget=None, **kwargs):
    return run_probe(
        context, thread_id=thread, policy=pol, transport=transport, store=store,
        armed=True, production_armed=False, budget=budget or ProbeBudget(10), **kwargs,
    )


def test_a_reused_result_keeps_the_diagnosis_id_whatever_the_server_key_order(tmp_path, store):
    """Finding 1: nested `data` in server order hashed differently once reloaded."""
    unsorted = {"status": 0, "response_type_id": 414, "message": "ok",
                "data": {"ifsc": "SBIN0000001", "bank": "SBI", "address": "Mumbai"}}
    context = context_for(ifsc_request())
    pol = policy(tmp_path, IFSC)
    first = _run(context, pol, responding(unsorted), store)
    second = _run(context, pol, responding(unsorted), store)
    assert second.decision == REUSED
    assert replace(context, probe=first).fingerprint() == replace(
        context, probe=second).fingerprint()


@pytest.mark.parametrize("method", [None, "POST", "PUT"])
def test_an_unknown_or_wrong_method_is_not_called(tmp_path, store, method):
    """Finding 2: the registry falls back to a sibling spec; we must not call it."""
    request = replace(ifsc_request(), method=method)
    transport = FakeTransport()
    evidence = _run(context_for(request), policy(tmp_path, IFSC), transport, store)
    assert transport.calls == [] and evidence.decision == "METHOD_MISMATCH"


def test_a_stored_result_is_reused_even_when_the_budget_is_spent(tmp_path, store):
    """Finding 3: BUDGET_EXHAUSTED hid a result we already held."""
    context = context_for(ifsc_request())
    pol = policy(tmp_path, IFSC)
    _run(context, pol, FakeTransport(), store)
    spent = ProbeBudget(1)
    spent.take()
    transport = FakeTransport()
    again = _run(context, pol, transport, store, budget=spent)
    assert transport.calls == [] and again.decision == REUSED and again.executed


@pytest.mark.parametrize("failure", ["TLS_ERROR", "NETWORK_ERROR", "TIMEOUT", "REFUSED"])
def test_a_failed_call_is_released_so_a_later_run_tries_again(tmp_path, store, failure):
    """Finding 4: a TLS or DNS failure was stored as completed and reused forever."""
    from app.domain.enums import TransportClass

    context = context_for(ifsc_request())
    pol = policy(tmp_path, IFSC)
    failing = FakeTransport(RawResult(failure=TransportClass(failure)))
    first = _run(context, pol, failing, store)
    assert first.executed and first.transport_class == failure
    healthy = FakeTransport()
    second = _run(context, pol, healthy, store)
    assert len(healthy.calls) == 1 and second.transport_class == "RESPONDED"


def test_a_5xx_is_released_too(tmp_path, store):
    context = context_for(ifsc_request())
    pol = policy(tmp_path, IFSC)
    _run(context, pol, responding({"status": 1}, status=503), store)
    healthy = FakeTransport()
    _run(context, pol, healthy, store)
    assert len(healthy.calls) == 1


def test_editing_the_policy_does_not_call_every_thread_again(tmp_path, store):
    """Finding 5: the policy hash was in the key, so each review re-called the inbox."""
    context = context_for(ifsc_request())
    _run(context, policy(tmp_path, IFSC), FakeTransport(), store)
    edited = policy(tmp_path, IFSC, why="reviewed again, wording changed")
    transport = FakeTransport()
    again = _run(context, edited, transport, store)
    assert transport.calls == [] and again.decision == REUSED


def test_an_endpoint_guessed_from_prose_is_not_called(tmp_path, store):
    """Finding 6: a name/summary match is not a request the partner sent."""
    context = replace(context_for(ifsc_request()), endpoint_from_text=True)
    transport = FakeTransport()
    evidence = _run(context, policy(tmp_path, IFSC), transport, store)
    assert transport.calls == [] and evidence.decision == "ENDPOINT_FROM_TEXT"


def test_staging_hides_data_values_unless_the_entry_is_a_pure_reference(tmp_path, store):
    """Finding 7: every UAT partner shares one account, so a sender lookup can
    return another partner's test data."""
    from app.domain.models import NormalizedRequest
    from tests.unit.probe_support import STAGING_CREDS

    url = ("https://staging.eko.in:25004/ekoapi/v3/customer/payment/dmt-fino/sender/"
           "9123456789?initiator_id=9999999999")
    request = NormalizedRequest.build(url=url, method="GET", headers={
        "developer_key": STAGING_CREDS["developer_key"],
        "secret-key": STAGING_CREDS["secret_key"],
        "secret-key-timestamp": STAGING_CREDS["secret_key_timestamp"]})
    private = {"status": 0, "response_type_id": 1, "message": "ok",
               "data": {"name": "Someone Else", "mobile": "9000000001"}}
    evidence = _run(context_for(request), policy(tmp_path, SENDER), responding(private), store)
    assert evidence.executed
    assert "Someone Else" not in evidence.shown_response
    assert '"keys"' in evidence.shown_response
    # A pure reference lookup still shows its data.
    ifsc = _run(context_for(ifsc_request()), policy(tmp_path, IFSC), FakeTransport(), store,
                thread="T2")
    assert "STATE BANK OF INDIA" in ifsc.shown_response


@pytest.mark.parametrize(
    "claim",
    [
        "We've tested this on staging and it works.",
        "We have successfully tested it.",
        "We just ran it on our side.",
        "I ran the request myself.",
        "Our team tested this endpoint.",
        "We also went ahead and called the API.",
    ],
)
def test_the_guard_catches_the_ways_a_model_claims_a_test(claim):
    """Finding 8: the pattern only matched `we` directly before the verb."""
    from tests.unit.test_probe_diagnosis import _evidence, _result_and_baseline

    result, baseline = _result_and_baseline(
        _evidence({}, decision="BILLING_CHARGED", executed=False)
    )
    candidate = baseline.replace("Regards,", f"{claim}\n\nRegards,")
    assert not check(candidate, baseline, result).ok


def test_the_guard_does_not_reject_ordinary_wording():
    from tests.unit.test_probe_diagnosis import _evidence, _result_and_baseline

    result, baseline = _result_and_baseline(
        _evidence({}, decision="BILLING_CHARGED", executed=False)
    )
    candidate = baseline.replace(
        "Regards,", "We have sent below the details, and we tried to identify the cause.\n\n"
        "Regards,")
    assert check(candidate, baseline, result).ok
    assert NOT_EXECUTED_NOTE in baseline


def test_a_body_that_breaks_mid_read_is_a_network_error_not_an_exception():
    """Finding 9: IncompleteRead escaped the transport and left the claim open."""

    class _Broken(io.BytesIO):
        status = 200

        def read(self, *_):
            raise http.client.IncompleteRead(b"par")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    transport, _ = _transport(_Broken())
    assert transport.send(_request(), retry_safe=True).failure.name == "NETWORK_ERROR"

    error = _http_error(500)
    error.read = lambda *_: (_ for _ in ()).throw(ConnectionResetError("reset"))
    transport, _ = _transport(error)
    assert transport.send(_request(), retry_safe=True).failure.name == "NETWORK_ERROR"


def test_a_transport_that_raises_never_leaves_the_claim_open(tmp_path, store):
    class Exploding(FakeTransport):
        def send(self, request, *, retry_safe):
            raise RuntimeError("boom")

    context = context_for(ifsc_request())
    pol = policy(tmp_path, IFSC)
    with pytest.raises(RuntimeError):
        _run(context, pol, Exploding(), store)
    healthy = FakeTransport()
    _run(context, pol, healthy, store)
    assert len(healthy.calls) == 1


def test_an_our_end_advisory_spends_no_call(tmp_path, store):
    """Finding 10: calls were spent on threads whose reply is refused as our-end."""
    advisories = AdvisoryRegistry(
        {}, {_normalise("/tools/reference/banks/ifsc/{ifsc}"): Advisory(
            endpoint_path="/tools/reference/banks/ifsc/{ifsc}", summary="IFSC is down.")}
    )
    context = context_for(ifsc_request(), advisories=advisories)
    assert context.advisory() is not None
    transport = FakeTransport()
    evidence = _run(context, policy(tmp_path, IFSC), transport, store)
    assert transport.calls == [] and evidence.decision == "OUR_END_ADVISORY"
    overridden = _run(context, policy(tmp_path, IFSC), transport, store, allow_our_end=True)
    assert overridden.executed


def test_a_refused_thread_spends_no_call(tmp_path):
    """Finding 10: the probe now runs after the credentials-not-issued refusal."""
    import ast
    from pathlib import Path

    source = Path("app/pipeline/orchestrator.py").read_text(encoding="utf-8")
    process = next(
        n for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.FunctionDef) and n.name == "process"
    )
    text = ast.unparse(process)
    assert text.index("refused_credentials_not_issued") < text.index("self._probe(")
    assert text.index("self._multi_call(") < text.index("self._probe(")


def test_a_tested_reply_still_renders_after_the_reorder(tmp_path):
    """The re-diagnosis after the probe is what carries the finding to the drafter."""
    from tests.unit.test_probe_pipeline import IFSC_THREAD, _orchestrator

    outcome = _orchestrator(tmp_path, IFSC_THREAD, transport=FakeTransport(),
                            pol=policy(tmp_path, IFSC)).process("T1")
    assert outcome.diagnosis.probe is not None and outcome.diagnosis.probe.shows_response
    assert SUCCESS["response_type_id"] == 414
    assert build_draft is not None and diagnose is not None and json is not None
    assert urllib.error is not None
