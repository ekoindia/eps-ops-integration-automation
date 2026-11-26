"""The register of EPS facts that no document backs any more.

`docs/API_Integration_Guide.txt` was Eko's own production guide and the second
source of truth until 2026-09-21. Deleting it did not make the facts it carried
untrue -- the eKYC ``wadh``, the production port, the multipart part name and the
rest are still correct and still stated to partners. It made them *unsourced*,
which is a different and quieter problem: a value with no provenance is one
nobody can check, and the first person to doubt it has nowhere to look.

**This module reads a register, not a configuration.** Nothing here changes a
verdict and the engine reads no value from it. The values stay in the modules
that use them; `config/business_rules.json` records what each one is, what
established it, and whether it should be pushed upstream into the published
bundle. `tests/unit/test_business_rules.py` then asserts the two agree, so the
register cannot quietly describe a constant the code no longer holds.

Two things it is deliberately not:

* **Not a second source of truth.** Every finding resting on one of these facts
  carries `BUSINESS_RULE`, never `DOCUMENTED` -- citing the documentation for a
  value it does not contain would be a false citation, which is the rule
  `config/endpoint_field_values.json` already follows.
* **Not a home for the values.** Moving a module constant into a runtime file
  read would push config loading into `app/diagnosis/`, which
  `tests/unit/test_import_boundary.py` exists to keep out, and would buy nothing:
  these facts change on the timescale of a document revision, not a deployment.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path("config/business_rules.json")


@dataclass(frozen=True, slots=True)
class BusinessRule:
    """One fact, and where it came from."""

    id: str
    fact: str
    #: The literal, where it is short and safe to restate. ``None`` for a fact
    #: that is a behaviour rather than a value ("production accepts form-encoded").
    value: str | None
    #: Where the value actually lives, as ``path::SYMBOL`` where it is a module
    #: constant the drift test can reach, or prose where it is not.
    lives_in: str
    established_by: str
    #: A date only where one is genuinely known. Most of these predate the
    #: Guide's deletion by an unrecorded margin, and inventing a date would make
    #: the register less trustworthy than admitting the gap.
    established_on: str | None
    predates_the_deletion: bool
    #: Whether this should be pushed into `@ekoindia/eps-context-mcp` so the
    #: entry can be deleted.
    mcp_ask: bool

    @property
    def bindable(self) -> tuple[str, str] | None:
        """``(module, symbol)`` where the drift test can reach the constant."""
        if "::" not in self.lives_in or self.value is None:
            return None
        path, symbol = self.lives_in.split("::", 1)
        if "," in symbol or not path.endswith(".py"):
            return None
        return path[: -len(".py")].replace("/", "."), symbol


@dataclass(frozen=True, slots=True)
class BusinessRuleRegister:
    rules: tuple[BusinessRule, ...] = ()

    def __len__(self) -> int:
        return len(self.rules)

    def by_id(self, rule_id: str) -> BusinessRule | None:
        return next((rule for rule in self.rules if rule.id == rule_id), None)

    @property
    def mcp_asks(self) -> tuple[BusinessRule, ...]:
        """The entries that should stop needing this file."""
        return tuple(rule for rule in self.rules if rule.mcp_ask)


def load(path: Path | str = DEFAULT_PATH) -> BusinessRuleRegister:
    """The register, or an empty one.

    A missing file is not an error: this is documentation of provenance, and a
    checkout without it still diagnoses exactly as it did. What is an error is a
    file that will not parse -- that means somebody edited it and the register is
    now silently smaller than they think.
    """
    target = Path(path)
    if not target.exists():
        return BusinessRuleRegister()
    raw = json.loads(target.read_text(encoding="utf-8"))
    return BusinessRuleRegister(tuple(_parse(entry) for entry in raw.get("rules", [])))


def _parse(raw: dict[str, Any]) -> BusinessRule:
    return BusinessRule(
        id=str(raw.get("id", "")),
        fact=str(raw.get("fact", "")),
        value=raw.get("value"),
        lives_in=str(raw.get("lives_in", "")),
        established_by=str(raw.get("established_by", "")),
        established_on=raw.get("established_on"),
        predates_the_deletion=bool(raw.get("predates_the_deletion")),
        mcp_ask=bool(raw.get("mcp_ask")),
    )
