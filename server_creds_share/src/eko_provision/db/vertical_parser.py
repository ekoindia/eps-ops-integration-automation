"""Parse MySQL's vertical (``\\G`` / ``--vertical``) output.

Only the ``DB_TRANSPORT=shell`` fallback needs this -- the default tunnel transport gets real
dict rows from PyMySQL and never comes near it.  It exists because the fallback has to work on a
bastion that forbids TCP forwarding, and because the manual process this replaces is expressed in
``\\G`` output, so being able to parse a pasted transcript is genuinely useful.

The subtle case, and the reason this is a module rather than three lines of ``split(":")``: a
value may itself contain newlines.  ``DisplayName`` is a ``varchar(400)`` filled in by humans,
and a stray newline in it turns the next line of output into something that looks like a new
field but is not.  Continuation lines are therefore appended to the previous value rather than
parsed as a new one.
"""

from __future__ import annotations

import re
from typing import Final

#: The separator MySQL prints between rows: "*************************** 1. row ***********…"
_ROW_SEPARATOR: Final = re.compile(r"^\*+\s*\d+\.\s*row\s*\*+\s*$", re.M)

#: "col: value".  The column name cannot contain a colon or leading whitespace beyond padding,
#: which is what distinguishes a real field line from a continuation line.
_FIELD: Final = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_$]*):\s?(.*)$")

#: Footers MySQL appends that are not data.
_FOOTER: Final = re.compile(
    r"^\s*(?:\d+\s+rows?\s+in\s+set.*|Empty\s+set.*|Query\s+OK.*|ERROR\s+\d+.*)$", re.I
)

#: MySQL's client renders SQL NULL as this bare token in vertical output.
_NULL_TOKEN: Final = "NULL"


def parse_vertical(output: str) -> list[dict[str, str | None]]:
    """Return one dict per row.  ``NULL`` becomes ``None``; every other value stays a string.

    An empty result set yields ``[]`` rather than raising -- "zero rows" is a legitimate answer
    that the caller turns into a quarantine, and conflating it with a parse failure would lose
    that distinction.
    """
    if not output or not output.strip():
        return []

    text = output.replace("\r\n", "\n").replace("\r", "\n")

    # Everything before the first row separator is a banner, a warning, or the echoed query.
    blocks = _ROW_SEPARATOR.split(text)
    if len(blocks) < 2:
        return []

    rows: list[dict[str, str | None]] = []
    for block in blocks[1:]:
        row = _parse_block(block)
        if row:
            rows.append(row)
    return rows


def _parse_block(block: str) -> dict[str, str | None]:
    row: dict[str, str | None] = {}
    current: str | None = None

    for line in block.split("\n"):
        if _FOOTER.match(line):
            # A footer ends the final row; anything after it is not data.
            break
        match = _FIELD.match(line)
        if match is not None:
            current = match.group(1)
            value = match.group(2)
            row[current] = None if value.strip() == _NULL_TOKEN else value.rstrip()
            continue
        if current is not None and line.strip():
            # A continuation of a multi-line value. Preserve the newline: the value really did
            # contain one, and collapsing it would silently corrupt a DisplayName.
            existing = row.get(current) or ""
            row[current] = f"{existing}\n{line.rstrip()}"

    return row


def single_row(output: str) -> dict[str, str | None] | None:
    """Return the only row, ``None`` if there were none.

    Raises ``ValueError`` on more than one, because "which of these two partners did you mean"
    is not a question this layer may answer -- the caller turns it into a quarantine (INV-4).
    """
    rows = parse_vertical(output)
    if not rows:
        return None
    if len(rows) > 1:
        raise ValueError(f"expected at most one row, got {len(rows)}")
    return rows[0]
