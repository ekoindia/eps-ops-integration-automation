"""Is this thread even about our API?

The environment gate answers "staging or production". It does not answer "is
this a support ticket at all" -- and a support inbox contains newsletters,
vendor marketing, calendar invites and internal chatter. Since the selection is
``in:inbox``, which ignores the unread flag, read chatter reaches this gate too.

Without this check the pipeline behaves reasonably and still produces something
useless: no request is found, so every credential is reported MISSING, and the
draft is a wall of placeholders addressed to a marketing sender. Nothing is
fabricated, but nobody should have to read it, and nobody should risk sending it.

The rule is deliberately narrow and deterministic. A thread is actionable when
it carries **either**:

* concrete request evidence -- a URL, an HTTP method, a credential, a response
  status: something we can actually diagnose; **or**
* an unambiguous marker of *our* API -- our hostnames, our path prefixes, or our
  credential field names.

A partner who writes "our integration is broken, please help" with no detail at
all is deliberately covered by the second clause, because such a mail almost
always names the product, an endpoint, or a credential somewhere in the thread.
When neither clause holds, the thread is left for a human rather than answered.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.domain.models import NormalizedRequest, NormalizedResponse, Thread
from app.evidence.quoting import strip_quoted

#: Markers that a thread concerns the Eko API specifically. Deliberately not
#: generic words like "api" or "integration" -- the newsletter that prompted
#: this check was about GPU inference APIs and would have matched them.
_MARKERS = (
    "eko.in",
    "ekoapi",
    "ekoicici",
    "developer_key",
    "developer key",
    "secret-key",
    "secret key",
    "initiator_id",
    "initiator id",
    "user_code",
    "user code",
    "eps.eko",
    "/tools/kyc/",
    # The Eko response envelope, by its own field names. A ticket that pastes
    # **only** the API's response is the most valuable shape there is --
    # `invalid_params` is the platform naming its own broken field -- and it
    # carries no url, method, header or body, so `_request_evidence` finds
    # nothing and the marker clause is the only thing that can rescue it.
    # These three appear in no newsletter, which is what keeps the guard the
    # GPU-inference mail prompted intact.
    "response_status_id",
    "response_type_id",
    "invalid_params",
)

_MARKER_RE = re.compile("|".join(re.escape(m) for m in _MARKERS), re.IGNORECASE)


def _partner_text(thread: Thread) -> str:
    """What the partner wrote, with quoted chains removed (M10).

    `Thread.inbound_text()` joins raw bodies, so a quoted reply or a forwarded
    header block -- both of which carry `eps.support@eko.in` -- counted as the
    partner naming our API. The evidence extractor has always read
    `strip_quoted` text for the same reason; the gate now reads the same thing.
    """
    parts: list[str] = [thread.subject or ""]
    for message in thread.messages:
        if message.outbound:
            continue
        parts.append(message.subject or "")
        parts.append(strip_quoted(message.body or ""))
        parts.extend(a.text or "" for a in message.attachments)
    return "\n".join(parts)


def _first_marker(text: str) -> str | None:
    """The first marker in ``text`` that is not merely our email domain.

    `eko.in` stays a marker -- "Issue with eko.in UAT" is a real ticket that
    names nothing else -- but not as the domain of an address. `eps.support@eko.in`
    is where the partner wrote, not what they are writing about, and it sits in
    every forwarded header block and signature line that reaches us.
    """
    for match in _MARKER_RE.finditer(text):
        if match.group(0).lower() == "eko.in" and text[max(0, match.start() - 1) : match.start()] == "@":
            continue
        return match.group(0)
    return None


@dataclass(frozen=True, slots=True)
class Relevance:
    actionable: bool
    reason: str
    matched: str | None = None


def assess(
    thread: Thread,
    request: NormalizedRequest,
    response: NormalizedResponse | None,
) -> Relevance:
    evidence = _request_evidence(request, response)
    if evidence:
        return Relevance(True, f"request evidence present ({evidence})", evidence)

    match = _first_marker(_partner_text(thread))
    if match:
        return Relevance(True, f"mentions {match!r}", match)

    return Relevance(
        False,
        "no request details and nothing identifying the Eko API — "
        "this does not look like an integration ticket",
    )


def diagnosable_evidence(
    request: NormalizedRequest, response: NormalizedResponse | None
) -> str | None:
    """Anything at all the rule engine could form a verdict from, or ``None``.

    **Deliberately wider than :func:`_request_evidence`**, which is only a
    positive relevance signal and falls through to the marker clause when it
    finds nothing. Used as a *skip* predicate it was far too narrow: a ticket
    that pastes only the API's response -- the single most valuable shape in
    this codebase, because `invalid_params` is the platform naming its own
    broken field -- carries no url, method, header or body, so it would have
    been skipped without being diagnosed at all.

    That would have cancelled the scoped-refusal change for exactly the ticket
    it was written for: a `PAYLOAD.API_REJECTED_FIELD` finding is `CONFIRMED`
    and environment-independent, so it now unlocks a draft.
    """
    found = _request_evidence(request, response)
    if found:
        return found
    if request.raw_body:
        return "request body"
    if request.identified_endpoint_path:
        return "an endpoint named in the text"
    if response is not None and (response.body or response.raw_body):
        return "response body"
    return None


def _request_evidence(
    request: NormalizedRequest, response: NormalizedResponse | None
) -> str | None:
    if request.url:
        return "url"
    if request.method:
        return "http method"
    if request.headers:
        return "headers"
    if request.body:
        return "request body"
    if response is not None and response.http_status is not None:
        return "response status"
    return None
