"""The partner's own case, for a staff notice (owner, 2026-10-06).

A notice that says only "the problem is on our side" sends the person reading
it into Gmail to work out *which* problem, and into the thread a second time
to copy the keys they need for a log search. This module reads the thread and
the diagnosis once and hands `escalation.notice_for` four things:

* the **exact problem** in one line -- which API, which environment, what came
  back -- built from the partner's own request and response;
* **what the bot found**, one plain line per finding;
* whether our **server logs** are worth checking, and why, with what to
  search them by;
* every **credential** the partner wrote anywhere in the thread, in full.

**Credentials in full is the owner's decision**, not an oversight: the notice
goes only to `@eko.co.in` addresses (`check_internal_recipients` refuses
anything else on every send), it is never stored or logged -- the
`escalation_notice` table keeps its key and status, not its body -- and the
person reading it needs the real values to search the logs. The *excerpt* of
the partner's message is still scrubbed, because it also carries customer data
(Aadhaar numbers, PID blocks) that nobody needs.

Pure like `escalation`: no mailbox, no database, no clock. Every reader is
guarded by the caller, so a thread shaped in a way nothing anticipated costs
these sections, never the notice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from app.apidocs.registry import EndpointRegistry
from app.config.environments import credential_spec, find_credential
from app.diagnosis.models import DiagnosisResult
from app.diagnosis.scope import bare_path_of
from app.domain.enums import Confidence, EvidenceSource, ValidationStatus
from app.domain.models import NormalizedRequest, NormalizedResponse, Thread
from app.evidence.extractor import extract_from_thread
from app.evidence.normalizer import is_placeholder, normalize_messages
from app.partners.resolver import csp_codes_in
from app.signing import eps

_IST = timezone(timedelta(hours=5, minutes=30))

#: What a credential is called in the notice, in the order it is listed.
#: Canonical names, so `header:developer-key` and `body:developer_key` are one.
CREDENTIAL_LABELS: dict[str, str] = {
    "developer_key": "developer_key",
    "secret_key": "secret-key",
    "secret_key_timestamp": "secret-key-timestamp",
    "auth_key": "authenticator key",
    "initiator_id": "initiator_id",
    "user_code": "user_code",
    "client_ref_id": "client_ref_id",
}

#: What a log search is run by, in the order it is worth trying.
_LOG_KEYS = ("client_ref_id", "initiator_id", "user_code", "developer_key")

_VERSION_PREFIX = re.compile(r"^/[A-Za-z]+/v\d+(?=/)")


@dataclass(frozen=True, slots=True)
class CredentialSeen:
    label: str
    value: str
    #: True when every sighting came from a screenshot -- OCR misreads keys.
    from_screenshot: bool
    #: "correct", "wrong", or "" when the bot did not judge it.
    verdict: str = ""


@dataclass(frozen=True, slots=True)
class LogLookup:
    """Whether our logs are worth reading, and what to search them by.

    The one part of the notice that is also kept: the dashboard lists every
    thread whose logs need a look (owner, 2026-10-08). So it holds **no
    credential value**: `credentials_named` says which of the log-search
    credentials the partner wrote, and the person who needs their values reads
    them in the staff notice, which is never stored. `client_ref_id` is kept
    because it is a per-call reference, not a credential -- the documentation
    asks for a fresh one on every attempt.
    """

    check: bool
    reason: str
    #: When the call was made, in IST, or "" when nothing says.
    call_time: str = ""
    #: True when `call_time` comes from their secret-key-timestamp; False when
    #: it is only when they wrote to us.
    call_time_exact: bool = False
    client_ref_id: str = ""
    api_path: str = ""
    #: Which of `initiator_id`, `user_code`, `developer_key` the partner wrote,
    #: by name, in `_LOG_KEYS` order. Never their values.
    credentials_named: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Facts:
    problem: str = ""
    findings: tuple[str, ...] = ()
    check_logs: bool = False
    logs_reason: str = ""
    search_by: tuple[str, ...] = ()
    lookup: LogLookup | None = None
    credentials: tuple[CredentialSeen, ...] = ()
    csp_codes: tuple[str, ...] = ()
    partner_account: str = ""
    environment: str = ""
    #: Their secret-key-timestamp against the server's response ``Date``, or ""
    #: when they did not paste both. For the tech team: the two-minute window.
    timing: str = ""
    notes: tuple[str, ...] = field(default_factory=tuple)


def gather(
    thread: Thread,
    *,
    issue: str,
    diagnosis: DiagnosisResult | None,
    environment: str,
    partner_label: str,
    registry: EndpointRegistry | None,
    known_prefixes: tuple[str, ...] = (),
) -> Facts:
    """Everything the notice says about this partner's own case."""
    endpoints = registry.endpoints() if registry is not None else ()
    messages = list(thread.messages)
    request, response = normalize_messages(messages, endpoints, known_prefixes)
    env = _environment(environment, request)
    credentials = _credentials(thread, endpoints, diagnosis)
    findings = _findings(diagnosis)
    check, reason = _log_decision(issue, diagnosis, request, response, env)
    lookup = _lookup(check, reason, credentials, request, thread)
    return Facts(
        problem=_problem(thread, request, response, env, registry),
        findings=findings,
        check_logs=check,
        logs_reason=reason,
        search_by=_search_by(lookup, credentials) if check else (),
        lookup=lookup,
        credentials=credentials,
        csp_codes=csp_codes_in(thread.inbound_text(), thread.subject or ""),
        partner_account=_account(partner_label),
        environment=env,
        timing=_timing(request, response),
    )


