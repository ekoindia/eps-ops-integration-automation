"""Quoted reply chains must not become evidence.

The failure this prevents: a partner writes "we applied your changes but it
still fails", quotes our corrected cURL, and types the one wrong value they are
actually using. Reading the quote back reports the request as correct.
"""

from __future__ import annotations

import pytest

from app.diagnosis.engine import diagnose
from app.domain.enums import ValidationStatus
from app.domain.models import Message, Thread
from app.evidence.normalizer import normalize
from app.evidence.quoting import has_quoted_content, strip_quoted
from tests.conftest import make_context

QUOTED_REPLY = """Hi, we applied your changes but it still fails.

> Corrected request:
>
> curl --location --request POST 'https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced' \\
> --header 'developer_key: fakedevkey000000000000000000000f' \\
> --header 'secret-key: FAKEsecretKEYvalue000000000000000000000000=' \\
> --data '{"initiator_id":"9999999999","user_code":"20810200","pan":"ABCDE1234F","name":"R K"}'
>
> Regards, Eko Support Team

URL: https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced
What we actually run is user_code: 55555555 and we still get 403.
"""


def thread_of(body: str) -> Thread:
    return Thread(thread_id="t", messages=(Message(message_id="m1", body=body),))


# -- stripping --------------------------------------------------------------
def test_quoted_lines_are_removed():
    assert strip_quoted("mine\n> theirs\n>> nested\nmine again") == "mine\nmine again"


def test_text_after_an_attribution_line_is_dropped():
    for marker in (
        "On Mon, 1 Sep 2026 at 10:00, Eko Support <x@eko.co.in> wrote:",
        "-----Original Message-----",
        "--- Forwarded message ---",
        "________________________________",
        "From: Eko Support <x@eko.co.in>",
    ):
        stripped = strip_quoted(f"my text\n{marker}\nuser_code: 20810200")
        assert "20810200" not in stripped, marker
        assert "my text" in stripped


def test_unquoted_text_is_untouched():
    text = "URL: https://staging.eko.in:25004/ekoapi/v3/x\nuser_code: 12345678"
    assert strip_quoted(text) == text


def test_detects_whether_anything_was_quoted():
    assert has_quoted_content("a\n> b")
    assert has_quoted_content("a\n-----Original Message-----")
    assert not has_quoted_content("just my own text")
    assert not has_quoted_content("")


# -- the behaviour that matters ---------------------------------------------
def test_our_own_quoted_reply_is_not_read_back_as_the_partners_request(registry, profile):
    request, _ = normalize(thread_of(QUOTED_REPLY))
    assert request.body_field("user_code") == "55555555"
    assert request.header("secret-key") is None
    assert request.header("developer_key") is None


def test_the_partners_real_wrong_value_is_reported(registry, profile):
    request, response = normalize(thread_of(QUOTED_REPLY))
    result = diagnose(make_context(registry, profile, request, response))
    issue = result.by_rule("AUTH.USER_CODE")[0]
    assert issue.status is ValidationStatus.INVALID
    assert issue.provided_value == "55555555"
    assert issue.expected_value == "20810200"


def test_credentials_only_present_in_the_quote_are_reported_missing_not_correct(
    registry, profile
):
    """Missing is honest; 'correct' would be a fabrication."""
    request, response = normalize(thread_of(QUOTED_REPLY))
    result = diagnose(make_context(registry, profile, request, response))
    by_field = {c.field_name: c.status for c in result.checks}
    assert by_field["secret_key"] is ValidationStatus.MISSING
    assert by_field["developer_key"] is ValidationStatus.MISSING
    assert by_field["user_code"] is ValidationStatus.INVALID


def test_quoted_text_in_an_attachment_is_also_stripped():
    from app.domain.enums import EvidenceSource
    from app.domain.models import Attachment

    shot = Attachment(
        attachment_id="a1",
        filename="reply.png",
        text="> user_code: 20810200",
        source=EvidenceSource.ATTACHMENT_OCR,
    )
    thread = Thread(
        thread_id="t",
        messages=(Message(message_id="m1", body="hello", attachments=(shot,)),),
    )
    request, _ = normalize(thread)
    assert request.body_field("user_code") is None


