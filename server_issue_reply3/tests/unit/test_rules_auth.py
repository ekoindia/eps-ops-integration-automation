"""Credential rules: exact match against fixed staging constants.

Staging credentials do not rotate, so there is no signature to recompute and no
freshness window to apply. These tests also pin the two things that must never
happen: a bare "authentication failed", and the HMAC derivation formula leaking
into partner-facing text.
"""

from __future__ import annotations

import pytest

from app.curlgen.builder import build_pair
from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence, IssueCode, ValidationStatus
from tests.conftest import (
    FIXTURE_CREDENTIALS,
    good_body,
    good_headers,
    make_context,
    make_request,
)

#: `AUTH.AUTH_KEY` is deliberately absent. The rule is still registered and
#: still records its check, but it never reports: the Authenticator Key is not
#: a header of any documented API and it is the key a `secret-key` is derived
#: from, so asking a partner to send it was the wrong instruction to give.
#: See `CredentialSpec.partner_facing`.
ALL_REPORTING_AUTH_RULES = (
    "AUTH.USER_CODE",
    "AUTH.INITIATOR_ID",
    "AUTH.DEVELOPER_KEY",
    "AUTH.SECRET_KEY",
    "AUTH.SECRET_KEY_TIMESTAMP",
)


def run(registry, profile, **kwargs):
    return diagnose(make_context(registry, profile, make_request(**kwargs)))


def test_all_correct_credentials_produce_no_auth_issues(registry, profile):
    result = run(registry, profile)
    assert [i.rule_id for i in result.issues if i.category == "AUTH"] == []


def test_wrong_user_code_names_the_field_and_the_correct_value(registry, profile):
    result = run(registry, profile, body=good_body(user_code="12345678"))
    issue = result.by_rule("AUTH.USER_CODE")[0]
    assert issue.issue_code is IssueCode.WRONG_USER_CODE
    assert issue.provided_value == "12345678"
    assert issue.expected_value == "20810200"
    assert issue.status is ValidationStatus.INVALID
    assert issue.confidence is Confidence.CONFIRMED
    assert issue.solution == "Please use the staging user code 20810200."


def test_wrong_user_code_is_never_reported_as_a_generic_auth_failure(registry, profile):
    result = run(registry, profile, body=good_body(user_code="12345678"))
    text = " ".join(i.explanation + i.solution for i in result.issues).lower()
    assert "authentication failed" not in text


def test_wrong_initiator_id(registry, profile):
    issue = run(registry, profile, body=good_body(initiator_id="1111111111")).by_rule(
        "AUTH.INITIATOR_ID"
    )[0]
    assert issue.issue_code is IssueCode.WRONG_INITIATOR_ID
    assert issue.provided_value == "1111111111"


def test_wrong_developer_key(registry, profile):
    issue = run(registry, profile, headers=good_headers(developer_key="nope")).by_rule(
        "AUTH.DEVELOPER_KEY"
    )[0]
    assert issue.issue_code is IssueCode.WRONG_DEVELOPER_KEY
    assert issue.expected_value == FIXTURE_CREDENTIALS["developer_key"]


def test_wrong_secret_key(registry, profile):
    issue = run(registry, profile, headers=good_headers(**{"secret-key": "wrong"})).by_rule(
        "AUTH.SECRET_KEY"
    )[0]
    assert issue.issue_code is IssueCode.WRONG_SECRET_KEY


def test_wrong_timestamp_is_an_exact_match_failure_not_a_freshness_failure(registry, profile):
    """Staging's timestamp is a fixed constant; an old value is not "expired"."""
    issue = run(
        registry, profile, headers=good_headers(**{"secret-key-timestamp": "1600000000000"})
    ).by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0]
    assert issue.issue_code is IssueCode.WRONG_SECRET_KEY_TIMESTAMP
    assert issue.expected_value == FIXTURE_CREDENTIALS["secret_key_timestamp"]
    for word in ("expire", "stale", "skew", "current time"):
        assert word not in (issue.explanation + issue.solution).lower()


def test_a_wrong_auth_key_is_checked_but_never_reported(registry, profile):
    """It used to be a numbered fix reading "Please use: <the staging
    Authenticator Key>", and the corrected cURL carried the header. Both were
    wrong in the same way: no documented API takes that header, and the value
    behind it is what a `secret-key` is generated from."""
    result = run(registry, profile, headers=good_headers(**{"auth-key": "nope"}))
    assert result.by_rule("AUTH.AUTH_KEY") == ()
    # Still visible to an operator, which is the point of keeping the check.
    assert "auth_key" in {c.field_name for c in result.checks}


