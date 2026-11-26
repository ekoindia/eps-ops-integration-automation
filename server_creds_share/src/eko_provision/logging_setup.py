"""Structured logging: one JSON object per line, one line per stage transition.

The correlation id is the CSP code, carried in a ContextVar rather than threaded through every
signature -- a stage deep in the browser layer should not have to accept a ``csp_code`` argument
it does nothing with just so a log line can name it.

Redaction runs in a ``logging.Filter``, i.e. *before* formatting, over the message, the ``%s``
args, and every extra.  It then runs again over the finished JSON string.  Twice is deliberate:
the filter catches structured values, the second pass catches anything the formatter itself
introduced (a repr, an exception message).  INV-3 is not a place to be economical.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import logging.handlers
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final, TextIO

from .config import LoggingConfig
from .redact import REDACTOR

CSP_CODE: ContextVar[str | None] = ContextVar("csp_code", default=None)
STAGE: ContextVar[str | None] = ContextVar("stage", default=None)

#: LogRecord attributes that are not caller-supplied extras.  Anything outside this set was
#: passed via ``extra=`` and belongs at the top level of the JSON object.
_STANDARD: Final = frozenset(
    {
        "args", "asctime", "created", "exc_info", "exc_text", "filename", "funcName",
        "levelname", "levelno", "lineno", "module", "msecs", "message", "msg", "name",
        "pathname", "process", "processName", "relativeCreated", "stack_info", "taskName",
        "thread", "threadName",
    }
)

_LOGGER_NAME: Final = "eko_provision"
_CONFIGURED_MARKER: Final = "_eko_provision_configured"


class RedactionFilter(logging.Filter):
    """Scrub the record in place, before any formatter sees it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = REDACTOR.scrub(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: REDACTOR.scrub_obj(v) for k, v in record.args.items()}
            else:
                record.args = tuple(REDACTOR.scrub_obj(a) for a in record.args)
        for key, value in list(record.__dict__.items()):
            if key not in _STANDARD and not key.startswith("_"):
                record.__dict__[key] = REDACTOR.scrub_obj(value)
        if record.exc_text:
            record.exc_text = REDACTOR.scrub(record.exc_text)
        return True


class ContextFilter(logging.Filter):
    """Attach the correlation id and current stage from the ContextVars."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "csp_code", None) is None:
            record.csp_code = CSP_CODE.get()
        if getattr(record, "stage", None) is None:
            record.stage = STAGE.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": dt.datetime.fromtimestamp(record.created, tz=dt.UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "csp_code": getattr(record, "csp_code", None),
            "stage": getattr(record, "stage", None),
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD or key.startswith("_") or key in payload:
                continue
            payload[key] = value if _json_safe(value) else str(value)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        # Second pass: catches anything the formatter itself introduced.
        return REDACTOR.scrub(json.dumps(payload, default=str, ensure_ascii=False))


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        csp = getattr(record, "csp_code", None) or "-"
        stage = getattr(record, "stage", None) or "-"
        line = f"{record.levelname:<7} [{csp}/{stage}] {record.name}: {record.getMessage()}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return REDACTOR.scrub(line)


def setup_logging(cfg: LoggingConfig, stream: TextIO | None = None) -> None:
    """Configure the ``eko_provision`` logger.  Idempotent -- safe to call from every entrypoint.

    ``stream`` overrides the default stderr destination.  It exists so tests can assert on the
    exact bytes production writes, rather than reconstructing a handler and hoping it matches.
    """
    logger = logging.getLogger(_LOGGER_NAME)
    if getattr(logger, _CONFIGURED_MARKER, False):
        return

    logger.setLevel(cfg.level)
    # Ours is the only handler chain that should see these records; root may be noisy, and
    # under pytest the root logger carries the capture handler.
    logger.propagate = False

    formatter: logging.Formatter = JsonFormatter() if cfg.format == "json" else TextFormatter()
    filters = (ContextFilter(), RedactionFilter())

    handler = logging.StreamHandler(stream) if stream is not None else logging.StreamHandler()
    handler.setFormatter(formatter)
    for f in filters:
        handler.addFilter(f)
    logger.addHandler(handler)

    if cfg.dir is not None:
        cfg.dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            cfg.dir / "provisioning.log", maxBytes=10 * 1024 * 1024, backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        for f in filters:
            file_handler.addFilter(f)
        logger.addHandler(file_handler)

    setattr(logger, _CONFIGURED_MARKER, True)


def reset_logging() -> None:
    """Tear the configuration down.  For tests; production configures once."""
    logger = logging.getLogger(_LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    if hasattr(logger, _CONFIGURED_MARKER):
        delattr(logger, _CONFIGURED_MARKER)


def get_logger(name: str) -> logging.Logger:
    """Return a child of the configured logger.  ``name`` is usually ``__name__``."""
    if name == _LOGGER_NAME or name.startswith(f"{_LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{_LOGGER_NAME}.{name}")


@contextmanager
def request_context(csp_code: str, stage: str | None = None) -> Iterator[None]:
    """Bind the correlation id for the duration of one request."""
    csp_token = CSP_CODE.set(csp_code)
    stage_token = STAGE.set(stage)
    try:
        yield
    finally:
        CSP_CODE.reset(csp_token)
        STAGE.reset(stage_token)


def set_stage(stage: str | None) -> None:
    """Update the stage on the current context, without opening a new one."""
    STAGE.set(stage)


def _json_safe(value: object) -> bool:
    return isinstance(value, (str, int, float, bool, type(None), list, dict, tuple))
