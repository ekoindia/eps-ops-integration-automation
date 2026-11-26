"""A documented next step that applies to one reason only.

**This is the 2026-09-16 incident.** Thirty of the bundle's thirty-one
`responseTypes[].next` entries are unconditional. One is not:
`aeps-fingpay-daily-auth`'s `1714` reads *"Daily KYC failed — if `data.reason`
is 'Please complete bank eKYC to process the transaction.', re-run the full eKYC
from Send OTP"*. The rule read the slug and fired regardless, so a partner whose
daily KYC failed for any other reason was told to re-run their entire eKYC —
expensive, wrong, and stated with the authority of the documentation.

It **fails closed**: a response that does not show the field does not get the
advice. Staying silent costs a next step we could have named; firing wrongly
costs a partner a day of unnecessary re-onboarding, and that asymmetry is the
whole design.

The cadence sentences are tested here too, because they ride on this same
finding — and the only live failure path that reaches a step with a documented
cadence is this very code, so shipping them without fixing the condition first
would have made a wrong reply more confident.
"""

from __future__ import annotations

import pytest

from app.apidocs.registry import EndpointRegistry
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.domain.models import NormalizedResponse
from tests.conftest import make_prod_profile, make_request

REGISTRY = EndpointRegistry.load("knowledge/eps_bundle.json")
DAILY_AUTH = "https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/daily"
DOCUMENTED_REASON = "Please complete bank eKYC to process the transaction."
RULE = "SEQUENCE.PREREQUISITE_NOT_MET"


def _result(body: dict):
    endpoint = next(e for e in REGISTRY.endpoints() if e.slug == "aeps-fingpay-daily-auth")
    context = build_context(
        request=make_request(
            url=f"https://api.eko.in:25002/ekoicici/v3{endpoint.path}",
            method=endpoint.method,
        ),
        profile=make_prod_profile(),
        registry=REGISTRY,
        response=NormalizedResponse.build(http_status=200, body=body),
    )
    assert context.endpoint is not None, "premise: the daily-auth endpoint resolves"
    return diagnose(context)


def test_the_documented_reason_earns_the_next_step():
    result = _result({"response_type_id": 1714, "data": {"reason": DOCUMENTED_REASON}})
    assert result.by_rule(RULE), "the condition is met; the documented step applies"


def test_another_reason_does_not():
    """The incident. Any other cause of a failed daily KYC, and re-running the
    whole eKYC is wrong advice."""
    result = _result(
        {"response_type_id": 1714, "data": {"reason": "Biometric device not detected"}}
    )
    assert not result.by_rule(RULE), (
        "the documented next step fired on a reason it does not cover — this is "
        "the 2026-09-16 failure"
    )


def test_no_reason_at_all_does_not():
    """Fails closed. A partner who pasted the envelope without `data.reason`
    has not told us the condition holds, and assuming it does is the same
    mistake in a quieter form."""
    assert not _result({"response_type_id": 1714}).by_rule(RULE)


def test_a_reason_is_matched_tolerantly():
    """Partners paste with and without the trailing stop, and with different
    case. The documented sentence is the thing being matched, not its
    punctuation."""
    result = _result(
        {"response_type_id": 1714, "data": {"reason": DOCUMENTED_REASON.rstrip(".").upper()}}
    )
    assert result.by_rule(RULE)


def test_a_bare_data_object_is_read_too():
    """A partner pasting only the `data` half is the common shape."""
    assert _result({"response_type_id": 1714, "reason": DOCUMENTED_REASON}).by_rule(RULE)


# -- the cadence, which rides on the same finding ---------------------------


def test_a_one_time_prerequisite_says_so():
    """`aeps-fingpay-send-otp-kyc` is `frequency: once` in the AePS recipe.
    Without this the partner is told to re-run eKYC and not told it is a
    one-off."""
    issues = _result(
        {"response_type_id": 1714, "data": {"reason": DOCUMENTED_REASON}}
    ).by_rule(RULE)
    assert issues
    assert "one-time step" in issues[0].solution


@pytest.mark.parametrize(
    ("slug", "expected"),
    [("activate-aeps-fingpay", "once"), ("aeps-fingpay-daily-auth", "daily")],
)
def test_the_recipe_cadence_is_read_from_the_bundle(slug, expected):
    assert REGISTRY.recipes.frequency_of(slug) == expected


def test_an_undocumented_cadence_says_nothing():
    """Absent `frequency` means the documentation does not say, which is not the
    same as 'every time'. Inventing one would be the 'absence is not evidence'
    mistake, and a wrong 'only once' tells a partner to stop doing something
    they must repeat daily."""
    assert REGISTRY.recipes.frequency_of("dmt-onboard-sender") is None