# -- the one-line problem -----------------------------------------------------
def _environment(detected: str, request: NormalizedRequest) -> str:
    value = (detected or request.stated_environment or "").lower()
    if "prod" in value:
        return "live (production)"
    if "stag" in value or "uat" in value:
        return "test (UAT)"
    return ""


def _problem(
    thread: Thread,
    request: NormalizedRequest,
    response: NormalizedResponse | None,
    env: str,
    registry: EndpointRegistry | None,
) -> str:
    call = _call(request, registry)
    result = _result(response)
    if not call and not result:
        subject = " ".join((thread.subject or "").split())
        return (
            f'"{subject}" -- no API call or error message in their mail'
            if subject
            else "No API call or error message in their mail"
        )
    parts = [call or "An API call"]
    if env:
        parts.append(f"on {env}")
    text = " ".join(parts)
    return f"{text} -> {result}" if result else f"{text} (they did not paste the response)"


def _call(request: NormalizedRequest, registry: EndpointRegistry | None) -> str:
    path = _path(request)
    name = ""
    if registry is not None and path:
        spec = registry.lookup(_VERSION_PREFIX.sub("", path), request.method)
        name = spec.name if spec else ""
    if not name and registry is not None and request.identified_endpoint_path:
        spec = registry.lookup(request.identified_endpoint_path, request.method)
        name = spec.name if spec else ""
    method = (request.method or "").upper()
    shown = " ".join(p for p in (method, path) if p)
    if name and shown:
        return f"{name} ({shown})"
    return name or shown


def _path(request: NormalizedRequest) -> str:
    parsed = request.parsed_url()
    if parsed and parsed.path:
        return parsed.path
    return bare_path_of(request.url or "", lower=False) if request.url else ""


def _result(response: NormalizedResponse | None) -> str:
    if response is None:
        return ""
    bits = []
    if response.http_status is not None:
        bits.append(f"HTTP {response.http_status}")
    status = _body(response, "status")
    if status is not None:
        bits.append(f"status {status}")
    message = _body(response, "message") or response.error_message
    text = ", ".join(bits)
    if message:
        quoted = f'"{_one_line(str(message), 160)}"'
        text = f"{text} {quoted}" if text else quoted
    return text


def _body(response: NormalizedResponse, name: str) -> Any | None:
    for key, value in response.body:
        if key == name:
            return value
    return None


