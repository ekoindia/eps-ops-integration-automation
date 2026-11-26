"""Pull candidate field values out of message text.

Extraction is allowed to be fuzzy -- partners paste cURL, screenshots, prose,
and half-remembered details. Everything found here is a *candidate* carrying its
own provenance and a precision score; deciding which candidate wins is the
normaliser's job, and judging whether the winner is correct is the rule engine's.
"""

from __future__ import annotations

import itertools
import json
import re
import urllib.parse
from dataclasses import dataclass, replace
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from typing import Any

from app.apidocs.identify import identify
from app.apidocs.models import EndpointSpec
from app.domain.enums import EvidenceSource
from app.domain.identity import is_our_domain
from app.domain.models import Attachment, EvidenceRef, Message
from app.evidence.curl_parser import (
    find_curl_spans,
    is_documentation_link,
    parse_curl,
)
from app.evidence.quoting import strip_quoted
from app.evidence.text import normalise

# Precision: how structurally trustworthy the extraction was.
P_STRUCTURED = 3  # a real cURL command or raw HTTP block
P_JSON = 2  # a standalone JSON object
P_PROSE = 1  # a labelled line typed by hand


@dataclass(frozen=True, slots=True)
class Candidate:
    field_name: str
    value: Any
    source: EvidenceSource
    message_index: int
    precision: int
    ref: EvidenceRef
    #: Which pasted command this value came out of, within one piece of text.
    #: Empty for everything that is not part of a request command -- prose, a
    #: JSON response, a typed `key: value` line -- because those assert nothing
    #: about which call they belong to and must keep merging into whichever one
    #: is chosen. See `_one_call_only` in the normaliser.
    call_id: str = ""
    #: What the text immediately above the command said about it: `"failing"`,
    #: `"working"`, or empty. Read only to choose between two commands that
    #: cannot both be the call in question.
    call_outcome: str = ""
    #: For an `endpoint_path` identified from prose: which signal carried it
    #: (`identify.Identification.basis`). On the candidate itself, so the basis
    #: can never come from a different message than the path it describes.
    basis: str = ""


#: Field labels partners actually type. Bold markers and spacing vary wildly,
#: which is why the label is matched loosely and the value is not.
_PROSE_LABELS: dict[str, tuple[str, ...]] = {
    "url": ("url", "api_url", "endpoint_url", "request_url", "api_endpoint", "endpoint"),
    "method": ("http_method", "method", "request_method", "request_type"),
    "response_status": ("response_code", "status_code", "http_status", "response_status"),
    "content_type": ("content_type",),
}

#: A word that makes a ``URL:`` label somebody else's address -- the partner's
#: callback, a redirect, their website. Tested on the text just before the label,
#: on its own line; ``[ _-]*`` so `callback-url:` is caught as well.
_URL_QUALIFIER = re.compile(
    r"(?i)\b(?:callback|call[ _-]?back|webhook|web[ _-]?hook|redirect|return|notify"
    r"|notification|success|failure|site|website|our)[ \t_-]*$"
)

def _is_our_url(value: str) -> bool:
    """An Eko host, or a path under one of our API prefixes."""
    found = _URL_ANYWHERE.search(value)
    if found is None:
        return bool(re.search(r"/(?:ekoapi|ekoicici)/", value, re.IGNORECASE))
    host = urllib.parse.urlsplit(found.group(0)).hostname or ""
    return is_our_domain(host)


#: A media type, which is all a typed ``Content-Type:`` line may yield.
_MEDIA_TYPE = re.compile(r"^[a-z]+/[a-z0-9.+-]+$", re.IGNORECASE)

#: A line that opens a response: a ``Response`` label or an HTTP status line.
_RESPONSE_OPENER = re.compile(
    r"^[ \t]*(?:[-*•●>]+[ \t]*)?\**[ \t]*(?:response\b|HTTP/\d(?:\.\d)?[ \t]+\d{3}\b)",
    re.IGNORECASE,
)
#: A line that opens a request: a ``Request`` label, a cURL or a request line.
_REQUEST_OPENER = re.compile(
    r"^[ \t]*(?:[-*•●>]+[ \t]*)?\**[ \t]*(?:request\b|curl\b"
    r"|(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)[ \t]+\S)",
    re.IGNORECASE,
)


def _in_response(text: str, position: int) -> bool:
    """Whether ``position`` sits in a pasted response rather than a request.

    Walks back from the line holding ``position`` to the nearest line that opens
    a request or a response. Checking only the same line let

        Response:
        HTTP/1.1 403 Forbidden
        Content-Type: text/html

    give the request a `text/html` Content-Type, and the Content-Type rule then
    told the partner, at CONFIRMED, that they were sending the gateway's header.
    The label on the line itself counts too ("Response Content-Type: ...").
    """
    line_start = text.rfind("\n", 0, position) + 1
    if "response" in text[line_start:position].lower():
        return True
    if "request" in text[line_start:position].lower():
        return False
    end = line_start - 1
    while end > 0:
        start = text.rfind("\n", 0, end) + 1
        line = text[start:end]
        if _RESPONSE_OPENER.match(line):
            return True
        if _REQUEST_OPENER.match(line):
            return False
        end = start - 1
    return False

#: Normalised credential label -> (where it belongs, its canonical spelling).
#: The spelling matters: a partner may type ``secret_key`` but the header is
#: ``secret-key``, and the corrected command we hand back should use the real one.
_CREDENTIAL_LABELS: dict[str, tuple[str, str]] = {
    "user_code": ("body", "user_code"),
    "initiator_id": ("body", "initiator_id"),
    "developer_key": ("header", "developer_key"),
    "secret_key": ("header", "secret-key"),
    "secret_key_timestamp": ("header", "secret-key-timestamp"),
    "auth_key": ("header", "auth-key"),
}

#: Labelled values as partners actually type them, anywhere in a line.
#:
#: Line-anchored matching is not enough: "Correction — user_code: 12345678" and
#: "we tried with user_code: 12345678 and got 403" are both completely ordinary
#: and both put the label mid-sentence. Missing them means replying to ask for
#: a detail the partner already gave, which is the specific annoyance this
#: extractor exists to prevent.
#:
#: Longest alternatives come first so "secret-key-timestamp" is not swallowed by
#: "secret-key".
_LABEL_ANYWHERE = re.compile(
    r"(?i)\b(?P<label>"
    r"secret[ _-]?key[ _-]?timestamp|secret[ _-]?key"
    r"|developer[ _-]?key|auth[ _-]?key"
    r"|user[ _-]?code|initiator[ _-]?id"
    r"|http[ _-]?method|request[ _-]?method|request[ _-]?type|method"
    r"|api[ _-]?url|request[ _-]?url|endpoint[ _-]?url|api[ _-]?endpoint|url"
    r"|response[ _-]?code|status[ _-]?code|http[ _-]?status|response[ _-]?status"
    r"|content[ _-]?type"
    # A dash is as ordinary a separator as a colon once a partner is answering
    # a list we sent them: "Developer Key - ad81a1..." on its own line is the
    # shape a reply to "please send these" actually takes.
    #
    # Unlike the colon branch, the dash branch may **not** cross a newline, and
    # a plain hyphen additionally needs horizontal space on both sides. Both
    # guards are load-bearing, and the list in our own reply is what proves it:
    #
    #     - Developer Key
    #     - Secret Key
    #
    # With `\s*` around the dash, the label on one line reaches the bullet on
    # the next and captures `Secret` as the developer key -- inventing a
    # credential out of the very mail asking for one. Requiring the space also
    # keeps `secret-key` and every masked value from splitting at their own
    # punctuation. Em and en dash need no space guard: neither occurs inside a
    # credential, but they are held to the same line.
    r")(?P<sep>"
    # Arrows first, and that order is the fix for a real corruption: `=>` used
    # to match the `[:=]` branch, leaving `>` as the captured value -- a
    # credential reported to the partner as `>`. A miss is recoverable; a
    # confidently wrong value is not.
    r"\s*\**\s*(?:[-=]{1,2}>|[→⇒])"
    r"|\s*\**\s*[:=]"
    # Same-line only, and a plain hyphen additionally needs horizontal space on
    # both sides. Both guards are load-bearing, and the list in our own reply is
    # what proves it:
    #
    #     - Developer Key
    #     - Secret Key
    #
    # Let the dash reach across a newline and the label on one line captures the
    # bullet on the next as `Secret` -- inventing a credential out of the very
    # mail that asked for one. The space requirement separately keeps
    # `secret-key` and every masked value from splitting at their own
    # punctuation.
    r"|[ \t]*\**[ \t]*(?:[—–]|\|)"
    r"|[ \t]*\**(?<=[ \t])-(?=[ \t])"
    # Weak separators -- see `_WEAK_SEPARATOR`. A partner writes "developer key
    # is ad81a1..." and pastes columns out of a spreadsheet, so both are real;
    # but "the developer key is not configured" has the same shape, so a value
    # arriving through one of these has to look like a credential before it is
    # believed. A single space is deliberately **not** a separator: it would
    # make a separator of ordinary prose.
    r"|[ \t]+is[ \t]*:?(?=[ \t])"
    r"|\t[ \t]*|[ \t]{2,}"
    r")\s*"
    # Markdown closing the *label* -- `*HTTP Method:* GET`. Eaten only when a
    # space follows it, which is what separates it from a mask run abutting its
    # own visible characters (`developer_key: ****04a3`): the first is
    # punctuation around the label, the second is part of the value.
    r"(?:\*+(?=\s))?\s*"
    # A partner naming a credential by its tail writes prose between the label
    # and the value: `Developer Key: ending ...04a3`. Without this the value
    # group captured the word `ending` and emitted **that** as the developer
    # key -- a garbage credential value, and the real evidence (four visible
    # characters we can check) was dropped on the floor.
    r"(?:(?:ending|ends?)\s*(?:with|in)?\s*"
    r"|last\s+\d+\s*(?:digits?|characters?|chars?)?\s*(?:are|is)?\s*)?"
    r"[`'\"]*\s*"
    # `*` is **not** excluded from the value. It used to be, so a masked value
    # in a labelled line stopped at its first star:
    # `developer_key: c1a4c*********04a3` captured `c1a4c`, which then carried
    # no mask run at all -- so `visible_edges` saw a whole short value instead
    # of a redaction, and the tail the partner had shown us was unreachable.
    r"(?P<value>[^\s,;'\"`]+)"
)

#: One-word non-answers, typed where a value belongs. The value group is a
#: single token, so "API Endpoint - shared by eko team" reaches the emit as
#: ``shared`` -- and without this it becomes the request URL, so the corrected
#: command handed back points at a host named `shared`. Every word here means
#: "use what you already have"; none is a credential anyone was ever issued.
_NON_ANSWERS = frozenset(
    {
        "shared", "same", "above", "below", "provided", "sent", "attached",
        "see", "refer", "unchanged", "as", "per", "mentioned", "earlier",
        "pending", "tbd", "unknown", "yes", "no",
    }
)

#: Separators that are also ordinary English. Everything reached through one
#: of these must pass :func:`_looks_like_a_credential_value` before it is
#: emitted, because "developer key is not configured" and "developer key is
#: ad81a1..." are the same shape to a pattern and opposite things to a partner.
_WEAK_SEPARATOR = re.compile(r"^[ \t*]*(?:is[ \t]*:?)?[ \t]*$", re.IGNORECASE)


#: What follows a labelled value when the "value" was really the first word of
#: an error sentence. Same line only; a value on its own line is untouched.
_SENTENCE_CONTINUES = re.compile(
    r"[ \t]+(?:does|do|did|is|was|are|were|has|have|not|doesn't|isn't|cannot|can't"
    r"|must|should|could|found|missing|invalid|exists?)\b",
    re.IGNORECASE,
)


