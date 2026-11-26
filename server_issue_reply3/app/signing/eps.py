"""Recompute the EPS ``secret-key`` from an access key and a timestamp.

The published specification (https://eps.eko.in/docs/how-auth-works, mirrored in
the documentation bundle's ``auth`` topic) states four steps:

1. base64-encode the access key;
2. take the current time in milliseconds, as a string;
3. HMAC-SHA256 that timestamp string, keyed by the base64-encoded access key;
4. base64-encode the digest -- that is the ``secret-key``.

Written from that document and checked against **its own published test vector**
before anything was built on top of it, because a signing algorithm reproduced
from memory is the one mistake that would make every authentication verdict in
production confidently wrong::

    access_key="test-access-key-123", timestamp="1700000000000"
      -> "88lqTf9ew69XbVbeczjxVL8/B4vibfp1MvTi1mIj2Xo="

``tests/unit/test_signing.py`` asserts exactly that, byte for byte.

Two properties this module deliberately has:

* **no clock.** The timestamp is always supplied by the caller -- in diagnosis it
  is the one the *partner* sent, never ours. Reading a clock here would make the
  same request produce different verdicts on different days;
* **no comparison.** :func:`matches` exists so that the one place a signature is
  compared uses :func:`hmac.compare_digest`, but the module never decides what a
  mismatch *means*. That is a rule's job.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
from datetime import UTC, datetime, timedelta, timezone

#: A ``secret-key-timestamp`` is milliseconds since the epoch, as a string. Ten
#: digits (seconds) through sixteen (microseconds) are all accepted *shape*
#: checks -- whether the unit is right is a separate finding, not a parse error.
TIMESTAMP_SHAPE = re.compile(r"\A\d{10,16}\Z")


#: A millisecond epoch has been thirteen digits since 2001 and stays thirteen
#: until 2286, so for any timestamp a partner could plausibly send, "thirteen
#: digits" and "milliseconds" are the same statement.
MILLISECOND_DIGITS = 13

#: How long a ``secret-key-timestamp`` -- and the ``secret-key`` signed from it --
#: is accepted by the platform: two minutes. A business rule, not documentation:
#: the bundle says only "must match server time". Stated by the backend team
#: through the owner on 2026-10-08 and registered in `config/business_rules.json`.
SIGNATURE_VALIDITY_MS = 120_000

#: An HTTP ``Date`` header is truncated to whole seconds, so a request answered
#: 120.9 s after its timestamp shows a ``Date`` at most 120 s on. One second of
#: slack keeps that rounding from ever reading as an expiry.
DATE_HEADER_SLACK_MS = 1_000

#: India Standard Time, fixed. A plain offset rather than ``zoneinfo``: IST has
#: no daylight saving, and a fixed offset needs no tz database on the box.
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def timestamp_unit(value: str | None) -> str | None:
    """Name the unit a digit-shaped timestamp is actually in.

    ``"milliseconds"``, ``"seconds"``, ``"microseconds"``, or ``None`` when the
    value is not digit-shaped at all. Length is the whole test: the ranges do
    not overlap for any date this decade, and reading a clock to decide would
    make the same request diagnose differently tomorrow.

    Separate from :func:`is_timestamp_shaped` because these are two different
    answers to a partner. "That is not a timestamp" sends them to look at their
    code; "that is a timestamp in seconds" is the fix itself.
    """
    if not is_timestamp_shaped(value):
        return None
    assert value is not None  # is_timestamp_shaped rejected None
    digits = len(value.strip())
    if digits == MILLISECOND_DIGITS:
        return "milliseconds"
    if digits <= 11:
        return "seconds"
    if digits >= 16:
        return "microseconds"
    # 12, 14 and 15 digits are not a unit anybody's clock produces. Naming one
    # would be a guess, and a guess in a reply is worse than "not milliseconds".
    return "unknown"


def is_timestamp_shaped(value: str | None) -> bool:
    """Whether ``value`` could be a millisecond epoch timestamp at all.

    Used to tell "you sent no usable timestamp, so we could not check your
    signature" apart from "your signature does not match" -- two different
    answers to a partner, and conflating them sends the wrong one.
    """
    if value is None:
        return False
    return bool(TIMESTAMP_SHAPE.fullmatch(value.strip()))


def compute_secret_key(access_key: str, timestamp: str) -> str:
    """The ``secret-key`` for this access key and this timestamp.

    ``timestamp`` is signed exactly as given -- not re-parsed, not normalised,
    not zero-padded. The partner's own header value is the message, so any
    transformation here would compute a signature for a request nobody sent.
    """
    encoded_key = base64.b64encode(access_key.encode("utf-8"))
    digest = hmac.new(encoded_key, timestamp.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def matches(provided: str | None, access_key: str, timestamp: str) -> bool:
    """Whether ``provided`` is the correct signature, compared in constant time."""
    if not provided:
        return False
    # Bytes, not str: `compare_digest` raises on a non-ASCII str, and a signature
    # typed with an ellipsis (`12ePTZ…`) is exactly what a masked paste carries.
    return hmac.compare_digest(
        provided.strip().encode("utf-8"),
        compute_secret_key(access_key, timestamp).encode("utf-8"),
    )


def looks_like_access_key(value: str | None, access_key: str) -> bool:
    """Whether the partner pasted their raw access key where a signature belongs.

    A real, observed failure rather than a hypothetical one: a partner read
    "Authenticator Key" on the credential mail and sent it as ``secret-key``
    instead of signing with it. It is worth its own check because the useful
    reply -- "that value is the input to the signature, not the signature" --
    is nothing like "your signature does not match".

    Both the raw key and its base64 form count: step 1 of the specification is
    "base64-encode the access key", so someone who stopped after step 1 makes
    the same mistake one step further along.
    """
    if not value or not access_key:
        return False
    # Bytes for the same reason as `matches`: a masked `…` raised `TypeError`.
    candidate = value.strip().encode("utf-8")
    if hmac.compare_digest(candidate, access_key.encode("utf-8")):
        return True
    return hmac.compare_digest(candidate, base64.b64encode(access_key.encode("utf-8")))


def is_base64(value: str | None) -> bool:
    """Whether ``value`` decodes as base64 -- the shape a signature always has.

    A ``secret-key`` that is not even base64 (a hex string, a UUID, a raw key)
    cannot be a signature of anything, and saying so is more useful than
    reporting a mismatch against a value we computed.
    """
    if not value:
        return False
    candidate = value.strip()
    try:
        base64.b64decode(candidate, validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def describe_epoch_ms(value: int) -> str:
    """A millisecond epoch as a person reads it: IST first, then GMT.

    ``describe_epoch_ms(1791442263180)`` -> ``"08 Oct 2026, 12:21:03 IST (06:51:03 GMT)"``.
    What a reader would otherwise paste into an epoch converter by hand. Pure:
    it formats the value it is given and never reads a clock.
    """
    instant = datetime.fromtimestamp(value / 1000, tz=UTC)
    local = instant.astimezone(IST)
    return f"{local:%d %b %Y, %H:%M:%S} IST ({instant:%H:%M:%S} GMT)"


def describe_gap_ms(value: int) -> str:
    """A duration in words a partner can read: ``"3 min 12 s"``, ``"45 s"``, ``"2 h 5 min"``.

    Past a day it is ``"178 days 4 h"``: a timestamp reused for months read as
    ``"4276 h 12 min"``, which nobody can picture.
    """
    seconds = abs(value) // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} day{'' if days == 1 else 's'} {hours} h"
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {seconds} s"
    return f"{seconds} s"
