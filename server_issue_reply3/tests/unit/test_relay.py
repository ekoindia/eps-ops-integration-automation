"""Mail an Eko colleague relays on a partner's behalf is answered, reply-all.

Owner decision 2026-10-07: "if an Eko member forwards the email, then we will
send the reply all for that." Before it, every Eko sender was "us", so a ticket
that reached us only through a colleague was skipped as having no partner
message -- every run, with nothing saying a partner was waiting.
"""

from __future__ import annotations

from app.domain.models import Message, Thread
from app.pipeline.recipient import RecipientOutcome, for_thread
from app.pipeline.relay import mark_relays

SUPPORT = {"eps.support@eko.co.in"}
PRIYA = "Priya Mehta <priya.mehta@eko.co.in>"
PARTNER = "admin@payvio.co.in"

FORWARD_BODY = (
    "Please check the issue below.\n\n"
    "---------- Forwarded message ---------\n"
    f"From: Payvio Admin <{PARTNER}>\n"
    "Date: Mon, 29 Sep 2026 10:00\n"
    "Subject: AePS activation failing\n"
    "To: Priya Mehta <priya.mehta@eko.co.in>\n\n"
    "Our activation returns 461. Request below.\n"
)


def _msg(n, *, sender, body="hello", outbound=True, recipients=(), subject="Ticket", **kw):
    return Message(
        message_id=f"m{n}",
        rfc822_id=f"<m{n}@mail>",
        sender=sender,
        body=body,
        outbound=outbound,
        recipients=tuple(recipients),
        subject=subject,
        **kw,
    )


def _thread(*messages):
    return Thread(thread_id="t1", messages=messages, subject="Ticket")


class TestWhatCountsAsARelay:
    def test_a_colleague_forwarding_a_partner_mail(self):
        thread = mark_relays(
            _thread(_msg(1, sender=PRIYA, body=FORWARD_BODY, recipients=SUPPORT)), SUPPORT
        )
        assert thread.messages[0].relayed and not thread.messages[0].outbound

    def test_a_colleague_opening_the_thread_with_the_partner_on_it(self):
        """The Trivex shape: Priya to support, partner in Cc, no forward."""
        thread = mark_relays(
            _thread(_msg(1, sender=PRIYA, recipients=(*SUPPORT, PARTNER))), SUPPORT
        )
        assert thread.messages[0].relayed

    def test_internal_chatter_is_not(self):
        thread = mark_relays(
            _thread(_msg(1, sender=PRIYA, body="who is handling this?", recipients=SUPPORT)),
            SUPPORT,
        )
        assert not thread.messages[0].relayed and thread.messages[0].outbound

    def test_the_support_mailbox_itself_is_never_a_relay(self):
        """Its messages are our replies -- a person's or this bot's."""
        thread = mark_relays(
            _thread(_msg(1, sender="eps.support@eko.co.in", body=FORWARD_BODY, recipients=(PARTNER,))),
            SUPPORT,
        )
        assert not thread.messages[0].relayed

    def test_a_colleague_answering_after_the_partner_wrote_is_still_an_answer(self):
        thread = mark_relays(
            _thread(
                _msg(1, sender=f"Payvio <{PARTNER}>", outbound=False, recipients=SUPPORT),
                _msg(2, sender=PRIYA, body="Please use MANTRA.", recipients=(PARTNER,)),
            ),
            SUPPORT,
        )
        assert not thread.messages[1].relayed

    def test_a_forward_of_our_own_answer_is_not(self):
        body = FORWARD_BODY.replace(f"Payvio Admin <{PARTNER}>", "Eko Support <eps.support@eko.co.in>")
        thread = mark_relays(_thread(_msg(1, sender=PRIYA, body=body, recipients=SUPPORT)), SUPPORT)
        assert not thread.messages[0].relayed

    def test_a_staff_notice_is_not(self):
        thread = mark_relays(
            _thread(
                _msg(1, sender=PRIYA, body=FORWARD_BODY, subject="[reply3] partner waiting")
            ),
            SUPPORT,
        )
        assert not thread.messages[0].relayed

    def test_a_draft_is_not(self):
        thread = mark_relays(
            _thread(_msg(1, sender=PRIYA, body=FORWARD_BODY, is_draft=True)), SUPPORT
        )
        assert not thread.messages[0].relayed

    def test_nothing_is_marked_without_the_support_address(self):
        """Telling our replies from a colleague's needs the mailbox address."""
        thread = mark_relays(_thread(_msg(1, sender=PRIYA, body=FORWARD_BODY)), set())
        assert not thread.messages[0].relayed


