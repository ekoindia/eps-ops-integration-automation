"""The PAN-verification ask (owner, 2026-12-07; Nexone `1a245b7b6970e053`).

A partner reported "The bank could not verify this PAN" during AePS retailer
onboarding, with prose and a portal screenshot only, and got nothing but the
holding reply. The fix is one fixed ask for that shape and **no change to
anything else**, so most of what is asserted here is what does *not* happen:
off by default, independent of the other asks, never on a thread carrying a
request, never twice, and the composer's ask menu untouched.
"""

from __future__ import annotations

import pytest

from app.domain.models import Attachment, Message, Thread
from app.drafting.information import ASK_KEYS, Trigger, build_information_request
from app.emailing.filesystem import FilesystemProvider
from app.llm.base import NullLLMProvider
from app.pipeline import pan_verification
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import StateStore

#: The shape of the real mail, with the partner's people and addresses replaced.
PAN_FAILURE_MAIL = """From: grievance@partner.example.com
Message-ID: <pan-1@partner.example.com>
Subject: AEPS Onboarding - PAN Verification Failed for Retailers

Dear Eko Team,

During AEPS retailer onboarding, we are facing an issue with PAN verification.
The bank is unable to verify the PAN details, and the following error message
is displayed:

Error: "The bank could not verify this PAN. Check it against your PAN card."

This issue is occurring during the final PAN verification step of AEPS
onboarding. We have attached the screenshot for your reference.

Regards,
Partner Services
"""

#: The same complaint carrying a request: the rule engine's, never this ask's.
PAN_FAILURE_WITH_REQUEST = """From: dev@partner.example.com
Message-ID: <pan-2@partner.example.com>
Subject: PAN verification failed for retailer onboarding

Hi Team,

PAN verification failed for retailer onboarding. Request and response:

curl --request POST 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-lite' \\
--header 'developer_key: abc' \\
--header 'Content-Type: application/json' \\
--data '{"pan_number": "ABCDE1234F", "name": "TEST", "dob": "1990-01-01"}'

{"status": 1, "message": "failed", "response_status_id": 1, "response_type_id": -1}
"""

#: The composer's menu before this change. It must not widen.
ORIGINAL_ASK_KEYS = (
    "environment",
    "csp_code",
    "initiator_id",
    "url",
    "method",
    "request_body",
    "response",
    "single_failing_call",
    "occurred_at",
    "client_ref_id",
)


def _thread(body: str, *, subject: str = "", attachment_text: str | None = None) -> Thread:
    attachments = (
        (Attachment(attachment_id="a1", filename="shot.jpeg", text=attachment_text),)
        if attachment_text is not None
        else ()
    )
    message = Message(message_id="m1", body=body, subject=subject, attachments=attachments)
    return Thread(thread_id="t1", messages=(message,), subject=subject)


# -- 1. recognising the shape ------------------------------------------------


def test_the_real_mail_is_recognised():
    subject = "AEPS Onboarding - PAN Verification Failed for Retailers"
    assert pan_verification.reported(_thread(PAN_FAILURE_MAIL, subject=subject))


def test_the_error_in_a_screenshot_alone_is_enough():
    """The subject and body may say little; the portal's error is in the image."""
    thread = _thread(
        "Please check the attached, retailer registration is stuck.",
        subject="Urgent",
        attachment_text=(
            "Register for AePS The bank could not register you "
            "The bank could not verify this PAN. Check it against your PAN card."
        ),
    )
    assert pan_verification.reported(thread)


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        # PAN API complaint, no onboarding context (EXPORTERHUBS' "Pan API not verify").
        ("Pan API not verify", "Our PAN verification failed again today."),
        # Mentions PAN and onboarding, reports nothing failing.
        ("Query", "How does PAN verification work during retailer onboarding?"),
        # A failure, but not a PAN verification.
        ("AEPS onboarding", "Aadhaar verification failed for our retailer onboarding."),
        # Newsletter-ish.
        ("Tax season", "Verify your PAN before filing. Register today."),
    ],
)
def test_other_mails_are_not_recognised(subject, body):
    assert not pan_verification.reported(_thread(body, subject=subject))


def test_our_own_messages_do_not_count():
    """Our ask quotes the partner's words; it must not re-trigger the ask."""
    ours = Message(
        message_id="m2",
        body="You have reported that PAN verification fails during retailer onboarding.",
        outbound=True,
    )
    thread = Thread(thread_id="t1", messages=(ours,), subject="")
    assert not pan_verification.reported(thread)


# -- 2. the message ----------------------------------------------------------


