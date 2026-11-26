"""The quotable units of the pinned eps bundle (added 2026-10-11).

Owner decision, 2026-10-11: Claude may answer a partner **only from the eps
MCP**, which serves the same bundle as `knowledge/eps_bundle.json`. So the
composer no longer writes sentences; it points at a *unit* of the docs and
quotes it, and `grounding.check` proves the quote is really in that unit.

A unit is one piece of doc text with a stable reference:

    api:<slug>:summary | :description | :bestFor
    api:<slug>:param:<name>
    api:<slug>:error:<n>          the n-th errorScenario, 1-based
    api:<slug>:response:<id>      a documented response_type_id
    faq:<n>                        the n-th FAQ, 1-based
    topic:<key>                    a topic's prose fields
    recipe:<slug>:step:<n>         a recipe step, 1-based

Pure: built once from the bundle JSON, no I/O after that.

**Never quotable**: a topic's ``secretKeyGeneration`` and ``testVector``.
Partners are never shown how the signature is computed (owner rule), and a unit
that holds the formula is one quote away from sending it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

#: Topic fields that may never be quoted -- the signing formula and its vector.
_NEVER_QUOTED = frozenset({"secretKeyGeneration", "testVector"})

#: Markdown and code markup is not part of what a sentence says; a quote is
#: compared after both sides lose it.
_MARKUP = re.compile(r"[*_`#>\[\]]|\((?:https?://[^)]*)\)")


@dataclass(frozen=True, slots=True)
class Unit:
    ref: str
    #: summary | description | bestFor | param | error | response | faq | topic | recipe
    kind: str
    #: The endpoint it belongs to; empty for faq/topic, the step's spec for a recipe.
    slug: str
    #: The bundle's productId of that endpoint; empty for faq/topic.
    product: str
    #: What a rendered line names it by: a param name, a status, an FAQ question.
    label: str
    text: str


def normalise(text: str) -> str:
    """Case, whitespace and markup folded, so a quote is compared as words."""
    return " ".join(_MARKUP.sub(" ", text or "").lower().split())


def build_units(bundle: dict[str, Any]) -> dict[str, Unit]:
    units: dict[str, Unit] = {}
    products: dict[str, str] = {}

    def add(unit: Unit) -> None:
        if unit.text.strip():
            units[unit.ref] = unit

    for api in bundle.get("apis", ()):
        slug = str(api.get("slug") or "")
        product = str(api.get("productId") or "")
        products[slug] = product
        name = str(api.get("name") or slug)
        for field in ("summary", "description", "bestFor"):
            value = api.get(field)
            if isinstance(value, str):
                add(Unit(f"api:{slug}:{field}", field, slug, product, name, value))
        for param in api.get("requestParams") or ():
            pname = str(param.get("name") or "")
            if pname:
                add(
                    Unit(
                        f"api:{slug}:param:{pname}", "param", slug, product, pname,
                        str(param.get("description") or ""),
                    )
                )
        for index, scenario in enumerate(api.get("errorScenarios") or (), 1):
            example = scenario.get("example") or {}
            data = example.get("data") if isinstance(example.get("data"), dict) else {}
            parts = [
                str(scenario.get("scenario") or ""),
                str(example.get("message") or ""),
                str(data.get("reason") or ""),
            ]
            status = example.get("status")
            add(
                Unit(
                    f"api:{slug}:error:{index}", "error", slug, product,
                    str(status) if status is not None else "",
                    ". ".join(part for part in parts if part),
                )
            )
        for response in api.get("responseTypes") or ():
            rid = response.get("id")
            if rid is not None:
                add(
                    Unit(
                        f"api:{slug}:response:{rid}", "response", slug, product, str(rid),
                        str(response.get("meaning") or ""),
                    )
                )

    for index, faq in enumerate(bundle.get("faqs") or (), 1):
        add(
            Unit(
                f"faq:{index}", "faq", "", "", str(faq.get("q") or ""),
                f"{faq.get('q') or ''} {faq.get('a') or ''}",
            )
        )

    for key, topic in (bundle.get("topics") or {}).items():
        add(Unit(f"topic:{key}", "topic", "", "", str(key), " ".join(_prose(topic))))

    for recipe in bundle.get("recipes") or ():
        rslug = str(recipe.get("slug") or "")
        for index, step in enumerate(recipe.get("steps") or (), 1):
            spec = str(step.get("specSlug") or "")
            notes = [str(b.get("note") or "") for b in step.get("branches") or ()]
            add(
                Unit(
                    f"recipe:{rslug}:step:{index}", "recipe", spec, products.get(spec, ""),
                    str(recipe.get("name") or rslug),
                    " ".join([str(step.get("purpose") or ""), *notes]),
                )
            )
    return units


def _prose(value: Any, key: str = "") -> list[str]:
    """Every string under a topic, except the fields that may never be quoted."""
    if key in _NEVER_QUOTED:
        return []
    if isinstance(value, str):
        return [] if value.startswith("http") else [value]
    if isinstance(value, dict):
        return [text for k, v in value.items() for text in _prose(v, str(k))]
    if isinstance(value, list):
        return [text for item in value for text in _prose(item, key)]
    return []
