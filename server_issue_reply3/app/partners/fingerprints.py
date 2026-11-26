"""Fingerprint a credential so it can be checked without being held.

``server_creds_share`` records a truncated SHA-256 of the Developer Key it
harvested from 3scale, and never the key itself. That is enough to answer the
only question a support ticket asks -- *is the key you are sending the one we
issued?* -- while leaving this system unable to tell anybody what the right key
is, or to leak one if a draft went wrong.

**The algorithm must match ``server_creds_share`` exactly**, because the
fingerprints being compared were written by that code:
``state.py`` computes ``sha256(value.encode("utf-8")).hexdigest()[:16]``.
``tests/unit/test_partners.py`` pins the constant so a change here fails loudly
rather than turning every comparison into a silent mismatch.

**Only for high-entropy values.** The repository's own ``CLAUDE.md`` records
that this fingerprint is unsalted and therefore "fine for a User Key and
brute-forceable for a 10-digit mobile". A Developer Key is 32 hex characters and
qualifies. An ``initiator_id`` is a mobile number and does not -- fingerprinting
one would publish it to anyone willing to hash ten billion candidates, so
:func:`fingerprint` is never applied to one.
"""

from __future__ import annotations

import hashlib
import hmac

#: Length of the stored fingerprint, in hex characters. Set by the writer, not
#: by us -- shortening or lengthening it here compares against nothing.
LENGTH = 16


def fingerprint(value: str) -> str:
    """The fingerprint ``server_creds_share`` would have stored for ``value``."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:LENGTH]


def matches(value: str | None, expected_fingerprint: str) -> bool:
    """Whether ``value`` fingerprints to ``expected_fingerprint``.

    Constant-time, like every other credential comparison here. A fingerprint is
    not a secret, but the habit is worth more than the microseconds.
    """
    if not value or not expected_fingerprint:
        return False
    return hmac.compare_digest(fingerprint(value.strip()), expected_fingerprint.strip().lower())
