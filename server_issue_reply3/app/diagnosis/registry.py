"""The rule contract and the rule registry."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.config.environments import CredentialSpec
from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import CheckRecord, Issue
from app.domain.enums import IssueCategory, RuleAuthority
from app.domain.errors import RuleDefinitionError


class ValidationRule(ABC):
    """One named, independently testable technical check.

    Rules are pure: no I/O, no clock, no network, no shared mutable state. A
    rule returns the issues it found, or ``[]`` when it found nothing wrong --
    it never returns "OK", and it never reports on a field the partner did not
    provide unless absence is itself the finding.
    """

    rule_id: str = ""
    category: IssueCategory
    authority: RuleAuthority

    @abstractmethod
    def evaluate(self, context: DiagnosisContext) -> list[Issue]: ...

    def record(self, context: DiagnosisContext) -> list[CheckRecord]:
        """What this rule checked, pass or fail.

        Default is nothing: for most rules "no issue" is self-explanatory. The
        credential rules override it, because a reviewer needs to see that all
        six were verified and not merely that four were wrong.
        """
        return []

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.rule_id}>"


class RuleRegistry:
    """An ordered, duplicate-free set of rules.

    Order is fixed for reproducible output. It does **not** decide what is
    reported: every rule runs regardless of what any earlier rule found.
    """

    def __init__(self, rules: list[ValidationRule]) -> None:
        seen: set[str] = set()
        for rule in rules:
            if not rule.rule_id:
                raise RuleDefinitionError(f"{type(rule).__name__} has no rule_id")
            if rule.rule_id in seen:
                raise RuleDefinitionError(f"duplicate rule_id: {rule.rule_id}")
            seen.add(rule.rule_id)
        self._rules = tuple(rules)

    def ordered_rules(self) -> tuple[ValidationRule, ...]:
        return self._rules

    def rule_ids(self) -> tuple[str, ...]:
        return tuple(r.rule_id for r in self._rules)

    def __len__(self) -> int:
        return len(self._rules)


def default_registry() -> RuleRegistry:
    """The staging rule set, in declared execution order."""
    from app.diagnosis.rules import (
        authentication,
        biometric,
        headers,
        method,
        payload,
        response,
        sequence,
        service,
        url,
    )

    return RuleRegistry(
        [
            url.UrlPresentRule(),
            url.UrlParseRule(),
            url.UrlHostStatedRule(),
            url.UrlHostRule(),
            url.UrlPortRule(),
            url.UrlApiVersionRule(),
            url.EndpointDocumentedRule(),
            method.HttpMethodRule(),
            *authentication.credential_rules(),
            headers.RequiredHeaderRule(),
            headers.ContentTypeRule(),
            payload.RequiredFieldRule(),
            payload.RequiredQueryParamRule(),
            payload.RequiredPathParamRule(),
            payload.UndocumentedFieldRule(),
            payload.FieldTypeRule(),
            payload.OperatorParametersRule(),
            payload.LookupIdRule(),
            payload.ConditionalFieldRule(),
            payload.AadhaarNotEncryptedRule(),
            payload.FieldShapeRule(),
            payload.ApiRejectedFieldRule(),
            payload.KnownFieldValueRule(),
            payload.RenamedFieldRule(),
            payload.DocumentedExampleRejectedRule(),
            payload.KnownStatusCauseRule(),
            payload.DocumentedConstraintRule(),
            *biometric.biometric_rules(),
            response.HttpStatusRule(),
            response.TransactionStatusRule(),
            response.DataShapeRule(),
            response.UatPatternNumberRule(),
            *sequence.sequence_rules(),
            service.ServiceAdvisoryRule(),
        ]
    )


#: Credentials the generic credential rule owns in production. `secret_key` and
#: `secret_key_timestamp` are absent because `rules/signature.py` reports them:
#: a derived signature needs the request's own timestamp, which a comparison
#: strategy never sees. Between the two lists all six are still covered exactly
#: once, which `tests/unit/test_credential_coverage.py` asserts.
def _production_credential_specs() -> tuple[CredentialSpec, ...]:
    from app.config.environments import CREDENTIALS, ProductionFoundation

    return tuple(c for c in CREDENTIALS if c.canonical not in ProductionFoundation.SIGNATURE_OWNED)


def production_registry(timestamp_tolerance_ms: int | None = None) -> RuleRegistry:
    """The production rule set.

    Almost all of it is the staging set unchanged -- a wrong port, an undocumented
    endpoint and a missing required field are the same findings whichever
    environment they happen in, and the profile supplies what differs. What
    production adds is the partner question, the derived-signature checks, and
    the IP allowlist, none of which exist in UAT.
    """
    from app.diagnosis.rules import (
        access,
        authentication,
        biometric,
        headers,
        method,
        partner,
        payload,
        response,
        sequence,
        service,
        signature,
        url,
    )

    signing = (
        signature.signature_rules(timestamp_tolerance_ms)
        if timestamp_tolerance_ms is not None
        else signature.signature_rules()
    )

    return RuleRegistry(
        [
            *partner.partner_rules(),
            url.UrlPresentRule(),
            url.UrlParseRule(),
            url.UrlHostStatedRule(),
            url.UrlHostRule(),
            url.UrlPortRule(),
            url.UrlApiVersionRule(),
            url.EndpointDocumentedRule(),
            method.HttpMethodRule(),
            *authentication.credential_rules(_production_credential_specs()),
            authentication.SandboxCredentialRule(),
            *signing,
            headers.RequiredHeaderRule(),
            headers.ContentTypeRule(),
            payload.RequiredFieldRule(),
            payload.RequiredQueryParamRule(),
            payload.RequiredPathParamRule(),
            payload.UndocumentedFieldRule(),
            payload.FieldTypeRule(),
            payload.OperatorParametersRule(),
            payload.LookupIdRule(),
            payload.ConditionalFieldRule(),
            payload.AadhaarNotEncryptedRule(),
            payload.FieldShapeRule(),
            payload.ApiRejectedFieldRule(),
            payload.KnownFieldValueRule(),
            payload.RenamedFieldRule(),
            payload.DocumentedExampleRejectedRule(),
            payload.KnownStatusCauseRule(),
            payload.DocumentedConstraintRule(),
            *biometric.biometric_rules(),
            response.HttpStatusRule(),
            response.TransactionStatusRule(),
            response.DataShapeRule(),
            response.UatPatternNumberRule(),
            *sequence.sequence_rules(),
            *access.access_rules(),
            service.ServiceAdvisoryRule(),
        ]
    )


#: The profile names that have a rule set. Anything else is a programming
#: error, not a default -- see `registry_for`.
KNOWN_PROFILES: tuple[str, ...] = ("staging", "production")


def registry_for(profile_name: str, timestamp_tolerance_ms: int | None = None) -> RuleRegistry:
    """The rule set for an environment, chosen in one place.

    A single chokepoint so a new rule cannot be added to one registry and
    silently forgotten in the other.

    **Fails closed on an unrecognised name.** This used to fall through to the
    staging set, which is the exact mistake `engine._mismatched` exists to
    prevent, one layer earlier: staging knows one correct port, one user code
    and one credential set, so a production request judged by it produces a
    confident instruction to switch a live partner to UAT credentials. A
    misspelled or newly-added profile name is a bug in this repository, and the
    safe answer to a bug is to stop rather than to answer with the wrong
    environment's constants.
    """
    if profile_name == "production":
        return production_registry(timestamp_tolerance_ms)
    if profile_name == "staging":
        return default_registry()
    raise RuleDefinitionError(
        f"no rule set for profile {profile_name!r}; known profiles are {KNOWN_PROFILES}"
    )
