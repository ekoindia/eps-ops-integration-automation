"""Decode ``serviceproviderauthenticator.password`` into the Authenticator Key.

The manual process pastes the base64 value into base64decode.org.  We decode locally instead,
for two reasons that are worth stating plainly: it removes a third-party dependency from a
production path, and it stops a live partner credential being typed into someone else's website.

The decoded value must be a well-formed UUID.  That check is not cosmetic -- it is the only
signal available that we decoded the right column of the right row.  A value that decodes to
readable-but-not-UUID text means the query matched something unexpected, and INV-4 says stop
rather than send a partner a credential we cannot vouch for.
"""

from __future__ import annotations

import base64
import binascii
from uuid import UUID

from ..errors import QuarantineError
from ..models import Stage


def decode_authenticator(
    encoded: str | bytes | bytearray | memoryview | None,
    *,
    csp_code: str | None = None,
) -> UUID:
    """Base64-decode ``encoded`` and validate the result is a UUID.

    ``NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh`` yields
    ``691ac2b1-39ff-b3c0-5166-8f52232f1b8a``.

    Accepts ``bytes`` as well as ``str`` because the source column is a ``tinyblob``
    (confirmed against the live schema), so PyMySQL hands back bytes rather than text.  Taking
    only ``str`` here would have failed at runtime with a confusing AttributeError on the first
    real row.

    Raises ``QuarantineError`` on anything else: empty input, invalid base64, bytes that are not
    UTF-8, or text that is not a UUID.
    """
    candidate = _as_text(encoded).strip()
    if not candidate:
        raise QuarantineError(
            "serviceproviderauthenticator.password is empty, so there is no Authenticator Key "
            "to send",
            stage=Stage.DB_RESOLVED.value,
            csp_code=csp_code,
        )

    try:
        # validate=True so stray characters are an error rather than being silently skipped --
        # silent skipping is how a truncated value decodes to something plausible.
        raw = base64.b64decode(candidate, validate=True)
    except (binascii.Error, ValueError) as e:
        raise QuarantineError(
            f"serviceproviderauthenticator.password is not valid base64 ({e}); refusing to "
            "guess at the Authenticator Key",
            stage=Stage.DB_RESOLVED.value,
            csp_code=csp_code,
        ) from e

    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError as e:
        raise QuarantineError(
            "the decoded Authenticator Key is not UTF-8 text; the wrong column or row was "
            "almost certainly read",
            stage=Stage.DB_RESOLVED.value,
            csp_code=csp_code,
        ) from e

    try:
        return UUID(text)
    except ValueError as e:
        raise QuarantineError(
            "the decoded Authenticator Key is not a well-formed UUID; the wrong column or row "
            "was almost certainly read",
            stage=Stage.DB_RESOLVED.value,
            csp_code=csp_code,
        ) from e


def _as_text(value: str | bytes | bytearray | memoryview | None) -> str:
    """Coerce a tinyblob column value to text without guessing at an encoding.

    The base64 alphabet is ASCII by definition, so a byte outside it means we did not read a
    base64 value at all -- surfaced as invalid base64 downstream rather than silently mangled by
    a lenient decode.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, memoryview):
        value = value.tobytes()
    return bytes(value).decode("ascii", errors="replace")
