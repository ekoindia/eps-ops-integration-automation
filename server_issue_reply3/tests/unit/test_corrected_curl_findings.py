"""The corrected cURL acts on every finding that called a value wrong.

Each case here was a real reply shape from the 2026-09-24 review: a numbered
item said "Provided: X / Please use: Y" and the command underneath still sent X.
Built through `normalize_messages` against the pinned bundle, the way a ticket
arrives, rather than from a hand-built request -- the builder reads what the
extractor produced, and that is where the Content-Type and the int came from.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.curlgen.builder import _replace_header, build_pair
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import registry_for
from app.domain.enums import Confidence, IssueCategory, ValidationStatus
from app.domain.models import Message
from app.drafting.drafter import build_draft
from app.evidence.normalizer import normalize_messages
from tests.conftest import FIXTURE_CREDENTIALS, make_context
from tests.golden.cases import ALL_CASES

BUNDLE = Path("knowledge/eps_bundle.json")
needs_bundle = pytest.mark.skipif(not BUNDLE.exists(), reason="pinned bundle not present")
C = FIXTURE_CREDENTIALS


@pytest.fixture(scope="module")
def pinned() -> EndpointRegistry:
    return EndpointRegistry.load(BUNDLE)


def _ticket(
    pinned,
    profile,
    *,
    content_type="application/json",
    body=None,
    url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/vehicle-rc",
):
    body = body or (
        f'{{"initiator_id":"{C["initiator_id"]}","client_ref_id":"abc123",'
        '"vehicle_number":"MH12AB1234"}'
    )
    mail = (
        "Hi team, the vehicle RC API is not giving us data.\n\n"
        f"curl --location --request POST '{url}' \\\n"
        f"--header 'developer_key: {C['developer_key']}' \\\n"
        f"--header 'secret-key: {C['secret_key']}' \\\n"
        f"--header 'secret-key-timestamp: {C['secret_key_timestamp']}' \\\n"
        f"--header 'Content-Type: {content_type}' \\\n"
        f"--data '{body}'\n\nThanks\n"
    )
    request, response = normalize_messages([Message(message_id="m1", body=mail)], pinned.endpoints())
    context = build_context(request=request, profile=profile, registry=pinned, response=response)
    return context, diagnose(context, registry_for("staging"))


# -- finding 1: every INVALID value reaches the command ---------------------
@needs_bundle
def test_a_confirmed_wrong_content_type_is_not_reprinted(pinned, profile):
    context, result = _ticket(pinned, profile, content_type="text/plain")
    assert result.has_rule("HEADER.CONTENT_TYPE"), "premise"
    corrected = build_pair(context, result).corrected
    assert corrected is not None
    assert "text/plain" not in corrected
    assert "Content-Type: application/json" in corrected


@needs_bundle
def test_a_wrong_type_is_coerced_where_nothing_is_lost(pinned, profile):
    body = (
        f'{{"initiator_id":"{C["initiator_id"]}","client_ref_id":12345,'
        '"vehicle_number":"MH12AB1234"}'
    )
    context, result = _ticket(pinned, profile, body=body)
    assert result.has_rule("PAYLOAD.TYPE"), "premise"
    corrected = build_pair(context, result).corrected
    assert '"client_ref_id": "12345"' in corrected
    assert '"client_ref_id": 12345' not in corrected


def test_an_accepted_value_on_record_is_written_into_the_command(tmp_path):
    """`PAYLOAD.KNOWN_VALUE`: "Please use: MANTRA", and the command sent Morpho."""
    import tests.unit.test_field_values as fv
    from app.config.environments import StagingFoundation
    from app.config.masking import Secret

    profile = StagingFoundation(
        host="staging.eko.in",
        port=25004,
        version_prefix="/ekoapi/v3",
        credentials={k: Secret(v) for k, v in C.items()},
    )
    request, response = fv._rejected("Morpho 1300E3")
    context = make_context(
        fv._registry(fv._table(tmp_path, fv.SHIPPED)), profile, request=request, response=response
    )
    result = diagnose(context)
    assert result.has_rule("PAYLOAD.KNOWN_VALUE"), "premise"
    corrected = build_pair(context, result).corrected
    assert '"modelname": "MANTRA"' in corrected
    assert "Morpho 1300E3" not in corrected


def _golden(case, registry, profile):
    """`test_golden._diagnose`, keeping the context it built."""
    from app.diagnosis.registry import production_registry
    from tests.conftest import PROD_NOW, make_prod_profile
    from tests.golden.test_golden import _UNRESOLVED

    if case.environment != "production":
        context = build_context(
            request=case.request, profile=profile, registry=registry, response=case.response
        )
        return context, diagnose(context)
    partner = case.partner if case.partner is not None else _UNRESOLVED
    context = build_context(
        request=case.request,
        profile=make_prod_profile(partner.credentials),
        registry=registry,
        response=case.response,
        partner=partner,
        now=PROD_NOW,
        staging_reference=profile,
        foreign_credential_owners=case.foreign_credential_owners,
    )
    return context, diagnose(context, production_registry())


def _body_line(field: str, value) -> str:
    return f'"{field}": {json.dumps(value, ensure_ascii=False)}'


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.name)
def test_no_confirmed_invalid_value_survives_in_the_corrected_command(case, registry, profile):
    """The property, over every golden case: a payload or header value a
    CONFIRMED finding called wrong is never printed back under "Corrected
    request". Credentials are the credential loop's, with their own rules, and
    stay out of this."""
    context, result = _golden(case, registry, profile)
    corrected = build_pair(context, result).corrected
    if not corrected:
        return
    body = dict(case.request.body)
    headers = {name.lower(): value for name, value in case.request.headers}
    for issue in result.issues:
        if (
            issue.confidence is not Confidence.CONFIRMED
            or issue.status is not ValidationStatus.INVALID
            or issue.category not in (IssueCategory.PAYLOAD, IssueCategory.HEADER)
        ):
            continue
        if issue.category is IssueCategory.HEADER:
            sent = headers.get(issue.field_name.lower())
            if sent is not None:
                assert f"{issue.field_name.lower()}: {sent}".lower() not in corrected.lower()
        elif issue.field_name in body and issue.rule_id != "PAYLOAD.UNDOCUMENTED_FIELD":
            assert _body_line(issue.field_name, body[issue.field_name]) not in corrected


# -- finding 3: a correct request is not handed back as a correction --------
@needs_bundle
def test_a_correct_request_with_a_body_gets_no_corrected_command(pinned, profile):
    context, result = _ticket(pinned, profile)
    assert not result.issues, "premise: nothing is wrong with this request"
    pair = build_pair(context, result)
    assert pair.corrected is None
    body = build_draft(context, result, subject="RC").body
    assert "Corrected request" not in body


# -- finding 4: no environment named that was never established -------------
@needs_bundle
def test_nothing_found_does_not_claim_staging(pinned, profile):
    context, result = _ticket(pinned, profile)
    body = build_draft(context, result, subject="RC").body
    assert "matches the expected configuration" in body
    assert "staging configuration" not in body


# -- finding 7: a host-less POST is completed too ---------------------------
@needs_bundle
def test_a_host_less_post_is_completed_where_the_environment_is_known(pinned, profile):
    context, result = _ticket(pinned, profile, url="/ekoapi/v3/tools/kyc/vehicle-rc")
    assert context.environment_confirmed, "premise: the UAT credentials settle it"
    corrected = build_pair(context, result).corrected
    assert "'https://staging.eko.in:25004/ekoapi/v3/tools/kyc/vehicle-rc'" in corrected


# -- finding 9: one header survives a replacement ---------------------------
def test_replace_header_updates_every_spelling_and_keeps_one():
    headers = {"Content-Type": "text/plain", "content_type": "text/plain", "x": "1"}
    _replace_header(headers, "content-type", "application/json")
    assert headers == {"Content-Type": "application/json", "x": "1"}
