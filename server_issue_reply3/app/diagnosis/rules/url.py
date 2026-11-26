"""URL rules.

Each part of the URL is judged separately, so a wrong host and a wrong port are
two findings rather than one. When there is no usable URL at all, the component
rules report nothing: they are not applicable, and repeating "no URL" five times
would bury the four other things wrong with the request.
"""

from __future__ import annotations

import re
from dataclasses import replace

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

_URL_FIELD = "url"


def _confidence(context: DiagnosisContext) -> Confidence:
    return Confidence.LIKELY if context.is_ambiguous(_URL_FIELD) else Confidence.CONFIRMED


#: How far a screenshot's host or port may be from the expected one and still be
#: read as a misread of it. `ek0.in`, `25O04`: every URL misread seen is one or
#: two lookalike glyphs.
_MISREAD_EDITS = 2


def _within_edits(left: str, right: str, limit: int = _MISREAD_EDITS) -> bool:
    """Whether two strings are at most `limit` edits apart (Levenshtein).

    Local rather than `app.evidence.repair.distance`: nothing under
    `app/diagnosis/` imports the evidence layer, and one import would be the
    first.
    """
    if abs(len(left) - len(right)) > limit:
        return False
    previous = list(range(len(right) + 1))
    for i, lch in enumerate(left, start=1):
        current = [i]
        for j, rch in enumerate(right, start=1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (lch != rch))
            )
        previous = current
    return previous[-1] <= limit


def _is_an_ocr_misread(context: DiagnosisContext, provided: str | None, expected: object) -> bool:
    """A screenshot is the only evidence **and** the value is a lookalike of the
    expected one -- the two clauses `AUTH`'s `_is_an_ocr_misread` requires.

    Provenance alone would soften every screenshot ticket, including one whose
    host really is wrong; shape alone would excuse a typed typo. `staging.ek0.in`
    and `2S004` read from a Postman screenshot were CONFIRMED faults about URLs
    the partner had written correctly.
    """
    if not context.is_ocr_only(_URL_FIELD) or provided is None or expected is None:
        return False
    return _within_edits(provided.lower(), str(expected).lower())


def _ocr_unverifiable(issue: Issue) -> Issue:
    """The same finding, stated as what it is: a read we cannot rely on."""
    return replace(
        issue,
        status=ValidationStatus.UNCONFIRMED,
        confidence=Confidence.UNCONFIRMED,
        explanation=(
            "The request URL was read from a screenshot, and what we read there may be "
            "a misreading of it, so we could not check it."
        ),
        solution="Please paste the complete request URL as text so we can verify it.",
    )


def _is_bare_path(url: str) -> bool:
    """A rooted path with no scheme and no host, e.g. ``/ekoicici/v1/…``.

    The one shape :meth:`NormalizedRequest.parsed_url` refuses that is not
    actually broken. Kept as a function rather than inlined because two rules
    ask the question and they must never drift apart -- one staying silent while
    the other fires is a reply that both asks for the host and calls the URL
    malformed.
    """
    return (url or "").strip().startswith("/")


class UrlPresentRule(ValidationRule):
    rule_id = "URL.NO_URL"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        if context.request.url:
            return []
        return [
            Issue(
                issue_code=IssueCode.NO_URL,
                category=self.category,
                field_name=_URL_FIELD,
                status=ValidationStatus.MISSING,
                rule_id=self.rule_id,
                authority=self.authority,
                confidence=Confidence.UNCONFIRMED,
                evidence_reference=context.ref(_URL_FIELD),
                explanation="No request URL could be found in the email thread or attachments.",
                solution=(
                    "Please share the complete request URL (or the full cURL command) "
                    "you are calling."
                ),
            )
        ]


class UrlParseRule(ValidationRule):
    rule_id = "URL.MALFORMED"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        if not context.request.url or context.parsed_url() is not None:
            return []
        if _is_bare_path(context.request.url):
            # A rooted path is incomplete, not malformed, and the difference is
            # the whole reply. `parsed_url` returns None without a hostname, so
            # without this a partner who pasted
            # `Request: GET /ekoicici/v1/customer/payment/bbps/bill?…` was told
            # their URL "could not be parsed as a valid URL" -- about a path
            # that is exactly right. `UrlHostStatedRule` asks for the host.
            return []
        issue = Issue(
            issue_code=IssueCode.MALFORMED_URL,
            category=self.category,
            field_name=_URL_FIELD,
            status=ValidationStatus.INVALID,
            rule_id=self.rule_id,
            authority=self.authority,
            confidence=_confidence(context),
            evidence_reference=context.ref(_URL_FIELD),
            provided_value=context.request.url,
            expected_value=context.profile.base_url(),
            explanation="The request URL could not be parsed as a valid URL.",
            solution=f"Please use a URL of the form {context.profile.base_url()}/<endpoint>.",
        )
        # Unparseable *is* the malformed shape, so a screenshot-only URL needs
        # no second clause: `:2S004` is a misread far more often than a port.
        return [_ocr_unverifiable(issue) if context.is_ocr_only(_URL_FIELD) else issue]


