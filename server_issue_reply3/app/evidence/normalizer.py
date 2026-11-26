"""Fuse candidates from every message into one request and one response.

The rules that decide which candidate wins are a *total order*, so fusion is
itself deterministic: same thread in, same normalised request out.

    1. the latest message wins        -- a partner who resends has corrected themselves
    2. then the most trustworthy source   -- body text over attachment text over OCR
    3. then the most precise extraction   -- a cURL over a JSON blob over a typed line

**That order decides between candidates for one field. It cannot decide whether
two candidates describe the same call**, and running it per field across every
source at once is how a screenshot of an unrelated request contributed the
method, the endpoint and a stranger's body fields to a request nobody sent --
see :func:`_one_call_only`. So evidence is grouped into *units* first, one
primary unit is chosen, and units that name a different call are set aside
before any per-field comparison happens.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl

from app.apidocs.models import EndpointSpec
from app.apidocs.registry import template_for
from app.config.environments import CREDENTIALS
from app.domain.enums import EvidenceSource
from app.domain.models import (
    Evidence,
    EvidenceIndex,
    EvidenceRef,
    Message,
    NormalizedRequest,
    NormalizedResponse,
    Thread,
)
from app.evidence.curl_parser import ParsedCurl  # noqa: F401  (re-exported for callers)
from app.evidence.environment_statement import (
    EnvironmentStatement,
    stated_environment,
    stated_environment_in,
)
from app.evidence.extractor import P_PROSE, P_STRUCTURED, Candidate, extract_from_thread
from app.evidence.quoting import strip_quoted
from app.evidence.repair import snap_path_prefix
from app.evidence.request_statement import DeclaredRequest, declared_request
from app.partners.fingerprints import fingerprint

_SOURCE_RANK = {
    EvidenceSource.EMAIL_BODY: 0,
    EvidenceSource.ATTACHMENT_TEXT: 1,
    EvidenceSource.ATTACHMENT_OCR: 2,
    EvidenceSource.NOT_PROVIDED: 3,
    # Last: our own call never outranks anything the partner sent.
    EvidenceSource.AUTOMATED_TEST: 4,
}


def _rank(candidate: Candidate) -> tuple[int, int, int]:
    return (
        -candidate.message_index,
        _SOURCE_RANK[candidate.source],
        -candidate.precision,
    )


def normalize(
    thread: Thread,
    endpoints: tuple[EndpointSpec, ...] = (),
    known_prefixes: tuple[str, ...] = (),
) -> tuple[NormalizedRequest, NormalizedResponse | None]:
    return normalize_messages(list(thread.messages), endpoints, known_prefixes)


def normalize_messages(
    messages: list[Message],
    endpoints: tuple[EndpointSpec, ...] = (),
    known_prefixes: tuple[str, ...] = (),
) -> tuple[NormalizedRequest, NormalizedResponse | None]:
    candidates, set_aside, dropped, distinct_calls = _one_call_only(
        extract_from_thread(messages, endpoints), endpoints
    )
    return _fuse(
        candidates,
        set_aside,
        dropped,
        distinct_calls,
        known_prefixes,
        _typed_text(messages),
        _declared(messages, candidates, distinct_calls),
        _statement(messages),
    )


def _header_key(field_name: str) -> str:
    """`header:Developer_Key` and `header:developer-key` name one header."""
    return field_name.split(":", 1)[1].lower().replace("_", "-")


def _declared(
    messages: list[Message], candidates: list[Candidate], distinct_calls: int
) -> DeclaredRequest:
    """The names the partner listed, when they can only describe the one call.

    Not read in two cases, both of which let a list overrule the request:

    * **more than one call.** At two, a second call sits beside the one we
      diagnose, and a list of names carries no marker saying which it is about.
      A list describing the working call would suppress real findings on the
      failing one, or report fields "missing" from a request it never described.
      Candidates are grouped per call; a list of names cannot be;
    * **a request was pasted.** A cURL or raw HTTP block *is* the request. When
      it visibly lacks `developer_key`, that is the fault, and a line in an
      earlier message listing `developer_key` must not turn it into "we could not
      check it". Only a structured URL, method or header counts: the query
      string of a typed endpoint URL and a pasted gateway page are emitted at
      the same precision, and neither is a pasted request.
    """
    if distinct_calls > 1:
        return DeclaredRequest()
    if any(
        c.precision >= P_STRUCTURED
        and (c.field_name in ("url", "method") or c.field_name.startswith("header:"))
        for c in candidates
    ):
        return DeclaredRequest()
    return declared_request(_declaring_text(messages))


def _declaring_text(messages: list[Message]) -> str:
    """The partner's own words, quoted chains removed, for `declared_request`.

    Not `_typed_text`: that keeps quoted history, and our replies quote the
    endpoint's field list back to the partner ("Please use: initiator_id,
    gstin, business_name"). A list we wrote must never declare a request they
    sent. Attachments are left out too -- a field list in a PDF is far more
    often a copy of our documentation than a description of their call.
    """
    return "\n".join(
        strip_quoted(message.body or "") for message in messages if not message.outbound
    )


def _statement(messages: list[Message]) -> EnvironmentStatement | None:
    """The environment the partner's latest words name, quoted history removed.

    Not `_typed_text`, which keeps quoted history: a partner replying "V3 UAT
    is failing" above our quoted credentials mail ("Production Base URL ...")
    named both environments, and the thread was refused as unknown (rack,
    `1a0bbec2af435d69`). Our own ask quotes both words too, so a partner
    answering it could never be read either. Per message, newest first -- see
    `stated_environment_in`.
    """
    texts = []
    for message in messages:
        if message.outbound:
            continue
        parts = [message.subject or "", strip_quoted(message.body or "")]
        parts.extend(
            attachment.text or ""
            for attachment in message.attachments
            if attachment.source is not EvidenceSource.ATTACHMENT_OCR
        )
        texts.append("\n".join(parts))
    return stated_environment_in(texts)


def _typed_text(messages: list[Message]) -> str:
    """Everything in the thread that did **not** come out of a screenshot.

    The corroboration `snap_path_prefix` consults: a literal appearing here as
    well as in an OCR read has been sighted twice, independently, which is a
    different thing from our preferring one guess over another. Outbound
    messages are excluded for the same reason `Thread.inbound_text` excludes
    them -- our own replies quote the partner's identifiers back at them, so
    reading those would let a value *we* supplied corroborate one they never
    sent.
    """
    parts: list[str] = []
    for message in messages:
        if message.outbound:
            continue
        parts.append(message.subject or "")
        parts.append(message.body or "")
        parts.extend(
            attachment.text or ""
            for attachment in message.attachments
            if attachment.source is not EvidenceSource.ATTACHMENT_OCR
        )
    return "\n".join(parts)


def normalize_calls(
    messages: list[Message],
    endpoints: tuple[EndpointSpec, ...] = (),
    known_prefixes: tuple[str, ...] = (),
) -> list[tuple[NormalizedRequest, NormalizedResponse | None]]:
    """One fused request per call the thread describes, in document order.

    D2. `normalize_messages` answers *one* call and records the rest as set
    aside, which is right for a ticket about one call and wrong for a bulk
    audit: one real attachment described ten distinct problems on ten
    endpoints, the draft addressed one, and that one did not exist. Which call
    won `primary_key` was not even stable between runs, because nothing about
    the choice is meaningful when ten compete for one slot.

    **Below `_MULTI_CALL_FLOOR` this returns exactly what `normalize_messages`
    returns, and that is deliberate.** At one or two calls the primary/set-aside
    path is not a limitation, it is the correct answer: the DMT ticket whose
    screenshots showed a *different*, successful call, and the BBPS ticket that
    works for one biller and fails for another, are both threads about **one**
    call with a contrast beside it. Splitting those would produce a section
    correcting a request the partner had just told us was fine. Three is where
    a caption, an outcome rank and an evidence rank can no longer decide -- and
    where every call really is one the partner is asking about.

    Each unit is already "one pasted command plus everything written under it",
    because the extractor sections loose text at command boundaries. Units that
    asserted no call at all -- a preamble, a signature -- carry no `call_id` and
    are shared by every call, exactly as they merge into the primary today.
    """
    candidates = extract_from_thread(messages, endpoints)
    units, identifying, distinct = _units(candidates, endpoints)
    if distinct < _MULTI_CALL_FLOOR or len(identifying) < 2:
        return [normalize_messages(messages, endpoints, known_prefixes)]

    shared = [c for key, unit in units.items() if key not in identifying for c in unit]
    typed = _typed_text(messages)
    calls: list[tuple[NormalizedRequest, NormalizedResponse | None]] = []
    for key in sorted(identifying):
        # `distinct` is carried on every one of them: it is a fact about the
        # thread, and the drafter reads it to decide that this is a bulk audit
        # at all. `set_aside` is empty here -- nothing was excluded, which is
        # the whole point of this path.
        calls.append(
            _fuse(
                [*units[key], *shared], (), [], distinct, known_prefixes, typed,
                statement=_statement(messages),
            )
        )
    return calls


#: How many distinct endpoints make a thread a bulk audit rather than a ticket
#: with a contrast in it. **Three**, and the number is load-bearing in both
#: directions -- see `normalize_calls` and `_MAX_CALLS_IN_ONE_DIAGNOSIS` in the
#: drafter, which is this minus one and must stay that way.
_MULTI_CALL_FLOOR = 3


def _labels_and_query_only(winners: dict[str, Candidate], url: str | None) -> bool:
    """Whether every body value came from a typed label or the URL's query.

    `Initiator ID: 99…` on its own line puts `initiator_id` into `body`, and
    `PAYLOAD.REQUIRED_FIELD` then told a partner who had shared no body at all
    that `pan` and `name` were CONFIRMED missing "from the request body". A
    pasted body -- cURL data, a JSON block, a console dump -- ranks above
    `P_PROSE`; a query value is the URL's, not a body's.
    """
    query = {name for name, _value in parse_qsl(url.partition("?")[2])} if url else set()
    return all(
        candidate.precision <= P_PROSE or name.split(":", 1)[1] in query
        for name, candidate in winners.items()
        if name.startswith("body:")
    )


def _fuse(
    candidates: list[Candidate],
    set_aside: tuple[str, ...],
    dropped: list[Candidate],
    distinct_calls: int,
    known_prefixes: tuple[str, ...] = (),
    typed_text: str = "",
    declared: DeclaredRequest | None = None,
    statement: EnvironmentStatement | None | object = ...,
) -> tuple[NormalizedRequest, NormalizedResponse | None]:
    """The per-field fusion, over whatever candidates the caller decided on.

    ``statement`` is the partner's stated environment, read by the caller from
    the messages (`_statement`). Left out, it falls back to reading
    ``typed_text`` whole, which is what a caller holding no messages has.
    """
    candidates, unshown_headers, unshown_body = _without_placeholders(candidates)
    if unshown_headers or unshown_body:
        declared = DeclaredRequest(
            headers=tuple(dict.fromkeys((*(declared.headers if declared else ()), *unshown_headers))),
            body=tuple(dict.fromkeys((*(declared.body if declared else ()), *unshown_body))),
        )
    grouped: dict[str, list[Candidate]] = {}
    for candidate in candidates:
        grouped.setdefault(candidate.field_name, []).append(candidate)

    winners: dict[str, Candidate] = {}
    ambiguous: set[str] = set()
    ocr_only: set[str] = set()
    for field_name, group in grouped.items():
        group.sort(key=_rank)
        winner = group[0]
        winners[field_name] = winner
        if _is_ambiguous(winner, group, known_prefixes):
            ambiguous.add(field_name)
        if _is_ocr_only(group):
            ocr_only.add(field_name)
    ambiguous |= _credentials_dropped_with_another_value(winners, dropped)
    competing = _competing_credential_fingerprints(winners, grouped, dropped)

    # One header per name, case-insensitively, the best-ranked copy winning.
    # Candidates are grouped by their spelling, so a cURL's
    # `--header 'Content-Type: …'` and the prose scan of that same line
    # (`header:content-type`) fused as two headers, and every corrected command
    # printed Content-Type twice -- with a correction written into only one.
    # Worse, `Developer_Key` in a first cURL and `developer_key` in the corrected
    # one both survived, and `header()` returned the *older*: the reply called a
    # key wrong that the partner had already fixed. `_` and `-` count as one, as
    # they do everywhere else a header name is compared here. Built in winner
    # order so the rendered command keeps its header order.
    header_winners = [(n, c) for n, c in winners.items() if n.startswith("header:")]
    kept: dict[str, str] = {}
    for name, _candidate in sorted(header_winners, key=lambda item: _rank(item[1])):
        kept.setdefault(_header_key(name), name)
    headers = {
        name.split(":", 1)[1]: str(c.value)
        for name, c in header_winners
        if kept[_header_key(name)] == name
    }
    body = {
        name.split(":", 1)[1]: c.value
        for name, c in winners.items()
        if name.startswith("body:")
    }
    response_body = {
        name.split(":", 1)[1]: c.value
        for name, c in winners.items()
        if name.startswith("response_body:")
    }

    url, repairs = _repaired_url(winners, ocr_only, known_prefixes, typed_text)
    raw_body = _value(winners, "raw_body")
    body_is_multipart = bool(_value(winners, "body_is_multipart"))

    # Read here rather than emitted as a candidate, because it is a statement
    # about the *thread* and not about a call. Fusion picks one winner per
    # field, so two messages naming two environments would have resolved to
    # whichever ranked higher -- and the honest answer to a thread that names
    # both is that we do not know. `stated_environment` returns None for that
    # case itself, which it can only do by seeing all of the text at once.
    if statement is ...:
        statement = stated_environment(typed_text)

    request = NormalizedRequest.build(
        url=url,
        method=_value(winners, "method"),
        headers=headers,
        body=body,
        raw_body=raw_body,
        body_is_multipart=body_is_multipart,
        body_from_labels_only=(
            bool(body)
            and raw_body is None
            and not body_is_multipart
            and _labels_and_query_only(winners, url)
        ),
        evidence=_build_index(winners, ambiguous, ocr_only, headers, body, competing),
        identified_endpoint_path=_value(winners, "endpoint_path"),
        identified_endpoint_basis=(
            winners["endpoint_path"].basis if "endpoint_path" in winners else ""
        ),
        set_aside_calls=set_aside,
        distinct_calls=distinct_calls,
        repairs=repairs,
        stated_environment=statement.environment if statement else None,
        stated_environment_excerpt=statement.excerpt if statement else "",
        declared_headers=declared.headers if declared else (),
        declared_body=declared.body if declared else (),
        withheld_body=tuple(dict.fromkeys(unshown_body)),
    )

    status = _value(winners, "response_status")
    if status is None:
        status = _http_status_from_body(response_body)
    raw_response = _value(winners, "raw_response_body")
    # The server's clock is an anchor for a two-minute verdict, so it is kept
    # only when it is one reading. Two different `Date:` headers in one message
    # are two attempts, and pairing either with the timestamp that won fusion
    # would be a guess about which call was which.
    server_date = None if "response_date" in ambiguous else _value(winners, "response_date")
    response = None
    if status is not None or response_body or raw_response:
        response = NormalizedResponse.build(
            http_status=int(status) if status is not None else None,
            body=response_body,
            # A gateway error page rather than an API body. `raw_body` was never
            # populated here, so `ACCESS.IP_WHITELIST` -- which reads it to tell
            # a network refusal from a credential one -- could only ever fire
            # from a hand-built test.
            raw_body=str(raw_response) if raw_response is not None else None,
            error_message=(
                str(response_body.get("message")) if response_body.get("message") else None
            ),
            evidence=_response_index(winners, ambiguous, ocr_only),
            server_date_ms=int(server_date) if server_date is not None else None,
        )
    return request, response


#: Words a partner writes as a *label* above or beside their request, which the
#: header scanners read as `Name: value` lines. On the Unimisk ticket
#: "Headers: developer_key: …", "Body: {…}" and "Response: HTTP/1.1 204 No
#: Content" each became a header, and all three went out inside the corrected
#: command as `--header 'Body: {...}'`. No documented EPS header has one of
#: these names.
_LABELS_NOT_HEADERS = frozenset(
    {
        "api", "body", "curl", "data", "endpoint", "error", "header", "headers",
        "method", "output", "params", "parameters", "payload", "query", "request",
        "response", "result", "status", "url",
    }
)

#: `{CUSTOMER_MOBILE}`, and Postman's `{{initiator_id}}` -- an environment
#: variable the partner's tool fills in. Read as a value, the double-brace one
#: was quoted back as "Provided: {{initiator_id}}" and the outbound validator
#: then refused the reply as our own unrendered template (rack, 2026-10-05).
_BRACE_PLACEHOLDER = re.compile(r"\{\{?\s*[A-Za-z][A-Za-z0-9_ .-]*\s*\}\}?")


def is_placeholder(value: object) -> bool:
    """Whether ``value`` stands in for a value rather than being one.

    Partners who write with AI tools, or who redact before sending, put a
    bracketed description where the value goes: `[production initiator ID
    configured]`, `<masked>`, `<epoch ms>`, `<test reg no>`, `{CUSTOMER_MOBILE}`,
    `[GENERATED_HMAC_SHA256_SIGNATURE]`. Read as values they produced findings
    about text nobody sent -- "Initiator ID … Provided: [production" on the
    Vehicle RC ticket, "the secret-key is not a base64 value" on the BBPS one.

    The word scanners cut a value at whitespace, so an opening bracket with no
    closing one (`[production`, `<epoch`) is the same placeholder, truncated.
    Deliberately narrow on `<`: a PID block is XML and starts with `<` too,
    so anything carrying markup (`<?`, `</`, `/>`, `=`) or running long is a
    value.
    """
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or len(text) > 80:
        return False
    if text[0] == "[":
        return not text.startswith(("[{", "[\"", "[["))
    if text[0] == "<":
        return not (
            text.startswith(("<?", "<!")) or "</" in text or "/>" in text or "=" in text
        )
    return bool(_BRACE_PLACEHOLDER.fullmatch(text))


def _without_placeholders(
    candidates: list[Candidate],
) -> tuple[list[Candidate], list[str], list[str]]:
    """Candidates minus placeholders and label lines, plus the names they declared.

    A placeholder is not dropped silently: the partner told us the field is
    sent and chose not to show its value, which is exactly what a *declared*
    field means (`app/evidence/request_statement.py`). The rules already say
    "sent, not shown, so not checked" for one of those, instead of "missing".
    """
    kept: list[Candidate] = []
    headers: list[str] = []
    body: list[str] = []
    for candidate in candidates:
        kind, _, name = candidate.field_name.partition(":")
        if kind == "header" and name.strip().lower() in _LABELS_NOT_HEADERS:
            continue
        if kind in ("header", "body") and is_placeholder(candidate.value):
            (headers if kind == "header" else body).append(name)
            continue
        kept.append(candidate)
    return kept, headers, body


def _response_index(
    winners: dict[str, Candidate], ambiguous: set[str], ocr_only: set[str]
) -> EvidenceIndex:
    """Provenance for the response half.

    `NormalizedResponse.evidence` was always empty, so a finding built on a
    response could not say which message or attachment it came from -- the one
    question the evidence model exists to answer.
    """
    entries: dict[str, Evidence] = {}
    for field_name in ("response_status", "raw_response_body"):
        candidate = winners.get(field_name)
        if candidate:
            entries[field_name] = Evidence(
                field_name=field_name,
                # The page itself is not quoted back: it can run to kilobytes,
                # and the ref's excerpt already carries enough to locate it.
                value=str(candidate.value) if field_name == "response_status" else None,
                ref=candidate.ref,
                ambiguous=field_name in ambiguous,
                ocr_only=field_name in ocr_only,
            )
    keys = sorted(k for k in winners if k.startswith("response_body:"))
    if keys:
        first = winners[keys[0]]
        entries["response_body"] = Evidence(
            "response_body",
            None,
            first.ref,
            any(k in ambiguous for k in keys),
            all(k in ocr_only for k in keys),
        )
    return EvidenceIndex.of(entries) if entries else EvidenceIndex.empty()


# --------------------------------------------------------------- one call only
#: Candidate field names that can *identify* a call.
#:
#: Only at `P_STRUCTURED` -- a real cURL command or a raw HTTP request line.
#: `_from_prose` emits any URL containing "eko" as a `url` candidate, so a
#: partner writing "the docs are at https://developers.eko.in/docs/pan-advanced"
#: gave their message body a `url`, and treating that as a call identity made
#: the screenshot holding the actual request "a different call" -- discarding
#: its method, its headers and every body field, then asking for a request the
#: partner had attached. A documentation link is not an assertion about which
#: call was made.
_IDENTIFYING = ("url", "method", "endpoint_path")

#: A leading `/{api}/v{n}` prefix, stripped before two paths are compared so
#: `/ekoapi/v3/tools/kyc/pan-advanced` and `/ekoicici/v1/tools/kyc/pan-advanced`
#: are recognised as the same endpoint on two environments. Judging *those*
#: differences is the URL rules' job, not fusion's.
_VERSION_PREFIX = re.compile(r"^/[A-Za-z][A-Za-z0-9_-]*/v\d+(?=/)", re.IGNORECASE)


def _unit_key(candidate: Candidate) -> tuple[int, int, str, str]:
    """One pasted *command* -- or, for everything else, one piece of text.

    It used to be one body, one attachment's text, one attachment's OCR, and
    that granularity had a recorded limit: **two cURLs in one message body were
    one unit**, so an intra-unit conflict was first-block-wins. A partner
    writing "this one works" above one command and "this one always fails"
    above the next was answered about the one that works, and every finding in
    the reply described the call they had told us was fine.

    `call_id` is empty for everything that is not part of a request command, so
    prose, a pasted response and a typed `key: value` line still form one unit
    per piece of text, assert nothing, and merge into whichever call is chosen.
    """
    return (
        candidate.message_index,
        _SOURCE_RANK[candidate.source],
        candidate.ref.attachment_id or "",
        candidate.call_id,
    )


def _endpoint_identity(value: Any) -> str | None:
    """A comparable endpoint identity from a URL or a bare path."""
    text = str(value or "").strip()
    if not text:
        return None
    path = text
    if "://" in path:
        path = "/" + path.split("://", 1)[1].partition("/")[2]
    path = path.split("?", 1)[0].split("#", 1)[0]
    if not path.startswith("/"):
        path = f"/{path}"
    path = _VERSION_PREFIX.sub("", path)
    path = path.rstrip("/").lower()
    return path or None


#: Query parameters that vary between two attempts at the *same* call, so a
#: difference in one is not a difference of call. `client_ref_id` is the whole
#: list because the documentation says so in its own words: "use a fresh one
#: for every new payment attempt". Without this, two pastes of one retried
#: request would be read as two calls and one of them set aside for nothing.
_PER_ATTEMPT_PARAMS = frozenset({"client_ref_id"})


def _query_identity(url: Any) -> str | None:
    """The query parameters a URL states, as one comparable string.

    Two BBPS bill fetches differing only in `phone_operator_code` are two
    different calls, and the endpoint identity alone cannot see that -- both
    are `GET /customer/payment/bbps/bill`. That is the shape of every
    "works for this biller, fails for that one" ticket.

    ``None`` when the URL carries no query at all, because a URL that states no
    parameters disagrees with nothing.
    """
    text = str(url or "")
    _base, separator, query = text.partition("?")
    if not separator or not query:
        return None
    pairs = sorted(
        (name, value)
        for name, value in parse_qsl(query, keep_blank_values=True)
        if name and name not in _PER_ATTEMPT_PARAMS
    )
    return "&".join(f"{name}={value}" for name, value in pairs) or None


def _signature(unit: list[Candidate]) -> tuple[str | None, str | None, str | None]:
    """What call this unit *asserts*: ``(method, endpoint identity, query)``.

    Any part may be ``None`` -- most units say nothing about any of them, and
    saying nothing is never a conflict. Built only from `P_STRUCTURED`
    candidates, per :data:`_IDENTIFYING`.
    """
    method = None
    endpoint = None
    query = None
    for candidate in unit:
        if candidate.precision != P_STRUCTURED or candidate.field_name not in _IDENTIFYING:
            continue
        if candidate.field_name == "method" and method is None:
            method = str(candidate.value).upper()
        elif candidate.field_name in ("url", "endpoint_path") and endpoint is None:
            endpoint = _endpoint_identity(candidate.value)
            query = _query_identity(candidate.value)
    return method, endpoint, query


def _conflicts(one: tuple[str | None, ...], two: tuple[str | None, ...]) -> bool:
    """Whether two signatures cannot be the same call.

    Only a *stated* disagreement counts. Absence is not disagreement: a unit
    that names no endpoint is compatible with every endpoint, which is what
    keeps the ordinary case -- the URL typed in the body, the headers shown in
    a screenshot -- fusing exactly as before.
    """
    for left, right in zip(one, two, strict=True):
        if left is not None and right is not None and left != right:
            return True
    return False


def _units(
    candidates: list[Candidate],
    endpoints: tuple[EndpointSpec, ...] = (),
) -> tuple[
    dict[tuple[int, int, str, str], list[Candidate]],
    dict[tuple[int, int, str, str], tuple[str | None, str | None, str | None]],
    int,
]:
    """Group candidates into units, and say which of them assert a call.

    One implementation, two callers: `_one_call_only` answers one call and sets
    the others aside, `normalize_calls` answers each. Two spellings of "how many
    calls is this thread about?" is two answers to one question, which this
    codebase has already paid for in `bare_path_of` and in the lock name.

    Only a unit that *asserts* a call can be primary, or conflict with one. A
    unit carrying headers, body fields or a response and no structured request
    line asserts nothing about which call it belongs to, so it always merges --
    which is what keeps the ordinary case working: the URL typed in the body,
    the headers shown in a screenshot.
    """
    units: dict[tuple[int, int, str, str], list[Candidate]] = {}
    for candidate in candidates:
        units.setdefault(_unit_key(candidate), []).append(candidate)

    signatures = {key: _signature(unit) for key, unit in units.items()}
    # `any(... is not None)` rather than a comparison against a tuple of Nones:
    # `_signature` grew a third part (the query fingerprint) and the literal it
    # was compared against did not, so a 3-tuple never equalled the 2-tuple and
    # *every* unit read as identifying -- including ones asserting nothing. A
    # unit that states no call could then win `primary_key`, and `_conflicts`
    # never fires against an all-`None` primary, so nothing was ever set aside
    # and the whole guard went silent. Written this way it cannot rot again if
    # a fourth part is added.
    identifying = {
        key: sig for key, sig in signatures.items() if any(part is not None for part in sig)
    }
    # Counted before any exclusion, because the question the drafter asks is how
    # many calls the *thread* described -- not how many survived.
    #
    # Against the **documented template**, never the literal path. 43 of the 101
    # documented paths carry a `{param}`, so two Get Sender calls for two
    # different senders are one endpoint with two parameter values -- the "works
    # for this biller, fails for that one" shape again, and counting literals
    # refused it.
    distinct = len(
        {
            template_for(endpoint, endpoints) or endpoint
            for _m, endpoint, _q in signatures.values()
            if endpoint
        }
    )
    return units, identifying, distinct


def _one_call_only(
    candidates: list[Candidate],
    endpoints: tuple[EndpointSpec, ...] = (),
) -> tuple[list[Candidate], tuple[str, ...], list[Candidate], int]:
    """Keep the evidence for one call; set the rest aside, and say so.

    On a live thread the partner pasted a DMT onboard-sender request as
    ``postman request POST '<url>' ... --body '{...}'`` and attached screenshots
    of a *different*, successful ``fetch-pan`` call. The paste did not parse, so
    per-field fusion took the method, the endpoint and the body fields from the
    screenshots -- and the reply told them to change a request they never made,
    quoting a stranger's `pan_number`.

    The asymmetry that decides the design: wrongly setting evidence aside costs
    an ask for something the partner already sent, and it is recorded where an
    operator sees it. Wrongly merging costs a confident, specific answer about a
    request nobody sent. So a stated disagreement excludes.
    """
    if not candidates:
        return candidates, (), [], 0

    units, identifying, distinct = _units(candidates, endpoints)
    signatures = {key: _signature(unit) for key, unit in units.items()}
    if len(identifying) < 2:
        return candidates, (), [], distinct

    # The partner's own label first, then the same total order the per-field
    # comparison uses, so "which call" and "which value" cannot disagree about
    # what the best evidence is. The unit key breaks any remaining tie, keeping
    # the choice total.
    #
    # The label is what makes a "works for A, fails for B" ticket answerable at
    # all. Both calls are well-formed and neither is better *evidence*, so
    # every rank below is a tie and the choice fell to document order -- which
    # is the order a partner naturally writes them in: the one that works
    # first, as the contrast, and the broken one second.
    primary_key = min(
        identifying,
        key=lambda k: (_outcome_rank(units[k]), min(_rank(c) for c in units[k]), k),
    )
    primary = identifying[primary_key]

    kept: list[Candidate] = []
    excluded: dict[tuple[int, int, str, str], tuple[str | None, ...]] = {}
    for key, unit in units.items():
        if key in identifying and key != primary_key and _conflicts(signatures[key], primary):
            excluded[key] = signatures[key]
            continue
        kept.extend(unit)

    if not excluded:
        return candidates, (), [], distinct
    # Loose evidence follows the call stated before it, across messages too.
    carried = _carried_with(units, identifying, set(excluded))
    if carried:
        kept = [c for key, unit in units.items() if key not in excluded and key not in carried for c in unit]
    notes = tuple(
        _set_aside_note(units[key], signature, primary)
        for key, signature in sorted(excluded.items())
    )
    dropped = [
        candidate for key in sorted(set(excluded) | carried) for candidate in units[key]
    ]
    return kept, notes, dropped, distinct


def _carried_with(
    units: dict[tuple[int, int, str, str], list[Candidate]],
    identifying: dict[tuple[int, int, str, str], tuple[str | None, ...]],
    excluded: set[tuple[int, int, str, str]],
) -> set[tuple[int, int, str, str]]:
    """Units that assert no call, belonging to a call that was set aside.

    The in-message sectioning in the extractor attributes a pasted block to the
    command above it, but only *within one piece of text*. Across messages
    nothing did: a long thread that discussed an eKYC call in September and an
    activation in October answered the activation with the eKYC call's
    response (`97`, "Invalid Aadhaar encryption") and a corrected command
    carrying `bank_code` and `otp_ref_id` from the older call -- because a
    response, a JSON body or a typed field names no URL, and "asserts nothing"
    meant "merges into whatever wins".

    A unit belongs to the nearest call stated **before** it in thread order --
    message, then body before attachments -- and goes wherever that call goes.
    A unit before every stated call (an opening message, typed credentials)
    still belongs to none and merges as before, and nothing changes at all
    unless some call was set aside. The cost is the usual asymmetry: a block
    pasted under a contrast call but meant for the primary is lost, which costs
    an ask; kept wrongly, it costs a confident answer about another call.
    """
    ordered = sorted(identifying)
    carried: set[tuple[int, int, str, str]] = set()
    for key in units:
        if key in identifying:
            continue
        before = [call for call in ordered if call < key]
        if before and before[-1] in excluded:
            carried.add(key)
    return carried


#: Sort order for the caption above a pasted command. Lower wins.
_OUTCOME_RANK = {"failing": 0, "": 1, "working": 2}


def _outcome_rank(unit: list[Candidate]) -> int:
    """How strongly this unit is the call the ticket is *about*.

    A command the partner captioned as failing is the one they are asking about;
    one they captioned as working is the contrast, and answering it means
    correcting a call that already succeeds. An unlabelled command sits between
    the two, which keeps every existing thread ordered exactly as before.
    """
    for candidate in unit:
        if candidate.call_outcome:
            return _OUTCOME_RANK.get(candidate.call_outcome, 1)
    return 1


def _set_aside_note(
    unit: list[Candidate],
    signature: tuple[str | None, ...],
    primary: tuple[str | None, ...] = (),
) -> str:
    """One operator-facing sentence. Never a credential value, never a body."""
    method, endpoint = signature[0], signature[1]
    call = " ".join(part for part in (method, endpoint) if part) or "an unnamed call"
    if primary and (method, endpoint) == (primary[0], primary[1]):
        # Same endpoint, different parameters -- the "works for this biller,
        # fails for that one" shape. Naming the path alone read as though we had
        # set aside a call identical to the one we answered, which is the kind
        # of log line that gets a correct decision reported as a bug. The
        # parameters themselves stay out: an account number and a customer
        # mobile are exactly what this note may not carry.
        call = f"{call}, with different parameters"
    ref = unit[0].ref
    where = {
        EvidenceSource.EMAIL_BODY: "the message body",
        EvidenceSource.ATTACHMENT_TEXT: "an attachment",
        EvidenceSource.ATTACHMENT_OCR: "a screenshot",
    }.get(unit[0].source, "an unread source")
    message = f" of message {unit[0].message_index + 1}" if unit[0].message_index else ""
    named = f" ({ref.attachment_id})" if ref.attachment_id else ""
    return (
        f"set aside evidence describing a different call ({call}) found in "
        f"{where}{named}{message}; the diagnosis answers only the call the thread is about"
    )


#: Body keys that unambiguously name an HTTP status. **`status` is deliberately
#: absent**: in every Eko response that key is the transaction code -- 461, 319,
#: 1297 -- and reading one as the HTTP status tells a partner the call failed at
#: the transport when it returned 200 and failed in the body.
_HTTP_STATUS_KEYS = ("http_status", "status_code", "response_code")


def _http_status_from_body(body: dict[str, Any]) -> int | None:
    """An HTTP status a pasted body named for itself, if it did."""
    for key in _HTTP_STATUS_KEYS:
        if key not in body:
            continue
        try:
            code = int(str(body[key]).strip())
        except (TypeError, ValueError):
            continue
        if 100 <= code <= 599:
            return code
    return None


def _value(winners: dict[str, Candidate], field_name: str) -> Any | None:
    candidate = winners.get(field_name)
    return candidate.value if candidate else None


def _credentials_dropped_with_another_value(
    winners: dict[str, Candidate], dropped: list[Candidate]
) -> set[str]:
    """Credential keys whose *other* value left with a set-aside call.

    `_one_call_only` deletes the losing unit's candidates outright, so a second
    Developer Key never reached the evidence index --  and
    `PARTNER.FOREIGN_CREDENTIAL`, whose whole subject is "a support thread where
    two partners' requests have been pasted together", could not fire on the one
    shape it was written for: two commands to *different* endpoints. Two keys on
    the *same* call signature do not conflict, so nothing is set aside and the
    flag survived -- which is why the rule looked as though it worked.

    Setting a call aside is still right; what was lost is the *record* that a
    second credential was in the thread. This restores only that.

    Scoped two ways, both load-bearing. **Credentials only**: marking every
    set-aside field ambiguous would cap R-04 on the ordinary "works for this
    biller, fails for that one" ticket, where the differing parameters are the
    entire point and `set_aside_calls` already records them. **A differing value
    only**: the same key pasted twice is one key, and refusing a draft over
    typography is the failure mode this codebase keeps recording.
    """
    names = {
        name for spec in CREDENTIALS for name in (*spec.header_names, *spec.body_names)
    }

    def bare(key: str) -> str:
        _prefix, _separator, tail = key.partition(":")
        return tail

    kept: dict[str, list[str]] = {}
    for key in winners:
        name = bare(key)
        if name in names:
            kept.setdefault(name, []).append(key)

    found: set[str] = set()
    for candidate in dropped:
        name = bare(candidate.field_name)
        for key in kept.get(name, ()):
            if str(winners[key].value).strip() != str(candidate.value).strip():
                found.add(key)
    return found


def _credential_field_names() -> set[str]:
    """Every spelling a credential arrives under, header or body."""
    return {name for spec in CREDENTIALS for name in (*spec.header_names, *spec.body_names)}


def _competing_credential_fingerprints(
    winners: dict[str, Candidate],
    grouped: dict[str, list[Candidate]],
    dropped: list[Candidate],
) -> dict[str, tuple[str, ...]]:
    """Per credential key, the fingerprints of the values that did **not** win.

    The record fusion used to throw away. `ambiguous` says a second value was
    there; this says which, in the only form safe to carry -- see
    `Evidence.competing_fingerprints`.

    Both sources of a loser are read, because they are different events and
    only one of them was ever noticed. A value in `grouped` lost the per-field
    sort; a value in `dropped` left with a set-aside call, which is the shape
    `_credentials_dropped_with_another_value` exists to flag and the one where
    two partners' requests really were pasted together.

    Credentials only, and distinct values only, for the reasons that function
    already records: marking every field would cap unrelated findings, and the
    same key pasted twice is one key.
    """
    names = _credential_field_names()

    def bare(key: str) -> str:
        _prefix, _separator, tail = key.partition(":")
        return tail or key

    out: dict[str, tuple[str, ...]] = {}
    for key, winner in winners.items():
        if bare(key) not in names:
            continue
        kept = str(winner.value).strip()
        others: list[str] = []
        pool = list(grouped.get(key, ())) + [c for c in dropped if c.field_name == key]
        for candidate in pool:
            value = str(candidate.value).strip()
            if not value or value == kept:
                continue
            digest = fingerprint(value)
            if digest not in others:
                others.append(digest)
        if others:
            out[key] = tuple(others)
    return out


def _repaired_url(
    winners: dict[str, Candidate],
    ocr_only: set[str],
    known_prefixes: tuple[str, ...],
    typed_text: str,
) -> tuple[str | None, tuple[str, ...]]:
    """The URL to carry forward, and what to record about repairing it.

    Eligible only where the URL came **only** out of a screenshot (R1). A
    partner who typed it has told us what they meant and there is nothing to
    repair; a partner who typed it *and* screenshotted it is corroborated, and
    rewriting one of two agreeing copies is what R3 exists to prevent.

    Fusion still does not rewrite anything itself -- the decision and the edit
    both live in `app.evidence.repair`, which holds no vocabulary of its own,
    so with no `known_prefixes` supplied this is exactly the identity it was
    before.
    """
    url = _value(winners, "url")
    if url is None or "url" not in ocr_only or not known_prefixes:
        return url, ()
    repaired, note = snap_path_prefix(str(url), known_prefixes, typed_text)
    return repaired, (note,) if note else ()


def _canonical(value: object, known_prefixes: tuple[str, ...]) -> str:
    """A value projected onto the form two copies of it should be compared in.

    R3, and the highest-risk clause in the whole repair. A partner who both
    typed and screenshotted ``/ekoicil/v3`` previously **agreed with
    themselves**: two identical values, nothing ambiguous, and whatever the
    genuine fault was got reported at CONFIRMED. Repairing only the OCR copy
    would make those two disagree where they had not, which fires
    `_is_ambiguous`, caps the real finding to LIKELY through R-04 and emits a
    spurious "which of these two did you send?" ask.

    So the comparison happens on the projection -- both sides snapped -- while
    only the OCR copy is snapped for what actually flows on. Two functions, one
    predicate: this one decides *sameness*, `_repaired_url` decides what is
    carried, and nothing else in fusion may confuse the two.
    """
    text = str(value)
    if not known_prefixes:
        return text
    snapped, _note = snap_path_prefix(text, known_prefixes)
    return snapped


def _is_ambiguous(
    winner: Candidate, group: list[Candidate], known_prefixes: tuple[str, ...] = ()
) -> bool:
    """Flag a genuine contradiction, not an evolving conversation.

    Two different values in *different* messages usually means the partner
    corrected themselves, and the later one is simply right. Two different
    values in the *same* message, or a disagreement involving OCR, is a real
    conflict -- and anything derived from it must not be reported as CONFIRMED.

    Compared on `_canonical`, so two spellings of one API name are one value
    here even though only one of them is carried forward -- but **only where OCR
    is involved at all**. Projecting unconditionally would also collapse two
    values a partner *typed*, and there a one-glyph difference in the API name
    is a real typo they made twice, not a transcription artefact: the cap R-04
    puts on it is correct, and removing it would state a fault more firmly on
    evidence we had chosen between. The R3 clause is about screenshots, and this
    is where that scope is enforced.
    """
    project = known_prefixes and any(
        c.source is EvidenceSource.ATTACHMENT_OCR for c in group
    )
    prefixes = known_prefixes if project else ()
    reference = _canonical(winner.value, prefixes)
    others = [c for c in group if _canonical(c.value, prefixes) != reference]
    if not others:
        return False
    if any(c.message_index == winner.message_index for c in others):
        return True
    return winner.source is EvidenceSource.ATTACHMENT_OCR or any(
        c.source is EvidenceSource.ATTACHMENT_OCR for c in others
    )


def _is_ocr_only(group: list[Candidate]) -> bool:
    """Whether every candidate for this field came out of a screenshot.

    Deliberately a property of the **group**, not of the winner. A winning OCR
    candidate with a typed one behind it is corroborated -- fusion preferred it
    only because it was later -- and that is not what a rule abstaining on a
    misread needs to know. `_is_ambiguous` next door needs the opposite
    condition (a candidate that *disagrees*), which is why these are two
    predicates rather than one flag with two readings.
    """
    return all(c.source is EvidenceSource.ATTACHMENT_OCR for c in group)


def _build_index(
    winners: dict[str, Candidate],
    ambiguous: set[str],
    ocr_only: set[str],
    headers: dict[str, str],
    body: dict[str, Any],
    competing: dict[str, tuple[str, ...]] | None = None,
) -> EvidenceIndex:
    """Map raw candidate keys onto the field names the rules ask about.

    A rule asks for ``user_code``; the value may have arrived as a body field or
    a header, from a cURL or a typed line. This is where those meet.
    """
    entries: dict[str, Evidence] = {}
    competing = competing or {}

    for field_name in ("url", "method", "response_status", "endpoint_path"):
        candidate = winners.get(field_name)
        if candidate:
            entries[field_name] = Evidence(
                field_name=field_name,
                value=str(candidate.value),
                ref=candidate.ref,
                ambiguous=field_name in ambiguous,
                ocr_only=field_name in ocr_only,
            )

    raw_body = winners.get("raw_body")
    if raw_body:
        entries["body"] = Evidence(
            "body",
            None,
            raw_body.ref,
            "raw_body" in ambiguous,
            "raw_body" in ocr_only,
        )

    response_keys = [k for k in winners if k.startswith("response_body:")]
    if response_keys:
        first = winners[min(response_keys)]
        entries["response_body"] = Evidence("response_body", None, first.ref, False)

    # Every body field, by its own name. Nothing mapped these, so a rule
    # asking `context.ref("piddata")` got `EvidenceRef.absent()` -- "not
    # present in any message or attachment" -- as the stated basis for a
    # finding about a value that was sitting in the request we were reading.
    # Set before the credential loop so a credential's own mapping wins: it
    # may have been found in a header rather than the body.
    for name in body:
        key = f"body:{name}"
        candidate = winners.get(key)
        if candidate is not None:
            entries[name] = Evidence(
                field_name=name,
                value=str(candidate.value),
                ref=candidate.ref,
                ambiguous=key in ambiguous,
                ocr_only=key in ocr_only,
            )

    # Credentials, wherever they were found.
    for spec in CREDENTIALS:
        key = _credential_key(spec, winners, headers, body)
        if key is None:
            continue
        candidate = winners[key]
        entries[spec.canonical] = Evidence(
            field_name=spec.canonical,
            value=str(candidate.value),
            ref=candidate.ref,
            ambiguous=key in ambiguous,
            ocr_only=key in ocr_only,
            competing_fingerprints=competing.get(key, ()),
        )

    for name, value in headers.items():
        key = f"header:{name}"
        if key in winners:
            entries[key] = Evidence(
                key, value, winners[key].ref, key in ambiguous, key in ocr_only
            )

    return EvidenceIndex.of(entries) if entries else EvidenceIndex.empty()


def _credential_key(
    spec: Any,
    winners: dict[str, Candidate],
    headers: dict[str, str],
    body: dict[str, Any],
) -> str | None:
    """Find the winning candidate key holding this credential, if any.

    Header names are matched case- and separator-insensitively, mirroring the
    lookup the rules themselves perform.
    """
    for name in spec.header_names:
        target = name.lower().replace("_", "-")
        for actual in headers:
            if actual.lower().replace("_", "-") == target:
                return f"header:{actual}"
    for name in spec.body_names:
        if name in body:
            return f"body:{name}"
    return None


def empty_ref() -> EvidenceRef:
    return EvidenceRef.absent()