def test_the_corrected_command_drops_the_auth_key_header(registry, profile):
    """Whatever the header holds -- our key or theirs -- it does not belong in
    a command we hand back. `AuthKeyExposureRule` tells them to remove it."""
    context = make_context(
        registry, profile, make_request(headers=good_headers(**{"auth-key": "nope"}))
    )
    curls = build_pair(context, diagnose(context))
    assert "auth-key" not in (curls.corrected or "")


def test_every_wrong_credential_is_reported_independently(registry, profile):
    result = run(
        registry,
        profile,
        headers=good_headers(
            developer_key="x",
            **{"secret-key": "x", "secret-key-timestamp": "x", "auth-key": "x"},
        ),
        body=good_body(user_code="x", initiator_id="x"),
    )
    reported = {i.rule_id for i in result.issues if i.category == "AUTH"}
    assert reported == set(ALL_REPORTING_AUTH_RULES)


def test_absent_credential_is_missing_not_valid(registry, profile):
    """A field the partner never showed us must never be called correct.

    Recorded as a **check**, not as a finding: `pan-advanced` does not document
    `user_code` as a request parameter -- only 15 of the 101 endpoints do -- so
    asking for it here told a partner who had correctly omitted it to add it.
    The audit record still says it was looked at and was not there.
    """
    body = good_body()
    del body["user_code"]
    result = run(registry, profile, body=body)
    assert result.by_rule("AUTH.USER_CODE") == ()
    check = {c.field_name: c.status for c in result.checks}["user_code"]
    assert check is ValidationStatus.MISSING


def test_an_absent_credential_the_endpoint_documents_is_still_asked_for(registry, profile):
    """The gate is about the documentation, not about payload credentials.

    `initiator_id` **is** in `pan-advanced`'s parameter set, so its absence is
    still a finding with everything a partner needs to fix it. If this passes
    while the test above also passes, the gate is reading the endpoint rather
    than suppressing a whole class.
    """
    body = good_body()
    del body["initiator_id"]
    issue = run(registry, profile, body=body).by_rule("AUTH.INITIATOR_ID")[0]
    assert issue.status is ValidationStatus.MISSING
    assert issue.issue_code is IssueCode.MISSING_CREDENTIAL
    assert issue.confidence is Confidence.UNCONFIRMED
    assert issue.provided_value is None
    assert any("initiator_id" in note for note in result_notes(registry, profile, body))


def result_notes(registry, profile, body):
    return run(registry, profile, body=body).missing_information


def test_credential_may_be_supplied_as_a_header_instead_of_a_body_field(registry, profile):
    body = good_body()
    del body["user_code"]
    result = run(
        registry, profile, headers=good_headers(user_code="20810200"), body=body
    )
    assert not result.has_rule("AUTH.USER_CODE")


def test_secret_sharing_disabled_withholds_the_value(registry, strict_profile):
    result = diagnose(
        make_context(
            registry,
            strict_profile,
            make_request(headers=good_headers(**{"secret-key": "wrong"})),
        )
    )
    issue = result.by_rule("AUTH.SECRET_KEY")[0]
    assert FIXTURE_CREDENTIALS["secret_key"] not in (issue.expected_value or "")
    assert "withheld" in (issue.expected_value or "").lower()
    assert "does not match the configured" in issue.solution


def test_non_sensitive_values_are_still_shown_when_sharing_is_disabled(registry, strict_profile):
    result = diagnose(
        make_context(
            registry, strict_profile, make_request(body=good_body(user_code="12345678"))
        )
    )
    assert result.by_rule("AUTH.USER_CODE")[0].expected_value == "20810200"


@pytest.mark.parametrize("forbidden", ["HMAC", "hmac", "base64", "HMAC-SHA256"])
def test_the_signing_formula_never_appears_in_partner_facing_text(
    registry, profile, forbidden
):
    """Owner instruction: partners cannot act on a derivation formula, so it is
    on a never-emit list. Give them the literal value instead."""
    result = run(
        registry,
        profile,
        headers=good_headers(**{"secret-key": "wrong", "secret-key-timestamp": "wrong"}),
    )
    text = " ".join(
        (i.explanation or "") + (i.solution or "") + (i.expected_value or "")
        for i in result.issues
    )
    assert forbidden not in text


def test_ambiguous_credential_evidence_lowers_confidence(registry, profile):
    result = diagnose(
        make_context(
            registry,
            profile,
            make_request(body=good_body(user_code="12345678"), ambiguous={"user_code"}),
        )
    )
    assert result.by_rule("AUTH.USER_CODE")[0].confidence is Confidence.LIKELY
