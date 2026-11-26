"""What came back, before anyone asks what it means.

Transport-level only. Whether the envelope reports a business success or a
documented failure is decided in `app/diagnosis/probe.py`, against the
endpoint's own response table -- one owner for business meaning, the same one
that judges a response the partner pasted.

Also where the envelope is **cut down** before it is stored or shown:

* everything passes through `masking.redact`;
* only the envelope keys are kept, and `data` is reduced to its key names --
  always in production, and on staging unless the policy entry's `show_data`
  says the endpoint is a pure reference lookup. A lookup can return a
  customer's name and KYC status -- on staging, possibly another partner's,
  since every UAT partner shares one account -- and a reply-all mail and our
  own database are both the wrong place for either.
"""

from __future__ import annotations

import json
from typing import Any

from app.config.masking import redact
from app.domain.enums import TransportClass
from app.execution.transport import RawResult

#: The keys an EPS envelope carries. Production shows these and nothing else.
ENVELOPE_KEYS = ("status", "response_type_id", "response_status_id", "message", "invalid_params")

#: Lifted from `scripts/probe_staging.py`: an envelope that means the upstream
#: provider is failing, not that the request is wrong.
DEGRADED_MARKERS = (
    "technical difficulties",
    "something went wrong",
    "try after some time",
    "try again after some time",
    "unable to process",
    "service unavailable",
    "internal error",
)

#: Printed response cap, in characters.
SHOWN_LIMIT = 4000


def classify(raw: RawResult) -> tuple[TransportClass, dict[str, Any] | None]:
    """The transport class and, where there is one, the parsed JSON object."""
    if raw.failure is not None:
        return raw.failure, None
    if raw.truncated:
        return TransportClass.TRUNCATED, None
    text = raw.body.decode("utf-8", errors="replace").strip()
    if raw.status in (401, 403):
        return TransportClass.HTTP_AUTH_REFUSED, _parsed(text)
    if not text:
        return (TransportClass.HTTP_ERROR if (raw.status or 0) >= 400 else TransportClass.EMPTY), None
    payload = _parsed(text)
    if payload is None:
        return (
            TransportClass.HTTP_ERROR if (raw.status or 0) >= 400 else TransportClass.NOT_JSON
        ), None
    if (raw.status or 0) >= 500:
        return TransportClass.HTTP_ERROR, payload
    if "status" not in payload and "response_type_id" not in payload:
        return (
            TransportClass.HTTP_ERROR if (raw.status or 0) >= 400 else TransportClass.UNEXPECTED_SHAPE
        ), payload
    message = str(payload.get("message", "")).lower()
    if any(marker in message for marker in DEGRADED_MARKERS):
        return TransportClass.UPSTREAM_DEGRADED, payload
    return TransportClass.RESPONDED, payload


def _parsed(text: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _redacted(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {str(k): _redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redacted(v) for v in value]
    return value


def reduce(
    payload: dict[str, Any] | None, *, production: bool, show_data: bool = False
) -> dict[str, Any]:
    """The envelope we keep and show. Redacted, and cut to the envelope unless
    this is staging **and** the policy entry says its ``data`` may be shown.

    The result is round-tripped through sorted JSON, so the first call and a
    later reuse of the stored copy are the same value -- nested key order
    included. A dict in server order hashed differently from the same dict
    reloaded, and moved the thread's ``diagnosis_id`` on its second run.
    """
    if not payload:
        return {}
    if not production and show_data:
        return _canonical(_redacted(payload))
    kept = {k: _redacted(payload[k]) for k in ENVELOPE_KEYS if k in payload}
    data = payload.get("data")
    if isinstance(data, dict):
        kept["data"] = {"keys": sorted(str(k) for k in data)}
    elif isinstance(data, list):
        kept["data"] = {"rows": len(data)}
    return _canonical(kept)


def _canonical(value: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(value, sort_keys=True, ensure_ascii=False))


def shown(envelope: dict[str, Any]) -> str:
    """The response as a reply prints it: pretty, sorted, capped."""
    if not envelope:
        return ""
    text = json.dumps(envelope, indent=2, sort_keys=True, ensure_ascii=False)
    if len(text) > SHOWN_LIMIT:
        text = text[:SHOWN_LIMIT].rstrip() + "\n  ... (truncated)"
    return text