class TestTheReplyIsAReplyAll:
    def test_the_colleague_in_to_and_the_partner_in_cc(self):
        thread = mark_relays(
            _thread(
                _msg(
                    1,
                    sender=PRIYA,
                    recipients=("eps.support@eko.co.in", PARTNER, "someone.else@eko.co.in"),
                )
            ),
            SUPPORT,
        )
        decision = for_thread(thread, "t1")
        assert decision.outcome is RecipientOutcome.RESOLVED
        assert decision.address == "priya.mehta@eko.co.in"
        assert decision.cc == (PARTNER,)

    def test_a_forward_only_to_support_also_copies_the_partner(self):
        """Owner decision 2026-10-07: the partner was not on the forward, and is
        copied anyway -- read from the forwarded block's own From header."""
        thread = mark_relays(
            _thread(_msg(1, sender=PRIYA, body=FORWARD_BODY, recipients=SUPPORT)), SUPPORT
        )
        decision = for_thread(thread, "t1")
        assert decision.resolved
        assert decision.address == "priya.mehta@eko.co.in"
        assert decision.cc == (PARTNER,)

    def test_the_forwarded_partner_is_not_copied_twice(self):
        thread = mark_relays(
            _thread(_msg(1, sender=PRIYA, body=FORWARD_BODY, recipients=(*SUPPORT, PARTNER))),
            SUPPORT,
        )
        assert for_thread(thread, "t1").cc == (PARTNER,)

    def test_a_no_reply_forwarded_sender_is_not_copied(self):
        body = FORWARD_BODY.replace(PARTNER, "noreply@payvio.co.in")
        thread = mark_relays(_thread(_msg(1, sender=PRIYA, body=body, recipients=SUPPORT)), SUPPORT)
        assert for_thread(thread, "t1").cc == ()

    def test_a_non_forward_relay_adds_nobody_from_the_body(self):
        """Only a forward's own From header supplies an address. A relay that is
        not a forward copies exactly who was on it."""
        body = "Partner wrote: contact them at someone@elsewhere.com"
        thread = mark_relays(
            _thread(_msg(1, sender=PRIYA, body=body, recipients=(*SUPPORT, PARTNER))), SUPPORT
        )
        assert for_thread(thread, "t1").cc == (PARTNER,)

    def test_an_unmarked_colleague_message_is_still_refused(self):
        thread = _thread(_msg(1, sender=PRIYA, outbound=False, recipients=SUPPORT))
        assert for_thread(thread, "t1").outcome is RecipientOutcome.UNREPLYABLE_ADDRESS


def test_the_pipeline_no_longer_skips_a_relayed_ticket(tmp_path, profile, registry):
    from app.emailing.filesystem import FilesystemProvider
    from app.llm.base import NullLLMProvider
    from app.pipeline.orchestrator import Orchestrator

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "T1.txt").write_text(
        "[support]\n"
        "From: Priya Mehta <priya.mehta@eko.co.in>\n"
        "To: eps.support@eko.co.in\n"
        "Subject: Fwd: PAN advanced failing\n"
        "Message-ID: <fwd-1@mail>\n\n"
        + FORWARD_BODY
        + "curl --location --request POST "
        "'https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced' "
        "--header 'developer_key: wrong-key'\n",
        encoding="utf-8",
    )
    orchestrator = Orchestrator(
        provider=FilesystemProvider(
            inbox, sent=tmp_path / "sent", our_addresses={"eps.support@eko.co.in"}
        ),
        registry=registry,
        profile=profile,
        llm=NullLLMProvider(),
    )
    outcome = orchestrator.process("T1")
    assert outcome.outcome != "skipped_already_answered", outcome.detail
    assert outcome.diagnosis is not None and outcome.diagnosis.issues
