from __future__ import annotations

from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence, ValidationStatus
from tests.conftest import GOOD_URL, make_context, make_request


def run(registry, profile, **kwargs):
    return diagnose(make_context(registry, profile, make_request(**kwargs)))


def test_correct_method(registry, profile):
    assert not run(registry, profile, method="POST").has_rule("METHOD.MATCH")


def test_lowercase_method_is_accepted(registry, profile):
    assert not run(registry, profile, method="post").has_rule("METHOD.MATCH")


def test_wrong_method(registry, profile):
    issue = run(registry, profile, method="GET").by_rule("METHOD.MATCH")[0]
    assert issue.provided_value == "GET"
    assert issue.expected_value == "POST"
    assert issue.status is ValidationStatus.INVALID
    assert issue.confidence is Confidence.CONFIRMED


def test_wrong_url_and_wrong_method_are_both_reported(registry, profile):
    result = run(
        registry,
        profile,
        url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced",
        method="GET",
    )
    assert result.has_rule("URL.PORT")
    assert result.has_rule("METHOD.MATCH")


def test_unresolved_endpoint_gives_unconfirmed_not_an_accusation(registry, profile):
    result = run(
        registry,
        profile,
        url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/mystery",
        method="GET",
    )
    issue = result.by_rule("METHOD.MATCH")[0]
    assert issue.status is ValidationStatus.UNCONFIRMED
    assert issue.provided_value == "GET"


def test_no_url_means_no_method_finding(registry, profile):
    assert not run(registry, profile, url=None).has_rule("METHOD.MATCH")


def test_missing_method_is_reported_as_missing(registry, profile):
    issue = run(registry, profile, url=GOOD_URL, method=None).by_rule("METHOD.MATCH")[0]
    assert issue.status is ValidationStatus.MISSING
    assert issue.expected_value == "POST"
