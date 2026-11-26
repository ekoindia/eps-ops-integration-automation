"""`run_probe` end to end over a fake transport and a real state store.

Every "not called" assertion here counts the transport's recorded calls. An
outcome that merely *says* nothing was called is not evidence that nothing was.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.config.masking import Secret
from app.curlgen.builder import SIGN_PRODUCTION, STAMP_HERE
from app.domain.models import NormalizedRequest
from app.execution.runner import EXECUTED, REUSED, ProbeBudget, run_probe
from app.storage.state import StateStore
from tests.unit.probe_support import (
    IFSC,
    PAN_ADVANCED,
    PROD_ACCESS_KEY,
    PROD_DEVELOPER_KEY,
    PROD_INITIATOR,
    SENDER,
    STAGING_CREDS,
    SUCCESS,
    FakeTransport,
    context_for,
    ifsc_request,
    partner,
    policy,
    production_profile,
    responding,
)


@pytest.fixture
def store(tmp_path):
    return StateStore(tmp_path / "state.sqlite3")


def _run(context, *, pol, transport, store, thread="T1", armed=True, production=False,
         budget=None):
    return run_probe(
        context,
        thread_id=thread,
        policy=pol,
        transport=transport,
        store=store,
        armed=armed,
        production_armed=production,
        budget=budget or ProbeBudget(10),
        clock_ms=lambda: 1_758_000_000_000,
        now=lambda: "2026-09-23T10:00:00+00:00",
    )


# -- 1 / 7: a FREE, reviewed, read-only endpoint is called ----------------------
def test_a_free_reviewed_lookup_is_called_and_its_response_captured(tmp_path, store):
    transport = FakeTransport()
    evidence = _run(context_for(ifsc_request()), pol=policy(tmp_path, IFSC),
                    transport=transport, store=store)
    assert len(transport.calls) == 1
    sent = transport.calls[0]
    assert sent.url == (
        "https://staging.eko.in:25004/ekoapi/v3/tools/reference/banks/ifsc/SBIN0000001"
        "?initiator_id=9999999999"
    )
    assert evidence.executed and evidence.decision == EXECUTED
    assert evidence.http_status == 200 and evidence.body_field("response_type_id") == 414
    assert evidence.billing == "FREE" and evidence.side_effect == "NONE"
    assert "SBIN0000001" in evidence.curl and '"bank": "STATE BANK OF INDIA"' in (
        evidence.shown_response
    )


def test_the_host_is_the_profile_s_never_the_partner_s(tmp_path, store):
    """A partner on a wrong host is diagnosed; we still call the documented one."""
    transport = FakeTransport()
    context = context_for(ifsc_request(host="staging.eko.in:9443"))
    assert str(context.environment.detected) == "STAGING"
    _run(context, pol=policy(tmp_path, IFSC), transport=transport, store=store)
    assert transport.calls[0].host == "staging.eko.in" and transport.calls[0].port == 25004
    assert ":9443" not in transport.calls[0].url


# -- 15: processing the same thread twice calls once ----------------------------
def test_a_second_run_reuses_the_stored_result_and_calls_nothing(tmp_path, store):
    transport = FakeTransport()
    context = context_for(ifsc_request())
    pol = policy(tmp_path, IFSC)
    first = _run(context, pol=pol, transport=transport, store=store)
    second = _run(context, pol=pol, transport=transport, store=store)
    assert len(transport.calls) == 1
    assert second.decision == REUSED and second.executed
    assert second.body == first.body and second.http_status == first.http_status
    # So the diagnosis fingerprint is stable, and duplicate suppression holds.
    assert replace(context, probe=first).fingerprint() == replace(
        context, probe=second).fingerprint()


def test_a_claim_with_no_result_is_never_called_again(tmp_path, store):
    context = context_for(ifsc_request())
    pol = policy(tmp_path, IFSC)
    probe = _run(context, pol=pol, transport=FakeTransport(), store=store)
    # Simulate a run that died between the claim and the completion.
    store.claim_probe("T2", fingerprint=probe.request_fingerprint,
                      policy_version=pol.version, endpoint_slug="x", method="GET",
                      environment="staging")
    transport = FakeTransport()
    again = _run(context, pol=pol, transport=transport, store=store, thread="T2")
    assert transport.calls == []
    assert again.decision == REUSED and not again.executed
    assert again.transport_class == "INCONCLUSIVE"


# -- 2 / 5: CHARGED is never called, even with a runnable partner cURL -----------
def test_a_charged_endpoint_is_never_called_even_with_a_partner_curl(tmp_path, store):
    request = NormalizedRequest.build(
        url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced",
        method="POST",
        headers={"developer_key": STAGING_CREDS["developer_key"],
                 "secret-key": STAGING_CREDS["secret_key"],
                 "secret-key-timestamp": STAGING_CREDS["secret_key_timestamp"]},
        body={"initiator_id": "9999999999", "pan_number": "ABCDE1234F"},
        raw_body='{"initiator_id":"9999999999","pan_number":"ABCDE1234F"}',
    )
    transport = FakeTransport()
    # Even a policy that marks it reviewed and open cannot make it callable.
    pol = policy(tmp_path, PAN_ADVANCED)
    evidence = _run(context_for(request), pol=pol, transport=transport, store=store)
    assert transport.calls == []
    assert evidence.decision == "BILLING_CHARGED" and not evidence.executed


# -- 3: an endpoint the policy does not list is never called --------------------
def test_an_endpoint_missing_from_the_policy_is_not_called(tmp_path, store):
    data = json.loads(Path("config/execution_policy.json").read_text(encoding="utf-8"))
    del data["entries"][IFSC]
    path = tmp_path / "p.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    from app.execution.policy import load

    transport = FakeTransport()
    evidence = _run(context_for(ifsc_request()), pol=load(path), transport=transport,
                    store=store)
    assert transport.calls == [] and evidence.decision == "POLICY_MISSING"


def test_the_shipped_policy_reviews_exactly_the_free_read_only_gets():
    """Owner-approved 2026-09-23: the 28 FREE, side-effect-free GETs, and nothing else."""
    from app.domain.enums import BillingClass, SideEffect
    from app.execution.policy import load

    reviewed = [e for e in load().entries.values() if e.reviewed]
    # 28 until 0.1.33 dropped the six reviewed PPI GETs (2026-10-06).
    assert len(reviewed) == 22
    for entry in reviewed:
        assert entry.billing is BillingClass.FREE, entry.key
        assert entry.side_effect is SideEffect.NONE, entry.key
        assert entry.method == "GET", entry.key


@pytest.mark.parametrize(
    "key",
    ["GET /customer/payment/bbps/bill", "GET /tools/kyc/mobile/otp/validate-token"],
)
def test_the_two_undecided_lookups_stay_uncallable(key):
    from app.execution.policy import load

    entry = load().entries[key]
    assert not entry.reviewed and not entry.executable


def test_the_shipped_policy_calls_an_approved_lookup_only_when_armed(store):
    from app.execution.policy import load

    transport = FakeTransport()
    assert _run(context_for(ifsc_request()), pol=load(), transport=transport,
                store=store, armed=False) is None
    assert transport.calls == []
    evidence = _run(context_for(ifsc_request()), pol=load(), transport=transport, store=store)
    assert len(transport.calls) == 1 and evidence.executed


# -- 4: FREE + UNKNOWN environment ------------------------------------------------
def test_a_free_endpoint_on_an_unknown_environment_is_not_called(tmp_path, store):
    request = ifsc_request(host="gateway.partner.example", prefix="/ekoapi/v3", creds={})
    transport = FakeTransport()
    context = context_for(request)
    assert str(context.environment.detected) == "UNKNOWN"
    evidence = _run(context, pol=policy(tmp_path, IFSC), transport=transport, store=store)
    assert transport.calls == [] and evidence.decision == "ENVIRONMENT_UNKNOWN"


def test_disarmed_returns_nothing_at_all(tmp_path, store):
    transport = FakeTransport()
    assert _run(context_for(ifsc_request()), pol=policy(tmp_path, IFSC),
                transport=transport, store=store, armed=False) is None
    assert transport.calls == []


def test_no_state_store_means_no_call(tmp_path):
    transport = FakeTransport()
    evidence = _run(context_for(ifsc_request()), pol=policy(tmp_path, IFSC),
                    transport=transport, store=None)
    assert transport.calls == [] and evidence.decision == "NO_STATE_STORE"


def test_a_path_value_read_only_from_a_screenshot_is_not_called(tmp_path, store):
    transport = FakeTransport()
    evidence = _run(context_for(ifsc_request(ocr=True)), pol=policy(tmp_path, IFSC),
                    transport=transport, store=store)
    assert transport.calls == [] and evidence.decision == "MISSING_INPUT_OCR"


@pytest.mark.parametrize("value", ["{ifsc}", "..", "a b", "<your_ifsc>"])
def test_an_unusable_path_value_is_missing_input(tmp_path, store, value):
    transport = FakeTransport()
    evidence = _run(context_for(ifsc_request(ifsc=value)), pol=policy(tmp_path, IFSC),
                    transport=transport, store=store)
    assert transport.calls == [] and evidence.decision in ("MISSING_INPUT", "ENDPOINT_UNRESOLVED")


def test_the_run_budget_caps_live_calls(tmp_path, store):
    transport = FakeTransport()
    budget = ProbeBudget(1)
    pol = policy(tmp_path, IFSC)
    _run(context_for(ifsc_request()), pol=pol, transport=transport, store=store,
         budget=budget)
    spent = _run(context_for(ifsc_request(ifsc="HDFC0000001")), pol=pol,
                 transport=transport, store=store, thread="T9", budget=budget)
    assert len(transport.calls) == 1 and spent.decision == "BUDGET_EXHAUSTED"


# -- production -----------------------------------------------------------------
def _prod_request():
    return ifsc_request(host="api.eko.in:25002", prefix="/ekoicici/v3",
                        creds={"developer_key": PROD_DEVELOPER_KEY})


def _prod_context(**profile):
    return context_for(_prod_request(), production_profile(**profile), partner=partner())


def test_production_is_not_called_unless_production_is_armed(tmp_path, store):
    transport = FakeTransport()
    evidence = _run(_prod_context(), pol=policy(tmp_path, IFSC, environments=("production",)),
                    transport=transport, store=store, production=False)
    assert transport.calls == [] and evidence.decision == "PRODUCTION_NOT_ARMED"


def test_production_without_the_partner_s_developer_key_is_not_called(tmp_path, store):
    """The normal production state: we hold a fingerprint, not the key."""
    transport = FakeTransport()
    evidence = _run(_prod_context(developer_key=""),
                    pol=policy(tmp_path, IFSC, environments=("production",)),
                    transport=transport, store=store, production=True)
    assert transport.calls == [] and evidence.decision == "CREDENTIALS_UNAVAILABLE"


def test_a_staging_only_entry_is_not_called_on_production(tmp_path, store):
    transport = FakeTransport()
    evidence = _run(_prod_context(), pol=policy(tmp_path, IFSC, environments=("staging",)),
                    transport=transport, store=store, production=True)
    assert transport.calls == [] and evidence.decision == "ENVIRONMENT_NOT_PERMITTED"


def test_production_signs_with_the_partner_key_and_shows_placeholders_only(tmp_path, store):
    """Offline: the fake transport answers. No production endpoint is called."""
    from app.signing.eps import compute_secret_key

    transport = responding({**SUCCESS, "data": {"bank": "SBI", "customer": "PII NAME"}})
    evidence = _run(_prod_context(), pol=policy(tmp_path, IFSC, environments=("production",)),
                    transport=transport, store=store, production=True)
    assert len(transport.calls) == 1
    wire = dict(transport.calls[0].headers)
    expected = compute_secret_key(PROD_ACCESS_KEY, "1758000000000")
    assert isinstance(wire["secret-key"], Secret) and wire["secret-key"].reveal() == expected
    assert wire["secret-key-timestamp"].reveal() == "1758000000000"
    assert f"initiator_id={PROD_INITIATOR}" in transport.calls[0].url

    for leaked in (PROD_ACCESS_KEY, PROD_DEVELOPER_KEY, expected, "1758000000000",
                   PROD_INITIATOR):
        assert leaked not in evidence.curl, leaked
        assert leaked not in repr(transport.calls[0]), leaked
    assert SIGN_PRODUCTION in evidence.curl and STAMP_HERE in evidence.curl
    # Envelope only: no customer value survives into what is kept or shown.
    assert "PII NAME" not in evidence.shown_response
    assert "PII NAME" not in json.dumps(dict(evidence.body))


# -- 13 / 14: secrets -------------------------------------------------------------
def test_nothing_secret_reaches_the_state_store(tmp_path, store):
    _run(_prod_context(), pol=policy(tmp_path, IFSC, environments=("production",)),
         transport=FakeTransport(), store=store, production=True)
    raw = store.path.read_bytes()
    for secret in (PROD_ACCESS_KEY, PROD_DEVELOPER_KEY, STAGING_CREDS["auth_key"]):
        assert secret.encode() not in raw


def test_staging_shares_the_fixed_constants_only_when_sharing_is_on(tmp_path, store):
    shared = _run(context_for(ifsc_request()), pol=policy(tmp_path, IFSC),
                  transport=FakeTransport(), store=store)
    assert STAGING_CREDS["developer_key"] in shared.curl
    assert STAGING_CREDS["auth_key"] not in shared.curl  # never partner-facing

    from tests.unit.probe_support import staging_profile

    closed = staging_profile()
    closed.allow_secret_sharing = False
    quiet = _run(context_for(ifsc_request(), closed), pol=policy(tmp_path, IFSC),
                 transport=FakeTransport(), store=store, thread="T-quiet")
    for value in (STAGING_CREDS["developer_key"], STAGING_CREDS["secret_key"]):
        assert value not in quiet.curl


def test_the_staging_only_proposal_holds_for_customer_data_lookups(tmp_path, store):
    """The dmt-fino sender lookup returns KYC data and ships staging-only."""
    from app.execution.policy import load

    entry = load().entries[SENDER]
    assert entry.environments == frozenset({"staging"})
