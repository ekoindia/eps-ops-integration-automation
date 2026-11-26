"""The bundle's *topic* pages, as a projection beside the endpoint registry.

The published bundle carries five topics — ``auth``, ``errors``, ``pricing``,
``environments`` and ``getting-started`` — and until now the loader read
**sixteen error codes** out of one of them and discarded the rest. Everything
here was already being parsed and thrown away.

The cost of discarding it was not theoretical. `app/drafting/templates.py`
hard-codes the auth documentation URL with a comment saying "the registry loads
endpoints and not topics", which is a fact about this file's absence rather than
about the bundle.

**A topic is a page, not a rule.** Nothing here decides anything: these are the
published sentences, carried so that a reply can state one and cite where it
came from. The endpoint registry remains the authority for anything endpoint
scoped, and :class:`~app.apidocs.models.ErrorCodeTable` remains the owner of the
error codes — ``errors`` is represented here only by its documentation URL, so
there is exactly one code table in the process.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: The documented production base URL **omits the port**, and the port is real.
#:
#: `CLAUDE.md` records it as a `BUSINESS_RULE`: 25002 appears in all four of the
#: Integration Guide's title blocks and every sample cURL, and is absent from the
#: published bundle. `tests/unit/test_config_consistency.py` already fails any
#: committed advisory URL that this project's own URL rules would correct, and a
#: base URL quoted to a partner straight out of `environments()` would be exactly
#: that: a URL we would then diagnose as wrong.
#:
#: So `Environment.base_url` is the documentation's value, faithfully, and it is
#: **not** what a reply quotes. `EnvironmentProfile.base_url()` is, because it
#: carries the port. This constant exists to make the discrepancy assertable.
PORTLESS_IN_THE_BUNDLE = True


@dataclass(frozen=True, slots=True)
class DocKey:
    """One credential the auth page names. The *name*, never a value."""

    name: str
    description: str = ""


@dataclass(frozen=True, slots=True)
class DocHeader:
    """One header the auth page requires of every call."""

    name: str
    required: bool
    description: str = ""
    example: str | None = None


@dataclass(frozen=True, slots=True)
class AuthTopic:
    """The authentication page: which headers, and where the keys come from.

    ``secret_key_generation`` is carried because the page carries it, and is
    deliberately **not** rendered to partners: naming the derivation is an owner
    rule (`guard.FORBIDDEN` rejects a draft containing it) and the published page
    is the place a partner reads it. A reply links ``docs_url`` instead.
    """

    docs_url: str = ""
    backend_only: bool = False
    warning: str = ""
    keys: tuple[DocKey, ...] = ()
    headers: tuple[DocHeader, ...] = ()
    secret_key_generation: tuple[str, ...] = ()

    def required_headers(self) -> tuple[DocHeader, ...]:
        return tuple(h for h in self.headers if h.required)

    def header(self, name: str) -> DocHeader | None:
        wanted = name.strip().lower().replace("_", "-")
        for header in self.headers:
            if header.name.strip().lower().replace("_", "-") == wanted:
                return header
        return None


@dataclass(frozen=True, slots=True)
class Environment:
    """One documented environment.

    ``base_url`` is the published value and omits the production port — see
    :data:`PORTLESS_IN_THE_BUNDLE`. Use it to *recognise* an environment, never
    to tell a partner what to call.
    """

    id: str
    label: str = ""
    base_url: str = ""
    note: str = ""

    @property
    def is_production(self) -> bool:
        return self.id == "production"


@dataclass(frozen=True, slots=True)
class DocLink:
    label: str
    url: str


@dataclass(frozen=True, slots=True)
class PricingTopic:
    """Rates are **not** in the bundle; two links to them are.

    Carried so that a pricing question is answered with the published rate card
    rather than with a number nobody can cite. `topics.pricing` has a `summary`
    and two `links`, and no per-call price anywhere.
    """

    summary: str = ""
    links: tuple[DocLink, ...] = ()


@dataclass(frozen=True, slots=True)
class DocStep:
    """One step of the getting-started page.

    An object, not a string: the first cut of this module read ``steps`` with a
    string coercion and silently produced an empty tuple for all five, which is
    the precise failure this whole module exists to stop — data that is present,
    parsed past, and reported as absent.
    """

    title: str
    detail: str = ""
    url: str = ""


@dataclass(frozen=True, slots=True)
class GettingStartedTopic:
    summary: str = ""
    steps: tuple[DocStep, ...] = ()
    links: tuple[DocLink, ...] = ()


@dataclass(frozen=True, slots=True)
class TopicTable:
    """Every topic page the bundle carries. Empty is a valid, silent state.

    A registry built from a hand-made fixture in a test has no topics, and must
    behave exactly as one with them minus the answers — hence every accessor
    returns an empty model rather than ``None``, the same choice
    `FieldExpectationTable` and `FieldValueTable` already make.
    """

    auth: AuthTopic = AuthTopic()
    environments: tuple[Environment, ...] = ()
    pricing: PricingTopic = PricingTopic()
    getting_started: GettingStartedTopic = GettingStartedTopic()
    errors_docs_url: str = ""

    def environment(self, environment_id: str) -> Environment | None:
        for entry in self.environments:
            if entry.id == environment_id:
                return entry
        return None

    def __bool__(self) -> bool:
        return bool(self.auth.headers or self.environments)


def _links(raw: Any) -> tuple[DocLink, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(
        DocLink(label=str(item.get("label", "")), url=str(item.get("url", "")))
        for item in raw
        if isinstance(item, dict) and item.get("url")
    )


def _strings(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(str(item) for item in raw if isinstance(item, str))


def _steps(raw: Any) -> tuple[DocStep, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(
        DocStep(
            title=str(item.get("title", "")),
            detail=str(item.get("detail", "")),
            url=str(item.get("url", "")),
        )
        for item in raw
        if isinstance(item, dict) and item.get("title")
    )


def _auth(raw: Any) -> AuthTopic:
    if not isinstance(raw, dict):
        return AuthTopic()
    keys = tuple(
        DocKey(name=str(k.get("name", "")), description=str(k.get("description", "")))
        for k in raw.get("keys", [])
        if isinstance(k, dict) and k.get("name")
    )
    headers = tuple(
        DocHeader(
            name=str(h.get("name", "")),
            required=bool(h.get("required")),
            description=str(h.get("description", "")),
            example=h.get("example"),
        )
        for h in raw.get("headers", [])
        if isinstance(h, dict) and h.get("name")
    )
    return AuthTopic(
        docs_url=str(raw.get("docsUrl", "")),
        backend_only=bool(raw.get("backendOnly")),
        warning=str(raw.get("warning", "")),
        keys=keys,
        headers=headers,
        secret_key_generation=_strings(raw.get("secretKeyGeneration")),
    )


def _environments(raw: Any) -> tuple[Environment, ...]:
    if not isinstance(raw, dict):
        return ()
    return tuple(
        Environment(
            id=str(entry.get("id", "")),
            label=str(entry.get("label", "")),
            base_url=str(entry.get("baseUrl", "")),
            note=str(entry.get("note", "")),
        )
        for entry in raw.get("environments", [])
        if isinstance(entry, dict) and entry.get("id")
    )


def from_bundle(raw: dict[str, Any]) -> TopicTable:
    """Project the bundle's ``topics`` block. Never raises on a missing topic."""
    topics = raw.get("topics")
    if not isinstance(topics, dict):
        return TopicTable()

    pricing_raw = topics.get("pricing")
    pricing = (
        PricingTopic(
            summary=str(pricing_raw.get("summary", "")),
            links=_links(pricing_raw.get("links")),
        )
        if isinstance(pricing_raw, dict)
        else PricingTopic()
    )

    started_raw = topics.get("getting-started")
    started = (
        GettingStartedTopic(
            summary=str(started_raw.get("summary", "")),
            steps=_steps(started_raw.get("steps")),
            links=_links(started_raw.get("links")),
        )
        if isinstance(started_raw, dict)
        else GettingStartedTopic()
    )

    errors_raw = topics.get("errors")
    errors_url = (
        str(errors_raw.get("docsUrl", "")) if isinstance(errors_raw, dict) else ""
    )

    return TopicTable(
        auth=_auth(topics.get("auth")),
        environments=_environments(topics.get("environments")),
        pricing=pricing,
        getting_started=started,
        errors_docs_url=errors_url,
    )
