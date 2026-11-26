"""Golden regression suite.

To update after a deliberate rule change:

    GOLDEN_REGENERATE=1 .venv/bin/python -m pytest tests/golden -q

and explain the diff in the commit message. Regeneration refuses to run in CI.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import production_registry
from app.partners.models import PartnerResolution
from tests.conftest import PROD_NOW, make_prod_profile
from tests.golden.cases import ALL_CASES, CASES

CASE_DIR = Path(__file__).parent / "cases"
REGENERATE = os.environ.get("GOLDEN_REGENERATE") == "1"


def _diagnose(case, registry, profile):
    """Build the context this case calls for, then diagnose it.

    Production cases carry their own profile and partner: the credentials are
    per-partner, so "the same request" is not a complete description of a
    production case without saying whose it is.
    """
    if case.environment != "production":
        context = build_context(
            request=case.request,
            profile=profile,
            registry=registry,
            response=case.response,
        )
        return diagnose(context)

    partner = case.partner if case.partner is not None else _UNRESOLVED
    context = build_context(
        request=case.request,
        profile=make_prod_profile(partner.credentials),
        registry=registry,
        response=case.response,
        partner=partner,
        # Fixed, so a golden file never changes with the calendar.
        now=PROD_NOW,
        # What `pipeline.environment.context_for` passes on the production
        # branch. Without it `AUTH.SANDBOX_CREDENTIAL` is unaskable here, and a
        # golden suite that cannot reach a registered rule is what
        # `test_every_rule_that_can_fire_has_a_golden_case` exists to prevent.
        staging_reference=profile,
        foreign_credential_owners=case.foreign_credential_owners,
    )
    return diagnose(context, production_registry())


#: What "we could not work out who this is" looks like, for the case that is
#: about exactly that.
_UNRESOLVED = PartnerResolution.insufficient(
    ("your Eko code (CSP code)", "the initiator_id you are sending")
)


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.name)
def test_golden_output_is_unchanged(case, registry, profile):
    result = _diagnose(case, registry, profile)
    actual = result.to_json()
    path = CASE_DIR / f"{case.name}.json"

    if REGENERATE:
        assert not os.environ.get("CI"), "refusing to regenerate golden files in CI"
        path.write_text(actual + "\n", encoding="utf-8")
        pytest.skip(f"regenerated {path.name}")

    assert path.exists(), (
        f"missing golden file {path.name}; run with GOLDEN_REGENERATE=1 to create it"
    )
    assert json.loads(actual) == json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.name)
def test_golden_case_intent(case, registry, profile):
    """The declared intent of each case, checked independently of the snapshot,
    so a wrongly regenerated golden file cannot quietly redefine the case."""
    result = _diagnose(case, registry, profile)
    reported = {issue.rule_id for issue in result.issues}
    for rule_id in case.expect_rules:
        assert rule_id in reported, f"{case.name}: expected {rule_id}, got {sorted(reported)}"
    if case.expect_issue_count is not None:
        assert len(result.issues) == case.expect_issue_count, (
            f"{case.name}: expected {case.expect_issue_count} issues, "
            f"got {sorted(reported)}"
        )


def test_the_five_issue_case_really_reports_five(registry, profile):
    """Spelled out separately because it is the project's headline requirement."""
    case = next(c for c in CASES if c.name == "010_multiple_issues")
    result = _diagnose(case, registry, profile)
    assert len(result.issues) == 5
    assert {i.rule_id for i in result.issues} == {
        "URL.HOST",
        "URL.PORT",
        "METHOD.MATCH",
        "AUTH.USER_CODE",
        "HEADER.CONTENT_TYPE",
    }
    # Each finding stands on its own rule and its own evidence.
    assert all(i.rule_id and i.evidence_reference for i in result.issues)


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.name)
def test_repeated_diagnosis_is_identical(case, registry, profile):
    first = _diagnose(case, registry, profile)
    second = _diagnose(case, registry, profile)
    assert first.to_json() == second.to_json()


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.name)
def test_no_issue_leaks_a_configured_secret(case, registry, profile):
    from tests.conftest import FIXTURE_CREDENTIALS

    result = _diagnose(case, registry, profile)
    blob = result.to_json()
    for name in ("developer_key", "secret_key", "auth_key"):
        value = FIXTURE_CREDENTIALS[name]
        if value in blob:
            # Only ever as a stated correct value on that field's own finding.
            owning = [
                i for i in result.issues if i.expected_value == value and i.field_name == name
            ]
            assert owning, f"{case.name}: {name} appeared outside its own finding"
