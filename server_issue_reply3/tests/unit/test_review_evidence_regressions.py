"""Evidence and rule faults from the 2026-09-24 review, each through the real chain.

Every case here was reproduced as `normalize_messages -> build_context ->
diagnose` on a hand-written thread before it was fixed, which is the path a live
ticket takes -- the golden suite builds its requests directly and could not see
most of these. Each asserts the property the reply depends on, not the mechanism.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence, EvidenceSource, ValidationStatus
from app.domain.models import Attachment, Message
from app.evidence.normalizer import normalize_messages
from app.evidence.repair import known_api_names

_BUNDLE = Path(__file__).resolve().parents[2] / "knowledge" / "eps_bundle.json"

HEADERS = """--header 'developer_key: fakedevkey000000000000000000000f' \\
--header 'secret-key: FAKEsecretKEYvalue000000000000000000000000=' \\
--header 'secret-key-timestamp: 1700000000000' \\
--header 'Content-Type: application/json' \\"""

PAN_CURL = f"""curl --location 'https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced' \\
{HEADERS}
--data '{{"initiator_id": "9999999999", "user_code": "20810200", "pan": "ABCDE1234F"}}'"""


@pytest.fixture(scope="module")
def bundle() -> EndpointRegistry:
    return EndpointRegistry.load(_BUNDLE)


def _diagnose(bundle, profile, *bodies: str, attachments=None):
    messages = [
        Message(
            message_id=f"m{i}",
            body=body,
            sender="dev@partner.example",
            attachments=tuple((attachments or {}).get(i, ())),
        )
        for i, body in enumerate(bodies)
    ]
    request, response = normalize_messages(
        messages, bundle.endpoints(), known_api_names("/ekoapi/v3", "/ekoicici/v3")
    )
    context = build_context(request=request, profile=profile, registry=bundle, response=response)
    return request, diagnose(context)


def _confirmed(result, rule_id: str):
    return [i for i in result.by_rule(rule_id) if i.confidence is Confidence.CONFIRMED]


# ---------------------------------------------------------------- 1. curl prose


@pytest.mark.parametrize("caption", ["Curl request is below:", "Curl we're using:"])
def test_a_prose_line_starting_with_curl_does_not_displace_the_command(
    bundle, profile, caption
):
    """`url='request'` at P_STRUCTURED won the URL and set the real command
    aside; the apostrophe in "we're", closed by the one in "It's", swallowed the
    command into one bad URL."""
    body = f"Hi team,\n\n{caption}\n{PAN_CURL}\n\nIt's failing since morning.\n"
    request, result = _diagnose(bundle, profile, body)
    assert request.url == "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"
    assert request.set_aside_calls == ()
    assert not [i for i in result.issues if i.rule_id.startswith("URL.")]


# ------------------------------------------------------- 2. non-ASCII credentials


def test_a_hand_masked_credential_with_an_ellipsis_does_not_crash(bundle, profile):
    """`compare_digest` raised TypeError on `…`, so the thread failed every run."""
    body = (
        "Hi, we get 403 on PAN verification.\n\nHeaders we send:\n"
        "developer_key: 7d3f9a…b21c\nsecret-key: 12ePTZolsOAaZbXd7qaA+7hUIJT…\n"
    )
    _request, result = _diagnose(bundle, profile, body)
    assert not result.by_rule("ENGINE.RULE_ERROR")


def test_an_interior_ellipsis_is_a_mask_and_matching_ends_are_not_a_fault(bundle, profile):
    """Once the crash was gone, `fakede…000f` -- right at both visible ends --
    became a CONFIRMED wrong Developer Key: the accusation this project fears."""
    body = PAN_CURL.replace(
        "developer_key: fakedevkey000000000000000000000f", "developer_key: fakede…000f"
    )
    _request, result = _diagnose(bundle, profile, body)
    assert not _confirmed(result, "AUTH.DEVELOPER_KEY")
    assert result.by_rule("AUTH.DEVELOPER_KEY")[0].confidence is Confidence.UNCONFIRMED


# ---------------------------------------------------------- 3. callback URL label


def test_a_callback_url_is_not_the_request_url(bundle, profile):
    body = (
        "Hi team,\n\nWe have set our callback URL: https://api.partnerco.com/eko/webhook "
        "for DMT.\nThe transfer returns status 0 but we never get the callback.\n\n"
        "developer_key: fakedevkey000000000000000000000f\n"
    )
    request, result = _diagnose(bundle, profile, body)
    assert request.url is None
    assert not result.by_rule("URL.HOST")
    assert not result.by_rule("URL.API_VERSION")


@pytest.mark.parametrize("label", ["URL", "Our URL", "Our API URL"])
def test_a_url_label_naming_one_of_our_hosts_still_reads(bundle, profile, label):
    """"our" qualifies a callback, never an Eko host: that is the request."""
    body = f"{label}: https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced\n"
    request, _result = _diagnose(bundle, profile, body)
    assert request.url == "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"


# ------------------------------------------------------ 5. form-encoded has no types

DMT_FORM = """curl --location 'https://staging.eko.in:25004/ekoapi/v3/customer/payment/dmt-fino' \\
--header 'developer_key: fakedevkey000000000000000000000f' \\
--header 'secret-key: FAKEsecretKEYvalue000000000000000000000000=' \\
--header 'secret-key-timestamp: 1700000000000' \\
--header 'Content-Type: application/x-www-form-urlencoded' \\
--data-urlencode 'initiator_id=9999999999' \\
--data-urlencode 'recipient_id=10012345' \\
--data-urlencode 'amount=AMOUNT' \\
--data-urlencode 'customer_id=9876543210' \\
--data-urlencode 'client_ref_id=abc123' \\
--data-urlencode 'otp=123456' \\
--data-urlencode 'otp_ref_id=xyz'"""


def test_a_form_encoded_number_is_not_a_type_fault(bundle, profile):
    """The Guide's own DMT shape: every value is text on the wire."""
    _request, result = _diagnose(bundle, profile, DMT_FORM.replace("AMOUNT", "100"))
    assert not result.by_rule("PAYLOAD.TYPE")


