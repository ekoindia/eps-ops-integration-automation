"""The execution policy: which endpoints we may call ourselves.

**One file, `config/execution_policy.json`, and nothing else decides it.** It
is keyed by ``METHOD /documented/path`` -- the bundle's own identity for an
endpoint -- so it copies no endpoint definition; a test binds every key to
exactly one `EndpointSpec`.

It is not in the MCP bundle because it is not documentation. The bundle says
nothing about pricing; the billing classification comes from the SimpliBank
code (`EPS_API_Billing_Map.html`), and the side-effect classification is a
human's review of what each call changes. Both are an Eko-internal *safety
policy* about our own automation.

**Fail closed, everywhere:**

* a missing file is an empty policy -- every endpoint is UNKNOWN, none runs;
* a malformed file, a duplicate key, an unknown field or a badly shaped key
  raises, the way a bad `.env` does. A policy that half-loaded is worse than
  none, because it looks like one;
* ``billing`` is FREE only if it is exactly the string ``"FREE"``, and
  ``side_effect`` is NONE only if it is exactly ``"NONE"``. ``"free"`` is not a
  spelling of FREE; it is a typo, and a typo is UNKNOWN;
* ``reviewed`` must be literally ``true``. An unreviewed entry is inert;
* nothing is ever inferred -- not from the HTTP method, not from the path, not
  from a neighbouring entry. A GET with no entry is UNKNOWN.

The version recorded against every probe is a hash of the file bytes. It is
deliberately **not** part of `config_digest`: a policy edit changes what may be
called, not what the documentation says, so it must not move every thread's
`diagnosis_id`. Only an actual probe result does that.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.domain.enums import BillingClass, SideEffect

DEFAULT_PATH = Path("config/execution_policy.json")

#: The profile names an entry may permit.
ENVIRONMENTS = frozenset({"staging", "production"})

#: Every field an entry may carry. Anything else is a typo in a safety file,
#: and a typo there must stop the run rather than be ignored.
_FIELDS = frozenset(
    {
        "name",
        "section",
        "billing",
        "billing_why",
        "side_effect",
        "retry_safe",
        "show_data",
        "environments",
        "reviewed",
        "why",
    }
)

_KEY = re.compile(r"(GET|POST|PUT|PATCH|DELETE) (/\S+)")


class PolicyError(ValueError):
    """The policy file is malformed. Raised at load, never swallowed."""


@dataclass(frozen=True, slots=True)
class PolicyEntry:
    method: str
    path: str
    billing: BillingClass
    side_effect: SideEffect
    reviewed: bool
    retry_safe: bool
    environments: frozenset[str]
    #: Whether a staging reply may print the response's ``data`` values. Only
    #: for pure reference lookups: every UAT partner shares one account, so a
    #: sender, recipient or transaction lookup can return another partner's
    #: test data. Production never prints ``data`` values whatever this says.
    show_data: bool = False
    name: str = ""
    billing_why: str = ""
    why: str = ""

    @property
    def key(self) -> str:
        return f"{self.method} {self.path}"

    @property
    def executable(self) -> bool:
        """Everything the *policy* requires. The gate adds the rest."""
        return (
            self.reviewed
            and self.billing is BillingClass.FREE
            and self.side_effect is SideEffect.NONE
            and bool(self.environments)
        )


@dataclass(frozen=True, slots=True)
class ExecutionPolicy:
    entries: dict[str, PolicyEntry]
    version: str
    source: str = ""

    @classmethod
    def empty(cls) -> ExecutionPolicy:
        return cls({}, version="empty")

    def entry_for(self, method: str | None, path: str | None) -> PolicyEntry | None:
        """The entry for exactly this documented method and path, or None.

        Exact match only. The caller passes the *documented* template
        (`EndpointSpec.path`), never the partner's URL, so there is nothing to
        normalise and nothing to guess.
        """
        if not method or not path:
            return None
        return self.entries.get(f"{method.upper()} {path}")

    def counts(self) -> dict[str, int]:
        values = self.entries.values()
        return {
            "entries": len(self.entries),
            "reviewed": sum(1 for e in values if e.reviewed),
            "free": sum(1 for e in values if e.billing is BillingClass.FREE),
            "charged": sum(1 for e in values if e.billing is BillingClass.CHARGED),
            "executable": sum(1 for e in values if e.executable),
        }


def _strict(enum: type, raw: Any, unknown: Any) -> Any:
    """The member whose value is exactly ``raw``, or ``unknown``."""
    if isinstance(raw, str):
        for member in enum:
            if raw == member.value:
                return member
    return unknown


def _entry(key: str, raw: Any) -> PolicyEntry:
    match = _KEY.fullmatch(key)
    if match is None:
        raise PolicyError(f"policy key {key!r} is not 'METHOD /path'")
    if not isinstance(raw, dict):
        raise PolicyError(f"policy entry {key!r} is not an object")
    unknown = set(raw) - _FIELDS
    if unknown:
        raise PolicyError(f"policy entry {key!r} has unknown field(s) {sorted(unknown)}")
    environments = raw.get("environments", [])
    if not isinstance(environments, list) or not all(
        isinstance(env, str) and env in ENVIRONMENTS for env in environments
    ):
        raise PolicyError(
            f"policy entry {key!r}: environments must be a list drawn from {sorted(ENVIRONMENTS)}"
        )
    entry = PolicyEntry(
        method=match.group(1),
        path=match.group(2),
        billing=_strict(BillingClass, raw.get("billing"), BillingClass.UNKNOWN),
        side_effect=_strict(SideEffect, raw.get("side_effect"), SideEffect.UNKNOWN),
        # `is True`, not truthiness: `"yes"` or `1` in a safety file is a
        # mistake to be read by a person, not a review.
        reviewed=raw.get("reviewed") is True,
        retry_safe=raw.get("retry_safe") is True,
        show_data=raw.get("show_data") is True,
        environments=frozenset(environments),
        name=str(raw.get("name", "")),
        billing_why=str(raw.get("billing_why", "")),
        why=str(raw.get("why", "")),
    )
    if entry.executable and entry.method != "GET":
        # A deliberate v1 fence. Every executable call is a GET, which carries
        # no body, so the form-versus-JSON question never arises. Allowing a
        # non-GET needs body construction designed first -- not a flag flipped.
        raise PolicyError(
            f"policy entry {key!r} is executable but not a GET; only GETs may run in v1"
        )
    return entry


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise PolicyError(f"duplicate key {key!r} in the execution policy")
        seen[key] = value
    return seen


def load(path: Path | str = DEFAULT_PATH) -> ExecutionPolicy:
    target = Path(path)
    if not target.exists():
        return ExecutionPolicy.empty()
    data = target.read_bytes()
    try:
        raw = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PolicyError(f"the execution policy is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), dict):
        raise PolicyError("the execution policy must be an object with an 'entries' object")
    entries = {key: _entry(key, value) for key, value in raw["entries"].items()}
    return ExecutionPolicy(
        entries=entries,
        version=hashlib.sha256(data).hexdigest()[:12],
        source=str(raw.get("source", "")),
    )
