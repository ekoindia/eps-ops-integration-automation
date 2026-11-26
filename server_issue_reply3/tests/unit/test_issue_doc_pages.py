"""Each reply links the exact page for the partner's issue (owner, 2026-10-07)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.domain.models import NormalizedResponse
from app.drafting.drafter import build_draft
from tests.conftest import FIXTURE_CREDENTIALS, good_headers, make_request

AUTH_PAGE = "https://eps.eko.in/docs/how-auth-works"
ERRORS_PAGE = "https://eps.eko.in/docs/error-codes"
ACTIVATE = "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/20810200/aeps-fingpay/activate"


@pytest.fixture(scope="module")
def bundle():
    return EndpointRegistry.load(Path("knowledge/eps_bundle.json"))


def _activate(bundle, profile, *, headers=None, body=None, response=None):
    base = {k: FIXTURE_CREDENTIALS[k] for k in ("initiator_id", "user_code")}
    request = make_request(
        url=ACTIVATE, method="PUT", headers=headers or good_headers(), body={**base, **(body or {})}
    )
    context = build_context(request=request, profile=profile, registry=bundle, response=response)
    return context, diagnose(context)


def test_a_credential_finding_links_the_authentication_page(bundle, profile):
    _context, result = _activate(bundle, profile, headers={**good_headers(), "developer_key": "wrong"})
    issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
    assert issue.docs_url == AUTH_PAGE


def test_a_call_to_make_first_links_that_apis_own_page(bundle, profile):
    """`state_id` carrying a state's name: the fix is a Get States call, and its
    page is the one that explains it -- not the activation page."""
    _context, result = _activate(
        bundle, profile, body={"office_address": {"state_id": "Madhya Pradesh", "city": "x"}}
    )
    lookups = [i for i in result.by_rule("PAYLOAD.LOOKUP_ID") if i.prerequisite_command]
    assert lookups, "premise"
    assert all(i.docs_url.startswith("https://eps.eko.in/docs/") for i in lookups)
    assert all("activate" not in i.docs_url for i in lookups)


def test_a_code_the_endpoint_does_not_document_links_the_error_page(bundle, profile):
    _context, result = _activate(bundle, profile, response=NormalizedResponse.build(http_status=403))
    found = result.by_rule("RESPONSE.HTTP_STATUS")
    assert found and found[0].docs_url == ERRORS_PAGE


def test_the_endpoints_own_page_is_never_repeated_as_a_finding_page(bundle, profile):
    context, result = _activate(bundle, profile, headers={**good_headers(), "developer_key": "wrong"})
    endpoint_page = context.endpoint.docs_url
    assert all(i.docs_url != endpoint_page for i in result.issues)


def test_the_reply_lists_each_page_once(bundle, profile):
    headers = {**good_headers(), "developer_key": "wrong", "secret-key": "wrong"}
    context, result = _activate(bundle, profile, headers=headers)
    body = build_draft(context, result, subject="Activation").body
    assert "Also relevant to the points above:" in body
    assert body.count(AUTH_PAGE) == 1
    assert context.endpoint.docs_url in body


def test_the_composer_reply_links_its_pages(bundle):
    from app.drafting.composer import Library, render
    from app.drafting.grounding import Grounding

    library = Library.load("knowledge/eps_bundle.json", bundle.endpoints())
    assert library.auth_docs_url == AUTH_PAGE
    spec = next(iter(library.specs.values()))
    grounding = Grounding(ok=True, endpoint_slug=spec.slug, environment="staging")
    from app.config.environments import StagingFoundation
    from app.config.masking import Secret
    from tests.conftest import make_prod_profile

    staging = StagingFoundation(
        host="staging.eko.in",
        port=25004,
        version_prefix="/ekoapi/v3",
        credentials={k: Secret(v) for k, v in FIXTURE_CREDENTIALS.items()},
        allow_secret_sharing=True,
    )
    draft = render(
        {"verdict": "answer", "points": [{"text": "x"}]},
        grounding,
        library,
        subject="Q",
        staging=staging,
        production=make_prod_profile(),
    )
    assert draft is not None
    assert spec.docs_url in draft.body and AUTH_PAGE in draft.body
