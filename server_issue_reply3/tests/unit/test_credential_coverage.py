"""Every staging credential is checked on every request, and says so.

An Issue only ever means "something is wrong". Without a positive record, a
reviewer cannot tell a credential that was verified and correct from one that
was never looked at.
"""

from __future__ import annotations

from app.diagnosis.engine import diagnose
from app.domain.enums import ValidationStatus
from app.drafting.drafter import build_draft
from tests.conftest import good_body, good_headers, make_context, make_request

ALL_CREDENTIALS = {
    "user_code",
    "initiator_id",
    "developer_key",
    "secret_key",
    "secret_key_timestamp",
    "auth_key",
}


def test_all_six_credentials_are_checked_on_a_perfect_request(registry, profile):
    result = diagnose(make_context(registry, profile))
    assert {c.field_name for c in result.checks} == ALL_CREDENTIALS
    assert all(c.status is ValidationStatus.VALID for c in result.checks)
    assert result.issues == ()


def test_all_six_are_checked_even_when_most_are_wrong(registry, profile):
    result = diagnose(
        make_context(
            registry,
            profile,
            make_request(
                headers=good_headers(
                    developer_key="x",
                    **{"secret-key": "x", "secret-key-timestamp": "x", "auth-key": "x"},
                ),
                body=good_body(user_code="x", initiator_id="x"),
            ),
        )
    )
    assert {c.field_name for c in result.checks} == ALL_CREDENTIALS
    assert all(c.status is ValidationStatus.INVALID for c in result.checks)


def test_absent_credentials_are_recorded_as_missing_not_omitted(registry, profile):
    headers = good_headers()
    del headers["secret-key"]
    del headers["auth-key"]
    result = diagnose(make_context(registry, profile, make_request(headers=headers)))
    by_field = {c.field_name: c.status for c in result.checks}
    assert by_field["secret_key"] is ValidationStatus.MISSING
    assert by_field["auth_key"] is ValidationStatus.MISSING
    assert by_field["developer_key"] is ValidationStatus.VALID
    assert len(by_field) == 6


def test_checks_are_recorded_in_a_stable_order(registry, profile):
    result = diagnose(make_context(registry, profile))
    fields = [c.field_name for c in result.checks]
    assert fields == sorted(fields)
    assert [c.field_name for c in diagnose(make_context(registry, profile)).checks] == fields


def test_checks_appear_in_the_serialised_result(registry, profile):
    blob = diagnose(make_context(registry, profile)).to_json()
    for field_name in ALL_CREDENTIALS:
        assert field_name in blob


def test_a_refused_production_request_records_no_credential_checks(registry, profile):
    """Nothing was checked, so nothing may claim to have been."""
    result = diagnose(
        make_context(
            registry,
            profile,
            make_request(
                url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced",
                headers=good_headers(
                    developer_key="theirs",
                    **{
                        "secret-key": "theirs",
                        "secret-key-timestamp": "1799999999999",
                        "auth-key": "11111111-1111-4111-8111-111111111111",
                    },
                ),
                body=good_body(user_code="99887766", initiator_id="8888888888"),
            ),
        )
    )
    assert result.checks == ()


def test_the_draft_tells_the_partner_which_credentials_are_already_correct(registry, profile):
    """Someone facing four corrections otherwise regenerates all six and
    introduces a new error."""
    context = make_context(
        registry, profile, make_request(body=good_body(user_code="12345678"))
    )
    body = build_draft(context, diagnose(context)).body
    assert "correct and need no change" in body
    assert "Developer Key" in body
    assert "Initiator Id" not in body  # label casing must read naturally
    assert "Initiator ID" in body


def test_the_draft_cites_the_documentation(registry, profile):
    """The documentation is the source of truth, so the reply points at it."""
    context = make_context(
        registry, profile, make_request(body=good_body(user_code="12345678"))
    )
    body = build_draft(context, diagnose(context)).body
    assert "https://eps.eko.in/docs/pan-advanced" in body
    assert "PAN Advanced" in body


def test_no_documentation_link_is_invented_when_the_endpoint_is_unknown(registry, profile):
    context = make_context(
        registry,
        profile,
        make_request(url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/mystery"),
    )
    body = build_draft(context, diagnose(context)).body
    assert "eps.eko.in/docs" not in body