class UrlHostStatedRule(ValidationRule):
    """A path was given but no host, so ask for the host and nothing else.

    This is the ask that used to be `URL.NO_URL`'s, misapplied. A partner who
    pasted a rooted path told us their endpoint and, via `/ekoicici/`, often
    their environment too -- so "please share the complete request URL" is
    right, while "no request URL could be found" is false and reads as though
    we had not read their mail.

    Reported `UNCONFIRMED`: a missing host is a gap in what we were told, never
    a fault in what they ran. Their configured base URL is very probably
    correct, and there is nothing here to say otherwise.
    """

    rule_id = "URL.NO_HOST"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        if not _is_bare_path(context.request.url):
            return []
        return [
            Issue(
                issue_code=IssueCode.HOST_NOT_STATED,
                category=self.category,
                field_name="host",
                status=ValidationStatus.MISSING,
                rule_id=self.rule_id,
                authority=self.authority,
                confidence=Confidence.UNCONFIRMED,
                evidence_reference=context.ref(_URL_FIELD),
                provided_value=context.request.url,
                explanation=(
                    "The request path was shared, but not the host it was sent to, "
                    "so the base URL could not be checked."
                ),
                solution=(
                    "Please share the complete request URL (or the full cURL command), "
                    f"including the host — for example {context.profile.base_url()}/<endpoint>."
                ),
            )
        ]


class UrlHostRule(ValidationRule):
    rule_id = "URL.HOST"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        parsed = context.parsed_url()
        if parsed is None:
            return []
        expected = context.profile.base_host
        if parsed.host == expected:
            return []
        issue = Issue(
            issue_code=IssueCode.WRONG_HOST,
            category=self.category,
            field_name="host",
            status=ValidationStatus.INVALID,
            rule_id=self.rule_id,
            authority=self.authority,
            confidence=_confidence(context),
            evidence_reference=context.ref(_URL_FIELD),
            provided_value=parsed.host,
            expected_value=expected,
            explanation=(
                f"The request is being sent to the host {parsed.host}, "
                f"which is not the {context.profile.name} host."
            ),
            solution=f"Please send the request to {expected}.",
        )
        if _is_an_ocr_misread(context, parsed.host, expected):
            return [_ocr_unverifiable(issue)]
        return [issue]


class UrlPortRule(ValidationRule):
    """Port is a business rule, not a documented one.

    The published documentation gives the sandbox base URL without a port, but
    real partner traffic requires it. The finding is tagged BUSINESS_RULE so the
    diagnosis is honest about where the expectation comes from.
    """

    rule_id = "URL.PORT"
    category = IssueCategory.URL
    #: The staging default. The finding itself reads
    #: `context.profile.port_authority`, because the two environments learned
    #: the requirement from different places: UAT's 25004 is written down
    #: nowhere (`BUSINESS_RULE`), while production's 25002 is in every title
    #: block and every sample cURL of the Integration Guide (`GUIDE`).
    #:
    #: This used to be a property returning `BUSINESS_RULE`, hardcoded here and
    #: again at the issue site, while `EnvironmentProfile.port_authority` --
    #: which exists to answer exactly this and carries a docstring explaining
    #: production's case -- was read by nothing but a settings test.
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        parsed = context.parsed_url()
        if parsed is None:
            return []
        expected = context.profile.base_port
        if expected is None or parsed.port == expected:
            return []
        missing = parsed.port is None
        if missing and context.profile.name == "staging":
            # **A UAT URL with no port is not a fault**, since 2026-09-24. The
            # certificate on `staging.eko.in:25004` expired on 2026-08-11, while
            # the host answers on its default port: partners who wrote
            # `https://staging.eko.in/ekoapi/v3/...` got real responses, and the
            # two replies that told them to "use 25004" sent them to a port
            # that fails the TLS handshake. An explicitly *wrong* port is still
            # reported; only the absent one stands down, and production's
            # 25002 is untouched.
            return []
        issue = Issue(
            issue_code=IssueCode.WRONG_PORT,
            category=self.category,
            field_name="port",
            status=ValidationStatus.INVALID,
            rule_id=self.rule_id,
            authority=context.profile.port_authority,
            confidence=_confidence(context),
            evidence_reference=context.ref(_URL_FIELD),
            provided_value=None if missing else str(parsed.port),
            expected_value=str(expected),
            explanation=(
                f"The request URL does not specify port {expected}."
                if missing
                else f"The request URL uses port {parsed.port} instead of {expected}."
            ),
            solution=(
                f"Please call {context.profile.base_host}:{expected} — for example "
                f"{context.profile.base_url()}/<endpoint>."
            ),
        )
        # A port that is *absent* is not a misread; one a glyph away is.
        if not missing and _is_an_ocr_misread(context, str(parsed.port), expected):
            return [_ocr_unverifiable(issue)]
        return [issue]


