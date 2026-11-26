"""A console screenshot names its endpoint; it does not put it in the URL.

Every case here comes from one real ticket ("api issue", 2026-08-28): a partner
screenshotted the API console, and the only URL on the page was the base URL.
The endpoint therefore resolved to nothing, the staging service advisory keyed
on that endpoint never fired, and the reply told the partner that seven fields
were "not present in the request you shared" -- about a screenshot that
contained two of them -- and handed them a cURL to an empty path.

The screenshot text below is the real OCR output for that attachment, kept
verbatim. Its awkward parts are the point: the navigation sidebar contributes
two *other* documented endpoint names, and OCR read "financier info" as
"financial info", so neither a name match nor an exact summary match works
alone.
"""

from __future__ import annotations

import json

import pytest

from app.apidocs.identify import identify
from app.apidocs.models import EndpointSpec, ErrorScenario, ResponseType
from app.apidocs.registry import EndpointRegistry
from app.diagnosis.advisories import AdvisoryRegistry
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.domain.enums import EvidenceSource, ValidationStatus
from app.domain.models import Attachment, Message, NormalizedRequest
from app.drafting.drafter import build_draft
from app.evidence.normalizer import normalize_messages

RC_SUMMARY = (
    "Verify a vehicle's registration certificate (RC) in real time — owner details, "
    "chassis/engine numbers, insurance validity, blacklist status, permits, fitness, and "
    "financier info via the VAHAN national database."
)

#: What the OCR of the real attachment returned, unedited.
SCREENSHOT = """Verify a vehicle's registration certificate (RC) in real time — owner details,
chassis/engine numbers, insurance validity, blacklist status, permits, fitness, and
financial info via the VAHAN national database.
UAT Base URL https://staging.eko.in/ekoapi/v3
Send
All
developerKey & accessKey
Request Headers 5
Response Headers 10
Body
text/html
HTTP Status 403 - Forbidden
type Status report
message Forbidden
description Access to the specified resource (Forbidden) has been forbidden.
EKO
Vehicle & RC Verification
Authentication Required
Your UAT/sandbox developer key, sent on every request.
Value: fdac38985a856b66c90e4ebdd830c6ac
Your UAT/sandbox access key. Used only to compute the per-request HMAC signature locally... More
Value: af5fad4e-05d3-11f0-4bad-bfb8e9323fba
Query Parameters
Key
Value
Request Body
JSON
1 {
2 "initiator_id": "8000019797",
3 "vehicle_number": "KL01CH0627"
4 }
Code Snippet
Reverse Geocoding POST
Voter ID Verification POST
"""


def spec(slug: str, name: str, path: str, summary: str, method: str = "POST") -> EndpointSpec:
    return EndpointSpec(
        slug=slug, name=name, method=method, path=path, summary=summary,
        docs_url=f"https://eps.eko.in/docs/{slug}",
    )


VEHICLE_RC = spec("vehicle-rc", "Vehicle & RC Verification", "/tools/kyc/vehicle-rc", RC_SUMMARY)
#: The sidebar entries. Their names appear in the screenshot verbatim, which is
#: what makes name matching alone useless here.
REVERSE_GEOCODING = spec(
    "reverse-geocoding", "Reverse Geocoding", "/tools/kyc/reverse-geocoding",
    "Resolve a latitude and longitude pair to a postal address.",
)
VOTER_ID = spec(
    "voter-id", "Voter ID Verification", "/tools/kyc/voter-id",
    "Verify an EPIC number against the electoral roll and return the elector's details.",
)
CONSOLE_ENDPOINTS = (VEHICLE_RC, REVERSE_GEOCODING, VOTER_ID)


# -- identification ---------------------------------------------------------
def test_the_screenshot_identifies_the_endpoint_it_is_about():
    found = identify(CONSOLE_ENDPOINTS, SCREENSHOT)
    assert found is not None
    assert found.path == "/tools/kyc/vehicle-rc"
    # The summary is what decided it -- three names matched.
    assert found.basis == "summary"
    assert found.excerpt


def test_ocr_mangling_a_word_of_the_summary_does_not_defeat_it():
    """The real OCR read "financier info" as "financial info"."""
    assert "financial info" in SCREENSHOT
    assert "financier info" not in SCREENSHOT
    assert identify(CONSOLE_ENDPOINTS, SCREENSHOT) is not None


