"""Known problems on our side.

Not a defect in the partner's request, and deliberately not mixed into the list
of things they must change -- they cannot fix it, and presenting it as an action
item would be misleading. It is recorded as a finding so the reply and the
operator log both carry it, and so the drafting policy can see it.
"""

from __future__ import annotations

from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import Issue
from app.diagnosis.registry import ValidationRule
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)


class ServiceAdvisoryRule(ValidationRule):
    """An endpoint we know is failing at our end, from ``config/service_advisories.json``.

    **It owns every advisory there is.** `SERVICE.AVAILABILITY` sat beside it until
    2026-09-21, reading the Integration Guide's own *Not working* table; the Guide was
    deleted when the MCP bundle became the only source of truth, so that rule had no
    source left and went with it. The two were separated precisely because `_dedupe`
    keys on `(rule_id, field)` and one outage reported by both would reach a partner
    twice under two ids -- which is what happens the moment they share an authority.
    """

    rule_id = "SERVICE.ADVISORY"
    category = IssueCategory.SERVICE
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        advisory = context.advisory()
        if advisory is None or advisory.source is not self.authority:
            return []
        return [_reported(context, advisory, self)]


def _reported(context: DiagnosisContext, advisory, rule: ValidationRule) -> Issue:
    detail = advisory.summary
    if advisory.since:
        detail = f"{detail} (known since {advisory.since})"
    return Issue(
        issue_code=IssueCode.SERVICE_ADVISORY,
        category=rule.category,
        field_name="service",
        # NOT_APPLICABLE: nothing in the partner's request is wrong here.
        status=ValidationStatus.NOT_APPLICABLE,
        rule_id=rule.rule_id,
        authority=rule.authority,
        confidence=Confidence.CONFIRMED,
        evidence_reference=context.ref("url"),
        provided_value=advisory.endpoint_path,
        explanation=detail,
        solution=(
            "This is being handled at our end; no change is required from the "
            "partner for it."
        ),
    )
