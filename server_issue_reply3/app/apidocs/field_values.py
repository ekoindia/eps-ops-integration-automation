"""Values a field is known to accept, and other known causes of one status code.

Sibling of :mod:`app.apidocs.field_expectations`, and the two answer different
questions. That one asks *what shape does the documentation say this value
has?* and is derived from the bundle. This one asks *what does the API actually
take?*, and it cannot be derived from anything -- the whole reason an entry
exists is that the documented example is not the answer.

The ticket it was written for: a partner blocked in UAT on
``461 invalid_params {"modelname": "Incorrect model name"}``, who had already
tried our documented example and three spellings around it, and asked which
value is whitelisted. ``PAYLOAD.API_REJECTED_FIELD`` reported the field the API
named -- correctly, and then had nothing to say about it but "please correct
it", which is the partner's own error message handed back. The answer was known
and written down in prose; it was not anywhere the drafter could read.

**An entry is inert until ``reviewed`` is true, and the gate is the design.**
Everything here is a value a reply states as *correct*, so a plausible-looking
guess is a confident wrong answer carrying the authority of support. This
project has read absence of documentation as evidence of a wrong value three
times (``MANTRA``, ``IDFB``, ``MFS110``); an invented accepted value is the same
mistake pointing the other way.

``also_check`` is deliberately the weakest thing in the file. It carries other
known causes of one status on one endpoint, reported ``UNCONFIRMED`` so it
renders under "we could not verify" rather than as a numbered correction --
``config/production_status_codes.json`` says 461 corroborates nothing, and that
stands. ``owned_when`` names the request fields whose presence means a real rule
can judge the thing properly, and the entry stays silent then: one symptom with
two owners is how a partner is sent in two directions at once.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path("config/endpoint_field_values.json")


@dataclass(frozen=True, slots=True)
class AcceptedValues:
    """What one field of one endpoint is known to accept, or known to refuse.

    Either half may be empty and the two are independently useful, which is the
    reason they share one entry rather than living in two files:

    * ``accepted`` present -- ``PAYLOAD.KNOWN_VALUE`` can answer the ticket;
    * ``documented_example_rejected`` present -- ``PAYLOAD.DOCUMENTED_EXAMPLE_
      REJECTED`` can say the fault is ours;
    * ``documented_example_rejected`` **without** ``accepted`` -- we know our
      page is wrong and cannot say what works, which is what makes the
      drafter's our-end refusal reachable. That is a real state, not an
      unfinished entry.
    """

    endpoint: str
    field_name: str
    #: Every value observed to work, possibly none.
    accepted: tuple[str, ...] = ()
    #: Partner-facing prose for `PAYLOAD.KNOWN_VALUE`. Required whenever
    #: ``accepted`` is non-empty, because neither sentence can be generated from
    #: a value list without inventing the reason it is the answer.
    explanation: str = ""
    solution: str = ""
    #: The value the *documentation* prescribes and the API refuses.
    #:
    #: **Reviewed rather than inferred, and the golden suite is why.** The first
    #: cut of this compared the rejected value against the endpoint spec's own
    #: ``example`` for any field on any endpoint, needing no config at all --
    #: and it fired on `prod_029`, where a partner sent `pan: ABCDE1234F` to the
    #: PAN-verification API and got "The pan format is invalid.". That example
    #: is a specimen of the *shape*; it is nobody's PAN and was never meant to
    #: verify. For a field carrying the partner's own data -- a PAN, an Aadhaar,
    #: a mobile, an account number -- the documented example working is not a
    #: promise the documentation makes, so a rejection says nothing about our
    #: page. Which fields are the other kind cannot be read off the bundle, so a
    #: person decides, here.
    documented_example_rejected: str = ""
    #: How the accepted values were established. Operator-facing, never sent.
    evidence: str = ""
    since: str = ""

    @property
    def stated(self) -> str:
        """The accepted values as a reply prints them."""
        return ", ".join(self.accepted)

    def permits(self, value: str) -> bool:
        """Whether this value is one of the accepted ones.

        Case-insensitively, and that is a deliberate widening rather than a
        looseness: the one entry this file opened with is a device brand, and a
        partner writing ``Mantra`` where ``MANTRA`` is on record has not made
        the mistake this rule reports. A rule using it must still only ever
        *withhold* a finding on the strength of it -- an accepted value is
        evidence the field is fine, never evidence it is wrong.
        """
        folded = value.strip().casefold()
        return any(candidate.casefold() == folded for candidate in self.accepted)


@dataclass(frozen=True, slots=True)
class AlsoCheck:
    """Another known cause of one status code on one endpoint."""

    endpoint: str
    status: int
    #: What to call it in the reply. A field path, or a name for the shape of
    #: the request where no single field is at fault (``form-data``).
    field_name: str
    summary: str
    detail: str = ""
    #: Request fields whose presence means a real rule can judge this properly.
    #: A ``header:`` prefix names a header rather than a body field.
    owned_when: tuple[str, ...] = ()
    since: str = ""

    @property
    def stated(self) -> str:
        return f"{self.summary} {self.detail}".strip() if self.detail else self.summary


@dataclass(frozen=True, slots=True)
class FieldValueTable:
    values: tuple[AcceptedValues, ...] = ()
    checks: tuple[AlsoCheck, ...] = ()
    _by_field: dict[tuple[str, str], AcceptedValues] = field(
        default_factory=dict, repr=False, compare=False
    )
    _by_status: dict[tuple[str, int], tuple[AlsoCheck, ...]] = field(
        default_factory=dict, repr=False, compare=False
    )

    @classmethod
    def of(
        cls, values: tuple[AcceptedValues, ...], checks: tuple[AlsoCheck, ...]
    ) -> FieldValueTable:
        grouped: dict[tuple[str, int], list[AlsoCheck]] = {}
        for check in checks:
            grouped.setdefault((check.endpoint, check.status), []).append(check)
        return cls(
            values=values,
            checks=checks,
            _by_field={(v.endpoint, v.field_name): v for v in values},
            _by_status={k: tuple(v) for k, v in grouped.items()},
        )

    def accepted_for(self, documented_path: str, field_name: str) -> AcceptedValues | None:
        """What this field accepts, or None.

        Keyed on the **documented** path -- the one carrying ``{user_code}`` --
        because that is what the table records and what the registry resolves a
        real URL to. Same key as `FieldExpectationTable.for_endpoint`.
        """
        return self._by_field.get((documented_path, field_name))

    def also_check(self, documented_path: str, status: int) -> tuple[AlsoCheck, ...]:
        return self._by_status.get((documented_path, status), ())

    def __len__(self) -> int:
        return len(self.values) + len(self.checks)


def load(path: Path | str = DEFAULT_PATH) -> FieldValueTable:
    """Read the reviewed entries, or return an empty table.

    A missing or unreadable file is a degradation and never fatal, exactly as
    it is for the expectation table: every other finding still reports and the
    engine simply says less. Unreviewed entries are dropped here rather than
    filtered later, so no caller can reach one.
    """
    target = Path(path)
    if not target.exists():
        logger.info("no endpoint field-value table at %s", target)
        return FieldValueTable()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("endpoint field-value table at %s is unreadable: %s", target, exc)
        return FieldValueTable()
    values, checks, skipped = _parse(raw)
    if skipped:
        logger.info("%d field-value entr(ies) await review and are inert", skipped)
    return FieldValueTable.of(tuple(values), tuple(checks))


def _parse(raw: Any) -> tuple[list[AcceptedValues], list[AlsoCheck], int]:
    if not isinstance(raw, dict):
        logger.warning("endpoint field-value table must be a JSON object")
        return [], [], 0
    endpoints = raw.get("endpoints")
    if not isinstance(endpoints, dict):
        return [], [], 0

    values: list[AcceptedValues] = []
    checks: list[AlsoCheck] = []
    skipped = 0
    # Sorted, so the table's order does not depend on the file's and two
    # machines reading one file build the same table.
    for endpoint in sorted(endpoints):
        entry = endpoints[endpoint]
        if not isinstance(entry, dict):
            continue
        fields = entry.get("fields")
        if isinstance(fields, dict):
            for field_name in sorted(fields):
                parsed, was_skipped = _accepted(endpoint, field_name, fields[field_name])
                skipped += was_skipped
                if parsed is not None:
                    values.append(parsed)
        for candidate in entry.get("also_check", []) or ():
            parsed_check, was_skipped = _also_check(endpoint, candidate)
            skipped += was_skipped
            if parsed_check is not None:
                checks.append(parsed_check)
    return values, checks, skipped


def _accepted(
    endpoint: str, field_name: str, entry: Any
) -> tuple[AcceptedValues | None, int]:
    if not isinstance(entry, dict):
        return None, 0
    if not entry.get("reviewed"):
        return None, 1
    accepted = entry.get("accepted") or ()
    if not isinstance(accepted, list | tuple) or not all(
        isinstance(v, str) and v.strip() for v in accepted
    ):
        logger.warning(
            "skipping field-value entry for %s.%s with a non-string value",
            endpoint,
            field_name,
        )
        return None, 0
    rejected = str(entry.get("documented_example_rejected", "")).strip()
    explanation = str(entry.get("explanation", "")).strip()
    solution = str(entry.get("solution", "")).strip()
    if not accepted and not rejected:
        # Neither half. Nothing here for either rule to say -- a note somebody
        # left half-written, not a fact.
        logger.warning(
            "skipping field-value entry for %s.%s: no accepted values and no "
            "rejected documented example",
            endpoint,
            field_name,
        )
        return None, 0
    if accepted and (not explanation or not solution):
        logger.warning(
            "skipping field-value entry for %s.%s with no explanation or solution",
            endpoint,
            field_name,
        )
        return None, 0
    return (
        AcceptedValues(
            endpoint=endpoint,
            field_name=field_name,
            accepted=tuple(v.strip() for v in accepted),
            explanation=explanation,
            solution=solution,
            documented_example_rejected=rejected,
            evidence=str(entry.get("evidence", "")).strip(),
            since=str(entry.get("since", "")).strip(),
        ),
        0,
    )


def _also_check(endpoint: str, entry: Any) -> tuple[AlsoCheck | None, int]:
    if not isinstance(entry, dict):
        return None, 0
    if not entry.get("reviewed"):
        return None, 1
    status = entry.get("status")
    field_name = entry.get("field")
    summary = str(entry.get("summary", "")).strip()
    if not isinstance(status, int) or isinstance(status, bool):
        logger.warning("skipping also_check on %s with a non-integer status", endpoint)
        return None, 0
    if not isinstance(field_name, str) or not field_name.strip() or not summary:
        logger.warning("skipping also_check on %s with no field or summary", endpoint)
        return None, 0
    owned = entry.get("owned_when") or ()
    if not isinstance(owned, list) or not all(isinstance(o, str) for o in owned):
        logger.warning("skipping also_check on %s with a bad owned_when", endpoint)
        return None, 0
    return (
        AlsoCheck(
            endpoint=endpoint,
            status=status,
            field_name=field_name.strip(),
            summary=summary,
            detail=str(entry.get("detail", "")).strip(),
            owned_when=tuple(owned),
            since=str(entry.get("since", "")).strip(),
        ),
        0,
    )
