"""Account and operations mail goes to a person, never to diagnosis (2026-10-06).

Every subject below is a real one from the rack's unanswered threads.
"""

from __future__ import annotations

import pytest

from app.domain.models import Message, NormalizedRequest, NormalizedResponse, Thread
from app.pipeline.ops_topic import OpsTopic, classify


def _thread(subject: str, body: str = "Please help. Eko code 12345678.") -> Thread:
    message = Message(message_id="m1", body=body, sender="p@partner.in", subject=subject)
    return Thread(thread_id="t", messages=(message,), subject=subject)


NO_REQUEST = NormalizedRequest.build()


@pytest.mark.parametrize(
    ("subject", "topic"),
    [
        ("IP Whitelisting Request – 49790001", OpsTopic.IP_WHITELIST),
        ("Request to Whitelist Outbound IP Ranges for Eko EPS Account", OpsTopic.IP_WHITELIST),
        ("List static IP", OpsTopic.IP_WHITELIST),
        ("Ip Address", OpsTopic.IP_WHITELIST),
        ("Production Credentials for Eko API", OpsTopic.CREDENTIALS),
        ("Request to Update Eko API Developer Credentials & Details", OpsTopic.CREDENTIALS),
        ("Request to Reactivate BBPS Services", OpsTopic.ACTIVATION),
        ("BBPS Services Showing as Deactivated on My Account", OpsTopic.ACTIVATION),
        ("Request for Account Statement – FY 2025-2026 | Eko Code: 20411001", OpsTopic.FINANCE),
        ("Follow-up on Refund Request", OpsTopic.FINANCE),
        ("Month Invoice", OpsTopic.FINANCE),
        ("Update Email Address Request", OpsTopic.ACCOUNT_CHANGE),
        ("UPDATE RETAILER MOBILE NUMBER", OpsTopic.ACCOUNT_CHANGE),
        ("Urgent: Unable to Login to EPS Developer Console – OTP Invalid/Expired", OpsTopic.LOGIN),
        ("SENTRA FINTECH PRIVATE LIMITED_43230001", OpsTopic.ONBOARDING_THREAD),
    ],
)
def test_a_real_account_request_is_routed(subject, topic):
    found = classify(_thread(subject), NO_REQUEST, None)
    assert found is not None and found.topic is topic


@pytest.mark.parametrize(
    "subject",
    [
        "Issue in PAN Advance API",
        "Why No Moble plans are showing up",
        "Recharge Plans API – Lower Value Plans Missing in API Response",
        "Urgent: Fino Customer KYC OTP Not Received and Resend OTP API Clarification",
    ],
)
def test_an_api_question_is_not_routed(subject):
    assert classify(_thread(subject), NO_REQUEST, None) is None


def test_a_pasted_request_wins_over_the_topic():
    """"403 -- is our IP whitelisted?" with a cURL is an API ticket."""
    request = NormalizedRequest.build(url="https://api.eko.in:25002/ekoicici/v3/x", method="GET")
    assert classify(_thread("BBPS 403 – IP whitelisted?"), request, None) is None


def test_a_pasted_response_wins_too():
    response = NormalizedResponse(http_status=403)
    assert classify(_thread("IP Whitelisting Request"), NO_REQUEST, response) is None


def test_typed_id_lines_alone_are_not_a_request():
    """The shape that sent 33 account mails into diagnosis on the rack."""
    request = NormalizedRequest.build(
        body={"initiator_id": "9999999999"}, body_from_labels_only=True
    )
    found = classify(_thread("IP Whitelisting Request – 54370001"), request, None)
    assert found is not None and found.topic is OpsTopic.IP_WHITELIST


def test_a_newsletter_body_is_not_a_partner_request():
    thread = _thread(
        "Five places to go after the first request",
        body="Add our sending domain to your allowlist to keep getting these tips.",
    )
    assert classify(thread, NO_REQUEST, None) is None


def test_a_topic_in_the_body_counts_when_the_mail_is_about_eko():
    thread = _thread("Need help", body="Please whitelist our IP 1.2.3.4 for the Eko EPS API.")
    found = classify(thread, NO_REQUEST, None)
    assert found is not None and found.topic is OpsTopic.IP_WHITELIST


def test_an_api_failure_mentioning_whitelisting_in_the_body_is_not_routed():
    """`1a0b91ecba2e4cd7`: a UAT 2137 ticket whose body says the IP is whitelisted."""
    thread = _thread(
        "Urgent: PPI DigiKhata Sender OTP UAT Returning Response Type 2137",
        body=(
            "Our API call to the Eko sender OTP endpoint fails with response_type_id 2137 "
            "even though our IP is whitelisted. Please check."
        ),
    )
    assert classify(thread, NO_REQUEST, None) is None


#: `1a134ae9743f75e2` (zway Point, 2026-10-13), trimmed: one mail, two halves.
VWAYPOINT_SUBJECT = (
    "UAT BBPS Fetch Bill failing (1468) – Request for Production Credentials | EkoCode 23080001"
)
VWAYPOINT_BODY = (
    "Dear Eko Support Team,\n"
    "1. UAT Fetch Bill issue\n"
    "Authentication (developer_key, secret-key, secret-key-timestamp) works and the requests "
    "are reaching your API. However, Fetch BBPS Bill (GET /ekoapi/v3/customer/payment/bbps/bill) "
    "always returns:\n"
    "Status: 1468 – Bill fetch failed\n"
    "2. Request for Production Credentials\n"
    "- Issue our production API credentials (developer_key and access_key)\n"
)


def test_a_subject_topic_beside_a_reported_api_failure_is_both():
    """Every cron run filed this as account mail, so the 1468 half went unanswered."""
    found = classify(_thread(VWAYPOINT_SUBJECT, VWAYPOINT_BODY), NO_REQUEST, None)
    assert found is not None and found.topic is OpsTopic.CREDENTIALS
    assert found.also_api_failure


def test_a_plain_account_request_is_not_marked_as_an_api_failure():
    found = classify(_thread("Production Credentials for Eko API"), NO_REQUEST, None)
    assert found is not None and not found.also_api_failure
