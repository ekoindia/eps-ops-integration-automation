"""Grouping outcome codes into families, for one table on one screen.

The codes themselves are the pipeline's vocabulary and `runlog.MEANINGS` owns
their sentences. What is added here is only the grouping a dashboard needs to
colour a row, and it is derived from the prefix rather than listed: the
`withheld_*` names are themselves derived from `SendDecision` -- `test_runlog`
walks the enum -- so a hand-kept list here would go stale the day a new send
block is added, silently, and the new code would render as "other".
"""

from __future__ import annotations

from dataclasses import dataclass

from app.observability.runlog import MEANINGS, meaning

#: Prefix -> family. Order matters only in that the longest distinct prefix is
#: matched first; the codes share no ambiguous prefix today.
#:
#: `information_` earns its place rather than falling into `other`: an ask is
#: outbound mail that carries no answer, which is neither a reply nor a refusal,
#: and its four codes were 4 of the 5 real codes `other` used to swallow.
_FAMILIES: tuple[tuple[str, str], ...] = (
    ("skipped_", "skipped"),
    ("refused_", "refused"),
    ("withheld_", "withheld"),
    ("information_", "information"),
    ("send_", "send"),
    ("closed_", "closed"),
)

#: Codes that carry no underscore and so cannot be reached by a prefix.
#: `drafted` is here because it is 62 of 109 rows on the live box -- the largest
#: bucket in the store, and until 2026-09-18 it had no family a filter could
#: name.
_EXACT: dict[str, str] = {"sent": "sent", "failed": "failed", "drafted": "drafted"}

#: The honest fallback: a code this service's vocabulary has never heard of.
OTHER = "other"


def family(outcome: str) -> str:
    """Which group a code belongs to: the one word a table colours a row by."""
    if outcome in _EXACT:
        return _EXACT[outcome]
    for prefix, name in _FAMILIES:
        if outcome.startswith(prefix):
            return name
    # Anything the vocabulary does not name. Honest where inventing a family
    # would not be -- and, since `filter_for` below, still filterable.
    return OTHER


def families() -> list[str]:
    """Every family a `?family=` filter may name, `other` included.

    Derived from the catalogue rather than listed, so `/meta` and the filter
    cannot disagree about what exists: a UI that offers a value the filter then
    refuses is a broken affordance one layer up from a broken query.
    """
    names = {entry["family"] for entry in catalogue()} | set(_EXACT.values()) | {OTHER}
    return sorted(names)


@dataclass(frozen=True, slots=True)
class FamilyFilter:
    """How one family becomes a ``WHERE``, for `StateStore.list_processed`."""

    outcome: str | None = None
    prefix: str | None = None
    #: For `other`: everything that is NOT one of the known shapes.
    not_prefixes: tuple[str, ...] = ()
    not_in: tuple[str, ...] = ()


def filter_for(name: str) -> FamilyFilter:
    """The filter for one family. Raises ``KeyError`` for a name that is not one.

    `other` is a **complement**, not a prefix, and that is the whole reason this
    exists. It used to fall through every branch in the router and leave both
    the exact filter and the prefix unset -- so `?family=other` returned an
    unfiltered page carrying the full total, which looks exactly like a filtered
    one. Refusing an unknown name here is the same rule one step further on.
    """
    if name in _EXACT.values():
        exact = next(code for code, fam in _EXACT.items() if fam == name)
        return FamilyFilter(outcome=exact)
    for prefix, family_name in _FAMILIES:
        if family_name == name:
            return FamilyFilter(prefix=prefix.rstrip("_"))
    if name == OTHER:
        return FamilyFilter(
            not_prefixes=tuple(prefix.rstrip("_") for prefix, _ in _FAMILIES),
            not_in=tuple(_EXACT),
        )
    raise KeyError(name)


def catalogue() -> list[dict[str, str]]:
    """Every outcome this service can record, with its sentence and family."""
    return [
        {"code": code, "meaning": meaning(code), "family": family(code)}
        for code in sorted(MEANINGS)
    ]
