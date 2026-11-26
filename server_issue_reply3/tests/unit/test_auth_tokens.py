"""Every malformed token is a refusal, never an exception.

`security.check` catches `TokenError` and nothing else, so anything `decode_token`
raises that is *not* a `TokenError` escapes the auth layer and becomes a 500 with
a traceback in the log — on a route an unauthenticated caller can reach, with a
value that caller fully controls.

**That was real.** A token carrying a non-ASCII byte reached `_sign`, whose
`signing_input.encode("ascii")` raised `UnicodeEncodeError`. Starlette decodes
headers as latin-1, so `Authorization: Bearer \xe9.x.y` is a byte sequence a
client can put on the wire. httpx refuses to encode it from a `str` header,
which is how the shape survived the first round of tests; passed as `bytes` it
goes through, and the API suite sends it that way to prove the route answers
401 rather than 500. A JWT is three
base64url segments and base64url is ASCII by definition, so the token is
malformed and the honest answer is a refusal.

The parametrised list below is the point of this file: every shape a hostile or
broken caller can produce must come back as `TokenError`.
"""

from __future__ import annotations

import pytest

from app.auth import TokenError, decode_token, encode_token, hash_password, verify_password

SECRET = "a-signing-secret-long-enough-to-be-real"

MALFORMED = [
    pytest.param("", id="empty"),
    pytest.param("not-a-token", id="no-segments"),
    pytest.param("a.b", id="two-segments"),
    pytest.param("a.b.c.d", id="four-segments"),
    pytest.param("a.b.c", id="three-non-base64"),
    pytest.param("é.x.y", id="non-ascii-header-segment"),
    pytest.param("a.b.é", id="non-ascii-signature"),
    pytest.param("ÿ.ÿ.ÿ", id="latin-1-throughout"),
    pytest.param("a.b.\U0001f600", id="astral-plane"),
    pytest.param("\x00.\x00.\x00", id="nul-bytes"),
    pytest.param("a" * 100_000 + ".b.c", id="very-long"),
]


@pytest.mark.parametrize("token", MALFORMED)
def test_a_malformed_token_is_a_refusal_not_an_exception(token):
    with pytest.raises(TokenError):
        decode_token(token, SECRET)


def test_a_real_token_still_verifies():
    """The premise. Without this the test above passes on a decoder that refuses
    everything."""
    assert decode_token(encode_token({"sub": "a@b.c"}, SECRET, ttl_seconds=60), SECRET)["sub"] == "a@b.c"


def test_a_token_signed_with_another_secret_is_refused():
    other = encode_token({"sub": "a@b.c"}, "someone-elses-secret", ttl_seconds=60)
    with pytest.raises(TokenError):
        decode_token(other, SECRET)


def test_an_expired_token_is_refused():
    with pytest.raises(TokenError):
        decode_token(encode_token({"sub": "a@b.c"}, SECRET, ttl_seconds=-3600), SECRET)


def test_an_empty_secret_refuses_in_both_directions():
    """Empty means auth is off, and off must never mean 'signs with nothing'."""
    with pytest.raises(TokenError):
        encode_token({"sub": "a@b.c"}, "", ttl_seconds=60)
    with pytest.raises(TokenError):
        decode_token("a.b.c", "")


@pytest.mark.parametrize(
    "stored",
    ["", "not-a-hash", "pbkdf2_sha256$notanint$salt$hash", "wrongalgo$1$a$b", "a$b$c$d$e"],
)
def test_a_corrupt_password_hash_is_a_false_not_a_raise(stored):
    """A hand-edited or truncated row is an authentication failure, not a 500 on
    the login route."""
    assert verify_password("anything", stored) is False


def test_a_real_password_still_verifies():
    stored = hash_password("correct horse battery staple", iterations=1000)
    assert verify_password("correct horse battery staple", stored)
    assert not verify_password("wrong", stored)


def test_a_non_ascii_signature_is_a_token_error_not_a_crash():
    """`compare_digest` on a non-ASCII `str` raises TypeError -- a 500, not a 401."""
    good = encode_token({"sub": "a@example.com"}, "s" * 32, now=0, ttl_seconds=3600)
    header, payload, _signature = good.split(".")
    with pytest.raises(TokenError):
        decode_token(f"{header}.{payload}.sig…nature", "s" * 32, now=1)