def test_a_form_encoded_value_that_is_not_a_number_is_still_reported(bundle, profile):
    _request, result = _diagnose(bundle, profile, DMT_FORM.replace("AMOUNT", "hundred"))
    assert [i.field_name for i in result.by_rule("PAYLOAD.TYPE")] == ["amount"]


def test_a_json_string_where_a_number_belongs_is_still_reported(bundle, profile):
    body = f"""curl --location 'https://staging.eko.in:25004/ekoapi/v3/customer/payment/dmt-fino' \\
{HEADERS}
--data '{{"initiator_id": "9999999999", "recipient_id": 10012345, "amount": "100",
"customer_id": "9876543210", "client_ref_id": "abc123", "otp": "123456", "otp_ref_id": "x"}}'"""
    _request, result = _diagnose(bundle, profile, body)
    assert [i.field_name for i in result.by_rule("PAYLOAD.TYPE")] == ["amount"]


# ------------------------------------------------- 6. a typed label is not a body


def test_a_typed_credential_line_is_not_a_request_body(bundle, profile):
    """`Initiator ID: …` put one value into `body`, and every other documented
    field was then CONFIRMED missing "from the request body" nobody shared."""
    body = (
        "Hi team,\n\nWe are getting an error on PAN verification.\n"
        "URL: https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced\n"
        "Initiator ID: 9999999999\n"
    )
    request, result = _diagnose(bundle, profile, body)
    assert request.body_from_labels_only
    issues = result.by_rule("PAYLOAD.REQUIRED_FIELD")
    assert [i.field_name for i in issues] == ["request_body"]
    assert issues[0].confidence is Confidence.UNCONFIRMED


def test_a_pasted_body_missing_a_field_is_still_confirmed(bundle, profile):
    request, result = _diagnose(bundle, profile, PAN_CURL)
    assert not request.body_from_labels_only
    assert "name" in {i.field_name for i in _confirmed(result, "PAYLOAD.REQUIRED_FIELD")}


# ------------------------------------------ 8. a masked or short Aadhaar, unquoted

