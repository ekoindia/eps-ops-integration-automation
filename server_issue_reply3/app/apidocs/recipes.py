"""The bundle's documented multi-step flows.

Four recipes, twenty-four steps. Until now the loader validated `meta`, `topics`
and `apis` and read none of this, so a whole section of the canonical document
was being downloaded, pinned, hashed and discarded.

**What it adds that `responseTypes[].next` cannot.** The endpoint graph already
answers *which call comes next* -- 31 response types carry a `next` slug and
`SEQUENCE.PREREQUISITE_NOT_MET` has read it since it was written. What the graph
cannot say is **how often a step has to be done**. `activate-aeps-fingpay` is
`frequency: once` for the life of an agent; `aeps-fingpay-daily-auth` is
`frequency: daily`. Told only "call Daily Auth and retry", a partner fixes today
and is broken again tomorrow morning, and the ticket comes back.

**It is deliberately not a second sequencing authority.** This project has
recorded the "one symptom, two owners" failure three times, and two rules each
reporting a next step would be the fourth. Nothing here produces a finding.
`RecipeTable` answers questions *about* a step the endpoint graph already named,
and the rule stays the single owner of the finding.

**Branches are parsed and currently unread**, honestly labelled as such rather
than left out: they carry `onResponseTypeId`/`onStatus` -> `goto`, which is the
same graph `next` gives from the other direction. Reading both would mean
deciding which wins when they disagree, and nothing yet needs that decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class RecipeBranch:
    """A documented transition out of a step. Parsed, not yet read."""

    on_response_type_id: int | None
    on_status: int | None
    goto: str
    note: str


@dataclass(frozen=True, slots=True)
class RecipeStep:
    spec_slug: str
    purpose: str
    #: ``"once"``, ``"daily"`` or ``None``. Present on 5 of the 24 steps, all of
    #: them AePS: activation and eKYC are once per agent, daily auth is once per
    #: day. Absent means the documentation does not say, which is not the same
    #: as "every time" -- so a consumer must treat ``None`` as unknown.
    frequency: str | None
    position: int
    branches: tuple[RecipeBranch, ...] = ()


@dataclass(frozen=True, slots=True)
class Recipe:
    id: str
    name: str
    summary: str
    product_id: str
    steps: tuple[RecipeStep, ...]


@dataclass(frozen=True, slots=True)
class RecipeTable:
    recipes: tuple[Recipe, ...] = ()

    def __len__(self) -> int:
        return len(self.recipes)

    @property
    def steps(self) -> int:
        return sum(len(recipe.steps) for recipe in self.recipes)

    def step_for(self, slug: str) -> RecipeStep | None:
        """The first documented step for this endpoint.

        First, not all: `bbps-get-operator-parameters` and `bbps-pay-bill` each
        appear in two recipes. They carry the same frequency in both, and a
        caller asking "how often is this step done" wants one answer, so the
        ambiguity is resolved by document order rather than surfaced.
        """
        for recipe in self.recipes:
            for step in recipe.steps:
                if step.spec_slug == slug:
                    return step
        return None

    def frequency_of(self, slug: str) -> str | None:
        step = self.step_for(slug)
        return step.frequency if step else None


def from_bundle(raw: dict[str, Any]) -> RecipeTable:
    return RecipeTable(tuple(_recipe(entry) for entry in raw.get("recipes", [])))


def _recipe(raw: dict[str, Any]) -> Recipe:
    return Recipe(
        id=str(raw.get("id", "")),
        name=str(raw.get("name", "")),
        summary=str(raw.get("summary", "")),
        product_id=str(raw.get("productId", "")),
        steps=tuple(
            _step(step, position)
            for position, step in enumerate(raw.get("steps", []), start=1)
        ),
    )


def _step(raw: dict[str, Any], position: int) -> RecipeStep:
    frequency = raw.get("frequency")
    return RecipeStep(
        spec_slug=str(raw.get("specSlug", "")),
        purpose=str(raw.get("purpose", "")),
        frequency=str(frequency) if frequency else None,
        position=position,
        branches=tuple(_branch(branch) for branch in raw.get("branches", [])),
    )


def _branch(raw: dict[str, Any]) -> RecipeBranch:
    return RecipeBranch(
        on_response_type_id=raw.get("onResponseTypeId"),
        on_status=raw.get("onStatus"),
        goto=str(raw.get("goto", "")),
        note=str(raw.get("note", "")),
    )