def _looks_like_a_credential_value(value: str) -> bool:
    """Whether a bare token can be one of the values we actually issue.

    Every credential in :data:`_CREDENTIAL_LABELS` is long and carries a digit
    or a base64 marker: a developer key is 32 hex characters, a secret key is
    base64 (so ``+``, ``/`` or ``=``), a timestamp is 13 digits, and user codes
    and initiator IDs are numeric. An English word is none of those.

    This is only asked where there is no punctuation vouching for the value --
    a weak separator, or a label alone on its line. A colon is evidence that a
    value follows; two spaces are not.
    """
    if len(value) < 8:
        return False
    return any(character.isdigit() for character in value) or any(
        marker in value for marker in "+/="
    )


#: A run of ``*`` closing a value, i.e. markdown bold rather than a mask.
_TRAILING_STARS = re.compile(r"\*+$")


def _clean_labelled_value(value: str) -> str:
    """Strip what *wraps* a hand-typed value without destroying its markers.

    ``**abc**`` -> ``abc`` and ``abc,`` -> ``abc``, because markdown and a
    sentence's punctuation are not part of the value. But ``...04a3`` keeps its
    leading ellipsis and ``12ePTZ...`` keeps its trailing one: those two are the
    *evidence* that only part of the value is visible, and the old blanket
    ``strip("`'\\"*.,")`` removed them -- turning a judgeable partial credential
    into what read as a whole one, which is the direction that produces "your
    key is wrong" about a key that may be perfectly correct.
    """
    value = value.strip().strip("`'\"")
    # Markdown bold is **symmetric**, a mask run is not, and that is the only
    # thing separating `**abc**` from `****04a3` -- where the leading stars are
    # the redaction and stripping them would throw away the visible tail. So a
    # leading run is removed only when a trailing one closed it.
    closed_by_stars = bool(_TRAILING_STARS.search(value))
    value = _TRAILING_STARS.sub("", value)
    if closed_by_stars:
        value = value.lstrip("*")
    value = value.strip("`'\"")
    # A full stop ending the sentence, never an ellipsis marking a clipped value.
    while value.endswith(".") and not value.endswith("..."):
        value = value[:-1]
    return value.strip(",;").strip()

#: Credential labels on their own, for the console-screenshot shape below where
#: the label and the value are on different lines. Deliberately the same set as
#: ``_CREDENTIAL_LABELS`` and no wider: an API console also labels an "access
#: key", and no credential in :data:`app.config.environments.CREDENTIALS` is
#: that value. Mapping it to one would be a guess, and a guessed credential
#: turns into "your developer key is wrong" about a value that is not one.
_CREDENTIAL_LABEL_ONLY = re.compile(
    r"(?i)("
    r"secret[ _-]?key[ _-]?timestamp|secret[ _-]?key"
    r"|developer[ _-]?key|auth[ _-]?key"
    r"|user[ _-]?code|initiator[ _-]?id"
    r")"
)

#: ``Value: <x>`` on a line of its own -- how an API console renders a filled-in
#: credential box, with the field's name in the description above it.
_VALUE_LINE = re.compile(r"(?i)^\s*value\s*[:=]?\s*(\S+)\s*$")

#: How far back to look for the label belonging to a ``Value:`` line. Three
#: lines, because a console puts one or two lines of help text between them.
_VALUE_LABEL_LOOKBACK = 3

#: An editor gutter: ``1 {`` / ``2   "initiator_id": "…"``. Requires whitespace
#: after the digits, so an array element (``1,``) is never mistaken for one.
_GUTTER_LINE = re.compile(r"^\s*(\d{1,4})\s+(?=\S)")

#: ``[Eko HTTP PUT] Target URL: …`` -- how a client logs the call it is making.
#: The verb has to follow the word HTTP: a bare ``PUT`` anywhere in a sentence
#: is a word ("we put the value in the header"), and guessing a method wrong
#: tells a partner to change the one thing that was right. ``HTTP/1.1`` cannot
#: match, because a version is not a verb.
_METHOD_AFTER_HTTP = re.compile(
    r"\bHTTPS?[\s/]*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b", re.IGNORECASE
)

#: A legal HTTP header field-name (RFC 7230 tokens, narrowed to what real
#: headers use). Anything else ends a header block -- see `_from_raw_http`.
_HEADER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")

_URL_ANYWHERE = re.compile(r"https?://[^\s'\"<>)\]]+", re.IGNORECASE)
#: Every reason phrase the standard defines, longest first so the alternation
#: prefers "Internal Server Error" over any prefix of it.
#:
#: **Taken from the standard library rather than written out here.** The eight
#: literals this replaced were the phrases somebody had been shown: *bad
#: request* was on the list and *bad gateway* was not, which is the whole of the
#: bug in two words. A hand-kept list is the same list one entry longer every
#: time a partner reports a status nobody had reported before, and the failure
#: is silent -- `503 Service Unavailable` read as no response at all.
#:
#: **A single-word standard phrase is not enough on its own.** Found in review,
#: and it was a regression: `HTTPStatus` contributes `OK`, `Gone`, `Found`,
#: `Created`, `Accepted`, `Conflict`, `Processing` -- everyday English, and
#: branch 2 needs nothing before one of them but three digits. Measured through
#: `normalize_messages`: *"Out of 500 attempts only 200 accepted"* read as
#: `http_status=200`, *"350 transactions and 120 gone missing"* as `120`, and
#: *"We received 461 Created responses"* as `461`. The reply then opens
#: "including the response status 120 you reported" -- the same misread family
#: this file already records four times, reached by widening the list.
#:
#: So an **unlabelled** code needs a phrase of two or more words, or one of the
#: failure words the pattern originally shipped with. Those five are failure
#: vocabulary rather than ordinary nouns, and `500 error` has to keep reading:
#: the standard phrase for 500 is "Internal Server Error" and partners do not
#: write it out. A single-word phrase still reads perfectly well *with* a label
#: -- `Response: 409 Conflict` is branch 1, and a status that names itself is a
#: status.
_LOOSE_FAILURE_WORDS = frozenset(
    {"error", "internal", "unsupported", "forbidden", "unauthorized"}
)

#: Longest first so the alternation prefers "Internal Server Error" over any
#: prefix of it.
#:
#: **Taken from the standard library rather than written out here.** The eight
#: literals this replaced were the phrases somebody had been shown: *bad
#: request* was on the list and *bad gateway* was not, which is the whole of the
#: bug in two words. A hand-kept list is the same list one entry longer every
#: time a partner reports a status nobody had reported before, and the failure
#: is silent -- `503 Service Unavailable` read as no response at all.
_REASON_PHRASES = "|".join(
    re.escape(phrase)
    for phrase in sorted(
        {status.phrase for status in HTTPStatus if len(status.phrase.split()) > 1}
        | _LOOSE_FAILURE_WORDS,
        key=len,
        reverse=True,
    )
)

#: Words that make the number after them an amount, a count or an identifier.
#: Tested on the text just before an *unlabelled* status match.
#:
#: The address markers are the ORBITSOFT case (2026-10-05): "#303, 2nd Floor" in a
#: partner's signature fits the "number, then a comma" shape, so every short
#: chase on the thread carried a fresh 303 and the latest one won. The reply
#: told a partner reporting a 401 that "the API responded with transaction
#: status 303. OTP expired."
_QUANTITY_BEFORE = re.compile(
    r"(?i)(?:\b(?:rs|inr|amount|amt|pincode|pin|id|number)\.?|\bno\.|₹|#"
    r"|\b(?:flat|plot|shop|house|room|suite|door|office|sector|block)(?:\s+no\b\.?)?)"
    r"\s*[:#=]?\s*$"
)

_STATUS_ANYWHERE = re.compile(
    r"\b(?:"
    # 1. Introduced by a label. `Response: 502 Bad Gateway` is how these are
    #    actually reported, and the prefix knew only `http` and `status`, so
    #    every such line depended entirely on its reason phrase being one of
    #    eight. A number that has to introduce itself as a status is a status --
    #    the principle the assignment guard below already states -- so where the
    #    label is present nothing more is required.
    #
    #    `\b` after each label word is load-bearing: `_` is a word character, so
    #    `response_type_id: 461` has no boundary after "response" and cannot
    #    match here. That is Eko's transaction code, and reading it as an HTTP
    #    status is the misread this file records four times over.
    r"(?:http[\s/]*)?(?:status(?:\s*code)?|response(?:\s*code)?|http)\b\s*[:=]?\s*"
    r"([1-5]\d{2})\b"
    r"|"
    # 2. No label, so the reason phrase, the end of the line or punctuation has
    #    to carry it. The separator may itself be punctuation: a console prints
    #    "HTTP Status 403 - Forbidden", and without admitting the dash the most
    #    common reported failure in the mailbox was read as no response at all.
    r"([1-5]\d{2})\b"
    #    A `.` or `,` counts only when no digit follows: `Rs 500.00` is an
    #    amount, not "HTTP 500" and a full stop.
    rf"(?=\s*[-–—:]?\s*(?:{_REASON_PHRASES})\b|\s*$|\s*[.,](?!\d)|\s*\))"
    r")",
    # MULTILINE matters: "Response:\n403\n<html>..." is an ordinary way to
    # report a failure, and without it `$` matched only the end of the whole
    # message, so a status code on its own line was never seen.
    re.IGNORECASE | re.MULTILINE,
)
#: A **snake_case** key and its colon, immediately before an unlabelled match:
#: the signature of a bare `response_type_id: 461` line.
#:
#: Pre-existing, and the fifth appearance of one family. `CLAUDE.md` records the
#: unquoted-key case as fixed, and it is -- but only by `_brace_spans`, so the
#: fix holds for a Node console dump (`{ response_type_id: 461 }`) and not for
#: the same pair typed on a bare line, which is how a partner transcribes a
#: response by hand. `461` is Eko's transaction code on a call that returned
#: 200, and the reply then opens "the HTTP 461 you reported".
#:
#: **The underscore is the whole distinction, and it has to be.** An English
#: label is one word -- `Error: 500`, `Response: 502`, `Code: 404` are all real
#: status reports and must keep reading -- while an identifier carrying a `_` is
#: a field name somebody's client printed. Excluding every `identifier:` would
#: have silenced `Error: 500`, which is the over-correction this guard's
#: neighbours were each written to undo.
_SNAKE_KEY_POSITION = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\s*:\s*$")

#: A quoted key and its colon, immediately before the match: the signature of
#: `"status": 461`. Deliberately requires the quote -- `Response: 403` and
#: `HTTP Status 403` are prose and must still be read as the HTTP status.
_JSON_VALUE_POSITION = re.compile(r"[\"']\s*:\s*$")

#: An assignment or a query separator immediately before the match: the
#: signature of `phone_operator_code=164` or `&category=8`.
#:
#: The third instance of one bug. A three-digit value in a query string was
#: read as the HTTP status, so a real BBPS ticket was answered with "the HTTP
#: 164 you received" -- `164` was the partner's `phone_operator_code`, and the
#: call had returned 200. The same misread happened before with a quoted JSON
#: key (`"status": 461`) and again with an unquoted one (`response_type_id:
#: 461`), and each was fixed only where it was reported.
#:
#: This tests the character before ``match.start()``, not before the digits,
#: which is what keeps `status=403` working: the pattern's own optional
#: `status\s*[:=]?\s*` prefix consumes that `=`, so the match begins at
#: `status` and the character before it is a space. A number that has to
#: introduce *itself* as a status is a status; one sitting on the right-hand
#: side of somebody else's key is that key's value.
#: **The `=` must be glued to an identifier character**, and that is the whole
#: distinction. `\s*$` after the class was too loose: it matched the spaced
#: prose `=` in `Response = 403 Forbidden` and `HTTP code = 403`, so the guard
#: silenced the most commonly reported failure in the mailbox. A query or form
#: assignment never has a space before its value; a sentence almost always does.
_ASSIGNED_VALUE_POSITION = re.compile(r"(?:[\w.\]\)]=|[&?])$")