# -- forwards ---------------------------------------------------------------
#
# A forward is not a quote. The partner is handing us their own mail a second
# time, and until 2026-09-15 every one of them was discarded whole: a live
# thread carrying the endpoint, the body and a full HTTP/1.1 204 response was
# skipped hourly as "carries nothing to diagnose".

FORWARDED_TICKET = """---------- Forwarded message ---------
From: Pran Vora <app_dev@devrift.com>
Date: Thu, 10 Sept 2026 at 10:47
Subject: GSTIN Verification API returning empty 204 in production — need
help diagnosing
To: <eps.support@eko.in>, Priya Mehta <priya.mehta@eko.co.in>


Hi EPS Support team,

   - Endpoint: POST https://api.eko.in/ekoicici/v3/tools/kyc/gstin
   - Initiator ID: 7000034490

Response received:
HTTP/1.1 204 No Content
"""


def test_a_partners_forward_of_their_own_mail_is_read():
    stripped = strip_quoted(FORWARDED_TICKET)
    assert "https://api.eko.in/ekoicici/v3/tools/kyc/gstin" in stripped
    assert "7000034490" in stripped
    assert "204 No Content" in stripped


def test_a_forwards_own_header_block_is_not_evidence():
    """`To:` on a forward is a list of support addresses, not a request."""
    stripped = strip_quoted(FORWARDED_TICKET)
    assert "priya.mehta@eko.co.in" not in stripped
    assert "Thu, 10 Sept 2026" not in stripped
    # The wrapped Subject continuation goes with its header, not to the body.
    assert "help diagnosing" not in stripped


def test_a_forward_of_our_own_reply_is_still_dropped():
    """The original hazard wearing a different marker."""
    body = (
        "Can you look at this again?\n"
        "---------- Forwarded message ---------\n"
        "From: EPS Support <eps.support@eko.co.in>\n"
        "Date: Thu, 10 Sept 2026 at 10:47\n"
        "Subject: Re: your request\n"
        "\n"
        "user_code: 20810200\n"
    )
    stripped = strip_quoted(body)
    assert "20810200" not in stripped
    assert "Can you look at this again?" in stripped


def test_a_forward_from_a_colleague_subdomain_is_still_ours():
    body = (
        "---------- Forwarded message ---------\n"
        "From: Someone <someone@mail.eko.co.in>\n"
        "\n"
        "user_code: 20810200\n"
    )
    assert "20810200" not in strip_quoted(body)


def test_a_forward_nobody_signed_is_dropped():
    """Unattributable is the one case we should not be guessing about."""
    body = (
        "---------- Forwarded message ---------\n"
        "Date: Thu, 10 Sept 2026 at 10:47\n"
        "\n"
        "user_code: 20810200\n"
    )
    assert "20810200" not in strip_quoted(body)


def test_a_reply_chain_inside_a_forward_is_still_stripped():
    body = (
        "---------- Forwarded message ---------\n"
        "From: Pran Vora <app_dev@devrift.com>\n"
        "\n"
        "user_code: 55555555\n"
        "On Mon, 1 Sep 2026 at 10:00, Eko Support <x@eko.co.in> wrote:\n"
        "user_code: 20810200\n"
    )
    stripped = strip_quoted(body)
    assert "55555555" in stripped
    assert "20810200" not in stripped


def test_a_forward_marker_counts_as_quoted_content():
    assert has_quoted_content("a\n---------- Forwarded message ---------")
    assert has_quoted_content("a\nBegin forwarded message:")


def test_a_forwarded_ticket_reaches_the_evidence_extractor(registry, profile):
    """The end of the bug, not just the middle of it."""
    request, response = normalize(thread_of(FORWARDED_TICKET))
    assert request.url == "https://api.eko.in/ekoicici/v3/tools/kyc/gstin"
    assert request.body_field("initiator_id") == "7000034490"
    assert response is not None and response.http_status == 204