def test_the_ask_requests_the_call_the_response_and_the_account():
    """What the rule engine needs to diagnose the follow-up, and nothing else.

    The request with its headers, because `sendgate` treats a body shown alone
    as an excerpt; the response, because Onboard User documents no error
    codes; the CSP code, to identify the partner on production.
    """
    request = build_information_request(
        trigger=Trigger.PAN_VERIFICATION_FAILED, subject="AEPS Onboarding"
    )
    assert request.applies
    assert request.ask_keys == ("pan_failing_request", "csp_code", "response")
    body = request.body
    assert "the full URL (including the host and the port), the headers" in body
    assert "A cURL command or a copy from your server logs is fine." in body
    assert "Please mask the values of developer_key and secret-key." in body
    assert "first name, last name and date of birth" in body
    assert request.subject == "Re: AEPS Onboarding"


def test_the_ask_requests_no_customer_personal_data():
    """No date of birth, mobile number or user code is asked to be emailed."""
    body = build_information_request(
        trigger=Trigger.PAN_VERIFICATION_FAILED, subject="AEPS Onboarding"
    ).body.lower()
    for asked in ("date of birth as printed", "mobile number", "user code"):
        assert asked not in body


def test_the_composer_menu_is_unchanged():
    assert ASK_KEYS == ORIGINAL_ASK_KEYS


# -- 3. delivery -------------------------------------------------------------


@pytest.fixture
def pan_inbox(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "P1.txt").write_text(PAN_FAILURE_MAIL, encoding="utf-8")
    return inbox


def _orchestrator(inbox, tmp_path, profile, registry, **kwargs) -> Orchestrator:
    defaults = {
        "provider": FilesystemProvider(inbox, sent=tmp_path / "sent"),
        "registry": registry,
        "profile": profile,
        "llm": NullLLMProvider(),
        "send_replies": True,
        "send_pan_verification_asks": True,
        "state": StateStore(tmp_path / "pan-state.sqlite3"),
    }
    return Orchestrator(**{**defaults, **kwargs})


def test_off_by_default_the_thread_is_handled_exactly_as_before(
    pan_inbox, tmp_path, profile, registry
):
    state = StateStore(tmp_path / "pan-state.sqlite3")
    outcomes = _orchestrator(
        pan_inbox, tmp_path, profile, registry, state=state, send_pan_verification_asks=False
    ).run("", 10)
    assert [o.outcome for o in outcomes] == ["skipped_not_actionable"]
    assert not (tmp_path / "sent").exists()
    assert state.information_request(outcomes[0].thread_id) is None


def test_send_replies_off_takes_nothing_either(pan_inbox, tmp_path, profile, registry):
    state = StateStore(tmp_path / "pan-state.sqlite3")
    outcomes = _orchestrator(
        pan_inbox, tmp_path, profile, registry, state=state, send_replies=False
    ).run("", 10)
    assert [o.outcome for o in outcomes] == ["skipped_not_actionable"]
    assert state.information_request(outcomes[0].thread_id) is None


def test_armed_the_partner_is_asked_once(pan_inbox, tmp_path, profile, registry):
    state = StateStore(tmp_path / "pan-state.sqlite3")
    outcomes = _orchestrator(pan_inbox, tmp_path, profile, registry, state=state).run("", 10)
    assert [o.outcome for o in outcomes] == ["information_requested"]

    record = state.information_request(outcomes[0].thread_id)
    assert record is not None
    assert record.trigger_code == str(Trigger.PAN_VERIFICATION_FAILED)

    body = (tmp_path / "sent" / f"{outcomes[0].thread_id}.sent.txt").read_text(
        encoding="utf-8"
    )
    assert "PAN verification fails during retailer onboarding" in body
    assert "The complete request your system sends for one failing retailer" in body


def test_independent_of_the_other_asks_switch(pan_inbox, tmp_path, profile, registry):
    """Arming this arms no other ask, and needs no other ask armed."""
    outcomes = _orchestrator(
        pan_inbox, tmp_path, profile, registry, send_information_requests=False
    ).run("", 10)
    assert [o.outcome for o in outcomes] == ["information_requested"]


def test_the_follow_up_goes_down_the_normal_path(pan_inbox, tmp_path, profile, registry):
    """Never asked twice: the second run is exactly what it was before the fix."""
    state = StateStore(tmp_path / "pan-state.sqlite3")
    first = _orchestrator(pan_inbox, tmp_path, profile, registry, state=state).run("", 10)
    assert first[0].outcome == "information_requested"
    sent_before = sorted(p.name for p in (tmp_path / "sent").iterdir())

    second = _orchestrator(pan_inbox, tmp_path, profile, registry, state=state).run("", 10)
    assert second[0].outcome == "skipped_not_actionable"
    assert sorted(p.name for p in (tmp_path / "sent").iterdir()) == sent_before


def test_a_thread_carrying_a_request_is_never_given_this_ask(tmp_path, profile, registry):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "P2.txt").write_text(PAN_FAILURE_WITH_REQUEST, encoding="utf-8")
    state = StateStore(tmp_path / "pan-state.sqlite3")
    outcomes = _orchestrator(inbox, tmp_path, profile, registry, state=state).run("", 10)
    record = state.information_request(outcomes[0].thread_id)
    assert record is None or record.trigger_code != str(Trigger.PAN_VERIFICATION_FAILED)
