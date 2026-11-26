"""Structured diagnosis output.

An ``Issue`` cannot be constructed without a rule id, a status, a confidence and
an evidence reference. That constraint is what lets the system answer "why did
you report this?" without any model reasoning.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any

from app.domain.enums import (
    CATEGORY_RANK,
    CONFIDENCE_RANK,
    OPERATOR_ONLY,
    Confidence,
    IssueCategory,
    IssueCode,
    ProbeVerdict,
    RuleAuthority,
    ValidationStatus,
)
from app.domain.models import EvidenceRef

RULES_VERSION = "1"


def canonical_json(obj: Any) -> str:
    """Stable JSON: sorted keys, fixed separators. Golden files compare on this."""
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class Issue:
    issue_code: IssueCode
    category: IssueCategory
    field_name: str
    status: ValidationStatus
    rule_id: str
    authority: RuleAuthority
    confidence: Confidence
    evidence_reference: EvidenceRef
    provided_value: str | None = None
    expected_value: str | None = None
    explanation: str = ""
    solution: str = ""
    #: A command the partner must run **before** they can apply this fix.
    #:
    #: `PAYLOAD.LOOKUP_ID` is the case it exists for: telling somebody to "call
    #: the Get States API" and leaving them to work out the URL, the headers and
    #: the query parameter is most of the work of the ticket. Never carries a
    #: real credential -- the placeholders are the same ones the corrected
    #: command uses, and the fact guard checks the string survives a rewrite.
    prerequisite_command: str = ""
    #: The published page that explains **this** finding, and its title. Set in
    #: `aggregation._attach_docs`: a credential finding links how authentication
    #: works, a call-this-first finding links that other API's page, a code the
    #: endpoint does not document links the error-code page. Empty means the
    #: endpoint's own page, which every reply links already. Owner request
    #: 2026-10-07: "share the doc exact page for the partner's respective issue".
    #: Not in `to_json_obj`: it is derived from the registry, not a verdict.
    docs_url: str = ""
    docs_title: str = ""

    def __post_init__(self) -> None:
        if not self.rule_id:
            raise ValueError("Issue requires a rule_id")
        if not isinstance(self.evidence_reference, EvidenceRef):
            # ValueError, not TypeError: this is a violated construction
            # invariant, of a piece with the other checks here.
            raise ValueError(  # noqa: TRY004
                f"Issue {self.rule_id} requires an EvidenceRef"
            )
        if self.status is ValidationStatus.VALID:
            raise ValueError(
                f"Issue {self.rule_id} was created with status VALID; "
                "rules return [] when nothing is wrong"
            )

    @property
    def sort_key(self) -> tuple[int, int, str, str]:
        return (
            CONFIDENCE_RANK[self.confidence],
            CATEGORY_RANK[self.category],
            self.rule_id,
            self.field_name,
        )

    def to_json_obj(self) -> dict[str, Any]:
        return {
            "issue_code": str(self.issue_code),
            "category": str(self.category),
            "field": self.field_name,
            "status": str(self.status),
            "rule_id": self.rule_id,
            "authority": str(self.authority),
            "confidence": str(self.confidence),
            "provided_value": self.provided_value,
            "expected_value": self.expected_value,
            "explanation": self.explanation,
            "solution": self.solution,
            "evidence_reference": self.evidence_reference.to_json_obj(),
        }


@dataclass(frozen=True, slots=True)
class CheckRecord:
    """The outcome of a check, including the ones that passed.

    An ``Issue`` only ever means "something is wrong", which leaves a reviewer
    unable to tell a credential that was verified and correct from one that was
    never looked at. Every credential is checked on every request, and this is
    the record that says so.
    """

    rule_id: str
    field_name: str
    label: str
    status: ValidationStatus

    @property
    def sort_key(self) -> tuple[str, str]:
        return (self.rule_id, self.field_name)

    def to_json_obj(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "field": self.field_name,
            "label": self.label,
            "status": str(self.status),
        }


@dataclass(frozen=True, slots=True)
class ProbeFinding:
    """What our own call to the API established, decided deterministically.

    Built by `app.diagnosis.probe.assess` from `DiagnosisContext.probe`. The
    drafter reads it to decide whether a reply may say the API was tested, and
    what to print; it never decides that itself, and neither does a model.
    """

    verdict: ProbeVerdict
    environment: str
    executed: bool
    decision: str
    billing: str
    slug: str = ""
    http_status: int | None = None
    transport_class: str = ""
    #: The code the envelope carried, when it carried one.
    code: int | None = None
    #: The documented meaning of that code, for the partner. Empty when none.
    meaning: str = ""
    #: The command for exactly the call made, and the response as printed.
    #: Both empty unless `shows_response`.
    curl: str = ""
    response: str = ""
    executed_at: str = ""

    @property
    def shows_response(self) -> bool:
        """Only a response we can place goes in front of a partner."""
        return self.verdict in (ProbeVerdict.SUCCESS, ProbeVerdict.DOCUMENTED_FAILURE)

    def to_json_obj(self) -> dict[str, Any]:
        return {
            "verdict": str(self.verdict),
            "environment": self.environment,
            "executed": self.executed,
            "decision": self.decision,
            "billing": self.billing,
            "slug": self.slug,
            "http_status": self.http_status,
            "transport_class": self.transport_class,
            "code": self.code,
        }


@dataclass(frozen=True, slots=True)
class DiagnosisResult:
    environment: str
    docs_version: str
    rules_version: str
    diagnosis_id: str
    issues: tuple[Issue, ...] = ()
    #: Every check performed, pass or fail -- proof of coverage.
    checks: tuple[CheckRecord, ...] = ()
    missing_information: tuple[str, ...] = ()
    #: Verbatim sentences for the reply's "please share" section, for asks that
    #: are not about a named field. `missing_information` is keyed on field
    #: names, and the most valuable ask on a generic failure is not a field at
    #: all -- it is the raw response body.
    asks: tuple[str, ...] = ()
    degradations: tuple[str, ...] = ()
    #: ``None`` unless API testing is armed -- see `ProbeFinding`.
    probe: ProbeFinding | None = None

    def partner_facing(self) -> DiagnosisResult:
        """This result with every operator-only finding removed (I5).

        A *view*: `diagnosis_id` is unchanged, and the stored result keeps
        everything, because the audit record must say what was not compared.
        """
        kept = tuple(i for i in self.issues if i.issue_code not in OPERATOR_ONLY)
        if len(kept) == len(self.issues):
            return self
        # Their `missing_information` notes go too. Found by replaying 29 real
        # threads: with the finding removed, the note it had generated was no
        # longer "covered", so the reply asked "please share the developer key
        # you are using" -- of a partner who had sent it, and whose key we
        # simply hold nothing to compare against. Asking for something already
        # sent is the one failure this project is built against.
        removed = {i.field_name for i in self.issues} - {i.field_name for i in kept}
        missing = tuple(
            note
            for note in self.missing_information
            if note.partition(":")[0].strip() not in removed
        )
        return replace(self, issues=kept, missing_information=missing)

    def by_rule(self, rule_id: str) -> tuple[Issue, ...]:
        return tuple(i for i in self.issues if i.rule_id == rule_id)

    def has_rule(self, rule_id: str) -> bool:
        return any(i.rule_id == rule_id for i in self.issues)

    def checks_passing(self) -> tuple[CheckRecord, ...]:
        return tuple(c for c in self.checks if c.status is ValidationStatus.VALID)

    def confirmed(self) -> tuple[Issue, ...]:
        return tuple(i for i in self.issues if i.confidence is Confidence.CONFIRMED)

    def to_json_obj(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "docs_version": self.docs_version,
            "rules_version": self.rules_version,
            "diagnosis_id": self.diagnosis_id,
            "issues": [i.to_json_obj() for i in self.issues],
            "checks": [c.to_json_obj() for c in self.checks],
            "missing_information": list(self.missing_information),
            "asks": list(self.asks),
            "degradations": list(self.degradations),
            # Only when there is one, so every result from before API testing
            # existed -- and every golden case -- serialises byte-identically.
            **({"probe": self.probe.to_json_obj()} if self.probe is not None else {}),
        }

    def to_json(self) -> str:
        return canonical_json(self.to_json_obj())


def compute_diagnosis_id(payload: dict[str, Any]) -> str:
    """A content hash, never a uuid -- a random id would make an otherwise
    reproducible result compare unequal to itself."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:16]
