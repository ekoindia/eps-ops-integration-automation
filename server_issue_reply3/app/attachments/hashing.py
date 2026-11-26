"""Content hashing -- the cache key and the idempotency key."""

from __future__ import annotations

import hashlib


def content_hash(data: bytes) -> str:
    """SHA-256 of the raw bytes.

    Keying on content rather than on an attachment id means the same screenshot
    re-sent in a later message, or attached to a different thread entirely, is
    never processed twice.
    """
    return hashlib.sha256(data).hexdigest()
