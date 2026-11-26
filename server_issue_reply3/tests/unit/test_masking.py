"""A secret must not be renderable by accident."""

from __future__ import annotations

import json
import logging

import pytest

from app.config.masking import (
    MASK,
    Secret,
    SecretMaskingFilter,
    clear_registry,
    mask_value,
    redact,
    redact_bytes,
    register_secret,
)

VALUE = "sup3r-s3cret-value-0123456789"


@pytest.fixture(autouse=True)
def _clean():
    clear_registry()
    yield
    clear_registry()


def test_secret_never_renders_through_any_conversion():
    secret = Secret(VALUE)
    assert str(secret) == MASK
    assert repr(secret) == f"Secret({MASK})"
    assert f"{secret}" == MASK
    assert f"{secret!s}" == MASK
    assert f"{secret:>20}" == MASK
    assert "%s" % secret == MASK  # noqa: UP031 - old-style interpolation is the test
    assert VALUE not in json.dumps({"k": str(secret)})


def test_reveal_is_the_only_way_out():
    assert Secret(VALUE).reveal() == VALUE


def test_matches_compares_exactly():
    secret = Secret(VALUE)
    assert secret.matches(VALUE)
    assert not secret.matches(VALUE.upper())
    assert not secret.matches(None)
    assert not secret.matches("")


@pytest.mark.parametrize("provided", ["7d3f9a…b21c", "…" + VALUE, VALUE + "…", "—"])
def test_matches_a_non_ascii_value_without_raising(provided):
    """`compare_digest` on two `str` raises TypeError for any non-ASCII
    character. A partner masking a key by hand types `…`, and the TypeError
    crashed `build_context`, so the thread failed on every run."""
    assert not Secret(VALUE).matches(provided)
    assert Secret("7d3f9a…b21c").matches("7d3f9a…b21c")
    assert Secret("…") != Secret(VALUE)


def test_redaction_is_not_word_boundary_anchored():
    """`_` is a word character, so a \\b-anchored pattern would skip these."""
    register_secret(VALUE)
    for template in (f"key_{VALUE}_suffix", f"{VALUE}_", f"_{VALUE}", f"a{VALUE}b"):
        assert VALUE not in redact(template)
        assert MASK in redact(template)


def test_redaction_prefers_the_longest_match():
    register_secret(VALUE)
    register_secret(VALUE + "-extended")
    assert redact(VALUE + "-extended") == MASK


def test_byte_redaction_round_trips_every_byte():
    register_secret(VALUE)
    data = b"\x00\xff prefix " + VALUE.encode() + b" suffix \xfe"
    out = redact_bytes(data)
    assert VALUE.encode() not in out
    assert out.startswith(b"\x00\xff") and out.endswith(b"\xfe")


def test_short_values_are_not_registered():
    register_secret("abc")
    assert redact("abc") == "abc"


def test_logging_filter_masks_message_and_args(caplog):
    register_secret(VALUE)
    logger = logging.getLogger("masking-test")
    logger.addFilter(SecretMaskingFilter())
    with caplog.at_level(logging.INFO):
        logger.info("token=%s", VALUE)
        logger.info("inline %s here", VALUE)
    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert VALUE not in joined
    assert MASK in joined


def test_mask_value_keeps_a_prefix_only():
    assert mask_value("abcdefgh") == f"abcd{MASK}"
    assert mask_value("abc") == MASK
    assert mask_value(None) == MASK


class TestNumericLogArguments:
    """A `%d` argument must survive redaction as a number.

    Reproduces the real failure rather than describing the fix: the filter used
    to coerce every `%`-argument to `str`, so `logger.info("loaded %d partners",
    2)` raised `TypeError: %d format: a real number is required, not str` inside
    `logging`. The record was dropped and a traceback went to stderr on **every
    run** -- and under cron that traceback is mailed to the operator and reads
    as a crash.
    """

    def _emit(self, msg, *args):
        """Push a record through the filter and the formatter, as logging does."""
        import logging

        from app.config.masking import SecretMaskingFilter
        from app.observability.logging import JsonFormatter

        record = logging.LogRecord("t", logging.INFO, __file__, 1, msg, args, None)
        assert SecretMaskingFilter().filter(record)
        return JsonFormatter().format(record), record.getMessage()

    def test_an_integer_argument_still_formats_with_percent_d(self):
        _payload, message = self._emit("loaded %d partners from %s", 2, "data/partners.json")
        assert message == "loaded 2 partners from data/partners.json"

    def test_a_float_argument_still_formats(self):
        _payload, message = self._emit("took %.2f seconds", 1.5)
        assert message == "took 1.50 seconds"

    def test_the_real_call_site_formats(self):
        """`app/partners/repository.py` logs exactly this. It was the only `%d`
        in the tree and it failed on every startup."""
        _payload, message = self._emit("loaded %d partners from %s", 2, "data/partners.json")
        assert "%d" not in message

    def test_a_secret_in_a_string_argument_is_still_masked(self):
        from app.config.masking import MASK, clear_registry, register_secret

        clear_registry()
        register_secret("supersecretvalue123")
        try:
            _payload, message = self._emit("token is %s", "supersecretvalue123")
            assert "supersecretvalue123" not in message
            assert MASK in message
        finally:
            clear_registry()

    def test_a_secret_reachable_only_through_str_is_still_masked(self):
        """The reason the fix tests `str(value)` rather than skipping non-strings
        outright: under `--text-logs` this filter is the only redaction there is."""
        from pathlib import Path

        from app.config.masking import MASK, clear_registry, register_secret

        clear_registry()
        register_secret("supersecretvalue123")
        try:
            _payload, message = self._emit("path is %s", Path("/tmp/supersecretvalue123"))
            assert "supersecretvalue123" not in message
            assert MASK in message
        finally:
            clear_registry()

    def test_an_object_with_a_broken_str_does_not_kill_logging(self):
        class Hostile:
            def __str__(self):
                raise RuntimeError("no")

        from app.config.masking import mask_log_arg

        value = Hostile()
        assert mask_log_arg(value) is value
