"""The signing specification, pinned to its own published test vector.

If this file fails, nothing else in the production rule set means anything: every
authentication verdict is derived from :func:`compute_secret_key`.
"""

from __future__ import annotations

import base64

import pytest

from app.signing import eps

#: From the published EPS ``auth`` topic. Not invented, not derived -- copied.
VECTOR_ACCESS_KEY = "test-access-key-123"
VECTOR_TIMESTAMP = "1700000000000"
VECTOR_SECRET_KEY = "88lqTf9ew69XbVbeczjxVL8/B4vibfp1MvTi1mIj2Xo="

#: A UUID, because that is the shape a real Authenticator Key has -- the value
#: `crypto.authenticator` in server_creds_share decodes to.
FAKE_ACCESS_KEY = "691ac2b1-39ff-b3c0-5166-8f52232f1b8a"


def test_published_test_vector_matches_byte_for_byte():
    assert compute() == VECTOR_SECRET_KEY


def compute() -> str:
    return eps.compute_secret_key(VECTOR_ACCESS_KEY, VECTOR_TIMESTAMP)


def test_the_computation_reads_no_clock():
    """Same inputs, same answer, forever. Two calls a day apart must agree."""
    assert compute() == compute()


def test_a_different_timestamp_gives_a_different_signature():
    other = eps.compute_secret_key(VECTOR_ACCESS_KEY, "1700000000001")
    assert other != VECTOR_SECRET_KEY


def test_the_timestamp_is_signed_exactly_as_given():
    """No normalisation. A padded timestamp is a different message.

    If this module stripped or re-parsed the value, it would compute the
    signature for a request the partner did not send.
    """
    assert eps.compute_secret_key(VECTOR_ACCESS_KEY, " 1700000000000") != VECTOR_SECRET_KEY


def test_matches_accepts_the_correct_signature_and_tolerates_surrounding_space():
    assert eps.matches(VECTOR_SECRET_KEY, VECTOR_ACCESS_KEY, VECTOR_TIMESTAMP)
    assert eps.matches(f"  {VECTOR_SECRET_KEY} ", VECTOR_ACCESS_KEY, VECTOR_TIMESTAMP)


@pytest.mark.parametrize("provided", [None, "", "not-a-signature"])
def test_matches_rejects_anything_else(provided):
    assert not eps.matches(provided, VECTOR_ACCESS_KEY, VECTOR_TIMESTAMP)


def test_a_non_ascii_signature_is_rejected_not_raised():
    """A signature pasted as `12ePTZ…` raised TypeError in `compare_digest`."""
    masked = VECTOR_SECRET_KEY[:20] + "…"
    assert not eps.matches(masked, VECTOR_ACCESS_KEY, VECTOR_TIMESTAMP)
    assert not eps.looks_like_access_key(masked, VECTOR_ACCESS_KEY)
    assert not eps.looks_like_access_key("…", VECTOR_ACCESS_KEY)
    assert eps.looks_like_access_key(VECTOR_ACCESS_KEY, VECTOR_ACCESS_KEY)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1700000000000", True),
        ("1700000000", True),  # seconds -- shaped like one, wrong unit; not our call here
        ("  1700000000000  ", True),
        ("17000000000000000", False),  # too long
        ("170000000", False),  # too short
        ("1700000000abc", False),
        ("", False),
        (None, False),
    ],
)
def test_timestamp_shape(value, expected):
    assert eps.is_timestamp_shaped(value) is expected


class TestRawAccessKeyPastedAsSignature:
    """The observed failure: the Authenticator Key sent where a signature belongs."""

    def test_the_raw_key_is_recognised(self):
        assert eps.looks_like_access_key(FAKE_ACCESS_KEY, FAKE_ACCESS_KEY)

    def test_the_base64_of_the_key_is_recognised_too(self):
        """Stopping after step 1 of the specification is the same mistake."""
        encoded = base64.b64encode(FAKE_ACCESS_KEY.encode()).decode()
        assert eps.looks_like_access_key(encoded, FAKE_ACCESS_KEY)

    def test_a_real_signature_is_not_mistaken_for_the_key(self):
        signature = eps.compute_secret_key(FAKE_ACCESS_KEY, VECTOR_TIMESTAMP)
        assert not eps.looks_like_access_key(signature, FAKE_ACCESS_KEY)

    def test_no_access_key_means_no_verdict(self):
        assert not eps.looks_like_access_key(FAKE_ACCESS_KEY, "")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (VECTOR_SECRET_KEY, True),
        ("691ac2b1-39ff-b3c0-5166-8f52232f1b8a", False),  # a UUID is not base64
        ("not base64 at all!", False),
        ("", False),
        (None, False),
    ],
)
def test_is_base64(value, expected):
    assert eps.is_base64(value) is expected
