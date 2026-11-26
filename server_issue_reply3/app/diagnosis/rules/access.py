"""Production-only: the platform refused a request that looks well-formed.

Production accounts carry an IP allowlist -- 3scale Referrer Filters, set from
the ``Indian IP`` line of the onboarding mail. A partner calling from an address
that is not on it gets a ``403``, and the body is the gateway's own error page
rather than an API response. That combination is a distinctive signature and it
is common: it is the eighth largest cluster in the support corpus, 39 question
and answer pairs.

Staging has no equivalent, which is why this rule is in the production registry
only. A staging partner seeing 403 has a credential problem, and the response
rules already say so.

**Never CONFIRMED, and the reason is a limit not a caution.** We cannot read the
account's Referrer Filters from here -- that needs 3scale, which this project
does not reach. So the rule states the candidate cause, asks for the one fact
that settles it, and leaves the verdict at ``LIKELY``. The alternative, staying
silent, sends the partner away to re-check credentials that are provably fine.
"""

from __future__ import annotations

import re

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

#: The gateway refuses before the API is reached, so the body is an HTML error
#: page or a bare "Forbidden" -- never a JSON body with our own status codes.
#: `JBossWeb` is in here because that is verbatim what the corpus shows partners
#: pasting: `<title>JBossWeb/2.0.1.GA - Error report</title>`.
_GATEWAY_REFUSAL = re.compile(
    r"jbossweb|error report|<html|access\s+(?:to\s+the\s+specified\s+resource\s+)?"
    r"(?:has\s+been\s+)?forbidden|^\s*forbidden\s*$",
    re.IGNORECASE | re.MULTILINE,
)


class IpWhitelistRule(ValidationRule):
    rule_id = "ACCESS.IP_WHITELIST"
    category = IssueCategory.ACCESS
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        response = context.response
        if response is None or response.http_status != 403:
            return []
        if not self._refused_by_the_gateway(context):
            return []
        # A 403 carrying an API-shaped body is a credential answer, not a
        # network one -- the response rules own that, and two rules claiming
        # one symptom is how a partner gets sent in two directions at once.
        return [
            Issue(
                issue_code=IssueCode.IP_NOT_WHITELISTED,
                category=self.category,
                field_name="calling_ip",
                status=ValidationStatus.UNCONFIRMED,
                rule_id=self.rule_id,
                authority=self.authority,
                confidence=Confidence.LIKELY,
                evidence_reference=context.ref("response_status"),
                provided_value="403",
                explanation=(
                    "The response is a gateway refusal rather than an API response, which "
                    "on production usually means the calling server's IP address is not on "
                    "the allowlist for your account."
                ),
                solution=(
                    "Please confirm the public IP address your production server calls from. "
                    "If it has changed, or was not provided at onboarding, send it to us and "
                    "we will add it to your account."
                ),
            )
        ]

    @staticmethod
    def _refused_by_the_gateway(context: DiagnosisContext) -> bool:
        response = context.response
        assert response is not None  # caller checked
        # A parsed API body means the request reached the API. The gateway
        # refusal has no `status`/`response_status_id` of ours in it.
        if response.body:
            return False
        raw = response.raw_body or response.error_message or ""
        if not raw.strip():
            # A bare 403 with nothing else. Not enough to name a cause: the
            # response rules report the status and that is the honest limit.
            return False
        return bool(_GATEWAY_REFUSAL.search(raw))


def access_rules() -> list[ValidationRule]:
    return [IpWhitelistRule()]