def test_three_matching_names_and_no_summary_identify_nothing():
    """The sidebar on its own. Two plausible candidates mean we do not know."""
    sidebar = "Vehicle & RC Verification POST\nReverse Geocoding POST\nVoter ID Verification POST"
    assert identify(CONSOLE_ENDPOINTS, sidebar) is None


def test_a_single_named_endpoint_is_identified_from_prose():
    text = "We are testing the Voter ID Verification call and getting a 403."
    found = identify(CONSOLE_ENDPOINTS, text)
    assert found is not None and found.path == "/tools/kyc/voter-id"
    assert found.basis == "name"


def test_two_endpoints_with_near_identical_summaries_identify_nothing():
    shared = "Verify a permanent account number against the income tax database and return status."
    pair = (
        spec("pan-lite", "PAN Lite", "/tools/kyc/pan-lite", shared),
        spec("pan-advanced", "PAN Advanced", "/tools/kyc/pan-advanced", shared),
    )
    assert identify(pair, shared) is None


def test_a_one_word_endpoint_name_is_never_matched_on_its_own():
    """"Recharge" appears in half the pages a partner might screenshot."""
    one_word = (spec("recharge", "Recharge", "/payment/recharge", "Top up a mobile number."),)
    assert identify(one_word, "my recharge is failing") is None


def test_no_endpoints_and_no_text_are_both_safe():
    assert identify((), SCREENSHOT) is None
    assert identify(CONSOLE_ENDPOINTS, "") is None


# -- the extraction gaps the same screenshot exposed ------------------------
def screenshot_request(text: str = SCREENSHOT) -> NormalizedRequest:
    message = Message(
        message_id="msg-1",
        body="getting this issue when using my keys and initiator ids. any issue from my "
        "sie.please assist",
        sender="partner <partner@example.com>",
        subject="api issue",
        attachments=(
            Attachment(
                attachment_id="att-1",
                filename="console.png",
                content_type="image/png",
                text=text,
                source=EvidenceSource.ATTACHMENT_OCR,
            ),
        ),
    )
    request, _ = normalize_messages([message], CONSOLE_ENDPOINTS)
    return request


def test_a_value_line_takes_its_label_from_the_line_above():
    """A console renders the description above the filled-in box."""
    assert screenshot_request().header("developer_key") == "fdac38985a856b66c90e4ebdd830c6ac"


def test_the_access_key_box_is_not_attributed_to_the_developer_key():
    """The lookback stops at the previous ``Value:`` line.

    Without that stop, the second box in the column inherits the first box's
    label -- reporting one credential's value as another's, which is worse than
    not reading it at all. "access key" is deliberately mapped to no credential.
    """
    request = screenshot_request()
    values = {value for _, value in request.headers} | {
        str(value) for _, value in request.body
    }
    assert "af5fad4e-05d3-11f0-4bad-bfb8e9323fba" not in values


def test_a_request_body_behind_a_line_number_gutter_is_read():
    body = dict(screenshot_request().body)
    assert body["initiator_id"] == "8000019797"
    assert body["vehicle_number"] == "KL01CH0627"


def test_a_gutter_is_only_stripped_when_the_numbers_really_run():
    """Two numbered lines are not a gutter, and a bare value never is."""
    from app.evidence.extractor import _strip_gutter

    assert _strip_gutter('{\n1 "a": 1,\n2 "b": 2\n}') is None
    assert _strip_gutter('{\n"amount":\n100\n}') is None
    assert _strip_gutter('{\n1 "a": 1,\n2 "b": 2,\n3 "c": 3\n}') is not None


def test_a_status_followed_by_a_dash_and_its_reason_is_read():
    """"HTTP Status 403 - Forbidden" is how a console prints it."""
    message = Message(
        message_id="msg-1",
        body="HTTP Status 403 - Forbidden",
        sender="partner <partner@example.com>",
    )
    _, response = normalize_messages([message])
    assert response is not None and response.http_status == 403


# -- the whole case ---------------------------------------------------------
@pytest.fixture
def console_registry() -> EndpointRegistry:
    return EndpointRegistry.from_bundle(
        {
            "apis": [
                {
                    "slug": s.slug, "name": s.name, "method": s.method, "path": s.path,
                    "summary": s.summary, "docsUrl": s.docs_url,
                }
                for s in CONSOLE_ENDPOINTS
            ],
            "meta": {"bundleVersion": "test"},
        }
    )


