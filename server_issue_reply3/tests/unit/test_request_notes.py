"""Our own notes on a composed answer (2026-10-12), from the first live ones.

Both real mails were from Web Horizon on 2026-10-12. Every line we sent was a
verified doc quote, and neither reply said what was plainly wrong:

* Get All Services "returns nothing": the URL under "Staging Endpoint:" was the
  **production** address. The partner wrote back "still the same issue".
* BBPS Pay Bill 403: the call went to ``/ekoicici/v2/billpayments/paybill``,
  an old path. The reply's cURL had the right one and nothing said so.

And the first reply quoted "Self-serve credentials available immediately on
signup" to a partner whose call returned nothing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.drafting import composer
from app.drafting.grounding import check
from app.drafting.request_notes import address_note, path_note, relevant
from tests.unit.probe_support import STAGING_CREDS

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "knowledge" / "eps_bundle.json"

GET_ALL_SERVICES_MAIL = """We are currently integrating and testing the *Get All EKO Services API* and
are facing an issue where we are not receiving any response from the API.

*API Details:*

   - *API:* Get All Services
   - *Method:* GET
   - *Staging Endpoint:*
   https://api.eko.in:25002/ekoicici/v3/tools/catalog/service-codes?initiator_id={{INITIATOR_ID}}
   - *EKO Developer Reference:* https://eps.eko.in/docs/get-all-services
"""
GET_ALL_SERVICES_URL = (
    "https://api.eko.in:25002/ekoicici/v3/tools/catalog/service-codes?initiator_id={{INITIATOR_ID}}"
)

BBPS_MAIL = """We are facing an issue while processing bill payments through the *EKO BBPS
API*. The API request is failing with an *HTTP 403 – Forbidden* error.

   *API Endpoint:* /ekoicici/v2/billpayments/paybill
   *Host:* api.eko.in:25002
   *HTTP Method:* POST
   *HTTP Status Code:* 403
   *Date & Time:* 11 October 2026, 16:47:32