class UrlApiVersionRule(ValidationRule):
    """The path prefix, and how firmly a difference may be stated.

    Staging serves exactly one version, so a path that does not begin with its
    prefix is simply wrong. **Production still serves ``v1`` and ``v2`` beside
    ``v3``** -- the support corpus carries live production traffic on
    ``/ekoicici/v1/aeps/...`` and ``/ekoicici/v2/aeps/dailyKyc``. Telling those
    partners their API version is wrong would be confidently incorrect about a
    request that works, which is the most expensive kind of mistake this system
    can make.

    So the profile decides the weight: ``BUSINESS_RULE`` authority and
    ``LIKELY`` confidence in production, where this is advice to move to the
    current version; ``CONFIGURATION`` and ``CONFIRMED`` in staging, where it is
    a fault. The finding is still always reported -- softening it is not the
    same as suppressing it.
    """

    rule_id = "URL.API_VERSION"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        parsed = context.parsed_url()
        if parsed is None:
            return []
        prefix = context.profile.version_prefix
        # Case-insensitive by design: /EkoApi/V3 names the same API as /ekoapi/v3.
        if parsed.path.lower().startswith(prefix.lower()):
            return []

        advisory = context.profile.version_authority() is RuleAuthority.BUSINESS_RULE
        if advisory:
            explanation = (
                f"The request path uses {_version_of(parsed.path) or 'a different API version'} "
                f"rather than the current {prefix}."
            )
            solution = (
                f"Earlier versions remain available, so this is not necessarily the cause of "
                f"the error. Please move to {prefix} when convenient, and confirm whether the "
                "problem persists there."
            )
        else:
            explanation = f"The request path does not begin with {prefix}."
            solution = f"Please prefix the endpoint path with {prefix}."

        return [
            Issue(
                issue_code=IssueCode.WRONG_API_VERSION,
                category=self.category,
                field_name="api_version",
                status=ValidationStatus.INVALID,
                rule_id=self.rule_id,
                authority=context.profile.version_authority(),
                confidence=Confidence.LIKELY if advisory else _confidence(context),
                evidence_reference=context.ref(_URL_FIELD),
                provided_value=parsed.path or None,
                expected_value=prefix,
                explanation=explanation,
                solution=solution,
            )
        ]


def _version_of(path: str) -> str | None:
    """The ``/<api>/v<n>`` prefix a path actually carries, for the message."""
    match = re.match(r"^/[A-Za-z][A-Za-z0-9_-]*/v\d+", path or "", re.IGNORECASE)
    return match.group(0) if match else None


class EndpointDocumentedRule(ValidationRule):
    """An unknown endpoint is reported as unconfirmed, never as wrong.

    The registry is a snapshot of published documentation, which may be
    incomplete. Telling a partner their correct endpoint is wrong is the most
    damaging mistake this system could make.
    """

    rule_id = "URL.ENDPOINT"
    category = IssueCategory.ENDPOINT
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        if context.endpoint_status is not ValidationStatus.UNCONFIRMED:
            return []
        return [
            Issue(
                issue_code=IssueCode.ENDPOINT_UNCONFIRMED,
                category=self.category,
                field_name="endpoint",
                status=ValidationStatus.UNCONFIRMED,
                rule_id=self.rule_id,
                authority=self.authority,
                confidence=Confidence.UNCONFIRMED,
                evidence_reference=context.ref(_URL_FIELD),
                provided_value=context.endpoint_path,
                expected_value=None,
                explanation=(
                    "Unable to confirm this endpoint from the available "
                    f"{context.profile.name} documentation."
                ),
                solution=(
                    "Please confirm the endpoint you are integrating, and we will verify it "
                    "against the current API documentation."
                ),
            )
        ]