ACTIVATE = """curl --location --request PUT 'https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/20810200/aeps-fingpay/activate' \\
  --header 'developer_key: fakedevkey000000000000000000000f' \\
  --header 'secret-key: FAKEsecretKEYvalue000000000000000000000000=' \\
  --header 'secret-key-timestamp: 1700000000000' \\
  --form 'form-data={"initiator_id":"9999999999","user_code":"20810200","aadhar":"AADHAR","modelname":"MANTRA","devicenumber":"123","latlong":"28.6,77.2","account":"1234","ifsc":"SBIN0007515","shop_type":"1","office_address":{"line":"x","city":"y","state_id":"1","pincode":"110001"},"address_as_per_proof":{"line":"x","city":"y","state_id":"1","pincode":"110001"}}' \\
  --form 'pan_card=@/tmp/a.png' --form 'aadhar_front=@/tmp/b.png' --form 'aadhar_back=@/tmp/c.png'
"""


def test_a_masked_aadhaar_is_not_a_shape_fault(bundle, profile):
    _request, result = _diagnose(bundle, profile, ACTIVATE.replace("AADHAR", "XXXXXXXX9012"))
    [issue] = result.by_rule("PAYLOAD.FIELD_SHAPE")
    assert issue.confidence is Confidence.UNCONFIRMED
    assert issue.status is ValidationStatus.UNCONFIRMED
    assert issue.provided_value is None


def test_a_wrong_length_aadhaar_is_reported_by_length_and_never_quoted(bundle, profile):
    aadhaar = "23456789012"
    _request, result = _diagnose(bundle, profile, ACTIVATE.replace("AADHAR", aadhaar))
    [issue] = result.by_rule("PAYLOAD.FIELD_SHAPE")
    assert issue.confidence is Confidence.CONFIRMED
    assert issue.provided_value is None
    assert aadhaar not in issue.explanation + issue.solution
    assert "11" in issue.explanation


# ------------------------------------------------------- 9. an OCR'd URL misread

POSTMAN_SHOT = """POST  https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced  Send
Headers
developer_key fakedevkey000000000000000000000f
secret-key FAKEsecretKEYvalue000000000000000000000000=
secret-key-timestamp 1700000000000
"""


def _ocr(text: str) -> dict:
    return {0: [Attachment("a1", "shot.png", "image/png", text, EvidenceSource.ATTACHMENT_OCR)]}


@pytest.mark.parametrize(
    ("misread", "rule_id"),
    [(":2S004/", "URL.MALFORMED"), ("staging.ek0.in", "URL.HOST"), (":25094/", "URL.PORT")],
)
def test_a_one_glyph_ocr_misread_of_the_url_is_not_confirmed(bundle, profile, misread, rule_id):
    shot = POSTMAN_SHOT
    if misread.startswith(":"):
        shot = shot.replace(":25004/", misread)
    else:
        shot = shot.replace("staging.eko.in", misread)
    _request, result = _diagnose(
        bundle, profile, "Hi, PAN API gives error, screenshot attached.", attachments=_ocr(shot)
    )
    [issue] = result.by_rule(rule_id)
    assert issue.confidence is Confidence.UNCONFIRMED
    assert "as text" in issue.solution


def test_a_genuinely_different_host_in_a_screenshot_is_still_confirmed(bundle, profile):
    """Provenance alone never softens a finding -- that would excuse every
    screenshot ticket whose host really is wrong."""
    shot = POSTMAN_SHOT.replace("staging.eko.in", "api.eko.in")
    _request, result = _diagnose(bundle, profile, "Hi, see screenshot.", attachments=_ocr(shot))
    assert _confirmed(result, "URL.HOST")


def test_a_typed_lookalike_host_is_still_confirmed(bundle, profile):
    _request, result = _diagnose(bundle, profile, PAN_CURL.replace("staging.eko.in", "staging.ek0.in"))
    assert _confirmed(result, "URL.HOST")


# ------------------------------------------------------ 10. an amount is no status


def test_an_amount_is_not_an_http_status(bundle, profile):
    body = f"Hi team, we are unable to verify PAN for amount of Rs 500.\n\n{PAN_CURL}\n"
    _request, result = _diagnose(bundle, profile, body)
    assert not result.by_rule("RESPONSE.HTTP_STATUS")


