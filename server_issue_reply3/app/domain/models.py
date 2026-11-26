"""Evidence models -- what the partner sent, and where each datum came from.

Everything here is immutable. The diagnosis engine is a pure function of these
values, so nothing downstream may mutate them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from app.domain.enums import EvidenceSource

#: Legal hostname shape: labels of alphanumerics and hyphens, dot-separated.
_HOSTNAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")

_SOURCE_RANK: dict[EvidenceSource, int] = {
    EvidenceSource.EMAIL_BODY: 0,
    EvidenceSource.ATTACHMENT_TEXT: 1,
    EvidenceSource.ATTACHMENT_OCR: 2,
    EvidenceSource.NOT_PROVIDED: 3,
    # Last: our own call never outranks anything the partner sent.
    EvidenceSource.AUTOMATED_TEST: 4,
}


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    """A pointer back to where a value was observed.

    ``EvidenceRef.absent()`` is a real reference meaning "we looked and found
    nothing", so that an ``Issue`` can always name its basis -- including when
    the basis is an absence.
    """

    source: EvidenceSource
    message_id: str | None = None
    attachment_id: str | None = None
    excerpt: str | None = None

    @classmethod
    def absent(cls, note: str = "not present in any message or attachment") -> EvidenceRef:
        return cls(source=EvidenceSource.NOT_PROVIDED, excerpt=note)

    def to_json_obj(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "message_id": self.message_id,
            "attachment_id": self.attachment_id,
            "excerpt": self.excerpt,
        }


@dataclass(frozen=True, slots=True)
class Evidence:
    """One observed field value, with provenance."""

    field_name: str
    value: str | None
    ref: EvidenceRef
    #: True when sources disagreed about this value (e.g. an OCR misread).
    ambiguous: bool = False
    #: True when **every** piece of evidence for this field came from OCR, so
    #: no typed copy corroborates it. A distinct flag rather than a reuse of
    #: ``ambiguous``, whose consumer copy says "two values" -- and the two are
    #: near-opposites: ``ambiguous`` needs a competing candidate, this one needs
    #: the absence of any. A value seen in exactly one screenshot was
    #: previously indistinguishable from one the partner typed, which is how a
    #: 31-character misread of a 32-hex Developer Key produced "The developer
    #: key being used is incorrect." at CONFIRMED (G3).
    ocr_only: bool = False
    #: Fingerprints of the **other** distinct values seen for this field, when
    #: it is a credential. Empty for everything else, and empty when the field
    #: had one value.
    #:
    #: Fingerprints rather than the values themselves, and that is the whole
    #: design. Fusion keeps one winner per field, so a second Developer Key was
    #: previously lost entirely -- ``ambiguous`` recorded *that* there had been
    #: another value and nothing recorded *which*. Carrying the raw losers here
    #: would put a second partner's live key into the evidence index, which is
    #: read into logs and into the drafting prompt; a truncated SHA-256 answers
    #: the only question anybody asks of it -- *whose key is this?* -- against
    #: the provisioning ledger, and answers nothing at all to a reader who
    #: obtains it. Same function and same truncation as
    #: ``app.partners.fingerprints``, because the ledger it is compared
    #: against was written by that code.
    competing_fingerprints: tuple[str, ...] = ()

    @property
    def source_rank(self) -> int:
        return _SOURCE_RANK[self.ref.source]


@dataclass(frozen=True, slots=True)
class EvidenceIndex:
    """field name -> Evidence. Stored as a sorted tuple so iteration order is
    stable regardless of insertion order or hash seed."""

    items: tuple[tuple[str, Evidence], ...] = ()

    @classmethod
    def empty(cls) -> EvidenceIndex:
        return cls(())

    @classmethod
    def of(cls, mapping: dict[str, Evidence]) -> EvidenceIndex:
        return cls(tuple(sorted(mapping.items(), key=lambda kv: kv[0])))

    def get(self, field_name: str) -> Evidence | None:
        for name, ev in self.items:
            if name == field_name:
                return ev
        return None

    def ref(self, field_name: str) -> EvidenceRef:
        ev = self.get(field_name)
        return ev.ref if ev else EvidenceRef.absent()

    def is_ambiguous(self, field_name: str) -> bool:
        ev = self.get(field_name)
        return bool(ev and ev.ambiguous)

    def is_ocr_only(self, field_name: str) -> bool:
        ev = self.get(field_name)
        return bool(ev and ev.ocr_only)

    def competing_fingerprints(self, field_name: str) -> tuple[str, ...]:
        ev = self.get(field_name)
        return ev.competing_fingerprints if ev else ()


@dataclass(frozen=True, slots=True)
class Attachment:
    attachment_id: str
    filename: str
    content_type: str = ""
    #: Text pulled out of the attachment, by extraction or OCR.
    text: str | None = None
    source: EvidenceSource = EvidenceSource.ATTACHMENT_TEXT


@dataclass(frozen=True, slots=True)
class Message:
    message_id: str
    #: The RFC-822 ``Message-ID`` header, which is what a reply must reference.
    #: Distinct from ``message_id``, which is the provider's own identifier.
    rfc822_id: str = ""
    body: str = ""
    sender: str = ""
    timestamp: str = ""
    subject: str = ""
    attachments: tuple[Attachment, ...] = ()
    #: True when the message was written by our own support team.
    outbound: bool = False
    #: True when this is an unsent draft sitting on the thread.
    is_draft: bool = False
    #: Every To and Cc address, lowercased. Used to tell a reply to the partner
    #: apart from internal coordination on the same thread.
    recipients: tuple[str, ...] = ()
    #: An Eko colleague's message carrying a partner's question to us -- a
    #: forward, or a mail opening the thread with the partner on it. Set only by
    #: `app.pipeline.relay.mark_relays`, which also flips `outbound` to False so
    #: every reader treats it as the question. Owner decision 2026-10-07: these
    #: are answered, with reply-all.
    relayed: bool = False
    #: The partner whose mail a colleague's **forward** carries, read from the
    #: forwarded block's own `From:` header by `relay.mark_relays`. Owner
    #: decision 2026-10-07: when the partner is not on the forward, copy them.
    #: A field, so `recipient.py` can use it without ever reading a body.
    relayed_for: str = ""


@dataclass(frozen=True, slots=True)
class Thread:
    """A complete conversation, oldest message first.

    Diagnosis reads the whole thread: a URL in the first message and a
    screenshot in the fifth are one request, not two.
    """

    thread_id: str
    messages: tuple[Message, ...] = ()
    subject: str = ""

    def inbound(self) -> tuple[Message, ...]:
        return tuple(m for m in self.messages if not m.outbound)

    def inbound_text(self) -> str:
        """Everything the partner wrote, subjects and attachment text included.

        Outbound messages are excluded on purpose. Our own replies quote the
        partner's identifiers back at them constantly -- reading those would let
        a value *we* supplied be mistaken for one *they* claimed, which is the
        same trap the evidence extractor avoids by ignoring quoted replies.
        """
        parts: list[str] = [self.subject or ""]
        for message in self.messages:
            if message.outbound:
                continue
            parts.append(message.subject or "")
            parts.append(message.body or "")
            parts.extend(a.text or "" for a in message.attachments)
        return "\n".join(parts)


@dataclass(frozen=True, slots=True)
class ParsedUrl:
    host: str | None
    port: int | None
    path: str
    scheme: str | None


def _same_declared_name(declared: str, name: str) -> bool:
    """A name the partner typed against the one the documentation uses.

    Case and `_`/`-` are ignored for body fields as well as headers. Partners
    type "Initiator_ID, PAN, Name", and an exact match told them `pan` and
    `name` were missing from a list that contained both.
    """
    return declared.lower().replace("_", "-") == name.lower().replace("_", "-")


@dataclass(frozen=True, slots=True)
class NormalizedRequest:
    """The partner's request, as reconstructed from all available evidence.

    ``headers`` and ``body`` are tuples of pairs rather than dicts: a frozen
    dataclass holding a dict is only shallowly immutable, and dict iteration
    order would leak into serialised output.
    """

    url: str | None = None
    method: str | None = None
    headers: tuple[tuple[str, str], ...] = ()
    body: tuple[tuple[str, Any], ...] = ()
    raw_body: str | None = None
    evidence: EvidenceIndex = field(default_factory=EvidenceIndex.empty)
    #: An endpoint named in the text rather than present in the URL -- a console
    #: screenshot shows the base URL in one panel and the endpoint as a heading
    #: in another. Kept separate from ``url`` on purpose: it is not something the
    #: partner sent as part of a request, so it must never be quoted back as
    #: though it were, and it is only ever a *fallback* for locating the
    #: endpoint. See :mod:`app.apidocs.identify`.
    identified_endpoint_path: str | None = None
    #: Evidence that described a *different* call and was therefore excluded
    #: from this request, one readable sentence each. Operator-facing: it
    #: reaches ``DiagnosisResult.degradations`` and the run log, never a reply.
    #:
    #: Fusion used to run per field across every source at once, so a screenshot
    #: of an unrelated call could contribute the method, the endpoint and body
    #: fields to a request nobody sent. Setting that evidence aside is the fix;
    #: recording it here is what stops the fix being silent.
    set_aside_calls: tuple[str, ...] = ()
    #: The partner's body arrived as `--form` parts. The renderer needs this
    #: rather than the endpoint's documented media type: a JSON body sent to the
    #: multipart endpoint is a real ticket -- it is what the Content-Type rule
    #: reports -- and rendering *that* as `--form` would misquote the request
    #: under a heading promising the one they sent.
    body_is_multipart: bool = False
    #: How many **distinct endpoints** the thread identified. 0 or 1 is the
    #: shape everything here is built for; 2 or more means the thread is a bulk
    #: audit and no single-call diagnosis can be right about it.
    #:
    #: Counted on the endpoint identity alone, deliberately. Two calls to *one*
    #: endpoint differing in their parameters are the ordinary "works for this
    #: biller, fails for that one" ticket, which `_outcome_rank` and the caption
    #: already answer by keeping the failing one. And the method is ignored
    #: because a `postman` transcription states none, so counting `(method,
    #: endpoint)` pairs would read one endpoint as two whenever a partner pasted
    #: a curl and a transcription of the same call.
    distinct_calls: int = 0
    #: What was **rewritten** in this request before any rule saw it, one
    #: readable sentence each. Operator-facing: it reaches
    #: ``DiagnosisResult.degradations`` and the run log, never a reply.
    #:
    #: A sibling of ``set_aside_calls``, deliberately not a reuse of it: its
    #: consumers mean "evidence about a **different** call", and this means
    #: "evidence about *this* call that we did not take at face value". Folding
    #: them together would make the two indistinguishable in the one place they
    #: are read.
    #:
    #: Both outcomes are recorded, not only the rewrite. `app.evidence.repair`
    #: abstains on a near-tie, and "we saw something one edit from a known API
    #: name and left it alone" is exactly as much a fact about this diagnosis as
    #: the snap is -- the norm this field exists under is that a repair is never
    #: silent.
    repairs: tuple[str, ...] = ()
    #: The environment the partner **said** they were on, in their own words --
    #: an `EnvironmentProfile` name, or None where they said nothing clear.
    #:
    #: Kept apart from every other environment signal for the reason
    #: `identified_endpoint_path` is kept apart from ``url``: it is not
    #: something the partner sent as part of a request, so it is the weakest
    #: rung of the classification ladder and it never unlocks credential
    #: sharing. See :mod:`app.evidence.environment_statement`.
    stated_environment: str | None = None
    #: The partner's own line that stated it, for the operator log.
    stated_environment_excerpt: str = ""
    #: How `identified_endpoint_path` was identified -- `slug`, `path`,
    #: `response code`, `summary` or `name`. `build_context` needs it to decide
    #: whether that identification may override a URL the partner actually sent.
    identified_endpoint_basis: str = ""
    #: Header and body **names** the partner said the request carried, with no
    #: value shown -- "Body fields: initiator_id, gstin". Never values, and
    #: never merged into ``headers`` or ``body``: a declared field is one the
    #: rules must stop calling absent, not one they can judge. See
    #: :mod:`app.evidence.request_statement`.
    declared_headers: tuple[str, ...] = ()
    declared_body: tuple[str, ...] = ()
    #: `body` holds values, but none of them from a body the partner pasted --
    #: only typed labels (`Initiator ID: …`) and the URL's query string. Set by
    #: the normaliser; a request built directly keeps the old reading.
    body_from_labels_only: bool = False
    #: Body fields the partner **pasted** with a placeholder for a value --
    #: `"piddata": "<VALID_MANTRA_L1_PIDDATA>"`, `"initiator_id": "[production
    #: initiator ID configured]"`. Present, so never "missing"; not a value, so
    #: never judged. Distinct from `declared_body`, which is a list of names
    #: typed somewhere in the thread and deliberately does *not* excuse a
    #: field the visible body lacks.
    withheld_body: tuple[str, ...] = ()

    @classmethod
    def build(
        cls,
        *,
        url: str | None = None,
        method: str | None = None,
        headers: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        raw_body: str | None = None,
        body_is_multipart: bool = False,
        evidence: EvidenceIndex | None = None,
        identified_endpoint_path: str | None = None,
        set_aside_calls: tuple[str, ...] = (),
        distinct_calls: int = 0,
        repairs: tuple[str, ...] = (),
        stated_environment: str | None = None,
        stated_environment_excerpt: str = "",
        identified_endpoint_basis: str = "",
        declared_headers: tuple[str, ...] = (),
        declared_body: tuple[str, ...] = (),
        body_from_labels_only: bool = False,
        withheld_body: tuple[str, ...] = (),
    ) -> NormalizedRequest:
        return cls(
            url=url,
            method=method,
            headers=tuple(sorted((headers or {}).items(), key=lambda kv: kv[0].lower())),
            body=tuple(sorted((body or {}).items(), key=lambda kv: kv[0])),
            raw_body=raw_body,
            body_is_multipart=body_is_multipart,
            evidence=evidence or EvidenceIndex.empty(),
            identified_endpoint_path=identified_endpoint_path,
            set_aside_calls=set_aside_calls,
            distinct_calls=distinct_calls,
            repairs=repairs,
            stated_environment=stated_environment,
            stated_environment_excerpt=stated_environment_excerpt,
            identified_endpoint_basis=identified_endpoint_basis,
            declared_headers=declared_headers,
            declared_body=declared_body,
            body_from_labels_only=body_from_labels_only,
            withheld_body=withheld_body,
        )

    # -- accessors ---------------------------------------------------------
    def header(self, name: str) -> str | None:
        """Case-insensitive header lookup (HTTP header names are not case
        sensitive; their values are)."""
        target = name.lower().replace("_", "-")
        for key, value in self.headers:
            if key.lower().replace("_", "-") == target:
                return value
        return None

    def has_header(self, name: str) -> bool:
        return self.header(name) is not None

    def declares_header(self, name: str) -> bool:
        """Whether the partner said the request sends this header, value unshown."""
        return any(_same_declared_name(d, name) for d in self.declared_headers)

    def declares_body_field(self, name: str) -> bool:
        """Whether the partner said the body carries this field, value unshown."""
        return any(_same_declared_name(d, name) for d in self.declared_body)

    def body_field(self, name: str) -> Any | None:
        for key, value in self.body:
            if key == name:
                return value
        return None

    def body_map(self) -> dict[str, Any]:
        return dict(self.body)

    def body_carries_types(self) -> bool:
        """Whether the body arrived as JSON, the one encoding with types.

        Form-encoded, multipart and typed-label values are text on the wire
        whatever the documentation calls them. A request built without a raw
        body (a golden case) is taken to carry types, as it always was.
        """
        if self.raw_body is None:
            return not self.body_is_multipart and not self.body_from_labels_only
        try:
            return isinstance(json.loads(self.raw_body), dict)
        except ValueError:
            return False

    def query_params(self) -> dict[str, str]:
        """The URL's own query string, parsed.

        Lives here rather than in a rule because this is where URL parsing
        lives -- and because `app/diagnosis/` may not import `urllib` at all,
        which is what the import boundary is for.

        The extractor also emits query values as body candidates, so most of
        the time these appear in `body` too. A rule must not depend on that
        having happened: a request handed to the engine directly (a golden
        case, a debugging tool) has a URL and no extraction behind it.
        """
        if not self.url or "?" not in self.url:
            return {}
        _base, _, query = self.url.partition("?")
        return {
            key: value
            for key, value in parse_qsl(query, keep_blank_values=True)
            if key
        }

    def field_anywhere(self, name: str) -> Any | None:
        """A value from the body or the query string, whichever carries it."""
        found = self.body_field(name)
        if found is not None:
            return found
        return self.query_params().get(name)

    def header_names(self) -> tuple[str, ...]:
        return tuple(key for key, _ in self.headers)

    def parsed_url(self) -> ParsedUrl | None:
        """Split the URL, or ``None`` if it will not parse into a usable shape.

        ``urlsplit`` is extremely permissive -- it will happily report a host of
        ``ht!tp`` for the string ``ht!tp:/ /nonsense``. So the host is checked
        against the legal hostname charset as well: without that, a genuinely
        malformed URL would be misreported as a merely wrong host, which sends
        the partner looking in the wrong place.
        """
        if not self.url:
            return None
        candidate = self.url.strip()
        if any(ch.isspace() for ch in candidate):
            return None
        try:
            split = urlsplit(candidate if "//" in candidate else f"//{candidate}")
            port = split.port
        except ValueError:
            return None
        if not split.hostname or not _HOSTNAME.fullmatch(split.hostname):
            return None
        return ParsedUrl(
            host=split.hostname,
            port=port,
            path=split.path or "",
            scheme=split.scheme or None,
        )


@dataclass(frozen=True, slots=True)
class NormalizedResponse:
    """The response the partner reported, if any."""

    http_status: int | None = None
    body: tuple[tuple[str, Any], ...] = ()
    raw_body: str | None = None
    error_message: str | None = None
    evidence: EvidenceIndex = field(default_factory=EvidenceIndex.empty)
    #: The server's own clock when it answered, from a pasted response
    #: ``Date:`` header, in epoch milliseconds. The only time close enough to
    #: the call to judge the two-minute signature window against: the email
    #: arrives minutes to days later. ``None`` when no such header was pasted,
    #: or when one call showed two different ones.
    server_date_ms: int | None = None

    @classmethod
    def build(
        cls,
        *,
        http_status: int | None = None,
        body: dict[str, Any] | None = None,
        raw_body: str | None = None,
        error_message: str | None = None,
        evidence: EvidenceIndex | None = None,
        server_date_ms: int | None = None,
    ) -> NormalizedResponse:
        return cls(
            http_status=http_status,
            body=tuple(sorted((body or {}).items(), key=lambda kv: kv[0])),
            raw_body=raw_body,
            error_message=error_message,
            evidence=evidence or EvidenceIndex.empty(),
            server_date_ms=server_date_ms,
        )

    def body_field(self, name: str) -> Any | None:
        for key, value in self.body:
            if key == name:
                return value
        return None


@dataclass(frozen=True, slots=True)
class ProbeEvidence:
    """What happened when the pipeline considered calling the API itself.

    Plain data, built in `app/execution/` and read in `app/diagnosis/` -- the
    one crossing between the two, and the reason it lives here: diagnosis may
    not import the package that owns a network client.

    **Never merged into the partner's `NormalizedResponse`.** A probe response
    is ours; the partner's is theirs, and a diagnosis that could not tell them
    apart would quote our call back as something they reported.

    Exists whether or not the call was made. ``executed`` is the one field that
    says which, and ``decision`` says why: the block reason's name, or
    ``EXECUTED`` / ``REUSED``.
    """

    slug: str
    method: str
    path_template: str
    #: The profile the call was judged against -- ``staging`` / ``production``.
    environment: str
    billing: str
    side_effect: str
    decision: str
    executed: bool = False
    http_status: int | None = None
    #: The response envelope, already redacted. In production only the
    #: envelope keys survive; ``data`` keeps its key names and loses its values.
    body: tuple[tuple[str, Any], ...] = ()
    transport_class: str = ""
    request_fingerprint: str = ""
    policy_version: str = ""
    #: ISO-8601 UTC, when the call completed.
    executed_at: str = ""
    #: The partner-facing command for exactly the request that was sent.
    #: Carries no secret the partner may not see.
    curl: str = ""
    #: The response as the reply prints it -- pretty, redacted, capped.
    shown_response: str = ""
    #: Operator-facing, never a reply: why a block or a failure happened.
    detail: str = ""
    source: EvidenceSource = EvidenceSource.AUTOMATED_TEST

    def body_field(self, name: str) -> Any | None:
        for key, value in self.body:
            if key == name:
                return value
        return None

    def as_response(self) -> NormalizedResponse:
        """The same values in the shape the response helpers read."""
        return NormalizedResponse(http_status=self.http_status, body=self.body)

    def to_json_obj(self) -> dict[str, Any]:
        """For the LLM and the operator: facts, never the response values."""
        return {
            "slug": self.slug,
            "method": self.method,
            "path": self.path_template,
            "environment": self.environment,
            "billing": self.billing,
            "side_effect": self.side_effect,
            "decision": self.decision,
            "executed": self.executed,
            "http_status": self.http_status,
            "transport_class": self.transport_class,
            "source": str(self.source),
        }