# -- what the bot found -------------------------------------------------------
def _findings(diagnosis: DiagnosisResult | None, limit: int = 6) -> tuple[str, ...]:
    if diagnosis is None:
        return ()
    lines = []
    for issue in sorted(diagnosis.issues, key=lambda i: i.sort_key)[:limit]:
        text = _one_line(issue.explanation or issue.solution or issue.rule_id, 260)
        sure = "" if issue.confidence is Confidence.CONFIRMED else " (not sure)"
        line = f"{issue.field_name or 'request'}: {text}{sure}"
        # A response rule's "provided" is the code they got back, not something
        # they sent: "They sent: 401. Should be: 200." reads as nonsense.
        about_request = not issue.rule_id.startswith(("RESPONSE.", "SEQUENCE."))
        if (
            about_request
            and issue.provided_value not in (None, "")
            and issue.expected_value not in (None, "")
        ):
            line += (
                f" They sent: {_one_line(str(issue.provided_value), 80)}."
                f" Should be: {_one_line(str(issue.expected_value), 80)}."
            )
        lines.append(line)
    if len(diagnosis.issues) > limit:
        lines.append(f"... and {len(diagnosis.issues) - limit} more (see the run log)")
    return tuple(lines)


def _partner_fault(diagnosis: DiagnosisResult | None) -> bool:
    """A confirmed fault in the request itself -- one the partner can fix."""
    if diagnosis is None:
        return False
    return any(
        i.confidence is Confidence.CONFIRMED
        and i.status in (ValidationStatus.INVALID, ValidationStatus.MISSING)
        and not i.rule_id.startswith(("RESPONSE.", "SEQUENCE."))
        for i in diagnosis.issues
    )


# -- should somebody read our logs? ------------------------------------------
def _log_decision(
    issue: str,
    diagnosis: DiagnosisResult | None,
    request: NormalizedRequest,
    response: NormalizedResponse | None,
    env: str,
) -> tuple[bool, str]:
    http = response.http_status if response else None
    has_error = response is not None and (
        http is not None or _body(response, "status") not in (None, 0, "0")
    )
    if issue == "OUR_END":
        return True, "the fault looks like it is on our side."
    if http is not None and http >= 500:
        return True, f"our server answered HTTP {http}, which is our error, not theirs."
    if http in (401, 403) and env.startswith("live"):
        return True, f"live answered HTTP {http}; a wrong key does not give that on live."
    if issue == "NOTHING_TO_CORRECT":
        return True, "their request looks right, so the reason is likely in our logs."
    if _partner_fault(diagnosis):
        return False, "the mistake is in their request (see what we found above)."
    if issue in ("CREDENTIALS_NOT_ISSUED", "SEND_PROBLEM", "INTERNAL_ERROR"):
        return False, "this is not about an API call failing on our side."
    if has_error:
        return True, "the API sent back an error and the bot could not find why in their request."
    if not (request.url or request.method):
        return False, "there is no API call in their mail to look up."
    return False, "nothing in their mail points to a failure on our side."


def _lookup(
    check: bool,
    reason: str,
    credentials: tuple[CredentialSeen, ...],
    request: NormalizedRequest,
    thread: Thread,
) -> LogLookup:
    """The log decision and its search keys, with no credential value in it."""
    by_label = {c.label: c.value for c in credentials}
    stamp = by_label.get(CREDENTIAL_LABELS["secret_key_timestamp"])
    when = _from_epoch(stamp) if stamp else ""
    exact = bool(when)
    if not when:
        latest = next(
            (m for m in reversed(thread.messages) if not m.outbound and not m.is_draft), None
        )
        if latest is not None and latest.timestamp:
            when = _ist(latest.timestamp)
    return LogLookup(
        check=check,
        reason=reason,
        call_time=when,
        call_time_exact=exact,
        client_ref_id=by_label.get(CREDENTIAL_LABELS["client_ref_id"], ""),
        api_path=_path(request),
        credentials_named=tuple(
            CREDENTIAL_LABELS[name]
            for name in _LOG_KEYS
            if name != "client_ref_id" and by_label.get(CREDENTIAL_LABELS[name])
        ),
    )


def _search_by(lookup: LogLookup, credentials: tuple[CredentialSeen, ...]) -> tuple[str, ...]:
    """The notice's search lines. The key is read here, in full, and never kept."""
    keys = []
    if lookup.call_time:
        keys.append(
            f"time of the call: {lookup.call_time} (from their secret-key-timestamp)"
            if lookup.call_time_exact
            else f"around {lookup.call_time} (when they wrote)"
        )
    by_label = {c.label: c.value for c in credentials}
    for name in _LOG_KEYS:
        value = by_label.get(CREDENTIAL_LABELS[name])
        if value:
            keys.append(f"{CREDENTIAL_LABELS[name]} = {value}")
    if lookup.api_path:
        keys.append(f"API path = {lookup.api_path}")
    return tuple(keys)


