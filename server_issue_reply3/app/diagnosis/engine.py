"""The deterministic diagnosis engine.

Contract, enforced by tests in ``tests/unit/test_import_boundary.py`` and
``tests/golden/``:

* no LLM, no OCR, no email client, no HTTP client is importable from here;
* no clock is read (``context.now`` is injected);
* no randomness (``diagnosis_id`` is a content hash);
* every rule runs -- no rule suppresses another;
* the same input yields a byte-identical result;
* a request that is not against this profile's environment is refused outright
  rather than judged by rules that do not apply to it.

That last point is a statement about *mismatch*, not about production. Both
environments are diagnosed now, each by its own rule set. What is still refused
is a request whose environment could not be established at all, and a production
request handed to the staging profile -- staging knows one correct port, one
user code and one credential set, and applied to a production request it would
confidently instruct a live partner to switch to UAT credentials.
"""

from __future__ import annotations

import logging

from app.diagnosis.aggregation import aggregate
from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import CheckRecord, DiagnosisResult, Issue
from app.diagnosis.registry import RuleRegistry, ValidationRule, registry_for
from app.domain.enums import (
    Confidence,
    DetectedEnvironment,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)
from app.domain.models import EvidenceRef

logger = logging.getLogger(__name__)


def diagnose(
    context: DiagnosisContext,
    registry: RuleRegistry | None = None,
) -> DiagnosisResult:
    if _mismatched(context):
        # The request and the profile disagree about which environment this is.
        # Judging it anyway means answering with the wrong environment's
        # constants -- specific, confident and wrong. Refuse instead.
        return aggregate(context, [_out_of_scope(context)], [], ())

    rules = registry or registry_for(context.profile.name)
    issues: list[Issue] = []
    checks: list[CheckRecord] = []
    degradations: list[str] = []

    for rule in rules.ordered_rules():
        try:
            issues.extend(rule.evaluate(context))
        except Exception as exc:  # one broken rule must not cost the others
            logger.exception("rule %s raised", rule.rule_id)
            issues.append(_rule_error(rule, exc))
            degradations.append(f"rule {rule.rule_id} raised {type(exc).__name__}")

        # `record()` is attempted even when `evaluate()` raised, and in its own
        # `try`. The two answer different questions -- "what is wrong" and
        # "what did we check" -- and sharing one `try` meant a rule that threw
        # while looking for a fault also erased the proof it had looked.
        # `tests/unit/test_credential_coverage.py` asserts all six credentials
        # carry a record; one throwing rule used to break that silently.
        try:
            checks.extend(rule.record(context))
        except Exception as exc:
            logger.exception("rule %s record raised", rule.rule_id)
            degradations.append(
                f"rule {rule.rule_id} could not record what it checked "
                f"({type(exc).__name__})"
            )

    return aggregate(context, issues, checks, tuple(degradations))


def _mismatched(context: DiagnosisContext) -> bool:
    """Whether the detected environment and the loaded profile disagree.

    ``UNKNOWN`` deliberately does **not** count. A request whose environment we
    could not establish is still diagnosed: a missing URL, an unparseable one,
    an undocumented endpoint and a wrong HTTP method are all findings that hold
    whichever environment the partner meant. What an unknown environment
    withholds is the *values* -- ``environment_confirmed`` is false, so no rule
    quotes an expected credential -- and the drafter refuses to create a reply.
    Refusing here instead would throw away every finding that was still valid.
    """
    detected = context.environment.detected
    if detected is DetectedEnvironment.UNKNOWN:
        return False
    return str(detected).lower() != context.profile.name.lower()


def _out_of_scope(context: DiagnosisContext) -> Issue:
    detected = context.environment.detected
    return Issue(
        issue_code=IssueCode.OUT_OF_SCOPE_ENVIRONMENT,
        category=IssueCategory.ENGINE,
        field_name="environment",
        status=ValidationStatus.NOT_APPLICABLE,
        rule_id="ENGINE.ENVIRONMENT_SCOPE",
        authority=RuleAuthority.CONFIGURATION,
        confidence=Confidence.CONFIRMED,
        evidence_reference=context.ref("url"),
        provided_value=str(detected),
        expected_value=context.profile.name.upper(),
        explanation=(
            f"This request is against {str(detected).lower()}, but it was checked against "
            f"the {context.profile.name} configuration ({context.environment.reason})."
        ),
        solution="This ticket needs a human reviewer; no automated reply was drafted.",
    )


def _rule_error(rule: ValidationRule, exc: Exception) -> Issue:
    return Issue(
        issue_code=IssueCode.RULE_ERROR,
        category=IssueCategory.ENGINE,
        field_name=rule.rule_id,
        status=ValidationStatus.UNCONFIRMED,
        rule_id=f"ENGINE.RULE_ERROR.{rule.rule_id}",
        authority=RuleAuthority.CONFIGURATION,
        confidence=Confidence.UNCONFIRMED,
        evidence_reference=EvidenceRef.absent("rule raised before producing a finding"),
        explanation=(
            f"The {rule.rule_id} check could not complete ({type(exc).__name__}). "
            "Other checks were unaffected."
        ),
        solution="Report this to the automation maintainer; the remaining findings still stand.",
    )
