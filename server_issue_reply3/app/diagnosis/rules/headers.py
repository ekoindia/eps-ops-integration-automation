"""Header rules.

Header *names* are compared case-insensitively, per HTTP semantics; header
*values* are compared exactly.

Credential-bearing headers are handled by the AUTH rules, not here -- otherwise
a missing ``secret-key`` would produce two findings saying the same thing with
different rule ids.
"""

from __future__ import annotations

from app.config.environments import CREDENTIALS, MULTIPART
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

_CONTENT_TYPE = "content-type"

#: Only used when the documentation does not state one. 100 of the 101
#: documented endpoints are JSON, which is exactly why this was hardcoded --
#: and the one that is not is `PUT /admin/network/agent/{user_code}/
#: aeps-fingpay/activate`, which takes `multipart/form-data` because three of
#: its required fields are file uploads. A rule whose authority is
#: DOCUMENTATION must read the documentation: telling that partner to send
#: `application/json` is instructing them to keep doing the thing that is
#: failing.
_DEFAULT_CONTENT_TYPE = "application/json"


_CREDENTIAL_HEADERS = {
    name.lower().replace("_", "-") for spec in CREDENTIALS for name in spec.header_names
}


def _canonical(name: str) -> str:
    return name.lower().replace("_", "-")


def _also(accepted: tuple[str, ...], expected: str) -> str:
    """" (this endpoint also accepts X)", or nothing.

    The alternatives live in prose rather than in ``expected_value`` because
    that field is written into the corrected cURL and compared verbatim by the
    fact guard -- it has to stay one runnable media type.
    """
    others = [t for t in accepted if t != expected]
    if not others:
        return ""
    joined = " or ".join(others)
    return f" (it also accepts {joined})"


class RequiredHeaderRule(ValidationRule):
    rule_id = "HEADER.REQUIRED"
    category = IssueCategory.HEADER
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        issues: list[Issue] = []
        for header in endpoint.required_headers():
            canonical = _canonical(header.name)
            if canonical == _CONTENT_TYPE or canonical in _CREDENTIAL_HEADERS:
                continue
            if context.request.has_header(header.name):
                continue
            if context.request.declares_header(header.name):
                # Named as sent, value not shown. Nothing about it is absent.
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.MISSING_HEADER,
                    category=self.category,
                    field_name=header.name,
                    status=ValidationStatus.MISSING,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.UNCONFIRMED,
                    evidence_reference=context.ref(f"header:{header.name}"),
                    expected_value=header.name,
                    explanation=(
                        f"The required header {header.name} was not present in the "
                        "request you shared."
                    ),
                    solution=f"Please include the {header.name} header in the request.",
                )
            )
        return issues


class ContentTypeRule(ValidationRule):
    rule_id = "HEADER.CONTENT_TYPE"
    category = IssueCategory.HEADER
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        if not any(_canonical(h.name) == _CONTENT_TYPE for h in endpoint.required_headers()):
            return []

        expected = endpoint.documented_content_type() or _DEFAULT_CONTENT_TYPE
        accepted = context.profile.accepted_content_types(expected)
        tolerated = context.profile.tolerated_content_types(expected)
        provided = context.request.header(_CONTENT_TYPE)
        if provided is None and expected == MULTIPART:
            # E1's second consequence. On the one endpoint documented as
            # multipart, **curl sets this header itself** -- it carries the
            # boundary, and the documentation says outright not to hardcode it.
            # So "the Content-Type header was not present" is not merely
            # unhelpful here, it asks the partner to do the one thing they must
            # not, in the same reply whose corrected command deliberately omits
            # the header for the same reason.
            #
            # A *wrong* Content-Type on this endpoint is still reported below:
            # a JSON body there is answered with 461 and an empty reason, which
            # is the finding this rule exists for.
            return []
        if provided is None and context.request.declares_header(_CONTENT_TYPE):
            return [
                Issue(
                    issue_code=IssueCode.MISSING_HEADER,
                    category=self.category,
                    field_name=_CONTENT_TYPE,
                    status=ValidationStatus.UNCONFIRMED,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.UNCONFIRMED,
                    evidence_reference=context.ref("header:content-type"),
                    expected_value=expected,
                    explanation=(
                        "You told us the request sends a Content-Type header, but not "
                        "its value, so we could not check it."
                    ),
                    solution=(
                        f"Please make sure it is Content-Type: {expected}"
                        f"{_also(accepted, expected)}."
                    ),
                )
            ]
        if provided is None:
            return [
                Issue(
                    issue_code=IssueCode.MISSING_HEADER,
                    category=self.category,
                    field_name=_CONTENT_TYPE,
                    status=ValidationStatus.MISSING,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.UNCONFIRMED,
                    evidence_reference=context.ref("header:content-type"),
                    # A single media type, deliberately: the corrected cURL
                    # writes this value into the command, and the fact guard
                    # compares it verbatim. The alternatives go in the prose.
                    expected_value=expected,
                    explanation="The Content-Type header was not present in the request.",
                    solution=f"Please send Content-Type: {expected}{_also(accepted, expected)}.",
                )
            ]

        # Ignore parameters such as "; charset=utf-8" -- only the media type matters.
        media_type = provided.split(";")[0].strip().lower()
        if media_type in accepted:
            return []

        # Outside the accepted set, but the platform is not proven to reject it.
        # Reported so the partner can rule it out, at LIKELY so the reply does
        # not claim a certainty no document supports.
        if media_type in tolerated:
            return [self._wrong(context, provided, expected, accepted, Confidence.LIKELY)]

        return [self._wrong(context, provided, expected, accepted, Confidence.CONFIRMED)]

    def _wrong(
        self,
        context: DiagnosisContext,
        provided: str,
        expected: str,
        accepted: tuple[str, ...],
        confidence: Confidence,
    ) -> Issue:
        return Issue(
            issue_code=IssueCode.WRONG_CONTENT_TYPE,
            category=self.category,
            field_name=_CONTENT_TYPE,
            status=ValidationStatus.INVALID,
            rule_id=self.rule_id,
            authority=self.authority,
            confidence=confidence,
            evidence_reference=context.ref("header:content-type"),
            provided_value=provided,
            expected_value=expected,
            explanation=(
                f"The request sends Content-Type {provided}, but this endpoint "
                f"expects {expected}{_also(accepted, expected)}."
            ),
            solution=f"Please send Content-Type: {expected}{_also(accepted, expected)}.",
        )