# -- credentials, from the whole thread ---------------------------------------
def _canonical(field_name: str) -> str:
    name = field_name.split(":", 1)[-1].strip().lower().replace("-", "_")
    return {"secret_key_timestamp": "secret_key_timestamp", "authenticator_key": "auth_key"}.get(
        name, name
    )


def _credentials(
    thread: Thread, endpoints: tuple[Any, ...], diagnosis: DiagnosisResult | None
) -> tuple[CredentialSeen, ...]:
    """Every credential value the partner wrote, first sighting first."""
    seen: dict[tuple[str, str], bool] = {}
    for candidate in extract_from_thread(list(thread.messages), endpoints):
        name = _canonical(candidate.field_name)
        if name not in CREDENTIAL_LABELS or candidate.field_name.startswith("response"):
            continue
        value = str(candidate.value or "").strip()
        if not value or is_placeholder(value) or "*" in value:
            continue
        ocr = candidate.source is EvidenceSource.ATTACHMENT_OCR
        key = (name, value)
        seen[key] = seen.get(key, True) and ocr
    verdicts = _verdicts(diagnosis)
    ordered = sorted(seen, key=lambda k: list(CREDENTIAL_LABELS).index(k[0]))
    return tuple(
        CredentialSeen(
            label=CREDENTIAL_LABELS[name],
            value=value,
            from_screenshot=seen[(name, value)],
            verdict=verdicts.get(name, ""),
        )
        for name, value in ordered
    )


def _verdicts(diagnosis: DiagnosisResult | None) -> dict[str, str]:
    if diagnosis is None:
        return {}
    verdicts = {c.field_name: "correct" for c in diagnosis.checks_passing()}
    for issue in diagnosis.issues:
        if issue.field_name in CREDENTIAL_LABELS and issue.status is ValidationStatus.INVALID:
            verdicts[issue.field_name] = (
                "wrong" if issue.confidence is Confidence.CONFIRMED else "may be wrong"
            )
    return verdicts


def _account(label: str) -> str:
    """The partner the bot matched, or "" when it matched nobody."""
    if not label or label == "NOT_REQUIRED" or not any(ch.isdigit() for ch in label):
        return ""
    return label if "[" not in label else ""


def _timing(request: NormalizedRequest, response: NormalizedResponse | None) -> str:
    """When they signed against when our server answered, or "".

    Both numbers come from their own paste: the timestamp they sent, and the
    ``Date`` header the server answered with. Milliseconds only -- a seconds
    value is a different finding, and the rule reports it.
    """
    if response is None or response.server_date_ms is None:
        return ""
    spec = credential_spec("secret_key_timestamp")
    stamp = find_credential(request, spec)[0] if spec is not None else None
    digits = (stamp or "").strip()
    if not digits.isdigit() or len(digits) != 13:
        return ""
    sent, answered = int(digits), response.server_date_ms
    gap = answered - sent
    side = "after" if gap >= 0 else "BEFORE"
    return (
        f"timestamp {eps.describe_epoch_ms(sent)}; server Date "
        f"{eps.describe_epoch_ms(answered)}; the server answered {abs(gap) / 1000:.2f} s "
        f"{side} the timestamp (limit {eps.SIGNATURE_VALIDITY_MS // 1000} s)"
    )


# -- small helpers -------------------------------------------------------------
def _from_epoch(value: str) -> str:
    digits = value.strip()
    if not digits.isdigit() or len(digits) not in (10, 13):
        return ""
    seconds = int(digits) / (1000 if len(digits) == 13 else 1)
    try:
        moment = datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return ""
    return moment.astimezone(_IST).strftime("%d %b %Y, %H:%M:%S IST")


def _ist(stamp: str) -> str:
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return stamp
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(_IST).strftime("%d %b %Y, %H:%M IST")


def _one_line(text: str, limit: int) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"
