"""A cURL built from the endpoint contract rather than from fired rules.

The property under test is the one the findings-driven builder cannot offer:
**every documented required parameter is in the command**, on all 101
endpoints, whether or not any rule had a reason to mention it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.curlgen.reference import CREDENTIAL_FIELDS, build_reference_curl, missing_from
from app.domain.models import NormalizedRequest
from app.drafting.outbound import validate as validate_outbound
from tests.conftest import make_prod_profile

BUNDLE = Path("knowledge/eps_bundle.json")
needs_bundle = pytest.mark.skipif(not BUNDLE.exists(), reason="pinned bundle not present")


@pytest.fixture(scope="module")
def pinned() -> EndpointRegistry:
    return EndpointRegistry.load(BUNDLE)


def _spec(registry: EndpointRegistry, slug: str):
    found = next((e for e in registry.endpoints() if e.slug == slug), None)
    assert found is not None, slug
    return found


# -- the defect this module exists to fix -----------------------------------


@needs_bundle
def test_every_required_parameter_reaches_the_command_on_every_endpoint(
    pinned: EndpointRegistry,
):
    """All 101. This is the whole point.

    The existing command is assembled from rules that fired, so a required
    field no rule had reason to mention is simply absent -- which is how a
    sampled set of production commands each omitted one.
    """
    profile = make_prod_profile()
    for spec in pinned.endpoints():
        command = build_reference_curl(spec, profile)
        for param in spec.required_params():
            assert param.name in command, f"{spec.slug} dropped {param.name}"


@needs_bundle
def test_the_command_names_the_method_and_the_documented_path(
    pinned: EndpointRegistry,
):
    profile = make_prod_profile()
    for spec in pinned.endpoints():
        command = build_reference_curl(spec, profile)
        assert f"--request {spec.method}" in command
        # A templated segment is a placeholder, so compare the literal head.
        head = spec.path.split("{")[0].rstrip("/")
        if head:
            assert head in command, spec.slug


# -- nothing disclosed ------------------------------------------------------


@needs_bundle
def test_no_credential_example_from_the_bundle_reaches_the_command(
    pinned: EndpointRegistry,
):
    """`initiator_id`'s documented example is a real ten-digit mobile.

    Handing one partner another partner's initiator id is wrong twice: the
    command does not work for them, and it names an account that is not theirs.
    """
    profile = make_prod_profile()
    for spec in pinned.endpoints():
        command = build_reference_curl(spec, profile)
        sample = dict(spec.sample_request)
        for field_name in CREDENTIAL_FIELDS:
            documented = sample.get(field_name)
            if isinstance(documented, str) and len(documented) >= 6:
                assert documented not in command, f"{spec.slug} leaked {field_name}"


@needs_bundle
def test_the_command_survives_the_outbound_validator(pinned: EndpointRegistry):
    """It has to: this text goes into a partner-facing mail.

    `outbound.validate` refuses `${VAR}`, `%(name)s` and `{{jinja}}` and
    deliberately not the angle-bracket shape, so a placeholder is not read as
    an unrendered template.
    """
    profile = make_prod_profile()
    for spec in pinned.endpoints():
        verdict = validate_outbound(build_reference_curl(spec, profile))
        assert verdict.ok, f"{spec.slug}: {verdict.summary}"


# -- shapes -----------------------------------------------------------------


@needs_bundle
def test_a_get_puts_its_parameters_in_the_url_not_a_body(pinned: EndpointRegistry):
    """`bbps-fetch-bill` documents eight required parameters, all query."""
    command = build_reference_curl(_spec(pinned, "bbps-fetch-bill"), make_prod_profile())
    assert "--data" not in command
    assert "?initiator_id=" in command
    assert "&phone_operator_code=" in command


@needs_bundle
def test_a_url_placeholder_carries_no_space(pinned: EndpointRegistry):
    """A space in a URL is either invalid or arrives percent-encoded.

    The first cut emitted `<your+initiator_id>` in the query string, which is
    neither copy-pasteable nor readable.
    """
    command = build_reference_curl(_spec(pinned, "dmt-get-sender"), make_prod_profile())
    assert "<your_initiator_id>" in command
    assert "+initiator_id" not in command
    assert "<customer_id>" in command, "the path parameter is a slot, not an example"


@needs_bundle
def test_documented_types_survive(pinned: EndpointRegistry):
    """`amount` and `category` are numbers in the bundle.

    Quoting them as strings would produce a command this project's own
    `PAYLOAD.TYPE` rule then flags -- advice we would immediately contradict.
    """
    command = build_reference_curl(_spec(pinned, "bbps-pay-bill"), make_prod_profile())
    assert '"amount": 2870' in command
    assert '"category": 8' in command


@needs_bundle
def test_the_multipart_endpoint_renders_form_parts_and_no_content_type(
    pinned: EndpointRegistry,
):
    """One of the 101 takes `multipart/form-data`, and curl owns the boundary."""
    spec = _spec(pinned, "activate-aeps-fingpay")
    command = build_reference_curl(spec, make_prod_profile())
    assert "--form" in command
    assert "content-type: multipart" not in command.lower()
    for name in ("pan_card", "aadhar_front", "aadhar_back"):
        assert f"--form '{name}=@" in command, "the renderer quotes each part"


@needs_bundle
def test_the_url_carries_the_port_the_profile_serves(pinned: EndpointRegistry):
    """Not the bundle's portless documented base URL. See `test_docs_topics`."""
    command = build_reference_curl(_spec(pinned, "pan-advanced"), make_prod_profile())
    assert "https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced" in command


# -- the contract read directly ---------------------------------------------


@needs_bundle
def test_missing_from_names_what_the_contract_wants_and_the_call_lacks(
    pinned: EndpointRegistry,
):
    spec = _spec(pinned, "verify-gstin")
    sent = NormalizedRequest(
        url="https://api.eko.in/ekoicici/v3/tools/kyc/gstin",
        method="POST",
        body=(("initiator_id", "7000034490"), ("gstin", "24AAYCA4853G1ZB")),
    )
    # The live ticket: `business_name` is required and was sent empty.
    assert missing_from(spec, sent) == ("business_name",)
    assert missing_from(spec, NormalizedRequest()) == (
        "initiator_id",
        "gstin",
        "business_name",
    )


@needs_bundle
def test_a_refused_documented_example_never_reaches_the_command(
    pinned: EndpointRegistry,
):
    """`modelname`'s documented example is recorded as refused by the API.

    `config/endpoint_field_values.json` says so in as many words: a successful
    activation went through with exactly `MANTRA`, and `Morpho 1300E3` -- the
    value on our own page -- is not accepted. Printing it inside a command
    captioned "a complete request" would hand the partner our own wrong answer,
    on the endpoint whose ticket took six days.
    """
    spec = _spec(pinned, "activate-aeps-fingpay")
    with_table = build_reference_curl(
        spec, make_prod_profile(), field_values=pinned.field_values
    )
    assert '"modelname":"MANTRA"' in with_table
    assert "Morpho 1300E3" not in with_table

    # Without the reviewed table there is nothing to know better with, so the
    # documented example stands -- which is why the table has to be threaded
    # through rather than looked up inside the builder.
    assert "Morpho 1300E3" in build_reference_curl(spec, make_prod_profile())
