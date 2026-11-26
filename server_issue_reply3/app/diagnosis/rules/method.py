"""HTTP method rule.

Deliberately independent of whether the URL was correct: the registry resolves
an endpoint by path alone, so a partner calling the right path with the wrong
verb gets "wrong method", not "unknown endpoint".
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


class HttpMethodRule(ValidationRule):
    rule_id = "METHOD.MATCH"
    category = IssueCategory.METHOD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        if context.endpoint_status is ValidationStatus.MISSING:
            return []  # no URL at all; URL.NO_URL already says so

        provided = (context.request.method or "").upper() or None

        if context.endpoint_status is ValidationStatus.UNCONFIRMED:
            return [
                Issue(
                    issue_code=IssueCode.METHOD_UNCONFIRMED,
                    category=self.category,
                    field_name="http_method",
                    status=ValidationStatus.UNCONFIRMED,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.UNCONFIRMED,
                    evidence_reference=context.ref("method"),
                    provided_value=provided,
                    explanation=(
                        "The HTTP method could not be verified because the endpoint "
                        "could not be confirmed from the documentation."
                    ),
                    solution="Please confirm the endpoint so we can verify the expected method.",
                )
            ]

        documented = context.registry.documented_methods(context.endpoint_path or "")
        if not documented:
            return []

        if provided is None:
            if context.no_request_was_shared:
                # A response pasted on its own: there is no request to have
                # left the method out of. `URL.NO_URL` asks for the request,
                # once; a numbered "the method was not visible" beside it is
                # the same ask again, ranked as though it were a fault.
                return []
            return [
                Issue(
                    issue_code=IssueCode.METHOD_UNCONFIRMED,
                    category=self.category,
                    field_name="http_method",
                    status=ValidationStatus.MISSING,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.UNCONFIRMED,
                    evidence_reference=context.ref("method"),
                    expected_value=", ".join(documented),
                    explanation="The HTTP method used was not visible in what was shared.",
                    solution=(
                        f"This endpoint expects {', '.join(documented)}. "
                        "Please confirm the method you are using."
                    ),
                )
            ]

        if provided in documented:
            return []

        return [
            Issue(
                issue_code=IssueCode.WRONG_HTTP_METHOD,
                category=self.category,
                field_name="http_method",
                status=ValidationStatus.INVALID,
                rule_id=self.rule_id,
                authority=self.authority,
                confidence=(
                    Confidence.LIKELY if context.is_ambiguous("method") else Confidence.CONFIRMED
                ),
                evidence_reference=context.ref("method"),
                provided_value=provided,
                expected_value=", ".join(documented),
                explanation=(
                    f"The endpoint expects {', '.join(documented)}, "
                    f"but the request is using {provided}."
                ),
                solution=f"Please change the request method to {documented[0]}.",
            )
        ]
