"""Per-field expectations derived from the documentation, and reviewed by hand.

The engine has always read ``required``, ``type`` and a "max N characters"
regex. It never read the **example values**, and all 377 documented request
params carry one -- a specimen of a correct value, and the only
machine-readable statement of a field's shape.

That gap cost a real ticket six days. A partner sent
``state_id: "Madhya Pradesh"`` where the numeric id from *Get States* was
wanted; the API answered ``461 "Failed! Please try after some time"``, which
names nothing; and every check the engine ran passed, because none of them knew
what a ``state_id`` looks like.

**Entries fire only when ``reviewed`` is true, and that gate is the design.**
``scripts/derive_field_expectations.py`` proposes from prose and examples, which
is exactly how an invented constraint reaches a partner -- and CLAUDE.md's
standing rule is that an invented rule in a support reply is worse than no rule
at all. The first derivation proposed 266 entries and four of the first ten were
wrong. After narrowing it proposes 32, of which one is rejected on review; the
rejections and the reasons live in the file itself, so a later pass can see what
was considered and declined rather than re-deriving it.

Four shapes, all narrow:

``lookup_id``  must be the numeric id from a named API, never the label. The
               API has to resolve in the registry, or we cannot hand the
               partner a call to make
``digits``     exactly N digits, where the documentation states N *and* the
               example is all digits
``length``     exactly N characters, where the documentation says so. A stated
               *maximum* is not this -- ``PAYLOAD.CONSTRAINT`` owns those
``latlong``    two comma-separated decimals

A free-text field yields nothing. ``modelname``'s documented example is
``Morpho 1300E3`` and a partner's working value is ``MANTRA``; absence of a
documented pattern is not evidence a value is wrong, and reading it that way is
a mistake this project has already made once.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path("config/field_expectations.json")

SHAPES = frozenset({"lookup_id", "digits", "length", "latlong"})


@dataclass(frozen=True, slots=True)
class FieldExpectation:
    """One reviewed expectation for one field of one endpoint."""

    endpoint: str
    #: Path to the value, so a leaf inside a documented object is reachable:
    #: ``("office_address", "state_id")``.
    path: tuple[str, ...]
    shape: str
    length: int | None = None
    lookup_api: str = ""
    #: Why the derivation proposed it, carried through for the reviewer.
    why: str = ""

    @property
    def label(self) -> str:
        return ".".join(self.path)


@dataclass(frozen=True, slots=True)
class FieldExpectationTable:
    expectations: tuple[FieldExpectation, ...] = ()
    _by_endpoint: dict[str, tuple[FieldExpectation, ...]] = field(
        default_factory=dict, repr=False, compare=False
    )

    @classmethod
    def of(cls, expectations: tuple[FieldExpectation, ...]) -> FieldExpectationTable:
        grouped: dict[str, list[FieldExpectation]] = {}
        for expectation in expectations:
            grouped.setdefault(expectation.endpoint, []).append(expectation)
        return cls(
            expectations=expectations,
            _by_endpoint={k: tuple(v) for k, v in grouped.items()},
        )

    def for_endpoint(self, documented_path: str) -> tuple[FieldExpectation, ...]:
        """Reviewed expectations for this documented path, in stable order.

        Keyed on the **documented** path -- the one carrying ``{user_code}`` --
        because that is what the table records and what the registry resolves a
        real URL to.
        """
        return self._by_endpoint.get(documented_path, ())

    def __len__(self) -> int:
        return len(self.expectations)


def load(path: Path | str = DEFAULT_PATH) -> FieldExpectationTable:
    """Read the reviewed expectations, or return an empty table.

    A missing or unreadable file is a degradation and never fatal: every other
    finding still reports, and the engine simply says less. Unreviewed entries
    are dropped here rather than filtered later, so no caller can reach one.
    """
    target = Path(path)
    if not target.exists():
        logger.info("no field-expectation table at %s", target)
        return FieldExpectationTable()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("field-expectation table at %s is unreadable: %s", target, exc)
        return FieldExpectationTable()
    return FieldExpectationTable.of(tuple(_parse(raw)))


def _parse(raw: Any) -> list[FieldExpectation]:
    if not isinstance(raw, dict):
        logger.warning("field-expectation table must be a JSON object")
        return []
    parsed: list[FieldExpectation] = []
    skipped = 0
    for entry in raw.get("fields", []):
        if not isinstance(entry, dict):
            continue
        if not entry.get("reviewed"):
            skipped += 1
            continue
        endpoint = entry.get("endpoint")
        path = entry.get("path")
        shape = entry.get("shape")
        if not isinstance(endpoint, str) or not endpoint:
            logger.warning("skipping field expectation with no endpoint: %r", entry)
            continue
        if not isinstance(path, list) or not path or not all(isinstance(p, str) for p in path):
            logger.warning("skipping field expectation with a bad path: %r", entry)
            continue
        if shape not in SHAPES:
            logger.warning("skipping field expectation with unknown shape %r", shape)
            continue
        length = entry.get("length")
        if length is not None and (not isinstance(length, int) or length < 1):
            # A length of zero reached this file once, from a pattern that
            # matched the `0` inside "max 100 characters". Refuse it here too:
            # a rule asserting "exactly 0 characters" would fire on every value.
            logger.warning("skipping field expectation with a bad length: %r", entry)
            continue
        if shape == "lookup_id" and not entry.get("lookup_api"):
            logger.warning("skipping lookup_id expectation with no API named: %r", entry)
            continue
        parsed.append(
            FieldExpectation(
                endpoint=endpoint,
                path=tuple(path),
                shape=shape,
                length=length,
                lookup_api=str(entry.get("lookup_api", "")),
                why=str(entry.get("why", "")),
            )
        )
    if skipped:
        logger.info("%d field expectation(s) await review and are inert", skipped)
    return parsed
