"""Known problems on our side.

Standing policy: never send an automated reply where the problem or the fix is
ours. Such a reply either implies work nobody did, or tells the partner to retry
something that will fail again — both false, both with the authority of support.
"""

from __future__ import annotations

import json

import pytest

from app.diagnosis.advisories import AdvisoryRegistry
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.domain.enums import IssueCategory, ValidationStatus
from app.domain.errors import ConfigurationError
from app.drafting.drafter import build_draft
from tests.conftest import FIXTURE_CREDENTIALS, good_body, make_request

VEHICLE_RC = "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/vehicle-rc"


@pytest.fixture
def advisories(tmp_path) -> AdvisoryRegistry:
    path = tmp_path / "advisories.json"
    path.write_text(
        json.dumps(
            {
                "_comment": ["ignored"],
                "staging": {
                    "/tools/kyc/vehicle-rc": {
                        "summary": "The staging credentials for the Vehicle RC API are "
                        "not currently working at our end.",
                        "our_end": True,
                        "since": "2026-09-01",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return AdvisoryRegistry.load(path)


def context_for(registry, profile, advisories, url=VEHICLE_RC, **kwargs):
    return build_context(
        request=make_request(url=url, body=good_body(user_code="12345678"), **kwargs),
        profile=profile,
        registry=registry,
        advisories=advisories,
    )


# -- the registry -----------------------------------------------------------
def test_an_advisory_is_found_for_its_endpoint(advisories):
    found = advisories.for_endpoint("staging", "/tools/kyc/vehicle-rc")
    assert found and found.our_end and "not currently working" in found.summary


def test_lookup_is_scoped_to_the_environment_and_path(advisories):
    assert advisories.for_endpoint("production", "/tools/kyc/vehicle-rc") is None
    assert advisories.for_endpoint("staging", "/tools/kyc/pan-advanced") is None
    assert advisories.for_endpoint("staging", None) is None


def test_lookup_tolerates_case_and_a_trailing_slash(advisories):
    assert advisories.for_endpoint("staging", "/TOOLS/KYC/Vehicle-RC/") is not None


def test_a_missing_file_means_no_advisories(tmp_path):
    assert len(AdvisoryRegistry.load(tmp_path / "absent.json")) == 0


def test_there_is_exactly_one_source_now(tmp_path):
    """The Integration Guide contributed a second, derived availability table
    until 2026-09-21. It is gone, and this asserts the consequence rather than
    leaving it implied: the hand-edited file is the whole registry, so an absent
    one really does mean no advisories at all. The test here previously checked
    that the two halves could not disable each other; there is no second half."""
    hand_edited = tmp_path / "advisories.json"
    hand_edited.write_text(
        json.dumps({"staging": {"/tools/kyc/vehicle-rc": {"summary": "down"}}}),
        encoding="utf-8",
    )
    only_hand = AdvisoryRegistry.load(hand_edited)
    assert only_hand.for_endpoint("staging", "/tools/kyc/vehicle-rc") is not None
    # `tan-fetch` was a Guide advisory. Nothing supplies it now.
    assert only_hand.for_endpoint("staging", "/tools/kyc/tan-fetch") is None


def test_a_malformed_file_fails_loudly(tmp_path):
    """Quietly becoming 'no advisories' would let us tell partners to retry a
    dead endpoint."""
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigurationError):
        AdvisoryRegistry.load(path)


# -- as a finding -----------------------------------------------------------
def test_the_advisory_appears_as_a_finding(registry, profile, advisories):
    result = diagnose(context_for(registry, profile, advisories))
    issue = result.by_rule("SERVICE.ADVISORY")[0]
    assert issue.category is IssueCategory.SERVICE
    # Nothing in the partner's request is wrong here, so it is not an action item.
    assert issue.status is ValidationStatus.NOT_APPLICABLE
    assert "known since 2026-09-01" in issue.explanation


def test_an_unaffected_endpoint_gets_no_advisory(registry, profile, advisories):
    result = diagnose(
        context_for(
            registry, profile, advisories,
            url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced",
        )
    )
    assert not result.has_rule("SERVICE.ADVISORY")


def test_the_partners_own_errors_are_still_diagnosed(registry, profile, advisories):
    """An outage does not excuse us from finding what they must fix."""
    result = diagnose(context_for(registry, profile, advisories))
    assert result.by_rule("AUTH.USER_CODE")[0].provided_value == "12345678"


# -- policy -----------------------------------------------------------------
def test_no_draft_is_created_when_the_problem_is_ours(registry, profile, advisories):
    context = context_for(registry, profile, advisories)
    draft = build_draft(context, diagnose(context), subject="Vehicle RC failing")
    assert not draft.should_create
    assert draft.refusal_code == "our_end"
    assert "our-end issue" in draft.refused_reason
    assert draft.body == ""


def test_the_override_is_explicit_and_promises_nothing(registry, profile, advisories):
    context = context_for(registry, profile, advisories)
    draft = build_draft(
        context, diagnose(context), subject="Vehicle RC failing", allow_our_end=True
    )
    assert draft.should_create
    body = draft.body.lower()
    assert "not currently working at our end" in body
    # No promise that a retry will now succeed.
    assert "retry the request" not in body
    # No claim that work has already been done.
    for phrase in ("we have fixed", "has been resolved", "we have updated", "is now working"):
        assert phrase not in body


def test_the_override_still_lists_what_the_partner_must_change(registry, profile, advisories):
    context = context_for(registry, profile, advisories)
    draft = build_draft(context, diagnose(context), allow_our_end=True)
    assert "20810200" in draft.body
    assert "1." in draft.body


def test_without_an_advisory_the_ordinary_wording_is_used(registry, profile):
    context = context_for(registry, profile, AdvisoryRegistry.empty())
    draft = build_draft(context, diagnose(context), subject="PAN failing")
    assert draft.should_create
    assert "retry the request" in draft.body


# -- production fallback ----------------------------------------------------
FALLBACK = {
    "summary": "Vehicle RC verification on staging is not working correctly.",
    "our_end": True,
    "fallback_name": "RC Verification",
    "fallback_method": "POST",
    "fallback_url": "https://api.eko.in/ekoicici/v3/tools/kyc/rc-verification",
    "fallback_note": "Please use the production URL along with the production "
    "credentials already shared with you.",
}


@pytest.fixture
def with_fallback(tmp_path) -> AdvisoryRegistry:
    path = tmp_path / "a.json"
    path.write_text(
        json.dumps({"staging": {"/tools/kyc/vehicle-rc": FALLBACK}}), encoding="utf-8"
    )
    return AdvisoryRegistry.load(path)


def test_the_fallback_is_parsed(with_fallback):
    advisory = with_fallback.for_endpoint("staging", "/tools/kyc/vehicle-rc")
    assert advisory.has_fallback
    assert advisory.fallback_method == "POST"
    assert advisory.fallback_url.endswith("/tools/kyc/rc-verification")


def test_an_advisory_without_a_fallback_reports_none(advisories):
    assert not advisories.for_endpoint("staging", "/tools/kyc/vehicle-rc").has_fallback


def test_the_draft_points_the_partner_at_production(registry, profile, with_fallback):
    context = context_for(registry, profile, with_fallback)
    body = build_draft(context, diagnose(context), allow_our_end=True).body
    assert "test this API directly in the production environment" in body
    assert "POST https://api.eko.in/ekoicici/v3/tools/kyc/rc-verification" in body
    assert "our API documentation" in body
    assert "production credentials already shared with you" in body
    assert "If you run into any issues while testing in production" in body


def test_the_production_redirect_comes_before_the_staging_corrections(
    registry, profile, with_fallback
):
    """They should read where to go before what to change."""
    context = context_for(registry, profile, with_fallback)
    body = build_draft(context, diagnose(context), allow_our_end=True).body
    assert body.index("production environment") < body.index("1. ")


def test_no_production_wording_leaks_without_a_fallback(registry, profile, advisories):
    context = context_for(registry, profile, advisories)
    body = build_draft(context, diagnose(context), allow_our_end=True).body
    assert "production" not in body.lower()


# -- an advisory on a request with nothing wrong in it ----------------------
# The commonest advisory thread: the partner's request is correct, and they are
# writing in *because* the endpoint does not work -- which is what the advisory
# says. The reply used to announce "the following will need to be corrected",
# print an empty list, hand back a normalised copy of their own command headed
# "Corrected request", and close with "Please make the changes above". Four
# false statements in a reply whose whole subject is a fault at our end.
#
# `GOOD_URL`, not `VEHICLE_RC`: the premise is a request the engine finds no
# fault with, and only the endpoint the fixture registry documents can be that.


@pytest.fixture
def advised_good_endpoint(tmp_path) -> AdvisoryRegistry:
    path = tmp_path / "advised_good.json"
    path.write_text(
        json.dumps(
            {
                "staging": {
                    "/tools/kyc/pan-advanced": {
                        "summary": "The PAN Advanced API is not currently working at "
                        "our end.",
                        "our_end": True,
                        "since": "2026-09-07",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return AdvisoryRegistry.load(path)


def _clean(registry, profile, advised_good_endpoint) -> str:
    context = build_context(
        request=make_request(),
        profile=profile,
        registry=registry,
        advisories=advised_good_endpoint,
    )
    result = diagnose(context)
    assert [issue.rule_id for issue in result.issues] == ["SERVICE.ADVISORY"], (
        "premise: this fixture must carry no partner-side fault"
    )
    return build_draft(context, result, allow_our_end=True).body


def test_a_correct_request_is_not_told_it_needs_correcting(
    registry, profile, advised_good_endpoint
):
    body = _clean(registry, profile, advised_good_endpoint)
    assert "will need to be corrected" not in body
    assert "nothing you need to change at your end" in body


def test_a_correct_request_is_not_handed_back_as_a_correction(
    registry, profile, advised_good_endpoint
):
    body = _clean(registry, profile, advised_good_endpoint)
    assert "Corrected request" not in body
    assert "Please make the changes above" not in body
    assert "retry the request" not in body


def test_the_reference_command_survives_the_suppressed_corrections(
    registry, profile, advised_good_endpoint
):
    """The false *heading* goes; the command stays.

    Suppressing the whole block left the reply with no cURL in it at all, so
    `developer_key`, `secret-key` and `secret-key-timestamp` appeared nowhere --
    and a partner comparing their call against ours had nothing to compare it
    to.
    """
    body = _clean(registry, profile, advised_good_endpoint)
    assert "For reference, the request as we expect it:" in body
    assert "curl --location" in body
    for header in ("developer_key", "secret-key", "secret-key-timestamp"):
        assert header in body, header


def test_the_reference_command_carries_the_literal_staging_values(
    registry, profile, advised_good_endpoint
):
    """Owner decision, 2026-09-07, asked and answered: literal, not placeholders.

    Staging credentials are fixed shared UAT constants rather than per-partner
    secrets -- the numbered findings hand them over by name, so a `<your dev
    key>` placeholder in the command would both contradict them and ask the
    partner for a value that does not exist at their end. Production is the
    opposite case and already renders placeholders, because
    `expected_credential` cannot reach the Authenticator Key there at all.
    """
    body = _clean(registry, profile, advised_good_endpoint)
    assert FIXTURE_CREDENTIALS["developer_key"] in body
    assert FIXTURE_CREDENTIALS["secret_key"] in body
    assert FIXTURE_CREDENTIALS["secret_key_timestamp"] in body
    assert "<your dev key>" not in body


def test_the_advisory_and_its_reassurance_still_survive(
    registry, profile, advised_good_endpoint
):
    """Suppressing the corrections must not suppress the reply's substance."""
    body = _clean(registry, profile, advised_good_endpoint)
    assert "apologies for the delay" in body
    assert "not currently working at our end" in body
    assert "Our team is working on it" in body