"""


@pytest.fixture(scope="module")
def registry() -> EndpointRegistry:
    return EndpointRegistry.load(BUNDLE)


@pytest.fixture(scope="module")
def library(registry) -> composer.Library:
    return composer.Library.load(BUNDLE, registry.endpoints(), field_values=registry.field_values)


@pytest.fixture
def profiles():
    settings = Settings.from_mapping(
        {
            "STAGING_BASE_HOST": "staging.eko.in",
            **{f"STAGING_{k.upper()}": v for k, v in STAGING_CREDS.items()},
        }
    )
    return {"staging": settings.staging_profile(), "production": settings.production_profile()}


def _spec(library, slug):
    return library.specs[slug]


# -- the address ---------------------------------------------------------------
def test_a_production_address_called_staging_is_named(profiles):
    note = address_note(GET_ALL_SERVICES_URL, GET_ALL_SERVICES_MAIL, **profiles)
    assert note == (
        "The address in your mail, https://api.eko.in:25002/ekoicici/v3, is our production "
        "server, not UAT (staging). UAT (staging) requests go to "
        "https://staging.eko.in/ekoapi/v3, with your UAT (staging) credentials."
    )


def test_a_staging_address_called_production_is_named(profiles):
    mail = "Production URL: https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan\nit fails"
    note = address_note("https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan", mail, **profiles)
    assert "is our UAT (staging) server, not production" in note
    assert "https://api.eko.in:25002/ekoicici/v3" in note


@pytest.mark.parametrize(
    "mail",
    [
        # labelled correctly
        "Production endpoint:\nhttps://api.eko.in:25002/ekoicici/v3/tools/x",
        # "staging" said, but far from the address: may be two different things
        "We tested on staging last week.\n\n\nNow:\nhttps://api.eko.in:25002/ekoicici/v3/tools/x",
        # both words beside it: not a mislabel we can name
        "Staging and production both fail: https://api.eko.in:25002/ekoicici/v3/tools/x",
        # no label at all
        "https://api.eko.in:25002/ekoicici/v3/tools/x returns nothing",
    ],
)
def test_no_note_without_a_wrong_label_beside_the_address(profiles, mail):
    assert address_note("https://api.eko.in:25002/ekoicici/v3/tools/x", mail, **profiles) == ""


def test_an_unknown_host_or_no_url_says_nothing(profiles):
    assert address_note("https://example.com/v3/x", "Staging: https://example.com/v3/x", **profiles) == ""
    assert address_note("", GET_ALL_SERVICES_MAIL, **profiles) == ""


# -- the path ------------------------------------------------------------------
def test_an_old_path_is_answered_with_the_documented_one(library, profiles):
    spec = _spec(library, "bbps-pay-bill")
    note = path_note(
        "https://api.eko.in:25002/ekoicici/v2/billpayments/paybill",
        spec,
        library.specs.values(),
        **profiles,
    )
    assert note == (
        "Your request calls /ekoicici/v2/billpayments/paybill. The current documented path "
        f"for {spec.name} is /ekoicici/v3{spec.path}, as in the sample request below."
    )


def test_a_host_less_path_is_read_too(library, profiles):
    note = path_note(
        "/ekoicici/v2/billpayments/paybill", _spec(library, "bbps-pay-bill"),
        library.specs.values(), **profiles,
    )
    assert "/ekoicici/v3/customer/payment/bbps" in note


def test_an_older_version_of_the_same_path_is_named(library, profiles):
    spec = _spec(library, "get-all-services")
    note = path_note(
        "https://api.eko.in:25002/ekoicici/v2" + spec.path, spec, library.specs.values(), **profiles
    )
    assert f"is /ekoicici/v3{spec.path}" in note


def test_a_staging_call_is_shown_the_staging_path(library, profiles):
    spec = _spec(library, "bbps-pay-bill")
    note = path_note(
        "https://staging.eko.in/ekoapi/v1/billpay", spec, library.specs.values(), **profiles
    )
    assert f"is /ekoapi/v3{spec.path}" in note


@pytest.mark.parametrize(
    "url",
    [
        # the documented path itself, on either environment
        "https://api.eko.in:25002/ekoicici/v3/tools/catalog/service-codes?initiator_id=1",
        "https://staging.eko.in/ekoapi/v3/tools/catalog/service-codes",
        # no version prefix: shorthand, not a different path
        "/tools/catalog/service-codes",
        "",
    ],
)
def test_the_documented_path_or_shorthand_says_nothing(library, profiles, url):
    spec = _spec(library, "get-all-services")
    assert path_note(url, spec, library.specs.values(), **profiles) == ""


def test_a_call_to_another_documented_api_is_left_alone(library, profiles):
    # The answer may be about a sibling API ("call Get Operator Parameters
    # first"); the partner's own call is not then "the wrong path".
    fetch = _spec(library, "bbps-fetch-bill")
    answered = _spec(library, "bbps-get-operator-parameters")
    for version in ("v3", "v2"):
        url = f"https://api.eko.in:25002/ekoicici/{version}{fetch.path}"
        assert path_note(url, answered, library.specs.values(), **profiles) == ""


# -- relevance -----------------------------------------------------------------
def _unit(library, ref):
    return library.knowledge.units[ref]


def test_a_quote_beside_the_point_is_dropped(library):
    unit = _unit(library, "topic:environments")
    quote = "Self-serve credentials available immediately on signup."
    assert not relevant(unit, quote, GET_ALL_SERVICES_MAIL)


def test_auth_and_error_topics_stay_for_a_403(library):
    assert relevant(_unit(library, "topic:auth"), "Current time in milliseconds since UNIX epoch", BBPS_MAIL)
    assert relevant(_unit(library, "topic:errors"), "Forbidden — incorrect secret-key or timestamp", BBPS_MAIL)


def test_the_auth_topic_needs_an_auth_signal(library):
    assert not relevant(_unit(library, "topic:auth"), "Current time in milliseconds", "the list is empty")


def test_an_endpoints_own_units_are_always_relevant(library):
    unit = _unit(library, "api:get-all-services:description")
    assert relevant(unit, "Returns the catalogue of services", "anything at all")


# -- the email -----------------------------------------------------------------
def _render(library, profiles, output, mail, url):
    grounding = check(output, library.knowledge, mail)
    assert grounding.ok, grounding.problems
    return composer.render(
        output, grounding, library, subject="s", partner_text=mail, request_url=url, **profiles
    )


GET_ALL_SERVICES_ANSWER = {
    "verdict": "ask",
    "environment": "staging",
    "environment_quote": "Staging Endpoint",
    "endpoint_slug": "get-all-services",
    "points": [
        {"ref": "api:get-all-services:description", "quote": "Returns the catalogue of services you can activate for your users"},
        {"ref": "topic:environments", "quote": "Self-serve credentials available immediately on signup."},
    ],
    "asks": ["response"],
}


def test_the_get_all_services_reply_names_the_production_address(library, profiles):
    draft = _render(library, profiles, GET_ALL_SERVICES_ANSWER, GET_ALL_SERVICES_MAIL, GET_ALL_SERVICES_URL)
    body = draft.body
    assert "is our production server, not UAT (staging)" in body
    assert "Self-serve credentials" not in body
    assert "Returns the catalogue of services" in body
    # Which environment they meant is open now, so both commands go.
    assert "on UAT (staging):" in body and "on production:" in body
    assert body.index("is our production server") < body.index("Returns the catalogue")


BBPS_ANSWER = {
    "verdict": "answer",
    "environment": "unknown",
    "environment_quote": "",
    "endpoint_slug": "bbps-pay-bill",
    "points": [
        {"ref": "topic:errors", "quote": "Forbidden — incorrect secret-key or timestamp."},
        {"ref": "api:bbps-pay-bill:summary", "quote": "Process a bill payment or recharge for any BBPS-connected biller."},
    ],
    "asks": [],
}


def test_the_bbps_reply_names_the_documented_path(library, profiles):
    draft = _render(library, profiles, BBPS_ANSWER, BBPS_MAIL, "/ekoicici/v2/billpayments/paybill")
    assert "Your request calls /ekoicici/v2/billpayments/paybill." in draft.body
    assert "Forbidden — incorrect secret-key or timestamp." in draft.body


def test_an_answer_with_nothing_relevant_left_is_not_rendered(library, profiles):
    output = {**GET_ALL_SERVICES_ANSWER, "verdict": "answer", "asks": [],
              "points": [GET_ALL_SERVICES_ANSWER["points"][1]]}
    draft = _render(library, profiles, output, "Get All Services gives nothing back", "")
    assert draft is None
