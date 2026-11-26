from __future__ import annotations

import pytest

from eko_provision.errors import ConfigError, ProvisionError, QuarantineError, TransientError


def test_base_honours_caller_retryable() -> None:
    assert ProvisionError("x", retryable=True).retryable is True
    assert ProvisionError("x").retryable is False


@pytest.mark.parametrize(
    ("cls", "expected"),
    [(ConfigError, False), (QuarantineError, False), (TransientError, True)],
)
def test_subclasses_force_retryable(cls: type[ProvisionError], expected: bool) -> None:
    """A caller must not be able to talk a QuarantineError into being retryable -- retrying an
    ambiguity means guessing at a credential, which INV-4 forbids."""
    assert cls("x").retryable is expected
    assert cls("x", retryable=not expected).retryable is expected


def test_str_includes_context_when_present() -> None:
    err = QuarantineError("bad thing", stage="PARSED", csp_code="41570001")
    rendered = str(err)
    assert "bad thing" in rendered
    assert "stage=PARSED" in rendered
    assert "csp=41570001" in rendered


def test_str_is_bare_without_context() -> None:
    assert str(ProvisionError("bad thing")) == "bad thing"


def test_repr_round_trips_fields() -> None:
    rendered = repr(TransientError("timeout", stage="DB_LOOKUP", csp_code="41570001"))
    assert "TransientError" in rendered
    assert "retryable=True" in rendered


def test_all_are_catchable_as_base() -> None:
    for cls in (ConfigError, QuarantineError, TransientError):
        with pytest.raises(ProvisionError):
            raise cls("x")
