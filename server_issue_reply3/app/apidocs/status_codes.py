"""Documented status codes the published bundle does not carry.

The EPS documentation bundle holds ten transaction codes. The Production API
Integration Guide documents several more in its own worked failure responses,
and they are the ones production tickets are actually about -- ``1297`` (user
not onboarded), ``346`` (service not activated), ``319`` (unknown initiator),
``461`` (generic failure whose real cause is in ``invalid_params``).

Without them the engine reports a bare number at ``UNCONFIRMED`` and can never
corroborate a cause an independent rule already proved. With them it can say
what the code means and, where the Guide connects a code to a field, raise the
confidence of a matching finding.

**Tagged ``BUSINESS_RULE``, not ``DOCUMENTATION``.** The Guide is Eko's own
document but it is not a page a partner can be linked to, and a finding should
be honest about which of those two it rests on.

Hand-maintained in ``config/production_status_codes.json`` and short-lived: when
a code reaches the published bundle, delete it from here. :func:`load` prefers
the published table wherever both describe the same code.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from app.apidocs.models import ErrorCodeTable, StatusCode
from app.domain.enums import RuleAuthority

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path("config/production_status_codes.json")


def load(path: Path | str = DEFAULT_PATH) -> ErrorCodeTable:
    """Read the table, or return an empty one.

    A missing or unreadable file is a degradation, never fatal: every finding it
    would have sharpened is still reported, just without the Guide's wording.
    """
    target = Path(path)
    if not target.exists():
        logger.info("no production status-code table at %s", target)
        return ErrorCodeTable()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("production status-code table at %s is unreadable: %s", target, exc)
        return ErrorCodeTable()
    return ErrorCodeTable(codes=tuple(_parse(raw)))


def field_map(path: Path | str = DEFAULT_PATH) -> dict[int, set[str]]:
    """Which proven fields each code corroborates, per the Guide.

    Only where the Guide *states* the connection -- ``319``'s own sample response
    carries ``invalid_params.initiator_id``. A code with no stated field
    corroborates nothing, which is the honest default: ``461`` appears with half
    a dozen different causes and connecting it to any one of them would dress a
    guess up as a confirmed finding.
    """
    target = Path(path)
    if not target.exists():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    mapping: dict[int, set[str]] = {}
    for entry in raw.get("codes", []):
        fields = entry.get("fields")
        if isinstance(entry.get("code"), int) and fields:
            mapping[entry["code"]] = set(fields)
    return mapping


def _parse(raw: Any) -> list[StatusCode]:
    if not isinstance(raw, dict):
        logger.warning("production status-code table must be a JSON object")
        return []
    parsed: list[StatusCode] = []
    for entry in raw.get("codes", []):
        if not isinstance(entry, dict):
            continue
        code = entry.get("code")
        scope = entry.get("scope")
        meaning = entry.get("meaning", "")
        if not isinstance(code, int) or scope not in ("http", "transaction"):
            logger.warning("skipping malformed status-code entry: %r", entry)
            continue
        parsed.append(
            StatusCode(
                code=code,
                scope=scope,
                meaning=str(meaning),
                informational=bool(entry.get("informational")),
                partner_note=str(entry.get("partner_note", "")),
                cause_in_response=bool(entry.get("cause_in_response")),
                # Every entry in this file is a hand transcription from the
                # Integration Guide's own worked failure responses. The file's
                # `_authority` key has said so since it was written; nothing
                # read it, so findings built on these codes cited
                # DOCUMENTATION and offered a doc page that does not carry them.
                authority=RuleAuthority.BUSINESS_RULE,
            )
        )
    return parsed
