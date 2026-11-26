"""Deterministic checks on what Claude composed, before it may be rendered.

**Owner decision, 2026-10-11: Claude answers only from the eps MCP.** So the
composer no longer writes sentences at all. Each point it returns is a pointer
into the pinned bundle -- a unit reference (`doc_units`) and a quote from it --
and this module proves, word for word, that the quote is really in that unit.
Every sentence the partner reads is then rendered by our own template around a
verified quote (`composer.render`). Nothing the model wrote in its own words
reaches a partner.

Pure: no model, no mailbox, no clock. **Any** failure holds the whole answer
(owner choice): a partial answer with a piece cut out can mislead.

What is checked:

* **the verdict.** Only ``answer`` and ``ask`` may be sent. ``our_end`` and
  ``not_api`` can only make the bot quieter;
* **one documented endpoint**, because every partner reply carries a cURL
  built from that endpoint's contract;
* **every point quotes its unit verbatim** (case, whitespace and markup
  folded; 20 to 400 characters). A paraphrase, a quote borrowed from another
  unit, or words from the model's memory all fail;
* **every unit belongs**: an ``api:`` unit must be the chosen endpoint's, a
  recipe step that endpoint's or its product's; FAQs and topics are general;
* **asks come from the fixed menu** (`information.ASK_KEYS`), never free text;
* **the signing formula** may never be quoted (owner rule), even from a unit;
* **the environment** only from the partner's own quoted words.

Gone since 2026-10-11, deliberately: house facts and the partner's mail as a
source of facts. Neither is the MCP.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.drafting.doc_units import Unit, normalise
from app.drafting.guard import FORBIDDEN
from app.drafting.information import ASK_KEYS

VERDICTS_SENT = frozenset({"answer", "ask"})
MIN_QUOTE = 20
MAX_QUOTE = 400
_GENERAL_KINDS = frozenset({"faq", "topic"})
_REF = re.compile(r"^(?:api:[a-z0-9-]+:[A-Za-z]+(?::[A-Za-z0-9_.-]+)?|faq:\d+|topic:[a-z0-9-]+"
                  r"|recipe:[a-z0-9-]+:step:\d+)$")


@dataclass(frozen=True, slots=True)
class Grounding:
    ok: bool
    problems: tuple[str, ...] = ()
    #: ``staging``/``production`` when the partner's words prove it, else ``unknown``.
    environment: str = "unknown"
    endpoint_slug: str = ""


@dataclass(frozen=True, slots=True)
class Knowledge:
    """The only thing a composed answer may be grounded in: the pinned bundle."""

    units: dict[str, Unit]
    #: slug -> productId, for every documented endpoint.
    endpoints: dict[str, str]


def check(output: dict[str, Any], knowledge: Knowledge, partner_text: str) -> Grounding:
    verdict = str(output.get("verdict") or "")
    if verdict not in VERDICTS_SENT:
        return Grounding(False, (f"verdict is {verdict or 'missing'}",))

    problems: list[str] = []
    slug = str(output.get("endpoint_slug") or "").strip()
    if not slug:
        problems.append("no endpoint named, so no cURL can be attached")
    elif slug not in knowledge.endpoints:
        problems.append(f"endpoint {slug!r} is not documented")

    points = [p for p in output.get("points") or () if isinstance(p, dict)]
    asks = [str(a) for a in output.get("asks") or ()]
    if verdict == "answer" and not points:
        problems.append("an answer with no points")
    if verdict == "ask" and not asks:
        problems.append("an ask with nothing asked")

    product = knowledge.endpoints.get(slug, "")
    for index, point in enumerate(points, 1):
        problems += _point_problems(index, point, knowledge, slug, product)
    for index, ask in enumerate(asks, 1):
        if ask not in ASK_KEYS:
            problems.append(f"ask {index} ({ask[:40]!r}) is not on the ask menu")

    environment = str(output.get("environment") or "unknown")
    quote = " ".join(str(output.get("environment_quote") or "").lower().split())
    if environment not in ("staging", "production") or not quote or quote not in " ".join(
        partner_text.lower().split()
    ):
        environment = "unknown"

    return Grounding(not problems, tuple(problems), environment, slug if not problems else "")


def _point_problems(
    index: int, point: dict[str, Any], knowledge: Knowledge, slug: str, product: str
) -> list[str]:
    label = f"point {index}"
    ref = str(point.get("ref") or "").strip()
    quote = str(point.get("quote") or "")
    if not _REF.match(ref):
        return [f"{label} has no usable doc reference ({ref[:60] or 'none'})"]
    unit = knowledge.units.get(ref)
    if unit is None:
        return [f"{label} cites {ref}, which the docs do not have"]
    problems: list[str] = []
    if unit.kind not in _GENERAL_KINDS:
        if unit.kind == "recipe":
            if unit.slug != slug and (not product or unit.product != product):
                problems.append(f"{label} cites a recipe step for another API ({ref})")
        elif unit.slug != slug:
            problems.append(f"{label} cites {ref}, which is not about {slug}")
    folded = normalise(quote)
    if not MIN_QUOTE <= len(folded) <= MAX_QUOTE:
        problems.append(f"{label} quote is {len(folded)} characters, outside {MIN_QUOTE}-{MAX_QUOTE}")
    elif folded not in normalise(unit.text):
        problems.append(f"{label} does not quote {ref} word for word")
    for name, pattern in FORBIDDEN:
        if pattern.search(quote):
            problems.append(f"{label} quotes the signing formula ({name})")
    return problems
