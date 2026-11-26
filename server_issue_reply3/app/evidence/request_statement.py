"""The request the partner *describes*, when they name its parts without values.

A sibling of `environment_statement.py` and `credential_statement.py`: prose
carrying a fact no parser of a pasted request can see. Here the fact is which
headers and body fields the request sent, stated as a list of **names**:

    - Body fields: initiator_id, gstin, business_name, source, client_ref_id
    - Authentication headers: developer_key, secret-key, secret-key-timestamp

**Why this has to exist.** A careful production partner describes their call
and deliberately withholds every value -- "No API keys, authenticator key,
generated signature, GSTIN/PAN ... are included in this message". With no value
to extract, every rule saw an empty request, and the reply on the live GSTIN
ticket (thread ``1a07bbc4345e8b23``, 2026-09-08) told the partner that the body
"was not visible", that the four credentials "were not present in the request
you shared" and asked them to *send them*. Their own mail had listed every one.
They wrote back twice to say so.

**What a declared name is, and is not.** It is the partner's statement that the
request carries the field. It is never a value: nothing here reaches
``headers`` or ``body``, so no credential rule can judge a declared field
VALID, and no corrected command can reprint one. The rules read it for one
thing only -- to stop calling a field *absent* that the partner said they sent.

Narrow on purpose, like its siblings:

* **a list line, anchored at the start.** A label (``Body fields``, ``Headers``,
  ``Authentication headers``) then a colon then the names. Mid-sentence mentions
  are not read: "we tried without the headers: it failed" is ordinary English;
* **every item must be a bare identifier.** ``Body: {"initiator_id": ...}`` is a
  pasted body and the extractor reads it properly; a list with a sentence in it
  is not a list. One non-identifier rejects the whole line rather than keeping
  the parts that happen to parse;
* **"response" is not a request.** ``Response headers: Server: Eko`` is the
  most natural line in the same mail, which is why the label is anchored at the
  line start rather than searched for.

The text this reads is the partner's own, quoted chains stripped: our replies
quote the endpoint's field list back at them ("Please use: initiator_id, gstin,
business_name"), and reading that would let a list *we* wrote declare a request
they never described.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: ``- **Body fields:** a, b`` / ``Request body parameters: a, b``. Bullets and
#: markdown bold are tolerated around the label, nothing else precedes it.
_LINE = re.compile(
    r"^[ \t]*(?:[-*•●]+[ \t]*)?\**[ \t]*"
    r"(?P<label>"
    r"(?P<body>(?:request[ \t]+)?(?:body|payload)"
    r"(?:[ \t]+(?:fields?|param(?:eter)?s?|keys))?)"
    r"|(?P<headers>(?:request[ \t]+|authentication[ \t]+|auth[ \t]+)?headers?)"
    r")"
    r"(?:[ \t]+(?:sent|used|included|passed))?"
    r"[ \t]*\**[ \t]*:[ \t]*\**[ \t]*(?P<items>.+?)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)

#: A field or header name as partners write it: `initiator_id`, `secret-key`.
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,40}$")

#: Items that say "nothing" or "see elsewhere". A line carrying one of these is
#: not a description of what was sent, so the whole line is discarded.
_NOT_A_NAME = frozenset(
    {"none", "nil", "na", "null", "empty", "same", "above", "below", "attached", "nothing"}
)

#: Words that name a body *format* or a header *policy*, not a field or header:
#: "Body: JSON", "Request body: form-data", "Headers: default". Each is a bare
#: identifier, so without this list "Body: JSON" declared a one-field body and
#: every required field was reported missing from a list the partner never gave.
#: Like `_NOT_A_NAME`, one of these rejects the whole line.
_FORMAT_WORDS = frozenset(
    {
        "json", "raw", "xml", "text", "plain", "binary", "graphql",
        "form", "formdata", "form-data", "form_data", "multipart",
        "urlencoded", "x-www-form-urlencoded", "application",
        "default", "defaults", "standard", "all", "required", "mandatory",
        "documented", "usual", "normal",
    }
)

_SPLIT = re.compile(r"\s*(?:,|;|\band\b|&)\s*", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DeclaredRequest:
    """The header and body names the partner said their request carried."""

    headers: tuple[str, ...] = ()
    body: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.headers or self.body)


def declared_request(text: str) -> DeclaredRequest:
    """Every header and body name ``text`` declares, in first-seen order."""
    if not text:
        return DeclaredRequest()
    headers: list[str] = []
    body: list[str] = []
    for match in _LINE.finditer(text):
        names = _names(match.group("items"))
        if not names:
            continue
        target = body if match.group("body") else headers
        for name in names:
            if name not in target:
                target.append(name)
    return DeclaredRequest(tuple(headers), tuple(body))


def _names(items: str) -> tuple[str, ...]:
    """The names in one list, or ``()`` when it is not purely a list of names."""
    cleaned = items.strip().rstrip(".")
    parts = [p.strip().strip("`'\"*").strip() for p in _SPLIT.split(cleaned)]
    parts = [p for p in parts if p]
    if not parts:
        return ()
    for part in parts:
        lowered = part.lower()
        if not _NAME.fullmatch(part) or lowered in _NOT_A_NAME or lowered in _FORMAT_WORDS:
            return ()
    return tuple(parts)
