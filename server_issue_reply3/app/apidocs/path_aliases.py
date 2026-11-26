"""Retired EPS paths, mapped onto the ones the bundle documents.

A partner calling an old URL used to resolve to no endpoint at all, and
resolving to nothing is not a neutral outcome: `METHOD.MATCH` goes silent
because it has no documented method to compare against, and every payload rule
goes silent because it has no parameter set. The reply that comes back is
noticeably thinner than the one a partner on the current path gets, and nothing
in it says why.

The published bundle has no previous-path concept -- no `deprecated`, no
`alias`, no `legacy` -- so when `docs/API_Integration_Guide.txt` was deleted on
2026-09-21 its 27 `previous_path` entries had nowhere to go. This is where they
went.

**An alias is consulted last and can never shadow a documented path.**
`EndpointRegistry.resolve_path` tries an exact match, a case-insensitive match
and its templates first; only when all three miss does it look here. So adding a
wrong alias cannot change the answer for any path the bundle actually carries.

**An alias makes a contract available. It does not assert that the old path is
dead.** Nothing here establishes whether these still route -- the Guide said one
thing, the bundle says another, and neither is a live check -- so no rule tells a
partner their path is wrong on the strength of this file. `URL.ENDPOINT` only
ever reports a path it could not place, and an aliased path *is* placed.

**Inert until `reviewed: true`, entry by entry**, the same gate
`config/field_expectations.json` uses. A wrong alias diagnoses a request against
the wrong contract and answers confidently about an API the partner never
called, which this project has done once already.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path("config/path_aliases.json")


@dataclass(frozen=True, slots=True)
class PathAlias:
    retired: str
    documented: str
    why: str


@dataclass(frozen=True, slots=True)
class PathAliasTable:
    #: Reviewed entries only, keyed on the normalised retired path.
    aliases: dict[str, PathAlias]
    #: Guide paths with no counterpart in the bundle. Carried for the record and
    #: for the MCP ask; nothing resolves through it.
    absent: tuple[str, ...] = ()
    #: Reviewed entries whose retired path carries a value, e.g. the v1
    #: `/user/services/user_code:{user_code}`. Tried only after `aliases`.
    templates: tuple[tuple[re.Pattern[str], PathAlias], ...] = ()

    def __len__(self) -> int:
        return len(self.aliases) + len(self.templates)

    def documented_for(self, path: str) -> str | None:
        if alias := self.aliases.get(path):
            return alias.documented
        for pattern, alias in self.templates:
            if pattern.match(path):
                return alias.documented
        return None


#: One ``{placeholder}`` in a retired path. Unlike the bundle's own templates it
#: may sit inside a segment: the v1 user-services path wrote `user_code:<code>`.
_PLACEHOLDER = re.compile(r"\{[^/{}]+\}")


def _template(retired: str) -> re.Pattern[str]:
    """A retired path with ``{params}`` compiled to match a real URL path.

    A placeholder matches one or more characters and never a ``/``, the same
    bound `registry._template_pattern` uses, so it cannot swallow a deeper path.
    """
    parts = _PLACEHOLDER.split(retired)
    return re.compile("^" + "[^/]+".join(re.escape(part) for part in parts) + "$", re.IGNORECASE)


def load(path: Path | str = DEFAULT_PATH, *, normalise=lambda value: value) -> PathAliasTable:
    """The reviewed aliases.

    A missing file means no aliases, which is exactly how this behaved before the
    file existed. A malformed one raises: a silently empty table would restore
    the thin-reply failure with nothing to show for it.

    ``normalise`` is injected rather than imported so this module stays free of
    `registry`, which imports it.
    """
    target = Path(path)
    if not target.exists():
        return PathAliasTable({})
    raw: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
    aliases: dict[str, PathAlias] = {}
    templates: list[tuple[re.Pattern[str], PathAlias]] = []
    for entry in raw.get("aliases", []):
        if not entry.get("reviewed"):
            continue
        retired = normalise(str(entry.get("from", "")))
        documented = normalise(str(entry.get("to", "")))
        if not retired or not documented or retired == documented:
            # Self-mapping is not an error -- an entry may exist only to record
            # that a document named the path -- but it resolves to nothing.
            continue
        alias = PathAlias(retired, documented, str(entry.get("why", "")))
        if _PLACEHOLDER.search(retired):
            templates.append((_template(retired), alias))
        else:
            aliases[retired] = alias
    absent = tuple(raw.get("_absent_from_the_bundle", {}).get("paths", ()))
    return PathAliasTable(aliases, absent, tuple(templates))
