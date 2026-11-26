"""Structured logging.

Regression cover for a live-run crash: `event(logger, "attachment.ocr",
filename=...)` spread its fields across `logging`'s `extra`, and `filename` is
a LogRecord attribute. `logging` raises rather than ignoring the clash, so an
event named after an ordinary thing killed the run.
"""

from __future__ import annotations

import json
import logging

import pytest

from app.config.masking import clear_registry, register_secret
from app.observability.logging import JsonFormatter, configure, event

RESERVED_NAMES = (
    "filename", "module", "args", "message", "levelname", "name", "lineno",
    "pathname", "funcName", "process", "thread", "taskName", "exc_info",
)


@pytest.fixture(autouse=True)
def _clean():
    clear_registry()
    yield
    clear_registry()
    logging.getLogger().handlers.clear()


def test_reserved_field_names_do_not_crash(caplog):
    logger = logging.getLogger("event-test")
    with caplog.at_level(logging.INFO):
        for name in RESERVED_NAMES:
            event(logger, "some.event", **{name: "a value"})
    assert len(caplog.records) == len(RESERVED_NAMES)


def test_fields_appear_in_the_json_output():
    formatter = JsonFormatter()
    record = logging.LogRecord("t", logging.INFO, "p", 1, "attachment.ocr", None, None)
    record.event = "attachment.ocr"
    record.event_fields = {"filename": "shot.png", "cached": True, "count": 3}
    payload = json.loads(formatter.format(record))
    assert payload["filename"] == "shot.png"
    assert payload["cached"] is True
    assert payload["count"] == 3
    assert payload["message"] == "attachment.ocr"
    assert "event_fields" not in payload


def test_secrets_are_masked_in_fields_and_message():
    register_secret("sup3r-secret-token-value")
    formatter = JsonFormatter()
    record = logging.LogRecord(
        "t", logging.INFO, "p", 1, "token is sup3r-secret-token-value", None, None
    )
    record.event_fields = {"token": "sup3r-secret-token-value"}
    payload = json.loads(formatter.format(record))
    assert "sup3r-secret-token-value" not in json.dumps(payload)
    assert "***" in payload["message"]
    assert payload["token"] == "***"


def test_output_is_one_json_object_per_line():
    formatter = JsonFormatter()
    record = logging.LogRecord("t", logging.INFO, "p", 1, "line one\nline two", None, None)
    rendered = formatter.format(record)
    assert "\n" not in rendered
    assert json.loads(rendered)["message"] == "line one\nline two"


def test_configure_installs_a_masking_json_handler(capsys):
    register_secret("another-secret-value-here")
    configure("INFO")
    event(logging.getLogger("cfg"), "run.start", token="another-secret-value-here")
    captured = capsys.readouterr().err.strip()
    payload = json.loads(captured)
    assert payload["event"] == "run.start"
    assert payload["token"] == "***"
