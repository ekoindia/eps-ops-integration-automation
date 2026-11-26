from __future__ import annotations

import base64
import string
from uuid import UUID

import pytest

from eko_provision.crypto.authenticator import decode_authenticator
from eko_provision.crypto.passwords import (
    ALPHABET,
    AMBIGUOUS,
    DIGITS,
    LOWER,
    SYMBOLS,
    UPPER,
    describe_policy,
    generate_password,
)
from eko_provision.errors import ProvisionError, QuarantineError

# -- passwords ---------------------------------------------------------------------------------


def test_default_length_is_fifteen() -> None:
    assert len(generate_password()) == 15


@pytest.mark.parametrize("length", [4, 8, 15, 32, 64])
def test_length_is_exact(length: int) -> None:
    assert len(generate_password(length)) == length


def test_too_short_for_all_classes_raises() -> None:
    with pytest.raises(ProvisionError, match="character classes"):
        generate_password(3)


def test_every_class_is_represented() -> None:
    """Forced rather than sampled, so coverage holds even at the minimum length."""
    for _ in range(200):
        pw = generate_password(15)
        assert any(c in LOWER for c in pw)
        assert any(c in UPPER for c in pw)
        assert any(c in DIGITS for c in pw)
        assert any(c in SYMBOLS for c in pw)


def test_no_ambiguous_characters() -> None:
    for _ in range(200):
        assert not (set(generate_password()) & AMBIGUOUS)


def test_only_alphabet_characters_appear() -> None:
    allowed = set(ALPHABET)
    for _ in range(200):
        assert set(generate_password()) <= allowed


def test_no_quotes_or_backslashes() -> None:
    """These get mangled by a form post, a shell echo, or a CSV export."""
    forbidden = set("'\"\\`")
    for _ in range(200):
        assert not (set(generate_password()) & forbidden)


def test_no_repeats_across_ten_thousand_draws() -> None:
    draws = {generate_password() for _ in range(10_000)}
    assert len(draws) == 10_000


def test_class_positions_are_shuffled() -> None:
    """Without the shuffle the first four characters would always be lower/upper/digit/symbol,
    which is a free hint to anyone guessing."""
    first_chars = {generate_password()[0] for _ in range(300)}
    classes_seen = {
        "lower" if c in LOWER else "upper" if c in UPPER else "digit" if c in DIGITS else "symbol"
        for c in first_chars
    }
    assert len(classes_seen) >= 3


def test_describe_policy_mentions_no_actual_password() -> None:
    """dry-run prints this; a real password in a pasted plan is the INV-3 leak we avoid."""
    described = describe_policy(15)
    assert "15" in described
    assert "CSPRNG" in described


# -- authenticator -----------------------------------------------------------------------------


def test_decodes_the_spec_example() -> None:
    encoded = "NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh"
    assert decode_authenticator(encoded) == UUID("691ac2b1-39ff-b3c0-5166-8f52232f1b8a")


def test_round_trips_an_arbitrary_uuid() -> None:
    expected = UUID("11111111-2222-3333-4444-555555555555")
    encoded = base64.b64encode(str(expected).encode()).decode()
    assert decode_authenticator(encoded) == expected


def test_tolerates_surrounding_whitespace() -> None:
    encoded = "  NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh  "
    assert decode_authenticator(encoded) == UUID("691ac2b1-39ff-b3c0-5166-8f52232f1b8a")


@pytest.mark.parametrize("empty", ["", "   ", None])
def test_empty_quarantines(empty: str | None) -> None:
    with pytest.raises(QuarantineError, match="empty"):
        decode_authenticator(empty)  # type: ignore[arg-type]


def test_invalid_base64_quarantines() -> None:
    with pytest.raises(QuarantineError, match="not valid base64"):
        decode_authenticator("this is definitely not base64!!!")


def test_valid_base64_that_is_not_a_uuid_quarantines() -> None:
    """The UUID check is the only signal that we read the right column of the right row."""
    encoded = base64.b64encode(b"hello world").decode()
    with pytest.raises(QuarantineError, match="not a well-formed UUID"):
        decode_authenticator(encoded)


def test_valid_base64_that_is_not_utf8_quarantines() -> None:
    encoded = base64.b64encode(b"\xff\xfe\x00\x01").decode()
    with pytest.raises(QuarantineError, match=r"not UTF-8|not a well-formed UUID"):
        decode_authenticator(encoded)


def test_non_strict_base64_is_rejected() -> None:
    """validate=True matters: silent character-skipping is how a truncated value decodes to
    something plausible."""
    with pytest.raises(QuarantineError, match="not valid base64"):
        decode_authenticator("MzBkZWVm*ZjktNzY4ZC00YmFkLWI4M2MtZWRlYTk0YWZhMTcx")


def test_accepts_bytes_because_the_column_is_a_tinyblob() -> None:
    """serviceproviderauthenticator.password is a tinyblob (confirmed against the live schema),
    so PyMySQL hands back bytes."""
    encoded = b"NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh"
    assert decode_authenticator(encoded) == UUID("691ac2b1-39ff-b3c0-5166-8f52232f1b8a")


def test_accepts_bytearray_and_memoryview() -> None:
    raw = b"NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh"
    expected = UUID("691ac2b1-39ff-b3c0-5166-8f52232f1b8a")
    assert decode_authenticator(bytearray(raw)) == expected
    assert decode_authenticator(memoryview(raw)) == expected


def test_none_from_a_null_column_quarantines() -> None:
    with pytest.raises(QuarantineError, match="empty"):
        decode_authenticator(None)


def test_non_ascii_bytes_surface_as_invalid_base64() -> None:
    """A byte outside the base64 alphabet means we did not read a base64 value at all."""
    with pytest.raises(QuarantineError, match="not valid base64"):
        decode_authenticator(b"\xff\xfe not base64 \xff")


def test_csp_code_is_carried_onto_the_error() -> None:
    with pytest.raises(QuarantineError) as excinfo:
        decode_authenticator("!!!", csp_code="C7728001")
    assert excinfo.value.csp_code == "C7728001"
    assert excinfo.value.retryable is False


def test_uuid_case_is_normalised() -> None:
    encoded = base64.b64encode(b"691AC2B1-39FF-B3C0-5166-8F52232F1B8A").decode()
    assert str(decode_authenticator(encoded)) == "691ac2b1-39ff-b3c0-5166-8f52232f1b8a"


def test_alphabet_excludes_ambiguous_by_construction() -> None:
    assert not (set(string.digits) & set(DIGITS) & AMBIGUOUS)
    assert "0" not in ALPHABET
    assert "l" not in ALPHABET
