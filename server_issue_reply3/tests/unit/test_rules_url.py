"""The brief's ten URL cases, plus the non-suppression property."""

from __future__ import annotations

import pytest

from app.diagnosis.engine import diagnose
from app.diagnosis.rules import url
from app.domain.enums import Confidence, IssueCode, RuleAuthority, ValidationStatus
from tests.conftest import GOOD_URL, make_context, make_request


def run(registry, profile, **kwargs):
    return diagnose(make_context(registry, profile, make_request(**kwargs)))


def test_correct_url_produces_no_url_issue(registry, profile):
    result = run(registry, profile, url=GOOD_URL)
    assert [i.rule_id for i in result.issues if i.category == "URL"] == []
    assert not result.has_rule("URL.ENDPOINT")


def test_wrong_host(registry, profile):
    result = run(
        registry, profile, url="https://api.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"
    )
    issue = result.by_rule("URL.HOST")[0]
    assert issue.provided_value == "api.eko.in"
    assert issue.expected_value == "staging.eko.in"
    assert issue.status is ValidationStatus.INVALID


def test_wrong_port(registry, profile):
    result = run(
        registry, profile, url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced"
    )
    issue = result.by_rule("URL.PORT")[0]
    assert issue.provided_value == "443"
    assert issue.expected_value == "25004"


def test_a_missing_staging_port_is_not_a_fault(registry, profile):
    """The UAT host answers on its default port; 25004's certificate expired.

    Two live replies told UAT partners to "use 25004", and the partner who
    tried it reported `SEC_E_CERT_EXPIRED` at the TLS handshake -- while their
    port-less URL had been returning real responses all along.
    """
    result = run(registry, profile, url="https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced")
    assert not result.has_rule("URL.PORT")


def test_port_finding_declares_itself_a_business_rule(registry, profile):
    """The published documentation omits the port, so the finding must not
    claim documentation as its authority."""
    result = run(
        registry, profile, url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced"
    )
    assert result.by_rule("URL.PORT")[0].authority is RuleAuthority.BUSINESS_RULE


def test_wrong_api_version(registry, profile):
    result = run(
        registry, profile, url="https://staging.eko.in:25004/ekoapi/v2/tools/kyc/pan-advanced"
    )
    issue = result.by_rule("URL.API_VERSION")[0]
    assert issue.expected_value == "/ekoapi/v3"


@pytest.mark.parametrize(
    "url",
    [
        "https://staging.eko.in:25004/EKOAPI/V3/tools/kyc/pan-advanced",
        "https://staging.eko.in:25004/EkoApi/V3/tools/kyc/pan-advanced",
    ],
)
def test_api_version_comparison_is_case_insensitive(registry, profile, url):
    result = run(registry, profile, url=url)
    assert not result.has_rule("URL.API_VERSION")
    assert not result.has_rule("URL.ENDPOINT")


def test_malformed_url(registry, profile):
    result = run(registry, profile, url="ht!tp:/ /nonsense")
    assert result.has_rule("URL.MALFORMED")
    # Component rules do not pile on when the URL cannot be parsed at all.
    assert not result.has_rule("URL.HOST")
    assert not result.has_rule("URL.PORT")


def test_missing_url(registry, profile):
    result = run(registry, profile, url=None)
    issue = result.by_rule("URL.NO_URL")[0]
    assert issue.status is ValidationStatus.MISSING
    assert not result.has_rule("URL.HOST")
    assert "url: not provided" in " ".join(result.missing_information)


def test_documented_endpoint_passes(registry, profile):
    assert not run(registry, profile, url=GOOD_URL).has_rule("URL.ENDPOINT")


def test_unknown_endpoint_is_unconfirmed_never_wrong(registry, profile):
    result = run(
        registry, profile, url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/mystery"
    )
    issue = result.by_rule("URL.ENDPOINT")[0]
    assert issue.status is ValidationStatus.UNCONFIRMED
    assert issue.confidence is Confidence.UNCONFIRMED
    assert "Unable to confirm" in issue.explanation
    assert "wrong" not in issue.explanation.lower()


def test_url_failure_does_not_suppress_auth_or_method(registry, profile):
    """The whole point of the aggregator, in one assertion."""
    result = run(
        registry,
        profile,
        url="https://api.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced",
        method="GET",
        body={"user_code": "12345678", "initiator_id": "1", "pan": "A", "name": "n"},
    )
    assert result.has_rule("URL.HOST")
    assert result.has_rule("URL.PORT")
    assert result.has_rule("METHOD.MATCH")
    assert result.has_rule("AUTH.USER_CODE")


def test_ambiguous_url_evidence_lowers_confidence(registry, profile):
    result = diagnose(
        make_context(
            registry,
            profile,
            make_request(url="https://api.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced",
                         ambiguous={"url"}),
        )
    )
    assert result.by_rule("URL.HOST")[0].confidence is Confidence.LIKELY


def test_wrong_version_does_not_suppress_endpoint_or_method_checks(registry, profile):
    """A v2 prefix is one mistake, not a reason to stop checking everything else."""
    result = run(
        registry,
        profile,
        url="https://staging.eko.in:25004/ekoapi/v2/tools/kyc/pan-advanced",
        method="GET",
    )
    assert result.has_rule("URL.API_VERSION")
    assert not result.has_rule("URL.ENDPOINT")  # endpoint was still located
    assert result.has_rule("METHOD.MATCH")  # and its method still checked


class TestABarePathIsIncompleteNotMalformed:
    """A rooted path is the one shape `parsed_url` refuses that is not broken.

    Live thread ``1a05c7c63de1155f``. Emitting the path as the URL made
    `URL.MALFORMED` fire, which told a partner their URL "could not be parsed
    as a valid URL" about a path that was exactly right.
    """

    PATH = "/ekoicici/v1/customer/payment/bbps/bill?initiator_id=6000030224"

    def test_malformed_does_not_fire_on_a_bare_path(self, registry, profile):
        context = make_context(registry, profile, make_request(url=self.PATH, method="GET"))
        assert url.UrlParseRule().evaluate(context) == []

    def test_the_host_is_asked_for_instead(self, registry, profile):
        context = make_context(registry, profile, make_request(url=self.PATH, method="GET"))
        issues = url.UrlHostStatedRule().evaluate(context)
        assert [i.issue_code for i in issues] == [IssueCode.HOST_NOT_STATED]
        assert issues[0].status is ValidationStatus.MISSING
        assert issues[0].confidence is Confidence.UNCONFIRMED

    def test_a_genuinely_malformed_url_still_reports_malformed(self, registry, profile):
        context = make_context(
            registry, profile, make_request(url="ht!tp:/ /nonsense", method="GET")
        )
        assert [i.issue_code for i in url.UrlParseRule().evaluate(context)] == [
            IssueCode.MALFORMED_URL
        ]
        assert url.UrlHostStatedRule().evaluate(context) == []

    def test_a_complete_url_asks_for_no_host(self, registry, profile):
        context = make_context(registry, profile, make_request())
        assert url.UrlHostStatedRule().evaluate(context) == []

    def test_the_host_and_port_rules_stay_silent_on_a_bare_path(self, registry, profile):
        """They must not invent a fault about a host the partner never stated."""
        context = make_context(registry, profile, make_request(url=self.PATH, method="GET"))
        assert url.UrlHostRule().evaluate(context) == []
        assert url.UrlPortRule().evaluate(context) == []
