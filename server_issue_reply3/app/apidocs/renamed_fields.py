"""Request fields whose real name differs from the published one (2026-10-11).

Owner decision 2026-10-11: Claude answers only from the eps MCP, so the
corrections the MCP gets wrong live here instead, in deterministic code, as
reviewed business rules (`config/business_rules.json`).

`pan-advanced` documents the PAN field as ``pan``; the API reads
``pan_number`` and answers ``pan`` with ``pan_missing`` (tested 2026-09-24).
The diagnosis rules and the sample cURL both read this table, so the bot
never tells a partner to send the field the API ignores.
"""

from __future__ import annotations

#: The name the API actually reads for the PAN on `pan-advanced`.
PAN_ADVANCED_PAN_FIELD = "pan_number"

#: endpoint slug -> {documented name: name the API reads}
RENAMED_FIELDS: dict[str, dict[str, str]] = {
    "pan-advanced": {"pan": PAN_ADVANCED_PAN_FIELD},
}


def real_names(slug: str) -> dict[str, str]:
    return RENAMED_FIELDS.get(slug, {})
