from __future__ import annotations

import datetime as dt
import io
import json
import logging
from collections.abc import Callable
from pathlib import Path

import pytest

from eko_provision.config import Config, LoggingConfig
from eko_provision.logging_setup import (
    get_logger,
    request_context,
    reset_logging,
    set_stage,
    setup_logging,
)
from eko_provision.redact import REDACTOR

from ..conftest import SENTINEL


def _emit_and_capture(
    cfg: LoggingConfig, emit: Callable[[logging.Logger], object]
) -> list[str]:
    """Capture exactly what production writes, by handing setup_logging our own stream."""
    buffer = io.StringIO()
    setup_logging(cfg, stream=buffer)
    emit(get_logger("test"))
    for handler in logging.getLogger("eko_provision").handlers:
        handler.flush()
    return [line for line in buffer.getvalue().splitlines() if line]


def test_emits_one_json_object_per_line(cfg: Config) -> None:
    lines = _emit_and_capture(cfg.logging, lambda log: (log.info("first"), log.info("second")))
    assert len(lines) == 2
    for line in lines:
        json.loads(line)


def test_timestamp_is_timezone_aware_utc(cfg: Config) -> None:
    (line,) = _emit_and_capture(cfg.logging, lambda log: log.info("hello"))
    parsed = dt.datetime.fromisoformat(json.loads(line)["ts"])
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == dt.timedelta(0)


def test_core_fields_present(cfg: Config) -> None:
    (line,) = _emit_and_capture(cfg.logging, lambda log: log.info("hello"))
    payload = json.loads(line)
    assert payload["level"] == "INFO"
    assert payload["msg"] == "hello"
    assert payload["logger"].startswith("eko_provision")
    assert payload["csp_code"] is None
    assert payload["stage"] is None


def test_request_context_supplies_the_correlation_id(cfg: Config) -> None:
    def emit(log: logging.Logger) -> None:
        with request_context("41570001", "DB_RESOLVED"):
            log.info("inside")

    (line,) = _emit_and_capture(cfg.logging, emit)
    payload = json.loads(line)
    assert payload["csp_code"] == "41570001"
    assert payload["stage"] == "DB_RESOLVED"


def test_set_stage_updates_within_a_context(cfg: Config) -> None:
    def emit(log: logging.Logger) -> None:
        with request_context("41570001"):
            set_stage("WHITELISTED")
            log.info("moved on")

    (line,) = _emit_and_capture(cfg.logging, emit)
    assert json.loads(line)["stage"] == "WHITELISTED"


def test_context_is_restored_on_exit(cfg: Config) -> None:
    def emit(log: logging.Logger) -> None:
        with request_context("41570001"):
            pass
        log.info("outside")

    (line,) = _emit_and_capture(cfg.logging, emit)
    assert json.loads(line)["csp_code"] is None


def test_extras_are_merged_at_top_level(cfg: Config) -> None:
    (line,) = _emit_and_capture(
        cfg.logging,
        lambda log: log.info("done", extra={"event": "stage_transition", "rows": 2}),
    )
    payload = json.loads(line)
    assert payload["event"] == "stage_transition"
    assert payload["rows"] == 2


# -- redaction: the same secret, every route in ------------------------------------------------


def test_secret_absent_from_message(cfg: Config) -> None:
    REDACTOR.register(SENTINEL)
    (line,) = _emit_and_capture(cfg.logging, lambda log: log.info("value is %s", SENTINEL))
    assert SENTINEL not in line


def test_secret_absent_from_extras(cfg: Config) -> None:
    REDACTOR.register(SENTINEL)
    (line,) = _emit_and_capture(
        cfg.logging, lambda log: log.info("nested", extra={"detail": {"pw": SENTINEL}})
    )
    assert SENTINEL not in line


def test_secret_absent_from_traceback(cfg: Config) -> None:
    REDACTOR.register(SENTINEL)

    def emit(log: logging.Logger) -> None:
        try:
            raise RuntimeError(f"connect failed with {SENTINEL}")
        except RuntimeError:
            log.exception("boom")

    (line,) = _emit_and_capture(cfg.logging, emit)
    assert SENTINEL not in line


def test_unregistered_secret_still_caught_by_shape(cfg: Config) -> None:
    """A User Key harvested mid-run was never registered; the pattern layer must catch it."""
    (line,) = _emit_and_capture(
        cfg.logging, lambda log: log.info("user_key=9f8e7d6c5b4a39281706f5e4d3c2b1a0")
    )
    assert "9f8e7d6c5b4a39281706f5e4d3c2b1a0" not in line


def test_text_format_still_redacts(valid_env: dict[str, str]) -> None:
    valid_env["LOG_FORMAT"] = "text"
    cfg = Config.load(env=valid_env)
    REDACTOR.register(SENTINEL)
    (line,) = _emit_and_capture(cfg.logging, lambda log: log.info("value %s", SENTINEL))
    assert SENTINEL not in line
    with pytest.raises(json.JSONDecodeError):
        json.loads(line)


# -- setup behaviour ---------------------------------------------------------------------------


def test_setup_is_idempotent(cfg: Config) -> None:
    setup_logging(cfg.logging)
    first = len(logging.getLogger("eko_provision").handlers)
    setup_logging(cfg.logging)
    setup_logging(cfg.logging)
    assert len(logging.getLogger("eko_provision").handlers) == first


def test_reset_removes_handlers(cfg: Config) -> None:
    setup_logging(cfg.logging)
    reset_logging()
    assert logging.getLogger("eko_provision").handlers == []


def test_log_dir_creates_a_file(valid_env: dict[str, str], tmp_path: Path) -> None:
    valid_env["LOG_DIR"] = str(tmp_path / "logs")
    cfg = Config.load(env=valid_env)
    setup_logging(cfg.logging)
    get_logger("test").info("to file")
    for handler in logging.getLogger("eko_provision").handlers:
        handler.flush()
    written = (tmp_path / "logs" / "provisioning.log").read_text(encoding="utf-8")
    assert "to file" in written


def test_get_logger_namespaces_under_the_root(cfg: Config) -> None:
    assert get_logger("db.mysql_client").name == "eko_provision.db.mysql_client"
    assert get_logger("eko_provision.already").name == "eko_provision.already"


def test_does_not_propagate_to_root(cfg: Config) -> None:
    setup_logging(cfg.logging)
    assert logging.getLogger("eko_provision").propagate is False
