"""The prose half of an endpoint page: description, bestFor, responseFields.

All six of these fields were shipped in the bundle, parsed past and discarded.
The engine never missed them -- a rule contradicts a request against a
contract, and prose cannot be contradicted. What needs them is answering a
partner who asked a question instead of sending a broken call.

Against the real pinned bundle throughout, for the same reason
`test_docs_topics.py` is: the claim under test is about what is actually
shipped, and a fixture would assert only that the projection compiles.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.models import ResponseField
from app.apidocs.registry import EndpointRegistry

BUNDLE = Path("knowledge/eps_bundle.json")
needs_bundle = pytest.mark.skipif(not BUNDLE.exists(), reason="pinned bundle not present")


@pytest.fixture(scope="module")
def pinned() -> EndpointRegistry:
    return EndpointRegistry.load(BUNDLE)


@needs_bundle
def test_every_endpoint_keeps_its_description_and_response_reference(
    pinned: EndpointRegistry,
):
    """All 101, not most. A partial load is the failure mode being fixed."""
    endpoints = pinned.endpoints()
    assert len(endpoints) == 75  # 0.1.33 dropped the 26 PPI endpoints (2026-10-06)
    assert all(spec.description for spec in endpoints)
    assert all(spec.response_fields for spec in endpoints)
    assert all(spec.product_id and spec.product_name for spec in endpoints)


@needs_bundle
def test_the_operational_rules_live_only_in_the_prose(pinned: EndpointRegistry):
    """The two sentences that settled real tickets, and neither is a parameter.

    Both were answered by hand on 2026-09-21 by reading the page. Neither is
    expressible as a `ParamSpec`, which is why dropping `description` was not
    the harmless omission it looked like.
    """
    pay = pinned.by_name("Pay BBPS Bill")
    assert pay is not None

    # A retry must carry a fresh reference. Stated in the prose, nowhere else.
    assert "never be reused" in pay.description

    # Offline settlement is a *minimum* of 6 working hours, not a maximum of 6
    # clock hours -- the distinction a partner was told wrongly.
    communication = pay.param("communication")
    assert communication is not None
    assert "working hours" in communication.description


@needs_bundle
def test_best_for_answers_which_api_should_we_use(pinned: EndpointRegistry):
    """No other field can. `summary` says what it does, not what it is for."""
    pay = pinned.by_name("Pay BBPS Bill")
    assert pay is not None
    assert pay.best_for
    assert pay.best_for != pay.summary


@needs_bundle
def test_endpoints_can_be_grouped_by_product(pinned: EndpointRegistry):
    """A real ticket asks for *"every DMT and AePS endpoint"*.

    That is a question about a product, and until `product_id` was carried
    nothing in this model could answer it -- the only grouping was `category`,
    which is far coarser (`bc`, `payment`, `verification`, `util`).
    """
    by_product: dict[str, int] = {}
    for spec in pinned.endpoints():
        by_product[spec.product_id] = by_product.get(spec.product_id, 0) + 1
    assert by_product["dmt"] == 8
    assert by_product["aeps"] == 14
    assert len(by_product) == 26  # PPI gone with 0.1.33
    # Coarser than the product, and that is the point of carrying both.
    assert len({spec.category for spec in pinned.endpoints()}) < len(by_product)


@needs_bundle
def test_a_response_field_nests_and_walks(pinned: EndpointRegistry):
    """`data` has children, and a documented child is as documented as a parent."""
    pay = pinned.by_name("Pay BBPS Bill")
    assert pay is not None
    top = [f.name for f in pay.response_fields]
    assert "data" in top

    data = next(f for f in pay.response_fields if f.name == "data")
    assert data.children, "the documented payload has fields"
    assert "tid" in [child.name for child in data.children]

    walked = [f.name for field in pay.response_fields for f in field.walk()]
    assert len(walked) > len(top), "walk descends"
    assert "tid" in walked


def test_walk_on_a_leaf_yields_only_itself():
    leaf = ResponseField(name="status", type_name="number")
    assert [f.name for f in leaf.walk()] == ["status"]


def test_a_missing_response_reference_is_empty_not_an_error():
    """A hand-made fixture carries none of this and must load unchanged."""
    registry = EndpointRegistry.from_bundle({"apis": [{"slug": "x", "path": "/x"}]})
    spec = registry.endpoints()[0]
    assert spec.description == ""
    assert spec.best_for == ""
    assert spec.response_fields == ()
    assert spec.product_id == ""
    assert spec.relevance == ""


@needs_bundle
def test_nothing_the_bundle_ships_per_endpoint_is_dropped_any_more(
    pinned: EndpointRegistry,
):
    """The regression guard: a new key in the bundle must be a deliberate choice.

    This whole module exists because six keys were shipped and silently
    discarded for months. If the bundle grows a seventh, this fails and somebody
    decides whether it is worth carrying -- rather than nobody noticing.
    """
    import json

    shipped: set[str] = set()
    for api in json.loads(BUNDLE.read_text(encoding="utf-8"))["bundle"]["apis"]:
        shipped |= set(api)
    assert shipped == {
        "slug", "name", "method", "path", "summary", "docsUrl", "category",
        "sampleRequest", "headers", "requestParams", "responseTypes",
        "errorScenarios", "sampleSuccessResponse", "responseFields",
        "description", "bestFor", "productId", "productName", "relevance",
        "financial",
    }
    # `parameters_vary` is deliberately absent: it is *derived* from the
    # description prose by `_parameters_vary`, not a key the bundle ships.