#: A request line, in the three shapes partners actually paste.
#:
#: **Two things here are deliberately optional, and each was a live miss.** The
#: original pattern was ``^\s*(METHOD)\s+(\S+)\s+HTTP/\d``, which reads only the
#: form a proxy log writes. A partner reporting a bug types the *label* their
#: own notes use and drops the version nobody hand-writes::
#:
#:     Request: GET /ekoicici/v1/customer/payment/bbps/bill?initiator_id=…
#:
#: That line matched nothing, so the URL, the method and the ``/ekoicici/``
#: production marker were all lost -- the environment came back ``UNKNOWN`` and
#: the whole ticket refused, on a mail that stated its endpoint plainly.
#:
#: **What is NOT optional is the shape of the target.** Dropping ``HTTP/\d``
#: leaves ``(GET|POST|…)\s+(\S+)$``, which matches ordinary prose -- "DELETE
#: user", "POST request failed" -- and a guessed method tells a partner to
#: change the one thing that was right. So the target must look like a target:
#: an absolute URL, or a path beginning ``/``. That is the guard that makes the
#: rest of the relaxation safe.
#: **The method and the target may sit on different lines**, and that is the
#: part no synthetic fixture predicted. The real mail renders the request inside
#: a ``<code>`` span in an HTML bullet list, and the text conversion breaks it
#: exactly where the span wrapped::
#:
#:        - Request: GET
#:        /ekoicici/v1/customer/payment/bbps/bill?initiator_id=…
#:
#: So the gap between verb and target admits **one** newline. Same family as
#: the cURL rule this codebase already records -- *HTML mail double-spaces a
#: cURL* -- and the same lesson a further time: the tidy notation was described
#: and real mail is not tidy.
#:
#: Crossing a newline is only safe *because* of the target guard. A verb
#: followed by the next line's first word would otherwise read every "we
#: decided to POST\nthe form again" as a request.
_HTTP_REQUEST_LINE = re.compile(
    r"^[ \t]*"
    # A list bullet, where the mail was written as bullets. html2text emits
    # `-`; `*` and the two middot forms are the other renderers' output.
    r"(?:[-*•·]+[ \t]*)?"
    # The label, where their notes carry one. `Request`/`Req`, then `:` or `-`.
    r"(?:(?:request|req)[ \t]*[:\-][ \t]*)?"
    r"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)"
    # Spaces, or a single wrapped line.
    r"(?:[ \t]+|[ \t]*\r?\n[ \t]*)"
    # A real target only: an absolute URL, or a rooted path. Never bare prose.
    r"(https?://[^\s]+|/[^\s]*)"
    r"(?:[ \t]+HTTP/\d(?:\.\d)?)?"
    # **One** trailing word, because an API client puts its own chrome on that
    # line. Postman renders the URL bar as `POST  <url>  Send`, so anchoring on
    # end-of-line meant the method was unreadable on *every* Postman
    # screenshot -- and `METHOD.MATCH` then told a partner "the HTTP method
    # used was not visible in what was shared" about a picture showing `POST`
    # in the largest text on screen.
    #
    # Exactly one short word, and that bound is the whole safety argument: it
    # admits `Send`, `Save` and `Cookies` while a sentence continuing after the
    # URL ("POST <url> and it failed badly") still matches nothing, so a
    # documentation link inside prose cannot become a request line.
    r"(?:[ \t]+[A-Za-z]{2,12})?[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
def find_json_objects(text: str) -> list[str]:
    """Every balanced ``{...}`` in the text, outermost only."""
    return [text[start:end] for start, end in find_json_spans(text)]


def find_json_spans(text: str) -> list[tuple[int, int]]:
    """The same objects, as ``(start, end)`` offsets.

    Offsets are what let a caller read the caption *above* a pasted block --
    see `_is_documented_block`. **Not `_brace_spans`**, which is a different
    scanner for a different job: it treats ``'`` as a string delimiter, which is
    right for the Node object literals it guards the status pattern against and
    wrong here, because an apostrophe anywhere in the surrounding prose ("a
    vehicle's registration") then swallows the braces and the whole body is
    lost. That is exactly what swapping the two cost.

    Deliberately not a regex: a regular expression cannot count braces, and the
    bounded-nesting approximations silently fail on real responses -- the EPS
    success payload nests ``data.address``, which is exactly the shape partners
    paste. Quotes and escapes are tracked so a brace inside a string value does
    not throw off the count.
    """
    spans: list[tuple[int, int]] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                spans.append((start, index + 1))
                start = -1
    return spans

def _decode_json(blob: str) -> Any | None:
    """Decode a pasted JSON object, tolerating an editor's line-number gutter.

    A screenshot of a request body taken in an API console or an IDE carries the
    line numbers as text::

        1 {
        2   "initiator_id": "8000019797",
        3   "vehicle_number": "KL01CH0627"
        4 }

    which is not JSON, so the whole body was silently dropped -- and a reply
    then asked the partner for values sitting in the screenshot they attached.
    The gutter is only stripped when the numbers actually run consecutively, so
    a genuine value on its own line is never mistaken for one.
    """
    try:
        return json.loads(blob)
    except json.JSONDecodeError:
        pass
    for cleaned in _repairs(blob):
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            continue
    return None


def _repairs(blob: str) -> list[str]:
    """Each repair worth trying on a blob `json` refused, in order.

    Tried only after the plain parse fails, so a valid body is never touched.
    """
    candidates: list[str] = []
    unbolded = _strip_emphasis(blob)
    gutterless = _strip_gutter(unbolded if unbolded is not None else blob)
    for candidate in (unbolded, gutterless):
        if candidate is not None and candidate not in candidates:
            candidates.append(candidate)
    return candidates


#: A JSON line wrapped in rich-text emphasis: `` * "modelname": "MFS110",*``.
#: Gmail renders a bolded line that way when a partner pastes from a formatted
#: mail. The opening marker is required, and what follows it must start like a
#: JSON line -- a quote or a bracket -- so a masked value such as
#: `"becb****0567"` in the middle of a line is never read as emphasis.
_EMPHASISED_LINE = re.compile(r"^(\s*)\*{1,2}\s*(?=[\"{}\[\]])(.*?)\s*\*{0,2}\s*$")


def _strip_emphasis(blob: str) -> str | None:
    """``blob`` with emphasis markers removed from its JSON lines, or None.

    Found on a live AePS activation thread: one bolded line,
    `` * "modelname": "Mantra MFS110",*``, made the whole body fail to parse.
    The fields that survived came from looser scanners, and the reply told the
    partner that `modelname` *and* the line after it, `shop_type`, were missing
    -- while also telling them which `modelname` to use.
    """
    changed = False
    output: list[str] = []
    for line in blob.splitlines():
        match = _EMPHASISED_LINE.match(line)
        if match is None:
            output.append(line)
            continue
        output.append(match.group(1) + match.group(2))
        changed = True
    return "\n".join(output) if changed else None


def _strip_gutter(blob: str) -> str | None:
    """``blob`` without its line-number gutter, or None if it has no real one."""
    lines = blob.splitlines()
    numbers: list[int] = []
    output: list[str] = []
    for line in lines:
        match = _GUTTER_LINE.match(line)
        if match is None:
            output.append(line)
            continue
        numbers.append(int(match.group(1)))
        output.append(line[match.end() :])
    # Two lines is not a gutter; a strictly increasing run of at least three is.
    # Strictly increasing rather than contiguous, because a wrapped long line
    # leaves a gap in the numbering.
    if len(numbers) < 3 or any(b <= a for a, b in itertools.pairwise(numbers)):
        return None
    return "\n".join(output)


#: A header row in an API client's headers *grid* -- name and value in adjacent
#: table cells, so what separates them is column geometry and what survives OCR
#: is a single space. No colon, no equals, nothing any other scanner keys on.
#:
#: Two tokens exactly. A third would mean prose ("secret-key is missing"), and
#: reading that as a header called `secret-key` with the value `is` is worse
#: than not reading the row at all.
#:
#: The leading class admits the row's own **widgets**. Every Postman header row
#: carries an enable checkbox, and OCR transcribes it as `[x]`, `[ ]`, `x` or a
#: tick -- so `^\s*` alone meant a tidy grid read as nothing at all, because the
#: line did not begin with a letter. Measured: 2 of the 10 real screenshots
#: showing a `KEY VALUE` grid yielded no header whatsoever.
_HEADER_ROW = re.compile(r"^[\s\[\]xX\u2713\u2714\u2022*-]*([A-Za-z][A-Za-z0-9_-]{2,30})[ \t]+(\S+)\s*$")

#: The same grid row with the **gap lost**: `developer_keybecb1c…`. A
#: proportional font in a narrow column renders name and value almost touching,
#: and OCR then emits no space between them -- so `_HEADER_ROW`'s `[ \t]+` has
#: nothing to match and the row is silently dropped.
#:
#: Only a name the header catalogue already knows may be split this way, and
#: that restriction is the entire safety argument: with an open-ended name group
#: this would carve an arbitrary identifier out of the head of any long token.
#: The value floor of 8 characters is the second guard -- it keeps
#: `developer_key is wrong` and `user_code missing` out, since neither tail is
#: long enough to be a credential.
#: The value may not begin with a name-continuation character, and that single
#: class is load-bearing. Without it the alternation **backtracks into a shorter
#: known name**: `secret-key-timestamp` matched `secret-key` with the value
#: `-timestamp`, which then failed `_HEADER_VALUE` and -- worse -- consumed the
#: line, so the wrapped-value path below never saw it. A credential value is hex
#: or base64 and never opens with a hyphen or an underscore.
_HEADER_ROW_NO_GAP = re.compile(
    r"^[\s\[\]xX\u2713\u2714\u2022*-]*"
    r"(developer[_-]?key|secret[_-]?key[_-]?timestamp|secret[_-]?key|auth[_-]?key)"
    r"[ \t]*([^\s_-]\S{7,})[ \t]*$",
    re.IGNORECASE,
)

#: What a header value has to look like before a two-token line is believed.
#: A media type (`application/json`) or something carrying a digit. Without it,
#: a documentation table reading `secret-key string` or `developer_key required`
#: becomes a request header whose value is the word "required".
_HEADER_VALUE = re.compile(r"^(?=.*[0-9/])[A-Za-z0-9+/=._:@-]{6,}(?:\.{2,3}|…)?$")

#: A credential row whose value was **whited out in the middle** before the
#: screenshot was taken. OCR renders the blank box as a gap, sometimes with a
#: stray glyph from the box's edge: `secret-key-timestamp 1775e 15166`. Two
#: tokens, so `_HEADER_ROW` rejects it and the row was dropped whole -- on
#: Topaz's production PAN Lite 401 all three credentials went that way, the
#: request read as carrying no signature at all, and the bot refused the ticket
#: as ours five times when the timestamp was from April.
#:
#: Only the credential names, and only from OCR: no credential contains a space,
#: so a gap inside one is a redaction, and a typed redaction uses `*`.
_REDACTED_HEADER_ROW = re.compile(
    r"^[\s\[\]xX✓✔•*-]*"
    r"(developer[_-]?key|secret[_-]?key[_-]?timestamp|secret[_-]?key|auth[_-]?key)"
    r"[ \t]+([A-Za-z0-9+/=]{3,})[ \t]+([A-Za-z0-9+/=]{3,})[ \t]*$",
    re.IGNORECASE,
)

#: The two visible runs of a whited-out **timestamp**, digits only. A stray
#: glyph at the edge of the box (`1775e`) is dropped, never read as a digit.
_REDACTED_TIMESTAMP_LEAD = re.compile(r"^(\d+)\D?$")
_REDACTED_TIMESTAMP_TAIL = re.compile(r"^\D?(\d+)$")


def _from_header_table(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> list[Candidate]:
    """A Postman-style ``Key | Value`` headers grid, flattened by OCR.

    The live ticket that forced this (thread ``1a0481cc50b91416``): the partner
    attached the Postman **Headers** tab showing `Content-Type`, `developer_key`,
    `secret-key` and `secret-key-timestamp` all filled in. OCR read every row
    correctly. Nothing parsed them -- a grid has no separator character, so the
    labelled scan, the cURL parser, the raw-HTTP block reader and the JSON
    header-map branch all need something this shape does not have.

    So the reply told a partner that three headers "were not present in what you
    shared", listed them under *please send them*, and printed a corrected
    command generating a signature they had already sent. Meanwhile the one
    header we *did* read came from a **different** screenshot a week older -- the
    documentation page's own sandbox key -- because it was the only candidate.

    Emitted at ``P_PROSE``: a grid is genuine evidence but it is a screenshot of
    a UI, and a pasted cURL or a raw HTTP block in the same thread is the better
    record of what was actually sent.
    """
    found: list[Candidate] = []
    lines = text.splitlines()
    for position, line in enumerate(lines):
        if source is EvidenceSource.ATTACHMENT_OCR:
            redacted = _redacted_header_row(line)
            if redacted is not None:
                canonical, value = redacted
                _emit(
                    found, f"header:{canonical}", value, source, index, P_PROSE, ref,
                    line.strip(),
                )
                continue
        for name, value in _header_row_readings(lines, position):
            canonical = _HEADER_OBJECT_NAMES.get(_normalise_header_name(name))
            if canonical is None or not _HEADER_VALUE.match(value):
                continue
            _emit(
                found, f"header:{canonical}", value, source, index, P_PROSE, ref, line.strip()
            )
            break
    return found


def _redacted_header_row(line: str) -> tuple[str, str] | None:
    """``(canonical name, value)`` for a whited-out credential row, or ``None``.

    The **timestamp** keeps its visible digits around a mask, `1775****15166`,
    so the signature rule can bound its date from the lead. The keys become
    `<masked>` -- a declared placeholder, "sent, not shown" -- and never a
    masked value: OCR garbles their visible runs (Topaz's developer_key lost
    four characters of its tail), and a masked key is judged character by
    character, so a misread would turn into "your key is wrong", CONFIRMED.
    """
    match = _REDACTED_HEADER_ROW.match(line)
    # A digit somewhere, as `_HEADER_VALUE` demands: a documentation table
    # reading `secret-key string required` is two words, not a redaction.
    if match is None or not any(ch.isdigit() for ch in match.group(2) + match.group(3)):
        return None
    canonical = _HEADER_OBJECT_NAMES.get(_normalise_header_name(match.group(1)))
    if canonical is None:
        return None
    if canonical != "secret-key-timestamp":
        return canonical, "<masked>"
    lead = _REDACTED_TIMESTAMP_LEAD.match(match.group(2))
    tail = _REDACTED_TIMESTAMP_TAIL.match(match.group(3))
    if lead is None or tail is None:
        return None
    return canonical, f"{lead.group(1)}****{tail.group(1)}"


def _header_row_readings(lines: list[str], position: int) -> list[tuple[str, str]]:
    """Every way this line could be read as a header row, best first.

    A **list** rather than a first-match, and that is the fix for a real
    defect: keying on `A.match(line) or B.match(line)` let a *bad* reading
    consume the line and hide a good one behind it. `secret-key-timestamp`
    matched the no-gap pattern as `secret-key` + `-timestamp` -- rejected by
    `_HEADER_VALUE`, and by then the wrapped-value reading was unreachable, so
    the row produced nothing at all.

    Whichever reading first yields a known name **and** a plausible value wins;
    the rest are simply other hypotheses about one line of OCR output.
    """
    readings: list[tuple[str, str]] = []
    for pattern in (_HEADER_ROW, _HEADER_ROW_NO_GAP):
        match = pattern.match(lines[position])
        if match is not None:
            readings.append((match.group(1), match.group(2)))
    # The value **wrapped to the next line**. A narrow value column wraps a
    # 44-character signature, so the grid transcribes as the name on one line
    # and its value on the next, and every same-line pattern here misses it.
    # Same shape as the newline `_HTTP_REQUEST_LINE` already admits.
    name, value = _wrapped_header_row(lines, position)
    if name is not None:
        readings.append((name, value))
    return readings


#: A grid row holding **only** a header name -- its value wrapped to the line
#: below. Anchored whole, so a name sitting inside prose is not a candidate.
_HEADER_NAME_ALONE = re.compile(
    r"^[\s\[\]xX\u2713\u2714\u2022*-]*([A-Za-z][A-Za-z0-9_-]{2,30})[ \t]*$"
)


def _wrapped_header_row(lines: list[str], position: int) -> tuple[str | None, str]:
    """``(name, value)`` for a row whose value is on the following line.

    ``(None, "")`` for anything else, which is every ordinary line.

    **One line of lookahead, never more.** A grid wraps a value onto the very
    next line; anything further away is a different row, or a different panel,
    and reaching for it would attribute one field's value to another -- the
    failure `_from_value_lines` already records for a console screenshot.
    """
    match = _HEADER_NAME_ALONE.match(lines[position])
    if match is None or position + 1 >= len(lines):
        return None, ""
    following = lines[position + 1].strip()
    # A single token only. A wrapped *value* is one string; two tokens on the
    # next line is the following row, or prose about this one.
    if not following or len(following.split()) != 1:
        return None, ""
    return match.group(1), following


def _from_value_lines(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> list[Candidate]:
    """``Value: <x>`` on its own line, labelled by the line above it.

    An API console renders each credential as a box: the field's description
    first, the filled-in value underneath. So the label and the value are never
    on the same line, and every same-line pattern in this module misses them --
    which is how a screenshot containing the partner's own developer key
    produced a reply saying no developer key was present.

    The lookback stops at another ``Value:`` line. Without that, the second box
    in a column inherits the *first* box's label whenever its own description is
    for a credential we do not carry -- attributing one value to another field,
    which is worse than not reading it at all.
    """
    found: list[Candidate] = []
    lines = text.splitlines()
    for position, line in enumerate(lines):
        match = _VALUE_LINE.match(line)
        if match is None:
            continue
        value = match.group(1).strip().strip("`'\"*.,")
        if not value or value.lower() in {"n/a", "na", "none", "null"}:
            continue
        if value.lower() in _NON_ANSWERS:
            continue
        label = _label_above(lines, position)
        if label is None:
            continue
        where, name = _CREDENTIAL_LABELS[label]
        _emit(
            found,
            f"{where}:{name}",
            value,
            source,
            index,
            P_PROSE,
            ref,
            f"{lines[position - 1].strip()} / {line.strip()}",
        )
    return found


#: A line holding a credential label and nothing else -- optionally bulleted or
#: numbered, optionally closed by the punctuation a list uses. This is the shape
#: of the ask we send, so it is also the shape partners answer under.
_LABEL_ONLY_LINE = re.compile(
    r"(?i)^[ \t]*(?:[-*\u2022]|\d{1,2}[.)])?[ \t]*\**[ \t]*"
    r"(secret[ _-]?key[ _-]?timestamp|secret[ _-]?key"
    r"|developer[ _-]?key|auth[ _-]?key"
    r"|user[ _-]?code|initiator[ _-]?id)"
    r"[ \t]*\**[ \t]*[:\-\u2014\u2013]?[ \t]*$"
)

#: How far a value may sit below its label: the very next line, and no further.
#:
#: A blank line is **not** skipped, and that is not a style choice. The Postman
#: grid reader holds the same rule for the same reason -- in a rendered table a
#: blank line means the next row, so reaching past it attributes one field's
#: value to another field. ``test_a_wrapped_value_never_reaches_past_the_next_
#: line`` fails the build if this grows.
_ANSWER_LINE_GAP = 1


def _from_answer_lines(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> list[Candidate]:
    """A credential label alone on its line, with the value on the next.

    This is what answering our own mail looks like. We send a bulleted list of
    what was missing, and a partner replies by repeating the list with the
    values underneath::

        Developer Key
        fe129a793db74ccbb6f273bc8b8129b5

        Secret Key
        AYiW7RE6+lqvBnXu2FzPYGc25C2eTByFNAvE6GBY9qk=

    Every same-line pattern misses it, and the cost of the miss is specific: the
    request normalises to what we had already seen, fingerprints identically,
    and the reply is skipped as a duplicate -- so the partner who did exactly
    what we asked gets silence.

    Two guards, both for the same failure. A label line followed by *another*
    label line is our ask being quoted back, not answered, so it yields nothing;
    and because no punctuation vouches for the value here, it must look like a
    credential. Without the second guard a signature line -- ``Developer Key``
    followed by ``Thanks`` -- becomes a developer key.
    """
    found: list[Candidate] = []
    lines = text.splitlines()
    for position, line in enumerate(lines):
        match = _LABEL_ONLY_LINE.match(line)
        if match is None:
            continue
        label = re.sub(r"[ _-]+", "_", match.group(1).strip().lower())
        location = _CREDENTIAL_LABELS.get(label)
        if location is None:
            continue
        if _label_line_above(lines, position):
            # Two labels running together, then a value:
            #
            #     Developer Key
            #     Secret Key
            #     fe129a793db74ccbb6f273bc8b8129b5
            #
            # Whose value is that? Pairing it with the nearer label is a guess,
            # and a guessed credential is reported to the partner as a fact. A
            # real answer puts a value under each label, so the label above is
            # never another label -- which is exactly what this tests for.
            continue
        for offset in range(1, _ANSWER_LINE_GAP + 1):
            if position + offset >= len(lines):
                break
            below = lines[position + offset]
            if not below.strip():
                continue
            if _LABEL_ONLY_LINE.match(below):
                break  # our own list, quoted back; nothing was answered
            value = _clean_labelled_value(below.strip().split()[0])
            if value.lower() in _NON_ANSWERS:
                break
            if not _looks_like_a_credential_value(value):
                break
            where, name = location
            _emit(
                found,
                f"{where}:{name}",
                value,
                source,
                index,
                P_PROSE,
                ref,
                f"{line.strip()} / {below.strip()}"[:160],
            )
            break
    return found


def _label_line_above(lines: list[str], position: int) -> bool:
    """Whether the nearest non-blank line above is itself a bare label."""
    for candidate in range(position - 1, -1, -1):
        if not lines[candidate].strip():
            continue
        return _LABEL_ONLY_LINE.match(lines[candidate]) is not None
    return False


def _label_above(lines: list[str], position: int) -> str | None:
    """The credential this ``Value:`` line belongs to, or None if unclear."""
    start = max(0, position - _VALUE_LABEL_LOOKBACK)
    for candidate in range(position - 1, start - 1, -1):
        line = lines[candidate]
        if _VALUE_LINE.match(line):
            return None  # another box's value; its label is not ours
        matches = {
            re.sub(r"[ _-]+", "_", found.group(1).strip().lower())
            for found in _CREDENTIAL_LABEL_ONLY.finditer(line)
        }
        # Two labels on one line names neither of them. "developerKey &
        # accessKey" is a heading in the console this exists for.
        if len(matches) == 1:
            label = matches.pop()
            return label if label in _CREDENTIAL_LABELS else None
        if matches:
            return None
    return None


def _from_docs_page(
    text: str,
    source: EvidenceSource,
    index: int,
    ref: EvidenceRef,
    endpoints: tuple[EndpointSpec, ...],
) -> list[Candidate]:
    """The endpoint a console screenshot is about, named rather than in a path.

    See :mod:`app.apidocs.identify` for why the URL alone cannot supply this and
    why the endpoint's summary is the signal that decides.
    """
    if not endpoints:
        return []
    identified = identify(endpoints, text)
    if identified is None:
        return []
    found: list[Candidate] = []
    _emit(
        found,
        "endpoint_path",
        identified.path,
        source,
        index,
        P_PROSE,
        ref,
        identified.excerpt,
        basis=identified.basis,
    )
    return found


#: A process-manager log gutter: ``4|Rajesh  | {``. PM2 and Docker Compose both
#: prefix every line this way, and a partner tailing their own server pastes it
#: verbatim. It is stripped for the same reason the editor gutter above is: with
#: it in place a pasted object spans lines that are not JSON, so nothing decodes
#: and the request reads as empty.
_LOG_GUTTER_LINE = re.compile(r"^[ \t]*\d{1,4}\s*\|[^|\n]{0,40}\|[ \t]?")


def _strip_log_gutter(text: str) -> str:
    """``text`` without a process-manager log prefix, if at least three lines
    carry one. Two is a coincidence; three is a log."""
    lines = text.splitlines()
    hits = 0
    output: list[str] = []
    for line in lines:
        match = _LOG_GUTTER_LINE.match(line)
        if match is None:
            output.append(line)
            continue
        hits += 1
        output.append(line[match.end() :])
    return "\n".join(output) if hits >= 3 else text


def _brace_spans(text: str) -> list[tuple[int, int]]:
    """Start/end offsets of every outermost balanced ``{...}``."""
    spans: list[tuple[int, int]] = []
    depth = 0
    start = -1
    in_string = False
    quote = ""
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == quote:
                in_string = False
            continue
        if char in "\"'":
            in_string = True
            quote = char
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                spans.append((start, index + 1))
                start = -1
    return spans


def _loose_object_fields(blob: str, depth: int = 0) -> dict[str, Any]:
    """Top-level ``key: value`` pairs from an object literal that is not JSON.

    Node's ``util.inspect`` -- what ``console.log(payload)`` prints -- writes
    unquoted keys, single-quoted strings, trailing commas and a ``… 3404 more
    characters`` truncation marker. None of that is JSON, so the whole payload
    was dropped and every field in it was reported to the partner as missing,
    in a reply to the message that contained them.

    Nested objects are read the same way, recursively. Two earlier shapes were
    both wrong in the same direction: a marker string told a partner their
    ``address_as_per_proof`` was a string where an object was expected, and an
    empty ``{}`` put *"address_as_per_proof": {}* in the corrected command --
    handing back an emptied version of a field they had filled in. A corrected
    request must never quietly drop what they sent.
    """
    inner = blob[1:-1]
    entries: list[str] = []
    depth = 0
    in_string = False
    quote = ""
    escape = False
    buffer: list[str] = []
    for char in inner:
        if in_string:
            buffer.append(char)
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == quote:
                in_string = False
            continue
        if char in "\"'":
            in_string = True
            quote = char
            buffer.append(char)
        elif char in "{[":
            depth += 1
            buffer.append(char)
        elif char in "}]":
            depth -= 1
            buffer.append(char)
        elif char == "," and depth == 0:
            entries.append("".join(buffer))
            buffer = []
        else:
            buffer.append(char)
    entries.append("".join(buffer))

    fields: dict[str, Any] = {}
    for entry in entries:
        name, separator, raw = _split_on_first_colon(entry)
        if not separator:
            continue
        key = name.strip().strip("'\"")
        if not key or not _OBJECT_KEY.fullmatch(key):
            continue
        value = raw.strip()
        if value.startswith("{"):
            nested = _balanced(value, "{", "}")
            fields.setdefault(
                key,
                _loose_object_fields(nested, depth + 1) if nested and depth < 6 else {},
            )
            continue
        if value.startswith("["):
            fields.setdefault(key, _loose_array(_balanced(value, "[", "]")))
            continue
        # Node prints a long string as `'aaa' +\n  'bbb'`; join the pieces so a
        # wrapped value is one value rather than its first fragment.
        pieces = re.findall(r"'([^']*)'|\"([^\"]*)\"", value)
        if pieces:
            # Node prints a long string as `'aaa' +\n  'bbb'`. A quoted value
            # stays a string, exactly as it would through `json.loads`.
            fields.setdefault(key, "".join(a or b for a, b in pieces))
            continue
        scalar = _loose_scalar(value.rstrip(",").strip())
        if scalar is not None:
            fields.setdefault(key, scalar)
    return fields


def _loose_scalar(value: str) -> Any | None:
    """An unquoted value, typed as ``json.loads`` would type it.

    Types have to agree with the JSON reader or a rule comparing a numeric field
    branches on which notation the partner happened to paste.
    """
    if not value:
        return None
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "undefined", "none"}:
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def _balanced(text: str, opener: str, closer: str) -> str:
    """The leading balanced ``opener...closer`` run of ``text``, or ``""``."""
    depth = 0
    in_string = False
    quote = ""
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == quote:
                in_string = False
            continue
        if char in "\"'":
            in_string = True
            quote = char
        elif char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return text[: index + 1]
    return ""


def _loose_array(blob: str) -> list[str]:
    """A flat array of scalars. Nested structure is not read: no rule asks."""
    if not blob:
        return []
    items = [item.strip().strip("'\"") for item in blob[1:-1].split(",")]
    return [item for item in items if item]


def _split_on_first_colon(entry: str) -> tuple[str, str, str]:
    in_string = False
    quote = ""
    escape = False
    for index, char in enumerate(entry):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == quote:
                in_string = False
            continue
        if char in "\"'":
            in_string = True
            quote = char
        elif char == ":":
            return entry[:index], ":", entry[index + 1 :]
    return entry, "", ""


#: A key in an object dump. Deliberately identifier-shaped: a sentence fragment
#: ending in a colon is prose, not a field.
_OBJECT_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")

_RESPONSE_MARKERS = {"status", "response_status_id", "response_type_id", "message"}
_REQUEST_MARKERS = {"initiator_id", "user_code", "pan", "client_ref_id", "name"}

#: Normalised header name -> the canonical spelling to record it under.
#:
#: A partner whose server logs its outgoing call prints the header map as a
#: JSON object -- ``[Eko Request Headers]: {"developer_key": ...}`` -- which is
#: neither a cURL nor a raw HTTP block, so without this the whole object was
#: dropped and the reply asked them to send headers they had just sent.
_HEADER_OBJECT_NAMES: dict[str, str] = {
    "developer-key": "developer_key",
    "secret-key": "secret-key",
    "secret-key-timestamp": "secret-key-timestamp",
    "auth-key": "auth-key",
    "content-type": "Content-Type",
    "accept": "Accept",
}

#: The keys that make a JSON object a *header map* rather than a body. Only the
#: credential headers count: ``{"Content-Type": "application/json"}`` on its own
#: is as likely to be a fragment of documentation as a request, and reading a
#: body as headers loses the body.
_HEADER_OBJECT_MARKERS = frozenset(
    {"developer-key", "secret-key", "secret-key-timestamp", "auth-key"}
)


def _normalise_header_name(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def extract_from_thread(
    messages: list[Message], endpoints: tuple[EndpointSpec, ...] = ()
) -> list[Candidate]:
    """All candidates from every message, oldest first.

    ``endpoints`` is the documented set, and is optional: without it every
    extractor still runs, and only the endpoint-by-name identification is
    skipped. It is documentation, not configuration -- passing it in keeps the
    match against published text rather than against a list maintained here.
    """
    candidates: list[Candidate] = []
    for index, message in enumerate(messages):
        if message.outbound:
            continue  # our own replies are not evidence about the partner's request
        ref = EvidenceRef(
            source=EvidenceSource.EMAIL_BODY,
            message_id=message.message_id,
            excerpt=None,
        )
        # Only what this sender actually wrote. A quoted copy of our own
        # previous reply is not evidence about the partner's request.
        own_text = strip_quoted(message.body)
        candidates.extend(
            _extract(own_text, EvidenceSource.EMAIL_BODY, index, ref, endpoints)
        )
        # The subject line, for endpoint identification **only**.
        #
        # Not put through `_extract`: a subject is a summary, not a transcript,
        # and letting the loose scanners read it would have a paraphrased
        # status code or a truncated URL contribute to the request itself.
        # `_from_docs_page` is the one scanner whose signal a summary genuinely
        # carries -- a partner blocked on one endpoint names it in the subject,
        # and on the ticket this exists for that was the *only* place the
        # endpoint appeared, so nothing endpoint-scoped could run at all.
        candidates.extend(
            _from_docs_page(
                normalise(message.subject), EvidenceSource.EMAIL_BODY, index, ref, endpoints
            )
        )
        for attachment in message.attachments:
            candidates.extend(
                _extract_attachment(attachment, message.message_id, index, endpoints)
            )
    return candidates


def _extract_attachment(
    attachment: Attachment,
    message_id: str,
    index: int,
    endpoints: tuple[EndpointSpec, ...] = (),
) -> list[Candidate]:
    if not attachment.text:
        return []
    ref = EvidenceRef(
        source=attachment.source,
        message_id=message_id,
        attachment_id=attachment.attachment_id,
        excerpt=attachment.filename,
    )
    return _extract(
        strip_quoted(attachment.text), attachment.source, index, ref, endpoints
    )


#: A URL that ends in `/` at the end of a line, with its last path segment
#: alone on the next one -- what a mail client's wrapping does to
#: `…/aeps-fingpay/cash-withdrawl/<customer id>`. Read unjoined, the path ended
#: at `cash-withdrawl/`, matched no endpoint, and the "corrected" command went
#: out without the customer id the partner had sent. The next line must be one
#: token that looks like a path segment (a digit, `/` or `?` in it), so a
#: sign-off or a sentence below a URL is never glued on.
_WRAPPED_URL = re.compile(
    r"(https?://[^\s'\"<>]+/)[ \t]*\r?\n[ \t]*"
    r"(?=[A-Za-z0-9_.%/?=&-]*[0-9/?])([A-Za-z0-9_.%/?=&-]+)[ \t]*(?=\r?\n|$)"
)


def _join_wrapped_urls(text: str) -> str:
    return _WRAPPED_URL.sub(r"\1\2", text)


def _extract(
    text: str,
    source: EvidenceSource,
    index: int,
    ref: EvidenceRef,
    endpoints: tuple[EndpointSpec, ...] = (),
) -> list[Candidate]:
    if not text:
        return []
    # One choke point for every source -- body text, attachment text, OCR --
    # so no parser downstream has to cope with a non-breaking space.
    text = _join_wrapped_urls(_strip_log_gutter(normalise(text)))
    found: list[Candidate] = []
    curl_candidates, remainder, sections = _from_curl(text, source, index, ref)
    found.extend(curl_candidates)
    pasted_body = any(
        c.field_name == "raw_body" or c.field_name.startswith("body:") for c in curl_candidates
    )
    # `remainder` is `text` itself unless this piece of text held **two or
    # more** parseable commands, in which case their spans are blanked out
    # before the looser scanners run. Those scanners cannot say which command a
    # value belongs to, and with two commands present that is the whole
    # question: the JSON scanner re-reading both `--data` bodies out of the
    # same text put the fields of the call we set aside straight back into the
    # request, one grouping later.
    #
    # Conditional on purpose. With a single command there is nothing to
    # attribute and nothing to get wrong, so every existing thread is scanned
    # exactly as before.
    if sections:
        # D2. Blanking stopped the *commands* being re-read; it did nothing
        # about everything between them. A bulk audit is written as heading,
        # request, response, repeated -- and the 15 bare JSON blocks in one real
        # attachment named no URL, so every one of them merged into whichever
        # call won `primary_key`. That is why a reply reported an EMD-balance
        # error (`status 97`, `invalid_params: initiator_id`) against the
        # Activate-Service endpoint: the balance *request* was dropped and its
        # *response* survived as a loose block with nowhere else to go.
        #
        # A pasted block belongs to the command it sits under. Each section
        # runs from one command to the next, and the scanners see the section
        # with everything outside it blanked -- so offsets and line structure
        # are untouched and the existing patterns behave identically. Text
        # *before* the first command belongs to no call and keeps `call_id`
        # empty, which is what lets a partner's opening paragraph go on merging
        # into whichever call is answered.
        for call_id, start, end in sections:
            window = _window(remainder, start, end)
            loose = _from_loose_text(window, source, index, ref, pasted_body)
            # Both of these are per call too. `_from_docs_page` reads the
            # endpoint a heading *names*, and in a bulk audit every section has
            # one -- run over the whole text it picks one arbitrarily and that
            # single answer then supplies the endpoint fallback for every call
            # in the thread. On the audit this was found on, the balance call
            # was headed "Get All Services" and its corrected command was built
            # for a path the partner never called.
            loose.extend(_from_docs_page(window, source, index, ref, endpoints))
            loose.extend(_from_gateway_page(window, source, index, ref))
            found.extend(replace(candidate, call_id=call_id) for candidate in loose)
    else:
        found.extend(_from_loose_text(remainder, source, index, ref, pasted_body))
        found.extend(_from_docs_page(text, source, index, ref, endpoints))
        found.extend(_from_gateway_page(text, source, index, ref))
    return found


def _from_loose_text(
    text: str,
    source: EvidenceSource,
    index: int,
    ref: EvidenceRef,
    pasted_body: bool = False,
) -> list[Candidate]:
    """Every scanner that cannot say for itself which call it is reading."""
    found: list[Candidate] = []
    found.extend(_from_raw_http(text, source, index, ref))
    found.extend(_from_json(text, source, index, ref, pasted_body))
    found.extend(_from_console_object(text, source, index, ref))
    found.extend(_from_prose(text, source, index, ref))
    found.extend(_from_value_lines(text, source, index, ref))
    found.extend(_from_answer_lines(text, source, index, ref))
    found.extend(_from_header_table(text, source, index, ref))
    found.extend(_from_response_date(text, source, index, ref))
    return found


#: The server's ``Date:`` response header, in the one form HTTP sends it:
#: ``Thu, 08 Oct 2026 06:51:03 GMT`` (RFC 9110 IMF-fixdate). The colon is
#: optional because a Postman headers grid, read off a screenshot, puts the name
#: and the value in two columns. Requiring the literal ``GMT`` is half of what
#: keeps a mail header out: mail writes an offset (``+0530``) or Gmail's
#: "Thu, Oct 8, 2026 at 12:21 PM", never an HTTP date.
_RESPONSE_DATE = re.compile(
    r"^[ \t]*(?:[-*•●>|]+[ \t]*)?\**[ \t]*date\**[ \t]*:?[ \t]*\**[ \t]*"
    r"((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),[ \t]+\d{1,2}[ \t]+"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ \t]+\d{4}[ \t]+"
    r"\d{2}:\d{2}:\d{2}[ \t]+GMT)\b",
    re.IGNORECASE | re.MULTILINE,
)

#: The other half: the header lines that sit around a ``Date:`` in a forwarded
#: or pasted *mail* block. A date with one of these within two lines is the
#: mail's, not the server's.
_MAIL_HEADER_LINE = re.compile(
    r"^[ \t>]*\**[ \t]*(?:from|to|cc|subject|sent|reply-to)\**[ \t]*:", re.IGNORECASE
)


def _from_response_date(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> list[Candidate]:
    """The server's clock at the moment it answered, from a pasted ``Date:``.

    The two-minute signature window can only be judged against a time close to
    the call, and the email is not one -- partners write in minutes to days
    later. A response ``Date`` header is the server's own reading, taken as it
    refused (or answered) the request, so it is the anchor
    `SecretKeyTimestampRule` measures expiry against.

    Emitted as epoch milliseconds under ``response_date``. Two different dates
    in one message fuse as ambiguous, and the normaliser then keeps neither.
    """
    found: list[Candidate] = []
    lines = text.split("\n")
    for match in _RESPONSE_DATE.finditer(text):
        row = text.count("\n", 0, match.start())
        nearby = lines[max(0, row - 2) : row + 3]
        if any(_MAIL_HEADER_LINE.match(line) for line in nearby):
            continue
        try:
            instant = parsedate_to_datetime(match.group(1))
        except (TypeError, ValueError):
            continue
        _emit(
            found, "response_date", int(instant.timestamp() * 1000), source, index,
            P_STRUCTURED, ref, match.group(0).strip(),
        )
    return found


def _window(text: str, start: int, end: int) -> str:
    """`text` with everything outside ``[start, end)`` blanked to spaces.

    Blanked rather than sliced, for the reason `_blank_spans` blanks: every
    offset and every line break survives, so a pattern anchored on `^` or one
    reading the two lines above a match behaves exactly as it does on the whole
    text. Slicing would renumber every offset and join the line before the
    window to the line after it.
    """
    out = list(text)
    for position in range(len(out)):
        if start <= position < end:
            continue
        if out[position] != "\n":
            out[position] = " "
    return "".join(out)


def _emit(
    found: list[Candidate],
    field_name: str,
    value: Any,
    source: EvidenceSource,
    index: int,
    precision: int,
    ref: EvidenceRef,
    excerpt: str | None = None,
    call_id: str = "",
    call_outcome: str = "",
    basis: str = "",
) -> None:
    if value is None or value == "":
        return
    if excerpt:
        # Keep *where* as well as *what*. `_extract_attachment` puts the
        # filename in the incoming ref's excerpt, and overwriting it with the
        # matched text destroyed the only human-readable pointer to which
        # attachment a value came from -- exactly where provenance matters
        # most, because an OCR'd screenshot is the least trustworthy source.
        # `attachment_id` survived, but an id is not something a reviewer can
        # recognise.
        text = excerpt[:160]
        where = ref.excerpt if ref.attachment_id and ref.excerpt else None
        ref = EvidenceRef(
            source=ref.source,
            message_id=ref.message_id,
            attachment_id=ref.attachment_id,
            excerpt=f"{where}: {text}" if where else text,
        )
    found.append(
        Candidate(field_name, value, source, index, precision, ref, call_id, call_outcome, basis)
    )


#: How a partner says a pasted command is the one that fails, and how they say
#: it is the one that works. Deliberately short and literal: this is read only
#: to break a tie between two commands in one paste, and a wrong reading there
#: would answer the wrong call -- exactly the failure the tie-break exists to
#: fix. Anything not matched leaves the command unlabelled, which is the old
#: behaviour.
_FAILING_MARKERS = re.compile(
    r"\b(fail(s|ing|ed)?|not working|does ?n[o']?t work|error|breaks?|rejected)\b",
    re.IGNORECASE,
)
_WORKING_MARKERS = re.compile(
    r"\b(works?|working( fine| correctly)?|succe(ed|eds|eded|ss|ssful))\b",
    re.IGNORECASE,
)

#: How far above a command to look for that label. Two non-empty lines: the
#: caption immediately above it, and one line of slack for a mail client that
#: has split a sentence. More than that reaches the paragraph describing the
#: whole ticket, which on the ticket this was written for named *both* the
#: working biller and the failing one in a single sentence.
_CAPTION_LINES = 2

#: A caption marking a pasted block as **documentation** rather than as
#: something the API returned.
#:
#: E4. A partner reporting a response-shape mismatch writes both responses and
#: there is no marker in the JSON distinguishing them -- so whichever came first
#: won. On the ticket this was found on the order happened to be *Actual* then
#: *Expected as per document*; reverse them, which is the order most people
#: write (the baseline first), and **the documentation's own example becomes the
#: evidence for the partner's response** -- complete with its placeholder PAN,
#: and carrying `1388`, a documented *success* id. The reply would then explain
#: to a partner reporting a mismatch that their call succeeded, quoting an
#: identifier that belongs to nobody on the thread.
#:
#: `_call_outcome` already solves exactly this for *commands*. Nothing read the
#: caption above a **response**, though partners label these more consistently
#: than they label commands.
#:
#: Dropped rather than ranked, on the asymmetry: losing a real response costs an
#: ask for something they sent, while keeping a documented example means
#: answering a call the API never made.
_DOCUMENTED_BLOCK_CAPTION = re.compile(
    r"(?i)\b("
    r"(?:as |from )?per (?:the )?doc(?:ument|umentation|s)?"
    r"|as per (?:the )?doc(?:ument|umentation|s)?"
    r"|in (?:the )?doc(?:ument|umentation|s)?"
    r"|doc(?:ument|umentation)s? (?:says|shows|states)"
    r"|expected (?:response|output|result|json|body|payload)"
    r"|sample (?:response|output|payload)"
    r"|should (?:be|return|look)"
    r")\b"
)


def _is_documented_block(preamble: str) -> bool:
    """Whether the lines just above a pasted block call it documentation."""
    lines = [line for line in preamble.splitlines() if line.strip()][-_CAPTION_LINES:]
    return bool(_DOCUMENTED_BLOCK_CAPTION.search("\n".join(lines)))


def _call_outcome(preamble: str) -> str:
    """What the lines just above a command called it, or ``""``.

    Empty whenever the window is silent **or** says both, because a caption
    that says both has not distinguished anything.
    """
    lines = [line for line in preamble.splitlines() if line.strip()][-_CAPTION_LINES:]
    window = "\n".join(lines)
    failing = bool(_FAILING_MARKERS.search(window))
    working = bool(_WORKING_MARKERS.search(window))
    if failing == working:
        return ""
    return "failing" if failing else "working"


def _from_curl(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> tuple[list[Candidate], str, list[tuple[str, int, int]]]:
    """Every pasted command, the text left for the looser scanners, and the
    section each of those belongs to.

    Returns `text` unchanged and no sections unless two or more commands parsed
    here; see :func:`_extract` for why the masking is conditional.

    A section runs from one command's start to the next command's start, so the
    request, the response and the prose beneath a command travel with it. The
    caption *above* a command falls in the previous section, which costs
    nothing: `_call_outcome` has already read it from the source text, and a
    caption carries no field value.
    """
    parsed_spans = [
        (offset, end, block, parsed)
        for offset, end, block in find_curl_spans(text)
        if (parsed := parse_curl(block)) is not None
    ]
    # One id per pasted command, so the normaliser can tell two calls in one
    # message body apart. Without it a body was a single unit and an intra-unit
    # conflict was first-block-wins: a partner who pasted the call that works
    # above the call that fails was answered about the one that works.
    #
    # Only when there are two. A lone command is the whole of its unit, and
    # giving it an id would split it from the prose, the response and the typed
    # lines around it that describe the very same call.
    keyed = len(parsed_spans) > 1

    found: list[Candidate] = []
    previous_end = 0
    for number, (offset, end, block, parsed) in enumerate(parsed_spans):
        excerpt = block.strip().splitlines()[0][:160]
        call_id = f"curl:{number}" if keyed else ""
        outcome = _call_outcome(text[previous_end:offset]) if keyed else ""
        # The span's own end, never `offset + len(block)`: the block is the
        # normalised command and is shorter than the source it came from.
        previous_end = end

        def emit(
            field_name: str,
            value: Any,
            _excerpt=excerpt,
            _id=call_id,
            _out=outcome,
        ) -> None:
            # Defaults, not closure lookups: the three vary per command, and a
            # closure would read whichever values the *last* one left behind.
            _emit(
                found, field_name, value, source, index, P_STRUCTURED, ref, _excerpt,
                _id, _out,
            )

        emit("url", parsed.url)
        emit("method", parsed.method)
        found.extend(
            _from_query_string(parsed.url or "", source, index, ref, excerpt, call_id, outcome)
        )
        if parsed.raw_body:
            emit("raw_body", parsed.raw_body)
        if parsed.body_is_multipart:
            # Per call, like every other field, so a thread pasting a multipart
            # command beside a JSON one does not render one as the other.
            emit("body_is_multipart", True)
        for name, value in parsed.headers.items():
            emit(f"header:{name}", value)
        for name, value in parsed.body.items():
            emit(f"body:{name}", value)

    if not keyed:
        return found, text, []
    # A section begins at its command's **caption**, not at the command. The
    # heading a partner writes above a call ("2) Get All Services") is how the
    # endpoint is named when the URL does not resolve, so cutting at the
    # command puts every heading in the *previous* call's section -- which is
    # how the balance call came to be headed "Get All Services".
    #
    # `_CAPTION_LINES` is the same two lines `_call_outcome` reads for the same
    # reason, so "which command does this line describe?" has one answer here.
    opens = [_caption_start(text, offset) for offset, _e, _b, _p in parsed_spans]
    bounds = [*opens[1:], len(text)]
    sections = [
        (f"curl:{number}", start, end)
        for number, (start, end) in enumerate(zip(opens, bounds, strict=True))
    ]
    if opens[0] > 0:
        # The preamble. `call_id` empty, so it merges into whichever call is
        # answered -- a partner's opening paragraph describes the ticket, not
        # one of the calls in it.
        sections.insert(0, ("", 0, opens[0]))
    return found, _blank_spans(text, [(o, e) for o, e, _b, _p in parsed_spans]), sections


def _caption_start(text: str, command_start: int) -> int:
    """The offset where this command's caption begins.

    Walks back over at most `_CAPTION_LINES` non-empty lines. Blank lines
    between the caption and the command do not count against the budget --
    partners separate the two with one -- but a blank line *above* the caption
    ends it, because a paragraph break is where one call's write-up stops.
    """
    above = text[:command_start]
    if not above:
        return command_start
    lines = above.splitlines(keepends=True)
    if above.endswith("\n"):
        # `splitlines` gives no trailing empty element, and the command starts
        # on the line after the last one here.
        lines.append("")
    taken = 0
    offset = command_start - len(lines[-1])
    for line in reversed(lines[:-1]):
        if line.strip():
            if taken == _CAPTION_LINES:
                break
            taken += 1
        elif taken:
            break
        offset -= len(line)
    return max(0, offset)


def _blank_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """`text` with each span replaced by newlines, so every offset survives.

    Blanking rather than deleting: the line structure is what `_from_value_lines`
    and `_from_prose` read, and closing the gaps would join the line above a
    command to the line below it.
    """
    out = list(text)
    for start, end in spans:
        for position in range(start, min(end, len(out))):
            if out[position] != "\n":
                out[position] = " "
    return "".join(out)


def _from_query_string(
    url: str,
    source: EvidenceSource,
    index: int,
    ref: EvidenceRef,
    excerpt: str | None = None,
    call_id: str = "",
    call_outcome: str = "",
) -> list[Candidate]:
    """Every ``?a=1&b=2`` parameter, as a request field.

    **Half the platform puts its parameters here, not in a body.** Fetch Bill,
    Get Operators, Get Operator Parameters -- every BBPS read is a ``GET`` whose
    ``initiator_id`` lives in the query string. Nothing read it, so on such a
    ticket the partner's own ``initiator_id`` was invisible: the resolver could
    not identify them and the reply asked a partner to send an identifier that
    was sitting in the URL they had already pasted. That is the one failure mode
    this project is most careful about elsewhere.

    Emitted at ``P_STRUCTURED``. It has to outrank the prose scan, which reads
    ``initiator_id=6000030224&phone_operator_code=164&…`` as one ``(\\S+)`` run
    and produced ``initiator_id`` = the entire rest of the query string -- a
    value we would then have told the partner was wrong.
    """
    found: list[Candidate] = []
    query = urllib.parse.urlsplit(url).query if url else ""
    if not query:
        return found
    for name, value in urllib.parse.parse_qsl(query, keep_blank_values=True):
        _emit(
            found, f"body:{name}", value, source, index, P_STRUCTURED, ref, excerpt,
            call_id, call_outcome,
        )
    return found


def _from_raw_http(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> list[Candidate]:
    """A pasted raw request: ``POST /path HTTP/1.1`` followed by headers."""
    found: list[Candidate] = []
    for match in _HTTP_REQUEST_LINE.finditer(text):
        # `POST https://…/mobile/otp: {` -- the colon is the partner's
        # punctuation before the body, not part of the path (rack, 2026-10-06:
        # it made the endpoint unplaceable).
        method, path = match.group(1).upper(), match.group(2).rstrip(":,;")
        excerpt = match.group(0).strip()
        _emit(found, "method", method, source, index, P_STRUCTURED, ref, excerpt)
        # Strip the newline that ends the request line, or the very first
        # "blank line" we see would be that one and header collection would
        # stop before it started.
        tail = text[match.end() :].lstrip("\r\n")
        host = None
        for line in tail.splitlines():
            if not line.strip():
                break
            name, separator, value = line.partition(":")
            if not separator:
                continue
            name, value = name.strip(), value.strip()
            # **The name must be a real header token, or header collection
            # stops here.** In a proxy-log paste the headers are contiguous, so
            # the first line that is not one ends them. Without this guard the
            # bulleted mail shape above walked straight on into
            # `- Response: {"response_status_id": 1, …}` and emitted the
            # *response* as three request headers -- which then appeared in the
            # corrected cURL we hand back, as `--header '- Response: {…'`.
            # A command that cannot run is worse than no command.
            if not _HEADER_NAME.fullmatch(name):
                break
            if name.lower() == "host":
                host = value
            else:
                _emit(found, f"header:{name}", value, source, index, P_STRUCTURED, ref, excerpt)
        if host and path.startswith("/"):
            scheme = "https"
            _emit(found, "url", f"{scheme}://{host}{path}", source, index, P_STRUCTURED, ref,
                  excerpt)
        elif path.startswith("http"):
            _emit(found, "url", path, source, index, P_STRUCTURED, ref, excerpt)
        elif path.startswith("/"):
            # A rooted path with no Host header beside it. Emitted, because the
            # path alone still carries two things worth having: the endpoint,
            # and the `/ekoicici/` prefix that tells staging from production.
            # Dropping it lost both and refused the ticket.
            #
            # It is emitted as an ordinary `url`, which is what keeps the URL
            # rules honest: `NormalizedRequest.parsed_url` returns None without a
            # hostname, so the host, port and version rules stay silent rather
            # than inventing a fault about a host the partner never stated.
            # `URL.NO_HOST` is what asks them for it.
            _emit(found, "url", path, source, index, P_STRUCTURED, ref, excerpt)
        # Whatever URL this line yielded, its query string carries request
        # fields -- for every BBPS GET, all of them.
        found.extend(_from_query_string(path, source, index, ref, excerpt))
    return found


def _from_json(
    text: str,
    source: EvidenceSource,
    index: int,
    ref: EvidenceRef,
    pasted_body: bool = False,
) -> list[Candidate]:
    """Standalone JSON objects: a request body, or a pasted response.

    `pasted_body`: a command in this same text already carries the request's
    body, so a block captioned as documentation is the docs' example, not it.
    """
    found: list[Candidate] = []
    previous_end = 0
    for start, end in find_json_spans(text):
        blob = text[start:end]
        preamble = text[previous_end:start]
        previous_end = end
        decoded = _decode_json(blob)
        if not isinstance(decoded, dict) or not decoded:
            continue
        keys = set(decoded)
        excerpt = blob.strip()[:160]
        if _logged_envelope(decoded):
            found.extend(_from_envelope(decoded, source, index, ref, excerpt))
            continue
        if keys & _RESPONSE_MARKERS and not (keys & _REQUEST_MARKERS):
            if _is_documented_block(preamble):
                # Scoped to responses, as E4 is. A documented *request* example
                # is a different question and narrower evidence to lose.
                continue
            for name, value in decoded.items():
                _emit(found, f"response_body:{name}", value, source, index, P_JSON, ref, excerpt)
        elif keys & _REQUEST_MARKERS:
            if pasted_body and _is_documented_block(preamble):
                # "As per the documentation the request body should be: {…}"
                # under the partner's cURL. Merged field by field, the example's
                # `name` filled the one field their command lacked, and the
                # reply said nothing about it. Only beside a pasted body: alone,
                # a block so captioned may still be their own request.
                continue
            for name, value in decoded.items():
                _emit(found, f"body:{name}", value, source, index, P_JSON, ref, excerpt)
            _emit(found, "raw_body", blob, source, index, P_JSON, ref, excerpt)
        elif {_normalise_header_name(k) for k in keys} & _HEADER_OBJECT_MARKERS:
            # A header map. Only recognised headers are emitted -- an unknown
            # key here is as likely to be a client's own bookkeeping as a header
            # we can judge, and inventing one puts a value in the corrected
            # command that the API never asked for.
            for name, value in decoded.items():
                canonical = _HEADER_OBJECT_NAMES.get(_normalise_header_name(name))
                if canonical:
                    _emit(
                        found, f"header:{canonical}", value, source, index, P_JSON, ref, excerpt
                    )
    return found


#: The keys a partner's own logger puts inside `"request": {…}`.
_ENVELOPE_REQUEST_KEYS = frozenset({"url", "method", "headers", "payload", "body", "params", "data"})
_ENVELOPE_BODY_KEYS = ("payload", "body", "params", "data")
_ENVELOPE_STATUS_KEYS = ("http_code", "status_code", "http_status", "httpStatus", "statusCode")
_ENVELOPE_RESPONSE_KEYS = ("response", "json_body", "response_body")


def _logged_envelope(decoded: dict) -> bool:
    """`{"request": {"url", "headers", "payload"}, "http_code": 204, …}`.

    How a partner's server logs the call it made. None of the three marker sets
    matches the outer object, so the whole block was skipped: on the PAN Fetch
    ticket all three auth headers sat inside it, and the reply said the
    secret-key and its timestamp "were not present in the request you shared".
    """
    request = decoded.get("request")
    return isinstance(request, dict) and bool(set(request) & _ENVELOPE_REQUEST_KEYS)


def _from_envelope(
    decoded: dict, source: EvidenceSource, index: int, ref: EvidenceRef, excerpt: str
) -> list[Candidate]:
    found: list[Candidate] = []
    request = decoded["request"]
    if isinstance(request.get("url"), str):
        _emit(found, "url", request["url"], source, index, P_JSON, ref, excerpt)
    method = str(request.get("method") or "").upper()
    if method in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        _emit(found, "method", method, source, index, P_JSON, ref, excerpt)
    headers = request.get("headers")
    if isinstance(headers, dict):
        for name, value in headers.items():
            canonical = _HEADER_OBJECT_NAMES.get(_normalise_header_name(name))
            if canonical:
                _emit(found, f"header:{canonical}", value, source, index, P_JSON, ref, excerpt)
    for key in _ENVELOPE_BODY_KEYS:
        body = request.get(key)
        if isinstance(body, dict) and body:
            for name, value in body.items():
                _emit(found, f"body:{name}", value, source, index, P_JSON, ref, excerpt)
            _emit(found, "raw_body", json.dumps(body), source, index, P_JSON, ref, excerpt)
            break
    for key in _ENVELOPE_STATUS_KEYS:
        status = decoded.get(key)
        if isinstance(status, int) and 100 <= status <= 599:
            _emit(found, "response_status", status, source, index, P_JSON, ref, excerpt)
            break
    for key in _ENVELOPE_RESPONSE_KEYS:
        response = decoded.get(key)
        if isinstance(response, dict) and response:
            for name, value in response.items():
                _emit(found, f"response_body:{name}", value, source, index, P_JSON, ref, excerpt)
            break
    return found


def _from_console_object(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> list[Candidate]:
    """Object literals a server printed to its own log, which are not JSON.

    Classified by exactly the marker sets :func:`_from_json` uses, so a payload
    dump and a pasted body reach the rules by the same route. Only blocks JSON
    itself could not read are considered, so this can never displace a real one.
    """
    found: list[Candidate] = []
    for start, end in _brace_spans(text):
        blob = text[start:end]
        if _decode_json(blob) is not None:
            continue
        decoded = _loose_object_fields(blob)
        if not decoded:
            continue
        keys = set(decoded)
        excerpt = blob.strip()[:160]
        if keys & _RESPONSE_MARKERS and not (keys & _REQUEST_MARKERS):
            for name, value in decoded.items():
                _emit(found, f"response_body:{name}", value, source, index, P_JSON, ref, excerpt)
        elif keys & _REQUEST_MARKERS:
            for name, value in decoded.items():
                _emit(found, f"body:{name}", value, source, index, P_JSON, ref, excerpt)
        elif {_normalise_header_name(k) for k in keys} & _HEADER_OBJECT_MARKERS:
            for name, value in decoded.items():
                canonical = _HEADER_OBJECT_NAMES.get(_normalise_header_name(name))
                if canonical:
                    _emit(
                        found, f"header:{canonical}", value, source, index, P_JSON, ref, excerpt
                    )
    return found


def _from_prose(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> list[Candidate]:
    """Hand-typed labelled values, wherever they appear.

    Everything found here is at the lowest precision, so a real cURL in the same
    message always wins.
    """
    found: list[Candidate] = []
    foreign_spans: list[tuple[int, int]] = []
    for match in _LABEL_ANYWHERE.finditer(text):
        label = re.sub(r"[ _-]+", "_", match.group("label").strip().lower())
        value = _clean_labelled_value(match.group("value"))
        weak = bool(_WEAK_SEPARATOR.match(match.group("sep")))
        if not value or value.lower() in {"n/a", "na", "none", "null"}:
            continue
        if value.lower() in _NON_ANSWERS:
            continue
        excerpt = text[max(0, match.start() - 20) : match.end() + 20].strip()[:160]

        canonical = _canonical_label(label)
        if (
            canonical == "url"
            and _URL_QUALIFIER.search(
                text[text.rfind("\n", 0, match.start()) + 1 : match.start()]
            )
            and not _is_our_url(value)
        ):
            # "callback URL:", "our webhook URL:" -- the partner's own server,
            # not the request. Taken as the URL it drew CONFIRMED host, version
            # and port faults against a correct call. Its value is kept from the
            # bare-URL scan below too, which takes anything containing "eko" --
            # `https://api.partnerco.com/eko/webhook` included. An address of
            # ours ("our URL: https://staging.eko.in/…") is still the request.
            foreign_spans.append((match.start(), match.end()))
            continue
        if canonical == "url":
            url = _URL_ANYWHERE.search(value)
            if url:
                _emit(found, "url", url.group(0), source, index, P_PROSE, ref, excerpt)
            elif "/" in value or "." in value:
                # A partner naming the endpoint by path alone -- `endpoint:
                # /ekoicici/v3/...` -- is still evidence. A bare word is not:
                # see `_NON_ANSWERS` for why this branch cannot emit something
                # that does not even look like a path or a host.
                _emit(found, "url", value, source, index, P_PROSE, ref, excerpt)
        elif canonical == "method":
            token = value.upper()
            if token in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
                _emit(found, "method", token, source, index, P_PROSE, ref, excerpt)
        elif canonical == "content_type":
            # "Request Content-Type: application/json" in a described request.
            # Without it the Content-Type rule told a partner who had written
            # exactly that line that the header "was not present". A *response*
            # Content-Type is the server's, not theirs.
            if _in_response(text, match.start()):
                continue
            if _MEDIA_TYPE.fullmatch(value):
                _emit(found, "header:content-type", value.lower(), source, index, P_PROSE,
                      ref, excerpt)
        elif canonical == "response_status":
            digits = re.search(r"\b([1-5]\d{2})\b", value)
            if digits:
                _emit(found, "response_status", int(digits.group(1)), source, index, P_PROSE,
                      ref, excerpt)
        else:
            location = _CREDENTIAL_LABELS.get(label)
            if (
                location
                and _SENTENCE_CONTINUES.match(text, match.end())
                and not _looks_like_a_credential_value(value)
            ):
                # "initiator_id - Merchant does not exist in system." is the
                # API's own `invalid_params` message, and the word after the
                # label is the subject of a sentence, not a value. Read as one it
                # went to a partner as "Initiator ID … Provided: Merchant", and a
                # corrected command carrying `"initiator_id": "Merchant"`.
                continue
            if location and not (weak and not _looks_like_a_credential_value(value)):
                where, name = location
                # `&` and `?` end a credential value, and **only** a credential
                # value. A labelled credential inside a query string swallowed
                # the rest of the query --
                # `?initiator_id=9962981729&phone_operator_code=164&…` gave
                # `initiator_id` the whole tail, which `_is_ambiguous` then
                # read as two values in one message and downgraded a CONFIRMED
                # wrong initiator ID to LIKELY.
                #
                # Putting the terminator in the shared pattern was worse: it
                # applies to the `url` labels too, so `API URL: …/bill?a=1&b=2`
                # lost its entire query string -- and all of BBPS is GET with
                # query parameters, so the corrected command we hand back
                # dropped every field the partner sent.
                _emit(
                    found,
                    f"{where}:{name}",
                    value.split("&", 1)[0].split("?", 1)[0],
                    source,
                    index,
                    P_PROSE,
                    ref,
                    excerpt,
                )

    for match in _METHOD_AFTER_HTTP.finditer(text):
        _emit(
            found,
            "method",
            match.group(1).upper(),
            source,
            index,
            P_PROSE,
            ref,
            text[max(0, match.start() - 20) : match.end() + 20].strip(),
        )

    # A bare URL anywhere in the text, as a last resort.
    for match in _URL_ANYWHERE.finditer(text):
        candidate = match.group(0).rstrip(".,;:")
        if _is_documentation_link(candidate):
            continue
        if any(start <= match.start() < end for start, end in foreign_spans):
            continue
        if "eko" in candidate.lower() or "/ekoapi/" in candidate.lower():
            _emit(found, "url", candidate, source, index, P_PROSE, ref, match.group(0)[:160])

    object_spans = _brace_spans(text)
    url_spans = [(m.start(), m.end()) for m in _URL_ANYWHERE.finditer(text)]
    for match in _STATUS_ANYWHERE.finditer(text):
        # A number sitting where a JSON value goes is a field of the body, not
        # the HTTP status. `{"status": 461}` is Eko's own transaction code and
        # reading it as HTTP 461 tells the partner "the API returned HTTP 461",
        # which is false -- the call returned 200 and failed inside the body.
        # Every production transaction code (461, 319, 1297, 346) and most
        # staging ones (302, 303, 342, 347, 463) land in the 100-599 range this
        # pattern accepts, so the misread is the common case, not a corner one.
        # The response-body path already extracts these correctly by name.
        line_start = text.rfind("\n", 0, match.start()) + 1
        if _JSON_VALUE_POSITION.search(text[line_start : match.start()]):
            continue
        # The quote test above only sees a *quoted* key. Node prints
        # `response_type_id: 461,` unquoted, so 461 -- Eko's transaction code --
        # was reported to the partner as "the HTTP 461 you reported" on a call
        # that returned 200. Anything inside a balanced object literal is a
        # field; prose is what sits outside one.
        if any(start < match.start() < end for start, end in object_spans):
            continue
        # Somebody else's key owns this number: `phone_operator_code=164`,
        # `&category=8`. See `_ASSIGNED_VALUE_POSITION` -- a real BBPS reply
        # said "the HTTP 164 you received" about a call that returned 200.
        if _ASSIGNED_VALUE_POSITION.search(text[line_start : match.start()]):
            continue
        # `response_type_id: 461` typed on a bare line, outside any braces. Only
        # for an *unlabelled* match: where the code introduced itself with
        # `Response:` or `Status:` it is group 1, and a status that names itself
        # is a status. See `_SNAKE_KEY_POSITION`.
        if match.group(1) is None and _SNAKE_KEY_POSITION.search(
            text[line_start : match.start()]
        ):
            continue
        # The last octet of an IP address: "kindly white list our ip
        # 103.50.62.201" read as HTTP 201, and 15 IP-whitelisting mails were
        # diagnosed as API tickets on the strength of it (rack, 2026-10-06).
        # A number glued to `<digit>.` in front is part of a dotted number.
        if (
            match.group(1) is None
            and match.start() >= 2
            and text[match.start() - 1] == "."
            and text[match.start() - 2].isdigit()
        ):
            continue
        # Inside a URL: a numeric path segment or a query value. The assignment
        # test catches most of these, and this catches the rest -- a URL ending
        # in `/404` reads as a status to the pattern's `\s*$` lookahead.
        if any(start <= match.start() < end for start, end in url_spans):
            continue
        # A money or quantity word just before an unlabelled number owns it:
        # "an amount of Rs 500." opened a reply with "The API returned HTTP 500"
        # on a call that returned 200. Labelled codes (group 1) name themselves.
        if match.group(1) is None and _QUANTITY_BEFORE.search(
            text[line_start : match.start()]
        ):
            continue
        code = match.group(1) or match.group(2)
        _emit(found, "response_status", int(code), source, index, P_PROSE, ref,
              text[max(0, match.start() - 40) : match.end() + 40].strip())
    return found


#: Hosts that serve documentation, never API traffic. A partner writing "the
#: docs are at https://developers.eko.in/docs/pan-advanced" contains "eko", so
#: the last-resort bare-URL branch took it as their request URL -- and because
#: the per-field order prefers the message body over an attachment before it
#: considers precision, that prose link outranked a structured cURL sitting in
#: an attached screenshot. The URL rules then reported the documentation host
#: as a wrong host. No request is ever sent to these.
#: Defined in `curl_parser` so the command parser can refuse one too -- a
#: documentation link opening a `postman` line was a structured-evidence URL
#: beating a real cURL in the same body.
_is_documentation_link = is_documentation_link


#: A gateway error page, verbatim. `ACCESS.IP_WHITELIST` reads
#: `response.raw_body` to tell a *network* refusal from a credential one -- and
#: nothing ever populated it on the live path, so the rule was reachable only
#: from a hand-built golden case. Production accounts carry 3scale Referrer
#: Filters, and a refused IP is the eighth largest cluster in the support
#: corpus, so the rule was dead for exactly the tickets it was written for.
#:
#: Narrow on purpose. An HTML document pasted into a support mail is a page the
#: gateway returned; the request is never HTML. The rule then still requires a
#: 403 *and* no parsed API body before it says anything, so this only has to
#: find the text, not judge it.
_HTML_PAGE = re.compile(
    # A closed document first. Failing that, an unterminated fragment -- routine
    # once a mail client has mangled a pasted page -- but **bounded at a blank
    # line**. Unbounded under DOTALL it ran to the end of the message and
    # swallowed whatever came next: on a mail whose HTML fragment was followed
    # by the partner's own cURL, `response.raw_body` came back holding that
    # command *and its developer_key*. Two harms in one: a request-side
    # credential living on the response object, and `_GATEWAY_REFUSAL` matching
    # `<html` inside the blob so any 403 ticket with a stray tag was told its
    # IP was not allowlisted.
    r"(<!DOCTYPE\s+html\b.*?</html\s*>|<html\b.*?</html\s*>"
    r"|<!DOCTYPE\s+html\b[^\n]*(?:\n[^\n]+)*|<html\b[^\n]*(?:\n[^\n]+)*)",
    re.IGNORECASE | re.DOTALL,
)

#: A line that is nothing but ``Forbidden`` -- what a bare gateway refusal looks
#: like once a mail client has stripped the page around it.
_BARE_FORBIDDEN = re.compile(r"^[ \t]*forbidden[ \t]*$", re.IGNORECASE | re.MULTILINE)


def _from_gateway_page(
    text: str, source: EvidenceSource, index: int, ref: EvidenceRef
) -> list[Candidate]:
    found: list[Candidate] = []
    match = _HTML_PAGE.search(text)
    if match:
        page = match.group(1).strip()
        _emit(found, "raw_response_body", page, source, index, P_STRUCTURED, ref, page[:160])
        return found
    bare = _BARE_FORBIDDEN.search(text)
    if bare:
        _emit(
            found, "raw_response_body", bare.group(0).strip(), source, index, P_PROSE, ref,
            text[max(0, bare.start() - 40) : bare.end() + 40].strip(),
        )
    return found


def _canonical_label(label: str) -> str | None:
    for canonical, variants in _PROSE_LABELS.items():
        if label in variants:
            return canonical
    return None
