"""Account and operations mail: a person's job, not the bot's (added 2026-10-06).

About 35 of the rack's unanswered threads in two weeks asked for something to be
*done* on an account -- whitelist an IP, issue production keys, activate a
service, send a statement -- and none of it is in the documentation bundle.
Each one fell into the diagnosis path because a typed "Initiator ID:" line read
as a request, was refused as `environment unknown`, and then, with asks armed,
would have been asked for "the URL, the request body and the response" of a
call that never failed.

The owner's decision (2026-10-06): **no reply to the partner, one clear staff
notice.** This module only names the topic. It is pure -- no mailbox, no store,
no clock -- and the orchestrator calls it before diagnosis.

Two guards keep it narrow:

* **real request evidence wins.** "BBPS returns 403 -- is our IP whitelisted?"
  with a pasted cURL is an API ticket that mentions whitelisting, and the rule
  engine already has `ACCESS.IP_WHITELIST` for it. A topic is only routed when
  the thread shows no URL, method, header, raw body or response;
* **a topic in the body needs the thread to be about Eko, and not to report an
  API failure.** A vendor newsletter saying "allowlist our domain" is not a
  partner asking us for anything, and "UAT returns 2137 although our IP is
  whitelisted" is an API ticket. A subject naming the topic is enough on its
  own -- to name the topic, not to swallow the thread.

**A mail can be both** (2026-10-13). zway Point's subject read *"UAT BBPS Fetch
Bill failing (1468) – Request for Production Credentials"*: half an API failure,
half an account request. The subject matched the credentials topic, so every
run skipped the whole thread as account mail, staff were told about keys, and
the 1468 half -- a documented answer -- went unanswered by every run. A subject
topic now comes back `also_api_failure` when the partner's own words report an
API call going wrong (`ask_relevance`, the same test the body route uses). The
orchestrator then answers it like any API ticket **and** still tells staff about
the account half, so neither half is lost.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from app.domain.models import NormalizedRequest, NormalizedResponse, Thread
from app.evidence.quoting import strip_quoted
from app.pipeline import ask_relevance


class OpsTopic(StrEnum):
    IP_WHITELIST = "IP_WHITELIST"
    CREDENTIALS = "CREDENTIALS"
    ACTIVATION = "ACTIVATION"
    FINANCE = "FINANCE"
    ACCOUNT_CHANGE = "ACCOUNT_CHANGE"
    LOGIN = "LOGIN"
    ONBOARDING_THREAD = "ONBOARDING_THREAD"


#: What the staff notice calls each topic, in easy words.
TOPIC_TITLE: dict[OpsTopic, str] = {
    OpsTopic.IP_WHITELIST: "IP whitelisting request",
    OpsTopic.CREDENTIALS: "Asking for live keys or credentials",
    OpsTopic.ACTIVATION: "Asking to activate or re-activate a service",
    OpsTopic.FINANCE: "Statement, ledger, invoice, refund or charges",
    OpsTopic.ACCOUNT_CHANGE: "Asking to change account details",
    OpsTopic.LOGIN: "Cannot log in to the Eko console",
    OpsTopic.ONBOARDING_THREAD: "Reply on an onboarding / credentials mail",
}

_FLAGS = re.IGNORECASE

#: Ordered: the first match names the topic. Whitelisting first because its
#: mails often also say "production" and "activate".
_PATTERNS: tuple[tuple[OpsTopic, re.Pattern[str]], ...] = (
    (
        OpsTopic.IP_WHITELIST,
        re.compile(
            r"\bwhite\s*-?\s*list|\ballow\s*-?\s*list|\bstatic\s+ip\b|\boutbound\s+ip\b"
            r"|\bip\s+address(?:es)?\b|^\s*ip\s+address\s*$",
            _FLAGS,
        ),
    ),
    (
        OpsTopic.CREDENTIALS,
        re.compile(
            r"\b(?:production|live|prod)\s+(?:api\s+)?(?:credentials?|keys?|access)\b"
            r"|\b(?:re-?)?(?:send|forward|share|issue)\b.{0,40}\b(?:api\s+key|credentials?)\b"
            r"|\bdeveloper\s+credentials\b",
            _FLAGS,
        ),
    ),
    (
        OpsTopic.ACTIVATION,
        re.compile(
            r"\b(?:re-?)?activat(?:e|ion)\b.{0,40}\b(?:services?|account|api|bbps|aeps|dmt|ppi)\b"
            r"|\b(?:services?|account|bbps|aeps|dmt)\b.{0,40}\b(?:de-?activated|not\s+active)\b",
            _FLAGS,
        ),
    ),
    (
        OpsTopic.FINANCE,
        re.compile(
            r"\b(?:account\s+)?statement\b|\bledger\b|\binvoices?\b|\brefunds?\b"
            r"|\bsettlement\b|\bcommission\b|\btransaction\s+reports?\b|\bsetup\s+fee\b"
            r"|\bdeduct\b",
            _FLAGS,
        ),
    ),
    (
        OpsTopic.ACCOUNT_CHANGE,
        re.compile(
            r"\b(?:update|change|modify)\b.{0,40}\b(?:e-?mail|mobile|phone|bank\s+account"
            r"|registered|developer\s+details)\b|\buser\s+deletion\b",
            _FLAGS,
        ),
    ),
    (
        OpsTopic.LOGIN,
        re.compile(
            r"\b(?:log\s*-?\s*in|sign\s*-?\s*in)\b.{0,50}\b(?:console|portal|dashboard|connect)\b"
            r"|\bconnect\.eko\.in\b",
            _FLAGS,
        ),
    ),
)

#: Our onboarding mails are subject-lined `COMPANY NAME_<8-digit code>`; a
#: partner's reply on one is about their account, never a failing call.
_ONBOARDING_SUBJECT = re.compile(r"_\s*\d{8}\b")

_ABOUT_EKO = re.compile(r"\beko\b|\beps\b|\bekoicici\b|\bekoapi\b", _FLAGS)


@dataclass(frozen=True, slots=True)
class OpsRequest:
    topic: OpsTopic
    #: The words that matched, for the operator log. Never a whole sentence.
    matched: str
    #: The same mail also reports an API call failing. Not routed away from
    #: diagnosis then: the API half is answered and staff get the account half.
    also_api_failure: bool = False


def classify(
    thread: Thread,
    request: NormalizedRequest,
    response: NormalizedResponse | None,
) -> OpsRequest | None:
    """The account topic this thread is about, or ``None`` for anything else."""
    if _has_request_evidence(request, response):
        return None
    subject = thread.subject or ""
    if _ONBOARDING_SUBJECT.search(subject):
        return OpsRequest(OpsTopic.ONBOARDING_THREAD, subject.strip()[:80])
    found = _first_topic(subject)
    text = _partner_text(thread)
    if found is not None:
        if ask_relevance.assess(text).worth_asking:
            return OpsRequest(found.topic, found.matched, also_api_failure=True)
        return found
    if not _ABOUT_EKO.search(text):
        return None
    # A body that reports an API call going wrong is an API ticket that also
    # mentions an account topic -- "UAT returning 2137 ... our IP is
    # whitelisted" (rack, 2026-10-06). Only the subject routes those.
    if ask_relevance.assess(text).worth_asking:
        return None
    return _first_topic(text)


def mentions_eko(thread: Thread) -> bool:
    """Whether the partner's own words name Eko or EPS."""
    return bool(_ABOUT_EKO.search(_partner_text(thread)))


def _first_topic(text: str) -> OpsRequest | None:
    for topic, pattern in _PATTERNS:
        match = pattern.search(text)
        if match:
            return OpsRequest(topic, match.group(0).strip()[:60])
    return None


def _partner_text(thread: Thread) -> str:
    parts = [thread.subject or ""]
    for message in thread.messages:
        if message.outbound or message.is_draft:
            continue
        parts.append(strip_quoted(message.body or ""))
    return "\n".join(parts)


def _has_request_evidence(
    request: NormalizedRequest, response: NormalizedResponse | None
) -> bool:
    """A call the rule engine can read. Typed ID lines alone are not one."""
    if request.url or request.method or request.headers or request.raw_body:
        return True
    if request.body and not request.body_from_labels_only:
        return True
    return response is not None and (
        response.http_status is not None or bool(response.body) or bool(response.raw_body)
    )