# -- marker-less forwards (M9) ----------------------------------------------
#
# Outlook and several webmail clients forward with a bare header block and no
# "Forwarded message" line. `From:` matched the attribution pattern, so the
# read ended on the first line and the whole ticket was discarded -- the
# 2026-09-15 outcome, with a different marker.

OUTLOOK_FORWARD = """Please see below.

From: Pran Vora <app_dev@devrift.com>
Sent: Thursday, September 10, 2026 10:47 AM
To: EPS Support <eps.support@eko.in>
Subject: GSTIN Verification API returning empty 204

Hi team,
Endpoint: POST https://api.eko.in/ekoicici/v3/tools/kyc/gstin
Initiator ID: 7000034490
"""


def test_a_marker_less_forward_of_the_partners_own_mail_is_read():
    stripped = strip_quoted(OUTLOOK_FORWARD)
    assert "Please see below." in stripped
    assert "https://api.eko.in/ekoicici/v3/tools/kyc/gstin" in stripped
    assert "7000034490" in stripped
    assert "eps.support@eko.in" not in stripped  # the header block is metadata


def test_a_marker_less_block_quoting_our_reply_still_ends_the_read():
    """Outlook quotes a reply with the same bare block. When it is ours, it is
    our own answer coming back -- the hazard this module exists for."""
    body = (
        "Still failing.\n"
        "\n"
        "From: EPS Support <eps.support@eko.co.in>\n"
        "Sent: Thursday, September 10, 2026 10:47 AM\n"
        "To: Pran Vora <app_dev@devrift.com>\n"
        "Subject: RE: GSTIN\n"
        "\n"
        "user_code: 20810200\n"
    )
    stripped = strip_quoted(body)
    assert "20810200" not in stripped
    assert "Still failing." in stripped


def test_a_lone_from_line_is_still_an_attribution():
    """One header is a signature or an attribution, not a forwarded block."""
    stripped = strip_quoted("my text\nFrom: Pran Vora <app_dev@devrift.com>\nuser_code: 20810200")
    assert "20810200" not in stripped


@pytest.mark.parametrize(
    "sender", ["Eko Support", "Eko Support [mailto:support@eko.co.in]", "EPS Support"]
)
def test_our_outlook_quote_without_an_angle_address_ends_the_read(sender):
    """Outlook quotes our reply as `From: Eko Support` or with `[mailto:…]`.
    Neither parsed as ours, so the corrected cURL we sent was read back as the
    partner's evidence -- against this module's own docstring."""
    body = (
        "Still failing.\n"
        "\n"
        f"From: {sender}\n"
        "Sent: Thursday, September 10, 2026 10:47 AM\n"
        "To: Pran Vora <app_dev@devrift.com>\n"
        "Subject: RE: GSTIN\n"
        "\n"
        "user_code: 20810200\n"
    )
    stripped = strip_quoted(body)
    assert "20810200" not in stripped
    assert "Still failing." in stripped


@pytest.mark.parametrize("sender", ["Eko Support", "Eko Support [mailto:support@eko.co.in]"])
def test_a_marked_forward_without_a_parseable_partner_address_ends_the_read(sender):
    body = (
        "FYI\n---------- Forwarded message ---------\n"
        f"From: {sender}\nDate: Thu, 10 Sep 2026\nSubject: RE: PAN\n\nuser_code: 20810200\n"
    )
    assert "20810200" not in strip_quoted(body)


def test_a_partner_forward_with_an_unwrapped_address_is_still_read():
    body = (
        "Please see below.\n\n"
        "From: Ravi Kumar ravi@partner.example\n"
        "Sent: Thursday, September 10, 2026 10:47 AM\n"
        "To: support@eko.co.in\n"
        "Subject: PAN failing\n"
        "\n"
        "user_code: 20810200\n"
    )
    assert "20810200" in strip_quoted(body)