@pytest.fixture
def rc_advisory(tmp_path) -> AdvisoryRegistry:
    """The real advisory, including its production fallback."""
    path = tmp_path / "advisories.json"
    path.write_text(
        json.dumps(
            {
                "staging": {
                    "/tools/kyc/vehicle-rc": {
                        "summary": "Vehicle RC verification on the staging/UAT environment is "
                        "not working correctly at this time.",
                        "our_end": True,
                        "since": "2026-09-01",
                        "fallback_name": "RC Verification",
                        "fallback_method": "POST",
                        "fallback_url": "https://api.eko.in/ekoicici/v3/tools/kyc/rc-verification",
                        "fallback_note": "Please use the production URL along with the "
                        "production credentials already shared with you.",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return AdvisoryRegistry.load(path)


def console_context(console_registry, profile, rc_advisory):
    return build_context(
        request=screenshot_request(),
        profile=profile,
        registry=console_registry,
        advisories=rc_advisory,
    )


def test_the_endpoint_is_resolved_although_the_url_carries_only_the_base(
    console_registry, profile, rc_advisory
):
    context = console_context(console_registry, profile, rc_advisory)
    assert context.request.url == "https://staging.eko.in/ekoapi/v3"
    assert context.endpoint_path == "/tools/kyc/vehicle-rc"
    assert context.endpoint_status is ValidationStatus.VALID
    assert context.endpoint_from_text is True


def test_a_url_that_names_an_endpoint_always_wins(console_registry, profile, rc_advisory):
    """Identification is a fallback, never an override of what they sent."""
    request = screenshot_request()
    replaced = NormalizedRequest.build(
        url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/voter-id",
        method="POST",
        identified_endpoint_path="/tools/kyc/vehicle-rc",
    )
    assert request.identified_endpoint_path == "/tools/kyc/vehicle-rc"
    context = build_context(
        request=replaced, profile=profile, registry=console_registry, advisories=rc_advisory
    )
    assert context.endpoint_path == "/tools/kyc/voter-id"
    assert context.endpoint_from_text is False


def test_the_identification_is_what_makes_the_advisory_reachable(
    console_registry, profile, rc_advisory
):
    """The regression this whole module exists for."""
    context = console_context(console_registry, profile, rc_advisory)
    assert context.advisory() is not None
    assert diagnose(context).has_rule("SERVICE.ADVISORY")


def test_an_identified_endpoint_changes_the_diagnosis_identity(
    console_registry, profile, rc_advisory
):
    """Otherwise the idempotency store reads the new result as the old one."""
    identified = console_context(console_registry, profile, rc_advisory)
    blind = build_context(
        request=NormalizedRequest.build(url=identified.request.url),
        profile=profile,
        registry=console_registry,
        advisories=rc_advisory,
    )
    assert identified.fingerprint() != blind.fingerprint()


def test_the_default_is_still_to_refuse_because_the_problem_is_ours(
    console_registry, profile, rc_advisory
):
    context = console_context(console_registry, profile, rc_advisory)
    draft = build_draft(context, diagnose(context), subject="api issue")
    assert not draft.should_create
    assert draft.refusal_code == "our_end"


def test_the_override_says_staging_is_down_and_sends_them_to_production(
    console_registry, profile, rc_advisory
):
    context = console_context(console_registry, profile, rc_advisory)
    draft = build_draft(
        context, diagnose(context), subject="api issue", allow_our_end=True
    )
    assert draft.should_create
    body = draft.body
    assert "not working correctly at this time" in body
    assert "production environment instead" in body
    assert "https://api.eko.in/ekoicici/v3/tools/kyc/rc-verification" in body
    # The reason comes before the workaround, not after it.
    assert body.index("not working correctly") < body.index("production environment instead")
    # And the corrected command names the endpoint rather than an empty path.
    assert "/ekoapi/v3/tools/kyc/vehicle-rc" in body


def test_the_reply_no_longer_claims_supplied_values_were_absent(
    console_registry, profile, rc_advisory
):
    """The false statement that prompted this work.

    The screenshot carries a developer key and an initiator ID, so the reply
    must report them as wrong -- not as missing.
    """
    context = console_context(console_registry, profile, rc_advisory)
    draft = build_draft(
        context, diagnose(context), subject="api issue", allow_our_end=True
    )
    body = draft.body
    assert "Provided: fdac38985a856b66c90e4ebdd830c6ac" in body
    assert "Provided: 8000019797" in body
    developer_key_block = body[body.index("Developer Key") : body.index("Developer Key") + 200]
    assert "not present in the request you shared" not in developer_key_block


class TestTheSlugTheyCopiedFromTheDocsUrl:
    """The signal that resolved a ticket whose body named no path at all.

    Its subject line was `UAT Blocked: Getting 461 "Incorrect model name" for
    activate-aeps-fingpay`. The endpoint went unresolved, so every
    endpoint-scoped check stayed silent -- including the two that hold the
    answer to the question the partner asked.
    """

    def test_a_slug_in_the_subject_identifies_the_endpoint(self):
        found = identify(
            CONSOLE_ENDPOINTS,
            'UAT Blocked: Getting 461 "Incorrect model name" for voter-id',
        )
        assert found is not None
        assert found.path == "/tools/kyc/voter-id"
        assert found.basis == "slug"

    def test_an_underscored_slug_is_the_same_slug(self):
        found = identify(CONSOLE_ENDPOINTS, "we are blocked on voter_id")
        assert found is not None and found.path == "/tools/kyc/voter-id"

    def test_the_same_words_with_spaces_are_not_a_slug(self):
        """**The whole strength of the signal**, and the reason it is matched on
        the raw text rather than the normalised word stream.

        A slug is an identifier a partner can only have copied out of a
        documentation URL. The same words separated by spaces are just English
        -- read off the word stream, `send-otp` would match "we send OTP to the
        sender" and score the full margin over the name of the endpoint the mail
        is actually about. Here the endpoint is still identified, by its *name*,
        which is the weaker claim and the correct one.
        """
        found = identify(
            CONSOLE_ENDPOINTS,
            "We are testing the Voter ID Verification call and getting a 403.",
        )
        assert found is not None and found.basis == "name"

    def test_a_slug_inside_a_longer_slug_does_not_compete(self):
        """Six of the bundle's slugs contain another one. Crediting both scores
        two endpoints identically, the margin check then finds no leader, and a
        partner who named their endpoint exactly gets nothing."""
        endpoints = (
            spec("inner-thing", "Inner Thing", "/a/inner", "One inner thing."),
            spec(
                "wrapped-inner-thing",
                "Wrapped Inner Thing",
                "/a/outer",
                "One wrapped inner thing.",
            ),
        )
        found = identify(endpoints, "blocked on wrapped-inner-thing today")
        assert found is not None and found.path == "/a/outer"

    def test_a_one_word_slug_is_never_matched_alone(self):
        """`cin` and `ip` are the two in the bundle, and both are ordinary words
        in a support mail."""
        endpoints = (
            spec("cin", "CIN Verification", "/tools/kyc/cin", "Verify a CIN."),
        )
        assert identify(endpoints, "our cin lookup is failing") is None


# -- the response code ------------------------------------------------------
# A second shape, and no screenshot in it. The partner reports a failure by
# pasting the *response* and never the request: no URL, no slug, and prose that
# names the call the way they say it out loud. Every signal above scores zero.
#
# Real ticket, 2026-09-16: "BWSSB (Water) BBPS Bill Payment failing". It was
# refused `environment_unknown` with six findings, all of them false -- five
# AUTH.* fields "missing" from a request nobody had pasted. The bundle knew what
# the mail was about the whole time: `208` is `bbps-pay-bill`'s documented
# "amount does not match the bill", and no other endpoint documents it.

PAY_BILL = EndpointSpec(
    slug="bbps-pay-bill", name="Pay BBPS Bill", method="POST",
    path="/customer/payment/bbps",
    summary="Process a bill payment or recharge for any BBPS-connected biller.",
    response_types=(
        ResponseType(id=333, meaning="Payment successful."),
        ResponseType(id=208, meaning="Amount does not match the bill.",
                     next_slug="bbps-fetch-bill"),
    ),
    success_response_type_id=333,
)
FETCH_BILL = EndpointSpec(
    slug="bbps-fetch-bill", name="Fetch BBPS Bill", method="GET",
    path="/customer/payment/bbps/bill",
    summary="Retrieve the live bill amount and customer name for a biller.",
    response_types=(ResponseType(id=1468, meaning="The bill could not be fetched."),),
)
#: Two endpoints documenting one id, which is six of the bundle's 35.
GET_SENDER = EndpointSpec(
    slug="dmt-get-sender", name="Get DMT Sender", method="GET", path="/dmt/sender",
    summary="Look up a remitter by mobile number.",
    response_types=(ResponseType(id=309, meaning="Sender found."),),
)
ONBOARD_SENDER = EndpointSpec(
    slug="dmt-onboard-sender", name="Onboard DMT Sender", method="POST",
    path="/dmt/sender/onboard", summary="Register a new remitter.",
    response_types=(ResponseType(id=309, meaning="Sender found."),),
)
BBPS_ENDPOINTS = (PAY_BILL, FETCH_BILL, GET_SENDER, ONBOARD_SENDER)

#: The real mail, trimmed. Note what is *not* here: no URL, no slug, and
#: "Pay Bill" is not the documented name ("Pay BBPS Bill"), so `_contains`
#: fails on it.
RESPONSE_ONLY = """We are facing a consistent failure when paying BWSSB (Water)
utility bills via your BBPS Bill Payment API. The Fetch Bill call works
correctly. However, the subsequent Pay Bill call always fails:

  response_type_id: 208
  status: 208
  message: utility.payment.failed HGPay/Biller server is down!!!

Could you please confirm whether the BWSSB biller is currently down at your end?
"""


class TestTheResponseCode:
    def test_a_pasted_response_code_identifies_the_endpoint(self):
        found = identify(BBPS_ENDPOINTS, RESPONSE_ONLY)
        assert found is not None
        assert found.path == PAY_BILL.path
        assert found.basis == "response code"
        assert found.excerpt == "response_type_id: 208"

    def test_nothing_else_in_that_mail_identifies_anything(self):
        """The regression this guards. Strip the labels and every other signal
        scores zero -- which is the state the live ticket was diagnosed in."""
        without_labels = RESPONSE_ONLY.replace("response_type_id:", "code was").replace(
            "status:", "and"
        )
        assert identify(BBPS_ENDPOINTS, without_labels) is None

    def test_a_bare_number_is_never_read(self):
        """It carries the full margin, and `208` is an amount far more often
        than it is a response type."""
        assert identify(BBPS_ENDPOINTS, "we paid 208 rupees and it failed") is None

    def test_an_id_two_endpoints_document_identifies_neither(self):
        """`309` says which *pair* the partner is in, not which call."""
        assert identify(BBPS_ENDPOINTS, "we get response_type_id: 309 every time") is None

    def test_an_http_status_under_a_bare_status_label_is_not_a_response_id(self):
        """`status: 404` is the partner's own web server, not our API."""
        endpoints = (
            EndpointSpec(
                slug="a-thing", name="A Thing", method="POST", path="/a/thing",
                summary="Does a thing.",
                response_types=(ResponseType(id=404, meaning="Not our HTTP 404."),),
            ),
        )
        assert identify(endpoints, "the call returns status: 404 for us") is None

    def test_but_the_named_field_is_trusted_even_on_an_http_looking_code(self):
        """`308` is HTTP "Permanent Redirect" *and* `dmt-get-sender`'s documented
        "Sender not found" -- filtering it everywhere would suppress the signal
        on one of the commonest DMT tickets there is. Under `response_type_id`
        there is no ambiguity to resolve."""
        endpoints = (
            EndpointSpec(
                slug="dmt-get-sender", name="Get DMT Sender", method="GET",
                path="/dmt/sender", summary="Look up a remitter.",
                response_types=(ResponseType(id=308, meaning="Sender not found."),),
            ),
        )
        found = identify(endpoints, "every lookup comes back response_type_id: 308")
        assert found is not None and found.basis == "response code"

    def test_an_id_another_endpoint_documents_as_an_error_is_not_unique(self):
        """`308` is a response type on `dmt-get-sender` only -- and an error
        scenario on both PPI get-sender calls. Counting `responseTypes` alone
        pinned a PPI partner's 308 to the DMT call, as if the code had named it."""
        dmt = EndpointSpec(
            slug="dmt-get-sender", name="Get DMT Sender", method="GET",
            path="/dmt/sender", summary="Look up a remitter.",
            response_types=(ResponseType(id=308, meaning="Sender not found."),),
        )
        ppi = EndpointSpec(
            slug="ppi-levin-get-sender", name="Get PPI Sender", method="GET",
            path="/ppi/levin/sender", summary="Look up a PPI sender.",
            error_scenarios=(
                ErrorScenario(
                    scenario="Sender not found", http_status=200, body_status=308,
                    response_type_id=308,
                ),
            ),
        )
        text = "every lookup comes back response_type_id: 308"
        assert identify((dmt,), text) is not None, "premise: unique without the PPI call"
        assert identify((dmt, ppi), text) is None
