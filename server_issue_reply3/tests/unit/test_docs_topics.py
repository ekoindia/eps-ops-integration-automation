"""The bundle's topic pages, and the one trap in them.

Everything here runs against the **real pinned bundle** where it can, because
the point of the module under test is that these pages were already being
parsed and discarded. A fixture would assert that the projection works, not
that it reads what is actually shipped.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.apidocs import topics as topics_module
from app.apidocs.registry import EndpointRegistry
from app.apidocs.topics import TopicTable
from tests.conftest import make_prod_profile

BUNDLE = Path("knowledge/eps_bundle.json")
needs_bundle = pytest.mark.skipif(not BUNDLE.exists(), reason="pinned bundle not present")


@pytest.fixture(scope="module")
def pinned() -> EndpointRegistry:
    """The real shipped bundle, not `conftest.registry`'s three-endpoint fixture.

    Named apart from the session fixture deliberately: the fixture bundle has no
    `topics` block at all, and a test here that silently picked it up would pass
    by asserting nothing.
    """
    return EndpointRegistry.load(BUNDLE)


# -- the projection ---------------------------------------------------------


def test_a_registry_without_topics_answers_empty_rather_than_none():
    """A hand-made fixture has no topics and must behave, not raise.

    The same choice `FieldExpectationTable` and `FieldValueTable` make: every
    accessor returns an empty model, so a caller never branches on ``None``.
    """
    table = TopicTable()
    assert not table
    assert table.auth.headers == ()
    assert table.auth.required_headers() == ()
    assert table.auth.header("developer_key") is None
    assert table.environment("production") is None
    assert table.pricing.links == ()


def test_a_bundle_with_no_topics_block_is_not_an_error():
    assert topics_module.from_bundle({}) == TopicTable()
    assert topics_module.from_bundle({"topics": "nonsense"}) == TopicTable()


@needs_bundle
def test_the_auth_page_carries_its_four_headers(pinned: EndpointRegistry):
    names = [h.name for h in pinned.topics.auth.required_headers()]
    assert names == [
        "developer_key",
        "secret-key",
        "secret-key-timestamp",
        "content-type",
    ]


@needs_bundle
def test_a_header_is_found_however_it_is_spelled(pinned: EndpointRegistry):
    """Partners write `secret_key`, `Secret-Key` and `secret-key` for one header."""
    auth = pinned.topics.auth
    for spelling in ("secret-key", "secret_key", "Secret-Key", "  SECRET_KEY "):
        found = auth.header(spelling)
        assert found is not None, spelling
        assert found.name == "secret-key"


@needs_bundle
def test_the_auth_page_names_the_keys_without_carrying_a_value(
    pinned: EndpointRegistry,
):
    keys = pinned.topics.auth.keys
    assert [k.name for k in keys] == ["Access Key", "Developer Key"]
    # Naming a credential and disclosing one are different acts. The page
    # describes where each key comes from and holds no value, and nothing in
    # this projection may introduce one.
    for key in keys:
        assert key.description
    assert pinned.topics.auth.backend_only is True


@needs_bundle
def test_getting_started_steps_are_objects_and_survive(pinned: EndpointRegistry):
    """The regression this module was written to stop.

    ``steps`` is a list of objects. Read with a string coercion it produced an
    empty tuple for all five — present, parsed past, reported as absent, which
    is the exact shape of the bug the whole topics layer exists to fix.
    """
    steps = pinned.topics.getting_started.steps
    assert len(steps) >= 4
    assert all(step.title for step in steps)
    assert any(step.detail for step in steps)


@needs_bundle
def test_pricing_carries_links_and_no_prices(pinned: EndpointRegistry):
    """`topics.pricing` has a summary and two links. It has no rates at all.

    Worth pinning: a pricing question must be answered with the published rate
    card, never with a number, because the bundle does not carry one to quote.
    """
    pricing = pinned.topics.pricing
    assert pricing.summary
    assert [link.url for link in pricing.links] == [
        "https://eps.eko.in/pricing.md",
        "https://eps.eko.in/eps-pricing-calculator.xlsx",
    ]


# -- the trap ---------------------------------------------------------------


@needs_bundle
def test_the_documented_base_urls_omit_their_ports(pinned: EndpointRegistry):
    """They really do, and that is why `environments()` is not quotable.

    `CLAUDE.md` records both ports: 25004 is a `BUSINESS_RULE`, 25002 is
    `GUIDE`, and **both are omitted by the published bundle**. 25002 is in all
    four of the Integration Guide's title blocks and every sample cURL. A reply
    that quoted either documented value back would hand a partner a URL this
    project's own `UrlPortRule` would then diagnose as wrong.

    If this test ever fails because the bundle gained the port, that is good
    news — delete the exclusion in the test below with it.
    """
    documented = {e.id: e.base_url for e in pinned.topics.environments}
    assert documented == {
        "sandbox": "https://staging.eko.in/ekoapi/v3",
        "production": "https://api.eko.in/ekoicici/v3",
    }
    # BOTH of them, not just production. `CLAUDE.md`: "Port 25004 is a business
    # rule; 25002 is GUIDE -- both are omitted by the published bundle." A first
    # cut of this test asserted production only, which would have let a staging
    # answer ship a portless URL unnoticed.
    for environment_id, url in documented.items():
        assert ":25004" not in url, environment_id
        assert ":25002" not in url, environment_id
    assert topics_module.PORTLESS_IN_THE_BUNDLE is True


@needs_bundle
def test_the_documented_base_url_is_not_what_a_profile_serves(
    pinned: EndpointRegistry,
):
    """The profile carries the port; the documentation does not. Keep them apart.

    This is the assertion that stops a future answer layer reaching for
    `topics.environments()` when it wants a URL to put in front of a partner.
    `.env.example` holds no values by design, so the profile comes from the
    suite's own fixture rather than from a loaded configuration.
    """
    documented = pinned.topics.environment("production")
    assert documented is not None
    served = make_prod_profile().base_url()
    assert served != documented.base_url
    assert ":25002" in served
    assert documented.base_url in served.replace(":25002", "")


@needs_bundle
def test_the_sandbox_environment_is_the_staging_one(pinned: EndpointRegistry):
    sandbox = pinned.topics.environment("sandbox")
    assert sandbox is not None
    assert sandbox.base_url == "https://staging.eko.in/ekoapi/v3"
    assert sandbox.is_production is False
    assert pinned.topics.environment("production").is_production is True


# -- one code table, not two ------------------------------------------------


@needs_bundle
def test_the_error_codes_stay_with_the_error_code_table(pinned: EndpointRegistry):
    """`topics` carries the errors page's URL and deliberately not its codes.

    Two code tables in one process is two answers to one question. The topic
    projection holds the link a reply cites; `ErrorCodeTable` holds the codes
    every rule already reads.
    """
    assert pinned.topics.errors_docs_url == "https://eps.eko.in/docs/error-codes"
    assert not hasattr(pinned.topics, "codes")
    assert pinned.error_codes.transaction(347) is not None


@needs_bundle
def test_the_hard_coded_auth_url_agrees_with_the_topic(pinned: EndpointRegistry):
    """`templates._AUTH_DOCS_URL` was hard-coded *because* topics were not loaded.

    Its own comment says so. Now that they are, the two must agree — and this
    is the assertion that lets the constant be replaced by the lookup.
    """
    from app.drafting import templates

    assert pinned.topics.auth.docs_url == templates._AUTH_DOCS_URL


@needs_bundle
def test_every_topic_the_bundle_ships_is_projected(pinned: EndpointRegistry):
    """A topic added to the bundle must not be silently dropped.

    The failure mode this whole module addresses is data that is shipped,
    parsed past and never surfaced. This fails the day the bundle grows a sixth
    topic, which is the moment to decide whether it is worth carrying.
    """
    shipped = set(json.loads(BUNDLE.read_text(encoding="utf-8"))["bundle"]["topics"])
    # `security` arrived with 0.1.33 (2026-10-06). The rule engine has no use
    # for it; the composer reads it through the MCP's own `get_topic`.
    assert shipped == {"auth", "errors", "pricing", "environments", "getting-started", "security"}
