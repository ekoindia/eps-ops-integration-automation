"""Structured logging.

One JSON object per event, correlated by thread and diagnosis, so a reviewer can
answer "why did this ticket get this reply?" from the log alone. Secrets are
masked by a filter as well as by the ``Secret`` type -- defence in depth,
because a log line is the easiest place for a credential to escape.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.config.masking import SecretMaskingFilter, redact

#: Where :func:`event` stashes its fields, out of reach of LogRecord's own names.
_FIELDS = "event_fields"

_RESERVED = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename", "module",
    "exc_info", "exc_text", "stack_info", "lineno", "funcName", "created", "msecs",
    "relativeCreated", "thread", "threadName", "processName", "process", "taskName",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED or key == _FIELDS or key.startswith("_"):
                continue
            payload[key] = redact(str(value)) if isinstance(value, str) else value
        for key, value in getattr(record, _FIELDS, {}).items():
            payload[key] = redact(str(value)) if isinstance(value, str) else value
        if record.exc_info:
            payload["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure(level: str = "INFO", *, json_output: bool = True) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        JsonFormatter() if json_output else logging.Formatter("%(levelname)s %(name)s %(message)s")
    )
    handler.addFilter(SecretMaskingFilter())
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))


def event(logger: logging.Logger, name: str, /, **fields: Any) -> None:
    """Emit one structured event.

    The two positional parameters are positional-only, so a field may be called
    ``logger`` or ``name`` without colliding with them.

    Fields are nested under a single key rather than spread across ``extra``.
    Spreading them collides with ``LogRecord``'s own attributes -- and
    ``logging`` raises ``KeyError: Attempt to overwrite 'filename'`` rather than
    ignoring it, so an event named after an ordinary thing like a filename takes
    down the run. Nesting makes the whole namespace safe by construction.
    """
    logger.info(name, extra={"event": name, _FIELDS: fields})
