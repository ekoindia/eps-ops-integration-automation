"""Identify which documented endpoint a screenshot is about, when the URL cannot.

A partner working in an API console screenshots the whole page. That page shows
the **base** URL in one panel (``UAT Base URL https://staging.eko.in/ekoapi/v3``)
and names the endpoint in another -- as a heading, never as a path. So the only
URL we extract carries no endpoint at all: every endpoint-dependent check
reports "unconfirmed", and a service advisory keyed on the endpoint path never
fires. That is exactly how a ticket about a known-broken staging endpoint came
back as seven "field missing" corrections and a cURL to an empty path.

A second shape arrives without a screenshot at all: the partner reports a
failure by pasting the **response** and never the request. There is no URL, no
slug, and their prose names the call the way they say it out loud ("the Pay Bill
call") rather than the way the documentation titles it ("Pay BBPS Bill"), so
name, summary and slug all score zero. The response code they pasted is then
the only identifying thing in the mail -- and `responseTypes` is endpoint-scoped,
so for 29 of the bundle's 35 documented ids it names the endpoint outright.

Identification is on documentation text only -- no model, no clock, no network --
and reads four independent signals:

* the endpoint **slug**, the last segment of its documentation URL
  (``activate-aeps-fingpay``). The strongest of the three and the cheapest: all
  101 slugs are distinct, a slug is not English so it cannot appear by
  coincidence, and a partner who is stuck on one endpoint puts it in the
  subject line -- which is exactly where a UAT ticket on this endpoint carried
  it while the body named no path at all, leaving the endpoint unresolved and
  every endpoint-scoped check silent;
* the endpoint **name**, which OCR reproduces reliably but which on its own is
  *not* discriminating. A console screenshot also captures the navigation
  sidebar, so three documented endpoint names appeared verbatim in the very
  screenshot that prompted this module;
* the endpoint **summary**, which is long and distinctive, and is therefore the
  signal that actually decides. It is scored word by word rather than matched as
  a substring, because OCR does mangle a word or two -- "financier info" came
  back as "financial info" in that same screenshot, which is enough to defeat
  any exact match;
* a documented **response code**, labelled as one. Read only where exactly one
  endpoint documents that id, and never from a bare integer. The BBPS ticket
  this was built for pasted ``response_type_id: 208``, which the bundle
  documents on ``bbps-pay-bill`` and nowhere else.

An identification is returned only when one endpoint leads the field by a clear
margin. Two plausible candidates mean we do not know, and ``UNCONFIRMED`` is the
honest answer -- the rules already report that well, and guessing an endpoint
would attach a real advisory, or a real correction, to the wrong API.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from app.apidocs.models import EndpointSpec

#: A name hit is worth one unit; a summary hit up to two. The margin required
#: between the best candidate and the runner-up is one full unit, which is what
#: makes the sidebar case resolve correctly rather than by luck: three names
#: matched and nothing else scores anything, so nobody leads.
_WEIGHT_NAME = 1.0
_WEIGHT_SUMMARY = 2.0
#: A slug carries the full margin on its own, and nothing else here does. It is
#: an identifier rather than prose: unique across the bundle, and a partner
#: writes it only by copying it out of the documentation URL for the endpoint
#: they are asking about.
_WEIGHT_SLUG = 2.0
#: A documented ``response_type_id`` carries the full margin for the same
#: reason, and on a stronger claim than the slug: the slug is a string the
#: partner copied out of our documentation, while this number is what our own
#: API *sent back* to them, and the bundle records per endpoint which ids it
#: documents. 29 of the bundle's 35 documented ids belong to exactly one
#: endpoint, and only those are read -- see `_matched_response_codes`.
#:
#: The case it exists for: a partner reports a failure by pasting the response
#: and never the request. There is no URL to resolve, no slug, and their prose
#: names the endpoint the way they say it out loud ("the Pay Bill call") rather
#: than the way the documentation titles it ("Pay BBPS Bill"), so name, summary
#: and slug all score zero and the endpoint goes unidentified -- which silences
#: `RESPONSE.TRANSACTION_STATUS` and `SEQUENCE.PREREQUISITE_NOT_MET`, the two
#: rules that read a response and are the only ones with anything to say about
#: such a ticket. The bundle knew that `208` is Pay BBPS Bill's "amount does not
#: match the bill"; nothing asked it.
_WEIGHT_RESPONSE_CODE = 2.0
_REQUIRED_MARGIN = 1.0

#: ...but never a one-word slug. `cin` and `ip` are the two, and both are
#: ordinary words in a support mail. Same threshold as a name, same reason.
_MIN_SLUG_WORDS = 2

#: A summary counts as seen only when most of its distinctive words are present.
#: Below this, an overlap is generic vocabulary two API descriptions happen to
#: share ("verify", "request", "customer"), not the page we are looking at.
_MIN_SUMMARY_OVERLAP = 0.6
#: ...and only when there are enough distinctive words for the ratio to mean
#: anything. Three words out of four is 0.75 and still proves nothing.
_MIN_SUMMARY_WORDS = 5

#: A single-word endpoint name is never matched on its own -- "Recharge" or
#: "Payment" appears in half the pages a partner might screenshot.
_MIN_NAME_WORDS = 2

_WORD = re.compile(r"[a-z0-9]+")

#: ``response_type_id: 208`` -- the API's own field, named. Nothing else in a
#: support mail is called this, so a number under this label is a transaction
#: code and not an HTTP one.
#:
#: **A bare integer is never read, under either pattern.** This signal carries
#: the full margin, and `208` is an amount, a count, a port and a line number
#: far more often than it is a response type. It fires only where the partner
#: labelled the number as the API's own -- which is how the API returns it, and
#: therefore how they paste it.
_RESPONSE_CODE_NAMED = re.compile(
    r"\b(?:response[_\s-]?type[_\s-]?id|response[_\s-]?status[_\s-]?id)\b"
    r"[\"']?\s*[:=]\s*[\"']?\s*(\d{2,5})\b",
    re.IGNORECASE,
)

#: ``status: 208`` -- the same number under a label that an HTTP status wears
#: just as often. Read, because partners do write it this way (the BWSSB ticket
#: wrote both), but filtered through `_HTTP_STATUS_CODES`.
_RESPONSE_CODE_BARE = re.compile(
    r"\b(?:status[_\s-]?code|status)\b"
    r"[\"']?\s*[:=]\s*[\"']?\s*(\d{2,5})\b",
    re.IGNORECASE,
)

#: Not read when the label was only ``status``. Mistaking `404` for a documented
#: id would identify an endpoint from the partner's own web server rather than
#: from our API.
#:
#: **Applied to the bare label only, and that distinction is load-bearing.**
#: `308` is HTTP "Permanent Redirect" *and* `dmt-get-sender`'s documented
#: "Sender not found" -- the case this module's own docstring cites. Filtering
#: it everywhere would have suppressed the signal on one of the commonest DMT
#: tickets there is. Under `response_type_id` there is no ambiguity to resolve,
#: so no filter applies.
_HTTP_STATUS_CODES = frozenset(
    {
        200, 201, 202, 203, 204, 206, 301, 302, 303, 304, 307, 308,
        400, 401, 402, 403, 404, 405, 406, 408, 409, 410, 415, 422, 429,
        500, 501, 502, 503, 504,
    }
)

#: Deliberately short. This is not English stopword removal -- it removes the
#: words that carry no identifying weight in an API description, so that overlap
#: measures the distinctive vocabulary ("vahan", "chassis") rather than the
#: filler every summary shares.
_FILLER = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in",
        "into", "is", "it", "its", "of", "on", "or", "that", "the", "their",
        "them", "then", "this", "to", "via", "was", "were", "when", "which",
        "with", "you", "your",
        # Words true of nearly every endpoint in the bundle.
        "api", "call", "data", "details", "eko", "endpoint", "request",
        "response", "return", "returns", "send", "sent", "service", "using",
    }
)


#: Identification bases strong enough to act on. A `slug` is a string the
#: partner can only have copied from a documentation URL; a documented response
#: code is a number our own API returned; a `path` is the endpoint itself.
#: `summary` and `name` are prose overlap and are deliberately absent.
#:
#: Here rather than in `pipeline/question.py`, where it was born, because the
#: diagnosis path needs it too (H8) and `app/diagnosis/` may not import the
#: pipeline.
NAMED_OUTRIGHT = frozenset({"slug", "response code", "path"})

@dataclass(frozen=True, slots=True)
class Identification:
    """One endpoint, identified from prose or a screenshot rather than a URL."""

    spec: EndpointSpec
    #: Which signal carried it: ``"response code"`` (strongest -- a number our
    #: own API returned, documented by this endpoint alone), ``"slug"`` (an
    #: identifier they can only have copied from the docs URL), ``"summary"``
    #: (strong) or ``"name"``.
    basis: str
    #: Text the partner actually sent, for the evidence trail. The reply cites
    #: evidence, so an identification with no excerpt would be unciteable.
    excerpt: str
    score: float

    @property
    def path(self) -> str:
        return self.spec.path


def identify(
    endpoints: tuple[EndpointSpec, ...] | list[EndpointSpec], text: str
) -> Identification | None:
    """The one documented endpoint this text is about, or None.

    Returns None whenever two endpoints are similarly plausible. Callers treat
    that as "no endpoint identified", which is the state they already handle.
    """
    if not text:
        return None
    words = _words(text)
    if not words:
        return None
    haystack = " ".join(words)
    slugs = _matched_slugs(endpoints, text)
    response_codes = _matched_response_codes(endpoints, text)

    scored: list[Identification] = []
    for spec in endpoints:
        score = 0.0
        basis = ""
        excerpt = ""

        name_words = _words(spec.name)
        if len(name_words) >= _MIN_NAME_WORDS and _contains(haystack, name_words):
            score += _WEIGHT_NAME
            basis = "name"
            excerpt = _excerpt(text, spec.name)

        overlap = _summary_overlap(spec.summary, set(words))
        if overlap is not None:
            score += _WEIGHT_SUMMARY * overlap
            basis = "summary"
            excerpt = excerpt or _excerpt(text, spec.summary)

        # Last two, so `basis` names the **strongest** signal that fired rather
        # than the one that happened to be scored last. A reply cites the
        # excerpt this chooses, and "they wrote the slug" is a better answer to
        # "why this endpoint?" than a summary that half-overlapped.
        if spec.slug and spec.slug in slugs:
            score += _WEIGHT_SLUG
            basis = "slug"
            excerpt = _excerpt(text, spec.slug)

        # ...and the response code last of all, on the same weight as the slug
        # but a better answer than it: a slug is a string the partner copied out
        # of our documentation, while this is a number our own API sent them,
        # and only this endpoint documents it. Where both fired, that is the one
        # worth citing back.
        matched_code = next(
            (rt.id for rt in spec.response_types if rt.id in response_codes), None
        )
        if matched_code is not None:
            score += _WEIGHT_RESPONSE_CODE
            basis = "response code"
            excerpt = _response_code_excerpt(text, matched_code) or excerpt

        if score > 0:
            scored.append(Identification(spec, basis, excerpt, score))

    if not scored:
        return None
    scored.sort(key=lambda i: (-i.score, i.spec.path, i.spec.method))
    best = scored[0]
    # Distinct *endpoints*, not specs: the same path documented for two methods
    # is one identification, and must not look like a tie with itself.
    rival = next((i for i in scored[1:] if i.spec.path != best.spec.path), None)
    if rival is not None and best.score - rival.score < _REQUIRED_MARGIN:
        return None
    return best


def _matched_response_codes(
    endpoints: tuple[EndpointSpec, ...] | list[EndpointSpec], text: str
) -> frozenset[int]:
    """Documented response ids in this text that name exactly one endpoint.

    Two conditions, and the identification is worthless without either.

    **Labelled as a response code.** See `_RESPONSE_CODE_NAMED`. A bare number
    is never read.

    **Documented by one endpoint only.** `responseTypes` is endpoint-scoped, and
    six of the bundle's ids are documented by two endpoints apiece -- `309` by
    both `dmt-get-sender` and `dmt-onboard-sender`, `1464` by the two AePS
    FingPay calls. For those the code says which *pair* the partner is in and
    not which call, so it says nothing here and is dropped. Dropping is cheaper
    than scoring both: the margin check would refuse them anyway, but only if
    nothing else broke the tie, and a half-matched summary elsewhere in a long
    thread is exactly the sort of thing that would.

    Note this is uniqueness across the loaded registry, which a Guide snapshot
    can extend. That is the right scope: an id documented once in the bundle and
    again by a Guide endpoint is ambiguous in the registry we are actually
    resolving against, whatever the bundle alone would have said.
    """
    wanted: set[int] = set()
    for match in _RESPONSE_CODE_NAMED.finditer(text):
        wanted.add(int(match.group(1)))
    for match in _RESPONSE_CODE_BARE.finditer(text):
        code = int(match.group(1))
        if code not in _HTTP_STATUS_CODES:
            wanted.add(code)
    if not wanted:
        return frozenset()

    # Ownership counts the error scenarios too, not only `responseTypes`. `308`
    # is a response type on `dmt-get-sender` alone, and an *error scenario* on
    # `ppi-levin-get-sender` and `ppi-digikhata-get-sender` -- so a PPI partner
    # pasting their 308 was pinned to the DMT call, "response code" as the
    # basis, as if the code had named it outright. (`300` is the same shape on
    # the two onboard-sender calls.) A code another endpoint documents
    # returning in any form says which *family* the partner is in, not which
    # call; counting more owners can only drop an identification, never add one.
    owners: dict[int, set[str]] = {}
    for spec in endpoints:
        codes = {response_type.id for response_type in spec.response_types}
        for scenario in spec.error_scenarios:
            codes.update(
                code
                for code in (scenario.response_type_id, scenario.body_status)
                if code is not None
            )
        for code in codes & wanted:
            owners.setdefault(code, set()).add(spec.path)
    return frozenset(code for code, paths in owners.items() if len(paths) == 1)


def _response_code_excerpt(text: str, code: int) -> str:
    """The partner's own line carrying ``code``, for the evidence trail.

    Located by re-running the same two patterns per line rather than by
    searching for the number, so the excerpt is a line where the code was
    *labelled* -- the only place it counted -- and never a line that happens to
    contain 208 as an amount.
    """
    for line in text.splitlines():
        for pattern in (_RESPONSE_CODE_NAMED, _RESPONSE_CODE_BARE):
            if any(int(m.group(1)) == code for m in pattern.finditer(line)):
                return line.strip()[:160]
    return ""


def _matched_slugs(
    endpoints: tuple[EndpointSpec, ...] | list[EndpointSpec], text: str
) -> frozenset[str]:
    """The slugs written *as slugs* in this text.

    **Matched on the raw text with its separators intact, not on the normalised
    word stream** -- and that is the whole strength of the signal. A slug is an
    identifier a partner can only have copied out of a documentation URL; the
    same words with spaces between them are just English. Read off the word
    stream, ``voter-id`` matched "the Voter ID Verification call" and
    ``send-otp`` would match "we send OTP to the sender" -- ordinary prose about
    a possibly different endpoint, scoring the full margin and outranking the
    name of the endpoint the mail is actually about.

    ``-`` and ``_`` are interchangeable, because a partner writing the slug into
    a sentence sometimes types the underscored form.

    The boundaries reject an adjacent alphanumeric, hyphen or underscore, which
    is also what settles the six slugs that contain another one:
    ``aadhaar-ppi-levin-verify-otp`` no longer offers a match for
    ``ppi-levin-verify-otp``, and ``bank-account-verification`` does not match
    inside ``bulk-bank-account-verification``. Without that, two endpoints score
    identically, the margin check finds no leader, and a partner who named their
    endpoint exactly gets no identification at all.
    """
    return frozenset(
        spec.slug
        for spec in endpoints
        if spec.slug
        and len(_words(spec.slug)) >= _MIN_SLUG_WORDS
        and _slug_pattern(spec.slug).search(text)
    )


@lru_cache(maxsize=512)
def _slug_pattern(slug: str) -> re.Pattern[str]:
    """``activate-aeps-fingpay`` as a pattern, tolerating ``_`` for ``-``."""
    body = "[-_]".join(re.escape(part) for part in _words(slug))
    return re.compile(rf"(?<![0-9A-Za-z_-]){body}(?![0-9A-Za-z_-])", re.IGNORECASE)


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _contains(haystack: str, needle_words: list[str]) -> bool:
    """Whether these words appear contiguously in the normalised text.

    Matching on the normalised word stream, not the raw string, is what lets
    ``Vehicle & RC Verification`` match however the console rendered the
    ampersand and however OCR spaced it.
    """
    return f" {' '.join(needle_words)} " in f" {haystack} "


def _summary_overlap(summary: str, present: set[str]) -> float | None:
    """Fraction of the summary's distinctive words present, or None if too few
    to judge or too small a fraction to believe."""
    distinctive = {w for w in _words(summary) if len(w) >= 4 and w not in _FILLER}
    if len(distinctive) < _MIN_SUMMARY_WORDS:
        return None
    overlap = len(distinctive & present) / len(distinctive)
    return overlap if overlap >= _MIN_SUMMARY_OVERLAP else None


def _excerpt(text: str, matched: str) -> str:
    """The partner's own line that carried the match, for the evidence ref.

    Located on the normalised stream and then reported from the raw text, so the
    excerpt reads as what they sent rather than as our lowercased version of it.
    """
    head = " ".join(_words(matched)[:4])
    if not head:
        return ""
    for line in text.splitlines():
        if _contains(" ".join(_words(line)), head.split()):
            return line.strip()[:160]
    return matched.strip()[:160]
