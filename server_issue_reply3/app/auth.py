"""Password hashing and JWT, both on the standard library.

**Nothing is imported that was not already installed.** PBKDF2 and HMAC-SHA256 are in
``hashlib``/``hmac``, and a JWT is three base64url segments with a MAC over the first
two -- so a signing library would buy nothing here and would have to be installed in
two venvs on a box with no reliable outbound network. The sibling deployment carries a
byte-identical copy of this module for the same reason.

**This is the fourth file that must not diverge across the split.** ``redact.py``,
``logging_setup.py`` and ``models.normalise_csp_code`` are the other three. Divergence
here is worse than in any of them: the two services verify each other's tokens with one
shared secret, so a change to the claim set or the signature input on one side silently
stops the other from accepting a login that just succeeded.

Three decisions worth keeping.

**The algorithm is pinned, and the header is checked before the payload is read.** The
classic JWT attack is ``{"alg": "none"}`` with the signature stripped, and the
near-miss is a verifier that trusts the header's algorithm choice. Recomputing an
HS256 MAC would already reject both, since neither produces a matching signature -- but
the header is checked anyway, because a verifier whose safety depends on a later step
is one refactor away from not being safe.

**Comparison is ``hmac.compare_digest`` everywhere**, for the signature and for the
derived password hash alike. A plain ``==`` returns as soon as it finds a differing
byte, and over enough attempts that timing recovers a secret one byte at a time.

**``exp`` is enforced here, not by the caller.** A decode that returns claims from an
expired token and leaves the expiry check to whoever remembers is a bug waiting for its
first forgetful caller.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

#: OWASP's 2023 floor for PBKDF2-HMAC-SHA256. Stored per hash, so raising this later
#: does not invalidate existing passwords -- they verify at the iteration count they
#: were written with, and rehash on the next successful login if that is ever added.
PBKDF2_ITERATIONS = 600_000
_PBKDF2_ALGORITHM = "pbkdf2_sha256"

_JWT_ALGORITHM = "HS256"
_JWT_TYPE = "JWT"


class TokenError(Exception):
    """A token that will not be honoured. The reason is deliberately not exposed to callers."""


# -- base64url ---------------------------------------------------------------------------------
# JWT uses unpadded base64url. `b64decode` demands the padding it strips, hence the re-pad.


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# -- passwords ---------------------------------------------------------------------------------


def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    """A self-describing hash: ``pbkdf2_sha256$<iterations>$<salt>$<derived>``.

    The iteration count and salt travel with the hash so verification needs no
    configuration -- a row written by an older build still verifies against a newer one.
    """
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{_PBKDF2_ALGORITHM}${iterations}${_b64url_encode(salt)}${_b64url_encode(derived)}"


def verify_password(password: str, stored: str) -> bool:
    """Whether ``password`` produced ``stored``. False for anything malformed, never a raise.

    A corrupt or hand-edited hash is an authentication failure, not a 500: the caller is
    a login route, and the honest answer to "is this the right password" for a row that
    cannot be parsed is no.
    """
    try:
        algorithm, iterations, salt, expected = stored.split("$")
        if algorithm != _PBKDF2_ALGORITHM:
            return False
        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), _b64url_decode(salt), int(iterations)
        )
        return hmac.compare_digest(derived, _b64url_decode(expected))
    except (ValueError, TypeError, base64.binascii.Error):  # type: ignore[attr-defined]
        return False


# -- tokens ------------------------------------------------------------------------------------


def _sign(signing_input: str, secret: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()


def _segment(value: dict[str, Any]) -> str:
    # `separators` so the encoding is stable: the signature is over these exact bytes.
    return _b64url_encode(json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8"))


def encode_token(
    claims: dict[str, Any], secret: str, *, ttl_seconds: int, now: int | None = None
) -> str:
    """Sign ``claims`` with ``iat`` and ``exp`` added. ``secret`` must not be empty."""
    if not secret:
        raise TokenError("refusing to sign with an empty secret")
    issued = int(now if now is not None else time.time())
    payload = {**claims, "iat": issued, "exp": issued + ttl_seconds}
    signing_input = f"{_segment({'alg': _JWT_ALGORITHM, 'typ': _JWT_TYPE})}.{_segment(payload)}"
    return f"{signing_input}.{_b64url_encode(_sign(signing_input, secret))}"


def decode_token(token: str, secret: str, *, now: int | None = None) -> dict[str, Any]:
    """The claims, or ``TokenError``. Signature, algorithm and expiry are all enforced."""
    if not secret:
        raise TokenError("refusing to verify against an empty secret")
    # A JWT is three base64url segments, and base64url is ASCII by definition --
    # so a token carrying any other byte is malformed, and saying so here is the
    # whole fix. Starlette decodes headers as latin-1, so an attacker-controlled
    # `Authorization: Bearer \xe9.x.y` used to reach `_sign` and raise
    # `UnicodeEncodeError` out of `signing_input.encode("ascii")`. That is not a
    # `TokenError`, `security.check` catches only `TokenError`, and the request
    # became a 500 with a full traceback in the log instead of a 401 -- an
    # unauthenticated caller could spray those and grow the log file at will.
    if not token.isascii():
        raise TokenError("not ASCII")
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("not a three-segment token")
    header_segment, payload_segment, signature_segment = parts

    signing_input = f"{header_segment}.{payload_segment}"
    # Bytes, not str: `compare_digest` raises TypeError on a non-ASCII `str`,
    # and the signature segment is whatever the client sent -- a 500 where the
    # answer is a 401.
    expected_signature = _b64url_encode(_sign(signing_input, secret)).encode("utf-8")
    if not hmac.compare_digest(expected_signature, signature_segment.encode("utf-8")):
        raise TokenError("signature does not match")

    try:
        header = json.loads(_b64url_decode(header_segment))
        claims = json.loads(_b64url_decode(payload_segment))
    except (ValueError, TypeError, base64.binascii.Error) as exc:  # type: ignore[attr-defined]
        raise TokenError("segments are not JSON") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise TokenError("segments are not objects")
    # Checked even though a forged `alg` could not have reached this line: see the module docstring.
    if header.get("alg") != _JWT_ALGORITHM:
        raise TokenError("unexpected algorithm")

    expiry = claims.get("exp")
    if not isinstance(expiry, int):
        raise TokenError("no expiry")
    if int(now if now is not None else time.time()) >= expiry:
        raise TokenError("expired")
    return claims