def test_a_reported_status_still_reads(bundle, profile):
    _request, result = _diagnose(bundle, profile, f"{PAN_CURL}\n\nResponse: 500\n")
    assert result.by_rule("RESPONSE.HTTP_STATUS")


@pytest.mark.parametrize(
    "address",
    [
        "#303, 2nd Floor, AECS Layout Main Rd,",
        "# 303, 2nd Floor, AECS Layout Main Rd,",
        "Flat 303, Sri Nivasa Reddy Layout,",
        "Shop No 303, Brookfield.",
        "Plot 404, Marathahalli,",
    ],
)
def test_an_address_in_a_signature_is_not_a_status(address):
    """ORBITSOFT, 2026-10-05: "#303, 2nd Floor" in a signature became "the API
    responded with transaction status 303. OTP expired." on a 401 ticket."""
    from app.evidence.extractor import extract_from_thread

    body = f"Thanks & Regards,\nShruti\n\nORBITSOFT Software Services Pvt. Ltd\n\n{address}\n"
    message = Message(message_id="m0", body=body, sender="dev@partner.example")
    statuses = [c.value for c in extract_from_thread([message], ()) if c.field_name == "response_status"]
    assert statuses == []


def test_a_signature_on_a_later_message_does_not_replace_the_reported_status(bundle, profile):
    """The shape of the real thread: the 401 is reported once, and every later
    message is a short chase carrying only the signature -- whose number won,
    because the latest message is preferred."""
    signature = "Thanks & Regards,\nShruti\n\nORBITSOFT Software Services Pvt. Ltd\n\n#303, 2nd Floor,\n"
    _request, result = _diagnose(
        bundle,
        profile,
        f"Hi team, this throws 401 unauthorized.\n\n{PAN_CURL}\n\n{signature}",
        f"I am still getting the error.\n\n{signature}",
    )
    assert not [
        issue
        for rule in ("RESPONSE.HTTP_STATUS", "RESPONSE.TRANSACTION_STATUS")
        for issue in result.by_rule(rule)
        if "303" in str(issue.provided_value)
    ]


# ------------------------------------------ 12. the docs' example is not the request


def test_a_documented_example_does_not_fill_the_partners_body(bundle, profile):
    body = (
        f"Our request:\n{PAN_CURL}\n\nAs per the documentation the request body should be:\n"
        '{"initiator_id": "9962981729", "user_code": "20810200", "pan": "ABCDE1234F", '
        '"name": "Rajesh Kumar"}\n'
    )
    request, result = _diagnose(bundle, profile, body)
    assert request.body_field("name") is None
    assert "name" in {i.field_name for i in _confirmed(result, "PAYLOAD.REQUIRED_FIELD")}


def test_a_captioned_block_with_no_command_beside_it_is_still_read(bundle, profile):
    """Alone, "as per the documentation we send:" may be the partner's own body."""
    body = (
        "URL: https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced\n"
        "As per the documentation we are sending:\n"
        '{"initiator_id": "9999999999", "user_code": "20810200", "pan": "ABCDE1234F", '
        '"name": "Ravi"}\n'
    )
    request, _result = _diagnose(bundle, profile, body)
    assert request.body_field("name") == "Ravi"


def _pair(bundle, profile, body: str):
    from app.curlgen.builder import build_pair

    request, response = normalize_messages(
        [Message(message_id="m0", body=body, sender="dev@partner.example")],
        bundle.endpoints(),
        known_api_names("/ekoapi/v3", "/ekoicici/v3"),
    )
    context = build_context(request=request, profile=profile, registry=bundle, response=response)
    return build_pair(context, diagnose(context))


def test_the_corrected_command_does_not_reprint_a_masked_aadhaar(bundle, profile):
    pair = _pair(bundle, profile, ACTIVATE.replace("AADHAR", "XXXXXXXX9012"))
    assert pair.corrected is not None
    assert "XXXXXXXX9012" not in pair.corrected
    assert "<your full aadhar>" in pair.corrected


def test_the_corrected_command_does_not_reprint_a_wrong_length_aadhaar(bundle, profile):
    pair = _pair(bundle, profile, ACTIVATE.replace("AADHAR", "23456789012"))
    assert pair.corrected is None or "23456789012" not in pair.corrected
