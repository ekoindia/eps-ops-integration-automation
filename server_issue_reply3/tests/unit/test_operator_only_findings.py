"""I5 — our own missing configuration never reaches a partner.

On one live production reply (Techglow, daily KYC) the last bullet under
"could not be verified — please confirm on your end" was

    Developer Key — No expected developer key is configured for production,
    so it could not be checked.

That sentence is about this deployment. It stays in the stored result and the
run log, and every partner-facing path is built from
`DiagnosisResult.partner_facing()`.
"""

from __future__ import annotations

import pytest

from app.domain.enums import OPERATOR_ONLY, IssueCode
from app.drafting.drafter import build_draft
from app.drafting.guard import OPERATOR_PHRASES, check
from tests.golden.cases import ALL_CASES
from tests.golden.test_golden import _diagnose

_CASES = {case.name: case for case in ALL_CASES}
_LEAK = "is configured for"


@pytest.fixture
def unconfigured(registry, profile):
    """A production case where we hold no expected developer key."""
    from app.diagnosis.context import build_context
    from tests.conftest import PROD_NOW, make_prod_profile

    case = _CASES["prod_030_sandbox_credentials_on_production"]
    result = _diagnose(case, registry, profile)
    context = build_context(
        request=case.request,
        profile=make_prod_profile(case.partner.credentials if case.partner else None),
        registry=registry,
        response=case.response,
        partner=case.partner,
        now=PROD_NOW,
        staging_reference=profile,
        foreign_credential_owners=case.foreign_credential_owners,
    )
    assert any(
        i.issue_code is IssueCode.CREDENTIAL_NOT_CONFIGURED for i in result.issues
    ), "premise: the case leaves a credential we cannot compare"
    return context, result


def test_the_stored_result_keeps_it(unconfigured):
    """The audit record must say what was not compared."""
    _context, result = unconfigured
    assert any(i.issue_code in OPERATOR_ONLY for i in result.issues)


def test_the_partner_facing_view_drops_it(unconfigured):
    _context, result = unconfigured
    view = result.partner_facing()
    assert not any(i.issue_code in OPERATOR_ONLY for i in view.issues)
    assert view.diagnosis_id == result.diagnosis_id, "a view, not a new diagnosis"


def test_the_template_reply_does_not_state_it(unconfigured):
    context, result = unconfigured
    draft = build_draft(context, result, subject="KYC failing")
    assert _LEAK not in draft.body


def test_a_rewrite_that_rebuilds_the_sentence_is_rejected(unconfigured):
    """Filtering the input alone leaves the next model free to reconstruct it."""
    context, result = unconfigured
    baseline = build_draft(context, result, subject="KYC failing").body
    rewrite = baseline + (
        "\nDeveloper Key — No expected developer key is configured for production."
    )
    verdict = check(rewrite, baseline, result.partner_facing())
    assert not verdict.ok
    assert any("our own configuration" in v for v in verdict.violations)


@pytest.mark.parametrize(
    "ordinary",
    [
        "Your callback URL is configured correctly.",
        "Please make sure the service is configured on your account.",
    ],
)
def test_the_guard_does_not_catch_ordinary_sentences(ordinary):
    assert not any(p.search(ordinary) for p in OPERATOR_PHRASES)


def test_the_reply_does_not_ask_for_what_was_sent(unconfigured):
    """The replay regression: dropping the finding un-covered its
    `missing_information` note, and the reply asked for the developer key the
    partner had already sent."""
    context, result = unconfigured
    view = result.partner_facing()
    removed = {i.field_name for i in result.issues if i.issue_code in OPERATOR_ONLY}
    assert not any(note.partition(":")[0].strip() in removed for note in view.missing_information)
    body = build_draft(context, result, subject="KYC failing").body
    for field in removed:
        assert f"the {field.replace('_', ' ')} you are using" not in body.lower()
