"""Secret handling: a value that cannot leak through a string conversion.

A secret must fail *closed*. Two rules learned the hard way and encoded here:

* never anchor a secret pattern with ``\\b`` -- ``_`` is a word character, so a
  ``\\b``-anchored pattern silently skips a key that abuts an underscore;
* scan bytes as ``latin-1``, never ``errors="ignore"``, so no byte is dropped
  and no secret slips through a decoding hole.
"""

from __future__ import annotations

import hmac
import logging
import re
from typing import Final

MASK: Final = "***"
_REGISTRY: list[str] = []

#: A subset of ``_REGISTRY``: values that are never a partner-facing answer
#: under *any* configuration. Kept separate because the staging credentials are
#: registered too, and those a confirmed-staging draft is deliberately allowed
#: to state (``ALLOW_STAGING_SECRET_SHARING``). Blanket-forbidding everything
#: registered would silently disable the whole staging reply path.
_NEVER_DISCLOSE: list[str] = []


def constant_time_equal(left: str, right: str) -> bool:
    """`hmac.compare_digest` over UTF-8 bytes.

    On two ``str`` it raises `TypeError` for any non-ASCII character, and a
    partner who masks a key by hand types one -- ``7d3f9a…b21c``. That crashed
    `build_context`, so the thread failed on every run and the partner got no
    reply at all; on staging it surfaced as `ENGINE.RULE_ERROR` and the reply was
    withheld. Bytes compare any value, and unequal is the right answer for these.
    """
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


class Secret:
    """A string that renders as ``***`` through every ordinary conversion.

    Reading the real value requires :meth:`reveal`, which makes every
    intentional use greppable in review.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def matches(self, provided: str | None) -> bool:
        if provided is None:
            return False
        return constant_time_equal(self._value, provided)

    @property
    def is_empty(self) -> bool:
        return not self._value

    def __str__(self) -> str:
        return MASK

    def __repr__(self) -> str:
        return f"Secret({MASK})"

    def __format__(self, spec: str) -> str:
        return MASK

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Secret):
            return constant_time_equal(self._value, other._value)
        return NotImplemented

    def __hash__(self) -> int:
        return hash(("Secret", self._value))

    def masked_hint(self, *, lead: int = 4, tail: int = 5) -> str:
        """A partner-facing hint: enough to self-check, not enough to use.

        ``becbbce1a2b3c4d5e6f708192a3b4c40567`` renders as ``becb…40567``. The
        owner's decision for production, where the correct value may never be
        stated outright: naming the field alone costs a round trip when the
        partner cannot find their onboarding mail, and a partner comparing four
        leading and five trailing characters can tell in seconds whether the key
        they are sending is the one they were issued.

        **Fails closed on a short value.** Anything not comfortably longer than
        what would be revealed renders as ``***`` -- a "hint" that discloses most
        of a short credential is not a hint, and this method must never be the
        reason a value leaves the system. A Developer Key is 32 hex characters,
        so the real case is never near the boundary.
        """
        if not self._value:
            return MASK
        # Twice the revealed length, so at least as much stays hidden as shown.
        if len(self._value) < 2 * (lead + tail):
            return MASK
        return f"{self._value[:lead]}…{self._value[-tail:]}"


def register_secret(value: str | Secret | None) -> None:
    """Register a value to be masked anywhere it appears in a log record."""
    raw = value.reveal() if isinstance(value, Secret) else value
    if raw and len(raw) >= 8 and raw not in _REGISTRY:
        _REGISTRY.append(raw)


def register_infrastructure_secret(value: str | Secret | None) -> None:
    """Register a secret that no reply may ever contain.

    Masked in logs exactly as :func:`register_secret` does, and additionally
    listed for the drafter's final containment pass. These are *our*
    infrastructure -- the MySQL password, an SSH hop password, the Groq key, the
    Gmail client secret and refresh token. None of them is a value a partner
    could ever need, so unlike a staging credential there is no policy under
    which quoting one is correct.
    """
    register_secret(value)
    raw = value.reveal() if isinstance(value, Secret) else value
    if raw and len(raw) >= 8 and raw not in _NEVER_DISCLOSE:
        _NEVER_DISCLOSE.append(raw)


def registered_secrets() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def never_disclosable_secrets() -> tuple[str, ...]:
    """Registered infrastructure secrets, for the drafter's containment check."""
    return tuple(_NEVER_DISCLOSE)


def clear_registry() -> None:
    _REGISTRY.clear()
    _NEVER_DISCLOSE.clear()


def redact(text: str) -> str:
    """Replace every registered secret in ``text``. Longest first, so that a
    secret containing another is not partially unmasked."""
    if not text:
        return text
    for secret in sorted(_REGISTRY, key=len, reverse=True):
        # Plain substring replacement: no word-boundary anchors, by design.
        text = text.replace(secret, MASK)
    return text


def redact_bytes(data: bytes) -> bytes:
    """Byte-level redaction. Decodes as latin-1 so every byte round-trips."""
    return redact(data.decode("latin-1")).encode("latin-1")


def mask_value(value: str | None, keep: int = 4) -> str:
    """Render a partner-supplied sensitive value for a log line."""
    if not value:
        return MASK
    if len(value) <= keep:
        return MASK
    return f"{value[:keep]}{MASK}"


def mask_log_arg(value: object) -> object:
    """Redact a ``%``-argument **without changing its type unless it had to change.**

    The obvious implementation is ``redact(str(value))`` for every argument, and
    it was what this filter did. It breaks every numeric format specifier:
    ``logger.info("loaded %d partners", 2)`` gets the integer replaced by the
    string ``"2"``, and ``%d`` then raises ``TypeError: %d format: a real number
    is required, not str`` *inside* ``logging``. The record is dropped and a
    traceback goes to stderr -- which under cron is mailed to the operator and
    reads as a crash. It fired on every single run.

    So a non-string is stringified only to *test* it, and the original object is
    handed back when nothing was hidden. A number cannot contain a credential,
    so that path is always the no-op it looks like; an object whose text does
    contain one is still replaced, which is what keeps the text formatter safe.
    (The JSON formatter redacts the assembled message as well, so this is the
    second of two defences there and the only one under ``--text-logs``.)
    """
    if isinstance(value, str):
        return redact(value)
    try:
        text = str(value)
    except Exception:  # noqa: BLE001 -- a broken __str__ must not kill logging
        return value
    masked = redact(text)
    return masked if masked != text else value


class SecretMaskingFilter(logging.Filter):
    """Defence in depth: mask registered secrets in any log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: mask_log_arg(v) for k, v in record.args.items()}
            else:
                record.args = tuple(mask_log_arg(a) for a in record.args)
        return True


_SECRETISH = re.compile(
    r"(?i)(secret[-_]?key|developer[-_]?key|auth[-_]?key|api[-_]?key|access[-_]?key)"
)


def looks_like_secret_field(name: str) -> bool:
    return bool(_SECRETISH.search(name))
